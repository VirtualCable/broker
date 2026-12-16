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

# Tests read private state on purpose; test names say what they check
# pylint: disable=protected-access,missing-function-docstring

import collections.abc
import typing
from unittest import mock

from tests.utils.test import UDSTransactionTestCase
from uds.core import exceptions
from uds.core import types
from uds.core.services.generics.fixed import service as fixed_service
from uds.services.LXD import service_fixed
from uds.services.LXD.lxd import client
from uds.services.LXD.lxd import exceptions as lxd_exceptions
from uds.services.LXD.lxd import types as lxd_types

from . import fixtures

TaskState = types.states.TaskState


class TestLXDServiceFixed(UDSTransactionTestCase):
    """
    Fixed machines: assignment, machine data and the user service.
    """

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.provider, self.fake, self.api = fixtures.patched_setup()
        self.service = fixtures.create_service_fixed(self.provider)

    def test_init_gui(self) -> None:
        self.fake.instances["uds-x"] = fixtures._instance(
            "uds-x", lxd_types.InstanceStatus.RUNNING, client.CLONE_DESCRIPTION
        )
        self.service.init_gui()
        self.assertEqual(
            fixtures.choice_ids(self.service.machines),
            ["fixed-1", "fixed-2", "tpl-ubuntu"],
        )
        self.fake.down = True
        with self.assertLogs("uds.services.LXD.service_fixed", level="WARNING"):
            self.service.init_gui()

    def test_assignment(self) -> None:
        self.assertEqual(
            [c.id for c in self.service.enumerate_assignables()],
            ["fixed-1", "fixed-2"],
        )
        self.assertEqual(self.service.get_and_assign(), "fixed-1")
        self.assertEqual(self.service.get_and_assign(), "fixed-2")
        with self.assertRaises(exceptions.services.generics.FatalError):
            self.service.get_and_assign()
        self.service.remove_and_free("fixed-1")
        self.assertEqual(self.service.get_and_assign(), "fixed-1")

    def test_missing_machines_are_not_assigned(self) -> None:
        del self.fake.instances["fixed-1"]
        self.assertEqual([c.id for c in self.service.enumerate_assignables()], ["fixed-2"])
        self.assertEqual(self.service.get_and_assign(), "fixed-2")
        self.fake.down = True
        with self.assertRaises(exceptions.services.generics.FatalError):
            self.service.get_and_assign()

    def test_machine_data(self) -> None:
        self.fake.addresses["fixed-2"] = "192.0.2.12"
        self.assertEqual(self.service.get_mac("fixed-2"), "00:16:3e:aa:00:03")
        self.assertEqual(self.service.get_ip("fixed-2"), "192.0.2.12")
        self.assertEqual(self.service.get_name("fixed-2"), "fixed-2")
        self.assertTrue(self.service.is_ready("fixed-2"))
        self.assertFalse(self.service.is_ready("fixed-1"))
        self.assertTrue(self.service.is_available())

    def test_userservice_start_and_stop(self) -> None:
        userservice = fixtures.create_userservice_fixed(self.service)
        userservice._vmid = "fixed-1"
        userservice.op_start()
        self.fake.complete_all()
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        userservice.op_start()  # Running: nothing
        self.assertEqual(self.api.start.call_count, 1)
        userservice.op_stop()
        self.api.stop.assert_called_once_with("fixed-1", force=False)
        userservice.op_stop()
        self.assertEqual(self.api.stop.call_count, 1)

    def test_userservice_retries_when_unreachable(self) -> None:
        """
        A start that cannot be sent is retried by its checker (see submission.py), never
        returning FINISHED with the START still queued.
        """
        userservice = fixtures.create_userservice_fixed(self.service)
        userservice._vmid = "fixed-1"
        userservice._queue = [
            types.services.Operation.NOP,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ]
        self.fake.down = True
        for _ in range(3):
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
            self.assertEqual(userservice._current_op(), types.services.Operation.START)
        self.fake.down = False
        self.assertEqual(_run(userservice, TaskState.RUNNING, self.fake), TaskState.FINISHED)
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        self.assertIs(userservice.service(), self.service)
        # The same for a stop
        userservice._queue = [
            types.services.Operation.NOP,
            types.services.Operation.STOP,
            types.services.Operation.FINISH,
        ]
        self.fake.down = True
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(userservice._current_op(), types.services.Operation.STOP)
        self.fake.down = False
        self.assertEqual(_run(userservice, TaskState.RUNNING, self.fake), TaskState.FINISHED)
        self.assertTrue(self.fake.instances["fixed-1"].status.is_stopped())

    def test_full_assignment_flow(self) -> None:
        userservice = fixtures.create_userservice_fixed(self.service)
        # Token processing reads the user service database row (core, not LXD)
        self.enterContext(mock.patch.object(userservice, "op_process_token"))
        state = userservice.deploy_for_user(mock.MagicMock())
        for _ in range(10):
            if state != TaskState.RUNNING:
                break
            self.fake.complete_all()
            state = userservice.check_state()
        self.assertEqual(state, TaskState.FINISHED, userservice._queue)
        self.assertEqual(userservice._vmid, "fixed-1")
        self.assertEqual(userservice.get_unique_id(), "00:16:3e:aa:00:02")
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        state = userservice.destroy()
        for _ in range(10):
            if state != TaskState.RUNNING:
                break
            state = userservice.check_state()
        self.assertEqual(state, TaskState.FINISHED)
        self.assertIn("fixed-1", self.fake.instances)  # Fixed instances are kept
        self.assertIn("fixed-1", [c.id for c in self.service.enumerate_assignables()])


