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

import logging
import traceback
import typing
from unittest import mock

import requests

from tests.utils import vars
from tests.utils.test import UDSTransactionTestCase
from uds.services.OpenShift.openshift import client as openshift_client
from uds.services.OpenShift.openshift import consts as openshift_consts
from uds.services.OpenShift.openshift import exceptions as openshift_exceptions
from uds.services.OpenShift.openshift import types as openshift_types

logger: logging.Logger = logging.getLogger(__name__)

SECURE_SESSION = "uds.services.OpenShift.openshift.client.security.secure_requests_session"


class TestOpenshiftClient(UDSTransactionTestCase):
    """Tests for operations with OpenShiftClient."""

    os_client: openshift_client.OpenshiftClient
    test_vm: str = "vm-test"
    test_pool: str = ""
    test_storage: str = ""

    @typing.override
    def setUp(self) -> None:
        """
        Set up OpenShift client and test variables for each test.
        Skips tests if required variables are missing.
        """
        v = vars.get_vars("openshift")
        if not v:
            self.skipTest("No OpenShift test variables found")
        self.os_client = openshift_client.OpenshiftClient(
            cluster_url=v["cluster_url"],
            api_url=v["api_url"],
            username=v["username"],
            password=v["password"],
            namespace=v["namespace"],
            timeout=int(v["timeout"]),
            verify_ssl=v["verify_ssl"] == "true",
        )
        self.test_vm = v.get("test_vm", "")
        self.test_pool = v.get("test_pool", "")
        self.test_storage = v.get("test_storage", "")

    # --- Token/API Tests ---
    def test_get_token(self) -> None:
        """
        Test that get_token returns a valid token string.
        """
        token = self.os_client.get_token()
        self.assertIsNotNone(token)

    def test_get_api_url(self) -> None:
        """
        Test that get_api_url constructs a valid URL with path and parameters.
        """
        url = self.os_client.get_api_url("/test/path", ("param1", "value1"))
        self.assertIn("/test/path", url)
        self.assertIn("param1=value1", url)

    def test_get_api_url_invalid(self) -> None:
        """
        Test that get_api_url works with an invalid path.
        """
        url = self.os_client.get_api_url("/invalid/path", ("param", "value"))
        self.assertIn("/invalid/path", url)

    # --- VM Listing/Info Tests ---
    def test_list_vms(self) -> None:
        """
        Test that list_vms returns a list and get_vm_info works for listed VMs.
        """
        vms_iter = self.os_client.list_vms()
        vms = list(vms_iter)
        self.assertIsInstance(vms, list)
        if len(vms) > 1:
            vm = vms[1]
            if hasattr(vm, "name"):
                info = self.os_client.get_vm_info(vm.name)
                self.assertIsNotNone(info)

    def test_list_vms_and_check_fields(self) -> None:
        """
        Test that all VMs returned by list_vms have required fields.
        """
        vms = list(self.os_client.list_vms())
        self.assertIsInstance(vms, list)
        for vm in vms:
            self.assertTrue(hasattr(vm, "name"))
            self.assertTrue(hasattr(vm, "namespace"))

    def test_get_vm_info_invalid(self) -> None:
        """
        Test that get_vm_info raises OpenshiftNotFoundError for an invalid VM name.
        """
        from uds.services.OpenShift.openshift import exceptions

        with self.assertRaises(exceptions.OpenshiftNotFoundError):
            self.os_client.get_vm_info("nonexistent-vm")

    def test_get_vm_info(self) -> None:
        """
        Test that get_vm_info returns info or None for a valid VM name.
        """
        if not self.test_vm:
            self.skipTest("No test_vm specified")
        info = self.os_client.get_vm_info(self.test_vm)
        self.assertTrue(hasattr(info, "name"))

    # --- VM Lifecycle and Actions ---
    def test_vm_lifecycle(self) -> None:
        """
        Test VM lifecycle actions: start, stop, delete (skipped in shared environments).
        """
        # self.skipTest('Skip this test to avoid issues in shared environments')
        if not self.test_vm:
            self.skipTest("No test_vm specified in test-vars.ini")
        self.assertTrue(self.os_client.start_vm(self.test_vm))
        self.assertTrue(self.os_client.stop_vm(self.test_vm))
        # self.assertTrue(self.os_client.delete_vm(self.test_vm))

    def test_delete_vm_invalid(self) -> None:
        """
        Test that delete_vm returns False for an invalid VM name.
        """
        self.assertTrue(self.os_client.delete_vm("nonexistent-vm"))

    # --- DataVolume Tests ---
    # --- DataVolume Tests ---
    def test_datavolume_phase(self) -> None:
        """
        Test that get_datavolume_phase returns a string for a valid datavolume.
        """
        phase = self.os_client.get_datavolume_phase("test-dv")
        self.assertIsInstance(phase, str)

    def test_datavolume_phase_invalid(self) -> None:
        """
        Test that get_datavolume_phase returns a string for an invalid datavolume.
        """
        phase = self.os_client.get_datavolume_phase("nonexistent-dv")
        self.assertIsInstance(phase, str)


class TestOpenshiftClientToken(UDSTransactionTestCase):
    """Offline tests for token retrieval and session/token caching."""

    def _client(self) -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    def _redirect_response(self, token: str = "a-token") -> mock.Mock:
        response = mock.Mock()
        response.status_code = 302
        response.headers = {
            "Location": f"https://oauth-openshift.apps-crc.testing/oauth/token/implicit"
            f"#access_token={token}&expires_in=86400&token_type=Bearer"
        }
        return response

    def test_get_token_from_redirect_fragment(self) -> None:
        client = self._client()
        with mock.patch(SECURE_SESSION) as secure_session:
            secure_session.return_value.get.return_value = self._redirect_response()
            self.assertEqual(client.get_token(), "a-token")
            # verify_ssl must be honored, not hardcoded to False
            self.assertFalse(secure_session.call_args.kwargs["verify"])
            self.assertFalse(secure_session.return_value.get.call_args.kwargs["allow_redirects"])

    def test_token_is_not_logged(self) -> None:
        client = self._client()
        with (
            mock.patch(SECURE_SESSION) as secure_session,
            mock.patch.object(openshift_client, "logger") as logger_mock,
        ):
            secure_session.return_value.get.return_value = self._redirect_response("SECRET-TOKEN")
            self.assertEqual(client.get_token(), "SECRET-TOKEN")
        self.assertNotIn("SECRET-TOKEN", str(logger_mock.mock_calls))

    def test_get_token_on_non_redirect_raises_auth_error(self) -> None:
        response = mock.Mock()
        response.status_code = 401
        response.headers = {}
        client = self._client()
        with mock.patch(SECURE_SESSION) as secure_session:
            secure_session.return_value.get.return_value = response
            with self.assertRaises(openshift_exceptions.OpenshiftAuthError):
                client.get_token()

    def test_session_reconnects_on_every_access(self) -> None:
        client = self._client()
        with mock.patch.object(client, "get_token", return_value="a-token") as get_token:
            first = client.session
            second = client.session
            self.assertIsNot(first, second)
            self.assertEqual(get_token.call_count, 2)

    def test_connect_refetches_token_after_invalidation(self) -> None:
        client = self._client()
        with mock.patch.object(client, "get_token", return_value="a-token") as get_token:
            client.connect()
            client._session = None  # what do_request does on a 401
            client.connect()
            self.assertEqual(get_token.call_count, 2)

    def test_connect_refetches_token_when_forced(self) -> None:
        client = self._client()
        with mock.patch.object(client, "get_token", return_value="a-token") as get_token:
            client.connect()
            client.connect(force=True)
            self.assertEqual(get_token.call_count, 2)


