#
# Copyright (c) 2023 Virtual Cable S.L.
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

import typing

# Constants for Visibility
VISIBLE: typing.Final[str] = "v"
HIDDEN: typing.Final[str] = "h"
DISABLED: typing.Final[str] = "d"

# net_filter
# Note: this are STANDARD values used on "default field" networks on REST API
# Named them for better reading, but cannot be changed, since they are used on REST API
NO_FILTERING: typing.Final[str] = "n"
ALLOW: typing.Final[str] = "a"
DENY: typing.Final[str] = "d"

# Cookie for mfa and csrf field
MFA_COOKIE_NAME: typing.Final[str] = "mfa_status"
CSRF_FIELD: typing.Final[str] = "csrfmiddlewaretoken"

# Seconds a spent MFA attempts budget blocks new codes, counted from the last failure.
MFA_LOCK_SECONDS: typing.Final[int] = 300

# Headers
# Auth token
AUTH_TOKEN_HEADER: typing.Final[str] = "X-Auth-Token"
# Meta header for auth token, not used
# AUTH_TOKEN_HEADER: typing.Final[str] = 'HTTP_X_AUTH_TOKEN'  # nosec: this is not a password
AUTHORIZATION_HEADER: typing.Final[str] = "Authorization"

# -- Secret-key / Bearer-token prefix scheme --
#
# Tokens (server/tunnel/actor "secret keys", later also session tokens)
# are returned to the client prefixed with a short scheme tag so that a
# future dispatcher can recognise the kind without deserialising the
# token.  Currently we only have one kind: ``sk-`` ("secret key", a
# non-expiring token bound to a registered Server row).  Sessions will
# later use ``ses-``.  All such prefixes will be consumed by the
# `Authorization: Bearer <token>` header (RFC 6750).
#
# Storage format (DB / on-disk) remains the bare token; the prefix is
# *presentation-only*.  Consumers must strip it before looking up the
# row.  See `uds.core.util.tokens.strip_secret_prefix` (planned).
SECRET_KEY_PREFIX: typing.Final[str] = "sk-"
SESSION_KEY_PREFIX: typing.Final[str] = "ses-"
USER_SERVICE_TOKEN_PREFIX: typing.Final[str] = "ust-"
USER_API_TOKEN_PREFIX: typing.Final[str] = "uat-"
INVALID_TOKEN_PREFIX: typing.Final[str] = "invalid-"

X_FORWARDED_FOR_HEADER: typing.Final[str] = "X-Forwarded-For"

# Session related
SESSION_USER_KEY: typing.Final[str] = "uk"
# Session key (in the WEB session) pointing to the derived REST token session.
# The web login does not turn the web session itself into a REST credential
# anymore; instead, a separate (derived) session row holds the ``REST`` dict
# and its key is referenced here.  Only issued once the user is fully
# authorized (MFA included) and only for staff/admin users (see
# ``uds.web.util.configjs``).
SESSION_REST_TOKEN_KEY: typing.Final[str] = "rtk"
# Key (in the properties table, owner=user) holding the list of currently
# active WEB session keys for the user (bounded, LRU).  Used to expel old
# sessions on login and to revoke every web session when the password
# changes.  Only web sessions are tracked: cookieless ``auth/login`` (via
# "rest") sessions are service credentials and may run concurrently.
WEB_SESSIONS_KEY: typing.Final[str] = "web_sessions"
SESSION_PASS_KEY: typing.Final[str] = "pk"  # nosec: this is not a password but a cookie to store encrypted data
SESSION_EXPIRY_KEY: typing.Final[str] = "ek"
SESSION_AUTHORIZED_KEY: typing.Final[str] = "ak"
SESSION_IP_KEY: typing.Final[str] = "session_ip"

# Keys inside the derived REST session created from a WEB login (and marked
# on REST ``auth/login`` sessions).  ``via`` tells which flow created the
# session: "web" sessions are only usable together with the originating web
# session cookie (see ``AuthenticationResolver``), "rest" sessions are
# cookieless (API clients) and rely on IP binding.  Legacy sessions created
# before this scheme have no ``via`` key and keep the old behaviour.
REST_SESSION_VIA_KEY: typing.Final[str] = "via"
REST_VIA_WEB: typing.Final[str] = "web"
REST_VIA_REST: typing.Final[str] = "rest"
# Key (in the derived REST session) holding the session key of the web
# session that issued it.
REST_SESSION_ORIGIN_KEY: typing.Final[str] = "from"

# Cookie length and root "fake" id
UDS_COOKIE_LENGTH: typing.Final[int] = 48
ROOT_ID: typing.Final[int] = -20091204  # Any negative number will do the trick
