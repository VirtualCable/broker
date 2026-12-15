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

import collections.abc
import contextlib
import logging
import random
import time
import typing
from unittest import mock

import requests

from tests.utils import vars
from tests.utils.test import UDSTestCase, UDSTransactionTestCase
from uds.core import types as core_types
from uds.services.Proxmox.proxmox import client as prox_client
from uds.services.Proxmox.proxmox import exceptions as prox_exceptions
from uds.services.Proxmox.proxmox import types as prox_types

logger: logging.Logger = logging.getLogger(__name__)


class TestProxmoxClient(UDSTransactionTestCase):
    # Constants for VMID range for test VM creation
    VMID_BASE: typing.ClassVar[int] = 1_000_000
    VMID_RANGE: typing.ClassVar[int] = 899_999

    resource_group_name: str

    pclient: prox_client.ProxmoxClient

    test_vm: prox_types.VMInfo = prox_types.VMInfo.null()
    pool: prox_types.PoolInfo = prox_types.PoolInfo.null()
    storage: prox_types.StorageInfo = prox_types.StorageInfo.null()
    hagroup: str = ""

    def setUp(self) -> None:
        v = vars.get_vars("proxmox9_alone")
        if not v:
            self.skipTest("No proxmox vars")

        self.pclient = prox_client.ProxmoxClient(
            host=v["host"],
            port=int(v["port"]),
            username=v["username"],
            password=v["password"],
            use_api_token=v["use_api_token"] == "true",
            verify_ssl=False,
        )

        for vm in self.pclient.list_vms():
            if vm.name == v["test_vm"]:
                self.test_vm = self.pclient.get_vm_info(vm.id)  # To ensure we have all the info

        if self.test_vm.is_null():
            self.skipTest("No test vm found")

        for pool in self.pclient.list_pools():
            if pool.id == v["test_pool"]:  # id is the pool name in proxmox
                self.pool = pool

        if self.pool.is_null():
            self.skipTest("No valid pool found")

        for storage in self.pclient.list_storages():
            if storage.storage == v["test_storage"]:
                self.storage = storage

        if self.storage.is_null():
            self.skipTest("No valid storage found")

        if int(v.get("version", "8").split(".", 1)[0]) < 9:
            self.hagroup = v["test_ha_group"]
            # Ensure we have a valid pool, storage and ha group
            if self.hagroup not in self.pclient.list_ha_groups():
                self.skipTest("No valid ha group found")
        else:
            self.hagroup = ""

    def _get_new_vmid(self) -> int:
        MAX_RETRIES: typing.Final[int] = 512  # So we don't loop forever, just in case...
        vmid = 0
        for _ in range(MAX_RETRIES):
            vmid = self.VMID_BASE + random.randint(0, self.VMID_RANGE)  # Get a reasonable vmid
            if self.pclient.is_vmid_available(vmid):
                return vmid
            # All assigned vmid will be left as unusable on UDS until released by time (3 years)
            # This is not a problem at all, in the rare case that a machine id is released from uds db
            # if it exists when we try to create a new one, we will simply try to get another one
        self.fail(f"Could not get a new vmid!!: last tried {vmid}")

    def _wait_for_task(self, exec_result: prox_types.ExecResult, timeout: int = 16) -> None:
        while timeout > 0:
            timeout -= 1
            task_info = self.pclient.get_task_info(exec_result.node, exec_result.upid)
            if task_info.is_running():
                time.sleep(1)
            else:
                return
        raise Exception("Timeout waiting for task to finish")

    @contextlib.contextmanager
    def _create_test_vm(
        self,
        vmid: int | None = None,
        as_linked_clone: bool = False,
        target_node: str | None = None,
        target_storage: str | None = None,
        target_pool: str | None = None,
        must_have_vgpus: bool | None = None,
    ) -> collections.abc.Iterator[prox_types.VMInfo]:
        new_vmid = self._get_new_vmid()
        res: prox_types.VmCreationResult | None = None
        try:
            res = self.pclient.clone_vm(
                vmid=vmid or self.test_vm.id,
                new_vmid=new_vmid,
                name=f"uds-test-{new_vmid}",
                description=f"UDS Test VM {new_vmid} (cloned from {self.test_vm.id})",
                as_linked_clone=as_linked_clone,  # Test VM is not a template, so cannot be linked cloned
                target_node=target_node,
                target_storage=target_storage or self.storage.storage,
                target_pool=target_pool,
                must_have_vgpus=must_have_vgpus,
            )
            # Wait for the task to finish
            self._wait_for_task(res.exec_result)
            yield self.pclient.get_vm_info(res.vmid)
        finally:
            if res:
                # If vm is running, stop it and delete it
                if res.vmid:
                    try:
                        vminfo = self.pclient.get_vm_info(res.vmid)
                        if vminfo.status == prox_types.VMStatus.RUNNING:
                            exec_result = self.pclient.stop_vm(res.vmid)
                            self._wait_for_task(exec_result)
                    except prox_exceptions.ProxmoxError:
                        pass
                self.pclient.delete_vm(res.vmid)

    # Connect is not needed, because setUp will do the connection so if it fails, the test will throw an exception

    def test_get_cluster_info(self) -> None:
        cluster_info = self.pclient.get_cluster_info()
        self.assertIsInstance(cluster_info, prox_types.ClusterInfo)
        # May be no part of a cluster, so cluster_info.cluster can be None
        self.assertIsNotNone(cluster_info.nodes)

    def test_get_cluster_resources(self) -> None:
        res1 = self.pclient.get_cluster_resources("vm")
        res2 = self.pclient.get_cluster_resources("storage")
        res3 = self.pclient.get_cluster_resources("node")
        res4 = self.pclient.get_cluster_resources("sdn")

        self.assertIsInstance(res1, list)
        # ensure can convert to vm info
        for r in res1:
            prox_types.VMInfo.from_dict(r)  # Should not raise

        self.assertIsInstance(res2, list)
        # ensure can convert to storage info
        for r in res2:
            prox_types.StorageInfo.from_dict(r)

        self.assertIsInstance(res3, list)
        # Ensure can convert to node stats
        for r in res3:
            prox_types.NodeStats.from_dict(r)

        self.assertIsInstance(res4, list)

    def test_get_node_networks(self) -> None:
        networks = self.pclient.get_node_networks(self.test_vm.node)
        self.assertIsInstance(networks, list)

    def test_list_node_gpu_devices(self) -> None:
        gpus = self.pclient.list_node_gpu_devices(self.test_vm.node)
        self.assertIsInstance(gpus, list)

    def test_list_node_vgpus(self) -> None:
        vgpus = self.pclient.list_node_vgpus(self.test_vm.node)
        self.assertIsInstance(vgpus, list)
        for vgpu in vgpus:
            self.assertIsInstance(vgpu, prox_types.VGPUInfo)

    def test_node_has_vgpus_available(self) -> None:
        # if no vgpu available, it should return False
        # But here, we only test that the method does not raise an exception
        self.pclient.node_has_vgpus_available(self.test_vm.node, None)

    def test_get_best_node_for_vm(self) -> None:
        node = self.pclient.get_best_node_for_vm()
        # Node should be a NodeStats, and must be part of the nodes got from get_cluster_resources
        if node is None:
            self.fail("No node found")
        self.assertIsInstance(node, prox_types.NodeStats)
        self.assertIn(node.name, [n["node"] for n in self.pclient.get_cluster_resources("node")])

    def test_clone_vm_ok(self) -> None:
        # In fact, use the context manager to test this
        # because it's the same code
        with self._create_test_vm():
            pass  # Just test that it does not raise

    def test_clone_vm_fail_invalid_vmid(self) -> None:
        with self.assertRaises(prox_exceptions.ProxmoxNotFound), self._create_test_vm(vmid=-1):
            pass

    def test_clone_vm_fail_invalid_node(self) -> None:
        with (
            self.assertRaises(prox_exceptions.ProxmoxDoesNotExists),
            self._create_test_vm(target_node="invalid-node"),
        ):
            pass

    def test_clone_vm_fail_invalid_pool(self) -> None:
        with (
            self.assertRaises(prox_exceptions.ProxmoxDoesNotExists),
            self._create_test_vm(target_pool="invalid-pool"),
        ):
            pass

    def test_clone_vm_fail_invalid_storage(self) -> None:
        with (
            self.assertRaises(prox_exceptions.ProxmoxDoesNotExists),
            self._create_test_vm(target_storage="invalid-storage"),
        ):
            pass

    def test_clone_vm_fail_no_vgpus(self) -> None:
        with self.assertRaises(prox_exceptions.ProxmoxError), self._create_test_vm(must_have_vgpus=True):
            pass

    def test_list_ha_groups(self) -> None:
        if self.hagroup == "":
            self.skipTest("No ha groups in this version of proxmox")

        groups = self.pclient.list_ha_groups()
        self.assertIsInstance(groups, list)
        for group in groups:
            self.assertIsInstance(group, str)

        self.assertIn(self.hagroup, groups)

    def test_enable_disable_vm_ha(self) -> None:
        # Should enable HA, but with no ha group because no ha groups are available
        with self._create_test_vm() as vm:
            self.pclient.enable_vm_ha(vm.id, started=False, group=self.hagroup)
            # Ensure it's enabled. Only works for version 9
            ha_resources = self.pclient.list_ha_resources(force=True)
            self.assertIn(f"vm:{vm.id}", ha_resources)
            # On < 9, groups can be enabled. On 9 >, no ha groups exists
            if self.hagroup:
                vminfo = self.pclient.get_vm_info(vm.id, force=True)
                self.assertEqual(vminfo.ha.group, self.hagroup)
            # Disable it
            self.pclient.disable_vm_ha(vm.id)

            ha_resources = self.pclient.list_ha_resources(force=True)
            self.assertNotIn(f"vm:{vm.id}", ha_resources)

            if self.hagroup:
                vminfo = self.pclient.get_vm_info(vm.id, force=True)
                self.assertEqual(vminfo.ha.group, "")

    def test_set_vm_protection(self) -> None:
        with self._create_test_vm() as vm:
            self.pclient.set_vm_protection(vm.id, protection=True)
            vmconfig = self.pclient.get_vm_config(vm.id, force=True)
            self.assertTrue(vmconfig.protection)
            self.pclient.set_vm_protection(vm.id, protection=False)
            vmconfig = self.pclient.get_vm_config(vm.id, force=True)
            self.assertFalse(vmconfig.protection)

    def test_get_guest_ip_address(self) -> None:
        # Should raise an exception, because the test vm is not running
        with self.assertRaises(prox_exceptions.ProxmoxError):
            self.pclient.get_guest_ip_address(self.test_vm.id)

    # delete_vm should work, because the vm is created and deleted in the context manager

    def test_snapshots(self) -> None:
        with self._create_test_vm() as vm:
            # Create snapshot for the vm
            task = self.pclient.create_snapshot(vm.id, name="test-snapshot")
            self._wait_for_task(task)
            snapshots = self.pclient.list_snapshots(vm.id)
            self.assertIsInstance(snapshots, list)
            # should have TWO snapshots, the one created by us and "current"
            self.assertEqual(len(snapshots), 2)
            for snapshot in snapshots:
                self.assertIsInstance(snapshot, prox_types.SnapshotInfo)

            # test-snapshot should be there
            self.assertIn("test-snapshot", [s.name for s in snapshots])

            # Restore the snapshot
            task = self.pclient.restore_snapshot(vm.id, name="test-snapshot")
            self._wait_for_task(task)

            # Delete the snapshot
            task = self.pclient.delete_snapshot(vm.id, name="test-snapshot")
            self._wait_for_task(task)

            snapshots = self.pclient.list_snapshots(vm.id)
            self.assertEqual(len(snapshots), 1)

    # get_task_info should work, because we wait for the task to finish in _wait_for_task

    def test_list_vms(self) -> None:
        vms = self.pclient.list_vms()
        # At least, the test vm should be there :)
        self.assertGreater(len(vms), 0)
        # Assert the test vm is there
        self.assertIn(self.test_vm.id, [i.id for i in vms])

        self.assertGreater(self.test_vm.id, 0)
        self.assertIn(self.test_vm.status, prox_types.VMStatus)
        self.assertTrue(self.test_vm.node)
        self.assertIn(self.test_vm.template, (True, False))

        self.assertIsInstance(self.test_vm.agent, (str, type(None)))
        self.assertIsInstance(self.test_vm.cpus, (int, type(None)))
        self.assertIsInstance(self.test_vm.lock, (str, type(None)))
        self.assertIsInstance(self.test_vm.disk, (int, type(None)))
        self.assertIsInstance(self.test_vm.maxdisk, (int, type(None)))
        self.assertIsInstance(self.test_vm.mem, (int, type(None)))
        self.assertIsInstance(self.test_vm.maxmem, (int, type(None)))
        self.assertIsInstance(self.test_vm.name, (str, type(None)))
        self.assertIsInstance(self.test_vm.pid, (int, type(None)))
        self.assertIsInstance(self.test_vm.qmpstatus, (str, type(None)))
        self.assertIsInstance(self.test_vm.tags, (str, type(None)))
        self.assertIsInstance(self.test_vm.uptime, (int, type(None)))
        self.assertIsInstance(self.test_vm.netin, (int, type(None)))
        self.assertIsInstance(self.test_vm.netout, (int, type(None)))
        self.assertIsInstance(self.test_vm.diskread, (int, type(None)))
        self.assertIsInstance(self.test_vm.diskwrite, (int, type(None)))
        self.assertIsInstance(self.test_vm.vgpu_type, (str, type(None)))

    def test_get_vm_pool_info(self) -> None:
        with self._create_test_vm(target_pool=self.pool.id) as vm:
            vminfo = self.pclient.get_vm_pool_info(vmid=vm.id, poolid=self.pool.id)
            self.assertIsInstance(vminfo, prox_types.VMInfo)
            self.assertEqual(vminfo.id, vm.id)

    # get_vm_info should work, because we get the info of the test vm in setUp

    def test_get_vm_config(self) -> None:
        vmconfig = self.pclient.get_vm_config(self.test_vm.id)
        self.assertIsInstance(vmconfig, prox_types.VMConfiguration)
        self.assertEqual(vmconfig.name, self.test_vm.name)

    def test_set_vm_net_mac(self) -> None:
        with self._create_test_vm() as vm:
            mac = "00:11:22:33:44:55"
            self.pclient.set_vm_net_mac(vm.id, mac)
            vmconfig = self.pclient.get_vm_config(vm.id)
            self.assertEqual(vmconfig.networks[0].macaddr, mac)

    def test_start_stop_vm(self) -> None:
        with self._create_test_vm() as vm:
            task_info = self.pclient.start_vm(vm.id)
            self._wait_for_task(task_info)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.RUNNING)

            task_info = self.pclient.stop_vm(vm.id)
            self._wait_for_task(task_info)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.STOPPED)

    def test_shutdown_vm(self) -> None:
        with self._create_test_vm() as vm:
            task_info = self.pclient.start_vm(vm.id)
            self._wait_for_task(task_info)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.RUNNING)

            start_time = time.time()
            # The VM has no SO, so it will not shutdown gracefully but in 2 seconds will be stopped
            task_info = self.pclient.shutdown_vm(vm.id, timeout=2)
            self._wait_for_task(task_info)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.STOPPED)
            end_time = time.time()
            self.assertGreaterEqual(end_time - start_time, 2)

    def test_suspend_resume_vm(self) -> None:
        with self._create_test_vm() as vm:
            result = self.pclient.start_vm(vm.id)
            self._wait_for_task(result)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.RUNNING)

            result = self.pclient.suspend_vm(vm.id)
            self._wait_for_task(result)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.STOPPED)
            result = self.pclient.resume_vm(vm.id)
            self._wait_for_task(result)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.RUNNING)

    def test_convert_vm_to_template_and_clone(self) -> None:
        with self._create_test_vm() as vm:
            result = self.pclient.convert_vm_to_template(vm.id)
            self._wait_for_task(result)
            self.assertTrue(self.pclient.get_vm_info(vm.id, force=True).template)

            with self._create_test_vm(vmid=vm.id, as_linked_clone=True):
                pass

    def test_get_storage_info(self) -> None:
        storage_info = self.pclient.get_storage_info(self.storage.node, self.storage.storage)
        self.assertIsInstance(storage_info, prox_types.StorageInfo)
        self.assertEqual(storage_info.storage, self.storage.storage)

    def test_list_storages(self) -> None:
        storages = self.pclient.list_storages()
        self.assertIsInstance(storages, list)
        for storage in storages:
            self.assertIsInstance(storage, prox_types.StorageInfo)

        self.assertGreater(len(storages), 0)
        self.assertIn(self.storage.storage, [s.storage for s in storages])

    def test_get_nodes_stats(self) -> None:
        stats = self.pclient.get_nodes_stats()
        self.assertIsInstance(stats, list)
        for stat in stats:
            self.assertIsInstance(stat, prox_types.NodeStats)

        self.assertGreater(len(stats), 0)
        self.assertIn(self.test_vm.node, [s.name for s in stats])

    def test_list_pools(self) -> None:
        pools = self.pclient.list_pools()
        self.assertIsInstance(pools, list)
        for pool in pools:
            self.assertIsInstance(pool, prox_types.PoolInfo)

        self.assertGreater(len(pools), 0)
        self.assertIn(self.pool.id, [p.id for p in pools])

    def test_get_pool_info(self) -> None:
        pool_info = self.pclient.get_pool_info(self.pool.id)
        self.assertIsInstance(pool_info, prox_types.PoolInfo)
        self.assertEqual(pool_info.id, self.pool.id)

    def test_get_console_connection(self) -> None:
        # Create an vm and start it
        with self._create_test_vm() as vm:
            result = self.pclient.start_vm(vm.id)
            self._wait_for_task(result)
            self.assertEqual(self.pclient.get_vm_info(vm.id, force=True).status, prox_types.VMStatus.RUNNING)

            # Get the console connection
            console_info = self.pclient.get_console_connection(vm.id)
            self.assertIsInstance(console_info, core_types.services.ConsoleConnectionInfo)


