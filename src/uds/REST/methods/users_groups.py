#
# Copyright (c) 2014-2019 Virtual Cable S.L.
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
        Andres Schumann, aschumann at virtualcable dot es
        Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import collections.abc
import csv
import dataclasses
import datetime
import io
import logging
import typing

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db import transaction
from django.db.models import Model
from django.db.models import OuterRef
from django.db.models import Subquery
from django.utils.translation import gettext as _

from uds.core import consts
from uds.core import exceptions
from uds.core import types
from uds.core.auths.auth import revoke_user_web_sessions
from uds.core.auths.user import User as AUser
from uds.core.managers.crypto import CryptoManager
from uds.core.types.states import State
from uds.core.util import ensure
from uds.core.util import log
from uds.core.util import ui as ui_utils
from uds.core.util import validators
from uds.core.util.config import GlobalConfig
from uds.core.util.model import process_uuid
from uds.core.util.model import sql_stamp_seconds
from uds.models import Authenticator
from uds.models import Group
from uds.models import Properties
from uds.models import ServicePool
from uds.models import User
from uds.models import UserService
from uds.models.user import api_token_hint, create_api_token, hash_api_token
from uds.REST.model import DetailHandler
from uds.REST.utils import sanitize_rest_scopes

from .user_services import AssignedUserService
from .user_services import UserServiceItem

if typing.TYPE_CHECKING:
    from django.db.models.query import QuerySet

logger: logging.Logger = logging.getLogger(__name__)

# Details of /auth


def get_groups_from_metagroup(groups: collections.abc.Iterable[Group]) -> collections.abc.Iterable[Group]:
    for g in groups:
        if g.is_meta:
            yield from g.groups.all()
        else:
            yield g


def get_service_pools_for_groups(
    groups: collections.abc.Iterable[Group],
) -> collections.abc.Iterable[ServicePool]:
    yield from ServicePool.get_pools_for_groups(groups, visible_only=False)


@dataclasses.dataclass
class UserItem(types.rest.BaseRestItem):
    id: str
    name: str
    real_name: str
    comments: str
    state: str
    staff_member: bool
    is_admin: bool
    last_access: datetime.datetime
    mfa_data: str
    role: str
    parent: str | None
    token: str
    groups: list[str] | types.rest.NotRequired = types.rest.NotRequired.field()


