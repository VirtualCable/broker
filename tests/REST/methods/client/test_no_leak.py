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

Regression tests for information disclosure on the anonymous REST surface.

- ``POST /uds/rest/client`` (no args) used to return the verbatim Python
  exception message of the unpack failure ("not enough values to unpack...")
  to unauthenticated callers.  It now answers a generic message.
- The login-form ``logouturl`` (stored in the session, used at logout) is
  sanitized to same-origin targets, so UDS does not become an open redirect.
"""

import typing
from unittest import mock

from django.test import RequestFactory

from uds.REST.methods.client import Client
from uds.web.views.auth import _same_origin_logout_url

from ....utils import test


class ClientNoLeakTest(test.UDSTestCase):
    def _post(self, args: list[str]) -> dict[str, typing.Any]:
        client = object.__new__(Client)
        client._args = args
        client._params = {}
        client._request = mock.MagicMock()
        return client.post()

    def test_empty_args_returns_generic_error(self) -> None:
        result = self._post([])

        message = typing.cast(str, result["error"]["message"])
        self.assertEqual(message, "Error processing request")
        # No internals leaked (tuple sizes, variable names, ...)
        self.assertNotIn("unpack", message)

    def test_one_arg_returns_generic_error(self) -> None:
        result = self._post(["ticket-without-command"])
        self.assertEqual(result["error"]["message"], "Error processing request")

    def test_unknown_ticket_still_denied(self) -> None:
        # The non-exception paths keep working unchanged
        result = self._post(["nonexistent-ticket", "status"])
        self.assertIn("error", result)


class SameOriginLogoutUrlTest(test.UDSTestCase):
    """``_same_origin_logout_url``: only same-host or relative logout targets pass."""

    HOST: typing.Final[str] = "uds.example.com"

    def _request(self) -> typing.Any:
        request = RequestFactory().get("/uds/page/logout")
        request.get_host = lambda: self.HOST  # pyright: ignore[reportFunctionMemberAccess]
        return request

    def test_none_and_empty_are_dropped(self) -> None:
        self.assertIsNone(_same_origin_logout_url(self._request(), None))
        self.assertIsNone(_same_origin_logout_url(self._request(), ""))

    def test_same_origin_absolute_url_is_kept(self) -> None:
        url = f"https://{self.HOST}/uds/page/login"
        self.assertEqual(_same_origin_logout_url(self._request(), url), url)

    def test_relative_path_is_kept(self) -> None:
        self.assertEqual(_same_origin_logout_url(self._request(), "/landing"), "/landing")

    def test_other_host_is_dropped(self) -> None:
        self.assertIsNone(_same_origin_logout_url(self._request(), "https://evil.example.com/phish"))

    def test_other_scheme_is_dropped(self) -> None:
        self.assertIsNone(_same_origin_logout_url(self._request(), "javascript:alert(1)"))
        self.assertIsNone(_same_origin_logout_url(self._request(), "data:text/html,<script>1</script>"))

    def test_host_matching_is_case_insensitive(self) -> None:
        url = f"https://{self.HOST.upper()}/bye"
        self.assertEqual(_same_origin_logout_url(self._request(), url), url)
