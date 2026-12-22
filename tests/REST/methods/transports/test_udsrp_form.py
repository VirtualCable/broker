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
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
# WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
# IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT,
# INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
# BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
# LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE
# OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
# ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
Admin form rule of the UDS Remote Protocol transport on /transports.

"Enable Microphone" needs "Enable Audio": the form cannot save a UdsRP transport
with the microphone on and the audio off.

Author: Andres Schumann, aschumann at virtualcable dot es
"""

import typing

from uds import models
from uds.transports.UdsRP.common import BaseUdsRPTransport

from ....utils import rest

URP_TRANSPORT_TYPE: typing.Final[str] = "UdsRPTransport"
MIC_WITHOUT_AUDIO_MESSAGE: typing.Final[bytes] = b"Enable Microphone requires Enable Audio"


def _payload(name: str, *, enable_audio: bool, enable_microphone: bool) -> dict[str, typing.Any]:
    return {
        "name": name,
        "comments": "udsrp form test",
        "data_type": URP_TRANSPORT_TYPE,
        "tags": [],
        "priority": 1,
        "net_filtering": "D",
        "allowed_oss": "",
        "label": "",
        "enable_audio": enable_audio,
        "enable_microphone": enable_microphone,
    }


def _stored_transport(uuid: str) -> BaseUdsRPTransport:
    instance = models.Transport.objects.get(uuid=uuid).get_instance()
    assert isinstance(instance, BaseUdsRPTransport)
    return instance


class UdsRPFormTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()

    def test_create_refuses_microphone_without_audio(self) -> None:
        response = self.client.rest_put(
            "transports", data=_payload("urp-mic-only", enable_audio=False, enable_microphone=True)
        )

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(MIC_WITHOUT_AUDIO_MESSAGE, response.content)
        self.assertFalse(models.Transport.objects.filter(name="urp-mic-only").exists())

    def test_update_refuses_microphone_without_audio(self) -> None:
        created = self.client.rest_put(
            "transports", data=_payload("urp-stored", enable_audio=True, enable_microphone=False)
        )
        self.assertEqual(created.status_code, 200, created.content)
        uuid: str = created.json()["id"]

        response = self.client.rest_put(
            f"transports/{uuid}", data=_payload("urp-stored", enable_audio=False, enable_microphone=True)
        )

        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(MIC_WITHOUT_AUDIO_MESSAGE, response.content)
        stored = _stored_transport(uuid)
        self.assertTrue(stored.enable_audio.as_bool())
        self.assertFalse(stored.enable_microphone.as_bool())

    def test_create_accepts_microphone_with_audio(self) -> None:
        response = self.client.rest_put(
            "transports", data=_payload("urp-mic-audio", enable_audio=True, enable_microphone=True)
        )

        self.assertEqual(response.status_code, 200, response.content)
        stored = _stored_transport(response.json()["id"])
        self.assertTrue(stored.enable_microphone.as_bool())