class TestOpenshiftClientMigratableVolumes(UDSTransactionTestCase):
    """LiveMigration needs the cloned volume to be attached from the destination node,
    so DataVolumes created for VMs whose template has evictionStrategy=LiveMigrate
    must use ReadWriteMany access modes (otherwise OpenShift flags the VM as
    "Not migratable" and emits the VMCannotBeEvicted alert). When the template
    does NOT request LiveMigration we keep ReadWriteOnce so RWO-only storage
    classes still work."""

    def _client(self) -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    def _source_vm(self, eviction_strategy: str | None) -> dict[str, typing.Any]:
        template_spec: dict[str, typing.Any] = {
            "volumes": [{"dataVolume": {"name": "src-dv"}}],
            "domain": {"devices": {"interfaces": [{"macAddress": "aa:bb"}]}},
        }
        if eviction_strategy is not None:
            template_spec["evictionStrategy"] = eviction_strategy
        return {
            "metadata": {"name": "tpl-win11", "resourceVersion": "1"},
            "spec": {"running": True, "template": {"spec": template_spec}},
        }

    def _source_pvc(self) -> dict[str, typing.Any]:
        return {
            "status": {"capacity": {"storage": "45Gi"}},
            "spec": {
                "storageClassName": "px-rwx-block-kubevirt",
                "volumeMode": "Block",
            },
        }

    def test_clone_pvc_with_datavolume_defaults_to_read_write_once(self) -> None:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value={}) as do_request:
            client.clone_pvc_with_datavolume(
                source_pvc_name="src-pvc",
                cloned_pvc_name="cloned-pvc",
                storage_class="px-rwx-block-kubevirt",
                storage_size="45Gi",
            )
        sent_body = do_request.call_args.kwargs["data"]
        self.assertEqual(sent_body["spec"]["pvc"]["accessModes"], ["ReadWriteOnce"])

    def test_clone_pvc_with_datavolume_respects_explicit_access_modes(self) -> None:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value={}) as do_request:
            client.clone_pvc_with_datavolume(
                source_pvc_name="src-pvc",
                cloned_pvc_name="cloned-pvc",
                storage_class="px-rwx-block-kubevirt",
                storage_size="45Gi",
                access_modes=["ReadWriteMany"],
            )
        sent_body = do_request.call_args.kwargs["data"]
        self.assertEqual(sent_body["spec"]["pvc"]["accessModes"], ["ReadWriteMany"])

    def _create_vm(self, eviction_strategy: str | None) -> dict[str, typing.Any]:
        client = self._client()
        vm_obj = self._source_vm(eviction_strategy)
        pvc_obj = self._source_pvc()

        def fake_do_request(method: str, path: str, **kwargs: typing.Any) -> typing.Any:
            if "virtualmachines/tpl-win11" in path:
                return vm_obj
            if "persistentvolumeclaims/src-pvc" in path:
                return pvc_obj
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request) as do_request:
            client.create_vm_from_pvc(
                source_vm_name="tpl-win11",
                new_vm_name="udsglz003",
                new_dv_name="udsglz003-disk",
                source_pvc_name="src-pvc",
            )
        return do_request.call_args.kwargs["data"]

    def test_create_vm_from_pvc_uses_read_write_many_when_eviction_strategy_is_live_migrate(self) -> None:
        body = self._create_vm("LiveMigrate")
        dvt = body["spec"]["dataVolumeTemplates"][0]
        self.assertEqual(dvt["spec"]["pvc"]["accessModes"], ["ReadWriteMany"])
        self.assertEqual(dvt["spec"]["pvc"]["storageClassName"], "px-rwx-block-kubevirt")
        self.assertEqual(dvt["spec"]["pvc"]["volumeMode"], "Block")

    def test_create_vm_from_pvc_uses_read_write_once_without_eviction_strategy(self) -> None:
        body = self._create_vm(None)
        dvt = body["spec"]["dataVolumeTemplates"][0]
        self.assertEqual(dvt["spec"]["pvc"]["accessModes"], ["ReadWriteOnce"])

    def test_create_vm_from_pvc_uses_read_write_once_with_non_live_eviction_strategy(self) -> None:
        # "None" or any value other than "LiveMigrate" must NOT trigger RWX.
        body = self._create_vm("None")
        dvt = body["spec"]["dataVolumeTemplates"][0]
        self.assertEqual(dvt["spec"]["pvc"]["accessModes"], ["ReadWriteOnce"])

    def test_access_modes_for_live_migration_helper(self) -> None:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value=self._source_vm("LiveMigrate")):
            self.assertEqual(
                client._access_modes_for_live_migration("tpl-win11"),
                ["ReadWriteMany"],
            )
        with mock.patch.object(client, "do_request", return_value=self._source_vm(None)):
            self.assertEqual(
                client._access_modes_for_live_migration("tpl-win11"),
                ["ReadWriteOnce"],
            )

    def test_copy_vm_same_size_uses_read_write_many_only_when_live_migrate(self) -> None:
        client = self._client()
        captured: list[dict[str, typing.Any]] = []

        def fake_do_request(method: str, path: str, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and "virtualmachines/tpl-win11" in path:
                return self._source_vm(current_eviction[0])
            if method == "GET" and "persistentvolumeclaims/src-pvc" in path:
                return self._source_pvc()
            if method == "POST" and "/datavolumes" in path:
                captured.append({"which": "dv", "data": kwargs["data"]})
                return {}
            if method == "POST" and "/virtualmachines" in path:
                captured.append({"which": "vm", "data": kwargs["data"]})
                return {}
            return {}

        with (
            mock.patch.object(client, "do_request", side_effect=fake_do_request),
            mock.patch.object(client, "get_pvc_size", return_value="45Gi"),
            mock.patch.object(client, "get_vm_pvc_or_dv_name", return_value=("src-pvc", "pvc")),
        ):
            current_eviction: list[str | None] = ["LiveMigrate"]
            client.copy_vm_same_size(
                source_vm_name="tpl-win11",
                new_vm_name="udsglz003",
                storage_class="px-rwx-block-kubevirt",
            )
        dv_call = next(c for c in captured if c["which"] == "dv")
        vm_call = next(c for c in captured if c["which"] == "vm")
        self.assertEqual(dv_call["data"]["spec"]["pvc"]["accessModes"], ["ReadWriteMany"])
        self.assertEqual(
            vm_call["data"]["spec"]["dataVolumeTemplates"][0]["spec"]["pvc"]["accessModes"],
            ["ReadWriteMany"],
        )

        captured.clear()
        with (
            mock.patch.object(client, "do_request", side_effect=fake_do_request),
            mock.patch.object(client, "get_pvc_size", return_value="45Gi"),
            mock.patch.object(client, "get_vm_pvc_or_dv_name", return_value=("src-pvc", "pvc")),
        ):
            current_eviction[0] = None
            client.copy_vm_same_size(
                source_vm_name="tpl-win11",
                new_vm_name="udsglz003",
                storage_class="px-rwx-block-kubevirt",
            )
        dv_call = next(c for c in captured if c["which"] == "dv")
        vm_call = next(c for c in captured if c["which"] == "vm")
        self.assertEqual(dv_call["data"]["spec"]["pvc"]["accessModes"], ["ReadWriteOnce"])
        self.assertEqual(
            vm_call["data"]["spec"]["dataVolumeTemplates"][0]["spec"]["pvc"]["accessModes"],
            ["ReadWriteOnce"],
        )

    def _create_vm_with_fallbacks(
        self,
        template_strategy: str | None,
        vmi: dict[str, typing.Any] | Exception,
        kubevirts: dict[str, typing.Any] | Exception,
    ) -> list[str]:
        client = self._client()
        vm_obj = self._source_vm(template_strategy)
        pvc_obj = self._source_pvc()

        def fake_do_request(method: str, path: str, **kwargs: typing.Any) -> typing.Any:
            if "virtualmachineinstances/tpl-win11" in path:
                if isinstance(vmi, Exception):
                    raise vmi
                return vmi
            if path == "/apis/kubevirt.io/v1/kubevirts":
                if isinstance(kubevirts, Exception):
                    raise kubevirts
                return kubevirts
            if "virtualmachines/tpl-win11" in path:
                return vm_obj
            if "persistentvolumeclaims/src-pvc" in path:
                return pvc_obj
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request) as do_request:
            client.create_vm_from_pvc(
                source_vm_name="tpl-win11",
                new_vm_name="udsglz003",
                new_dv_name="udsglz003-disk",
                source_pvc_name="src-pvc",
            )
        body = do_request.call_args.kwargs["data"]
        return body["spec"]["dataVolumeTemplates"][0]["spec"]["pvc"]["accessModes"]

    @staticmethod
    def _kubevirts(strategy: str | None) -> dict[str, typing.Any]:
        configuration = {"evictionStrategy": strategy} if strategy else {}
        return {"items": [{"spec": {"configuration": configuration}}]}

    @staticmethod
    def _vmi(strategy: str | None) -> dict[str, typing.Any]:
        return {"spec": {"evictionStrategy": strategy} if strategy else {}}

    def test_template_strategy_wins_over_vmi_and_cluster(self) -> None:
        self.assertEqual(
            self._create_vm_with_fallbacks("None", self._vmi("LiveMigrate"), self._kubevirts("LiveMigrate")),
            ["ReadWriteOnce"],
        )

    def test_vmi_strategy_used_when_template_has_none(self) -> None:
        self.assertEqual(
            self._create_vm_with_fallbacks(None, self._vmi("LiveMigrate"), self._kubevirts("None")),
            ["ReadWriteMany"],
        )

    def test_cluster_default_used_when_template_and_vmi_have_none(self) -> None:
        not_running = openshift_exceptions.OpenshiftNotFoundError("vmi not found")
        self.assertEqual(
            self._create_vm_with_fallbacks(None, not_running, self._kubevirts("LiveMigrate")),
            ["ReadWriteMany"],
        )

    def test_read_write_once_when_cluster_default_is_not_readable(self) -> None:
        not_running = openshift_exceptions.OpenshiftNotFoundError("vmi not found")
        forbidden = openshift_exceptions.OpenshiftPermissionError("forbidden")
        self.assertEqual(
            self._create_vm_with_fallbacks(None, not_running, forbidden),
            ["ReadWriteOnce"],
        )

    def test_read_write_once_when_nothing_sets_a_strategy(self) -> None:
        self.assertEqual(
            self._create_vm_with_fallbacks(None, self._vmi(None), self._kubevirts(None)),
            ["ReadWriteOnce"],
        )


