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
import typing

from django.utils.translation import gettext_noop as _

from uds.core import exceptions
from uds.core import types
from uds.core.services.generics.fixed.service import FixedService
from uds.core.ui import gui

from .deployment_fixed import LXDUserServiceFixed
from .lxd import client
from .lxd import exceptions as lxd_exceptions

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from uds.core.services.generics.fixed.userservice import FixedUserService

    from .provider import LXDProvider

logger: logging.Logger = logging.getLogger(__name__)


class LXDServiceFixed(FixedService):  # pylint: disable=too-many-public-methods
    """
    Existing LXD instances (containers or virtual machines) assigned to users. Instances are started
    on assignment and kept when released.

    With "Use snapshots", the first assignment takes the "uds-snapshot" snapshot if the instance has
    none, and every release stops the instance and restores it before the machine is freed, so the
    next user starts from that state. UDS never deletes the snapshot: take it from a clean machine,
    or delete it in LXD so that a new one is taken.
    A machine whose restore is not confirmed, or that fails while a user has it, is marked broken and
    kept out of the pool until the service's machines are saved again.
    """

    type_name = _("LXD Fixed Machines")
    type_type = "LXDFixedService"
    type_description = _("Existing LXD instances assigned to users")
    icon_file = "service.png"

    publication_type = None
    user_service_type = LXDUserServiceFixed

    allowed_protocols = types.transports.Protocol.generic_vdi(types.transports.Protocol.SPICE)
    services_type_provided = types.services.ServiceType.VDI

    SNAPSHOT_NAME: typing.Final[str] = "uds-snapshot"

    token = FixedService.token
    machines = FixedService.machines
    randomize = FixedService.randomize
    use_snapshots = FixedService.use_snapshots

    @typing.override
    def provider(self) -> "LXDProvider":
        return typing.cast("LXDProvider", super().provider())

    @typing.override
    def init_gui(self) -> None:
        try:
            self.machines.set_choices(
                [
                    gui.choice_item(i.name, f"{i.name} ({i.type.value})")
                    for i in sorted(self.provider().api.list_instances(), key=lambda i: i.name)
                    if i.description != client.CLONE_DESCRIPTION
                ]
            )
        except lxd_exceptions.LXDError as e:
            logger.warning("Cannot read LXD instances for %s: %s", self.provider().get_uuid(), e)

    @typing.override
    def is_available(self) -> bool:
        return self.provider().is_available()

    @typing.override
    def is_ready(self, vmid: str) -> bool:
        return self.provider().api.get_state(vmid).status.is_running()

    @typing.override
    def enumerate_assignables(self) -> collections.abc.Iterable[types.ui.ChoiceItem]:
        existing = {i.name for i in self.provider().api.list_instances()}
        with self._assigned_access() as assigned:
            return [
                gui.choice_item(name, name)
                for name in self.machines.as_list()
                if name not in assigned and name in existing
            ]

    @typing.override
    def get_and_assign(self) -> str:
        try:
            existing = {i.name for i in self.provider().api.list_instances()}
        except lxd_exceptions.LXDError as e:
            raise exceptions.services.generics.FatalError(
                f"Cannot list LXD instances: {e}",
            ) from None
        with self._assigned_access() as assigned:  # The core keeps parked machines assigned
            for name in self.sorted_assignables_list():
                if name not in assigned and name in existing:
                    assigned.add(name)
                    return name
        raise exceptions.services.generics.FatalError(
            "All the machines of the service are assigned, parked or missing"
        )

    @typing.override
    def get_mac(self, vmid: str) -> str:
        """
        Returns "" while LXD cannot answer. The core asks for it from op_create, an executor (see
        submission.py), and the user service asks again from its SNAPSHOT_CREATE checker.
        """
        try:
            return self.provider().api.get_instance(vmid).mac()
        except exceptions.services.generics.RetryableError as e:
            logger.debug("MAC of %s not read now: %s", vmid, e)
            return ""

    @typing.override
    def get_ip(self, vmid: str) -> str:
        return self.provider().api.get_state(vmid).ipv4()

    @typing.override
    def get_name(self, vmid: str) -> str:
        return vmid  # The LXD instance name is its identity

    @typing.override
    def snapshot_creation(self, userservice_instance: "FixedUserService") -> None:
        if self.use_snapshots.as_bool():
            typing.cast(LXDUserServiceFixed, userservice_instance).create_snapshot(
                self.SNAPSHOT_NAME,
            )

    @typing.override
    def snapshot_recovery(self, userservice_instance: "FixedUserService") -> None:
        if self.use_snapshots.as_bool():
            typing.cast(LXDUserServiceFixed, userservice_instance).recover_snapshot(
                self.SNAPSHOT_NAME,
            )
