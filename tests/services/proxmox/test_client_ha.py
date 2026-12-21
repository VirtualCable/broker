#
# Copyright (c) 2026 Virtual Cable S.L.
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
"""

from unittest import mock

from tests.utils.test import UDSTestCase
from uds.services.Proxmox.proxmox import client as prox_client


class TestProxmoxClientHA(UDSTestCase):
    """
    Offline tests for the version-gated HA behavior:
    HA groups only exist before Proxmox VE 9 (replaced by node affinity rules).
    """

    def _client(self) -> prox_client.ProxmoxClient:
        return prox_client.ProxmoxClient(host="pve-test", port=8006, username="user", password="pass")

    def test_get_major_version(self) -> None:
        for version, expected in (("8.4.1", 8), ("9.3.1", 9), ("10.0.2", 10)):
            with self.subTest(version=version):
                client = self._client()
                with mock.patch.object(client, "get_version", return_value=version):
                    self.assertEqual(client.get_major_version(), expected)

    def test_list_ha_groups_legacy(self) -> None:
        client = self._client()
        with (
            mock.patch.object(client, "get_version", return_value="8.4.1"),
            mock.patch.object(
                client, "do_get", return_value={"data": [{"group": "grp1"}, {"group": "grp2"}]}
            ) as do_get,
        ):
            self.assertEqual(client.list_ha_groups(force=True), ["grp1", "grp2"])
            do_get.assert_called_once_with("cluster/ha/groups")

    def test_list_ha_groups_v9_and_newer(self) -> None:
        # On >= 9 the groups endpoint must not even be queried (it fails once groups are migrated)
        for version in ("9.0.3", "9.3.1", "10.0.2"):
            with self.subTest(version=version):
                client = self._client()
                with (
                    mock.patch.object(client, "get_version", return_value=version),
                    mock.patch.object(client, "do_get") as do_get,
                ):
                    self.assertEqual(client.list_ha_groups(force=True), [])
                    do_get.assert_not_called()

    def _expected_ha_data(self, group: str | None) -> list[tuple[str, str]]:
        return [
            ("sid", "vm:100"),
            ("comment", "UDS HA VM"),
            ("state", "started"),
            ("max_restart", "4"),
            ("max_relocate", "4"),
        ] + ([("group", group)] if group else [])

    def test_enable_vm_ha_legacy_keeps_group(self) -> None:
        client = self._client()
        with (
            mock.patch.object(client, "get_version", return_value="8.4.1"),
            mock.patch.object(client, "do_post") as do_post,
        ):
            client.enable_vm_ha(100, started=True, group="grp1")
            do_post.assert_called_once_with("cluster/ha/resources", data=self._expected_ha_data("grp1"))

    def test_enable_vm_ha_v9_and_newer_drops_stale_group(self) -> None:
        # A group persisted on a service configured against pre-9 Proxmox must not be sent:
        # the API rejects it once HA groups have been migrated to affinity rules
        for version in ("9.0.3", "9.3.1", "10.0.2"):
            with self.subTest(version=version):
                client = self._client()
                with (
                    mock.patch.object(client, "get_version", return_value=version),
                    mock.patch.object(client, "do_post") as do_post,
                    # The notice is emitted at DEBUG level: an expected, already-handled
                    # condition that would flood the log on clusters with many migrated VMs
                    self.assertLogs(prox_client.logger.name, level="DEBUG") as logs,
                ):
                    client.enable_vm_ha(100, started=True, group="stale-group")
                    do_post.assert_called_once_with("cluster/ha/resources", data=self._expected_ha_data(None))
                    self.assertTrue(any("stale-group" in msg for msg in logs.output))

    def test_enable_vm_ha_v9_without_group(self) -> None:
        client = self._client()
        with (
            mock.patch.object(client, "get_version", return_value="9.3.1"),
            mock.patch.object(client, "do_post") as do_post,
        ):
            client.enable_vm_ha(100, started=True)
            do_post.assert_called_once_with("cluster/ha/resources", data=self._expected_ha_data(None))
