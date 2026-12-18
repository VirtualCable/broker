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
Live tests against a real LXD project, through the broker's real core state machines. Skipped
unless the [lxd] section of test-vars.ini is enabled:

    [lxd]
    enabled = true
    endpoint = https://127.0.0.1:8443
    project = uds-test
    # Trusted by LXD, restricted to the project
    client_cert = /path/to/client.crt
    client_key = /path/to/client.key
    server_fingerprint = <SHA-256 of the server certificate>
    # Two running instances, used as fixed machines (each gets a "uds-snapshot" snapshot)
    fixed_machines = fixed-1,fixed-2
    # A stopped instance, published as the image of the linked clones
    template = tpl-alpine
    # The outage test resets the connections to the API with iptables: run as root on the LXD
    # host, with the endpoint on 127.0.0.1
    outages = true

Author: Selim Masmoudi, selim.masmoudi at auroraiq dot cloud
"""

# Tests read private state on purpose; test names say what they check
# pylint: disable=protected-access,missing-function-docstring

import contextlib
import collections.abc
import subprocess  # nosec: fixed iptables command, test-only
import time
import typing
import urllib.parse
from unittest import mock

from tests.utils import vars as test_vars
from tests.utils.test import UDSTransactionTestCase
from uds.core import types
from uds.core.services.generics.fixed import service as fixed_service
from uds.core.types import deferred_deletion
from uds.core.types.states import TaskState
from uds.services.LXD.lxd import exceptions as lxd_exceptions
from uds.workers import deferred_deleter

from . import fixtures

USERSERVICE_CHECK_INTERVAL: typing.Final[int] = 6  # consts.services.USRV_SUGGESTED_CHECK_INTERVAL
DELETION_WORKER_INTERVAL: typing.Final[int] = 7  # DeferredDeletionWorker.next_execution_delay()


def _read(path: str) -> str:
    with open(path, encoding="utf8") as f:
        return f.read()


class LXDLiveTestCase(UDSTransactionTestCase):
    vars: dict[str, str]

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.vars = test_vars.get_vars("lxd")
        if not self.vars:
            self.skipTest("No lxd vars (enable the [lxd] section in test-vars.ini)")
        self.provider = fixtures.create_provider(
            endpoint=self.vars["endpoint"],
            lxd_project=self.vars["project"],
            client_cert=_read(self.vars["client_cert"]),
            client_key=_read(self.vars["client_key"]),
            server_fingerprint=self.vars["server_fingerprint"],
            timeout=10,
        )
        self.api = self.provider.api

    def run_until_done(self, item: typing.Any, state: TaskState, seconds: int = 300) -> TaskState:
        """
        Calls check_state() while RUNNING, as the core's op checker does.
        """
        end = time.monotonic() + seconds
        while state == TaskState.RUNNING:
            self.assertLess(time.monotonic(), end, f"Still running: {item._queue}")
            time.sleep(2)
            state = item.check_state()
        return state

    def instance_or_none(self, name: str) -> typing.Any:
        try:
            return self.api.get_instance(name)
        except lxd_exceptions.LXDNotFoundError:
            return None


class TestLXDLiveFixedMachines(LXDLiveTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.machines = [m.strip() for m in self.vars.get("fixed_machines", "").split(",") if m.strip()]
        if len(self.machines) < 2:
            self.skipTest("Two fixed_machines are needed")
        for name in self.machines:
            if not self.api.get_state(name).status.is_running():
                self.api.start(name)
        self.service = fixtures.create_service_fixed(self.provider, machines=self.machines, use_snapshots=True)
        # The service's log is a database row (core, not LXD)
        self.enterContext(mock.patch.object(type(self.service), "do_log"))

    def assign(self) -> typing.Any:
        userservice = fixtures.create_userservice_fixed(self.service)
        # Token processing reads the user service database row (core, not LXD)
        self.enterContext(mock.patch.object(userservice, "op_process_token"))
        state = userservice.deploy_for_user(mock.MagicMock())
        self.assertEqual(self.run_until_done(userservice, state), TaskState.FINISHED, userservice._queue)
        return userservice

    @contextlib.contextmanager
    def api_outage(self) -> collections.abc.Generator[None]:
        """
        Resets every connection to the LXD API while active (new and established ones).
        """
        port = str(urllib.parse.urlsplit(self.vars["endpoint"]).port or 8443)
        rule = ["INPUT", "-i", "lo", "-p", "tcp", "--dport", port, "-j", "REJECT", "--reject-with", "tcp-reset"]
        subprocess.run(["iptables", "-I", *rule], check=True)  # nosec: fixed command
        try:
            yield
        finally:
            subprocess.run(["iptables", "-D", *rule], check=True)  # nosec: fixed command

    def test_release_restores_and_frees(self) -> None:
        first = self.assign()
        self.assertEqual(first._vmid, self.machines[0])
        snapshot = self.service.SNAPSHOT_NAME
        self.assertIn(snapshot, self.api.snapshot_names(first._vmid))
        self.assertEqual(self.run_until_done(first, first.destroy()), TaskState.FINISHED, first._queue)
        self.assertTrue(self.api.get_state(first._vmid).status.is_stopped())  # Stopped to be restored
        self.assertIn(snapshot, self.api.snapshot_names(first._vmid))
        self.assertEqual(self.assign()._vmid, self.machines[0])  # Free again

    def test_an_lxd_outage_on_reconnect_parks_the_machine(self) -> None:
        """
        The core's set_ready() (a user reconnecting) calls error() when LXD does not answer: the
        machine is kept out of the pool, never handed to the next user with this user's disk.
        """
        if self.vars.get("outages", "false") != "true":
            self.skipTest("Outage tests disabled (outages = true in the [lxd] section)")
        first = self.assign()
        with self.api_outage():
            self.assertEqual(first.set_ready(), TaskState.ERROR)
        self.assertIn("Error on set_ready", first.error_reason())
        with self.service._assigned_access() as assigned:
            self.assertIn(first._vmid, assigned)
        with self.service.storage.as_dict() as data:
            self.assertEqual(data.get(fixed_service.BROKEN_VMS_STORAGE_KEY, set()), {first._vmid})
        self.assertEqual(self.assign()._vmid, self.machines[1])  # Never the parked one
        self.service.initialize({"machines": self.machines})  # The administrator brings it back
        with self.service._assigned_access() as assigned:
            self.assertNotIn(first._vmid, assigned)


class TestLXDLiveLinkedClones(LXDLiveTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        if not self.vars.get("template"):
            self.skipTest("No template in the [lxd] section")
        self.service = fixtures.create_service(
            self.provider, base_machine=self.vars["template"], remove_duplicates=True, profiles=["default"]
        )
        # The deferred deleter and the duplicate notice read database rows (core, not LXD)
        service_row = mock.MagicMock(uuid=self.service.get_uuid())
        service_row.get_instance.return_value = self.service
        self.enterContext(mock.patch.object(type(self.service), "db_obj", return_value=service_row))
        self.enterContext(mock.patch("uds.models.Service.objects")).get.return_value = service_row
        self.enterContext(mock.patch("uds.core.services.generics.dynamic.userservice.log"))
        publication = fixtures.create_publication(self.service)
        self.assertEqual(self.run_until_done(publication, publication.publish()), TaskState.FINISHED)
        self.image = publication._vmid
        self.addCleanup(self.cleanup)

    def cleanup(self) -> None:
        for instance in self.api.list_instances():
            if self.service.is_our_clone(instance):
                with contextlib.suppress(lxd_exceptions.LXDError):
                    self.api.stop(instance.name, force=True)
                    self.wait_gone(instance.name, delete=True)
        with contextlib.suppress(lxd_exceptions.LXDError):
            self.api.delete_image(self.image)

    def wait_gone(self, name: str, *, delete: bool = False) -> None:
        for _ in range(60):
            if self.instance_or_none(name) is None:
                return
            if delete and not self.api.running_operations_on(name):
                with contextlib.suppress(lxd_exceptions.LXDError):
                    self.api.delete_instance(name)
            time.sleep(1)

    def deploy(self, name: str = "") -> typing.Any:
        userservice = fixtures.create_userservice(self.service, image=self.image)
        if name:
            userservice._name = name
        self.enterContext(mock.patch.object(userservice, "db_obj"))  # Its pool row, for the logs
        return userservice

    def queued_for(self, name: str) -> list[str]:
        queued: list[str] = []
        for group in deferred_deletion.DeferredStorageGroup:
            with deferred_deletion.DeletionInfo.deferred_storage.as_dict(group) as data:
                queued += [i.vmid for i in data.values() if i.vmid.partition("@")[0] == name]
        return queued

    def test_a_queued_deletion_never_deletes_a_newer_clone_with_its_name(self) -> None:
        """
        A leftover clone (its user service gone) is found as duplicate by a new user service with
        the same name and queued for deletion. With the broker's own check intervals, the new clone
        exists before the deferred deleter checks the queued entry again: the entry must end
        without touching it.
        """
        leftover = self.deploy()
        state = leftover.deploy_for_cache(types.services.CacheLevel.L1)
        self.assertEqual(self.run_until_done(leftover, state), TaskState.FINISHED)
        name = leftover._vmid

        userservice = self.deploy(leftover._name)
        worker = deferred_deleter.DeferredDeletionWorker(environment=mock.MagicMock())
        state = userservice.deploy_for_cache(types.services.CacheLevel.L1)
        for tick in range(1, 300):
            time.sleep(1)
            if state == TaskState.RUNNING and tick % USERSERVICE_CHECK_INTERVAL == 0:
                state = userservice.check_state()
            if tick % DELETION_WORKER_INTERVAL == 0:
                worker.run()
            self.assertNotEqual(state, TaskState.ERROR, userservice.error_reason())
            if state == TaskState.FINISHED and not self.queued_for(name):
                break
        self.assertEqual(state, TaskState.FINISHED, userservice._queue)
        self.assertEqual(self.queued_for(name), [], "A deletion is still queued for the new clone's name")
        instance = self.instance_or_none(name)
        self.assertIsNotNone(instance, "The new clone was deleted")
        self.assertTrue(userservice.owns(instance))