def _run(userservice: typing.Any, state: TaskState, fake: typing.Any) -> TaskState:
    """
    Calls check_state() while RUNNING, as the core's op checker does. Fails the test on a FINISHED
    with operations still queued, which the core's executor path returns after a RetryableError and
    the op checker takes as the end of the operation.
    """
    end = (types.services.Operation.FINISH, types.services.Operation.ERROR)
    for _ in range(20):
        if state == TaskState.FINISHED and userservice._current_op() not in end:
            raise AssertionError(f"FINISHED returned with {userservice._queue} still queued")
        if state != TaskState.RUNNING:
            break
        fake.complete_all()
        state = userservice.check_state()
    return state


class TestLXDServiceFixedSnapshots(UDSTransactionTestCase):
    """
    "Use snapshots": the snapshot is taken on the first assignment, and each release stops and
    restores the instance (SNAPSHOT_RECOVER) before freeing it (DELETE). A release that cannot
    restore it leaves the machine parked.
    """

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.provider, self.fake, self.api = fixtures.patched_setup()
        self.service = fixtures.create_service_fixed(self.provider, use_snapshots=True)
        self.fake.disks["fixed-1"] = "actor: master token"
        self.fake.async_stops = True
        # The service's log is a database row (core, not LXD)
        self.service_log = self.enterContext(
            mock.patch.object(service_fixed.LXDServiceFixed, "do_log"),
        )

    def _userservice(self) -> typing.Any:
        userservice = fixtures.create_userservice_fixed(self.service)
        # Token processing reads the user service database row (core, not LXD)
        self.enterContext(mock.patch.object(userservice, "op_process_token"))
        return userservice

    def _assign(self) -> typing.Any:
        userservice = self._userservice()
        state = _run(userservice, userservice.deploy_for_user(mock.MagicMock()), self.fake)
        self.assertEqual(state, TaskState.FINISHED, userservice._queue)
        return userservice

    def _release(self, userservice: typing.Any) -> None:
        self.assertEqual(_run(userservice, userservice.destroy(), self.fake), TaskState.FINISHED)

    def _free(self) -> list[str]:
        with self.service._assigned_access() as assigned:
            return [m for m in ("fixed-1", "fixed-2") if m not in assigned]

    def _broken(self) -> set[str]:
        with self.service.storage.as_dict() as data:
            return set(data.get(fixed_service.BROKEN_VMS_STORAGE_KEY, set()))

    def _release_parked(self, userservice: typing.Any) -> str:
        """
        Releases the user service when the restore cannot be confirmed. The release fails and the
        core parks the machine (kept assigned, marked broken) and logs it on the service.
        """
        state = _run(userservice, userservice.destroy(), self.fake)
        self.assertEqual(state, TaskState.ERROR)
        self.assertNotIn("fixed-1", self._free())
        self.assertEqual(self._broken(), {"fixed-1"})
        level, message = self.service_log.call_args.args
        self.assertEqual(level, types.log.LogLevel.ERROR)
        self.assertIn("Machine fixed-1 parked after failed snapshot recovery", message)
        return userservice.error_reason()

    def _admin_release(self) -> None:
        """
        Saves the service's machines unchanged, as an administrator does after restoring the
        snapshot in LXD, which brings the parked machine back.
        """
        self.service.initialize({"machines": self.service.machines.as_list()})
        self.assertEqual(self._broken(), set())
        self.assertIn("fixed-1", [c.id for c in self.service.enumerate_assignables()])

    def test_field_is_offered(self) -> None:
        self.assertTrue(self.service.has_field("use_snapshots"))
        self.assertFalse(fixtures.create_service_fixed(self.provider).use_snapshots.as_bool())

    def test_two_users_one_after_the_other(self) -> None:
        """
        User A gets the machine and the snapshot is taken. Once A is released (stopped and
        restored), user B gets the same machine with the actor state of the snapshot.
        """
        first = self._assign()
        self.assertEqual(first._vmid, "fixed-1")
        self.assertEqual(self.fake.snapshots["fixed-1"], {"uds-snapshot": "actor: master token"})
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        self.fake.disks["fixed-1"] = "actor: own token of A"
        self._release(first)
        self.assertTrue(self.fake.instances["fixed-1"].status.is_stopped())
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")
        second = self._assign()
        self.assertEqual(second._vmid, "fixed-1")
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        self.assertEqual(self.api.create_snapshot.call_count, 1)  # Taken once, then reused
        self.assertEqual(self.api.restore_snapshot.call_count, 1)
        self.api.stop.assert_called_once_with("fixed-1", force=True)

    def test_machine_is_freed_only_once_restored(self) -> None:
        """
        Nobody gets the machine while it is being stopped and restored, because SNAPSHOT_RECOVER
        runs before DELETE frees it.
        """
        first = self._assign()
        self.fake.disks["fixed-1"] = "actor: own token of A"
        self.fake.polls = 2
        state = first.destroy()
        for _ in range(3):  # Not free while the stop and restore run
            self.assertEqual(state, TaskState.RUNNING)
            self.assertNotIn("fixed-1", self._free())
            self.assertEqual(first._current_op(), types.services.Operation.SNAPSHOT_RECOVER)
            state = first.check_state()
        self.assertEqual(self.service.get_and_assign(), "fixed-2")  # Another user meanwhile
        state = _run(first, state, self.fake)
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")
        self.assertIn("fixed-1", self._free())

    def test_release_of_a_stopped_machine_restores_directly(self) -> None:
        userservice = self._assign()
        self.fake.instances["fixed-1"].status = lxd_types.InstanceStatus.STOPPED
        self.fake.disks["fixed-1"] = "changed"
        self._release(userservice)
        self.api.stop.assert_not_called()
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")

    def test_without_snapshots_nothing_is_taken_or_restored(self) -> None:
        self.service = fixtures.create_service_fixed(self.provider)
        self._release(self._assign())
        self.api.create_snapshot.assert_not_called()
        self.api.restore_snapshot.assert_not_called()
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())  # Kept as is
        self.assertIn("fixed-1", self._free())

    def test_without_a_snapshot_the_machine_is_freed_with_a_warning(self) -> None:
        userservice = self._assign()
        self.fake.snapshots.clear()  # Removed by an administrator, nothing to restore
        with self.assertLogs("uds.services.LXD.deployment_fixed", level="WARNING") as logs:
            self._release(userservice)
        self.assertIn("no snapshot uds-snapshot: freed without restore", "\n".join(logs.output))
        self.api.restore_snapshot.assert_not_called()
        self.assertIn("fixed-1", self._free())

    def test_a_refused_snapshot_fails_the_assignment(self) -> None:
        """
        With "Use snapshots", no user gets a machine whose snapshot could not be taken.
        """
        failed = lxd_types.Operation(id="op-f", status=lxd_types.OperationStatus.FAILURE, err="no")
        refusal = lxd_exceptions.LXDError("Forbidden", 403)

        def answered_failed(*_args: typing.Any) -> typing.Any:
            return failed

        def in_background(name: str, snapshot: str) -> typing.Any:
            del snapshot
            return self.fake._operation(name, lambda: "refused")

        def not_taken(*_args: typing.Any) -> typing.Any:
            return lxd_types.Operation(status=lxd_types.OperationStatus.SUCCESS)

        cases: dict[str, tuple[str, typing.Any, str]] = {
            "refused": ("create_snapshot", refusal, "Forbidden"),
            "answered failed": ("create_snapshot", answered_failed, "no"),
            "fails in the background": ("create_snapshot", in_background, "refused"),
            "not there once taken": ("create_snapshot", not_taken, "not found once taken"),
            "snapshot list refused": ("snapshot_names", refusal, "Forbidden"),
            "operation unreadable": ("get_operation", refusal, "Forbidden"),
        }
        self.fake.polls = 2
        for case, (method, effect, detail) in cases.items():
            with self.subTest(case), mock.patch.object(self.api, method, side_effect=effect):
                self.fake.snapshots.clear()
                userservice = self._userservice()
                state = _run(userservice, userservice.deploy_for_user(mock.MagicMock()), self.fake)
                self.assertEqual(state, TaskState.ERROR)
                reason = userservice.error_reason()
                self.assertIn("Snapshot uds-snapshot of fixed-1 not taken", reason)
                self.assertIn(detail, reason)
                self.assertEqual(self._free(), ["fixed-1", "fixed-2"])  # Freed, the user never had it
                self.assertEqual(self._broken(), set())

    def test_transient_errors_wait_and_retry(self) -> None:
        userservice = self._assign()
        self.fake.disks["fixed-1"] = "changed"
        self.fake.polls = 3
        state = userservice.destroy()  # Forced stop submitted
        self.fake.down = True
        for _ in range(3):  # Neither done nor freed while LXD is unreachable
            state = userservice.check_state()
            self.assertEqual(state, TaskState.RUNNING)
            self.assertNotIn("fixed-1", self._free())
        self.fake.down = False
        with mock.patch.object(
            self.api,
            "restore_snapshot",
            side_effect=lxd_exceptions.LXDConnectionError("unreachable"),
        ):
            self.fake.complete_all()
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)  # Restore retried
        self.assertEqual(_run(userservice, state, self.fake), TaskState.FINISHED)
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")

    def test_release_while_lxd_is_unreachable_is_finished_by_the_checker(self) -> None:
        """
        When SNAPSHOT_RECOVER cannot submit the stop, its checker submits it later. The release
        does not end early, and the machine is restored and freed once LXD answers.
        """
        userservice = self._assign()
        self.fake.disks["fixed-1"] = "changed"
        self.fake.down = True
        state = userservice.destroy()
        self.assertEqual(state, TaskState.RUNNING)
        self.assertEqual(userservice._current_op(), types.services.Operation.SNAPSHOT_RECOVER)
        for _ in range(3):  # Never done nor freed meanwhile
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
            self.assertEqual(userservice._current_op(), types.services.Operation.SNAPSHOT_RECOVER)
            self.assertNotIn("fixed-1", self._free())
        self.fake.down = False
        self.assertEqual(_run(userservice, state, self.fake), TaskState.FINISHED)
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")
        self.assertIn("fixed-1", self._free())

    def test_release_while_lxd_stays_unreachable_keeps_the_machine_out(self) -> None:
        """
        Past the state checks, the core's error() asks for the restore again. It is not confirmed,
        so the machine is parked until the administrator releases it.
        """
        self.enterContext(
            mock.patch.object(type(self._userservice()), "max_state_checks", 3),
        )
        userservice = self._assign()
        self.fake.disks["fixed-1"] = "actor: own token of A"
        self.fake.down = True
        reason = self._release_parked(userservice)
        self.assertIn("Max checks", reason)
        self.fake.down = False
        self.assertEqual(self._assign()._vmid, "fixed-2")  # Never the parked one
        self._admin_release()

    def test_a_parked_machine_is_never_handed_out(self) -> None:
        userservice = self._assign()
        refused = lxd_exceptions.LXDError("No", 403)
        with mock.patch.object(self.api, "restore_snapshot", side_effect=refused):
            self._release_parked(userservice)
        self.assertEqual(self._assign()._vmid, "fixed-2")
        with self.assertRaises(exceptions.services.generics.FatalError) as ctx:
            self.service.get_and_assign()
        self.assertEqual(str(ctx.exception), "All the machines of the service are assigned, parked or missing")
        self.assertEqual(list(self.service.enumerate_assignables()), [])
        admin = self._userservice()
        state = self.service.assign_from_assignables("fixed-1", mock.MagicMock(), admin)
        self.assertEqual(state, TaskState.ERROR)
        self.assertNotIn("fixed-1", self._free())

    def test_an_admin_assignment_of_a_free_machine(self) -> None:
        admin = self._userservice()
        state = self.service.assign_from_assignables("fixed-2", mock.MagicMock(), admin)
        self.assertEqual(state, TaskState.RUNNING)
        self.assertEqual(admin._vmid, "fixed-2")
        self.assertNotIn("fixed-2", self._free())

    def test_a_failed_save_leaves_the_parking_untouched(self) -> None:
        """
        A save the core refuses changes no storage, so the machine stays parked.
        """
        userservice = self._assign()
        refused = lxd_exceptions.LXDError("No", 403)
        with mock.patch.object(self.api, "restore_snapshot", side_effect=refused):
            self._release_parked(userservice)
        self.service.machines.value = []
        with self.assertRaises(exceptions.ui.ValidationError):
            self.service.initialize({"machines": []})
        self.service.machines.value = ["fixed-1", "fixed-2"]
        self.assertEqual(self._broken(), {"fixed-1"})
        self.assertNotIn("fixed-1", self._free())

    def test_release_of_an_errored_user_service_calls_nothing(self) -> None:
        """
        error() already freed the machine and cleared _vmid, so a forced removal of the user
        service makes no LXD call.
        """
        userservice = self._userservice()
        userservice._queue = [types.services.Operation.ERROR]
        self.api.reset_mock()
        self.assertEqual(_run(userservice, userservice.destroy(), self.fake), TaskState.FINISHED)
        self.assertEqual(self.api.mock_calls, [])
        self.assertEqual(self._broken(), set())

    def _assigning(self, status: lxd_types.InstanceStatus) -> typing.Any:
        """
        A user service whose assignment of fixed-1 (snapshot taken) has not reached the user yet.
        """
        userservice = self._userservice()
        with self.service._assigned_access() as assigned:
            assigned.add("fixed-1")
        userservice._vmid = "fixed-1"
        userservice._queue = [
            types.services.Operation.SNAPSHOT_CREATE,
            types.services.Operation.PROCESS_TOKEN,
            types.services.Operation.START,
            types.services.Operation.FINISH,
        ]
        self.fake.snapshots["fixed-1"] = {"uds-snapshot": "actor: master token"}
        self.fake.instances["fixed-1"].status = status
        self.fake.disks["fixed-1"] = "changed"
        return userservice

    def test_an_error_while_assigning_frees_the_machine(self) -> None:
        """
        The user never had the machine, so it is freed. A stopped instance is restored, a running
        one is only reported.
        """
        userservice = self._assigning(lxd_types.InstanceStatus.STOPPED)
        self.assertEqual(userservice.error("snapshot refused"), TaskState.ERROR)
        self.fake.complete_all()
        self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")
        self.assertIn("fixed-1", self._free())
        userservice = self._assigning(lxd_types.InstanceStatus.RUNNING)
        with self.assertLogs("uds.services.LXD.deployment_fixed", level="WARNING"):
            userservice.error("snapshot refused")
        self.api.stop.assert_not_called()
        self.assertIn("fixed-1", self._free())
        self.assertEqual(self._broken(), set())

    def test_an_lxd_blip_on_reconnect_parks_the_machine(self) -> None:
        """
        The core's set_ready() (a user reconnecting) calls error() when LXD does not answer. The
        machine is parked, never freed with the user's disk or live session in it.
        """
        userservice = self._assign()
        self.fake.disks["fixed-1"] = "actor: own token of A"
        self.fake.down = True
        self.assertEqual(userservice.set_ready(), TaskState.ERROR)
        self.fake.down = False
        self.assertIn("Error on set_ready", userservice.error_reason())
        self.assertNotIn("fixed-1", self._free())
        self.assertEqual(self._broken(), {"fixed-1"})
        self.assertEqual(self.fake.disks["fixed-1"], "actor: own token of A")
        self.api.restore_snapshot.assert_not_called()
        level, message = self.service_log.call_args.args
        self.assertEqual(level, types.log.LogLevel.ERROR)
        self.assertIn("fixed-1 kept out of the pool after an error while in use", message)
        self.assertEqual(self._assign()._vmid, "fixed-2")  # Never the parked one
        self._admin_release()

    def test_a_running_machine_in_use_is_parked_too(self) -> None:
        userservice = self._assign()  # Running, the user's session in it
        userservice.error("start checker failed")
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        self.api.stop.assert_not_called()
        self.assertEqual(self._broken(), {"fixed-1"})
        self.assertNotIn("fixed-1", self._free())

    def test_an_error_in_delete_frees_the_restored_machine(self) -> None:
        userservice = self._assign()
        userservice._queue = [types.services.Operation.DELETE, types.services.Operation.FINISH]
        self.api.reset_mock()
        userservice.recover_snapshot("uds-snapshot")  # Already restored by SNAPSHOT_RECOVER
        self.assertEqual(self.api.mock_calls, [])

    def test_state_survives_serialization(self) -> None:
        userservice = self._userservice()
        userservice._vmid = "fixed-1"
        userservice._operation, userservice._restore, userservice._recovering = "op-9", "s", True
        restored = fixtures.create_userservice_fixed(self.service)
        restored.unmarshal(userservice.marshal())
        self.assertEqual(
            (restored._operation, restored._restore, restored._recovering),
            ("op-9", "s", True),
        )

    def test_an_operation_lxd_forgot_counts_as_done(self) -> None:
        userservice = self._userservice()
        userservice._vmid = "fixed-1"
        userservice._operation = "op-gone"
        self.fake.snapshots["fixed-1"] = {"uds-snapshot": "x"}  # Checked because the operation is forgotten
        self.assertEqual(userservice.op_snapshot_create_checker(), TaskState.FINISHED)
        # A release whose operation LXD forgot counts as done and frees the machine
        userservice = self._assign()
        self.fake.polls = 3
        state = userservice.destroy()  # The forced stop is followed
        self.fake.forget_operations()
        self.assertEqual(_run(userservice, state, self.fake), TaskState.FINISHED)
        self.assertIn("fixed-1", self._free())

    def test_snapshot_creation_waits_for_its_operation(self) -> None:
        userservice = self._userservice()
        userservice._vmid = "fixed-1"
        self.fake.polls = 2
        userservice.create_snapshot("uds-snapshot")
        self.assertEqual(userservice.op_snapshot_create_checker(), TaskState.RUNNING)
        self.fake.complete_all()
        self.assertEqual(userservice.op_snapshot_create_checker(), TaskState.FINISHED)
        self.assertEqual(userservice.op_snapshot_recover_checker(), TaskState.FINISHED)  # Not releasing

    def test_a_refused_restore_keeps_the_machine_out_of_circulation(self) -> None:
        """
        Whatever LXD refuses during the release (the stop, the restore or reading their
        operations, at once or in the background), the machine is never freed unrestored. The
        user service fails and the core parks the machine until the administrator releases it.
        """
        failed = lxd_types.Operation(id="op-f", status=lxd_types.OperationStatus.FAILURE, err="no")
        refusal = lxd_exceptions.LXDError("Forbidden", 403)

        def in_background(name: str, *_args: typing.Any, **_kwargs: typing.Any) -> typing.Any:
            return self.fake._operation(name, lambda: "refused")

        def answered_failed(*_args: typing.Any, **_kwargs: typing.Any) -> typing.Any:
            return failed

        cases: dict[str, tuple[str, typing.Any]] = {
            "stop refused": ("stop", refusal),
            "stop answered failed": ("stop", answered_failed),
            "stop fails in the background": ("stop", in_background),
            "snapshot list refused": ("snapshot_names", refusal),
            "restore refused": ("restore_snapshot", refusal),
            "restore answered failed": ("restore_snapshot", answered_failed),
            "restore fails in the background": ("restore_snapshot", in_background),
            "operation unreadable": ("get_operation", refusal),
        }
        for case, (method, effect) in cases.items():
            with self.subTest(case):
                userservice = self._assign()
                self.fake.disks["fixed-1"] = "actor: own token of A"
                with mock.patch.object(self.api, method, side_effect=effect):
                    reason = self._release_parked(userservice)
                self.assertIn("fixed-1 not restored to its snapshot uds-snapshot", reason)
                self.assertNotEqual(self.fake.disks["fixed-1"], "actor: master token")
                self._admin_release()
                self.fake.instances["fixed-1"].status = lxd_types.InstanceStatus.RUNNING

    def test_recovery_after_an_error_without_snapshot_does_nothing(self) -> None:
        userservice = self._assigning(lxd_types.InstanceStatus.STOPPED)
        self.fake.snapshots.clear()
        userservice.recover_snapshot("uds-snapshot")  # From error() while assigning, with no snapshot
        self.api.restore_snapshot.assert_not_called()


