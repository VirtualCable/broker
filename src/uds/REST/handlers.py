#
# Copyright (c) 2012-2024 Virtual Cable S.L.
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

import abc
import dataclasses
import typing
import logging
import codecs
import collections.abc

from django.core.exceptions import FieldError
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore
from django.db.models import QuerySet

from uds.core import consts, types, exceptions
from uds.core.exceptions.rest import PreconditionFailed
from uds.core.util.config import GlobalConfig
from uds.core.util import net, query_db_filter, query_filter

from uds.models import User
from uds.core.managers.crypto import CryptoManager

from ..core.exceptions.rest import AccessDenied
from .authentication import AuthenticationResolver


# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from uds.core.types.requests import ExtendedHttpRequestWithUser

logger: logging.Logger = logging.getLogger(__name__)

T = typing.TypeVar("T")


class Handler(abc.ABC):
    """
    REST requests handler base class
    """

    NAME: typing.ClassVar[str | None] = None  # If name is not used, name will be the class name in lower case
    PATH: typing.ClassVar[str | None] = (
        None  # Path for this method, so we can do /auth/login, /auth/logout, /auth/auths in a simple way
    )

    ROLE: typing.ClassVar[consts.Role] = consts.Role.USER  # By default, only users can access
    # Server types whose sk- token grants access to this handler (empty = no
    # secret-key authentication).  Immutable on purpose: handlers declare it
    # as a frozenset literal, never mutate the shared default.
    SK_TYPE: typing.ClassVar[frozenset[types.servers.ServerType]] = frozenset()

    REST_API_INFO: typing.ClassVar[types.rest.api.RestApiInfo] = types.rest.api.RestApiInfo()
    API_OPERATIONS: typing.ClassVar[dict[str, types.rest.api.Operation]] = {}

    _request: "ExtendedHttpRequestWithUser"  # It's a modified HttpRequest
    _path: str
    _operation: str
    _params: dict[
        str, typing.Any
    ]  # This is a deserliazied object from request. Can be anything as 'a' or {'a': 1} or ....
    # These are the "path" split by /, that is, the REST invocation arguments
    _args: list[str]
    _headers: dict[
        str, str
    ]  # Note: These are "output" headers, not input headers (input headers can be retrieved from request)
    _session: SessionStore | None
    _auth_token: str | None
    _user: "User"
    _principal: "types.auth.AuthenticatedPrincipal"
    _odata: "types.rest.api.ODataParams"  # OData parameters, if any
    _sk_token: str | None  # Secret key token, if any

    # The dispatcher proceses the request and calls the method with the same name as the operation
    # currently, only 'get', 'post, 'put' y 'delete' are supported

    # possible future:'patch', 'head', 'options', 'trace'
    def __init__(
        self,
        request: "ExtendedHttpRequestWithUser",
        path: str,
        method: str,
        params: dict[str, typing.Any],
        *args: str,
    ):
        self._request = request
        self._path = path
        self._operation = method
        self._params = params
        self._args = list(args)  # copy of args
        self._headers = {}
        self._auth_token = None
        self._sk_token = None

        authentication = AuthenticationResolver.resolve(self._request, self.ROLE, self.SK_TYPE)
        self._principal = authentication.principal
        self._request.principal = self._principal
        self._session = authentication.session
        self._auth_token = authentication.auth_token
        self._sk_token = authentication.secret_token

        if authentication.legacy_session:
            self.add_deprecation_headers(
                successor_hint=(
                    f'use "Authorization: Bearer {consts.auth.SESSION_KEY_PREFIX}<token>" instead '
                    f'of the deprecated "{consts.auth.AUTH_TOKEN_HEADER}" header'
                )
            )

        if self._principal.user is not None:
            self._user = self._principal.user
            # Keep the legacy ``request.user`` attribute in sync so existing
            # consumers that read ``request.user`` directly keep working.
            self._request.user = self._principal.user
        else:
            # Anonymous / server-credential principals keep the existing
            # ``request.user`` value untouched. Handlers such as Login/Logout
            # are instantiated with ``ROLE = ANONYMOUS`` and rely on Django's
            # default session user (which may already be populated by the
            # login flow).
            self._user = User()
            typing.cast(typing.Any, self._user).state = types.states.State.ACTIVE

        if self._user.state != types.states.State.ACTIVE:
            raise AccessDenied()

        self._odata = types.rest.api.ODataParams.from_dict(self.query_params())

    def _refuse_redacted_write(self) -> None:
        """Refuses writes that carry redacted data.

        Called from the write operations (put/post): they are rejected when
        the request asks for ``$redacted``, or when the body itself carries
        the ``_redacted`` flag of a previously redacted read (echoing
        redacted data back must never store it).
        """
        if self._odata.redacted or self._params.get("_redacted"):
            raise exceptions.rest.RequestError("Redacted data cannot be written back")

    def _get_auth_token_from_header(self) -> str | None:
        """
        Returns the authentication token from the request header
        """
        headers = typing.cast(collections.abc.Mapping[str, str], self._request.headers)
        return headers.get(consts.auth.AUTH_TOKEN_HEADER, None)

    def query(self) -> typing.Any:
        """RFC 10008 QUERY — safe GET with OData in the request body.

        Reads ``$filter``, ``$orderby``, ``$top``, ``$skip``, ``$select``
        from the JSON body (``self._params``) instead of the query string,
        then delegates to :meth:`get`.
        """
        self._odata = types.rest.api.ODataParams.from_dict(
            {k: v for k, v in self._params.items() if k.startswith("$")}
        )
        # Subclasses (ModelHandler, DetailHandler, etc.) define get().
        return typing.cast(typing.Any, self).get()

    def api_compat(self) -> types.rest.ApiCompat:
        """Return the current API compatibility mode.

        v5/v6: always ``COMPAT`` (legacy endpoints work, deprecation
        headers emitted).  In a future release this will be driven by a
        configuration variable so administrators can opt out early.

        v7: the enum, this method, and all COMPAT-guarded code are
        removed entirely.
        """
        return types.rest.ApiCompat.COMPAT

    def headers(self) -> dict[str, str]:
        """
        Returns the headers of the REST request (all)
        """
        return self._headers

    def header(self, header_name: str) -> str | None:
        """
        Get's an specific header name from REST request

        Args:
            header_name: Name of header to retrieve

        Returns:
            Value of header or None if not found
        """
        return self._headers.get(header_name)

    def query_params(self) -> dict[str, str | list[str]]:
        """
        Returns the query parameters from the request (GET parameters)

        Note:
            Dispatcher has it own parameters processor that fills our "_params".
            The processor tries to get from POST body json (or whatever), and, if not available
            from GET. So maybe this returns same values as _params, but, this always are GET parameters.
            Useful for odata fields ($filter, $skip, $top, $orderby)
        """
        return {k: v[0] if len(v) == 1 else v for k, v in self._request.GET.lists()}

    def add_header(self, header: str, value: str | int) -> None:
        """
        Inserts a new header inside the headers list
        :param header: name of header to insert
        :param value: value of header
        """
        self._headers[header] = str(value)

    # -- Deprecation helpers (RFC 9745 / RFC 8594) --
    def add_deprecation_headers(self, successor_hint: str = "") -> None:
        """Append RFC 9745/8594 deprecation headers to the response.

        Called when a legacy (COMPAT-mode) endpoint is invoked so
        clients can discover the preferred successor.

        A response may carry several deprecation causes at once
        (e.g. legacy ``X-Auth-Token`` header AND a GET-on-POST
        custom-method).  ``Deprecation`` and ``Sunset`` describe a
        single project-wide deprecation moment, so they are
        idempotent (``add_header`` simply overwrites).  ``X-UDS-
        Deprecated-Reason`` accumulates reasons, comma-separated,
        so the client can see why *this* response was deprecated
        even when more than one cause applies.

        Parameters
        ----------
        successor_hint:
            Human-readable description of the successor, e.g.
            ``"use POST /rest/services-pools/<id>/publications"``
        """

        self.add_header("Deprecation", f"@{consts.rest.DEPRECATION_TS}")
        self.add_header("Sunset", consts.rest.SUNSET_DATE)
        self.add_header("X-UDS-Deprecated", "true")
        if successor_hint:
            existing = self._headers.get("X-UDS-Deprecated-Reason", "")
            merged = f"{existing}; {successor_hint}" if existing else successor_hint
            self.add_header("X-UDS-Deprecated-Reason", merged)

    def delete_header(self, header: str) -> None:
        """
        Removes an specific header from the headers list
        :param header: Name of header to remove
        """
        try:
            del self._headers[header]
        except Exception:  # nosec: intentionally ingoring exception
            pass  # If not found, just ignore it

    @property
    def request(self) -> "ExtendedHttpRequestWithUser":
        """
        Returns the request object
        """
        return self._request

    @property
    def params(self) -> dict[str, typing.Any]:
        """
        Returns the params object
        """
        return self._params

    @property
    def args(self) -> list[str]:
        """
        Returns the args object
        """
        return self._args

    @property
    def odata(self) -> "types.rest.api.ODataParams":
        return self._odata

    @property
    def principal(self) -> "types.auth.AuthenticatedPrincipal":
        """Return the identity resolved for this REST request."""
        return self._principal

    @property
    def session(self) -> "SessionStore":
        if self._session is None:
            raise Exception("No session available")
        return self._session

    @property
    def full_path(self) -> str:
        return self._path

    # Auth related
    def get_auth_token(self) -> str | None:
        """
        Returns the authentication token for this REST request
        """
        return self._auth_token

    @staticmethod
    def set_rest_auth(
        session: SessionBase,
        id_auth: int,
        username: str,
        password: str,
        locale: str,
        platform: str,
        scrambler: str,
    ) -> None:
        """
        Stores the authentication data inside current session
        :param session: session handler (Djano user session object)
        :param id_auth: Authenticator id (DB object id)
        :param username: Name of user (login name)
        :param locale: Assigned locale
        :param is_admin: If user is considered admin or not
        :param staff_member: If is considered as staff member
        """
        # crypt password and convert to base64
        passwd = codecs.encode(
            CryptoManager.manager().symmetric_encrypt(password, scrambler), "base64"
        ).decode()

        session["REST"] = {
            "auth": id_auth,
            "username": username,
            "password": passwd,
            "locale": locale,
            "platform": platform,
        }

    def gen_auth_token(
        self,
        id_auth: int,
        username: str,
        password: str,
        locale: str,
        platform: str,
        scrambler: str,
    ) -> str:
        """
        Generates the authentication token from a session, that is basically
        the session key itself
        :param id_auth: Authenticator id (DB object id)
        :param username: Name of user (login name)
        :param locale: Assigned locale
        :param is_admin: If user is considered admin or not
        :param staf_member: If user is considered staff member or not
        """
        session = SessionStore()
        Handler.set_rest_auth(
            session,
            id_auth,
            username,
            password,
            locale,
            platform,
            scrambler,
        )
        # Cookieless API session (``auth/login``): mark its origin and the IP
        # it was created from, so the resolver can enforce IP binding while
        # ENHANCED_SECURITY is on (web-derived sessions require the web
        # cookie instead).
        session[consts.auth.REST_SESSION_VIA_KEY] = consts.auth.REST_VIA_REST
        session[consts.auth.SESSION_IP_KEY] = self._request.ip
        session.save()
        self._auth_token = session.session_key
        self._session = session

        return typing.cast(str, self._auth_token)

    def clear_auth_token(self) -> None:
        """
        Cleans up the authentication token
        """
        self._auth_token = None
        if self._session:
            self._session.delete()
        self._session = None

    def get_user(self) -> "User":
        """Return the user represented by the current REST session."""
        if self._session is None:
            raise AccessDenied()
        return AuthenticationResolver._get_session_user(self._session)

    # Session related (from auth token)
    def recover_value(self, key: str) -> typing.Any:
        """
        Get REST session related value for a key
        """
        try:
            if self._session:
                # if key is password, its in base64, so decode it and return as bytes
                if key == "password":
                    return codecs.decode(self._session["REST"][key], "base64")
                return self._session["REST"].get(key)
            return None
        except Exception:
            return None

    def store_value(self, key: str, value: typing.Any) -> None:
        """
        Set a session key value
        """
        try:
            if self._session:
                # if key is password, its in base64, so encode it and store as str
                if key == "password":
                    self._session["REST"][key] = codecs.encode(value, "base64").decode()
                else:
                    self._session["REST"][key] = value
                self._session.accessed = True
                self._session.save()
        except Exception:
            logger.exception("Got an exception setting session value %s to %s", key, value)

    def is_ip_allowed(self) -> bool:
        try:
            return net.contains(GlobalConfig.ADMIN_TRUSTED_SOURCES.get(True), self._request.ip)
        except Exception:
            logger.warning(
                'Error checking trusted ADMIN source: "%s" does not seem to be a valid network string. Denying access.',
                GlobalConfig.ADMIN_TRUSTED_SOURCES.get(),
            )

        return False

    def is_admin(self) -> bool:
        """
        True if user of this REST request is administrator and SOURCE is valid admint trusted sources
        """
        return self._user.can_access(consts.Role.ADMIN) and self.is_ip_allowed()

    def is_staff_member(self) -> bool:
        """
        True if user of this REST request is member of staff
        """
        return bool(self.recover_value("staff_member")) and self.is_ip_allowed()

    def get_param(self, *names: str) -> str:
        """
        Returns the first parameter found in the parameters (_params) list

        Args:
            *names: List of names to search

        Example:
            _params = {'username': 'uname_admin', 'name': 'name_admin'}
            get_param('name') will return 'admin'
            get_param('username', 'name') will return 'uname_admin'
            get_param('name', 'username') will return 'name_admin'
            get_param('other') will return ''
        """
        for name in names:
            if name in self._params:
                return self._params[name]
        return ""

    def get_sort_field_info(self, *args: str) -> tuple[str, bool] | None:
        """
        Returns sorting information for the first sorting if it is contained in the odata orderby list.

        Args:
            args: The  possible name of the field name to check for sorting information.

        Returns:
            A tuple containing the clean field name found and a boolean indicating if the sorting is descending,

        Note:
            We only use the first in case of table sort translations, so this only returns info for the first field
        """
        if self.odata.orderby:
            order_field = self.odata.orderby[0]
            clean_field = order_field.lstrip("-")
            for field_name in args:
                if clean_field == field_name:
                    is_descending = order_field.startswith("-")
                    return (clean_field, is_descending)
        return None

    def apply_sort(self, qs: QuerySet[typing.Any]) -> list[typing.Any] | QuerySet[typing.Any]:
        """
        Custom sorting function to apply to querysets.
        Override this method in subclasses to provide custom sorting logic.

        Args:
            qs: The queryset to sort.
            order_by: The field name to sort by.

        Returns:
            The sorted queryset.
        """
        if not self.odata.orderby and not qs.model._meta.ordering:
            # Try to sort by primary if not alrady has another in ordering meta
            # to have stable order
            return qs.order_by("pk")
        return qs.order_by(*self.odata.orderby)

    def odata_allowed_fields(self) -> collections.abc.Set[str] | None:
        """Names allowed in ``$filter`` expressions for this handler.

        ``None`` means no restriction: handlers that do not expose a tabular
        collection keep the historical behavior. Model and detail handlers
        restrict the query to the fields their table declares as filterable,
        so real (never rendered) model columns — the password hash being the
        notable case — are not reachable through OData.
        """
        return None

    def odata_orderby_allowed_fields(self) -> collections.abc.Set[str] | None:
        """Names allowed in ``$orderby``. Defaults to the ``$filter`` set."""
        return self.odata_allowed_fields()

    def _check_orderby_fields(self) -> None:
        """Rejects ``$orderby`` fields outside the handler's allowed set."""
        allowed = self.odata_orderby_allowed_fields()
        if allowed is None:
            return
        for field in self.odata.orderby:
            name = field.lstrip("-")
            if name not in allowed:
                raise ValueError(f"Field not allowed in orderby: {name}")

    @typing.final
    def filter_odata_queryset(self, qs: QuerySet[typing.Any]) -> list[typing.Any]:
        """
        Filters the queryset based on odata

        Note: We return a list, because after applying slicing, querysets may be evaluated
              by using _result_cache, so we force evaluation here to avoid issues later.
        """
        # OData filter + sort. ``FieldError`` (e.g. an unknown field in
        # ``$filter``/``$orderby``) is a client error and must not surface
        # as an HTTP 500 leaking model schema.
        try:
            if self.odata.filter:
                qs = query_db_filter.exec_query(
                    self.odata.filter, qs, allowed_fields=self.odata_allowed_fields()
                )

            # Store total count before slicing
            self.add_header("X-Total-Count", str(qs.count()))

            # order_by must be unique and all fields are summited by once
            # As after slicing we can have a list, we may use list result from sorting
            if self.odata.orderby:
                self._check_orderby_fields()
                result = self.apply_sort(qs)
            else:
                result = qs
        except (ValueError, FieldError) as e:
            raise exceptions.rest.RequestError(f"Invalid odata: {e}") from e

        # If odata start/limit are set, apply them
        if self.odata.start is not None:
            result = result[self.odata.start :]
        # Note that limit is AFTER start because of previous line
        if self.odata.limit is not None:
            result = result[: self.odata.limit]

        # After slicing, the qs may be a list, so we ensure it's a list
        # to avoid issues later
        result = list(result)

        return result

    def filter_odata_data(self, data: collections.abc.Iterable[T]) -> list[T]:
        """
        Filters the dict base on the currnet odata
        """
        if self.odata.filter:
            try:
                data = list(query_filter.exec_query(self.odata.filter, data))

            except ValueError as e:
                raise exceptions.rest.RequestError(f"Invalid odata filter: {e}") from e
        else:
            data = list(data)

        # Get total items and set it on X-Total-Count (before pagination)
        try:
            self.add_header("X-Total-Count", len(data))
        except Exception as e:
            raise exceptions.rest.RequestError(f"Invalid odata: {e}")

        # Apply pagination (consistent with filter_odata_queryset)
        if self.odata.start is not None:
            data = data[self.odata.start :]
        if self.odata.limit is not None:
            data = data[: self.odata.limit]

        return data

    @classmethod
    def api_components(cls: type[typing.Self]) -> types.rest.api.Components:
        """
        Returns the types that should be registered
        """
        return types.rest.api.Components()

    @classmethod
    def api_paths(
        cls: type[typing.Self], path: str, tags: list[str], security: str
    ) -> dict[str, types.rest.api.PathItem]:
        """
        Returns the API operations that should be registered
        """
        if not cls.API_OPERATIONS:
            return {}

        def _update_op(
            op: types.rest.api.Operation | None,
        ) -> types.rest.api.Operation | None:
            if op is None:
                return None
            kw: dict[str, typing.Any] = {"tags": tags}
            if security:
                kw["security"] = security
            # Override linter complains
            return typing.cast(typing.Any, dataclasses.replace(op, **kw))

        return {
            path: types.rest.api.PathItem(
                get=_update_op(cls.API_OPERATIONS.get("get")),
                post=_update_op(cls.API_OPERATIONS.get("post")),
                put=_update_op(cls.API_OPERATIONS.get("put")),
                delete=_update_op(cls.API_OPERATIONS.get("delete")),
            )
        }

    # --- ETag / precondition helpers ---
    @typing.final
    def set_etag(self, etag: str) -> None:
        """Sets ``ETag`` header from a hex digest value (will be quoted)."""
        self.add_header("ETag", f'"{etag}"')

    def check_if_match_header(self, current_etag: str | None) -> None:
        """Validates ``If-Match`` / ``If-None-Match`` headers against current ETag.

        When neither header is present this is a no-op (preconditions optional).
        Accepted forms per RFC 7232: ``*``, quoted ``"<etag>"``, weak ``W/"<etag>"``.

        :param current_etag: Current resource ETag (hex digest, unquoted) for update
            paths, or ``None`` for create paths (where no previous ETag exists).
        """
        # Create paths have no previous ETag: ignore concrete If-Match / If-None-Match
        # (legacy GUI POST/PUT-create ships spurious ones), only enforce ``If-Match: *``
        # would imply "create only if not exists", which collides with the call site.
        if current_etag is None:
            if_match = self._request.headers.get("If-Match")
            if if_match is not None and if_match.strip() == "*":
                raise PreconditionFailed("If-Match: * on create path not allowed")
            return

        def _normalize(value: str) -> str:
            # Strip optional weak prefix and surrounding quotes/whitespace.
            return value.strip().removeprefix("W/").strip().strip('"')

        if_none_match = self._request.headers.get("If-None-Match")
        if if_none_match is not None:
            raw = if_none_match.strip()
            if raw == "*":
                raise PreconditionFailed("If-None-Match: resource already exists")
            if _normalize(raw) == current_etag:
                raise PreconditionFailed("If-None-Match etag matches current resource")
            # Concrete etag that does not match current -> accept.
            return

        if_match = self._request.headers.get("If-Match")
        if if_match is not None:
            raw = if_match.strip()
            if raw == "*":
                # Update path always has an item -> accept.
                return
            if _normalize(raw) != current_etag:
                raise PreconditionFailed("If-Match etag does not match")


class ErrorHandler(Handler):
    """
    This handler is used to return errors in a consistent way, and to log them properly

    Note: in fact, ROLE is not important here, we will not instantiate this handler,
    but use it as a "placeholder" for error logging. But we set this to ANONYMOUS anyway
    to allow any future upgrade.
    """

    ROLE = consts.Role.ANONYMOUS
