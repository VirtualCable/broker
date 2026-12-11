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

Hardening of the ``ses-`` credential (finding 375).  A WEB login no longer turns
the web session key into a REST credential.  Instead a separate derived REST
session is created (its key differs from the cookie value), only for fully
authorized staff/admin users, and it is only accepted together with the live
originating web session cookie.  Pure ``auth/login`` sessions (``via="rest"``,
cookieless) keep working and are IP-bound while ENHANCED_SECURITY is on.
"""

import json
import re
import typing

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client

from uds import REST
from uds.core import consts
from uds.core.util.config import GlobalConfig

from ...utils.web import test as web_test


def _uds_data(response: typing.Any) -> dict[str, typing.Any]:
    """Parse the ``var udsData = {...};`` bootstrap body."""
    match = re.search(r"var udsData\s*=\s*(\{.+\});", response.content.decode())
    assert match is not None, "uds.js bootstrap not found"
    return typing.cast("dict[str, typing.Any]", json.loads(match.group(1)))


class DerivedRestSessionTest(web_test.WEBTestCase):
    """Contract for the web-derived REST token (cookie != token, cookie required)."""

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        # The IP binding only applies with ENHANCED_SECURITY on; enable it so
        # the tests exercise the strict path deterministically.
        GlobalConfig.ENHANCED_SECURITY.set(True)

    def test_web_login_does_not_make_cookie_a_rest_credential(self) -> None:
        # After a web login the session key (cookie value) must NOT be usable
        # as a REST token anymore, in any of the four accepted header shapes.
        self.login(self.admins[0])
        session_key = self.client.session.session_key
        assert session_key is not None

        for headers in (
            {consts.auth.AUTH_TOKEN_HEADER: session_key},
            {consts.auth.AUTH_TOKEN_HEADER: f"{consts.auth.SESSION_KEY_PREFIX}{session_key}"},
            {consts.auth.AUTHORIZATION_HEADER: f"Bearer {session_key}"},
            {consts.auth.AUTHORIZATION_HEADER: f"Bearer {consts.auth.SESSION_KEY_PREFIX}{session_key}"},
        ):
            thief = Client()
            thief.cookies[settings.SESSION_COOKIE_NAME] = session_key
            response = thief.get(
                "/uds/rest/providers/overview",
                headers={**headers, "User-Agent": "Testing user agent"},
                REMOTE_ADDR="127.0.0.1",
            )
            self.assertEqual(response.status_code, 403, f"cookie key accepted as REST token via {headers}")

    def test_admin_bootstrap_exposes_derived_token(self) -> None:
        self.login(self.admins[0])
        response = self.client.get("/uds/utility/uds.js")
        token = _uds_data(response)["config"]["auth_token"]
        self.assertTrue(token.startswith(consts.auth.SESSION_KEY_PREFIX), token)
        # cookie != token: the derived key is not the web session key
        self.assertNotEqual(token, f"{consts.auth.SESSION_KEY_PREFIX}{self.client.session.session_key}")

    def test_staff_bootstrap_exposes_derived_token(self) -> None:
        # Staff members can load the admin GUI, so they must get a token too
        self.login(self.staffs[0])
        response = self.client.get("/uds/utility/uds.js")
        token = _uds_data(response)["config"]["auth_token"]
        self.assertTrue(token.startswith(consts.auth.SESSION_KEY_PREFIX), token)

    def test_plain_user_bootstrap_has_no_token(self) -> None:
        self.login(self.plain_users[0])
        response = self.client.get("/uds/utility/uds.js")
        self.assertNotIn("auth_token", _uds_data(response)["config"])

    def test_derived_token_requires_the_cookie(self) -> None:
        # Leak the ``ses-`` string and replay it WITHOUT the session cookie ->
        # denied.  WITH the cookie (same origin, as the admin GUI does) -> ok.
        self.login(self.admins[0])
        token = _uds_data(self.client.get("/uds/utility/uds.js"))["config"]["auth_token"]

        # Plain Client replicating the logged browser (both cookies)
        same_origin = Client()
        same_origin.cookies[settings.SESSION_COOKIE_NAME] = self.client.session.session_key
        same_origin.cookies["uds"] = self.client.cookies["uds"].value
        with_cookie = same_origin.get(
            "/uds/rest/providers/overview",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Testing user agent"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(with_cookie.status_code, 200, with_cookie.content)

        thief = Client()
        denied = thief.get(
            "/uds/rest/providers/overview",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Testing user agent"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(denied.status_code, 403, "stolen derived token accepted without the web cookie")

    def test_logout_revokes_derived_token(self) -> None:
        self.login(self.admins[0])
        token = _uds_data(self.client.get("/uds/utility/uds.js"))["config"]["auth_token"]
        derived_key = token.removeprefix(consts.auth.SESSION_KEY_PREFIX)

        # The derived REST session exists before logout
        self.assertIn("REST", SessionStore(session_key=derived_key))

        self.client.get("/uds/page/logout")

        # And is gone after (revoked together with the web session)
        self.assertNotIn("REST", SessionStore(session_key=derived_key))

        thief = Client()
        denied = thief.get(
            "/uds/rest/providers/overview",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Testing user agent"},
            REMOTE_ADDR="127.0.0.1",
        )
        self.assertEqual(denied.status_code, 403, "derived token survived logout")

    def test_no_token_before_authorization(self) -> None:
        # A pending-MFA (authorized == False) web session must not get a REST
        # token: the bootstrap only exposes it for fully authorized users.
        self.login(self.admins[0])
        session = self.client.session
        session[consts.auth.SESSION_AUTHORIZED_KEY] = False
        session.save()

        response = self.client.get("/uds/utility/uds.js")
        self.assertNotIn("auth_token", _uds_data(response)["config"], "REST token issued before authorization")


class PureRestSessionIpBindingTest(web_test.WEBTestCase):
    """Cookieless ``auth/login`` sessions are IP-bound under ENHANCED_SECURITY."""

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        GlobalConfig.ENHANCED_SECURITY.set(True)

    def _login(self, user: typing.Any) -> str:
        response = self.client.post(
            "/uds/rest/auth/login",
            data=json.dumps({"auth": self.auth.name, "username": user.name, "password": user.name}),
            content_type="application/json",
            REMOTE_ADDR="127.0.0.1",
            headers={"User-Agent": "Testing user agent"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        return typing.cast("str", response.json()["token"])

    def test_rest_login_session_is_marked_rest(self) -> None:
        token = self._login(self.admins[0])
        session = SessionStore(session_key=token.removeprefix(consts.auth.SESSION_KEY_PREFIX))
        self.assertEqual(session.get(consts.auth.REST_SESSION_VIA_KEY), consts.auth.REST_VIA_REST)
        self.assertEqual(session.get(consts.auth.SESSION_IP_KEY), "127.0.0.1")

    def test_rest_login_token_works_from_same_ip(self) -> None:
        token = self._login(self.admins[0])
        self.client.add_header("Authorization", f"Bearer {token}")
        ok = self.client.get("/uds/rest/providers/overview")
        self.assertEqual(ok.status_code, 200, ok.content)

    def test_rest_login_token_denied_from_different_ip(self) -> None:
        token = self._login(self.admins[0])
        denied = Client().get(
            "/uds/rest/providers/overview",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Testing user agent"},
            REMOTE_ADDR="10.20.30.40",
        )
        self.assertEqual(denied.status_code, 403, "REST token accepted from a different IP")

    def test_no_ip_binding_when_enhanced_security_off(self) -> None:
        GlobalConfig.ENHANCED_SECURITY.set(False)
        token = self._login(self.admins[0])
        ok = Client().get(
            "/uds/rest/providers/overview",
            headers={"Authorization": f"Bearer {token}", "User-Agent": "Testing user agent"},
            REMOTE_ADDR="10.20.30.40",
        )
        self.assertEqual(ok.status_code, 200)


class LegacySessionCompatTest(web_test.WEBTestCase):
    """Pre-upgrade sessions without a ``via`` marker keep the legacy behaviour."""

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        GlobalConfig.ENHANCED_SECURITY.set(True)

    def test_unmarked_session_still_works_without_cookie(self) -> None:
        user = self.admins[0]
        # Simulate a session created by an older server: only the REST dict,
        # no ``via``/``session_ip`` markers.
        session = SessionStore()
        REST.Handler.set_rest_auth(
            session,
            user.manager.id,
            user.name,
            user.name,
            "en",
            "unknown",
            "scrambler",
        )
        session.create()

        response = Client().get(
            "/uds/rest/providers/overview",
            headers={
                "Authorization": f"Bearer {consts.auth.SESSION_KEY_PREFIX}{session.session_key}",
                "User-Agent": "Testing user agent",
            },
            REMOTE_ADDR="10.0.0.9",
        )
        self.assertEqual(response.status_code, 200, "legacy (unmarked) REST session rejected")
