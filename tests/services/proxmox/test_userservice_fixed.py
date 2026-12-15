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

from unittest import mock

from uds import models
from uds.core import types
from uds.core.services.generics.fixed import service as service_fixed
from uds.services.Proxmox.proxmox import exceptions as prox_exceptions
from uds.services.Proxmox.proxmox import types as prox_types

from ...utils.helpers import limited_iterator
from ...utils.test import UDSTransactionTestCase
from . import fixtures


# We use transactions on some related methods (storage access, etc...)
class TestProxmoxFixedUserService(UDSTransactionTestCase):
    def setUp(self) -> None:
        fixtures.clear()

    def test_userservice_fixed_user(self) -> None:
        """
        Test the user service
        """
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            userservice = fixtures.create_userservice_fixed(service=service)
            with service._assigned_access() as assigned_machines:
                self.assertEqual(assigned_machines, set())

            # patch userservice db_obj() method to return a mock
            userservice_db = mock.MagicMock()
            userservice.db_obj = mock.MagicMock(return_value=userservice_db)
            # Test Deploy for cache, should set to error due
            # to the fact fixed services cannot have cached items
            state = userservice.deploy_for_cache(level=types.services.CacheLevel.L1)
            self.assertEqual(state, types.states.TaskState.ERROR)

            # Test Deploy for user
            state = userservice.deploy_for_user(models.User())

            self.assertEqual(state, types.states.TaskState.RUNNING)

            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                state = userservice.check_state()

            self.assertEqual(state, types.states.TaskState.FINISHED)

            # userservice_db Should have halle set_in_use(True)
            userservice_db.set_in_use.assert_called_once_with(True)

            # vmid should have been assigned, so it must be in the assigned machines
            with service._assigned_access() as assigned_machines:
                self.assertEqual({userservice._vmid}, assigned_machines)

            # Now, let's release the service
            state = userservice.destroy()

            self.assertEqual(state, types.states.TaskState.RUNNING)

            while state == types.states.TaskState.RUNNING:
                state = userservice.check_state()

            self.assertEqual(state, types.states.TaskState.FINISHED)

            # must be empty now
            with service._assigned_access() as assigned_machines:
                self.assertEqual(assigned_machines, set())

            # set_ready, machine is "started", set by mock fixture with the start invokation
            state = userservice.set_ready()
            self.assertEqual(state, types.states.TaskState.FINISHED)

            # Set vm state to stopped
            fixtures.set_all_vm_state(prox_types.VMStatus.STOPPED)
            # Anc clear userservice cache
            userservice.cache.clear()

            state = userservice.set_ready()
            self.assertEqual(state, types.states.TaskState.RUNNING)  # Now running

            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=32):
                state = userservice.check_state()

            # Should be finished now
            self.assertEqual(state, types.states.TaskState.FINISHED)

    def test_restore_failure_parks_machine(self) -> None:
        # A failed restore while returning the machine must park it, never release it
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            self.enterContext(mock.patch.object(service, "do_log"))
            userservice = fixtures.create_userservice_fixed(service=service)
            userservice.db_obj = mock.MagicMock(return_value=mock.MagicMock())
            provider.api.get_current_vm_snapshot.return_value = mock.Mock()

            state = userservice.deploy_for_user(models.User())
            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                state = userservice.check_state()
            self.assertEqual(state, types.states.TaskState.FINISHED)

            vmid = userservice._vmid
            provider.api.restore_snapshot.side_effect = Exception("API down while restoring")
            state = userservice.destroy()
            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                state = userservice.check_state()
            self.assertEqual(state, types.states.TaskState.ERROR)
            self.assertEqual(userservice._vmid, vmid)
            with service._assigned_access() as assigned_machines:
                self.assertIn(vmid, assigned_machines)
            with service.storage.as_dict() as d:
                self.assertIn(vmid, set(d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())))

    def test_snapshot_recover_checker_waits_for_the_restore_task(self) -> None:
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            userservice = fixtures.create_userservice_fixed(service=service)
            userservice._vmid = service.machines.as_list()[0]
            userservice._task = "node\tupid"
            provider.api.get_task_info.side_effect = lambda *args, **kwargs: mock.Mock(
                is_errored=mock.Mock(return_value=False), is_completed=mock.Mock(return_value=False)
            )
            self.assertEqual(userservice.op_snapshot_recover_checker(), types.states.TaskState.RUNNING)
            provider.api.get_task_info.side_effect = lambda *args, **kwargs: mock.Mock(
                is_errored=mock.Mock(return_value=False), is_completed=mock.Mock(return_value=True)
            )
            self.assertEqual(userservice.op_snapshot_recover_checker(), types.states.TaskState.FINISHED)
            self.assertEqual(provider.api.get_task_info.call_count, 2)
            provider.api.get_task_info.assert_called_with("node", "upid", strict=True)

    def test_snapshot_recover_checker_failed_task_parks_machine(self) -> None:
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            userservice = fixtures.create_userservice_fixed(service=service)
            userservice.db_obj = mock.MagicMock(return_value=mock.MagicMock())
            vmid = service.machines.as_list()[0]
            userservice._vmid = vmid
            with service._assigned_access() as assigned_machines:
                assigned_machines.add(vmid)  # assigned to the user service, as deploy does
            userservice._task = "node\tupid"
            userservice._queue = [types.services.Operation.SNAPSHOT_RECOVER, types.services.Operation.DELETE]
            provider.api.get_task_info.side_effect = lambda *args, **kwargs: mock.Mock(
                is_errored=mock.Mock(return_value=True), exitstatus="restore failed"
            )
            self.assertEqual(userservice.check_state(), types.states.TaskState.ERROR)
            self.assertEqual(userservice.error_reason(), "restore failed")
            self.assertEqual(userservice._vmid, vmid)
            with service._assigned_access() as assigned_machines:
                self.assertIn(vmid, assigned_machines)
            with service.storage.as_dict() as d:
                self.assertIn(vmid, set(d.get(service_fixed.BROKEN_VMS_STORAGE_KEY, set())))

    def test_destroy_releases_the_machine_only_after_the_restore_task_finishes(self) -> None:
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            userservice = fixtures.create_userservice_fixed(service=service)
            userservice.db_obj = mock.MagicMock(return_value=mock.MagicMock())
            provider.api.get_current_vm_snapshot.return_value = mock.Mock()
            provider.api.restore_snapshot.return_value = mock.Mock(node="node", upid="upid")
            task = mock.Mock(
                is_errored=mock.Mock(return_value=False), is_completed=mock.Mock(return_value=True)
            )
            provider.api.get_task_info.side_effect = lambda *args, **kwargs: task

            state = userservice.deploy_for_user(models.User())
            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                state = userservice.check_state()
            self.assertEqual(state, types.states.TaskState.FINISHED)
            vmid = userservice._vmid
            task.is_completed.return_value = False  # The restore task is still running
            self.assertEqual(userservice.destroy(), types.states.TaskState.RUNNING)
            self.assertEqual(userservice.check_state(), types.states.TaskState.RUNNING)
            with service._assigned_access() as assigned_machines:
                self.assertIn(vmid, assigned_machines)

            task.is_completed.return_value = True
            state = types.states.TaskState.RUNNING
            for _ in limited_iterator(lambda: state == types.states.TaskState.RUNNING, limit=128):
                state = userservice.check_state()
            self.assertEqual(state, types.states.TaskState.FINISHED)
            with service._assigned_access() as assigned_machines:
                self.assertNotIn(vmid, assigned_machines)

    def test_snapshot_recover_checker_keeps_running_on_a_transient_poll_error(self) -> None:
        with fixtures.patched_provider() as provider:
            service = fixtures.create_service_fixed(provider=provider)
            userservice = fixtures.create_userservice_fixed(service=service)
            vmid = service.machines.as_list()[0]
            userservice._vmid = vmid
            userservice._task = "node\tupid"
            userservice._queue = [types.services.Operation.SNAPSHOT_RECOVER, types.services.Operation.DELETE]
            provider.api.get_task_info.side_effect = prox_exceptions.ProxmoxConnectionError("read timeout")

            self.assertEqual(userservice.check_state(), types.states.TaskState.RUNNING)
            provider.api.get_task_info.assert_called_once_with("node", "upid", strict=True)
            self.assertEqual(userservice._vmid, vmid)
