#
# Copyright (c) 2026 AuroraIQ Cloud Solutions
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without modification,
# are permitted provided that the following conditions are met:
#
#    * Redistributions of source code must retain the above copyright notice,
#      this list of conditions and the following disclaimer.
#    * Redistributions in binary form must reproduce the above copyright notice,
#      this list of conditions and the following disclaimer in the documentation
#      and/or other materials provided with the distribution.
#    * Neither the name of the copyright holder nor the names of its contributors
#      may be used to endorse or promote products derived from this software
#      without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
Author: Aymen Frikha, aymen.frikha at auroraiq dot cloud
Author: Selim Masmoudi, selim.masmoudi at auroraiq dot cloud
"""

import collections.abc
import logging
import re
import typing

from django.utils.translation import gettext
from django.utils.translation import gettext_noop as _

from uds.core import exceptions
from uds.core import types
from uds.core.services.generics.dynamic.service import DynamicService
from uds.core.services.generics.dynamic.userservice import DynamicUserService
from uds.core.ui import gui
from uds.core.util import fields
from uds.core.util import validators

from .deployment import LXDUserService
from .lxd import client
from .lxd import exceptions as lxd_exceptions
from .lxd import types as lxd_types
from .publication import LXDPublication

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from uds.core.services.generics.dynamic.publication import DynamicPublication

    from .provider import LXDProvider

logger: logging.Logger = logging.getLogger(__name__)

# Deferred deletions are queued as "name@volatile.uuid" because LXD reuses names but not uuids ("@"
# is not allowed in an instance name). A bare name, queued while LXD was unreachable, matches by name.
_UUID_KEY: typing.Final[str] = "volatile.uuid"


def _deletion_ref(instance: lxd_types.Instance) -> str:
    uuid = instance.config.get(_UUID_KEY, "")
    return f"{instance.name}@{uuid}" if uuid else instance.name


def _split_ref(vmid: str) -> tuple[str, str]:
    name, _, uuid = vmid.partition("@")
    return name, uuid


class LXDService(DynamicService):  # pylint: disable=too-many-public-methods
    """
    Desktops cloned from a published LXD image (containers or virtual machines).

    The publication publishes a stopped template instance as a project-local image. Each user
    service is an instance created from that image, with a MAC pinned from the service's MAC range.
    That MAC is the user service's unique id, which the actor matches.
    """

    type_name = _("LXD Linked Clone")
    type_type = "LXDLinkedService"
    type_description = _("Containers or virtual machines created from a published LXD image")
    icon_file = "service.png"

    uses_cache = True  # Cached instances are running, waiting to be assigned
    cache_tooltip = _("Number of desired instances to keep running waiting for an user")
    uses_cache_l2 = False  # No suspend-to-disk worth using on LXD
    needs_osmanager = True
    can_reset = False
    # execute_delete() stops the instance itself, once it has checked it is a clone of this service
    must_stop_before_deletion = False

    publication_type = LXDPublication
    user_service_type = LXDUserService

    allowed_protocols = types.transports.Protocol.generic_vdi(types.transports.Protocol.SPICE)
    services_type_provided = types.services.ServiceType.VDI

    base_machine = gui.ChoiceField(
        label=_("Template instance"),
        order=10,
        tooltip=_("Stopped LXD instance published as the image of this service"),
        required=True,
        tab=types.ui.Tab.MACHINE,
    )
    instance_type = gui.ChoiceField(
        label=_("Instance type"),
        order=11,
        tooltip=_("Containers start in seconds but cannot run Windows; virtual machines can"),
        choices=[
            gui.choice_item(lxd_types.InstanceType.CONTAINER.value, _("Container")),
            gui.choice_item(lxd_types.InstanceType.VIRTUAL_MACHINE.value, _("Virtual machine")),
        ],
        default=lxd_types.InstanceType.CONTAINER.value,
        tab=types.ui.Tab.MACHINE,
    )
    profiles = gui.MultiChoiceField(
        label=_("Profiles"),
        order=12,
        tooltip=_("LXD profiles applied to each instance (sizing, network, storage)"),
        required=True,
        tab=types.ui.Tab.MACHINE,
    )
    # Locally administered range, outside the 00:16:3e range LXD draws random MACs from
    macs_range = fields.macs_range_field(default="02:16:3E:00:00:00-02:16:3E:FF:FF:FF", order=13)

    basename = DynamicService.basename
    lenname = DynamicService.lenname
    remove_duplicates = DynamicService.remove_duplicates
    maintain_on_error = DynamicService.maintain_on_error
    try_soft_shutdown = DynamicService.try_soft_shutdown
    put_back_to_cache = fields.put_back_to_cache_field(
        order=105,
        tab=types.ui.Tab.ADVANCED,
        has_snapshot=False,
    )

    @typing.override
    def provider(self) -> "LXDProvider":
        return typing.cast("LXDProvider", super().provider())

    @typing.override
    def initialize(self, values: "types.core.ValuesType") -> None:
        super().initialize(values)
        if not values:
            return
        self.basename.value = validators.validate_basename(
            self.basename.value,
            length=self.lenname.as_int(),
        )
        self.macs_range.value = validators.validate_mac_range(self.macs_range.value)
        if not self.profiles.value:
            raise exceptions.ui.ValidationError(
                gettext("At least one LXD profile must be selected"),
            )

    @typing.override
    def init_gui(self) -> None:
        try:
            api = self.provider().api
            self.base_machine.set_choices(
                [
                    gui.choice_item(i.name, f"{i.name} ({i.type.value})")
                    for i in sorted(api.list_instances(), key=lambda i: i.name)
                    if i.description != client.CLONE_DESCRIPTION
                ]
            )
            self.profiles.set_choices([gui.choice_item(p, p) for p in sorted(api.list_profiles())])
        except lxd_exceptions.LXDError as e:
            # An unreachable server must not make the form impossible to open
            logger.warning("Cannot read LXD choices for %s: %s", self.provider().get_uuid(), e)

    @typing.override
    def is_available(self) -> bool:
        return self.provider().is_available()

    @typing.override
    def sanitized_name(self, name: str) -> str:
        """
        LXD instance names are DNS labels: letters, digits and "-", at most 63 characters, with no
        leading or trailing "-". They are lower-cased because they are also the guest host names.
        For example, "UDS_vdi000" becomes "uds-vdi000".
        """
        name = re.sub(r"[^a-z0-9-]", "-", name.lower())
        name = re.sub(r"-{2,}", "-", name)
        return name[:63].strip("-")

    # Instance creation, used by the user service
    def nic_devices(self, mac: str) -> dict[str, dict[str, str]]:
        """
        Returns a per-instance override of the first NIC of the selected profiles, with the MAC
        pinned. The whole device is copied, not just {"hwaddr": mac}, because an override replaces
        the device, and a project with restricted.devices.nic=managed refuses a NIC without its
        "network".
        """
        api = self.provider().api
        for profile in self.profiles.as_list():
            for name, device in sorted(api.get_profile_devices(profile).items()):
                if device.get("type") == "nic":
                    return {name: device | {"hwaddr": mac}}
        return {}

    def create_instance(self, name: str, image: str, mac: str) -> lxd_types.Operation:
        """
        Submits the creation of instance "name" from image "image", with its MAC pinned.
        """
        devices = self.nic_devices(mac)
        if not devices:
            # The pinned MAC identifies a clone as this user service's (see LXDUserService.owns)
            raise lxd_exceptions.LXDError(
                f"None of the profiles {', '.join(self.profiles.as_list())} defines a network "
                "interface (nic): the clones need one to carry their MAC address"
            )
        return self.provider().api.create_instance(
            name,
            image=image,
            instance_type=lxd_types.InstanceType(self.instance_type.value),
            profiles=self.profiles.as_list(),
            devices=devices,
            owner=self.get_uuid(),
        )

    def delete_image(self, publication: "LXDPublication", fingerprint: str) -> bool:
        """
        Deletes the image of "publication". Returns False, deleting nothing, if the image does not
        carry the publication's UUID (client.IMAGE_OWNER_KEY), and True once deleted or if gone.
        """
        api = self.provider().api
        try:
            owner = api.get_image(fingerprint).properties.get(client.IMAGE_OWNER_KEY)
            if owner != publication.get_uuid():
                logger.warning(
                    "Image %s is not of publication %s, not deleted",
                    fingerprint,
                    publication.get_uuid(),
                )
                return False
            api.delete_image(fingerprint)
        except lxd_exceptions.LXDNotFoundError:
            pass
        return True

    # DynamicService
    @typing.override
    def get_ip(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> str:
        """
        Reads the IP from the instance state (containers, VMs with lxd-agent). For VMs without the
        agent (Windows), it is taken from the leases of the managed network, matched on the pinned
        MAC. The leases are only requested for such VMs.
        """
        api = self.provider().api
        full = api.get_instance_full(vmid)
        if isinstance(caller_instance, LXDUserService) and not caller_instance.owns(full.instance):
            raise lxd_exceptions.LXDNotFoundError(f"{vmid} is not this user service's clone")
        ip = full.state.ipv4()
        if not ip and full.instance.type is lxd_types.InstanceType.VIRTUAL_MACHINE:
            nic = full.instance.first_nic()[1]
            mac = nic.get("hwaddr", "").lower()
            if nic.get("network") and mac:
                ip = next(
                    (
                        lease.address
                        for lease in api.list_leases(nic["network"])
                        if lease.hwaddr == mac and "." in lease.address
                    ),
                    "",
                )
        if not ip:
            raise lxd_exceptions.LXDError(f"No IPv4 address yet for {vmid}")
        return ip

    @typing.override
    def get_mac(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
        *,
        for_unique_id: bool = False,
    ) -> str:
        """
        For a new unique id, or with no instance yet, returns a MAC from the service range, taken
        from the user service's own generator so it is released with the user service. Otherwise
        returns the MAC LXD has for the instance, which needs no guest agent.
        """
        if for_unique_id or not vmid:
            if isinstance(caller_instance, DynamicUserService):
                return caller_instance.mac_generator().get(self.macs_range.value)
            return self.mac_generator().get(self.macs_range.value)
        mac = self.provider().api.get_instance(vmid).mac()
        if not mac:
            raise lxd_exceptions.LXDError(f"Cannot read the MAC address of {vmid}")
        return mac

    def is_our_clone(self, instance: lxd_types.Instance) -> bool:
        """
        Returns True if the instance is tagged (client.CLONE_OWNER_KEY) as a clone of this service.
        """
        return instance.config.get(client.CLONE_OWNER_KEY) == self.get_uuid()

    def _foreign(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> bool:
        """
        Returns True for a call without a caller (the deferred deleter) on an instance that is not
        a clone of this service, since its name may have been reused while the deletion waited.
        User services check their instance in their destroy validator.
        """
        if caller_instance is not None:
            return False
        try:
            return not self.is_our_clone(self.provider().api.get_instance(vmid))
        except lxd_exceptions.LXDNotFoundError:
            return False

    def _check_owner(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> None:
        """
        Raises LXDNotFoundError if a user service's instance is not its clone (its name may have
        been reused), so the core fails the user service instead of starting it.
        """
        if isinstance(caller_instance, LXDUserService) and not caller_instance.owns(
            self.provider().api.get_instance(vmid)
        ):
            raise lxd_exceptions.LXDNotFoundError(f"{vmid} is not this user service's clone")

    @typing.override
    def is_running(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> bool:
        try:
            if self._foreign(caller_instance, vmid):
                return False
            return self.provider().api.get_state(vmid).status.is_running()
        except lxd_exceptions.LXDNotFoundError:  # Already gone, so not running
            return False

    @typing.override
    def start(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> None:
        self._check_owner(caller_instance, vmid)
        state = self.provider().api.get_state(vmid)
        if state.status is lxd_types.InstanceStatus.ERROR:
            # LXD refuses to start it, and a VM in Error has a QEMU process whose monitor does
            # not answer
            raise exceptions.services.generics.FatalError(f"Instance {vmid} is in LXD status Error")
        if not state.status.is_running():
            operation = self.provider().api.start(vmid)
            if isinstance(caller_instance, LXDUserService):
                caller_instance.track_operation(operation)

    @typing.override
    def stop(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> None:
        try:
            if self._foreign(caller_instance, vmid):
                logger.warning("%s is not a clone of this service, not stopped", vmid)
                return
            if not self.provider().api.get_state(vmid).status.is_stopped():
                self.provider().api.stop(vmid, force=True)
        except lxd_exceptions.LXDNotFoundError:  # Already gone, nothing to stop
            pass

    @typing.override
    def shutdown(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> None:
        try:
            if self._foreign(caller_instance, vmid):
                logger.warning("%s is not a clone of this service, not shut down", vmid)
                return
            if self.provider().api.get_state(vmid).status.is_running():
                self.provider().api.stop(vmid, force=False)
        except lxd_exceptions.LXDNotFoundError:  # Already gone, nothing to shut down
            pass

    @typing.override
    def delete(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
    ) -> None:
        """
        For a publication, "vmid" is an image fingerprint (the core calls this on a publication
        error), so the image is deleted. A user service's instance is verified first (may_delete).
        Instances go to the deferred deleter as "name@volatile.uuid", so that a later instance
        with the same name is never deleted in its place.
        """
        if isinstance(caller_instance, LXDPublication):
            try:
                self.delete_image(caller_instance, vmid)
            except lxd_exceptions.LXDError as e:
                logger.warning(
                    "Image %s of a failed publication is left in LXD, remove it: %s",
                    vmid,
                    e,
                )
            return
        if isinstance(caller_instance, LXDUserService) and not caller_instance.may_delete(vmid):
            return  # may_delete() has logged why
        try:
            instance = self.provider().api.get_instance(vmid)
        except lxd_exceptions.LXDNotFoundError:
            return  # Already gone, nothing to delete
        except lxd_exceptions.LXDError as e:
            # Without the uuid, only the owner tag protects a reused name
            logger.warning("Cannot read %s, queued for deletion by name only: %s", vmid, e)
            super().delete(caller_instance, vmid)
            return
        super().delete(caller_instance, _deletion_ref(instance))

    @typing.override
    def set_deleting_state(self, vmid: str) -> None:
        # The core asks by name (DynamicUserService.op_delete_checker)
        super().set_deleting_state(_split_ref(vmid)[0])

    @typing.override
    def notify_deleted(self, vmid: str) -> None:
        with self.storage.as_dict() as storage:  # Two queued deletions may share a name
            storage.pop(f"deleting_{_split_ref(vmid)[0]}", None)

    def _queued_instance(self, vmid: str) -> lxd_types.Instance | None:
        """
        Returns the instance a deferred deletion was queued for, or None if its name is now held
        by another instance. LXDNotFoundError and other errors propagate.
        """
        name, uuid = _split_ref(vmid)
        instance = self.provider().api.get_instance(name)
        if not self.is_our_clone(instance) or (uuid and instance.config.get(_UUID_KEY) != uuid):
            return None
        return instance

    @typing.override
    def execute_delete(self, vmid: str) -> None:
        """
        Called by the deferred deleter, without caller. LXDNotFoundError ends the deletion. Other
        errors keep their class: retryable ones (unreachable, busy, being stopped) are retried, and
        fatal ones (LXDAuthError) are retried a bounded number of times. If the name is now held by
        another instance, it is logged and left alone.
        """
        api = self.provider().api
        if self._queued_instance(vmid) is None:
            logger.warning("%s is no longer the instance queued for deletion, not deleted", vmid)
            return
        vmid = _split_ref(vmid)[0]
        if api.running_operations_on(vmid):
            raise lxd_exceptions.LXDBusyError(f"Instance {vmid} has an LXD operation in progress")
        if not api.get_state(vmid).status.is_stopped():
            api.stop(vmid, force=True)
            raise lxd_exceptions.LXDBusyError(f"Instance {vmid} is being stopped before deletion")
        api.delete_instance(vmid)

    @typing.override
    def is_deleted(self, vmid: str) -> bool:
        """
        Returns True if the queued instance is gone or its name is now held by another instance
        (see execute_delete).
        """
        try:
            return self._queued_instance(vmid) is None
        except lxd_exceptions.LXDNotFoundError:
            return True

    @typing.override
    def find_duplicates(self, name: str, mac: str) -> collections.abc.Iterable[str]:
        """
        Returns the clones of this service (CLONE_OWNER_KEY) that match the name or the MAC. They
        are deleted, so instances not tagged by this service are never returned, even with our name
        or MAC. A creation whose name is held by such an instance fails (AlreadyExistsError).
        """
        name, mac = name.lower(), mac.lower()
        for instance in self.provider().api.list_instances():
            if not self.is_our_clone(instance):
                continue
            if instance.name == name or (mac and mac in instance.macs()):
                yield instance.name