class TestProxmoxClientRequestErrors(UDSTestCase):
    def test_get_read_timeout_is_a_connection_error(self) -> None:
        pclient = prox_client.ProxmoxClient("host", 8006, "user", "password")
        session = mock.MagicMock()
        session.get.side_effect = requests.ReadTimeout("read timeout=8")
        with (
            mock.patch.object(
                prox_client.ProxmoxClient, "session", new_callable=mock.PropertyMock, return_value=session
            ),
            self.assertRaises(prox_exceptions.ProxmoxConnectionError),
        ):
            pclient.do_get("version")

    def test_snapshot_query_failure_is_hidden_unless_strict(self) -> None:
        pclient = prox_client.ProxmoxClient("host", 8006, "user", "password")
        session = mock.MagicMock()
        session.get.side_effect = requests.ReadTimeout("read timeout=8")
        with mock.patch.object(
            prox_client.ProxmoxClient, "session", new_callable=mock.PropertyMock, return_value=session
        ):
            self.assertIsNone(pclient.get_current_vm_snapshot(100, node="node1"))
            with self.assertRaises(prox_exceptions.ProxmoxConnectionError):
                pclient.get_current_vm_snapshot(100, node="node1", strict=True)

    def test_task_status_timeout_is_strict_only_for_callers_that_ask(self) -> None:
        pclient = prox_client.ProxmoxClient("host", 8006, "user", "password")
        session = mock.MagicMock()
        session.get.side_effect = requests.ReadTimeout("read timeout=8")
        with mock.patch.object(
            prox_client.ProxmoxClient, "session", new_callable=mock.PropertyMock, return_value=session
        ):
            with self.assertRaises(prox_exceptions.ProxmoxNotFound):
                pclient.get_task_info("node1", "UPID:node1:0001")
            with self.assertRaises(prox_exceptions.ProxmoxConnectionError):
                pclient.get_task_info("node1", "UPID:node1:0001", strict=True)


