#
# Copyright (c) 2018-2019 Virtual Cable S.L.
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

import functools
import json
import logging
import typing

from django import template
from django.conf import settings
from django.middleware import csrf
from django.utils.translation import gettext, get_language
from django.urls import reverse
from django.templatetags.static import static

from uds.core import consts
from uds.core.auths.auth import create_web_rest_session, get_webpassword
from uds.core.managers import downloads_manager
from uds.core.util.config import GlobalConfig
from uds.models import Authenticator, Image, Network, Transport

from . import udsclients_info

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from uds.core.types.requests import ExtendedHttpRequest
    from uds.models import User

logger = logging.getLogger(__name__)


@functools.cache
def get_uds_version_and_stamp(version_file: str = "/etc/udsversion") -> tuple[str, str]:
    """Read Version and Build from /etc/udsversion if present; return (version, version_stamp).

    Falls back to consts.system.VERSION and consts.system.VERSION_STAMP if the
    file is absent or unreadable (e.g. running outside an appliance).
    """
    version: str = consts.system.VERSION
    stamp: str = consts.system.VERSION_STAMP
    try:
        with open(version_file, "r", encoding="utf-8") as f:
            for line in f:
                key, sep, val = line.partition(":")
                if not sep:
                    continue
                k = key.strip()
                v = val.strip()
                if k == "Version" and v:
                    version = v
                elif k == "Build" and v:
                    stamp = v
    except Exception:
        pass
    return version, stamp


register = template.Library()


