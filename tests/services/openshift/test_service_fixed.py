#
# Copyright (c) 2024 Virtual Cable S.L.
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
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""
Author: Adolfo Gómez, dkmaster at dkmon dot com
Author: Andres Schumann, aschumann at virtualcable dot es
"""

import copy
import typing
from contextlib import _GeneratorContextManager

from unittest import mock

from uds.core.exceptions.services_generics import FatalError
from uds.core.exceptions.ui import ValidationError
from uds.core import types
from uds.services.OpenShift.openshift import exceptions as openshift_exceptions
from uds.services.OpenShift.openshift import types as openshift_types
from uds.services.OpenShift.provider import OpenshiftProvider
from uds.services.OpenShift.service_fixed import OpenshiftServiceFixed

from tests.services.openshift import fixtures
from tests.utils.test import UDSTransactionTestCase


class TestOpenshiftServiceFixed(UDSTransactionTestCase):
    def _create_service_fixed_with_provider(
        self,
    ) -> tuple[OpenshiftServiceFixed, OpenshiftProvider, _GeneratorContextManager[OpenshiftProvider]]:
        """
        Helper to create a fixed service with a patched provider.
        """
        provider_ctx = fixtures.patched_provider()
        provider = provider_ctx.__enter__()
        service = fixtures.create_service_fixed(provider=provider)
        return service, provider, provider_ctx

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        fixtures.clear()

    # --- Availability ---
    def test_service_is_available(self) -> None:
        """
        Test provider availability and cache logic.
        """
        service, provider, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, provider.api)
        self.assertTrue(service.is_available())
        api.test.assert_called_with()
        # With cached data, even if test fails, it will return True
        api.test.return_value = False
        self.assertTrue(service.is_available())
        # Clear cache and test again
        service.provider().is_available.cache_clear()  # type: ignore[unused-ignore, attr-defined]
        self.assertFalse(service.is_available())
        api.test.assert_called_with()
        provider_ctx.__exit__(None, None, None)

    # --- Service methods ---
    def test_service_methods(self) -> None:
        """
        Test service methods: enumerate_assignables, get_name, get_ip, get_mac, sanitized_name.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        interfaces = {
            "vm-3": [
                openshift_types.Interface(
                    name="eth0", mac_address="00:11:22:33:44:03", ip_address="192.168.1.3"
                )
            ]
        }
        api.get_vm_interfaces.side_effect = lambda vm_name, uid=None: interfaces[vm_name]
        # Enumerate assignables: ids are the VM UIDs, labels the VM names
        machines = list(service.enumerate_assignables())
        self.assertEqual([machine.id for machine in machines], ["uid-3", "uid-4", "uid-5"])
        self.assertEqual([machine.text for machine in machines], ["vm-3", "vm-4", "vm-5"])
        # Get machine name
        machine_name = service.get_name("uid-3")
        self.assertEqual(machine_name, "vm-3")
        self.assertEqual(service.get_ip("uid-3"), "192.168.1.3")
        self.assertEqual(service.get_mac("uid-3"), "00:11:22:33:44:03")
        self.assertEqual(
            api.get_vm_interfaces.call_args_list,
            [mock.call("vm-3", uid="uid-3"), mock.call("vm-3", uid="uid-3")],
        )
        # Sanitized name
        sanitized = service.sanitized_name("Test VM 1")
        self.assertEqual(sanitized, "test-vm-1")
        provider_ctx.__exit__(None, None, None)

    # --- Assignment logic ---
    def test_get_and_assign(self) -> None:
        """
        Test get_and_assign logic for fixed service.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        # Assign all machines
        assigned_vms: set[str] = set()
        for _ in range(3):
            vmid = service.get_and_assign()
            self.assertIn(vmid, ["uid-3", "uid-4", "uid-5"])
            assigned_vms.add(vmid)
        self.assertEqual(assigned_vms, {"uid-3", "uid-4", "uid-5"})
        # The API is queried with the VM names, never with the UIDs
        api = typing.cast(mock.MagicMock, service.api)
        self.assertEqual({call.args[0] for call in api.get_vm_info.call_args_list}, {"vm-3", "vm-4", "vm-5"})
        # Should not assign the same again
        with service._assigned_access() as assigned:
            self.assertEqual(assigned, assigned_vms)
        # No machines left, so get_and_assign should raise a FatalError
        with self.assertRaises(FatalError) as ctx:
            service.get_and_assign()
        self.assertIn("already assigned", str(ctx.exception))
        provider_ctx.__exit__(None, None, None)

    def test_a_pool_stored_by_name_asks_to_select_it_again(self) -> None:
        """
        Machines saved as VM names cannot be matched with the UIDs the API uses now: the error says so.
        """
        provider_ctx = fixtures.patched_provider()
        provider = provider_ctx.__enter__()
        service = fixtures.create_service_fixed(provider=provider, machines=["vm-3", "vm-4"])
        with mock.patch.object(provider, "do_log"), self.assertRaises(FatalError) as ctx:
            service.get_and_assign()
        self.assertIn("select them again", str(ctx.exception))
        provider_ctx.__exit__(None, None, None)

    def test_a_failed_assignment_gives_the_machine_back(self) -> None:
        """
        The VM disappears after it was listed: the assignment fails and the reservation must not stay.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftNotFoundError("gone")
        userservice = fixtures.create_userservice_fixed(service=service)
        state = service.assign_from_assignables("uid-3", fixtures.create_user(), userservice)
        self.assertEqual(state, types.states.TaskState.ERROR)
        with service._assigned_access() as assigned:
            self.assertNotIn("uid-3", assigned)
        provider_ctx.__exit__(None, None, None)

    def test_a_failed_cleanup_keeps_the_reservation(self) -> None:
        """
        If the cleanup after a failed assignment fails too, the user service still holds the VM:
        the reservation must stay, or a second user could be given the same VM.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        userservice = fixtures.create_userservice_fixed(service=service)

        def assign_with_failed_cleanup(vmid: str) -> types.states.TaskState:
            userservice._vmid = vmid
            return types.states.TaskState.ERROR

        with mock.patch.object(userservice, "assign", side_effect=assign_with_failed_cleanup):
            state = service.assign_from_assignables("uid-3", fixtures.create_user(), userservice)
        self.assertEqual(state, types.states.TaskState.ERROR)
        with service._assigned_access() as assigned:
            self.assertIn("uid-3", assigned)
        provider_ctx.__exit__(None, None, None)

    def test_the_selector_leaves_out_the_publications(self) -> None:
        """
        Publication VMs are named uds-pub-*. Kubernetes names are lowercase, so the filter compares in lowercase.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        publication = copy.deepcopy(fixtures.VMS[2])
        publication.name = "uds-pub-web-v1"
        publication.uid = "uid-publication"
        api.list_vms.return_value = [publication, *fixtures.VMS]
        service.init_gui()
        choices = typing.cast("list[types.ui.ChoiceItem]", service.machines.gui_description().choices or [])
        offered = {str(choice.id) for choice in choices}
        self.assertNotIn("uid-publication", offered)
        self.assertIn("uid-3", offered)
        provider_ctx.__exit__(None, None, None)

    def test_a_name_is_not_a_machine_id(self) -> None:
        """
        A name saved as a machine id belongs to no VM: the lookup raises NotFound, so nothing is taken for it.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        with self.assertRaises(openshift_exceptions.OpenshiftNotFoundError):
            service.get_name("vm-3")
        provider_ctx.__exit__(None, None, None)

    def test_an_empty_selection_is_refused_before_the_machines_are_looked_up(self) -> None:
        provider_ctx = fixtures.patched_provider()
        provider = provider_ctx.__enter__()
        service = fixtures.create_service_fixed(provider=provider, machines=["uid-4"])
        with service._assigned_access() as assigned:
            assigned.add("vm-3")
        service.machines.value = []
        api = typing.cast(mock.MagicMock, service.api)
        api.list_vms.reset_mock()
        with self.assertRaises(ValidationError) as ctx:
            service.initialize({"machines": []})
        self.assertIn("at least a machine", str(ctx.exception))
        api.list_vms.assert_not_called()
        provider_ctx.__exit__(None, None, None)

    def test_reselecting_while_a_name_is_still_held_says_which_one(self) -> None:
        """
        A machine saved by name that a user service still holds cannot be dropped from the list; the error names it.
        """
        provider_ctx = fixtures.patched_provider()
        provider = provider_ctx.__enter__()
        service = fixtures.create_service_fixed(provider=provider, machines=["uid-4"])
        with service._assigned_access() as assigned:
            assigned.add("vm-3")
        with self.assertRaises(ValidationError) as ctx:
            service.initialize({"machines": ["uid-4"]})
        self.assertIn("vm-3", str(ctx.exception))
        provider_ctx.__exit__(None, None, None)

    def test_the_selector_offers_only_the_vms_that_can_start(self) -> None:
        """
        A VM in an error, paused, provisioning or terminating state would make the user wait for a start that
        fails later or never ends, so the selector leaves it out. The assignable list follows the same rule.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        offered_states = (
            openshift_types.State.STOPPED,
            openshift_types.State.SUSPENDED,
            openshift_types.State.RUNNING,
            openshift_types.State.STARTING,
            openshift_types.State.STOPPING,
            openshift_types.State.MIGRATING,
        )
        left_out_states = (
            openshift_types.State.PAUSED,
            openshift_types.State.TERMINATING,
            openshift_types.State.PROVISIONING,
            openshift_types.State.WAITING_FOR_VOLUME_BINDING,
            openshift_types.State.IMAGE_PULL_BACK_OFF,
            openshift_types.State.ERR_IMAGE_PULL,
            openshift_types.State.CRASH_LOOP_BACK_OFF,
            openshift_types.State.UNKNOWN,
            openshift_types.State.FAILED,
            openshift_types.State.ERROR,
            openshift_types.State.DATA_VOLUME_ERROR,
            openshift_types.State.ERROR_PVC_NOT_FOUND,
            openshift_types.State.ERROR_UNSCHEDULABLE,
        )
        vms = []
        for i, status in enumerate((*offered_states, *left_out_states)):
            vm = copy.deepcopy(fixtures.VMS[2])
            vm.name = f"vm-state-{i}"
            vm.uid = f"uid-state-{i}"
            vm.status = status
            vms.append(vm)
        api.list_vms.return_value = vms
        expected = {f"uid-state-{i}" for i in range(len(offered_states))}
        service.init_gui()
        choices = typing.cast("list[types.ui.ChoiceItem]", service.machines.gui_description().choices or [])
        self.assertEqual({str(choice.id) for choice in choices}, expected)
        service.machines.value = [vm.uid for vm in vms]
        self.assertEqual({str(choice.id) for choice in service.enumerate_assignables()}, expected)
        provider_ctx.__exit__(None, None, None)

    def test_the_selector_leaves_out_every_vm_uds_names(self) -> None:
        """
        Clones are named with the basename, which has no dash (UDS and three letters by default), so every
        VM whose name starts with "uds" is left out, as in the other hypervisors.
        """
        provider_ctx = fixtures.patched_provider()
        provider = provider_ctx.__enter__()
        service = fixtures.create_service_fixed(provider=provider, machines=["uid-3", "uid-clone", "uid-admin"])
        api = typing.cast(mock.MagicMock, service.api)
        clone = copy.deepcopy(fixtures.VMS[2])
        clone.name = "udsqzk00001"
        clone.uid = "uid-clone"
        upper_clone = copy.deepcopy(fixtures.VMS[2])
        upper_clone.name = "UDSQZK00002"
        upper_clone.uid = "uid-upper-clone"
        admin_vm = copy.deepcopy(fixtures.VMS[3])
        admin_vm.name = "uds-puesto-01"
        admin_vm.uid = "uid-admin"
        api.list_vms.return_value = [clone, upper_clone, admin_vm, *fixtures.VMS]
        service.init_gui()
        choices = typing.cast("list[types.ui.ChoiceItem]", service.machines.gui_description().choices or [])
        offered = {str(choice.id) for choice in choices}
        self.assertNotIn("uid-clone", offered)
        self.assertNotIn("uid-upper-clone", offered)
        self.assertNotIn("uid-admin", offered)
        self.assertIn("uid-3", offered)
        assignable = [choice.id for choice in service.enumerate_assignables()]
        self.assertEqual(assignable, ["uid-3"])
        provider_ctx.__exit__(None, None, None)

    def test_name_taken_by_another_vm_is_refused(self) -> None:
        """
        A deleted VM can leave its name to a new VM, so the UID decides which VM is used.
        """
        service, provider, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        replacement = copy.deepcopy(fixtures.VMS[2])  # vm-3, the name that is taken
        replacement.uid = "uid-replacement"
        api.get_vm_info.side_effect = lambda vm_name: (
            replacement if vm_name == "vm-3" else next(vm for vm in fixtures.VMS if vm.name == vm_name)
        )
        with self.assertRaises(openshift_exceptions.OpenshiftNotFoundError):
            service.get_ip("uid-3")
        with mock.patch.object(provider, "do_log"):  # The skipped VM is logged on the provider
            self.assertEqual(service.get_and_assign(), "uid-4")
        provider_ctx.__exit__(None, None, None)

    def test_release_twice_is_harmless(self) -> None:
        """
        An error cleanup can release a machine that was already released.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        vmid = service.get_and_assign()
        self.assertEqual(service.remove_and_free(vmid).name, "FINISHED")
        self.assertEqual(service.remove_and_free(vmid).name, "FINISHED")
        with service._assigned_access() as assigned:
            self.assertNotIn(vmid, assigned)
        provider_ctx.__exit__(None, None, None)

    def test_logout_stop_after_the_vm_was_deleted(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftNotFoundError("gone")
        service.on_logout.value = "stop"
        userservice = mock.Mock()
        userservice._vmid = "uid-3"
        userservice._name = "vm-3"
        userservice._queue = []
        service.snapshot_recovery(userservice)
        self.assertEqual(userservice._queue, [])
        provider_ctx.__exit__(None, None, None)

    def test_logout_stop_stops_a_running_vm(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        service.on_logout.value = "stop"
        userservice = mock.Mock()
        userservice._vmid = "uid-3"  # vm-3 runs in the fixtures
        userservice._name = "vm-old"  # stale: the UID decides which VM is stopped
        userservice._queue = []
        with mock.patch.object(service, "do_log"):  # The stop is logged on the service
            service.snapshot_recovery(userservice)
        self.assertEqual(userservice._queue, [types.services.Operation.NOP, types.services.Operation.SHUTDOWN])
        provider_ctx.__exit__(None, None, None)

    def test_logout_stop_also_stops_a_vm_that_is_not_off_yet(self) -> None:
        stop = [types.services.Operation.NOP, types.services.Operation.SHUTDOWN]
        cases = (
            (openshift_types.State.STARTING, stop),
            (openshift_types.State.MIGRATING, stop),
            (openshift_types.State.STOPPING, stop),
            (openshift_types.State.PAUSED, stop),
            (openshift_types.State.STOPPED, []),
        )
        for status, queue in cases:
            with self.subTest(status=status):
                service, _, provider_ctx = self._create_service_fixed_with_provider()
                try:
                    fixtures.replace_vm_info("vm-3", status=status)
                    service.on_logout.value = "stop"
                    userservice = mock.Mock()
                    userservice._vmid = "uid-3"
                    userservice._name = "vm-3"
                    userservice._queue = []
                    with mock.patch.object(service, "do_log"):
                        service.snapshot_recovery(userservice)
                    self.assertEqual(userservice._queue, queue)
                finally:
                    provider_ctx.__exit__(None, None, None)

    def test_a_running_vm_that_is_being_halted_is_not_ready(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        api.get_vm_info.side_effect = None
        halting = copy.deepcopy(fixtures.VMS[2])
        halting.status = openshift_types.State.RUNNING
        halting.run_strategy = "Halted"
        api.get_vm_info.return_value = halting
        self.assertFalse(service.is_ready("uid-3"))
        halting.run_strategy = "Always"
        self.assertTrue(service.is_ready("uid-3"))
        provider_ctx.__exit__(None, None, None)

    def test_ready_only_while_the_vm_exists_and_runs(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        # In the fixtures vm-3 runs and vm-4 is stopped
        self.assertTrue(service.is_ready("uid-3"))
        self.assertFalse(service.is_ready("uid-4"))
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftNotFoundError("gone")
        # A missing machine is an error for the userservice, not a machine that is not ready yet
        with self.assertRaises(openshift_exceptions.OpenshiftNotFoundError):
            service.is_ready("uid-3")
        provider_ctx.__exit__(None, None, None)

    def test_logout_stop_ignores_a_missing_uid(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        service.on_logout.value = "stop"
        userservice = mock.Mock()
        userservice._vmid = ""
        userservice._name = "vm-3"
        userservice._queue = []
        service.snapshot_recovery(userservice)
        self.assertEqual(userservice._queue, [])
        api.list_vms.assert_not_called()
        api.get_vm_info.assert_not_called()
        provider_ctx.__exit__(None, None, None)

    def test_set_ready_starts_a_stopped_vm(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        userservice = fixtures.create_userservice_fixed(service=service)
        userservice._vmid, userservice._name = "uid-4", "vm-4"  # stopped in the fixtures
        with mock.patch.object(api, "start_vm", return_value=True) as start_mock:
            state = userservice.set_ready()
        self.assertEqual(state, types.states.TaskState.RUNNING)
        self.assertEqual(userservice._queue, [types.services.Operation.START, types.services.Operation.FINISH])
        start_mock.assert_called_once_with("vm-4", uid="uid-4", retry_when_unanswered=True)
        provider_ctx.__exit__(None, None, None)

    def test_set_ready_of_a_deleted_vm_releases_it(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        userservice = fixtures.create_userservice_fixed(service=service)
        userservice._vmid, userservice._name = "uid-4", "vm-4"
        with service._assigned_access() as assigned:
            assigned.add("uid-4")
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftNotFoundError("gone")
        state = userservice.set_ready()
        self.assertEqual(state, types.states.TaskState.ERROR)
        self.assertEqual(userservice._vmid, "")
        with service._assigned_access() as assigned:
            self.assertNotIn("uid-4", assigned)
        provider_ctx.__exit__(None, None, None)

    def test_a_listed_vm_without_uid_is_not_a_deleted_vm(self) -> None:
        """
        A listing with a VM that has no UID is a bad answer. It does not show that the machine is gone,
        so the machine is only not ready yet.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        vm = copy.deepcopy(fixtures.VMS[2])
        userservice = fixtures.create_userservice_fixed(service=service)
        userservice._vmid, userservice._name = vm.uid, vm.name
        listed_without_uid = copy.deepcopy(vm)
        listed_without_uid.uid = ""
        api.list_vms.return_value = [listed_without_uid]
        self.assertEqual(userservice.set_ready(), types.states.TaskState.RUNNING)
        self.assertEqual(userservice._vmid, vm.uid)
        provider_ctx.__exit__(None, None, None)

    def test_a_vm_answered_without_uid_is_not_a_deleted_vm(self) -> None:
        """
        A reply for the VM with no UID is a bad answer, not a VM that changed: the machine is only not ready yet.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        vm = copy.deepcopy(fixtures.VMS[2])
        userservice = fixtures.create_userservice_fixed(service=service)
        userservice._vmid, userservice._name = vm.uid, vm.name
        api.list_vms.return_value = [vm]
        answered_without_uid = copy.deepcopy(vm)
        answered_without_uid.uid = ""
        api.get_vm_info.side_effect = lambda *args, **kwargs: answered_without_uid
        self.assertEqual(userservice.set_ready(), types.states.TaskState.RUNNING)
        self.assertEqual(userservice._vmid, vm.uid)
        provider_ctx.__exit__(None, None, None)

    def test_a_failing_listing_stops_the_selection_at_once(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        service.machines.value = ["uid-1", "uid-2", "uid-3"]
        api.list_vms.side_effect = openshift_exceptions.OpenshiftConnectionError("no answer")
        with mock.patch.object(OpenshiftProvider, "do_log"), self.assertRaises(FatalError):
            service.get_and_assign()
        self.assertEqual(api.list_vms.call_count, 1)
        provider_ctx.__exit__(None, None, None)

    def test_a_selection_lists_the_machines_once(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        service.machines.value = ["uid-1", "uid-2", "uid-3"]
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftConnectionError("no answer")
        with mock.patch.object(OpenshiftProvider, "do_log"), self.assertRaises(FatalError):
            service.get_and_assign()
        self.assertEqual(api.list_vms.call_count, 1)
        provider_ctx.__exit__(None, None, None)

    def test_remove_and_free(self) -> None:
        """
        Test remove_and_free logic for fixed service.
        """
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        vmid = service.get_and_assign()
        result = service.remove_and_free(vmid)
        self.assertEqual(result.name, "FINISHED")
        with service._assigned_access() as assigned:
            self.assertNotIn(vmid, assigned)
        provider_ctx.__exit__(None, None, None)

    def test_an_api_that_gives_no_answer_is_not_a_ready_machine(self) -> None:
        service, _, provider_ctx = self._create_service_fixed_with_provider()
        api = typing.cast(mock.MagicMock, service.api)
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftConnectionError("no answer")
        # Not ready: the assignation starts the machine, and that start waits for the API
        self.assertFalse(service.is_ready("uid-3"))
        api.get_vm_info.side_effect = openshift_exceptions.OpenshiftAuthError("expired")
        with self.assertRaises(openshift_exceptions.OpenshiftAuthError):
            service.is_ready("uid-3")
        provider_ctx.__exit__(None, None, None)
