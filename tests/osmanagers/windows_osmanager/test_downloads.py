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
from uds.osmanagers.WindowsOsManager import remote_protocol_installers

FINAL_INSTALLER = f"UDSRemoteProtocolSetup-{VERSION}.exe"
TEST_INSTALLER = f"UDSRemoteProtocolSetup-{VERSION}-TEST.exe"


class WindowsOsManagerDownloadsTest(UDSTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def put(self, name: str) -> None:
        with open(os.path.join(self.tmp.name, name), "wb") as installer:
            installer.write(b"x")

    def listed(self) -> list[str]:
        return [name for name, _description in remote_protocol_installers(self.tmp.name)]

    def test_nothing_is_listed_without_an_installer(self) -> None:
        self.assertEqual(self.listed(), [])

    def test_lists_the_final_installer(self) -> None:
        self.put(FINAL_INSTALLER)
        self.assertEqual(self.listed(), [FINAL_INSTALLER])

    def test_lists_a_test_build_under_its_own_name(self) -> None:
        self.put(TEST_INSTALLER)
        self.assertEqual(self.listed(), [TEST_INSTALLER])

    def test_lists_both_when_both_are_present(self) -> None:
        self.put(FINAL_INSTALLER)
        self.put(TEST_INSTALLER)
        self.assertEqual(self.listed(), [FINAL_INSTALLER, TEST_INSTALLER])
