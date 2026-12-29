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
Author: Andres Schumann, aschumann at virtualcable dot es
"""

import os.path
import tempfile

from tests.utils.test import UDSTestCase
from uds.core.consts.system import VERSION
from uds.osmanagers.WindowsOsManager import register_remote_protocol_installers

WINDOWS_INSTALLER = f"UDSRemoteProtocolSetup-{VERSION}.exe"
TEST_BUILD = f"UDSRemoteProtocolSetup-{VERSION}-TEST.exe"
UNSIGNED_BUILD = f"UDSRemoteProtocolSetup-{VERSION}-UNSIGNED.exe"
LINUX_DEBIAN = f"UDSRemoteProtocolSetup_{VERSION}_amd64-debian13.deb"
LINUX_UBUNTU = f"UDSRemoteProtocolSetup_{VERSION}_amd64-ubuntu2604.deb"
WINDOWS_MIMETYPE = "application/vnd.microsoft.portable-executable"
DEBIAN_MIMETYPE = "application/vnd.debian.binary-package"


class WindowsOsManagerDownloadsTest(UDSTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def put(self, name: str) -> None:
        with open(os.path.join(self.tmp.name, name), "wb") as installer:
            installer.write(b"x")

    def path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def registered(self) -> list[tuple[str, str, str]]:
        calls: list[tuple[str, str, str]] = []

        def register(name: str, _description: str, path: str, *, mimetype: str) -> None:
            calls.append((name, path, mimetype))

        register_remote_protocol_installers(self.tmp.name, register)
        return calls

    def test_nothing_is_registered_without_an_installer(self) -> None:
        self.assertEqual(self.registered(), [])

    def test_registers_the_windows_installer_with_its_path_and_mimetype(self) -> None:
        self.put(WINDOWS_INSTALLER)
        self.assertEqual(
            self.registered(), [(WINDOWS_INSTALLER, self.path(WINDOWS_INSTALLER), WINDOWS_MIMETYPE)]
        )

    def test_registers_each_linux_package_under_its_file_name(self) -> None:
        self.put(LINUX_UBUNTU)
        self.put(LINUX_DEBIAN)
        self.assertEqual(
            self.registered(),
            [
                (LINUX_DEBIAN, self.path(LINUX_DEBIAN), DEBIAN_MIMETYPE),
                (LINUX_UBUNTU, self.path(LINUX_UBUNTU), DEBIAN_MIMETYPE),
            ],
        )

    def test_lists_the_windows_installer_before_the_linux_packages(self) -> None:
        self.put(LINUX_DEBIAN)
        self.put(WINDOWS_INSTALLER)
        self.assertEqual(
            [name for name, _path, _mimetype in self.registered()], [WINDOWS_INSTALLER, LINUX_DEBIAN]
        )

    def test_test_and_unsigned_builds_are_never_registered(self) -> None:
        self.put(TEST_BUILD)
        self.put(UNSIGNED_BUILD)
        self.assertEqual(self.registered(), [])

    def test_other_files_are_not_registered(self) -> None:
        self.put(f"UDSRemoteProtocolSetup_{VERSION}_amd64-debian13.txt")
        self.put("UDSRemoteProtocolSetup.exe")
        self.assertEqual(self.registered(), [])
