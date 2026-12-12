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

Concurrent web sessions policy (MAX_CONCURRENT_WEB_SESSIONS) and password-change
revocation.  Web sessions are tracked per user in a bounded LRU registry stored
in ``User.properties``; recency comes from the ``django_session.expire_date``
row (refreshed on activity by the request middleware), so no extra per-request
writes are needed.  Cookieless ``auth/login`` sessions are never tracked here.
"""

import datetime
import json
import typing

from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone

from uds import models
from uds.core import consts
from uds.core.auths.auth import revoke_user_web_sessions, track_web_session
from uds.core.util.config import GlobalConfig

from tests.fixtures import rest as rest_fixtures
from tests.utils.web import test as web_test


def _make_session(age_hours: float = 0.0) -> str:
    """Create a session row, optionally with an older expire_date (LRU clock)."""
    session = SessionStore()
    session["marker"] = "x"
    session.create()
    if age_hours:
        SessionStore.get_model_class().objects.filter(session_key=session.session_key).update(
            expire_date=timezone.now() - datetime.timedelta(hours=age_hours) + datetime.timedelta(days=13)
        )
    return typing.cast(str, session.session_key)


def _registry(user: models.User) -> list[str]:
    return [entry["session_key"] for entry in user.properties.get(consts.auth.WEB_SESSIONS_KEY, [])]


def _session_exists(key: str) -> bool:
    return "marker" in SessionStore(session_key=key)


class TrackWebSessionTest(web_test.WEBTestCase):
    """Unit-level contract of the bounded LRU web-session registry."""

    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.user = self.admins[0]
        GlobalConfig.MAX_CONCURRENT_WEB_SESSIONS.set(3)

    def test_registry_bounded_to_max_sessions(self) -> None:
        s1, s2, s3 = _make_session(3), _make_session(2), _make_session(1)
        for key in (s1, s2, s3):
            track_web_session(self.user, key)

        s4 = _make_session(0)
        track_web_session(self.user, s4)

        # The least recently used (oldest expire_date) is out; s2..s4 remain
        self.assertFalse(_session_exists(s1), "oldest web session was not expelled")
        self.assertTrue(_session_exists(s2))
        self.assertTrue(_session_exists(s3))
        self.assertEqual(_registry(self.user), [s2, s3, s4])

    def test_dead_sessions_are_pruned(self) -> None:
        alive = _make_session(1)
        ghost = "0123456789abcdef0123456789abcdef"  # never existed in the session table
        track_web_session(self.user, ghost)
        track_web_session(self.user, alive)

        new = _make_session(0)
        track_web_session(self.user, new)

        self.assertNotIn(ghost, _registry(self.user), "dead session not pruned from registry")
        self.assertIn(alive, _registry(self.user))

    def test_expired_rows_are_pruned(self) -> None:
        stale = _make_session(0)
        # Force it past its expiry (a "logged out by timeout" row left behind)
        SessionStore.get_model_class().objects.filter(session_key=stale).update(
            expire_date=timezone.now() - datetime.timedelta(seconds=30)
        )
        track_web_session(self.user, stale)  # registers it (test setup uses the raw key)

        # Re-register it so the prune path evaluates the row as expired
        track_web_session(self.user, _make_session(0))
        self.assertNotIn(stale, _registry(self.user), "expired session not pruned from registry")

    def test_current_session_never_expelled_by_misconfigured_max(self) -> None:
        GlobalConfig.MAX_CONCURRENT_WEB_SESSIONS.set(0)  # nonsense value
        current = _make_session(0)
        track_web_session(self.user, current)

        self.assertTrue(_session_exists(current))
        self.assertEqual(_registry(self.user), [current])

    def test_rest_login_sessions_are_never_tracked(self) -> None:
        # auth/login sessions (via=rest) coexist: they must not enter the
        # registry nor be expelled by web logins
        response = self.client.post(
            "/uds/rest/auth/login",
            data=json.dumps({"auth": self.auth.name, "username": self.user.name, "password": self.user.name}),
            content_type="application/json",
            REMOTE_ADDR="127.0.0.1",
            headers={"User-Agent": "Testing user agent"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        rest_key = response.json()["token"].removeprefix(consts.auth.SESSION_KEY_PREFIX)

        GlobalConfig.MAX_CONCURRENT_WEB_SESSIONS.set(1)
        track_web_session(self.user, _make_session(0))

        self.assertIn(
            "REST", SessionStore(session_key=rest_key), "auth/login session was expelled by web policy"
        )
        self.assertNotIn(rest_key, _registry(self.user))


class RevokeUserWebSessionsTest(web_test.WEBTestCase):
    """The "logout everywhere" primitive used on password changes."""

    def test_revoke_all_except_current(self) -> None:
        user = self.admins[0]
        s1, s2 = _make_session(2), _make_session(1)

        # s1 (the one to be expelled) has a derived REST session, as the staff
        # config bootstrap does: a separate session row referenced by "rtk"
        derived_session = SessionStore()
        derived_session["REST"] = {"auth": user.manager.id, "username": user.name}
        derived_session.create()
        web_s1 = SessionStore(session_key=s1)
        web_s1[consts.auth.SESSION_REST_TOKEN_KEY] = derived_session.session_key
        web_s1.save()

        track_web_session(user, s1)
        track_web_session(user, s2)

        revoke_user_web_sessions(user, keep_session_key=s2)

        self.assertFalse(_session_exists(s1), "other web session not revoked")
        self.assertFalse(
            "REST" in SessionStore(session_key=derived_session.session_key),
            "derived REST session of revoked web session survived",
        )
        self.assertTrue(_session_exists(s2), "kept session was revoked")
        self.assertEqual(_registry(user), [s2])


class PasswordChangeRevocationTest(web_test.WEBTestCase):
    """End-to-end: REST password changes revoke tracked web sessions."""

    def _url(self, user: models.User) -> str:
        return f"authenticators/{self.auth.uuid}/users/{user.uuid}"

    def _web_login_with_token(self, user: models.User) -> str:
        """Web-login a staff user and switch the client to its derived Bearer token."""
        self.login(user)
        uds_js = self.client.get("/uds/utility/uds.js")
        body = uds_js.content.decode()
        data = json.loads(body[body.index("=") + 1 :].strip().rstrip(";"))
        token: str = data["config"]["auth_token"]
        # The test client overwrites per-call headers; use the persistent one
        self.client.add_header(consts.auth.AUTHORIZATION_HEADER, f"Bearer {token}")
        return token

    def test_admin_password_reset_revokes_target_web_sessions(self) -> None:
        target = self.plain_users[0]
        victim_session = _make_session(0)
        track_web_session(target, victim_session)

        self._web_login_with_token(self.admins[0])  # REST admin session (cookie + derived token)
        response = self.client.rest_put(
            self._url(target),
            rest_fixtures.createUser(id=target.uuid, name=target.name, password="DUMMY-Password-New1"),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(_session_exists(victim_session), "web session survived an admin password reset")

    def test_self_password_change_keeps_current_session(self) -> None:
        user = self.admins[0]
        other_session = _make_session(2)
        track_web_session(user, other_session)

        # Log in via web (which tracks the current session) and take the token
        self._web_login_with_token(user)
        current_key = self.client.session.session_key
        assert current_key is not None

        # Mark the row (same store object: the client property re-loads on access)
        st = self.client.session
        st["marker"] = "keep-me"  # so _session_exists can see the row
        st.save()

        response = self.client.rest_put(
            self._url(user),
            rest_fixtures.createUser(id=user.uuid, name=user.name, password="DUMMY-Password-New2"),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        self.assertFalse(_session_exists(other_session), "other web session not revoked on self change")
        self.assertTrue(_session_exists(current_key), "current session was revoked by its own password change")