class Users(DetailHandler[UserItem]):
    CUSTOM_METHODS: typing.ClassVar[list[types.rest.ModelCustomMethod]] = [
        types.rest.ModelCustomMethod(
            "services_pools", description="Retrieve all service pools in which this user has active assignments"
        ),
        types.rest.ModelCustomMethod(
            "user_services", description="List all user services currently assigned to this user"
        ),
        types.rest.ModelCustomMethod(
            "clean_related",
            method=types.rest.CustomMethodMethod.POST,
            description="Reset the user's related external data (currently only the MFA data)",
        ),
        types.rest.ModelCustomMethod(
            "biometric_credentials",
            description="List the WebAuthn (biometric) credentials registered for this user",
        ),
        types.rest.ModelCustomMethod(
            "revoke_biometric",
            method=types.rest.CustomMethodMethod.POST,
            description="Revoke all WebAuthn (biometric) credentials registered for this user",
        ),
        types.rest.ModelCustomMethod(
            "add_to_group",
            method=types.rest.CustomMethodMethod.POST,
            description="Add this user to an existing group within the same authenticator",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "group": types.rest.api.SchemaProperty(
                        type="string", description="UUID of the group to add the user to"
                    )
                },
            ),
        ),
        types.rest.ModelCustomMethod(
            "enable_launcher_logging",
            method=types.rest.CustomMethodMethod.POST,
            description="Enable or disable Launcher-side logging for this user (toggles on each invocation)",
        ),
        types.rest.ModelCustomMethod(
            "token",
            method=types.rest.CustomMethodMethod.POST,
            description=(
                "Issue a new REST/MCP API token for this user, returning the raw value only once."
                " Optional 'allowed_paths' (list of REST paths relative to the REST root, e.g. ['mcp'])"
                " limits this user to those REST paths; an empty list removes any previous restriction."
            ),
            required_permission=types.permissions.PermissionType.MANAGEMENT,
        ),
        types.rest.ModelCustomMethod(
            "token",
            method=types.rest.CustomMethodMethod.DELETE,
            description="Revoke this user's REST/MCP API token if one is active",
            required_permission=types.permissions.PermissionType.MANAGEMENT,
        ),
        types.rest.ModelCustomMethod(
            "importcsv",
            method=types.rest.CustomMethodMethod.POST,
            description="Import users from CSV data into an external authenticator",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "data": types.rest.api.SchemaProperty(
                        type="string", description="CSV content with user entries"
                    ),
                    "has_header": types.rest.api.SchemaProperty(
                        type="boolean", description="Whether the CSV has a header row"
                    ),
                    "separator": types.rest.api.SchemaProperty(
                        type="string", description="CSV field separator character (default comma)"
                    ),
                },
            ),
            required_permission=types.permissions.PermissionType.MANAGEMENT,
        ),
        types.rest.ModelCustomMethod(
            "importcsv",
            method=types.rest.CustomMethodMethod.PUT,
            description="Import users from CSV data into an external authenticator (compat)",
            required_permission=types.permissions.PermissionType.MANAGEMENT,
        ),
        types.rest.ModelCustomMethod(
            "import",
            method=types.rest.CustomMethodMethod.POST,
            description="Import users from CSV data into an external authenticator",
            required_permission=types.permissions.PermissionType.MANAGEMENT,
        ),
    ]

    @staticmethod
    def as_user_item(user: "User", token_hint: str = "") -> UserItem:
        if token_hint and user.rest_allowed_paths:
            # The scopes belong to the user, so a token that cannot leave the MCP
            # endpoint has to say so where the administrator reads it
            scope = _("MCP only") if user.rest_allowed_paths == ["mcp"] else _("restricted")
            token_hint = f"{token_hint} ({scope})"
        return UserItem(
            id=user.uuid,
            name=user.name,
            real_name=user.real_name,
            comments=user.comments,
            state=user.state,
            staff_member=user.staff_member,
            is_admin=user.is_admin,
            last_access=user.last_access,
            mfa_data=user.mfa_data,
            parent=user.parent,
            token=token_hint,
            groups=[i.uuid for i in user.get_groups()],
            role=user.get_role().as_str(),
        )

    @typing.override
    def apply_sort(self, qs: "QuerySet[typing.Any]") -> "list[typing.Any] | QuerySet[typing.Any]":
        if field_info := self.get_sort_field_info("role"):
            descending = "-" if field_info[1] else ""
            return qs.order_by(f"{descending}is_admin", f"{descending}staff_member")

        if field_info := self.get_sort_field_info("token"):
            descending = "-" if field_info[1] else ""
            token_hint = Properties.objects.filter(
                owner_id=OuterRef("uuid"), owner_type="user", key="token_hint"
            ).values("value")[:1]
            return qs.annotate(token_hint=Subquery(token_hint)).order_by(f"{descending}token_hint")

        return super().apply_sort(qs)

    @typing.override
    def get_item_position(self, parent: "Model", item_uuid: str) -> int:
        parent = ensure.is_instance(parent, Authenticator)

        return self.calc_item_position(item_uuid, parent.users.all())

    @typing.override
    def get_items(self, parent: "Model") -> types.rest.ItemsResult[UserItem]:
        parent = ensure.is_instance(parent, Authenticator)

        users = self.odata_filter(parent.users.prefetch_related("groups", "groups__manager"))
        hints = dict(
            Properties.objects.filter(
                owner_id__in=[i.uuid for i in users], owner_type="user", key="token_hint"
            ).values_list("owner_id", "value")
        )
        return [self.as_user_item(i, hints.get(i.uuid, "")) for i in users]

    @typing.override
    def get_item(self, parent: "Model", item: str) -> UserItem:
        parent = ensure.is_instance(parent, Authenticator)

        db_usr = parent.users.get(uuid__iexact=process_uuid(item))
        user_item = self.as_user_item(db_usr, db_usr.properties.get("token_hint", ""))
        auth_usr = AUser(db_usr)
        user_item.groups = [g.db_obj().uuid for g in auth_usr.groups()]
        return user_item

    @typing.override
    def get_table(self, parent: "Model") -> types.rest.TableInfo:
        parent = ensure.is_instance(parent, Authenticator)
        return (
            ui_utils.TableBuilder(_("Users of {0}").format(parent.name))
            .icon(name="name", title=_("Username"), visible=True)
            .text_column(name="role", title=_("Role"))
            .text_column(name="real_name", title=_("Name"))
            .text_column(name="comments", title=_("Comments"))
            .dict_column(
                name="state", title=_("Status"), dct={State.ACTIVE: _("Enabled"), State.INACTIVE: _("Disabled")}
            )
            .datetime_column(name="last_access", title=_("Last access"))
            .text_column(name="token", title=_("API token"))
            .row_style(prefix="row-state-", field="state")
            .with_filter_fields("name", "real_name", "comments", "state", "last_access")
        ).build()

    @typing.override
    def get_logs(self, parent: "Model", item: str) -> list[typing.Any]:
        parent = ensure.is_instance(parent, Authenticator)
        user = None
        try:
            user = parent.users.get(uuid=process_uuid(item))
        except User.DoesNotExist:
            raise exceptions.rest.NotFound(_("User not found")) from None
        except Exception as e:
            logger.error("Error getting user %s: %s", item, e)
            raise exceptions.rest.ResponseError(_("Error getting user")) from e

        return log.get_logs(user)

    @typing.override
    def save_item(self, parent: "Model", item: str | None) -> typing.Any:
        parent = ensure.is_instance(parent, Authenticator)
        logger.debug("Saving user %s / %s", parent, item)
        valid_fields = [
            "name",
            "real_name",
            "comments",
            "state",
            "staff_member",
            "is_admin",
        ]
        if self._params.get("name", "").strip() == "":
            raise exceptions.rest.RequestError(_("Username cannot be empty"))

        if "password" in self._params:
            valid_fields.append("password")
            # Check password complexity for internal users. Done
            # before hashing: only the administrator-assigned plain password is
            # evaluated, and only when the authenticator stores it in our own
            # database (external sources manage their own passwords).
            if (
                parent.get_instance().external_source is False
                and GlobalConfig.ENFORCE_PASSWORD_COMPLEXITY.as_bool(True)
            ):
                try:
                    validators.validate_password_complexity(
                        self._params["password"],
                        min_length=GlobalConfig.PASSWORD_MIN_LENGTH.as_int(),
                    )
                except exceptions.ui.ValidationError as e:
                    raise exceptions.rest.RequestError(str(e)) from e
            self._params["password"] = CryptoManager.manager().hash(self._params["password"])

        if "mfa_data" in self._params:
            valid_fields.append("mfa_data")
            self._params["mfa_data"] = self._params["mfa_data"].strip()

        fields = self.fields_from_params(valid_fields)
        if not self._user.is_admin:
            del fields["staff_member"]
            del fields["is_admin"]

        user = None
        try:
            with transaction.atomic():
                auth = parent.get_instance()
                if item is None:  # Create new
                    auth.create_user(
                        fields
                    )  # this throws an exception if there is an error (for example, this auth can't create users)
                    user = parent.users.create(**fields)
                else:
                    user = parent.users.select_for_update().get(uuid=process_uuid(item))
                    self._ensure_can_modify(user)
                    auth.modify_user(fields)  # Notifies authenticator
                    typing.cast(dict[str, typing.Any], user.__dict__).update(  # pyrefly: ignore[redundant-cast]
                        fields
                    )
                    user.save()
                    if "password" in fields:
                        # Password changed: every tracked web session of this
                        # user is revoked (along with the derived REST token).
                        # If the user changed their own password, the session
                        # serving the request is kept; when an admin resets
                        # someone else's, all web sessions die.
                        current = getattr(self._request, "rest_web_session", None)
                        keep = current.session_key if (current is not None and user == self._user) else None
                        revoke_user_web_sessions(user, keep_session_key=keep)
                        user.log(
                            "Password changed: previous web sessions revoked",
                            types.log.LogLevel.INFO,
                            types.log.LogSource.REST,
                        )

                logger.debug("User parent: %s", user.parent)
                # If internal auth, and not a child user, save groups
                if not auth.external_source and not user.parent:
                    groups = self.fields_from_params(["groups"])["groups"]
                    # Save but skip meta groups, they are not real groups, but just a way to group users based on rules
                    user.groups.set(g for g in parent.groups.filter(uuid__in=groups) if g.is_meta is False)

                # Report the saved user with the same shape GET returns (read
                # inside the transaction, so it reflects this very save)
                return self.get_item(parent, user.uuid)
        except User.DoesNotExist:
            raise exceptions.rest.NotFound(_("User not found")) from None
        except IntegrityError:  # Duplicate key probably
            raise exceptions.rest.RequestError(_("User already exists (duplicate key error)")) from None
        except ValidationError as e:
            raise exceptions.rest.RequestError(str(e.message)) from e
        except exceptions.auth.AuthenticatorException as e:
            raise exceptions.rest.RequestError(str(e)) from e
        except (exceptions.rest.RequestError, exceptions.rest.AccessDenied):
            raise  # Re-raise
        except Exception as e:
            logger.error("Error saving user %s: %s", item, e)
            raise exceptions.rest.ResponseError(_("Error saving user")) from e

    def _ensure_can_modify(self, user: "User") -> None:
        if self._user.is_admin or user == self._user:
            return
        if user.is_admin or user.staff_member:
            logger.warning("Modification of user %s denied due to insufficient rights", user.pretty_name)
            raise exceptions.rest.AccessDenied(_("Modification of privileged users requires admin rights"))

    @typing.override
    def delete_item(self, parent: "Model", item: str) -> None:
        parent = ensure.is_instance(parent, Authenticator)
        try:
            user = parent.users.get(uuid=process_uuid(item))
            if not self._user.is_admin and (user.is_admin or user.staff_member):
                logger.warning(
                    "Removal of user %s denied due to insufficients rights",
                    user.pretty_name,
                )
                raise exceptions.rest.AccessDenied(
                    f"Removal of user {user.pretty_name} denied due to insufficients rights"
                )

            assigned_userservice: UserService
            for assigned_userservice in user.userServices.all():
                try:
                    assigned_userservice.user = None
                    assigned_userservice.save(update_fields=["user"])
                    assigned_userservice.remove_or_cancel()
                except Exception:
                    logger.exception("Removing user service")
                    try:
                        assigned_userservice.save()
                    except Exception:
                        logger.exception("Saving user on removing error")

            user.delete()
        except User.DoesNotExist:
            raise exceptions.rest.NotFound(_("User not found")) from None
        except Exception as e:
            logger.error("Error on user removal of %s.%s:  %s", parent.name, item, e)
            raise exceptions.rest.ResponseError(_("Error removing user")) from e

    def services_pools(self, parent: "Model", item: str) -> list[dict[str, typing.Any]]:
        """
        API:
            Returns the service pools assigned to a user
        """
        parent = ensure.is_instance(parent, Authenticator)
        uuid = process_uuid(item)
        user = parent.users.get(uuid=process_uuid(uuid))
        res: list[dict[str, typing.Any]] = []
        groups = list(user.get_groups())
        for i in get_service_pools_for_groups(groups):
            res.append(
                {
                    "id": i.uuid,
                    "name": i.name,
                    "thumb": i.image.thumb64 if i.image is not None else consts.images.DEFAULT_THUMB_BASE64,
                    "user_services_count": i.userServices.exclude(
                        state__in=(State.REMOVED, State.ERROR)
                    ).count(),
                    "state": _("With errors") if i.is_restrained() else _("Ok"),
                }
            )

        return res

    def user_services(self, parent: "Authenticator", item: str) -> list[UserServiceItem]:
        parent = ensure.is_instance(parent, Authenticator)
        uuid = process_uuid(item)
        user = parent.users.get(uuid=process_uuid(uuid))

        def item_as_dict(assigned_user_service: "UserService") -> UserServiceItem:
            base = AssignedUserService.userservice_item(assigned_user_service)
            base.pool_name = assigned_user_service.deployed_service.name
            base.pool_id = assigned_user_service.deployed_service.uuid
            return base

        return [
            item_as_dict(i)
            for i in user.userServices.all().prefetch_related("deployed_service").filter(state=State.USABLE)
        ]

    def clean_related(self, parent: "Authenticator", item: str) -> dict[str, str]:
        uuid = process_uuid(item)
        user = parent.users.get(uuid=process_uuid(uuid))
        user.clean_related_data()
        return {"status": "ok"}

    def biometric_credentials(self, parent: "Authenticator", item: str) -> list[dict[str, typing.Any]]:
        """Lists the WebAuthn (biometric) credentials registered for this user."""
        parent = ensure.is_instance(parent, Authenticator)
        user = parent.users.get(uuid=process_uuid(item))
        return [
            {
                "credential_id": credential.credential_id,
                "rp_id": credential.rp_id,
                "aaguid": credential.aaguid,
                "generation": credential.generation,
                "created": credential.created,
                "last_used": credential.last_used,
            }
            for credential in user.webauthn_credentials.all()
        ]

    def revoke_biometric(self, parent: "Authenticator", item: str) -> dict[str, typing.Any]:
        """Revokes (deletes) all WebAuthn (biometric) credentials of this user.

        The affected user will simply login normally (password) on his next
        visit, and can register again if the facility is allowed.
        """
        parent = ensure.is_instance(parent, Authenticator)
        user = parent.users.get(uuid=process_uuid(item))
        revoked = user.webauthn_credentials.remove_all()
        if revoked:
            user.log(
                f"Biometric credentials ({revoked}) revoked by {self._user.pretty_name}",
                types.log.LogLevel.INFO,
                types.log.LogSource.REST,
            )
        return {"status": "ok", "revoked": revoked}

    def add_to_group(self, parent: "Authenticator", item: str) -> dict[str, str]:
        uuid = process_uuid(item)
        user = parent.users.get(uuid=process_uuid(uuid))
        # On external authenticators the membership is synced from the
        # provider (on edit and on login), so a manual addition would
        # not survive the next refresh
        if parent.get_instance().external_source:
            raise exceptions.rest.NotSupportedError(
                _(
                    "Cannot add users to groups of an external authenticator: membership is synced from the provider"
                )
            )
        group = parent.groups.get(uuid=process_uuid(self._params["group"]))
        user.log(
            f"Added to group {group.name} by {self._user.pretty_name}",
            types.log.LogLevel.INFO,
            types.log.LogSource.REST,
        )
        group.log(
            f"Added user {user.name} by {self._user.pretty_name}",
            types.log.LogLevel.INFO,
            types.log.LogSource.REST,
        )
        user.groups.add(group)
        return {"status": "ok"}

    def enable_launcher_logging(self, parent: "Model", item: str) -> dict[str, str]:
        parent = ensure.is_instance(parent, Authenticator)
        user = parent.users.get(uuid=process_uuid(item))
        user.log(
            f"Launcher logging enabled by {self._user.pretty_name}",
            types.log.LogLevel.INFO,
            types.log.LogSource.REST,
        )
        with user.properties as props:
            # The property keeps its old name: it is stored data, and 4.0 and
            # earlier installations upgrading to 5.0 carry rows written under it.
            props["client_logging"] = sql_stamp_seconds()

        return {"status": "ok"}

    def _manage_token(self, parent: "Model", item: str) -> dict[str, str | None]:
        """Shared dispatcher for the single ``token`` custom method (POST/DELETE)."""
        if not self._user.is_admin:
            raise exceptions.rest.AccessDenied()

        parent = ensure.is_instance(parent, Authenticator)
        try:
            user = parent.users.get(uuid=process_uuid(item))
        except User.DoesNotExist:
            raise exceptions.rest.NotFound(_("User not found")) from None

        if self._operation == "post":
            # Optional REST path scopes. The restriction is stored as a user
            # property (not on the token itself), so it persists across token
            # re-issues; an explicit empty list removes it. Validated before
            # touching the token so a bad payload answers with a clean 400.
            scopes: list[str] | None = None
            if "allowed_paths" in self._params:
                scopes = sanitize_rest_scopes(self._params["allowed_paths"])
            if user.token_hash is not None:
                raise exceptions.rest.RequestError(_("User already has an API token"))
            raw_token = create_api_token()
            user.token_hash = hash_api_token(raw_token)
            user.save(update_fields=["token_hash"])
            hint = api_token_hint(raw_token)
            with user.properties as props:
                props["token_hint"] = hint
            if scopes is not None:
                user.rest_allowed_paths = scopes
            user.log(
                f"API token issued by {self._user.pretty_name}",
                types.log.LogLevel.INFO,
                types.log.LogSource.REST,
            )
            return {"user_uuid": user.uuid, "token": raw_token, "token_hint": hint}

        # DELETE
        user.token_hash = None
        user.save(update_fields=["token_hash"])
        with user.properties as props:
            props.pop("token_hint", None)
        user.log(
            f"API token revoked by {self._user.pretty_name}",
            types.log.LogLevel.INFO,
            types.log.LogSource.REST,
        )
        return {"user_uuid": user.uuid, "token": None, "token_hint": None}

    def token(self, parent: "Model", item: str) -> dict[str, str | None]:
        """Create (POST) or revoke (DELETE) this user's REST/MCP API token."""
        return self._manage_token(parent, item)

    def importcsv(self, parent: "Model") -> list[str]:
        parent = ensure.is_instance(parent, Authenticator)

        if not parent.get_instance().external_source:
            raise exceptions.rest.NotSupportedError(_("Only external authenticators support CSV user import"))

        data: typing.Any = self._params.get("data", "")
        has_header: bool = self._params.get("has_header", False)
        separator: str = self._params.get("separator", ",")
        if not separator or len(separator) != 1:
            separator = ","

        logger.debug(
            "User CSV import: data len %s, has_header: %s, separator: %s",
            len(str(data)),
            has_header,
            separator,
        )

        if isinstance(data, list):
            rows = typing.cast(collections.abc.Iterable[list[str]], data)
            if has_header and rows:
                rows = list(rows)[1:]
        else:
            csv_file = io.StringIO(str(data))
            reader = csv.reader(csv_file, delimiter=separator)
            if has_header:
                try:
                    next(reader)
                except StopIteration:
                    return [_("CSV has no data rows")]
            rows = typing.cast("collections.abc.Iterable[list[str]]", reader)

        import_errors: list[str] = []
        for line_number, row in enumerate(rows, 1):
            if len(row) == 0 or not any(field.strip() for field in row):
                continue
            username = row[0].strip()
            if not username:
                import_errors.append(
                    _("Line {line}: Username cannot be empty, skipping").format(line=line_number)
                )
                continue

            comments = ""
            if len(row) > 1 and row[1].strip():
                comments = f"{row[1].strip()} (import)"

            if parent.users.filter(name=username).exists():
                import_errors.append(
                    _("Line {line}: User '{username}' already exists, skipping").format(
                        line=line_number, username=username
                    )
                )
                continue

            try:
                parent.users.create(
                    name=username,
                    real_name=username,
                    comments=comments,
                    state=State.ACTIVE,
                    password="",
                    mfa_data="",
                    staff_member=False,
                    is_admin=False,
                )
            except Exception as e:
                import_errors.append(
                    _("Line {line}: Error creating user '{username}': {error}").format(
                        line=line_number, username=username, error=e
                    )
                )
                logger.exception("Error importing user %s on line %s", username, line_number)

        return import_errors