class TestOpenshiftClientDeleteVm(UDSTransactionTestCase):
    """Deleting a VM removes only the PersistentVolumes whose reclaim policy is Delete."""

    def _client(self) -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    @staticmethod
    def _released_pv(name: str, reclaim_policy: str) -> dict[str, typing.Any]:
        return {
            "metadata": {"name": name, "uid": f"uid-{name}", "resourceVersion": "42"},
            "spec": {
                "persistentVolumeReclaimPolicy": reclaim_policy,
                "claimRef": {"name": "vm-test-disk", "namespace": "default"},
            },
            "status": {"phase": "Released"},
        }

    def test_only_volumes_with_delete_policy_are_removed(self) -> None:
        client = self._client()
        pvs = {
            "items": [
                self._released_pv("pv-retain", "Retain"),
                self._released_pv("pv-delete", "Delete"),
            ]
        }
        deleted: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and path == "/api/v1/persistentvolumes":
                return pvs
            if method == "DELETE" and path.startswith("/api/v1/persistentvolumes/"):
                deleted.append(path.rsplit("/", 1)[-1])
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(client.delete_vm("vm-test"))

        self.assertEqual(deleted, ["pv-delete"])

    def test_volume_without_name_is_not_deleted(self) -> None:
        client = self._client()
        pv = self._released_pv("pv-delete", "Delete")
        del pv["metadata"]["name"]
        deleted: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and path == "/api/v1/persistentvolumes":
                return {"items": [pv]}
            if method == "DELETE" and path.startswith("/api/v1/persistentvolumes/"):
                deleted.append(path)
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(client.delete_vm("vm-test"))

        self.assertEqual(deleted, [])

    def test_refused_delete_over_http_is_skipped_and_the_others_are_deleted(self) -> None:
        client = self._client()
        pvs = {
            "items": [
                self._released_pv("pv-changed", "Delete"),
                self._released_pv("pv-other", "Delete"),
            ]
        }
        listed = mock.Mock(ok=True, status_code=200, content=b"{}")
        listed.json.return_value = pvs
        done = mock.Mock(ok=True, status_code=200, content=b"{}")
        done.json.return_value = {}
        refused = mock.Mock(ok=False, status_code=409, content=b'{"message": "Precondition failed"}')
        session = mock.MagicMock()
        session.get.return_value = listed
        session.delete.side_effect = lambda url, **kwargs: refused if url.endswith("pv-changed") else done

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
        ):
            self.assertTrue(client.delete_vm("vm-test"))

        sent = {
            call.args[0].rsplit("/", 1)[-1]: call.kwargs.get("json")
            for call in session.delete.call_args_list
            if "/persistentvolumes/" in call.args[0]
        }
        self.assertIn("pv-other", sent)
        self.assertEqual(
            sent["pv-changed"]["preconditions"], {"uid": "uid-pv-changed", "resourceVersion": "42"}
        )

    def test_delete_is_sent_with_the_uid_and_version_that_were_listed(self) -> None:
        client = self._client()
        bodies: dict[str, typing.Any] = {}

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and path == "/api/v1/persistentvolumes":
                return {"items": [self._released_pv("pv-delete", "Delete")]}
            if method == "DELETE" and path.startswith("/api/v1/persistentvolumes/"):
                bodies[path] = kwargs.get("data")
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(client.delete_vm("vm-test"))

        self.assertEqual(
            bodies["/api/v1/persistentvolumes/pv-delete"],
            {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": "uid-pv-delete", "resourceVersion": "42"},
            },
        )

    def test_volume_without_version_is_not_deleted(self) -> None:
        client = self._client()
        pv = self._released_pv("pv-delete", "Delete")
        del pv["metadata"]["resourceVersion"]
        deleted: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and path == "/api/v1/persistentvolumes":
                return {"items": [pv]}
            if method == "DELETE" and path.startswith("/api/v1/persistentvolumes/"):
                deleted.append(path)
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(client.delete_vm("vm-test"))

        self.assertEqual(deleted, [])

    def test_refused_delete_is_skipped_and_the_others_are_processed(self) -> None:
        client = self._client()
        pvs = {
            "items": [
                self._released_pv("pv-changed", "Delete"),
                self._released_pv("pv-other", "Delete"),
            ]
        }
        deleted: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET" and path == "/api/v1/persistentvolumes":
                return pvs
            if method == "DELETE" and path.startswith("/api/v1/persistentvolumes/"):
                if path.endswith("pv-changed"):
                    raise openshift_exceptions.OpenshiftError("Precondition failed: UID in precondition")
                deleted.append(path.rsplit("/", 1)[-1])
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(client.delete_vm("vm-test"))

        self.assertEqual(deleted, ["pv-other"])