class TestProxmoxClientDisks(UDSTestCase):
    def _client(self) -> prox_client.ProxmoxClient:
        return prox_client.ProxmoxClient("host", 8006, "user", "password")

    def test_existing_disks_are_looked_up_without_the_owner_vmid(self) -> None:
        pclient = self._client()
        content = {
            "data": [
                {"volid": "lookup:vm-100-disk-0"},
                {"volid": "lookup:vm-101-disk-0"},
            ]
        }
        with mock.patch.object(pclient, "do_get", return_value=content) as do_get:
            existing = pclient.get_existing_disks(["lookup:vm-100-disk-0", "lookup:vm-100-disk-1"], "node1")
            self.assertEqual(existing, ["lookup:vm-100-disk-0"])
            url = do_get.call_args[0][0]
            self.assertEqual(url, "nodes/node1/storage/lookup/content")

    def test_storage_volumes_listing_is_shared_between_deletions(self) -> None:
        pclient = self._client()
        content = {"data": [{"volid": "shared:vm-100-disk-0"}]}
        with mock.patch.object(pclient, "do_get", return_value=content) as do_get:
            pclient.list_storage_volumes("node1", "shared")
            pclient.list_storage_volumes("node1", "shared")
            do_get.assert_called_once()

    def test_a_disk_that_vanishes_while_being_deleted_is_not_an_error(self) -> None:
        pclient = self._client()
        with mock.patch.object(
            pclient, "do_delete", side_effect=prox_exceptions.ProxmoxError("500 internal error")
        ) as do_delete:
            pclient.delete_disks(["data:vm-100-disk-0", "data:vm-100-disk-1"], "node1")
            self.assertEqual(do_delete.call_count, 2)

    def test_delete_disks_encodes_volume_slashes(self) -> None:
        pclient = self._client()
        with mock.patch.object(pclient, "do_delete") as do_delete:
            pclient.delete_disks(["data:100/vm-100-disk-0.qcow2"], "node1")
            do_delete.assert_called_once_with(
                "nodes/node1/storage/data/content/100%2Fvm-100-disk-0.qcow2",
                node="node1",
            )


