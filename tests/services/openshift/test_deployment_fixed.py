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
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import traceback
import typing
from unittest import mock

from tests.services.openshift import fixtures
from tests.utils.test import UDSTransactionTestCase
from uds.core.types.services import Operation
from uds.core.types.states import TaskState
from uds.services.OpenShift.deployment_fixed import OpenshiftUserServiceFixed
from uds.services.OpenShift.openshift import exceptions as opensh_exceptions
from uds.services.OpenShift.openshift.consts import MAX_REFUSED_STARTS, MAX_REFUSED_STOPS
from uds.services.OpenShift.openshift import types as opensh_types


class TestOpenshiftUserServiceFixed(UDSTransactionTestCase):
    def _create_userservice_fixed(self) -> OpenshiftUserServiceFixed:
        """
        Helper to create a fixed userservice instance for deployment_fixed operation tests.
        Returns:
            userservice: A fixed userservice object with name 'fixed-vm'.
        """
        userservice = fixtures.create_userservice_fixed()
        userservice._name = "fixed-vm"
        userservice._vmid = "uid-fixed"
        return userservice

    def setUp(self) -> None:
        super().setUp()
        fixtures.clear()

    # --- Start operation tests ---
    def test_a_vm_read_that_fails_outside_requests_keeps_its_text_out(self) -> None:
        userservice = self._create_userservice_fixed()
        userservice._queue = [Operation.START]
        api = userservice.service().provider().api
        error = ValueError("Invalid redirect https://user:SECRET-VALUE@api.crc.testing:6443/x")
        with (
            mock.patch.object(api, "get_vm_info", side_effect=error),
            mock.patch.object(userservice, "error", return_value=TaskState.ERROR) as error_mock,
            self.assertLogs("uds.core.services.generics.fixed.userservice", level="DEBUG") as logs,
        ):
            self.assertEqual(userservice.check_state(), TaskState.ERROR)
        self.assertTrue(any("Unexpected UserService check exception" in line for line in logs.output))
        self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))
        for record in logs.records:
            if record.exc_info:
                self.assertNotIn("SECRET-VALUE", "".join(traceback.format_exception(*record.exc_info)))
        self.assertNotIn("SECRET-VALUE", str(error_mock.call_args.args[0]))

    def test_op_start_vm_running(self) -> None:
        """
        Test that op_start does not start VM if it is already running.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status.is_off.return_value = False
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm") as start_mock,
        ):
            userservice.op_start()
            start_mock.assert_not_called()

    def test_op_start_vm_off(self) -> None:
        """
        Test that op_start starts VM if it is off.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status.is_off.return_value = True
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm") as start_mock,
        ):
            userservice.op_start()
            start_mock.assert_called_once_with("fixed-vm", uid="uid-fixed", retry_when_unanswered=True)

    # --- Stop operation tests ---
    def test_op_stop_vm_off(self) -> None:
        """
        Test that op_stop does not stop VM if it is already off.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status.is_off.return_value = True
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            userservice.op_stop()
            stop_mock.assert_not_called()

    def test_op_stop_vm_running(self) -> None:
        """
        Test that op_stop stops VM if it is running.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status.is_off.return_value = False
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            userservice.op_stop()
            stop_mock.assert_called_once_with("fixed-vm", uid="uid-fixed")

    # --- Start checker tests ---
    def test_op_start_checker_running(self) -> None:
        """
        Test that op_start_checker returns RUNNING if VM status is not error.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        status_mock = mock.Mock()
        status_mock.is_error.return_value = False
        status_mock.is_off.return_value = False
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status = status_mock
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            state = userservice.op_start_checker()
        self.assertEqual(state, TaskState.RUNNING)

    def test_op_start_checker_finished(self) -> None:
        """
        Test that op_start_checker returns FINISHED if VM status is RUNNING.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status = opensh_types.State.RUNNING
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            state = userservice.op_start_checker()
            self.assertEqual(state, TaskState.FINISHED)

    # --- Stop checker tests ---
    def test_op_stop_checker_running(self) -> None:
        """
        Test that op_stop_checker returns RUNNING if VM status is not error.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        status_mock = mock.Mock()
        status_mock.is_error.return_value = False
        vm_mock.status = status_mock
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            state = userservice.op_stop_checker()
        self.assertEqual(state, TaskState.RUNNING)

    def test_op_stop_checker_finished(self) -> None:
        """
        Test that op_stop_checker returns FINISHED if VM status is STOPPED.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed")
        vm_mock.status = opensh_types.State.STOPPED
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            state = userservice.op_stop_checker()
            self.assertEqual(state, TaskState.FINISHED)

    def test_op_start_refuses_a_vm_with_another_uid(self) -> None:
        """
        A deleted VM can leave its name to a new one: the new VM must not be started.
        """
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-other")
        vm_mock.status.is_off.return_value = True
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            with (
                mock.patch.object(api, "start_vm") as start_mock,
                self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
            ):
                userservice.op_start()
            start_mock.assert_not_called()

    def test_op_start_does_not_fail_when_the_start_is_refused(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", return_value=False) as start_mock,
        ):
            userservice.op_start()
        start_mock.assert_called_once()

    def test_op_start_checker_starts_again_while_the_vm_is_off(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", return_value=False) as start_mock,
        ):
            state = userservice.op_start_checker()
        self.assertEqual(state, TaskState.RUNNING)
        start_mock.assert_called_once()

    def test_op_start_checker_gives_up_on_a_start_refused_for_too_long(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", return_value=False) as start_mock,
        ):
            states = [userservice.op_start_checker() for _ in range(MAX_REFUSED_STARTS)]
        self.assertEqual(states[:-1], [TaskState.RUNNING] * (MAX_REFUSED_STARTS - 1))
        self.assertEqual(states[-1], TaskState.ERROR)
        self.assertEqual(start_mock.call_count, MAX_REFUSED_STARTS)

    def test_refused_starts_count_again_after_a_start_is_confirmed(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED)
        outcomes = [False] * (MAX_REFUSED_STARTS - 1) + [True] + [False] * (MAX_REFUSED_STARTS - 1)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", side_effect=outcomes),
        ):
            states = [userservice.op_start_checker() for _ in outcomes]
        self.assertNotIn(TaskState.ERROR, states)

    def test_a_new_start_begins_with_a_fresh_count(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            for _ in range(MAX_REFUSED_STARTS - 1):
                userservice.op_start_checker()
            userservice.op_start()
            state = userservice.op_start_checker()
        self.assertEqual(state, TaskState.RUNNING)

    def test_a_start_that_landed_at_the_limit_is_not_failed(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        running = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Always")
        reads = [stopped] * MAX_REFUSED_STARTS + [running] * 2
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.op_start_checker() for _ in range(MAX_REFUSED_STARTS + 1)]
        self.assertNotIn(TaskState.ERROR, states)
        self.assertEqual(states[MAX_REFUSED_STARTS - 1], TaskState.FINISHED)

    def test_a_start_whose_status_lags_at_the_limit_is_not_failed(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        starting = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Always")
        reads = [stopped] * MAX_REFUSED_STARTS + [starting]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads) as read_mock,
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.op_start_checker() for _ in range(MAX_REFUSED_STARTS)]
        self.assertEqual(states[-1], TaskState.RUNNING)
        self.assertEqual(read_mock.call_count, MAX_REFUSED_STARTS + 1)

    def test_a_connection_error_at_the_limit_keeps_the_start_pending(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        down = opensh_exceptions.OpenshiftConnectionError("connection refused")
        # The tick at the limit reads twice: its fresh read is the first failing one
        reads = [stopped] * MAX_REFUSED_STARTS + [down] * 3
        userservice._queue = [Operation.START, Operation.FINISH]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads) as read_mock,
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.check_state() for _ in range(MAX_REFUSED_STARTS)]
            self.assertEqual(read_mock.call_count, MAX_REFUSED_STARTS + 1)
            states += [userservice.check_state() for _ in range(2)]
        self.assertEqual(states, [TaskState.RUNNING] * (MAX_REFUSED_STARTS + 2))

    def test_a_start_that_lands_at_the_limit_restarts_the_count(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        starting = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Always")
        reads = [stopped] * MAX_REFUSED_STARTS + [starting, stopped, stopped]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.op_start_checker() for _ in range(MAX_REFUSED_STARTS + 1)]
        self.assertNotIn(TaskState.ERROR, states)

    def test_a_start_with_no_answer_from_the_api_is_not_counted_as_refused(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        userservice._queue = [Operation.START, Operation.FINISH]
        checks = MAX_REFUSED_STARTS + 5
        with (
            mock.patch.object(api, "get_vm_info", return_value=stopped),
            mock.patch.object(
                api, "start_vm", side_effect=opensh_exceptions.OpenshiftConnectionError("no answer")
            ) as start_mock,
        ):
            states = [userservice.check_state() for _ in range(checks)]
        self.assertEqual(states, [TaskState.RUNNING] * checks)
        start_mock.assert_called_with("fixed-vm", uid="uid-fixed", retry_when_unanswered=True)
        with userservice.storage.as_dict() as data:
            self.assertEqual(data.get("refused_starts", 0), 0)

    def test_a_stop_whose_vm_cannot_be_read_is_left_to_the_stop_checker(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        with (
            mock.patch.object(
                api, "get_vm_info", side_effect=opensh_exceptions.OpenshiftConnectionError("no answer")
            ),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            userservice.op_stop()
        stop_mock.assert_not_called()

    def test_an_executor_with_no_answer_leaves_the_start_pending(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        userservice._queue = [Operation.START, Operation.FINISH]
        with (
            mock.patch.object(api, "get_vm_info", return_value=stopped),
            mock.patch.object(
                api, "start_vm", side_effect=opensh_exceptions.OpenshiftConnectionError("no answer")
            ),
        ):
            state = userservice._execute_queue()
        self.assertEqual(state, TaskState.RUNNING)
        self.assertEqual(userservice._queue[0], Operation.START)

    def test_an_answer_that_never_came_breaks_the_run_of_refusals(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        userservice._queue = [Operation.START, Operation.FINISH]
        outcomes = (
            [False] * (MAX_REFUSED_STARTS - 1)
            + [opensh_exceptions.OpenshiftConnectionError("no answer")]
            + [False] * 5
        )
        with (
            mock.patch.object(api, "get_vm_info", return_value=stopped),
            mock.patch.object(api, "start_vm", side_effect=outcomes) as start_mock,
        ):
            states = [userservice.check_state() for _ in range(len(outcomes))]
        self.assertEqual(states, [TaskState.RUNNING] * len(outcomes))
        self.assertEqual(start_mock.call_count, len(outcomes))

    def test_an_unanswered_read_breaks_the_run_of_refusals(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        down = opensh_exceptions.OpenshiftConnectionError("no answer")
        reads = [stopped] * (MAX_REFUSED_STARTS - 1) + [down] + [stopped] * 5
        userservice._queue = [Operation.START, Operation.FINISH]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.check_state() for _ in range(len(reads))]
        self.assertEqual(states, [TaskState.RUNNING] * len(reads))

    def test_an_unanswered_read_at_the_limit_breaks_the_run_of_refusals(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        down = opensh_exceptions.OpenshiftConnectionError("no answer")
        reads = [stopped] * MAX_REFUSED_STARTS + [down] + [stopped] * 5
        userservice._queue = [Operation.START, Operation.FINISH]
        checks = MAX_REFUSED_STARTS + 5
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.check_state() for _ in range(checks)]
        self.assertEqual(states, [TaskState.RUNNING] * checks)

    def test_a_vm_still_stopping_at_the_limit_restarts_the_run(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        stopping = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPING, run_strategy="Halted")
        reads = [stopped] * MAX_REFUSED_STARTS + [stopping, stopped, stopped]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            states = [userservice.op_start_checker() for _ in range(MAX_REFUSED_STARTS + 1)]
        self.assertEqual(states, [TaskState.RUNNING] * (MAX_REFUSED_STARTS + 1))

    def test_a_start_already_set_to_always_is_not_sent_again(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        starting = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Always")
        reads = [stopped] * (MAX_REFUSED_STARTS - 2) + [starting] + [stopped] * 3
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False) as start_mock,
        ):
            states = [userservice.op_start_checker() for _ in range(len(reads))]
        self.assertEqual(states, [TaskState.RUNNING] * len(reads))
        self.assertEqual(start_mock.call_count, len(reads) - 1)

    def test_a_vm_gone_at_the_limit_fails_the_start(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        reads = [stopped] * MAX_REFUSED_STARTS + [opensh_exceptions.OpenshiftNotFoundError("gone")]
        with (
            mock.patch.object(api, "get_vm_info", side_effect=reads),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            for _ in range(MAX_REFUSED_STARTS - 1):
                userservice.op_start_checker()
            with self.assertRaises(opensh_exceptions.OpenshiftNotFoundError):
                userservice.op_start_checker()

    def test_an_auth_error_fails_a_pending_start_at_once(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        with (
            mock.patch.object(api, "get_vm_info", side_effect=opensh_exceptions.OpenshiftAuthError("expired")),
            mock.patch.object(api, "start_vm", return_value=False),
            self.assertRaises(opensh_exceptions.OpenshiftAuthError),
        ):
            userservice.op_start_checker()

    def test_a_vm_gone_fails_a_pending_start_at_once(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        with (
            mock.patch.object(api, "get_vm_info", side_effect=opensh_exceptions.OpenshiftNotFoundError("gone")),
            mock.patch.object(api, "start_vm", return_value=False),
            self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
        ):
            userservice.op_start_checker()

    def test_a_connection_that_stays_down_keeps_the_start_pending(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        down = opensh_exceptions.OpenshiftConnectionError("connection refused")
        userservice._queue = [Operation.START, Operation.FINISH]
        checks = 10
        with (
            mock.patch.object(api, "get_vm_info", side_effect=[down] * checks),
            mock.patch.object(api, "start_vm", return_value=False) as start_mock,
        ):
            states = [userservice.check_state() for _ in range(checks)]
        self.assertEqual(states, [TaskState.RUNNING] * checks)
        start_mock.assert_not_called()

    def test_create_does_not_name_a_vm_that_is_gone(self) -> None:
        userservice = fixtures.create_userservice_fixed()
        userservice._vmid = "uid-fixed"
        service = userservice.service()
        api = service.provider().api
        with (
            mock.patch.object(service, "get_mac", return_value="00:11:22:33:44:55"),
            mock.patch.object(api, "list_vms", return_value=[]),
            self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
        ):
            userservice.op_create()

    def test_op_stop_does_not_stop_a_vm_with_another_uid(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-other")
        vm_mock.status.is_off.return_value = False
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            userservice.op_stop()
        stop_mock.assert_not_called()

    def test_op_start_checker_errors_on_failures_that_do_not_clear(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        for status in (opensh_types.State.ERROR_PVC_NOT_FOUND, opensh_types.State.DATA_VOLUME_ERROR):
            with self.subTest(status=status):
                vm_mock = mock.Mock(uid="uid-fixed", status=status)
                with (
                    mock.patch.object(api, "get_vm_info", return_value=vm_mock),
                    mock.patch.object(userservice, "error", return_value=TaskState.ERROR) as error,
                ):
                    self.assertEqual(userservice.op_start_checker(), TaskState.ERROR)
                error.assert_called_once()

    def test_op_start_checker_keeps_waiting_on_failures_that_clear(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        for status in (
            opensh_types.State.ERROR_UNSCHEDULABLE,
            opensh_types.State.ERR_IMAGE_PULL,
            opensh_types.State.IMAGE_PULL_BACK_OFF,
            opensh_types.State.CRASH_LOOP_BACK_OFF,
        ):
            with self.subTest(status=status):
                vm_mock = mock.Mock(uid="uid-fixed", status=status)
                with (
                    mock.patch.object(api, "get_vm_info", return_value=vm_mock),
                    mock.patch.object(userservice, "error") as error,
                ):
                    self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
                error.assert_not_called()

    def test_op_stop_checker_keeps_waiting_on_start_failures(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        for status in (
            opensh_types.State.CRASH_LOOP_BACK_OFF,
            opensh_types.State.ERROR_UNSCHEDULABLE,
            opensh_types.State.ERROR_PVC_NOT_FOUND,
            opensh_types.State.DATA_VOLUME_ERROR,
        ):
            with self.subTest(status=status):
                vm_mock = mock.Mock(uid="uid-fixed", status=status)
                with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
                    self.assertEqual(userservice.op_stop_checker(), TaskState.RUNNING)

    def test_op_start_waits_while_the_vm_stops_and_starts_it_once_stopped(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPING)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm", return_value=True) as start_mock,
        ):
            userservice.op_start()
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
            start_mock.assert_not_called()

            vm_mock.status = opensh_types.State.STOPPED
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
            start_mock.assert_called_once_with("fixed-vm", uid="uid-fixed", retry_when_unanswered=True)

    def test_op_start_checker_refuses_a_vm_with_another_uid(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-other", status=opensh_types.State.STOPPED)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "start_vm") as start_mock,
            self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
        ):
            userservice.op_start_checker()
        start_mock.assert_not_called()

    def test_op_stop_checker_refuses_a_vm_with_another_uid(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-other", status=opensh_types.State.STOPPED)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
        ):
            userservice.op_stop_checker()

    def test_op_stop_does_not_fail_when_the_stop_is_refused(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING)
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "stop_vm", return_value=False) as stop_mock,
        ):
            userservice.op_stop()
            state = userservice.op_stop_checker()
        stop_mock.assert_called_once()
        self.assertEqual(state, TaskState.RUNNING)

    def test_operations_without_an_assigned_vm_make_no_api_call(self) -> None:
        for name, vmid in (("", "uid-fixed"), ("fixed-vm", "")):
            userservice = self._create_userservice_fixed()
            userservice._name, userservice._vmid = name, vmid
            api = userservice.service().provider().api
            with mock.patch.object(api, "get_vm_info") as get_mock:
                userservice.op_stop()  # the stop checker reads the state, so the executor does not raise
                for operation in (
                    userservice.op_start,
                    userservice.op_start_checker,
                    userservice.op_stop_checker,
                ):
                    with (
                        self.subTest(name=name, vmid=vmid, operation=operation.__name__),
                        self.assertRaises(opensh_exceptions.OpenshiftNotFoundError),
                    ):
                        operation()
            get_mock.assert_not_called()

    def test_op_stop_checker_finishes_a_halted_vm_whose_data_volume_failed(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        vm_mock = mock.Mock(
            uid="uid-fixed",
            status=opensh_types.State.DATA_VOLUME_ERROR,
            run_strategy="Halted",
            has_instance=False,
        )
        with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
            self.assertEqual(userservice.op_stop_checker(), TaskState.FINISHED)

    def test_op_stop_checker_waits_for_a_data_volume_failed_vm_that_is_not_halted(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        for run_strategy, has_instance in (("Halted", True), ("Always", False)):
            with self.subTest(run_strategy=run_strategy, has_instance=has_instance):
                vm_mock = mock.Mock(
                    uid="uid-fixed",
                    status=opensh_types.State.DATA_VOLUME_ERROR,
                    run_strategy=run_strategy,
                    has_instance=has_instance,
                )
                with mock.patch.object(api, "get_vm_info", return_value=vm_mock):
                    self.assertEqual(userservice.op_stop_checker(), TaskState.RUNNING)

    def test_op_stop_checker_reads_whether_the_instance_exists(self) -> None:
        for instance_exists, expected in ((True, TaskState.RUNNING), (False, TaskState.FINISHED)):
            with self.subTest(instance_exists=instance_exists):
                userservice = self._create_userservice_fixed()
                api = userservice.service().provider().api
                vm_obj = {
                    "metadata": {"name": "fixed-vm", "uid": "uid-fixed"},
                    "spec": {"runStrategy": "Halted"},
                    "status": {"printableStatus": "DataVolumeError"},
                }

                def request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
                    if not path.endswith("/virtualmachineinstances/fixed-vm"):
                        return vm_obj
                    if instance_exists:
                        return {"metadata": {"name": "fixed-vm"}}
                    raise opensh_exceptions.OpenshiftNotFoundError(path)

                with mock.patch.object(api, "do_request", side_effect=request):
                    self.assertEqual(userservice.op_stop_checker(), expected)

    def test_op_stop_checker_resends_a_refused_stop_while_the_vm_is_held_for_the_removal(self) -> None:
        userservice = self._create_userservice_fixed()
        userservice._queue = [
            Operation.SHUTDOWN,
            Operation.DELETE,
            Operation.SNAPSHOT_RECOVER,
            Operation.FINISH,
        ]
        api = userservice.service().provider().api
        vm_mock = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Always")
        with (
            mock.patch.object(api, "get_vm_info", return_value=vm_mock),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            self.assertEqual(userservice.op_stop_checker(), TaskState.RUNNING)
        stop_mock.assert_called_once_with("fixed-vm", uid="uid-fixed", retry_when_unanswered=True)

    def test_op_stop_checker_does_not_resend_the_stop_to_a_halting_vm(self) -> None:
        userservice = self._create_userservice_fixed()
        userservice._queue = [Operation.SHUTDOWN, Operation.DELETE, Operation.FINISH]
        api = userservice.service().provider().api
        halting = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Halted")
        with (
            mock.patch.object(api, "get_vm_info", return_value=halting),
            mock.patch.object(api, "stop_vm") as stop_mock,
        ):
            self.assertEqual(userservice.op_stop_checker(), TaskState.RUNNING)
        stop_mock.assert_not_called()

    def test_op_start_checker_waits_for_a_halted_vm_to_stop_before_starting_it(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopping = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Halted")
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Halted")
        with (
            mock.patch.object(api, "get_vm_info", side_effect=[stopping, stopped]),
            mock.patch.object(api, "start_vm", return_value=True) as start_mock,
        ):
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
            start_mock.assert_not_called()
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
        start_mock.assert_called_once_with("fixed-vm", uid="uid-fixed", retry_when_unanswered=True)

    def test_op_start_checker_errors_on_a_halted_vm_in_a_failure_state(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        for status in (opensh_types.State.DATA_VOLUME_ERROR, opensh_types.State.FAILED):
            with self.subTest(status=status):
                vm_mock = mock.Mock(uid="uid-fixed", status=status, run_strategy="Halted")
                with (
                    mock.patch.object(api, "get_vm_info", return_value=vm_mock),
                    mock.patch.object(userservice, "error", return_value=TaskState.ERROR) as error,
                ):
                    self.assertEqual(userservice.op_start_checker(), TaskState.ERROR)
                error.assert_called_once()

    def test_op_start_checker_keeps_waiting_when_the_re_read_vm_is_halting(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        stopped = mock.Mock(uid="uid-fixed", status=opensh_types.State.STOPPED, run_strategy="Manual")
        halting = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Halted")
        with userservice.storage.as_dict() as data:
            data["refused_starts"] = MAX_REFUSED_STARTS - 1
        with (
            mock.patch.object(api, "get_vm_info", side_effect=[stopped, halting]),
            mock.patch.object(api, "start_vm", return_value=False),
        ):
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)

    def test_op_start_checker_clears_refused_starts_while_the_vm_is_halting(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        halting = mock.Mock(uid="uid-fixed", status=opensh_types.State.RUNNING, run_strategy="Halted")
        with userservice.storage.as_dict() as data:
            data["refused_starts"] = MAX_REFUSED_STARTS - 1
        with mock.patch.object(api, "get_vm_info", return_value=halting):
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
        with userservice.storage.as_dict() as data:
            self.assertEqual(data.get("refused_starts", 0), 0)

    def _logout_fixture(
        self, status: opensh_types.State, on_logout: str, stop_answers: bool = True
    ) -> tuple[OpenshiftUserServiceFixed, list[str], dict[str, typing.Any]]:
        userservice = self._create_userservice_fixed()
        service = userservice.service()
        service.on_logout.value = on_logout
        api = service.provider().api
        events: list[str] = []
        vm: dict[str, typing.Any] = {"status": status, "run_strategy": "Always"}
        listed = mock.Mock(uid="uid-fixed")
        listed.name = "fixed-vm"

        def get_vm_info(name: str) -> mock.Mock:
            return mock.Mock(
                uid="uid-fixed",
                status=vm["status"],
                run_strategy=vm["run_strategy"],
                has_instance=True,
                is_running=lambda: vm["status"] == opensh_types.State.RUNNING,
            )

        def stop_vm(name: str, uid: str | None = None, **kwargs: typing.Any) -> bool:
            events.append("stop")
            if stop_answers:
                vm["run_strategy"] = "Halted"
            return stop_answers

        def remove_and_free(vmid: str) -> TaskState:
            events.append("release" if vmid == "uid-fixed" else f"release {vmid!r}")
            return TaskState.FINISHED

        for target, name, fake in (
            (api, "list_vms", lambda: [listed]),
            (api, "get_vm_info", get_vm_info),
            (api, "stop_vm", stop_vm),
            (service, "remove_and_free", remove_and_free),
        ):
            patcher = mock.patch.object(target, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        for owner in (service, userservice):  # logs go to the database, which these tests do not use
            log_patcher = mock.patch.object(owner, "do_log")
            log_patcher.start()
            self.addCleanup(log_patcher.stop)
        return userservice, events, vm

    def _keep_on_error(self, userservice: OpenshiftUserServiceFixed) -> None:
        for target, name in (
            (userservice.service(), "should_maintain_on_error"),
            (userservice, "is_assigned_to_user"),
        ):
            patcher = mock.patch.object(target, name, return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _check_until_done(self, userservice: OpenshiftUserServiceFixed) -> TaskState:
        state = TaskState.RUNNING
        for _ in range(12):
            state = userservice.check_state()
            if state != TaskState.RUNNING:
                break
        return state

    def test_a_repeated_destroy_stops_the_vm_again_before_releasing_it(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop", stop_answers=False)
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        # A cancel repeats the removal while its stop is still running: the VM is not released before it is off
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertNotIn("release", events)
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events[-1], "release")

    def test_destroy_stops_a_running_vm_before_releasing_it(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(events, [])
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop", "release"])
        state = TaskState.RUNNING
        for _ in range(5):
            state = userservice.check_state()
            if state == TaskState.FINISHED:
                break
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, ["stop", "release"])

    def test_destroy_keeps_the_vm_while_its_stop_is_not_confirmed(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop", stop_answers=False)
        with mock.patch.object(userservice, "max_state_checks", 3):
            self.assertEqual(userservice.destroy(), TaskState.RUNNING)
            state = self._check_until_done(userservice)
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, ["stop", "stop", "stop", "release"])

    def test_destroy_releases_a_vm_kept_on_error_when_its_stop_fails(self) -> None:
        for failure in ("unconfirmed", "failed", "gone", "unauthorized"):
            with self.subTest(failure=failure):
                userservice, events, vm = self._logout_fixture(
                    opensh_types.State.RUNNING, "stop", stop_answers=False
                )
                self._keep_on_error(userservice)
                api = userservice.service().provider().api
                with mock.patch.object(userservice, "max_state_checks", 3):
                    self.assertEqual(userservice.destroy(), TaskState.RUNNING)
                    if failure == "failed":
                        vm["status"] = opensh_types.State.FAILED
                    elif failure == "gone":
                        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftNotFoundError("gone")
                    elif failure == "unauthorized":
                        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftAuthError("expired")
                    state = self._check_until_done(userservice)
                self.assertEqual(state, TaskState.FINISHED)
                self.assertEqual(events.count("release"), 1)
                self.assertEqual(events[-1], "release")

    def test_destroy_releases_the_vm_at_once_when_it_is_off_or_not_stopped_on_logout(self) -> None:
        for status, on_logout in ((opensh_types.State.STOPPED, "stop"), (opensh_types.State.RUNNING, "no")):
            with self.subTest(status=status, on_logout=on_logout):
                userservice, events, _ = self._logout_fixture(status, on_logout)
                self.assertEqual(userservice.destroy(), TaskState.RUNNING)
                self.assertEqual(events, ["release"])

    def test_destroy_stops_a_vm_it_could_not_read_before_releasing_it(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftConnectionError("no answer")
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(events, [])
        api.get_vm_info.side_effect = answer
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events, ["stop", "release"])

    def test_destroy_releases_a_vm_that_never_answers_once_the_stop_wait_is_over(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        self._keep_on_error(userservice)
        api = userservice.service().provider().api
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftConnectionError("no answer")
        with mock.patch.object(userservice, "max_state_checks", 3):
            self.assertEqual(userservice.destroy(), TaskState.RUNNING)
            state = self._check_until_done(userservice)
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, ["release"])
        self.assertGreater(api.get_vm_info.call_count, 3)

    def test_the_stop_is_not_sent_to_a_vm_given_to_another_user_after_the_release(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.STOPPED, "stop")
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(events, ["release"])
        vm["status"] = opensh_types.State.RUNNING  # another user gets the VM and starts it
        vm["run_strategy"] = "Always"
        state = TaskState.RUNNING
        for _ in range(5):
            state = userservice.check_state()
            if state == TaskState.FINISHED:
                break
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, ["release"])

    def test_a_destroy_saved_before_the_release_does_not_stop_the_vm_given_to_another_user(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        # Saved by the code before the release: the VM was already released and its snapshot step is queued
        userservice._queue = [Operation.DELETE, Operation.SNAPSHOT_RECOVER, Operation.FINISH]
        state = TaskState.RUNNING
        for _ in range(5):
            state = userservice.check_state()
            if state == TaskState.FINISHED:
                break
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, [])

    def test_a_stop_saved_after_the_release_does_not_touch_the_vm_given_to_another_user(self) -> None:
        # Saved by the code before the release came last: the VM was already released when its stop was queued
        for queue in (
            [Operation.NOP, Operation.SHUTDOWN, Operation.SNAPSHOT_RECOVER, Operation.FINISH],
            [Operation.SHUTDOWN, Operation.SNAPSHOT_RECOVER, Operation.FINISH],
        ):
            with self.subTest(queue=queue):
                userservice, events, _ = self._logout_fixture(
                    opensh_types.State.RUNNING, "stop", stop_answers=False
                )
                userservice._queue = queue
                with mock.patch.object(userservice, "max_state_checks", 3):
                    state = self._check_until_done(userservice)
                self.assertEqual(state, TaskState.FINISHED)
                self.assertEqual(events, [])

    def test_destroy_waits_out_a_transient_failure_to_read_the_vm(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftError("Error on request GET vm: 503")
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(events, [])
        api.get_vm_info.side_effect = answer
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events, ["stop", "release"])

    def test_a_transient_failure_during_the_stop_wait_keeps_waiting(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftError("Error on request GET vm: 503")
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        api.get_vm_info.side_effect = answer
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events, ["stop", "release"])

    def test_a_stop_that_is_not_part_of_a_removal_keeps_its_vm(self) -> None:
        userservice, _, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        userservice._queue = [Operation.SHUTDOWN, Operation.FINISH]
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(userservice._vmid, "uid-fixed")

    def test_a_stop_refused_for_too_long_releases_the_vm(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop", stop_answers=False)
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        state = TaskState.RUNNING
        for _ in range(MAX_REFUSED_STOPS + 5):
            state = userservice.check_state()
            if state != TaskState.RUNNING:
                break
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events.count("release"), 1)

    def test_an_oauth_failure_during_the_stop_wait_keeps_waiting(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftOAuthUnavailableError("oauth down")
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["stop"])
        api.get_vm_info.side_effect = answer
        vm["status"] = opensh_types.State.STOPPED
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events, ["stop", "release"])

    def test_a_transient_failure_that_stays_releases_the_vm_at_the_limit(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftError("Error on request GET vm: 503")
        with mock.patch.object(userservice, "max_state_checks", 3):
            self.assertEqual(userservice.destroy(), TaskState.RUNNING)
            state = self._check_until_done(userservice)
        self.assertEqual(state, TaskState.FINISHED)
        self.assertEqual(events, ["release"])

    def test_a_permanent_error_at_the_first_stop_check_releases_at_once(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftAuthError("expired")
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, [])
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events, ["release"])

    def test_a_transient_failure_breaks_the_run_of_refused_stops(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop", stop_answers=False)
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        for _ in range(20):
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        api.get_vm_info.side_effect = opensh_exceptions.OpenshiftError("Error on request GET vm: 503")
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        api.get_vm_info.side_effect = answer
        # The refusals before the failure do not count: the run starts again, so 25 more do not release the VM
        for _ in range(25):
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events.count("release"), 1)

    def test_a_halted_vm_breaks_the_run_of_refused_stops(self) -> None:
        userservice, events, vm = self._logout_fixture(opensh_types.State.RUNNING, "stop", stop_answers=False)
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        for _ in range(MAX_REFUSED_STOPS - 1):
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        vm["run_strategy"] = "Halted"  # Stopping by itself: the API refuses nothing, so the run starts again
        self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        vm["run_strategy"] = "Always"
        for _ in range(MAX_REFUSED_STOPS - 1):
            self.assertEqual(userservice.check_state(), TaskState.RUNNING)
        self.assertEqual(events.count("release"), 0)

    def test_destroy_releases_a_vm_that_cannot_be_read_for_good_without_waiting(self) -> None:
        userservice, events, _ = self._logout_fixture(opensh_types.State.RUNNING, "stop")
        api = userservice.service().provider().api
        answer = api.get_vm_info.side_effect
        self.assertEqual(userservice.destroy(), TaskState.RUNNING)
        api.get_vm_info.side_effect = ValueError("unexpected")
        self.assertEqual(self._check_until_done(userservice), TaskState.FINISHED)
        self.assertEqual(events, ["release"])
        api.get_vm_info.side_effect = answer

    def test_a_transient_read_failure_at_the_start_waits_for_the_checker(self) -> None:
        userservice = self._create_userservice_fixed()
        api = userservice.service().provider().api
        transient = opensh_exceptions.OpenshiftError("Error on request GET vm: 503")
        with (
            mock.patch.object(api, "get_vm_info", side_effect=transient),
            mock.patch.object(api, "start_vm") as start_mock,
        ):
            userservice.op_start()
            self.assertEqual(userservice.op_start_checker(), TaskState.RUNNING)
        start_mock.assert_not_called()