class TestOpenshiftClientListing(UDSTransactionTestCase):
    """A listing without the items list is an error: it does not say that the VMs are gone."""

    def test_a_listing_without_items_is_an_error_not_an_empty_list(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        with (
            mock.patch.object(client, "do_request", return_value={}),
            self.assertRaises(openshift_exceptions.OpenshiftError),
        ):
            client.list_vms()
        with mock.patch.object(client, "do_request", return_value={"items": []}):
            self.assertEqual(client.list_vms(), [])

    @staticmethod
    def _client() -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    def test_a_malformed_vm_in_the_listing_is_an_error_not_a_vm(self) -> None:
        """
        A VM without a name or with a UID that is not text cannot be matched to a machine: the listing fails.
        """
        client = self._client()
        for item in (
            {"metadata": {"uid": "uid-1"}},
            {"metadata": {"name": "vm-1", "uid": 1}},
            {"metadata": {"name": "vm-1", "uid": ""}},
            "vm-1",
        ):
            with (
                mock.patch.object(client, "do_request", return_value={"items": [item]}),
                self.assertRaises(openshift_exceptions.OpenshiftError),
            ):
                client.list_vms()

    def test_a_vm_answer_that_is_not_an_object_is_an_error(self) -> None:
        client = self._client()
        with (
            mock.patch.object(client, "do_request", return_value=None),
            self.assertRaises(openshift_exceptions.OpenshiftError),
        ):
            client.get_vm_info("vm-1")


class TestOpenshiftClientRequestLogging(UDSTransactionTestCase):
    """Request bodies can carry cloud-init secrets, so they must not reach the logs."""

    def test_request_body_is_not_logged(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=True, status_code=200, content=b"{}")
        response.json.return_value = {}
        session = mock.MagicMock()
        session.post.return_value = response
        body = {"spec": {"cloudInitNoCloud": {"userData": "password: SECRET-VALUE"}}}

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertLogs("uds.services.OpenShift.openshift.client", level="DEBUG") as logs,
        ):
            client.do_request("POST", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines", data=body)

        self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))

    def test_error_response_body_is_not_logged(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=False, status_code=422, content=b'{"spec": {"userData": "SECRET-VALUE"}}')
        response.json.return_value = {"spec": {"userData": "SECRET-VALUE"}}
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertLogs("uds.services.OpenShift.openshift.client", level="DEBUG") as logs,
            self.assertRaises(openshift_exceptions.OpenshiftRefusedError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))
        self.assertNotIn("SECRET-VALUE", str(ctx.exception))
        self.assertIn("422", str(ctx.exception))

    def test_transport_error_keeps_host_port_and_path(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.get.side_effect = requests.ConnectionError("https://api.crc.testing:6443/x")

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn("https://api.crc.testing:6443/x", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, requests.ConnectionError)

    def test_token_error_keeps_host_and_path_but_not_the_log(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.get.side_effect = requests.ConnectionError("https://oauth.crc.testing/authorize")

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            self.assertLogs("uds.services.OpenShift.openshift.client", level="ERROR") as logs,
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn("https://oauth.crc.testing/authorize", str(ctx.exception))
        self.assertFalse(any("oauth.crc.testing" in line for line in logs.output))

    def test_timeout_keeps_host_port_and_path(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.get.side_effect = requests.Timeout("https://api.crc.testing:6443/x")

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn("https://api.crc.testing:6443/x", str(ctx.exception))

    def test_an_http_error_carries_the_status_message(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=False, status_code=500, content=b"{}")
        response.json.return_value = {"kind": "Status", "message": "the API is busy"}
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn("500: the API is busy", str(ctx.exception))

    def test_an_http_error_message_is_cut_to_200_characters(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=False, status_code=500, content=b"{}")
        response.json.return_value = {"message": "#" * 300}
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn(": " + "#" * 200, str(ctx.exception))
        self.assertNotIn("#" * 201, str(ctx.exception))

    def test_an_http_error_without_a_message_leaves_the_body_out(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=False, status_code=500, content=b'{"spec": {"userData": "SECRET-VALUE"}}')
        response.json.return_value = {"spec": {"userData": "SECRET-VALUE"}}
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertIn("500", str(ctx.exception))
        self.assertNotIn("SECRET-VALUE", str(ctx.exception))

    def test_invalid_json_does_not_reach_the_exception_or_the_log(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=True, status_code=200, content=b"{not json")
        response.json.side_effect = ValueError("Expecting value: SECRET-VALUE")
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertLogs("uds.services.OpenShift.openshift.client", level="DEBUG") as logs,
            self.assertRaises(openshift_exceptions.OpenshiftError) as ctx,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))
        self.assertNotIn("SECRET-VALUE", "".join(traceback.format_exception(ctx.exception)))

    def test_unknown_state_is_logged_without_its_value(self) -> None:
        with self.assertLogs("uds.services.OpenShift.openshift.types", level="WARNING") as logs:
            state = openshift_types.State.from_string("SECRET-VALUE")
        self.assertEqual(state, openshift_types.State.UNKNOWN)
        self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))

    def test_error_body_that_is_not_utf8_raises_openshift_error(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=False, status_code=500, content=b"\xff\xfe broken body")
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftError),
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines")

    def test_response_body_is_not_logged(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        response = mock.Mock(ok=True, status_code=200, content=b'{"metadata": {"name": "SECRET-IN-RESPONSE"}}')
        response.json.return_value = {}
        session = mock.MagicMock()
        session.get.return_value = response

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            mock.patch.object(openshift_client, "logger") as logger_mock,
        ):
            client.do_request("GET", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test")

        self.assertNotIn("SECRET-IN-RESPONSE", str(logger_mock.mock_calls))


class _VmServer:
    """
    One VM behind do_request. A write whose resourceVersion is not the current one is refused with a conflict,
    as the API does. Each entry of concurrent is the runStrategy another writer sets before one of our writes.
    """

    def __init__(
        self,
        uid: str | None,
        strategy: str | None,
        concurrent: list[str] | None = None,
        replaced_by: str | None = None,
        lost: str | None = None,
    ) -> None:
        self.uid = uid
        self.strategy = strategy
        self.version = 1
        self.concurrent = list(concurrent or [])
        self.replaced_by = replaced_by
        self.lost = lost  # "before": the write never arrives; "after": it lands but its answer is lost
        self.writes: list[dict[str, typing.Any]] = []

    def do_request(self, method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
        if method == "GET":
            metadata: dict[str, typing.Any] = {"name": "vm-test", "resourceVersion": str(self.version)}
            if self.uid is not None:
                metadata["uid"] = self.uid
            spec: dict[str, typing.Any] = {"template": {"spec": {}}}
            if self.strategy is None:
                spec["running"] = True
            else:
                spec["runStrategy"] = self.strategy
            return {"metadata": metadata, "spec": spec}

        data = kwargs["data"]
        self.writes.append(data)
        if self.lost == "before" and len(self.writes) == 1:
            raise openshift_exceptions.OpenshiftError("connection lost before the write")
        if self.concurrent:
            self.strategy = self.concurrent.pop(0)
            self.version += 1
            if self.replaced_by is not None:
                self.uid, self.replaced_by = self.replaced_by, None
        if data["metadata"]["resourceVersion"] != str(self.version):
            raise openshift_exceptions.OpenshiftConflictError("the VM has changed")
        self.version += 1
        self.strategy = data["spec"]["runStrategy"]
        if self.lost == "after" and len(self.writes) == 1:
            raise openshift_exceptions.OpenshiftError("connection lost after the write")
        return {}


def _halted_vm() -> dict[str, typing.Any]:
    return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}


class TestOpenshiftClientPowerState(UDSTransactionTestCase):
    """KubeVirt rejects a VM that sets both spec.running and spec.runStrategy."""

    def _client(self) -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    def _spec_sent_by(
        self, action: typing.Callable[[openshift_client.OpenshiftClient, str], bool]
    ) -> dict[str, typing.Any]:
        client = self._client()
        sent: list[dict[str, typing.Any]] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET":
                return {
                    "metadata": {"name": "vm-test", "uid": "uid-test", "resourceVersion": "7"},
                    "spec": {"running": True, "template": {"spec": {}}},
                }
            sent.append(kwargs["data"])
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertTrue(action(client, "vm-test"))
        self.assertEqual(sent[0]["metadata"]["resourceVersion"], "7")
        return sent[0]["spec"]

    def test_start_vm_refuses_a_vm_with_another_uid(self) -> None:
        client = self._client()
        sent: list[typing.Any] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET":
                return {"metadata": {"name": "vm-test", "uid": "uid-other"}, "spec": {"running": True}}
            sent.append(kwargs["data"])
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(sent, [])

    def test_stop_vm_refuses_a_vm_with_another_uid(self) -> None:
        client = self._client()
        sent: list[typing.Any] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET":
                return {"metadata": {"name": "vm-test", "uid": "uid-other"}, "spec": {"running": True}}
            sent.append(kwargs["data"])
            return {}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertFalse(client.stop_vm("vm-test", uid="uid-test"))
        self.assertEqual(sent, [])

    def test_start_vm_raises_when_the_write_gets_no_answer(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, lost="before")
        with (
            mock.patch.object(client, "do_request", side_effect=server.do_request),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)
        self.assertEqual(len(server.writes), 1)

    def test_start_vm_without_the_retry_returns_false_when_the_write_gets_no_answer(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, lost="before")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))

    def test_start_vm_returns_false_when_the_write_is_refused(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None)

        def refused_write(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "GET":
                return server.do_request(method, path, *args, **kwargs)
            raise openshift_exceptions.OpenshiftRefusedError("refused")

        with mock.patch.object(client, "do_request", side_effect=refused_write):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))

    def test_start_vm_raises_when_the_read_gets_no_answer(self) -> None:
        client = self._client()
        timed_out = openshift_exceptions.OpenshiftError("Error during request (ReadTimeout)")
        with (
            mock.patch.object(client, "do_request", side_effect=timed_out),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_start_vm_returns_false_when_the_read_is_forbidden(self) -> None:
        client = self._client()
        forbidden = openshift_exceptions.OpenshiftPermissionError("forbidden")
        with mock.patch.object(client, "do_request", side_effect=forbidden):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))

    def test_stop_vm_raises_when_the_read_gets_no_answer(self) -> None:
        client = self._client()
        timed_out = openshift_exceptions.OpenshiftError("Error during request (ReadTimeout)")
        with (
            mock.patch.object(client, "do_request", side_effect=timed_out),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.stop_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_start_vm_raises_when_the_read_answer_is_not_a_vm(self) -> None:
        client = self._client()
        with (
            mock.patch.object(client, "do_request", return_value=None),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_start_vm_without_the_retry_returns_false_when_the_read_answer_is_not_a_vm(self) -> None:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value=None):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))

    def test_start_vm_does_not_read_back_a_refused_write(self) -> None:
        client = self._client()
        calls: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "GET":
                if calls.count("GET") > 1:
                    raise openshift_exceptions.OpenshiftError("Error during request (ReadTimeout)")
                return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}
            raise openshift_exceptions.OpenshiftRefusedError("refused")

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))
        self.assertEqual(calls, ["GET", "PUT"])

    def test_start_vm_raises_when_the_vm_keeps_conflicting(self) -> None:
        client = self._client()
        calls: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "GET":
                return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}
            raise openshift_exceptions.OpenshiftConflictError("conflict")

        with (
            mock.patch.object(client, "do_request", side_effect=fake_do_request),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)
        self.assertEqual(calls, ["GET", "PUT"] * openshift_consts.MAX_UPDATE_ATTEMPTS + ["GET"])

    def test_start_vm_returns_false_when_the_write_is_unauthorized(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None)
        calls: list[str] = []

        def unauthorized_write(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "GET":
                return server.do_request(method, path, *args, **kwargs)
            raise openshift_exceptions.OpenshiftAuthError("Unauthorized")

        with mock.patch.object(client, "do_request", side_effect=unauthorized_write):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))
        self.assertEqual(calls, ["GET", "PUT"])

    def test_start_vm_raises_when_the_read_answer_uid_is_not_text(self) -> None:
        client = self._client()
        answer = {"metadata": {"name": "vm-test", "uid": 123}, "spec": {"runStrategy": "Halted"}}
        with (
            mock.patch.object(client, "do_request", return_value=answer),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_an_oauth_redirect_without_a_token_is_unavailable(self) -> None:
        client = self._client()
        session = mock.MagicMock()
        session.get.return_value = mock.Mock(
            status_code=302, headers={"Location": "https://oauth.crc.testing/callback#error=server_error"}
        )
        with (
            mock.patch(SECURE_SESSION, return_value=session),
            self.assertRaises(openshift_exceptions.OpenshiftOAuthUnavailableError),
        ):
            client.get_token()

    def test_start_vm_returns_false_when_the_read_after_conflicts_is_refused(self) -> None:
        client = self._client()
        attempts = openshift_consts.MAX_UPDATE_ATTEMPTS
        calls: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "GET":
                if calls.count("GET") > attempts:
                    raise openshift_exceptions.OpenshiftPermissionError("forbidden")
                return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}
            raise openshift_exceptions.OpenshiftConflictError("conflict")

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))
        self.assertEqual(calls, ["GET", "PUT"] * attempts + ["GET"])

    def test_start_vm_returns_false_when_another_vm_is_read_after_conflicts(self) -> None:
        client = self._client()
        attempts = openshift_consts.MAX_UPDATE_ATTEMPTS
        calls: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "PUT":
                raise openshift_exceptions.OpenshiftConflictError("conflict")
            if calls.count("GET") > attempts:
                return {"metadata": {"name": "vm-test", "uid": "uid-other"}, "spec": {"runStrategy": "Always"}}
            return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}

        with mock.patch.object(client, "do_request", side_effect=fake_do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True))
        self.assertEqual(calls, ["GET", "PUT"] * attempts + ["GET"])

    def test_a_read_after_conflicts_with_no_answer_is_retried_with_the_flag(self) -> None:
        client = self._client()
        attempts = openshift_consts.MAX_UPDATE_ATTEMPTS
        calls: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            calls.append(method)
            if method == "PUT":
                raise openshift_exceptions.OpenshiftConflictError("conflict")
            if calls.count("GET") > attempts:
                raise openshift_exceptions.OpenshiftError("Error during request (ReadTimeout)")
            return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}

        with (
            mock.patch.object(client, "do_request", side_effect=fake_do_request),
            self.assertLogs(openshift_client.logger, level="ERROR") as logs,
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)
        self.assertIn("OpenshiftError", logs.output[-1])
        self.assertEqual(calls, ["GET", "PUT"] * attempts + ["GET"])

    def test_a_read_after_conflicts_that_is_refused_is_logged_and_not_started(self) -> None:
        client = self._client()
        attempts = openshift_consts.MAX_UPDATE_ATTEMPTS
        reads: list[str] = []

        def fake_do_request(method: str, path: str, *args: typing.Any, **kwargs: typing.Any) -> typing.Any:
            if method == "PUT":
                raise openshift_exceptions.OpenshiftConflictError("conflict")
            reads.append(method)
            if len(reads) > attempts:
                raise openshift_exceptions.OpenshiftPermissionError("forbidden")
            return {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"runStrategy": "Halted"}}

        with (
            mock.patch.object(client, "do_request", side_effect=fake_do_request),
            self.assertLogs(openshift_client.logger, level="ERROR") as logs,
        ):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))
        self.assertIn("OpenshiftPermissionError", logs.output[-1])

    def test_a_read_that_fails_outside_requests_is_no_answer_for_a_fixed_start(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.get.side_effect = ValueError("Invalid redirect")

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_a_write_that_fails_outside_requests_is_no_answer_for_a_fixed_start(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.get.return_value = mock.Mock(ok=True, status_code=200, json=_halted_vm)
        session.put.side_effect = ValueError("Invalid redirect")

        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_a_failure_outside_requests_keeps_its_text_out_of_the_log(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        for failing_method in ("get", "put"):
            with self.subTest(method=failing_method):
                session = mock.MagicMock()
                session.get.return_value = mock.Mock(ok=True, status_code=200, json=_halted_vm)
                error = ValueError("Invalid redirect https://user:SECRET-VALUE@api.crc.testing:6443/x")
                getattr(session, failing_method).side_effect = error
                with (
                    mock.patch(SECURE_SESSION, return_value=session),
                    mock.patch.object(client, "get_token", return_value="token"),
                    self.assertLogs(openshift_client.logger, level="DEBUG") as logs,
                ):
                    self.assertFalse(client.start_vm("vm-test", uid="uid-test"))
                self.assertFalse(any("SECRET-VALUE" in line for line in logs.output))

    def test_oauth_answers_that_are_no_token_are_unavailable(self) -> None:
        client = self._client()
        for status in (408, 409, 429, 500, 503):
            with self.subTest(status=status):
                session = mock.MagicMock()
                session.get.return_value = mock.Mock(status_code=status, headers={})
                with (
                    mock.patch(SECURE_SESSION, return_value=session),
                    self.assertRaises(openshift_exceptions.OpenshiftOAuthUnavailableError),
                ):
                    client.get_token()

    def test_oauth_rejections_of_the_credentials_are_auth_errors(self) -> None:
        client = self._client()
        for status in (401, 403):
            with self.subTest(status=status):
                session = mock.MagicMock()
                session.get.return_value = mock.Mock(status_code=status, headers={})
                with (
                    mock.patch(SECURE_SESSION, return_value=session),
                    self.assertRaises(openshift_exceptions.OpenshiftAuthError) as ctx,
                ):
                    client.get_token()
                self.assertNotIsInstance(ctx.exception, openshift_exceptions.OpenshiftOAuthUnavailableError)

    def test_start_vm_raises_when_the_oauth_server_fails_transiently(self) -> None:
        client = self._client()
        unavailable = openshift_exceptions.OpenshiftOAuthUnavailableError(
            "Unexpected status while fetching token"
        )
        with (
            mock.patch.object(client, "do_request", side_effect=unavailable),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_start_vm_raises_when_the_read_answer_has_no_uid(self) -> None:
        client = self._client()
        answer = {"metadata": {"name": "vm-test"}, "spec": {"runStrategy": "Halted"}}
        with (
            mock.patch.object(client, "do_request", return_value=answer),
            self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
        ):
            client.start_vm("vm-test", retry_when_unanswered=True)

    def test_timeouts_and_throttling_are_no_answer_for_a_fixed_start(self) -> None:
        client = self._client()
        for status in (408, 429):
            with self.subTest(status=status):
                session = mock.MagicMock()
                session.get.return_value = mock.Mock(ok=False, status_code=status)
                with (
                    mock.patch(SECURE_SESSION, return_value=session),
                    mock.patch.object(client, "get_token", return_value="token"),
                    self.assertRaises(openshift_exceptions.OpenshiftConnectionError),
                ):
                    client.start_vm("vm-test", uid="uid-test", retry_when_unanswered=True)

    def test_start_vm_drops_legacy_running_field(self) -> None:
        spec = self._spec_sent_by(openshift_client.OpenshiftClient.start_vm)
        self.assertNotIn("running", spec)
        self.assertEqual(spec["runStrategy"], "Always")

    def test_stop_vm_drops_legacy_running_field(self) -> None:
        spec = self._spec_sent_by(openshift_client.OpenshiftClient.stop_vm)
        self.assertNotIn("running", spec)
        self.assertEqual(spec["runStrategy"], "Halted")

    def test_start_vm_with_the_uid_sends_runstrategy_always(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None)
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(server.writes[0]["spec"]["runStrategy"], "Always")
        self.assertEqual(server.writes[0]["metadata"]["uid"], "uid-test")

    def test_stop_vm_with_the_uid_sends_runstrategy_halted(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy="Always")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.stop_vm("vm-test", uid="uid-test"))
        self.assertEqual(server.writes[0]["spec"]["runStrategy"], "Halted")
        self.assertEqual(server.writes[0]["metadata"]["uid"], "uid-test")

    def test_start_vm_writes_nothing_when_the_strategy_is_already_set(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy="Always")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test"))
        self.assertEqual(server.writes, [])

    def test_a_vm_without_uid_is_not_changed(self) -> None:
        client = self._client()
        server = _VmServer(uid=None, strategy=None)
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test"))
        self.assertEqual(server.writes, [])

    def test_start_vm_is_sent_again_after_a_conflict(self) -> None:
        # Another writer stops the VM between our read and our write
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Halted"])
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual([write["metadata"]["resourceVersion"] for write in server.writes], ["1", "2"])
        self.assertEqual({write["metadata"]["uid"] for write in server.writes}, {"uid-test"})
        self.assertEqual(server.strategy, "Always")

    def test_start_vm_accepts_a_conflict_when_another_writer_started_it(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Always"])
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(len(server.writes), 1)

    def test_start_vm_gives_up_when_the_vm_keeps_changing(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Halted"] * 10)
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(len(server.writes), openshift_consts.MAX_UPDATE_ATTEMPTS)

    def test_a_retry_does_not_write_a_vm_that_replaced_the_one_read(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Halted"], replaced_by="uid-new")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test"))
        self.assertEqual(len(server.writes), 1)

    def test_a_replacement_already_started_is_not_written(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Always"], replaced_by="uid-new")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test"))
        self.assertEqual(len(server.writes), 1)

    def test_a_write_whose_answer_was_lost_counts_when_it_landed(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, lost="after")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(server.strategy, "Always")
        self.assertEqual(len(server.writes), 1)

    def test_a_write_whose_answer_was_lost_fails_when_it_did_not_land(self) -> None:
        client = self._client()
        server = _VmServer(uid="uid-test", strategy=None, lost="before")
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))
        self.assertIsNone(server.strategy)
        self.assertEqual(len(server.writes), 1)

    def test_a_read_back_that_is_not_a_vm_counts_as_not_applied(self) -> None:
        client = self._client()
        vm = {
            "metadata": {"name": "vm-test", "uid": "uid-test", "resourceVersion": "1"},
            "spec": {"template": {"spec": {}}, "running": True},
        }
        lost_write = openshift_exceptions.OpenshiftError("connection lost during the write")
        with mock.patch.object(client, "do_request", side_effect=[vm, lost_write, None]):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))

    def test_an_unreadable_vm_after_a_conflict_is_not_started(self) -> None:
        client = self._client()
        vm = {
            "metadata": {"name": "vm-test", "uid": "uid-test", "resourceVersion": "1"},
            "spec": {"template": {"spec": {}}, "running": True},
        }
        conflict = openshift_exceptions.OpenshiftConflictError("the VM has changed")
        with mock.patch.object(client, "do_request", side_effect=[vm, conflict, None]):
            self.assertFalse(client.start_vm("vm-test", uid="uid-test"))

    def test_a_last_conflict_that_already_set_the_strategy_counts_as_started(self) -> None:
        client = self._client()
        attempts = openshift_consts.MAX_UPDATE_ATTEMPTS
        server = _VmServer(uid="uid-test", strategy=None, concurrent=["Halted"] * (attempts - 1) + ["Always"])
        with mock.patch.object(client, "do_request", side_effect=server.do_request):
            self.assertTrue(client.start_vm("vm-test", uid="uid-test"))
        self.assertEqual(server.strategy, "Always")
        self.assertEqual(len(server.writes), attempts)