setattr(Users, "import", Users.importcsv)


@dataclasses.dataclass
class GroupItem(types.rest.BaseRestItem):
    id: str
    name: str
    comments: str
    state: str
    type: str
    meta_if_any: bool
    skip_mfa: str
    groups: list[str] | types.rest.NotRequired = types.rest.NotRequired.field()
    pools: list[str] | types.rest.NotRequired = types.rest.NotRequired.field()


class Groups(DetailHandler[GroupItem]):
    CUSTOM_METHODS: typing.ClassVar[list[types.rest.ModelCustomMethod]] = [
        types.rest.ModelCustomMethod(
            "services_pools", description="Retrieve all service pools that this group has access to"
        ),
        types.rest.ModelCustomMethod("users", description="List all users belonging to this group"),
    ]

    @staticmethod
    def as_group_item(group: "Group") -> GroupItem:
        val = GroupItem(
            id=group.uuid,
            name=group.name,
            comments=group.comments,
            state=group.state,
            type=group.is_meta and "meta" or "group",
            meta_if_any=group.meta_if_any,
            skip_mfa=group.skip_mfa,
        )
        if group.is_meta:
            val.groups = [x.uuid for x in group.groups.all().order_by("name")]
        return val

    @typing.override
    def get_item_position(self, parent: "Model", item_uuid: str) -> int:
        parent = ensure.is_instance(parent, Authenticator)
        return self.calc_item_position(item_uuid, parent.groups.all())

    @typing.override
    def get_items(self, parent: "Model") -> types.rest.ItemsResult["GroupItem"]:
        parent = ensure.is_instance(parent, Authenticator)
        q = self.odata_filter(parent.groups.all())
        return [self.as_group_item(i) for i in q]

    @typing.override
    def get_logs(self, parent: "Model", item: str) -> list[typing.Any]:
        parent = ensure.is_instance(parent, Authenticator)
        db_grp = None
        try:
            db_grp = parent.groups.get(uuid=process_uuid(item))
        except Group.DoesNotExist:
            raise exceptions.rest.NotFound(_("Group not found")) from None
        except Exception as e:
            logger.error("Error getting group %s: %s", item, e)
            raise exceptions.rest.ResponseError(_("Error getting group")) from e

        return log.get_logs(db_grp)

    @typing.override
    def get_item(self, parent: "Model", item: str) -> "GroupItem":
        parent = ensure.is_instance(parent, Authenticator)
        db_grp = parent.groups.filter(uuid=process_uuid(item)).first()
        if not db_grp:
            raise exceptions.rest.NotFound(_("Group not found")) from None
        grp = self.as_group_item(db_grp)
        grp.pools = [v.uuid for v in get_service_pools_for_groups([db_grp])]
        return grp

    @typing.override
    def get_table(self, parent: "Model") -> types.rest.TableInfo:
        parent = ensure.is_instance(parent, Authenticator)
        return (
            ui_utils.TableBuilder(_("Groups of {0}").format(parent.name))
            .text_column(name="name", title=_("Group"), visible=True)
            .text_column(name="comments", title=_("Comments"))
            .dict_column(name="state", title=_("Status"), dct=State.literals_dict())
            .dict_column(name="skip_mfa", title=_("Skip MFA"), dct=State.literals_dict())
            .with_filter_fields("name", "comments", "state", "skip_mfa")
        ).build()

    @typing.override
    def enum_types(
        self, parent: "Model", for_type: str | None
    ) -> collections.abc.Iterable[types.rest.TypeInfo]:
        ensure.is_instance(parent, Authenticator)  # Just ensures type
        types_dict: dict[str, dict[str, str]] = {
            "group": {"name": _("Group"), "description": _("UDS Group")},
            "meta": {"name": _("Meta group"), "description": _("UDS Meta Group")},
        }
        types_list: list[types.rest.TypeInfo] = [
            types.rest.TypeInfo(
                name=v["name"],
                type=k,
                description=v["description"],
                icon="",
            )
            for k, v in types_dict.items()
        ]

        if not for_type:
            return types_list

        try:
            return [next(filter(lambda x: x.type == for_type, types_list))]
        except StopIteration:
            logger.error("Type %s not found in %s", for_type, types_list)
            raise exceptions.rest.NotFound(_("Group type not found")) from None

    @typing.override
    def save_item(self, parent: "Model", item: str | None) -> typing.Any:
        # Write and answer-read share one transaction, so a failure on the
        # serialized answer rolls the whole save back (same as Users).
        with transaction.atomic():
            return self._save_item(parent, item)

    def _save_item(self, parent: "Model", item: str | None) -> typing.Any:
        parent = ensure.is_instance(parent, Authenticator)
        group = None  # Avoid warning on reference before assignment
        try:
            is_meta = self._params["type"] == "meta"
            meta_if_any = self._params.get("meta_if_any", False)
            pools = self._params.get("pools", None)
            skip_check = self._params.get("skip_check", False)
            logger.debug("Saving group %s / %s", parent, item)
            logger.debug("Meta any %s", meta_if_any)
            logger.debug("Pools: %s", pools)
            logger.debug("Skip check: %s", skip_check)
            valid_fields = ["name", "comments", "state", "skip_mfa"]
            if self._params.get("name", "") == "":
                raise exceptions.rest.RequestError(_("Group name is required"))
            fields = self.fields_from_params(valid_fields)
            is_pattern = fields.get("name", "").find("pat:") == 0
            auth = parent.get_instance()
            to_save: dict[str, typing.Any] = {}
            # Previous values, filled on the update branch to report what
            # the save actually changed on the group trail
            prev_columns: dict[str, typing.Any] = {}
            prev_members: set[str] = set()
            prev_pools: set[str] = set()
            if not item:  # Create new
                if not is_meta and not is_pattern and not skip_check:
                    auth.create_group(
                        fields
                    )  # this throws an exception if there is an error (for example, this auth can't create groups)
                for k in valid_fields:
                    to_save[k] = fields[k]
                to_save["comments"] = fields["comments"][:255]
                to_save["is_meta"] = is_meta
                to_save["meta_if_any"] = meta_if_any
                group = parent.groups.create(**to_save)
            else:
                if not is_meta and not is_pattern:
                    auth.modify_group(fields)
                for k in valid_fields:
                    to_save[k] = fields[k]
                del to_save["name"]  # Name can't be changed
                to_save["comments"] = fields["comments"][:255]
                to_save["meta_if_any"] = meta_if_any
                to_save["skip_mfa"] = fields["skip_mfa"]

                group = parent.groups.get(uuid=process_uuid(item))
                # Snapshot the current values to report what the save
                # actually changed on the group trail
                prev_columns = {k: getattr(group, k) for k in ("comments", "state", "skip_mfa", "meta_if_any")}
                prev_members = set(group.groups.values_list("uuid", flat=True))
                prev_pools = set(group.deployedServices.values_list("uuid", flat=True))
                typing.cast(dict[str, typing.Any], group.__dict__).update(  # pyrefly: ignore[redundant-cast]
                    to_save
                )

            if is_meta:
                # Do not allow to add meta groups to meta groups
                group.groups.set(
                    i for i in parent.groups.filter(uuid__in=self._params["groups"]) if i.is_meta is False
                )

            if pools:
                # Update pools
                group.deployedServices.set(ServicePool.objects.filter(uuid__in=pools))

            group.save()
            if not item:
                kind = "meta" if is_meta else ("pattern" if is_pattern else "normal")
                group.log(
                    f"Created {kind} group {group.name} by {self._user.pretty_name}",
                    types.log.LogLevel.INFO,
                    types.log.LogSource.ADMIN,
                )
            else:
                changes: list[str] = []
                changed_columns = [k for k, v in prev_columns.items() if getattr(group, k) != v]
                if changed_columns:
                    changes.append("changed " + ", ".join(changed_columns))
                new_members = set(group.groups.values_list("uuid", flat=True))
                if is_meta and new_members != prev_members:
                    changes.append(f"members updated ({len(new_members)})")
                new_pools = set(group.deployedServices.values_list("uuid", flat=True))
                if new_pools != prev_pools:
                    changes.append(f"pool grants updated ({len(new_pools)})")
                message = f"Modified group {group.name} by {self._user.pretty_name}"
                if changes:
                    message += ": " + "; ".join(changes)
                group.log(message, types.log.LogLevel.INFO, types.log.LogSource.ADMIN)

            return self.get_item(parent, group.uuid)
        except Group.DoesNotExist:
            raise exceptions.rest.NotFound(_("Group not found")) from None
        except IntegrityError:  # Duplicate key probably
            raise exceptions.rest.RequestError(_("User already exists (duplicate key error)")) from None
        except exceptions.auth.AuthenticatorException as e:
            raise exceptions.rest.RequestError(str(e)) from e
        except exceptions.rest.RequestError:  # pylint: disable=try-except-raise
            raise  # Re-raise
        except Exception as e:
            logger.error("Error saving group %s: %s", item, e)
            raise exceptions.rest.ResponseError(_("Error saving group")) from e

    @typing.override
    def delete_item(self, parent: "Model", item: str) -> None:
        parent = ensure.is_instance(parent, Authenticator)
        try:
            group = parent.groups.get(uuid=item)
            # The group trail dies with the row (pre_delete clears its
            # logs), so the deletion is recorded on the authenticator
            log.log(
                parent,
                types.log.LogLevel.INFO,
                f"Deleted group {group.name} by {self._user.pretty_name}",
                types.log.LogSource.ADMIN,
            )
            group.delete()
        except exceptions.rest.NotFound:
            raise exceptions.rest.NotFound(_("Group not found")) from None
        except Exception as e:
            logger.error("Error deleting group %s: %s", item, e)
            raise exceptions.rest.ResponseError(_("Error deleting group")) from e

    def services_pools(self, parent: "Model", item: str) -> list[collections.abc.Mapping[str, typing.Any]]:
        parent = ensure.is_instance(parent, Authenticator)
        uuid = process_uuid(item)
        group = parent.groups.get(uuid=process_uuid(uuid))
        res: list[collections.abc.Mapping[str, typing.Any]] = []
        for i in get_service_pools_for_groups((group,)):
            res.append(
                {
                    "id": i.uuid,
                    "name": i.name,
                    "thumb": i.image.thumb64 if i.image is not None else consts.images.DEFAULT_THUMB_BASE64,
                    "user_services_count": i.userServices.exclude(
                        state__in=(State.REMOVED, State.ERROR)
                    ).count(),
                    "state": _("With errors") if i.is_restrained() else _("Ok"),
                }
            )

        return res

    def users(self, parent: "Model", item: str) -> list[collections.abc.Mapping[str, typing.Any]]:
        uuid = process_uuid(item)
        parent = ensure.is_instance(parent, Authenticator)
        group = parent.groups.get(uuid=process_uuid(uuid))

        def info(user: "User") -> dict[str, typing.Any]:
            return {
                "id": user.uuid,
                "name": user.name,
                "real_name": user.real_name,
                "state": user.state,
                "last_access": user.last_access,
            }

        if group.is_meta:
            # Get all users for everygroup and
            groups = get_groups_from_metagroup((group,))
            users_set: set[User] | None = None
            for g in groups:
                current_set: set[User] = set(g.users.all())
                if users_set is None:
                    users_set = current_set
                else:
                    if group.meta_if_any:
                        users_set |= current_set
                    else:
                        users_set &= current_set

                        if not users_set:
                            break  # If already empty, stop
            users = list(users_set or {}) if users_set else []
        else:
            users = list(group.users.all())

        return [info(i) for i in users]