class _NodeSelectionReached(Exception):
    pass


class TestProxmoxBestNodeSelection(UDSTestCase):
    ESC_STORAGE = "ESC_Dorado_NVME"

    def _client(self) -> prox_client.ProxmoxClient:
        return prox_client.ProxmoxClient("host", 8006, "user", "password")

    @staticmethod
    def _node(
        name: str, mem: int = 50, maxmem: int = 100, cpu: float = 0.1, maxcpu: int = 8
    ) -> prox_types.NodeStats:
        return prox_types.NodeStats(
            name=name,
            status="online",
            uptime=1,
            disk=1,
            maxdisk=1,
            level="",
            id=f"node/{name}",
            mem=mem,
            maxmem=maxmem,
            cpu=cpu,
            maxcpu=maxcpu,
        )

    @staticmethod
    def _storage(node: str, storage: str = ESC_STORAGE, active: bool = True) -> prox_types.StorageInfo:
        return prox_types.StorageInfo(
            node=node,
            storage=storage,
            content=("images",),
            type="nfs",
            shared=True,
            active=active,
            used=1,
            avail=1,
            total=2,
        )

    def _patched_cluster(
        self,
        pclient: prox_client.ProxmoxClient,
        nodes: list[prox_types.NodeStats],
        storages: list[prox_types.StorageInfo],
    ) -> contextlib.ExitStack:
        def list_storages(*, node: str | None = None, **kwargs: typing.Any) -> list[prox_types.StorageInfo]:
            return [s for s in storages if node is None or s.node == node]

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(pclient, "get_nodes_stats", return_value=nodes))
        stack.enter_context(mock.patch.object(pclient, "list_storages", side_effect=list_storages))
        stack.enter_context(mock.patch.object(pclient, "list_node_gpu_devices", return_value=[]))
        return stack

    def test_least_loaded_node_is_chosen_without_storage_constraint(self) -> None:
        pclient = self._client()
        nodes = [self._node("ESC-PVE-01", mem=50), self._node("RUE-PVE-03", mem=10)]
        storages = [self._storage("ESC-PVE-01"), self._storage("RUE-PVE-03")]
        with self._patched_cluster(pclient, nodes, storages):
            self.assertEqual(pclient.get_best_node_for_vm().name, "RUE-PVE-03")

    def test_node_without_the_storage_is_not_selected(self) -> None:
        pclient = self._client()
        nodes = [self._node("ESC-PVE-01", mem=50), self._node("RUE-PVE-03", mem=10)]
        storages = [self._storage("ESC-PVE-01")]
        with self._patched_cluster(pclient, nodes, storages):
            node = pclient.get_best_node_for_vm(storage=self.ESC_STORAGE)
            self.assertIsNotNone(node)
            self.assertEqual(node.name, "ESC-PVE-01")

    def test_node_where_the_storage_is_inactive_is_not_selected(self) -> None:
        pclient = self._client()
        nodes = [self._node("ESC-PVE-01", mem=50), self._node("RUE-PVE-03", mem=10)]
        storages = [self._storage("ESC-PVE-01"), self._storage("RUE-PVE-03", active=False)]
        with self._patched_cluster(pclient, nodes, storages):
            node = pclient.get_best_node_for_vm(storage=self.ESC_STORAGE)
            self.assertIsNotNone(node)
            self.assertEqual(node.name, "ESC-PVE-01")

    def test_no_node_with_the_storage_yields_no_node(self) -> None:
        pclient = self._client()
        nodes = [self._node("RUE-PVE-03")]
        storages = [self._storage("RUE-PVE-03", storage="other")]
        with self._patched_cluster(pclient, nodes, storages):
            self.assertIsNone(pclient.get_best_node_for_vm(storage=self.ESC_STORAGE))

    def test_nodes_without_stats_are_skipped_instead_of_dividing_by_zero(self) -> None:
        pclient = self._client()
        nodes = [
            self._node("RUE-PVE-03", mem=0, maxmem=0, cpu=0.0, maxcpu=0),
            self._node("ESC-PVE-01", mem=50),
        ]
        storages = [self._storage("RUE-PVE-03"), self._storage("ESC-PVE-01")]
        with self._patched_cluster(pclient, nodes, storages):
            node = pclient.get_best_node_for_vm()
            self.assertIsNotNone(node)
            self.assertEqual(node.name, "ESC-PVE-01")

    def test_clone_vm_passes_target_storage_to_node_selection(self) -> None:
        pclient = self._client()
        storages = [self._storage("ESC-PVE-01")]
        vminfo = mock.Mock(node="ESC-PVE-01", template=False, vgpu_type=None)
        shared_storage = self._storage("ESC-PVE-01")
        with (
            self._patched_cluster(pclient, [], storages),
            mock.patch.object(pclient, "get_vm_info", return_value=vminfo),
            mock.patch.object(pclient, "get_storage_info", return_value=shared_storage),
            mock.patch.object(pclient, "get_best_node_for_vm", side_effect=_NodeSelectionReached) as best,
            self.assertRaises(_NodeSelectionReached),
        ):
            pclient.clone_vm(100, 101, "name", None, as_linked_clone=False, target_storage=self.ESC_STORAGE)
        self.assertEqual(best.call_args.kwargs["storage"], self.ESC_STORAGE)