def uds_js(request: "ExtendedHttpRequest") -> str:
    auth_host = (
        request.META.get("HTTP_HOST") or request.META.get("SERVER_NAME") or "auth_host"
    )  # Last one is a placeholder in case we can't locate host name

    role: str = "user"
    user: User | None = request.user if request.authorized else None

    if user:
        role = "staff" if user.is_staff() and not user.is_admin else "admin" if user.is_admin else "user"
        if request.session.get("restricted", False):
            role = "restricted"

    profile: dict[str, typing.Any] = {
        "user": user.name if user else None,
        "role": role,
    }

    tag = request.session.get("tag", None)
    logger.debug("Tag config: %s", tag)
    # Filter out non accesible authenticators (using origin)
    authenticators = [
        a
        for a in Authenticator.get_by_tag(
            tag, auth_host if GlobalConfig.DISALLOW_GLOBAL_LOGIN.as_bool(True) else None
        )
        if a.get_instance().is_ip_allowed(request)
    ]

    logger.debug("Authenticators PRE: %s", authenticators)

    use_hidden: bool = tag is not None and tag != "disabled"
    # No tag, and there are authenticators, let's use the tag of first one
    if not tag and authenticators:  # Keep disabled as tag if present
        tag = authenticators[0].small_name

    # logger.debug('Authenticators: %s', authenticators)

    # the auths for client
    def _get_auth_info(auth: Authenticator) -> dict[str, typing.Any]:
        auth_type = auth.get_type()
        return {
            "id": auth.uuid,
            "name": auth.name,
            "label": auth.small_name,
            "priority": auth.priority,
            "is_custom": auth_type.is_custom(),
        }

    def _is_auth_visible(auth: Authenticator) -> bool:
        """
        Check if the authenticator is visible for the current request.
        This is used to filter out authenticators that are not allowed
        for the current user or request.
        """
        return auth.type_is_valid() and (
            auth.state == consts.auth.VISIBLE or (auth.state == consts.auth.HIDDEN and use_hidden)
        )

    version, version_stamp = get_uds_version_and_stamp()

    config: dict[str, typing.Any] = {
        "version": version,
        "version_stamp": version_stamp,
        "language": get_language(),
        "available_languages": [{"id": k, "name": gettext(v)} for k, v in settings.LANGUAGES],
        "authenticators": [_get_auth_info(auth) for auth in authenticators if _is_auth_visible(auth)],
        "mfa": request.session.get("mfa", None),
        "tag": tag,
        "os": request.os.os.name,
        "image_size": Image.MAX_IMAGE_SIZE,
        "experimental_features": GlobalConfig.EXPERIMENTAL_FEATURES.as_bool(),
        "reload_time": GlobalConfig.RELOAD_TIME.as_int(True),
        "site_name": GlobalConfig.SITE_NAME.get(),
        "site_copyright_info": GlobalConfig.SITE_COPYRIGHT.get(),
        "site_copyright_link": GlobalConfig.SITE_COPYRIGHT_LINK.get(),
        "site_logo_name": GlobalConfig.SITE_LOGO_NAME.get(),
        "site_information": GlobalConfig.SITE_INFO.get(),
        "site_filter_on_top": GlobalConfig.SITE_FILTER_ONTOP.as_bool(True),
        "launcher_wait_time": 5000,
        "cookies_consent": {
            "text": GlobalConfig.COOKIES_CONSENT_TEXT.get(True),
            "enabled": GlobalConfig.COOKIES_CONSENT_ENABLED.as_bool(True),
            "urls": {
                "leave": GlobalConfig.COOKIES_CONSENT_LEAVE_URL.get(True),
                "more": GlobalConfig.COOKIES_CONSENT_MORE_URL.get(True),
            },
        },
        "messages": {
            # Calendar denied message
            "calendar_denied": GlobalConfig.LIMITED_BY_CALENDAR_TEXT.get().strip()
            or gettext("Access limited by calendar")
        },
        "urls": {
            "change_language": reverse("set_language"),
            "login": reverse("page.login"),
            "mfa": reverse("page.mfa"),
            "logout": reverse("page.logout"),
            "user": reverse("page.index"),
            "custom_auth": reverse("uds.web.views.custom_auth", kwargs={"auth_id": ""}),
            "services": reverse("webapi.services"),
            "error": reverse("webapi.error", kwargs={"err": "9999"}),
            "enabler": reverse(
                "webapi.enabler",
                kwargs={"service_id": "param1", "transport_id": "param2"},
            ),
            "status": reverse("webapi.status", kwargs={"service_id": "param1", "transport_id": "param2"}),
            "action": reverse(
                "webapi.action",
                kwargs={"service_id": "param1", "action_string": "param2"},
            ),
            "favorite_transport": reverse(
                "webapi.favorite_transport",
                kwargs={"service_id": "param1", "transport_id": "param2"},
            ),
            "gallery_image": reverse("webapi.gallery_image", kwargs={"image_id": "param1"}),
            "transport_icon": reverse("webapi.transport_icon", kwargs={"transport_id": "param1"}),
            "static": static(""),
            "launcher_download": reverse("page.launcher-download"),
            "update_transport_ticket": reverse(
                "webapi.transport.update_transport_ticket",
                kwargs={"ticket_id": "param1", "scrambler": "param2"},
            ),
            # WebAuthn (biometric login) endpoints
            "webauthn": {
                "biometric_start": reverse("webapi.webauthn.biometric_start"),
                "biometric_finish": reverse("webapi.webauthn.biometric_finish"),
                "save_start": reverse("webapi.webauthn.save_start"),
                "save_finish": reverse("webapi.webauthn.save_finish"),
            },
            # Launcher URL if exists
            "launch": request.session.get("launch", ""),
            "brand": settings.UDSBRAND if hasattr(settings, "UDSBRAND") else "",
        },
        "min_for_filter": GlobalConfig.SITE_FILTER_MIN.as_int(True),
        "enable_favorite_services": GlobalConfig.ENABLE_FAVORITE_SERVICES.as_bool(),
        "enable_favorite_transports": GlobalConfig.ENABLE_FAVORITE_TRANSPORTS.as_bool(),
        "allow_animated_backgrounds": GlobalConfig.ALLOW_ANIMATED_BACKGROUNDS.as_bool(),
        # Biometric login (WebAuthn) is also forbidden under zero trust, as it
        # implies caching the authentication credentials (in an opaque,
        # client-encrypted form, but caching them nonetheless)
        "allow_biometric_auth": GlobalConfig.ALLOW_BIOMETRIC_AUTH.as_bool()
        and not GlobalConfig.ENFORCE_ZERO_TRUST.as_bool(False),
        "biometric_auto_launch": GlobalConfig.BIOMETRIC_AUTO_LAUNCH.as_bool(),
        # CSRF token for the modern UI. The endpoint that serves this file
        # (uds.web.views.main.js) is ``@never_cache``, so the Angular app
        # always re-fetches it and gets a fresh token per session. The token
        # here is the unmasked one (same value ``{% csrf_token %}`` would
        # render in a template); the masked value lives in the ``csrftoken``
        # cookie set by CsrfViewMiddleware on every response.
        "csrf_token": csrf.get_token(request),
        "csrf_field": consts.auth.CSRF_FIELD,
    }

    info: dict[str, typing.Any] | None = None
    if user and user.is_staff():
        # Append Staff/Admin only parameters to the config.  This is a security measure to avoid exposing
        # sensitive information to non-staff users.
        config["mcp"] = GlobalConfig.MCP_ENABLED.as_bool()
        info = {
            "networks": [n.name for n in Network.get_networks_for_ip(request.ip)],
            "transports": [t.name for t in Transport.objects.all() if t.is_ip_allowed(request.ip)],
            "ip": request.ip,
            "ip_proxy": request.ip_proxy,
            "groups": [g.name for g in user.groups.all()],
        }

    plugins = [p.as_dict() for p in udsclients_info.PLUGINS]
    # We can add here custom downloads with something like this:
    # plugins.append({
    #     'url': 'http://www.virtualcable.net/whatever.any',
    #     'description': 'ANY client for download',  # Text that appears on download
    #     'name': 'Linux', # Can be 'Linux', 'Windows', o 'MacOS'. Sets the icon.
    #     'legacy': False  # True = Gray, False = White
    # })

    actors: list[dict[str, str | bool]] = []

    if user and user.is_staff():  # Add staff things
        # If is admin (informational, REST api checks users privileges anyway...)
        profile["admin"] = True
        # REST auth.  The web session key is NOT exposed as a REST
        # credential anymore (a leaked cookie value would then be a full
        # API credential).  Instead, a separate derived REST session with
        # its own random key is created (lazily, only here, so it exists
        # only for fully ``authorized`` users, i.e. after MFA) and its key
        # is advertised prefixed with the ``ses-`` scheme tag.
        # ``AuthenticationResolver`` only accepts it together with the
        # originating web session cookie.
        # ``Handler.__init__`` strips the prefix before lookup, so the
        # existing ``X-Auth-Token: ses-XXX`` flow keeps working.
        # We always prepend the prefix (session keys are random and never
        # start with ``ses-``); the strip on read side is idempotent.
        config["auth_token"] = (
            f"{consts.auth.SESSION_KEY_PREFIX}{create_web_rest_session(request, user, get_webpassword(request))}"
        )
        config["auth_header"] = consts.auth.AUTH_TOKEN_HEADER
        # Actors
        actors = [
            {
                "url": reverse("utility.downloader", kwargs={"download_id": key}),
                "name": val.name,
                "description": val.description,
                "legacy": val.legacy,
            }
            for key, val in downloads_manager().downloadables().items()
        ]
        # URLS
        config["urls"]["admin"] = reverse("uds.admin.views.index")
        config["urls"]["rest"] = reverse("REST", kwargs={"path": ""})
        # Admin config
        page_size = GlobalConfig.ADMIN_PAGESIZE.as_int(True)
        vnc_userservices = GlobalConfig.ADMIN_ENABLE_USERSERVICES_VNC.as_bool(True)
        idle_timeout = GlobalConfig.ADMIN_IDLE_TIMEOUT.as_int(True)
        auto_reload_interval = GlobalConfig.ADMIN_AUTO_RELOAD_INTERVAL.as_int(True)
        # Fix page size to razonable usable values
        page_size = 10 if page_size < 10 else min(page_size, 100)
        config["admin"] = {
            "page_size": page_size,
            "vnc_userservices": vnc_userservices,
            "idle_timeout": idle_timeout,
            "auto_reload_interval": auto_reload_interval,
        }

    errors: list[str] = []
    if "errors" in request.session:
        errors = request.session["errors"]
        del request.session["errors"]
        request.session.modified = True  # Ensure saves it

    uds = {
        "profile": profile,
        "config": config,
        "info": info,
        "plugins": plugins,
        "actors": actors,
        "errors": errors,
        "data": request.session.get("data"),
    }

    # Reset some 1 time values...
    request.session["launch"] = ""

    # Return as javascript executable code
    return "var udsData = " + json.dumps(uds) + ";\n"