class TestLXDServiceFixedOutages(UDSTransactionTestCase):
    """
    Injects an LXD outage at each LXD call in turn (one call, then three in a row) through the real
    check_state(). FINISHED is never returned with operations still queued (see _run), and each
    flow ends correctly once LXD answers again.
    """

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self._fresh()

    def _fresh(self) -> fixtures.Outage:
        self.provider, self.fake, self.api = fixtures.patched_setup()
        self.service = fixtures.create_service_fixed(self.provider, use_snapshots=True)
        self.fake.disks["fixed-1"] = "actor: master token"
        self.fake.async_stops = True
        self.fake.instances["fixed-1"].status = lxd_types.InstanceStatus.STOPPED
        return fixtures.Outage(self.api)

    def _sweep(self, flow: collections.abc.Callable[[fixtures.Outage, int, int], None]) -> None:
        fixtures.sweep_outages(self, self._fresh, flow)

    def _assign(self, outage: fixtures.Outage, call: int, length: int) -> typing.Any:
        userservice = fixtures.create_userservice_fixed(self.service)
        # Token processing reads the user service database row (core, not LXD)
        self.enterContext(mock.patch.object(userservice, "op_process_token"))
        outage.at(call, length)
        if call == 1:  # get_and_assign() cannot list the machines, so the request fails at once
            with self.assertRaises(exceptions.services.generics.FatalError):
                userservice.deploy_for_user(mock.MagicMock())
            with self.service._assigned_access() as assigned:
                self.assertEqual(assigned, set())
            return None
        state = _run(userservice, userservice.deploy_for_user(mock.MagicMock()), self.fake)
        self.assertEqual(state, TaskState.FINISHED, userservice._queue)
        self.assertEqual(userservice._vmid, "fixed-1")
        self.assertEqual(userservice.get_unique_id(), "00:16:3e:aa:00:02")
        self.assertTrue(self.fake.instances["fixed-1"].status.is_running())
        self.assertEqual(self.fake.snapshots["fixed-1"], {"uds-snapshot": "actor: master token"})
        return userservice

    def test_assign_and_start(self) -> None:
        def flow(outage: fixtures.Outage, call: int, length: int) -> None:
            self._assign(outage, call, length)

        self._sweep(flow)

    def test_release_with_snapshots(self) -> None:
        def flow(outage: fixtures.Outage, call: int, length: int) -> None:
            userservice = self._assign(outage, 0, 0)
            self.fake.disks["fixed-1"] = "actor: own token of A"
            outage.at(call, length)
            state = _run(userservice, userservice.destroy(), self.fake)
            self.assertEqual(state, TaskState.FINISHED, userservice._queue)
            self.assertEqual(self.fake.disks["fixed-1"], "actor: master token")
            with self.service._assigned_access() as assigned:
                self.assertNotIn("fixed-1", assigned)

        self._sweep(flow)
