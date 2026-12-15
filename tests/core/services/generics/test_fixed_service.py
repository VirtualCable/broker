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
Authot: Adolfo Gómez, dkmaster at dkmon dot com
"""

import dataclasses
import typing

from unittest import mock

from uds import models
from uds.core import exceptions, types
from uds.core.services.generics.fixed import service as service_fixed

from ....utils.helpers import limited_iterator
from ....utils.test import UDSTestCase
from . import fixtures


@dataclasses.dataclass
class FixedServiceIterationInfo:
    queue: list[types.services.Operation]
    service_calls: list[mock._Call] = dataclasses.field(default_factory=list[mock._Call])
    user_service_calls: list[mock._Call] = dataclasses.field(default_factory=list[mock._Call])
    state: str = types.states.TaskState.RUNNING

    def __mul__(self, other: int) -> list["FixedServiceIterationInfo"]:
        return [self] * other


EXPECTED_DEPLOY_ITERATIONS_INFO: typing.Final[list[FixedServiceIterationInfo]] = [
    # Initial state for queue
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.CREATE,
            types.services.Operation.SNAPSHOT_CREATE,
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        service_calls=[
            mock.call.get_and_assign_machine(),
            mock.call.get_first_network_mac("assigned"),
            mock.call.get_machine_name("assigned"),
        ],
    ),
    # Machine has no snapshot, and it's running, try to stop
    # (this is what our testing example does, but maybe it's not the best approach for all services)
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.NOP,
            types.services.Operation.STOP,
            types.services.Operation.SNAPSHOT_CREATE,
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        service_calls=[
            mock.call.snapshot_creation(mock.ANY),
        ],
    ),
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.STOP,
            types.services.Operation.SNAPSHOT_CREATE,
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        user_service_calls=[mock.call.op_stop()],
    ),
    # The current operation is snapshot, so check previous operation (Finished) and then process snapshot
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.SNAPSHOT_CREATE,
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        service_calls=[
            mock.call.snapshot_creation(mock.ANY),
        ],
        user_service_calls=[mock.call.op_stop_checker()],
    ),
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        user_service_calls=[mock.call.db_obj()],
    ),
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ],
        user_service_calls=[mock.call.op_start()],
    ),
    # When in queue is only finish, it's the last iteration
    # (or if queue is empty, but that's not the case here)
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.FINISH,
        ],
        user_service_calls=[mock.call.op_start_checker()],
        state=types.states.TaskState.FINISHED,
    ),
]

EXPECTED_REMOVAL_ITERATIONS_INFO: typing.Final[list[FixedServiceIterationInfo]] = [
    # Snapshot is recovered BEFORE returning the machine to the pool (DELETE),
    # so the machine is never assignable while still dirty
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.SNAPSHOT_RECOVER,
            types.services.Operation.DELETE,
            types.services.Operation.FINISH,
        ],
        service_calls=[mock.call.snapshot_recovery(mock.ANY)],
    ),
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.DELETE,
            types.services.Operation.FINISH,
        ],
        service_calls=[mock.call.remove_and_free_machine("assigned")],
    ),
    FixedServiceIterationInfo(
        queue=[
            types.services.Operation.FINISH,
        ],
        state=types.states.TaskState.FINISHED,
    ),
]


class FixedServiceTest(UDSTestCase):
    def create_elements(
        self,
    ) -> tuple[
        "fixtures.FixedTestingProvider", "fixtures.FixedTestingService", "fixtures.FixedTestingUserService"
    ]:
        provider = fixtures.create_fixed_provider()
        service = fixtures.create_fixed_service(provider=provider)
        user_service = fixtures.create_fixed_user_service(service=service)
        return provider, service, user_service

    def check_iterations(
        self,
        service: "fixtures.FixedTestingService",
        userservice: "fixtures.FixedTestingUserService",
        iterations: list[FixedServiceIterationInfo],
        removal: bool,
    ) -> None:
        first: bool = True

        for num, iteration in enumerate(iterations, start=1):
            # Clear mocks
            service.mock.reset_mock()
            userservice.mock.reset_mock()

            userservice.unmarshal(userservice.marshal())  # As done by worker, to simulate the step-by-step

            if first:  # First iteration is call for deploy
                if not removal:
                    state = userservice.deploy_for_user(models.User())
                else:
                    state = userservice.destroy()
                first = False
            else:
                state = userservice.check_state()
            self.assertEqual(state, iteration.state, f"Iteration {iteration} {state}")
            # Assert queues are the same, and if not, show the difference ONLY
            diff = [x for x in iteration.queue if x not in userservice._queue]
            self.assertEqual(
                userservice._queue,
                iteration.queue,
                f"Iteration {num} {iteration} {diff}",
            )
            diff_mock_calls = [x for x in iteration.service_calls if x not in service.mock.mock_calls]
            self.assertEqual(
                service.mock.mock_calls,
                iteration.service_calls,
                f"Iteration {num} {iteration} {diff_mock_calls}",
            )
            diff_mock_calls = [x for x in iteration.user_service_calls if x not in userservice.mock.mock_calls]
            self.assertEqual(
                userservice.mock.mock_calls,
                iteration.user_service_calls,
                f"Iteration {num} {iteration} {diff_mock_calls}",
            )

    def deploy_service(
        self,
        service: "fixtures.FixedTestingService",
        userservice: "fixtures.FixedTestingUserService",
        max_iterations: int = 100,
    ) -> None:
        if userservice.deploy_for_user(models.User()) != types.states.TaskState.FINISHED:
            state = types.states.TaskState.RUNNING
            for _counter in limited_iterator(
                lambda: state == types.states.TaskState.RUNNING, limit=max_iterations
            ):
                userservice.unmarshal(userservice.marshal())  # As done by worker, to simulate the step-by-step
                state = userservice.check_state()

        # Clear mocks
        service.mock.reset_mock()
        userservice.mock.reset_mock()

    def test_service_deploy(self) -> None:
        _prov, service, userservice = self.create_elements()
        self.check_iterations(service, userservice, EXPECTED_DEPLOY_ITERATIONS_INFO, removal=False)

    def test_assign_from_assignables(self) -> None:
        _prov, service, _userservice = self.create_elements()
        service.machines.value = ["m1", "m2"]
        userservice_instance = mock.MagicMock()
        userservice_instance.assign.return_value = types.states.TaskState.FINISHED

        self.assertEqual(
            service_fixed.FixedService.assign_from_assignables(
                service, "m1", models.User(), userservice_instance
            ),
            types.states.TaskState.FINISHED,
        )
        userservice_instance.assign.assert_called_once_with("m1")
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), {"m1"})

        # Already assigned machine is rejected
        userservice_instance.error.return_value = types.states.TaskState.ERROR
        self.assertEqual(
            service_fixed.FixedService.assign_from_assignables(
                service, "m1", models.User(), userservice_instance
            ),
            types.states.TaskState.ERROR,
        )
        userservice_instance.error.assert_called_once()

        # Machine not in the configured machines list is rejected
        userservice_instance.error.reset_mock()
        self.assertEqual(
            service_fixed.FixedService.assign_from_assignables(
                service, "unknown", models.User(), userservice_instance
            ),
            types.states.TaskState.ERROR,
        )
        userservice_instance.error.assert_called_once()

    def test_assign_from_assignables_error_returns_machine_to_pool(self) -> None:
        _prov, service, userservice = self.create_elements()
        service.machines.value = ["m1"]

        def _remove_and_free(vmid: str) -> types.states.TaskState:
            return service_fixed.FixedService.remove_and_free(service, vmid)

        with (
            mock.patch.object(service, "get_mac", side_effect=Exception("Create failed")),
            mock.patch.object(service, "remove_and_free", side_effect=_remove_and_free),
        ):
            state = service_fixed.FixedService.assign_from_assignables(
                service, "m1", models.User(), userservice
            )

        self.assertEqual(state, types.states.TaskState.ERROR)
        self.assertEqual(userservice.error_reason(), "Create failed")
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), set())

    def test_assign_from_assignables_exception_rolls_back(self) -> None:
        _prov, service, _userservice = self.create_elements()
        service.machines.value = ["m1"]
        userservice_instance = mock.MagicMock()
        userservice_instance.assign.side_effect = RuntimeError("Boom")

        with self.assertRaisesRegex(RuntimeError, "Boom"):
            service_fixed.FixedService.assign_from_assignables(
                service, "m1", models.User(), userservice_instance
            )

        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), set())

    def test_assign_from_assignables_exception_after_error_does_not_mask(self) -> None:
        _prov, service, _userservice = self.create_elements()
        service.machines.value = ["m1"]
        userservice_instance = mock.MagicMock()

        def _fail(vmid: str) -> types.states.TaskState:
            service_fixed.FixedService.remove_and_free(service, vmid)
            raise RuntimeError("Boom")

        userservice_instance.assign.side_effect = _fail

        with self.assertRaisesRegex(RuntimeError, "Boom"):
            service_fixed.FixedService.assign_from_assignables(
                service, "m1", models.User(), userservice_instance
            )

        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), set())

    def test_service_deploy_no_machine(self) -> None:
        _prov, service, userservice = self.create_elements()
        service.available_machines_number = 2
        self.deploy_service(service, userservice)  # Should be deployed without issues
        self.deploy_service(service, userservice)  # Should be deployed without issues, 2nd time
        # And now, should fail to deploy again
        self.assertRaises(Exception, self.deploy_service, service, userservice)

    def test_service_removal(self) -> None:
        _prov, service, userservice = self.create_elements()

        # Ensure fully deployed state for userservice
        self.deploy_service(service, userservice)

        # Userservice is in deployed state, so we can remove it
        self.check_iterations(service, userservice, EXPECTED_REMOVAL_ITERATIONS_INFO, removal=True)

    def test_service_set_ready(self) -> None:
        _prov, service, userservice = self.create_elements()
        self.deploy_service(service, userservice)
        # Call for set_ready
        self.assertEqual(userservice.set_ready(), types.states.TaskState.FINISHED)
        # is_ready should have been called
        service.mock.is_ready.assert_called_once()

    def test_service_random_machine_list(self) -> None:
        _prov, service, _userservice = self.create_elements()
        service.machines.value = [f"machine{i}" for i in range(10)]
        for randomized in (True, False):
            service.randomize.value = randomized
            machines_list = service.sorted_assignables_list()
            if randomized:
                self.assertNotEqual(machines_list, service.machines.value)
                self.assertEqual(len(service.machines.value), len(machines_list))
                self.assertEqual(sorted(service.machines.value), sorted(machines_list))
            else:
                self.assertEqual(machines_list, service.machines.value)

    def test_service_error_on_set_ready(self) -> None:
        # Fixed machines are never "maintained on error": on error they are marked
        # as errored, recovered and returned to the pool only if recovery succeeded
        _prov, service, userservice = self.create_elements()
        service.machines.value = [f"machine{i}" for i in range(10)]
        self.deploy_service(service, userservice)
        self.assertEqual(userservice.check_state(), types.states.TaskState.FINISHED)

        # Now, ensure that we will raise an exception, overriding is_ready of service
        service.mock.reset_mock()  # Class-level mock shared between tests
        service.is_ready = mock.MagicMock(side_effect=Exception("Error"))
        self.assertEqual(userservice.set_ready(), types.states.TaskState.ERROR)
        self.assertEqual(userservice.error_reason(), "Error on set_ready: Error")
        service.mock.snapshot_recovery.assert_called_once()
        service.mock.remove_and_free_machine.assert_called_once()

    def test_userservice_error_no_vmid(self) -> None:
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        # Force failure
        # patch userservice op_start_checker to raise an exception
        with mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = ""
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice.error_reason(), "Error")
        service.mock.remove_and_free_machine.assert_not_called()
        service.mock.snapshot_recovery.assert_not_called()

    def test_userservice_error_recovers_then_frees(self) -> None:
        # On error, the snapshot is recovered BEFORE returning the machine to the pool,
        # so it is never assignable while still dirty
        _prov, service, userservice = self.create_elements()

        calls: list[str] = []

        def _recover(**kwargs: typing.Any) -> None:
            calls.append("recover")

        def _free(vmid: str) -> None:
            calls.append("free")

        with (
            mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")),
            mock.patch.object(service, "snapshot_recovery", side_effect=_recover),
            mock.patch.object(service, "remove_and_free", side_effect=_free),
        ):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = "vmid"
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice._queue, [types.services.Operation.ERROR])
            self.assertEqual(userservice.error_reason(), "Error")
            self.assertEqual(calls, ["recover", "free"])
            self.assertEqual(userservice._vmid, "")

    def test_userservice_error_recovery_failure_keeps_machine_out_of_pool(self) -> None:
        # If the snapshot recovery fails, the machine is NOT returned to the pool:
        # it stays assigned (out of circulation) and an admin must add it back manually
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        with (
            mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")),
            mock.patch.object(service, "snapshot_recovery", side_effect=Exception("RecoverError")),
        ):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = "vmid"
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice.error_reason(), "Error")
            service.mock.remove_and_free_machine.assert_not_called()
            self.assertEqual(userservice._vmid, "vmid")

    def test_snapshot_recover_failure_marks_machine_broken(self) -> None:
        # When the recovery fails while RETURNING the machine to the pool (queue
        # head is SNAPSHOT_RECOVER), the machine stays assigned (never re-used
        # dirty) and is additionally flagged as broken in the service storage
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        with mock.patch.object(service, "snapshot_recovery", side_effect=Exception("RecoverError")):
            userservice._queue = [types.services.Operation.SNAPSHOT_RECOVER, types.services.Operation.DELETE]
            userservice._vmid = "vmid"
            state = userservice._execute_queue()
            self.assertEqual(state, types.states.TaskState.ERROR)

        with service.storage.as_dict() as d:
            broken = d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())
        self.assertEqual(set(broken), {"vmid"})
        # The machine is NOT returned to the pool
        service.mock.remove_and_free_machine.assert_not_called()
        self.assertEqual(userservice._vmid, "vmid")

    def test_error_in_other_phases_does_not_mark_broken(self) -> None:
        # A failure in a phase other than snapshot recovery (e.g. a creation
        # checker) that also fails to recover is NOT the "unusable machine"
        # case: the machine is not flagged broken
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        with (
            mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")),
            mock.patch.object(service, "snapshot_recovery", side_effect=Exception("RecoverError")),
        ):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = "vmid"
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)

        with service.storage.as_dict() as d:
            broken = d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())
        self.assertEqual(set(broken), set())

    def test_error_during_snapshot_recover_does_not_retry_recovery(self) -> None:
        # Services that park on failed recovery (Proxmox, Xen): a failed restore task reports through
        # error() while the queue head is still SNAPSHOT_RECOVER. Park the machine, start no new restore.
        _prov, service, userservice = self.create_elements()
        service.parks_machine_on_failed_recovery = True
        service.mock.reset_mock()
        with mock.patch.object(service, "snapshot_recovery", side_effect=Exception("RecoverError")) as recovery:
            userservice._queue = [types.services.Operation.SNAPSHOT_RECOVER, types.services.Operation.DELETE]
            userservice._vmid = "vmid"
            state = userservice.error("Restore task failed")
        self.assertEqual(state, types.states.TaskState.ERROR)
        recovery.assert_not_called()
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())), {"vmid"})
        service.mock.remove_and_free_machine.assert_not_called()
        self.assertEqual(userservice._vmid, "vmid")

    def test_error_in_other_phases_with_failed_recovery_parks_when_flagged(self) -> None:
        # Services that park on failed recovery (Proxmox, Xen): a failure in another phase whose
        # snapshot recovery also fails leaves the machine assigned and flagged broken.
        _prov, service, userservice = self.create_elements()
        service.parks_machine_on_failed_recovery = True
        service.mock.reset_mock()  # Class-level mock shared between tests

        with (
            mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")),
            mock.patch.object(service, "snapshot_recovery", side_effect=Exception("RecoverError")),
        ):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = "vmid"
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)

        with service.storage.as_dict() as d:
            broken = d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())
        self.assertEqual(set(broken), {"vmid"})
        service.mock.remove_and_free_machine.assert_not_called()
        self.assertEqual(userservice._vmid, "vmid")

    def test_initialize_parking_rules(self) -> None:
        # Broken machines: keeping them in the list on the next admin edit is
        # the "bring it back" signal (cleared, assignable again); removing them
        # from the list forgets them entirely.  Truly assigned machines (not
        # broken) can never be removed.
        _prov, service, _userservice = self.create_elements()
        service.machines.value = ["m1", "m2", "m3"]

        with service.storage.as_dict(atomic=True) as d:
            d[service_fixed.ASSIGNED_VMS_STORAGE_KEY] = {"m1", "m2"}  # m2 broken and parked, m1 really assigned
            d[service_fixed.BROKEN_VMS_STORAGE_KEY] = {"m2"}

        # Removing a really-assigned machine is still refused
        service.machines.value = ["m2", "m3"]
        with self.assertRaises(exceptions.ui.ValidationError):
            service.initialize({"machines": "m2,m3"})
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), {"m1", "m2"})

        # Editing with the broken machine kept: rehabilitated (unparked)
        service.machines.value = ["m1", "m2", "m3"]
        service.initialize({"machines": "m1,m2,m3"})
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), {"m1"})
            self.assertEqual(set(d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())), set())

        # And removing it from the list forgets it (no exception)
        with service.storage.as_dict(atomic=True) as d:
            d[service_fixed.ASSIGNED_VMS_STORAGE_KEY] = {"m1", "m3"}
            d[service_fixed.BROKEN_VMS_STORAGE_KEY] = {"m3"}
        service.machines.value = ["m1"]
        service.initialize({"machines": "m1"})
        with service.storage.as_dict() as d:
            self.assertEqual(set(d.get(service_fixed.ASSIGNED_VMS_STORAGE_KEY, set())), {"m1"})
            self.assertEqual(set(d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())), set())

        # Truly assigned cannot be removed either (m1 still assigned)
        service.machines.value = ["m3"]
        with self.assertRaises(exceptions.ui.ValidationError):
            service.initialize({"machines": "m3"})

    def test_userservice_error_free_failure_is_error(self) -> None:
        # If returning the machine to the pool fails, ERROR is returned and the
        # machine stays out of the pool (admin must add it back manually)
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        with (
            mock.patch.object(userservice, "op_start_checker", side_effect=Exception("Error")),
            mock.patch.object(service, "remove_and_free", side_effect=Exception("FreeError")),
        ):
            userservice._queue = [types.services.Operation.START]
            userservice._vmid = "vmid"
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice.error_reason(), "Error")
            service.mock.snapshot_recovery.assert_called_once()

    def test_userservice_destroy_delete_failure_is_error(self) -> None:
        # During an intentional removal, if returning the machine to the pool fails,
        # ERROR is returned: the machine is recovered but stays out of the pool
        _prov, service, userservice = self.create_elements()
        service.mock.reset_mock()  # Class-level mock shared between tests

        userservice._vmid = "vmid"
        with mock.patch.object(service, "remove_and_free", side_effect=Exception("Error")):
            # destroy() runs SNAPSHOT_RECOVER first (RUNNING), then the checker
            # advances to DELETE, that will raise: ERROR, machine out of the pool
            self.assertEqual(userservice.destroy(), types.states.TaskState.RUNNING)
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice._queue, [types.services.Operation.ERROR])
            service.mock.snapshot_recovery.assert_called()

    def test_userservice_max_retries_executor(self) -> None:
        _prov, _service, userservice = self.create_elements()
        # Patch userservice op_start to call retry_later()
        with mock.patch.object(userservice, "op_start", side_effect=userservice.retry_later):
            userservice._queue = [
                types.services.Operation.NOP,
                types.services.Operation.START,
                types.services.Operation.START,
                types.services.Operation.FINISH,
            ]

            fixtures.FixedTestingUserService.max_retries = 5

            state = types.states.TaskState.RUNNING
            counter = 0
            for counter in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                if counter == 5:
                    # Replace the first item in queue to NOP, so next check will fail
                    userservice._queue[0] = types.services.Operation.NOP
                userservice.unmarshal(userservice.marshal())  # As done by worker, to simulate the step-by-step
                state = userservice.check_state()

            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice.error_reason(), "Max retries reached")
            self.assertEqual(
                counter, 11
            )  # 4 retries + 5 retries after reset + 1 of the reset itself + 1 of initial NOP

    def test_userservice_max_retries_checker(self) -> None:
        _prov, _service, userservice = self.create_elements()
        # Patch userservice op_start to call retry_later()
        with mock.patch.object(userservice, "op_start_checker", side_effect=userservice.retry_later):
            userservice._queue = [
                types.services.Operation.START,
                types.services.Operation.START,
                types.services.Operation.FINISH,
            ]

            fixtures.FixedTestingUserService.max_retries = 5

            state = types.states.TaskState.RUNNING
            counter = 0
            for counter in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                if counter == 4:
                    # Replace the first item in queue to NOP, so next check will fail
                    userservice._queue[0] = types.services.Operation.NOP
                userservice.unmarshal(userservice.marshal())  # As done by worker, to simulate the step-by-step
                state = userservice.check_state()

            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertIsInstance(userservice.error_reason(), str)
            self.assertEqual(counter, 10)  # 4 retries + 5 retries after reset + 1 of the reset itself