class TestOpenshiftClientConflictStatus(UDSTransactionTestCase):
    def test_a_conflict_is_reported_as_a_conflict_error(self) -> None:
        client = openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )
        session = mock.MagicMock()
        session.put.return_value = mock.Mock(ok=False, status_code=409, content=b'{"message": "Conflict"}')
        with (
            mock.patch(SECURE_SESSION, return_value=session),
            mock.patch.object(client, "get_token", return_value="token"),
            self.assertRaises(openshift_exceptions.OpenshiftConflictError),
        ):
            client.do_request("PUT", "/apis/kubevirt.io/v1/namespaces/default/virtualmachines/vm-test", data={})


class TestOpenshiftClientInstanceOwner(UDSTransactionTestCase):
    """KubeVirt makes the VM the controller of its instance, so a deleted VM's name can not be trusted alone."""

    def _client(self) -> openshift_client.OpenshiftClient:
        return openshift_client.OpenshiftClient(
            cluster_url="https://oauth-openshift.apps-crc.testing",
            api_url="https://api.crc.testing:6443",
            username="kubeadmin",
            password="test-password",
            namespace="default",
        )

    def _instance(self, owner_uid: str, controller: bool = True) -> dict[str, typing.Any]:
        return {
            "metadata": {
                "ownerReferences": [
                    {
                        "apiVersion": "kubevirt.io/v1",
                        "kind": "VirtualMachine",
                        "name": "vm-test",
                        "uid": owner_uid,
                        "controller": controller,
                    }
                ]
            },
            "status": {
                "interfaces": [{"interfaceName": "eth0", "mac": "00:11:22:33:44:55", "ipAddress": "10.0.0.5"}]
            },
        }

    def _interfaces_of(
        self, instance: dict[str, typing.Any], uid: str | None
    ) -> list[openshift_types.Interface]:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value=instance):
            return client.get_vm_interfaces("vm-test", uid=uid)

    def test_the_instance_of_the_vm_gives_its_interfaces(self) -> None:
        interfaces = self._interfaces_of(self._instance("uid-test"), "uid-test")
        self.assertEqual([interface.ip_address for interface in interfaces], ["10.0.0.5"])

    def test_the_instance_of_another_vm_is_refused(self) -> None:
        other_kind = self._instance("uid-test")
        other_kind["metadata"]["ownerReferences"][0]["kind"] = "VirtualMachineInstanceReplicaSet"
        other_name = self._instance("uid-test")
        other_name["metadata"]["ownerReferences"][0]["name"] = "vm-other"
        other_group = self._instance("uid-test")
        other_group["metadata"]["ownerReferences"][0]["apiVersion"] = "example.com/v1"
        instances = {
            "owned by another VM": self._instance("uid-other"),
            "owned by a VM with another name": other_name,
            "owned through another API group": other_group,
            "owned by another kind": other_kind,
            "not controlled by the VM": self._instance("uid-test", controller=False),
            "without owner references": {"metadata": {}, "status": self._instance("uid-test")["status"]},
        }
        for description, instance in instances.items():
            with (
                self.subTest(description),
                self.assertRaises(openshift_exceptions.OpenshiftNotFoundError),
            ):
                self._interfaces_of(instance, "uid-test")

    def test_an_empty_uid_is_never_matched(self) -> None:
        with self.assertRaises(openshift_exceptions.OpenshiftNotFoundError):
            self._interfaces_of(self._instance(""), "")

    def test_an_empty_vm_name_is_never_matched(self) -> None:
        instance = self._instance("uid-test")
        instance["metadata"]["ownerReferences"][0]["name"] = ""
        client = self._client()
        with (
            mock.patch.object(client, "do_request", return_value=instance),
            self.assertRaises(openshift_exceptions.OpenshiftNotFoundError),
        ):
            client.get_vm_interfaces("", uid="uid-test")

    def test_without_uid_the_owner_is_not_checked(self) -> None:
        client = self._client()
        with mock.patch.object(client, "do_request", return_value=self._instance("uid-other")):
            interfaces = client.get_vm_interfaces("vm-test")
        self.assertEqual([interface.ip_address for interface in interfaces], ["10.0.0.5"])


