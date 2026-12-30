#
# Copyright (c) 2025-2026 Virtual Cable S.L.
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
#    * Neither the name of Virtual Cable S.L. nor the names of its contributors
#      may be used to endorse or promote products derived from this software
#      without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PAdecorators.FTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TOdecorators.FT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
Author: Adolfo Gómez, dkmaster at dkmon dot com
"""

import collections.abc
import logging
import typing

from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from uds.core import exceptions, types
from uds.core.services.generics.dynamic.publication import DynamicPublication
from uds.core.services.generics.dynamic.service import DynamicService
from uds.core.services.generics.dynamic.userservice import DynamicUserService
from uds.core.ui import gui
from uds.core.util import fields
from uds.core.util import validators

from . import helpers
from .deployment import OpenshiftUserService
from .openshift import exceptions as oshift_exceptions
from .openshift import types as oshift_types
from .publication import OpenshiftTemplatePublication

logger: logging.Logger = logging.getLogger(__name__)

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from .openshift.client import OpenshiftClient
    from .provider import OpenshiftProvider


class OpenshiftService(DynamicService):
    type_name = _("VM clone")
    type_type = "OpenshiftFullService"
    type_description = _("This service provides access to cloned VMs on OpenShift Virtualization")
    icon_file = "service.png"

    uses_cache = True  # Cache are running machine awaiting to be assigned
    cache_tooltip = _("Number of desired VMs to keep running waiting for an user")
    uses_cache_l2 = True  # L2 Cache are running machines in suspended state
    cache_tooltip_l2 = _("Number of desired VMs to keep stopped waiting for use")
    needs_osmanager = True  # If the service needs a s.o. manager (managers are related to agents provided by services itselfs, i.e. virtual machines with agent)
    can_reset = True

    must_stop_before_deletion = False

    # Deployments & deploys
    publication_type = OpenshiftTemplatePublication
    user_service_type = OpenshiftUserService

    services_type_provided = types.services.ServiceType.VDI

    template = gui.ChoiceField(
        order=3,
        label=_("Template VM"),
        tooltip=_("Template to use for VMs"),
        required=True,
    )

    basename = fields.basename_field(order=4)
    lenname = fields.lenname_field(order=5)

    try_soft_shutdown = DynamicService.try_soft_shutdown  # Before deleting, try a soft shutdown
    maintain_on_error = DynamicService.maintain_on_error  # If an error occurs, maintain the service
    put_back_to_cache = fields.put_back_to_cache_field(
        order=105,
        tab=types.ui.Tab.ADVANCED,
        has_snapshot=False,
    )

    storage_class = gui.ChoiceField(
        order=20,
        label=_("Storage Class"),
        tooltip=_("Storage class for the disks of the new VMs. Empty keeps the template storage class."),
        default="",
        required=False,
        tab=types.ui.Tab.MACHINE,
    )
    instance_type = gui.ChoiceField(
        order=21,
        label=_("Instance Type"),
        tooltip=_(
            "Cluster instance type (size) for the new VMs. Empty keeps the template CPU and memory. "
            "Cannot be combined with Cores or Memory."
        ),
        default="",
        required=False,
        tab=types.ui.Tab.MACHINE,
    )
    cores = gui.NumericField(
        order=22,
        label=_("Cores"),
        length=3,
        default=0,
        min_value=0,
        tooltip=_('Number of cores of the new VMs. (Zero value means "keep template cores")'),
        required=True,
        tab=types.ui.Tab.MACHINE,
    )
    memory = gui.NumericField(
        order=23,
        label=_("Memory (Mb)"),
        length=7,
        default=0,
        min_value=0,
        tooltip=_('Memory of the new VMs. (Zero value means "keep template memory")'),
        required=True,
        tab=types.ui.Tab.MACHINE,
    )
    network = gui.ChoiceField(
        order=24,
        label=_("Network"),
        tooltip=_("Network of the first interface of the new VMs. Empty keeps the template network."),
        default="",
        required=False,
        tab=types.ui.Tab.MACHINE,
    )

    prov_uuid = gui.HiddenField(value=None)

    _cached_api: "OpenshiftClient | None" = None

    @property
    def api(self) -> "OpenshiftClient":
        if self._cached_api is None:
            self._cached_api = self.provider().api
        return self._cached_api

    @typing.override
    def initialize(self, values: "types.core.ValuesType") -> None:
        """
        Initialize the service with the given values.
        """
        if not values:
            return

        self.basename.value = validators.validate_basename(self.basename.value, length=self.lenname.as_int())

        if self.instance_type.value and (self.cores.as_int() or self.memory.as_int()):
            raise exceptions.ui.ValidationError(
                gettext("An instance type already sets cores and memory: leave Cores and Memory at zero")
            )

    @typing.override
    def init_gui(self) -> None:
        """
        Initialize the GUI elements for the service.
        """
        self.prov_uuid.value = self.provider().get_uuid()

        self.template.set_choices(
            [
                gui.choice_item(template.name, f"{template.name} ({template.namespace})")
                for template in self.provider().api.list_vms()
                if template.is_usable() and not template.name.startswith("uds-")
            ]
        )

        choices = {item["name"]: item["choices"] for item in helpers.machine_choices(self.provider().api)}
        self.storage_class.set_choices(choices["storage_class"])
        self.instance_type.set_choices(choices["instance_type"])
        self.network.set_choices(choices["network"])

    def machine_options(self) -> oshift_types.MachineOptions:
        """Overrides chosen by the administrator for the VMs of this service."""
        return oshift_types.MachineOptions(
            storage_class=self.storage_class.value or "",
            instance_type=self.instance_type.value or "",
            cores=self.cores.as_int(),
            memory_mb=self.memory.as_int(),
            network=self.network.value or "",
        )

    @typing.override
    def provider(self) -> "OpenshiftProvider":
        """
        Get the Openshift provider.
        """
        return typing.cast("OpenshiftProvider", super().provider())

    @typing.override
    def get_basename(self) -> str:
        """Returns configured basename for machines"""
        return self.basename.value

    @typing.override
    def get_lenname(self) -> int:
        """Returns configured length for machine names"""
        return self.lenname.as_int()

    # Utility
    @typing.override
    def sanitized_name(self, name: str) -> str:
        """Sanitizes a name for Azure (only allowed chars)

        Args:
            name (str): Name to sanitize

        Returns:
            str: Sanitized name
        """
        return self.provider().sanitized_name(name)

    @typing.override
    def find_duplicates(self, name: str, mac: str) -> collections.abc.Iterable[str]:
        """
        Finds duplicate VMs by name.
        """
        for vm in self.api.list_vms():
            if vm.name == name:
                yield vm.name

    @typing.override
    def is_available(self) -> bool:
        """
        Checks if provider is available
        """
        return self.provider().is_available()

    @typing.override
    def get_ip(self, caller_instance: "DynamicUserService | DynamicPublication | None", vmid: str) -> str:
        """
        Returns the ip of the machine
        If cannot be obtained, MUST raise an exception
        Tries up to 3 times with 5 seconds delay if not found.
        """
        logger.debug("Getting IP for VM ID: %s", vmid)
        interfaces = self.api.get_vm_interfaces(vmid)
        if interfaces and interfaces[0].ip_address:
            logger.info(f"IP address found: {interfaces[0].ip_address}")
            return interfaces[0].ip_address
        return ""

    @typing.override
    def get_mac(
        self,
        caller_instance: "DynamicUserService | DynamicPublication | None",
        vmid: str,
        *,
        for_unique_id: bool = False,
    ) -> str:
        """
        Returns the mac of the machine
        If cannot be obtained, MUST raise an exception
        Note:
           vmid can be '' if we are requesting a new mac (on some services, where UDS generate the machines MAC)
           If the service does not support this, it can raise an exception
        Tries up to 3 times with 5 seconds delay if not found.
        """
        if vmid == "":
            return ""
        logger.debug("Getting MAC for VM ID: %s", vmid)
        interfaces = self.api.get_vm_interfaces(vmid)
        if interfaces and interfaces[0].mac_address:
            logger.info(f"MAC address found: {interfaces[0].mac_address}")
            return interfaces[0].mac_address
        return ""

    @typing.override
    def is_running(self, caller_instance: "DynamicUserService | DynamicPublication | None", vmid: str) -> bool:
        """
        Checks if the VM instance is currently running.
        """
        vmi_info = self.api.get_vm_info(vmid)
        # Use both status and phase to determine if running
        return vmi_info.status.is_running()

    @typing.override
    def start(self, caller_instance: "DynamicUserService | DynamicPublication | None", vmid: str) -> None:
        """
        Starts the machine
        Can return a task, or None if no task is returned
        """
        self.api.start_vm(vmid)

    @typing.override
    def stop(self, caller_instance: "DynamicUserService | DynamicPublication | None", vmid: str) -> None:
        """
        Stops the machine
        Can return a task, or None if no task is returned
        """
        self.api.stop_vm(vmid)

    @typing.override
    def shutdown(self, caller_instance: "DynamicUserService | DynamicPublication | None", vmid: str) -> None:
        """
        Shutdowns the machine, same as stop (both tries soft shutdown, it's a openshift thing)
        """
        self.api.stop_vm(vmid)

    @typing.override
    def execute_delete(self, vmid: str) -> None:
        """
        Deletes the VM
        """
        logger.debug("Deleting Openshift VM %s", vmid)
        self.api.delete_vm(vmid)  # Force deletion, as we are not using soft delete

    @typing.override
    def is_deleted(self, vmid: str) -> bool:
        """
        Checks if the VM and its associated DataVolume/PVC are deleted.
        """
        logger.debug("Checking if VM %s is deleted", vmid)

        try:
            self.api.get_vm_info(vmid)
            logger.debug("VM %s still exists", vmid)
            return False
        except oshift_exceptions.OpenshiftNotFoundError:
            pass  # VM not found, continue

        try:
            name, typ = self.api.get_vm_pvc_or_dv_name(vmid)
            logger.debug("Associated storage for VM %s: %s (%s)", vmid, name, typ)
        except Exception as e:
            logger.debug("No associated DataVolume/PVC for VM %s or already deleted: %s", vmid, e)
            return True  # If can't find storage, consider deleted

        if typ == "dv":
            try:
                phase = self.api.get_datavolume_phase(name)
                logger.debug("DataVolume %s for VM %s still exists (phase: %s)", name, vmid, phase)
                return False
            except Exception as e:
                logger.debug("DataVolume %s for VM %s not found: %s", name, vmid, e)
                return True
        elif typ == "pvc":
            try:
                self.api.get_pvc_size(name)
                logger.debug("PVC %s for VM %s still exists", name, vmid)
                return False
            except Exception as e:
                logger.debug("PVC %s for VM %s not found: %s", name, vmid, e)
                return True
        # If unknown type, be conservative
        logger.debug("Unknown storage type for VM %s: %s", vmid, typ)
        return True
