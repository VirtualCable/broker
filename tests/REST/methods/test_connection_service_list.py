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
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import typing
import unittest

from tests.utils import rest


@unittest.skip(
    "The legacy Connection REST handler is disabled (in standby): "
    "src/uds/REST/methods/connection.py is fully commented out, so /rest/connection is not "
    "registered and the dispatcher answers 404 'Service not found'. Re-enable the handler and "
    "remove this skip to restore the coverage of the service list payload and its odata filtering."
)
class ConnectionServiceListTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()

    def _service_list(self, params: dict[str, str] | None = None) -> dict[str, typing.Any]:
        response = self.client.rest_get("connection", params or {})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["result"]

    def test_the_service_list_keeps_its_whole_payload(self) -> None:
        result = self._service_list()

        self.assertIsInstance(result, dict)
        self.assertLessEqual({"services", "ip", "nets", "transports", "autorun"}, set(result))
        self.assertTrue(result["services"])

    def test_an_odata_filter_narrows_only_the_services(self) -> None:
        services = self._service_list()["services"]
        wanted = services[0]["name"]

        result = self._service_list({"$filter": f"name eq '{wanted}'"})

        self.assertEqual({service["name"] for service in result["services"]}, {wanted})
        self.assertIn("ip", result)