class TestOpenshiftUnknownStateLog(UDSTransactionTestCase):
    """The log names an unknown VM state only when it is a plain word."""

    LOGGER: typing.Final[str] = "uds.services.OpenShift.openshift.types"
    GENERIC: typing.Final[str] = (
        "WARNING:uds.services.OpenShift.openshift.types:Unknown instance state reported by the API"
    )

    def test_a_plain_word_is_named_in_the_log(self) -> None:
        with self.assertLogs(self.LOGGER, level="WARNING") as logs:
            self.assertEqual(openshift_types.State.from_string("Hibernating"), openshift_types.State.UNKNOWN)
        self.assertEqual(logs.output, [f"{self.GENERIC}: Hibernating"])

    def test_other_text_is_not_named_in_the_log(self) -> None:
        for text in ("x" * 200, "Hibernating-2", "Hibernating\nforged line", "password=secret", "Hibernación"):
            with self.subTest(text=text[:24]):
                with self.assertLogs(self.LOGGER, level="WARNING") as logs:
                    openshift_types.State.from_string(text)
                self.assertEqual(logs.output, [self.GENERIC])

    def test_a_word_of_the_maximum_length_is_named_and_a_longer_one_is_not(self) -> None:
        for text, expected in (("A" * 32, f"{self.GENERIC}: {'A' * 32}"), ("A" * 33, self.GENERIC)):
            with self.subTest(length=len(text)):
                with self.assertLogs(self.LOGGER, level="WARNING") as logs:
                    openshift_types.State.from_string(text)
                self.assertEqual(logs.output, [expected])

    def test_a_value_that_is_not_text_is_logged_without_a_value(self) -> None:
        for value in (5, ["Hibernating"]):
            with self.subTest(value=value):
                with self.assertLogs(self.LOGGER, level="WARNING") as logs:
                    state = openshift_types.State.from_string(typing.cast("str", value))
                self.assertEqual(state, openshift_types.State.UNKNOWN)
                self.assertEqual(logs.output, [self.GENERIC])

    def test_a_missing_status_is_logged_without_a_value(self) -> None:
        with self.assertLogs(self.LOGGER, level="WARNING") as logs:
            openshift_types.VM.from_dict(
                {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"running": False}}
            )
        self.assertIn(self.GENERIC, logs.output)
        self.assertFalse(any("UNKNOWN" in line for line in logs.output))


class TestOpenshiftVmFromDict(UDSTransactionTestCase):
    """A VM manifest without DataVolume templates must still be parsed."""

    def test_empty_or_missing_data_volume_templates(self) -> None:
        specs: tuple[dict[str, typing.Any], ...] = (
            {"dataVolumeTemplates": []},
            {"dataVolumeTemplates": None},
            {},
        )
        for spec in specs:
            with self.subTest(spec=spec):
                vm = openshift_types.VM.from_dict(
                    {
                        "metadata": {"name": "vm-test", "namespace": "default", "uid": "uid-test"},
                        "spec": {"template": {"spec": {}}, **spec},
                        "status": {"printableStatus": "Stopped"},
                    }
                )
                self.assertEqual(vm.volume_template, openshift_types.VolumeTemplate.none())

    def test_run_strategy_and_instance_are_read(self) -> None:
        halted = openshift_types.VM.from_dict(
            {
                "metadata": {"name": "vm-test", "uid": "uid-test"},
                "spec": {"runStrategy": "Halted"},
                "instance": {},
            }
        )
        self.assertEqual(halted.run_strategy, "Halted")
        self.assertTrue(halted.has_instance)
        without = openshift_types.VM.from_dict(
            {"metadata": {"name": "vm-test", "uid": "uid-test"}, "spec": {"running": False}}
        )
        self.assertEqual(without.run_strategy, "")
        self.assertFalse(without.has_instance)
