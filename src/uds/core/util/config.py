#
# Copyright (c) 2012-2021 Virtual Cable S.L.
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
Author: Andres Schumann, aschumann at virtualcable dot es
"""

import collections.abc
import enum
import logging
import secrets
import sys
import typing

from django.apps import apps
from django.db.models import signals
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from uds.core import consts
from uds.core.managers.crypto import CryptoManager
from uds.models.config import Config as DBConfig

logger: logging.Logger = logging.getLogger(__name__)


class Config:
    # Global configuration values
    _for_saving_later: typing.ClassVar[list[tuple["Config.Value", typing.Any]]] = []
    _for_recovering_later: typing.ClassVar[list["Config.Value"]] = []
    _for_removal_later: typing.ClassVar[list[tuple[str, str]]] = []

    # For custom params (for choices mainly)
    _config_params: typing.ClassVar[dict[str, typing.Any]] = {}

    # Group of each value, only kept in memory. Filled when the declaring module is imported and keyed
    # by section.key, so values rebuilt from database (enumerate) resolve their group too
    _config_groups: typing.ClassVar[dict[str, "Config.GroupType"]] = {}

    # If we are migrating, we do not want to access database
    _is_migrating: typing.ClassVar[bool] = False

    # If initialization has been done
    _initialization_finished: typing.ClassVar[bool] = False

    # Fields types, so inputs get more "beautiful"
    class FieldType(enum.IntEnum):
        UNKNOWN = -1
        TEXT = 0
        LONGTEXT = 1
        NUMERIC = 2
        BOOLEAN = 3
        CHOICE = 4  # Choice fields must set its parameters on global "_config_params" (by calling ".set_params" method)
        READ = 5  # Only can viewed, but not changed (can be changed througn API, it's just read only to avoid "mistakes")
        HIDDEN = 6  # Not visible on "admin" config edition
        PASSWORD = 7  # Password field (not encrypted, but "hashed" on database)

        @staticmethod
        def from_int(value: int) -> "Config.FieldType":
            try:
                return Config.FieldType(value)
            except ValueError:
                return Config.FieldType.UNKNOWN

    class SectionType(enum.StrEnum):
        GLOBAL = "UDS"
        SECURITY = "Security"
        CUSTOM = "Custom"
        ADMIN = "Admin"
        MCP = "MCP"
        STATS = "Stats"  # Statistics-related thresholds (saturation forecasts)
        WYSE = "WYSE"  # Legacy
        ENTERPRISE = "Enterprise"  # For enterprise pourposes
        OTHER = "Other"
        MISSING = "Missing"

        @staticmethod
        def from_str(value: str) -> "Config.SectionType":
            if value in list(Config.SectionType.values()):
                return Config.SectionType(value)
            return Config.SectionType(Config.SectionType.MISSING)

        @staticmethod
        def values() -> collections.abc.Iterable["Config.SectionType"]:
            return Config.SectionType

    # Closed list shared by every section, so a setting about logs lands in "Logs and audit" wherever it lives.
    # The value is the stable key; the admin only receives the translated label.
    class GroupType(enum.StrEnum):
        GENERAL = "general"
        ACCESS = "access"
        SESSIONS = "sessions"
        HARDENING = "hardening"
        NETWORK = "network"
        USER_SERVICES = "user_services"
        PUBLICATIONS = "publications"
        TASKS = "tasks"
        LOGS = "logs"
        STATISTICS = "statistics"
        LIMITS = "limits"
        APPEARANCE = "appearance"
        PRIVACY = "privacy"

        def label(self) -> str:
            return gettext(_GROUP_LABELS[self])

    class Section:
        _section_name: "Config.SectionType"

        def __init__(self, section_name: "Config.SectionType") -> None:
            self._section_name = section_name

        def value(
            self,
            key: str,
            default: str | None = None,
            type: "Config.FieldType | None" = None,
            help: str = "",
            group: "Config.GroupType | None" = None,
        ) -> "Config.Value":
            type = type or Config.FieldType.UNKNOWN
            return Config.value(type=type, section=self, key=key, default=default, help=help, group=group)

        def name(self) -> str:
            return self._section_name

        def __str__(self) -> str:
            return self._section_name

    class Value:
        _section: "Config.Section"
        _type: int
        _key: str
        _default: str
        _help: str
        _data: str | None = None

        def __init__(
            self,
            type: "Config.FieldType",
            section: "Config.Section",
            key: str,
            default: str | None,
            help: str = "",
            group: "Config.GroupType | None" = None,
        ) -> None:
            self._type = type
            self._section = section
            self._key = key
            self._default = default or ""
            self._help = help
            if group is not None:
                Config._config_groups[f"{section.name()}.{key}"] = group

            logger.debug(self)

        def get(self, force: bool = False) -> str:
            if apps.ready and Config._is_migrating is False:
                if not GlobalConfig.is_initialized():
                    logger.debug("Initializing configuration & updating db values")
                    GlobalConfig.initialize()
            else:
                Config._for_recovering_later.append(self)
                return self._default

            try:
                if force or self._data is None:
                    # logger.debug('Accessing db config {0}.{1}'.format(self._section.name(), self._key))
                    readed = DBConfig.objects.get(section=self._section.name(), key=self._key)
                    self._data = readed.value

                    # Force update field type and help if needed
                    if self._type not in (-1, readed.field_type):
                        readed.field_type = self._type
                        readed.save(update_fields=["field_type"])
                    if self._help not in ("", readed.help):
                        readed.help = self._help
                        readed.save(update_fields=["help"])  # Append help field if not exists

                    self._type = readed.field_type
                    self._help = readed.help or self._help
            except DBConfig.DoesNotExist:
                # Not found, so we create it
                self.set(self._default)
                self._data = self._default
            except Exception as e:  # On migration, this could happen
                logger.info("Error accessing db config %s.%s: %s", self._section.name(), self._key, e)
                # logger.exception(e)
                self._data = self._default

            return self._data

        def set_params(self, params: typing.Any) -> None:
            Config._config_params[self._section.name() + self._key] = params

        def as_int(self, force: bool = False) -> int:
            try:
                return int(self.get(force))
            except Exception:
                logger.error(
                    "Value for %s.%s is invalid (integer expected)",
                    self._section,
                    self._key,
                )
                try:
                    return int(self._default)
                except Exception:
                    logger.error(
                        "Default value for %s.%s is also invalid (integer expected)",
                        self._section,
                        self._key,
                    )
                    return -1

        def as_bool(self, force: bool = False) -> bool:
            return self.get(force) != "0"

        def as_str(self, force: bool = False) -> str:
            return self.get(force)

        def key(self) -> str:
            return self._key

        def section(self) -> str:
            return self._section.name()

        def get_type(self) -> int:
            return self._type

        @property
        def is_password(self) -> bool:
            return self._type == Config.FieldType.PASSWORD

        def get_params(self) -> typing.Any:
            return Config._config_params.get(self._section.name() + self._key, None)

        def get_help(self) -> str:
            return gettext(self._help)

        def get_group(self) -> str:
            group = Config._config_groups.get(f"{self._section.name()}.{self._key}")
            return group.label() if group is not None else ""

        def set(self, value: str | bool | int) -> None:
            if GlobalConfig.is_initialized() is False or Config._is_migrating is True:
                Config._for_saving_later.append((self, value))
                return

            if isinstance(value, bool):
                value = ["0", "1"][value]
            else:
                value = str(value)

            if self._type == Config.FieldType.PASSWORD:
                value = CryptoManager.manager().hash(value)

            logger.debug("Saving config %s.%s as %s", self._section.name(), self._key, value)
            try:
                obj, _ = DBConfig.objects.get_or_create(section=self._section.name(), key=self._key)
                obj.value, obj.field_type, obj.help = (
                    value,
                    self._type,
                    self._help,
                )
                obj.save(update_fields=["value", "field_type", "help"])
            except Exception:
                if "migrate" in sys.argv:  # During migration, set could be saved as part of initialization...
                    return
                logger.exception("Exception")
                # Probably a migration issue, just ignore it
                logger.info(
                    "Could not save configuration key %s.%s",
                    self._section.name(),
                    self._key,
                )
            finally:
                self._data = value

        def __str__(self) -> str:
            return f"{self._section.name()}.{self._key}"

    @staticmethod
    def section(sectionType: SectionType) -> "Config.Section":
        return Config.Section(sectionType)

    @staticmethod
    def value(
        type: "Config.FieldType",
        section: Section,
        key: str,
        default: str | None = None,
        help: str = "",
        group: "Config.GroupType | None" = None,
    ) -> "Config.Value":
        return Config.Value(type=type, section=section, key=key, default=default, help=help, group=group)

    @staticmethod
    def enumerate(include_hidden: bool = False) -> collections.abc.Iterable["Config.Value"]:
        GlobalConfig.initialize()  # Ensures DB contains all values
        for cfg in DBConfig.objects.all().order_by("key"):
            # Skip sections with name starting with "__" (not to be editted on configuration)
            if cfg.section.startswith("__"):  # Hidden section:
                continue

            # Skip removed configuration values, even if they are in database
            logger.debug("Key: %s, val: %s", cfg.section, cfg.key)

            # Hidden field, not to be edited by admin interface
            if cfg.field_type == Config.FieldType.HIDDEN and include_hidden is False:
                continue

            logger.debug("%s.%s:%s,%s", cfg.section, cfg.key, cfg.value, cfg.field_type)
            val = Config.section(Config.SectionType.from_str(cfg.section)).value(
                cfg.key, type=Config.FieldType.from_int(cfg.field_type), help=cfg.help
            )
            # If an already missing section is found, we will skip it
            if val.section() != Config.SectionType.MISSING:
                yield val

    @staticmethod
    def update(
        section: "Config.SectionType", key: str, value: str, check_type: bool = False
    ) -> "None|Config.Value":
        # If cfg value does not exists, simply ignore request
        try:
            cfg: DBConfig = DBConfig.objects.get(section=section, key=key)
            if check_type and cfg.field_type in (
                Config.FieldType.READ,
                Config.FieldType.HIDDEN,
            ):
                return None  # Skip non writable elements

            if cfg.field_type == Config.FieldType.PASSWORD.value:
                value = CryptoManager.manager().hash(value)

            cfg.value = value
            cfg.save(update_fields=["value"])
            logger.debug("Updated value for %s.%s to %s", section, key, value)
            return Config.section(section).value(key, value, type=Config.FieldType.from_int(cfg.field_type))
        except Exception:
            return None

    @staticmethod
    def removed(section: "Config.SectionType", key: str) -> None:
        """
        Sets a key as removeds.
        For this, we will simply remove the key if it exists, and add it to the "REMOVED_CONFIG_ELEMENTS" list
        """
        # If not ready or migrating, we will do it later
        if not apps.ready or Config._is_migrating is False:
            Config._for_removal_later.append((section, key))
            return

        # Try to remove it, if not found, simply ignore
        try:
            DBConfig.objects.filter(section=section, key=key).delete()
            logger.debug("Removed value for %s.%s", section, key)
        except Exception:
            pass  # Ignore if any error...

    @staticmethod
    def get_config_values(
        include_passwords: bool = False,
        include_hidden: bool = False,
    ) -> dict[str, dict[str, dict[str, typing.Any]]]:
        """
        Returns a dictionary with all config values
        """
        res: dict[str, dict[str, typing.Any]] = {}
        for cfg in Config.enumerate(include_hidden=include_hidden):
            if cfg.get_type() == Config.FieldType.PASSWORD and include_passwords is False:
                continue

            # add section if it do not exists
            if cfg.section() not in res:
                res[cfg.section()] = {}
            res[cfg.section()][cfg.key()] = {
                # Password are now hashes, and cannot be reversed, so we do not show them
                "value": (
                    cfg.get()
                    if cfg.get_type() not in (Config.FieldType.PASSWORD, Config.FieldType.HIDDEN)
                    else "********"
                ),
                "type": cfg.get_type(),
                "params": cfg.get_params(),
                "help": cfg.get_help(),
                "group": cfg.get_group(),
            }
        logger.debug("Configuration: %s", res)
        return res


_GROUP_LABELS: typing.Final[dict[Config.GroupType, str]] = {
    Config.GroupType.GENERAL: _("General"),
    Config.GroupType.ACCESS: _("Login and access"),
    Config.GroupType.SESSIONS: _("Sessions"),
    Config.GroupType.HARDENING: _("Hardening"),
    Config.GroupType.NETWORK: _("Network and proxies"),
    Config.GroupType.USER_SERVICES: _("User services"),
    Config.GroupType.PUBLICATIONS: _("Publications and cache"),
    Config.GroupType.TASKS: _("Background tasks"),
    Config.GroupType.LOGS: _("Logs and audit"),
    Config.GroupType.STATISTICS: _("Statistics"),
    Config.GroupType.LIMITS: _("Limits and retention"),
    Config.GroupType.APPEARANCE: _("Appearance"),
    Config.GroupType.PRIVACY: _("Privacy"),
}


SESSION_COOKIE_SAMESITE_VALUES: typing.Final[tuple[str, ...]] = ("Lax", "Strict")
SESSION_COOKIE_SAMESITE_DEFAULT: typing.Final[str] = "Lax"


class GlobalConfig:
    """
    Simple helper to keep track of global configuration
    """

    SESSION_EXPIRE_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "sessionExpireTime",
        "24",
        type=Config.FieldType.NUMERIC,
        help=_("Session expire time in hours after publishing"),
        group=Config.GroupType.USER_SERVICES,
    )  # Max session duration (in use) after a new publishment has been made
    # Delay between cache checks. reducing this number will increase cache generation speed but also will load service providers
    CACHE_CHECK_DELAY: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "cacheCheckDelay",
        "19",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Delay between cache checks. Reducing this number will increase cache generation speed but also will load service providers"
        ),
        group=Config.GroupType.PUBLICATIONS,
    )
    # Delayed task number of threads PER SERVER, with higher number of threads, deplayed task will complete sooner, but it will give more load to overall system
    DELAYED_TASKS_THREADS: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "delayedTasksThreads",
        "4",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Delayed task number of threads PER SERVER, with higher number of threads, deployed task will complete sooner, but it will give more load to overall system"
        ),
        group=Config.GroupType.TASKS,
    )
    # Number of scheduler threads running PER SERVER, with higher number of threads, deplayed task will complete sooner, but it will give more load to overall system
    SCHEDULER_THREADS: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "schedulerThreads",
        "3",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Number of scheduler threads running PER SERVER, with higher number of threads, deployed task will complete sooner, but it will give more load to overall system"
        ),
        group=Config.GroupType.TASKS,
    )
    # Waiting time before removing "errored" and "removed" publications, cache, and user assigned machines. Time is in seconds
    CLEANUP_CHECK: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "cleanupCheck",
        "3607",
        type=Config.FieldType.NUMERIC,
        help=_(
            'Waiting time before removing "errored" and "removed" publications, cache, and user assigned machines. Time is in seconds'
        ),
        group=Config.GroupType.TASKS,
    )
    # Time to maintaing "info state" items before removing it, in seconds
    KEEP_INFO_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "keepInfoTime",
        "14401",
        type=Config.FieldType.NUMERIC,
        help=_('Time to maintaing "info state" items before removing it, in seconds'),
        group=Config.GroupType.TASKS,
    )  # Defaults to 2 days 172800?? better 4 hours xd
    # Number of services to initiate removal per run of CacheCleaner
    USER_SERVICE_CLEAN_NUMBER: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "userServiceCleanNumber",
        "24",
        type=Config.FieldType.NUMERIC,
        help=_("Number of services to initiate removal per run of service cleaner"),
        group=Config.GroupType.USER_SERVICES,
    )  # Defaults to 3 per wun
    # Removal Check time for cache, publications and deployed services
    REMOVAL_CHECK: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "removalCheck",
        "31",
        type=Config.FieldType.NUMERIC,
        help=_("Removal Check time for cache, publications and deployed services, in seconds"),
        group=Config.GroupType.USER_SERVICES,
    )  # Defaults to 30 seconds
    SUPER_USER_LOGIN: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "superUser",
        "root",
        type=Config.FieldType.TEXT,
        help=_("Superuser username"),
        group=Config.GroupType.ACCESS,
    )
    # Superuser password (do not need to be at database!!!)
    # No default password exists: on first boot (first access to this value on
    # a fresh database) a random, unrecoverable password is generated and
    # stored (hashed). Operators set their own with:
    #   manage.py config Security.rootPass=<new password>
    SUPER_USER_PASS: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "rootPass",
        secrets.token_hex(32),
        type=Config.FieldType.PASSWORD,
        help=_("Superuser password"),
        group=Config.GroupType.ACCESS,
    )
    SUPER_USER_ALLOW_WEBACCESS: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "allowRootWebAccess",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_(
            "Allow root user to access using web interface.\n Once configured one authenticator,\nit's recommended to disable this option"
        ),
        group=Config.GroupType.ACCESS,
    )
    # Enhaced security
    ENHANCED_SECURITY: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Enable Enhanced Security",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable enhanced security modules"),
        group=Config.GroupType.HARDENING,
    )
    SESSION_COOKIE_SAMESITE: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Session cookie SameSite",
        SESSION_COOKIE_SAMESITE_DEFAULT,
        type=Config.FieldType.TEXT,
        help=_(
            "SameSite policy of the session cookie: Lax or Strict. Lax is required for SSO "
            "logins (SAML, OAuth2, EntraID) to keep the session after the identity provider redirects back. "
            "Changes apply after restarting uds and udsweb on every server"
        ),
        group=Config.GroupType.HARDENING,
    )
    # Password complexity enforcement. Applies when an
    # administrator sets the password of a user that lives in the internal
    # database (i.e. not synchronized from an external source).
    ENFORCE_PASSWORD_COMPLEXITY: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Enforce passwords complexity",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("Enforce a minimum complexity policy when assigning passwords to internal database users"),
        group=Config.GroupType.ACCESS,
    )
    PASSWORD_MIN_LENGTH: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Password minimum length",
        str(consts.security.PASSWORD_MIN_LENGTH),
        type=Config.FieldType.NUMERIC,
        help=_("Minimum length of the password for internal database users"),
        group=Config.GroupType.ACCESS,
    )
    # Paranoid security
    ENFORCE_ZERO_TRUST: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Enforce Zero-Trust Mode",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_(
            "Enforced maximum security mode (Zero-Trust Mode). No password redirection will be allowed if this mode is set."
        ),
        group=Config.GroupType.HARDENING,
    )
    # MCP (Model Context Protocol) integration. All MCP related settings
    # live in their own "MCP" section (moved there from Security on 5.0).
    # Disabled by default: the endpoint must be explicitly enabled by the
    # administrator.
    MCP_ENABLED: Config.Value = Config.section(Config.SectionType.MCP).value(
        "MCP Enabled",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_(
            "Enable the MCP (Model Context Protocol) endpoint (/uds/rest/mcp) and its skill bundle download"
        ),
        group=Config.GroupType.GENERAL,
    )
    # Supervised mutability: the AI proposes changes, administrators approve
    # them from the administration interface. Off by default; the proposal
    # tools only appear in the catalog when enabled.
    MCP_MUTATIONS: Config.Value = Config.section(Config.SectionType.MCP).value(
        "MCP Mutations",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable the supervised mutability MCP tools (proposals awaiting administrator approval)"),
        group=Config.GroupType.GENERAL,
    )
    MCP_RATE_LIMIT: Config.Value = Config.section(Config.SectionType.MCP).value(
        "MCP Rate Limit",
        # High by design: the only identities that can reach the endpoint
        # are staff/admins (the MCP surface requires STAFF), and agent
        # sessions paginate through many tools. Notifications consume the
        # same budget, so it must be generous.
        "600",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Maximum MCP requests per user in any 60-second window. Further requests are rejected until older ones leave the window. 0 means unlimited"
        ),
        group=Config.GroupType.LIMITS,
    )
    # Caps of the supervised mutability proposal queue. The flows cap only
    # counts open flows (drafts being composed and pending ones awaiting
    # review; decided/executed ones do not consume budget).
    MCP_MAX_FLOWS_PER_USER: Config.Value = Config.section(Config.SectionType.MCP).value(
        "Max Pending Flows per User",
        str(consts.mcp.MAX_FLOWS_PER_USER),
        type=Config.FieldType.NUMERIC,
        help=_(
            "Maximum open proposal flows (draft or pending, not yet decided) a single user can have. Opening another is refused until one is decided or discarded"
        ),
        group=Config.GroupType.LIMITS,
    )
    MCP_MAX_ACTIONS_PER_FLOW: Config.Value = Config.section(Config.SectionType.MCP).value(
        "Max Actions per Flow",
        str(consts.mcp.MAX_ACTIONS_PER_FLOW),
        type=Config.FieldType.NUMERIC,
        help=_("Maximum actions inside a single proposal flow. Adding more to that flow is refused"),
        group=Config.GroupType.LIMITS,
    )
    # Days a decided (executed/rejected/cancelled) flow stays visible on the
    # approval surface before it moves to the archive. Expired flows move
    # immediately: there is no context to keep around.
    MCP_APPROVAL_RETENTION_DAYS: Config.Value = Config.section(Config.SectionType.MCP).value(
        "Approval Retention Days",
        str(consts.mcp.APPROVAL_RETENTION_DAYS),
        type=Config.FieldType.NUMERIC,
        help=_(
            "Days a decided flow remains visible on the approval surface before moving to the archive. 0 archives immediately"
        ),
        group=Config.GroupType.LIMITS,
    )
    # Days of decided-flow history a non-admin staff user sees on /flows/own
    # (housekeeping of the proposal surface). Administrators always see their
    # full own history. 0 means unlimited.
    MCP_OWN_HISTORY_DAYS: Config.Value = Config.section(Config.SectionType.MCP).value(
        "Own History Days",
        str(consts.mcp.OWN_HISTORY_DAYS),
        type=Config.FieldType.NUMERIC,
        help=_("Days of decided flows a staff (non-admin) user sees in its own history. 0 means unlimited"),
        group=Config.GroupType.LIMITS,
    )
    # Saturation thresholds for the managed server forecasts. "Load" is the
    # weighted composite of cpu/memory/users that the server group weights
    # define (the common admin logic of what "saturated" means), so it is the
    # primary metric; the per-counter ones are secondary. Percentages (0-100).
    STATS_SATURATION_LOAD: Config.Value = Config.section(Config.SectionType.STATS).value(
        "Saturation Load Percent",
        str(consts.forecasts.SATURATION_LOAD_DEFAULT),
        type=Config.FieldType.NUMERIC,
        help=_("Weighted cpu/memory/users load (0-100) at which a managed server is considered saturated"),
        group=Config.GroupType.STATISTICS,
    )
    STATS_SATURATION_DISK: Config.Value = Config.section(Config.SectionType.STATS).value(
        "Saturation Disk Percent",
        str(consts.forecasts.SATURATION_DISK_DEFAULT),
        type=Config.FieldType.NUMERIC,
        help=_("Disk usage (0-100) at which a managed server is considered saturated"),
        group=Config.GroupType.STATISTICS,
    )
    # 0 falls back to the server group's "max expected users" weight
    STATS_SATURATION_USERS: Config.Value = Config.section(Config.SectionType.STATS).value(
        "Saturation Max Users",
        str(consts.forecasts.SATURATION_USERS_DEFAULT),
        type=Config.FieldType.NUMERIC,
        help=_(
            "Current users at which a managed server is considered saturated. 0 uses the group max expected users"
        ),
        group=Config.GroupType.STATISTICS,
    )
    # 0 disables the connections projection entirely
    STATS_SATURATION_CONNECTIONS: Config.Value = Config.section(Config.SectionType.STATS).value(
        "Saturation Max Connections",
        str(consts.forecasts.SATURATION_CONNECTIONS_DEFAULT),
        type=Config.FieldType.NUMERIC,
        help=_("Connections at which a managed server is considered saturated. 0 disables this metric"),
        group=Config.GroupType.STATISTICS,
    )
    # Time an admi session can be idle before being "logged out"
    # ADMIN_IDLE_TIME: Config.Value = Config.section(Config.SectionType.SECURITY).value('adminIdleTime', '14400', type=Config.FieldType.NUMERIC_FIELD)  # Defaults to 4 hous
    # Time betwen checks of unused services by os managers
    # Unused services will be invoked for every machine assigned but not in use AND that has been assigned at least this time
    # (only if os manager asks for this characteristic)
    CHECK_UNUSED_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "checkUnusedTime",
        "631",
        type=Config.FieldType.NUMERIC,
        help=_("How long should the user service be unused before os manager considers it for removal"),
        group=Config.GroupType.USER_SERVICES,
    )  # Defaults to 10 minutes

    # Default CSS Used: REMOVED! (keep the for for naw, for reference, but will be cleaned on future...)
    # CSS: Config.Value = Config.section(Config.SectionType.GLOBAL).value('css', settings.STATIC_URL + 'css/uds.css', type=Config.FieldType.TEXT_FIELD)
    # Max logins before blocking an account
    MAX_LOGIN_TRIES: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "maxLoginTries",
        "5",
        type=Config.FieldType.NUMERIC,
        help=_("Max logins before blocking an account for a while"),
        group=Config.GroupType.ACCESS,
    )
    # Block time in second for an user that makes too many mistakes, 5 minutes default
    LOGIN_BLOCK: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "loginBlockTime",
        "300",
        type=Config.FieldType.NUMERIC,
        help=_("Block time in second for an user that has too many login failures"),
        group=Config.GroupType.ACCESS,
    )
    LOGIN_BLOCK_IP: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Block ip on login failure",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Block ip on login failure"),
        group=Config.GroupType.ACCESS,
    )
    # Do autorun of service if just one service.
    # 0 = No autorun, 1 = Autorun at login
    # In a future, maybe necessary another value "2" that means that autorun always
    AUTORUN_SERVICE: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "autorunService",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Do autorun of service if just one service"),
        group=Config.GroupType.USER_SERVICES,
    )
    REDIRECT_TO_TAG_ON_LOGOUT: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Redirect to tag on logout",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Redirects login page to the tag used when logged in if active."),
        group=Config.GroupType.ACCESS,
    )

    # Max time needed to get a service "fully functional" before it's considered "failed" and removed
    # The time is in seconds
    MAX_INITIALIZING_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxInitTime",
        "3601",
        type=Config.FieldType.NUMERIC,
        help=_(
            'Max time needed to get a service "fully functional" before it\'s considered "failed" and removed'
        ),
        group=Config.GroupType.USER_SERVICES,
    )
    MAX_REMOVAL_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxRemovalTime",
        "14400",
        type=Config.FieldType.NUMERIC,
        help=_('Max time needed to get a service "fully removed" before it\'s considered "failed" and purged'),
        group=Config.GroupType.USER_SERVICES,
    )
    # Max time an element may remain in the deferred deletion queues (to_stop,
    # stopping, to_delete, deleting) before the self-assessment check flags it
    # as stuck. Time is in seconds.
    MAX_DEFERRED_DELETION_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxDeferredDeletionTime",
        "86400",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Max time (seconds) an element may remain in deferred deletion queues before being flagged as stuck"
        ),
        group=Config.GroupType.USER_SERVICES,
    )
    # Max time a service pool publication may remain in a transitional state
    # (preparing, removing, canceling) before the self-assessment check flags
    # it as stuck. Time is in seconds.
    MAX_PUBLICATION_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxPublicationTime",
        "14400",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Max time (seconds) a publication may remain in a transitional state (preparing, removing, canceling)"
            " before being flagged as stuck"
        ),
        group=Config.GroupType.PUBLICATIONS,
    )
    # Max offset (seconds) between a cluster node local clock and the database
    # clock before the self-assessment check flags the node. Scheduling always
    # uses the database clock; this is an operational warning about nodes whose
    # local clock (used for row stamps, tokens, logs...) has drifted.
    MAX_CLOCK_DRIFT: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxClockDrift",
        "60",
        type=Config.FieldType.NUMERIC,
        help=_("Max offset (seconds) between a node local clock and the database clock before being flagged"),
        group=Config.GroupType.TASKS,
    )
    # Max spread (seconds) between raw database clock samples taken through
    # consecutive connections. With a load balanced SQL cluster, a big spread
    # means the database nodes themselves are not time synchronized.
    MAX_DB_CLOCK_SPREAD: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxDbClockSpread",
        "5",
        type=Config.FieldType.NUMERIC,
        help=_("Max spread (seconds) between database clock samples before flagging the database cluster"),
        group=Config.GroupType.TASKS,
    )
    # Maximum logs per every log-capable administration element
    INDIVIDIAL_LOG_MAX_ELEMENTS: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "maxLogPerElement",
        "100",
        type=Config.FieldType.NUMERIC,
        help=_("Maximum logs per every log-capable administration element"),
        group=Config.GroupType.LOGS,
    )
    # Maximum logs per every log-capable administration element
    GENERAL_LOG_MAX_ELEMENTS: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Max entries for general UDS logs",
        "32000",
        type=Config.FieldType.NUMERIC,
        help=_("Maximum logs entries for general UDS logs (0 = unlimited, use with care)"),
        group=Config.GroupType.LOGS,
    )

    # Time to restrain a user service in case it gives some errors at some point
    RESTRAINT_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "restrainTime",
        "600",
        type=Config.FieldType.NUMERIC,
        help=_("Time to restrain a user service in case it gives some errors at some point"),
        group=Config.GroupType.TASKS,
    )
    # Number of errors that must occurr in RESTRAIN_TIME to restrain an user service
    RESTRAINT_COUNT: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "restrainCount",
        "3",
        type=Config.FieldType.NUMERIC,
        help=_('Number of errors that must occurr in "restrainTime" to restrain an user service'),
        group=Config.GroupType.TASKS,
    )

    # Statistics duration, in days
    STATS_DURATION: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "statsDuration",
        "365",
        type=Config.FieldType.NUMERIC,
        help=_("Statistics duration, in days"),
        group=Config.GroupType.STATISTICS,
    )
    # Statisctis accumulation frequency, in seconds
    STATS_ACCUM_FREQUENCY: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "statsAccumFrequency",
        "3600",
        type=Config.FieldType.NUMERIC,
        help=_("Frequency of stats collection in seconds. Default is 1 hours (3600 seconds)"),
        group=Config.GroupType.STATISTICS,
    )
    # Statisctis accumulation chunk size, in days
    STATS_ACCUM_MAX_CHUNK_TIME = Config.section(Config.SectionType.GLOBAL).value(
        "statsAccumMaxChunkTime",
        "7",
        type=Config.FieldType.NUMERIC,
        help=_("Maximum number of time to accumulate on one run. Default is 7 (1 week)"),
        group=Config.GroupType.STATISTICS,
    )

    # If disallow login showing authenticatiors
    DISALLOW_GLOBAL_LOGIN: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "disallowGlobalLogin",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("If disallow login showing authenticatiors"),
        group=Config.GroupType.ACCESS,
    )

    # Allos preferences access to users
    NOTIFY_REMOVAL_BY_PUB: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Notify on new publication",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Notify user of existence of a new version of a service on new publication"),
        group=Config.GroupType.PUBLICATIONS,
    )

    # Webhook notifications dispatcher job frequency (seconds)
    WEBHOOK_DISPATCH_FREQUENCY: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Webhook dispatch frequency",
        "5",
        type=Config.FieldType.NUMERIC,
        help=_("Frequency (in seconds) at which queued webhook notifications are dispatched"),
        group=Config.GroupType.TASKS,
    )

    # Allowed "trusted sources" for request
    TRUSTED_SOURCES: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Trusted Hosts",
        "*",
        type=Config.FieldType.TEXT,
        help=_('Networks or hosts considered "trusted" for UDS (Tunnels, etc...)'),
        group=Config.GroupType.NETWORK,
    )

    ALLOWED_IP_FORWARDERS: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Allowed IP Forwarders",
        "*",
        type=Config.FieldType.TEXT,
        help=_("IPs or networks allowed to forward requests (like proxies)"),
        group=Config.GroupType.NETWORK,
    )

    # Allow clients to notify their own ip (if set), or use always the request extracted IP
    HONOR_CLIENT_IP_NOTIFY: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "honorClientNotifyIP",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Allow clients to notify their own ip (if set), or use always the request extracted IP"),
        group=Config.GroupType.NETWORK,
    )

    # If there is a proxy in front of us
    BEHIND_PROXY: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Behind a proxy",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("If there is a proxy in front of us (i.e. HAProxy, or any NLB)"),
        group=Config.GroupType.NETWORK,
    )

    # If we use new logout mechanics
    EXCLUSIVE_LOGOUT: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Exclusive Logout",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_(
            'If we use new logout mechanics for osmanagers, where only when the logged in users reaches 0, it is considered "logged out"'
        ),
        group=Config.GroupType.SESSIONS,
    )

    # Enable/Disable Actor attack detection ip blocking
    BLOCK_ACTOR_FAILURES: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Block actor failures",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable/Disable Actor attack detection ip blocking"),
        group=Config.GroupType.ACCESS,
    )

    # Max session length configuration values
    SESSION_DURATION_ADMIN: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Session timeout for Admin",
        "14400",
        type=Config.FieldType.NUMERIC,
        help=_("Max session length for Admin"),
        group=Config.GroupType.SESSIONS,
    )
    SESSION_DURATION_USER: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Session timeout for User",
        "14400",
        type=Config.FieldType.NUMERIC,
        help=_("Max session length for User"),
        group=Config.GroupType.SESSIONS,
    )
    MAX_CONCURRENT_WEB_SESSIONS: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Max concurrent web sessions",
        "3",
        type=Config.FieldType.NUMERIC,
        help=_(
            "Number of simultaneous web (browser) sessions kept active per user. Older sessions are expelled "
            "on new logins beyond this number. 1 means 'one session per user'. Does not affect API tokens or "
            "REST logins (auth/login), which always run concurrently"
        ),
        group=Config.GroupType.SESSIONS,
    )

    RELOAD_TIME: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Page reload Time",
        "300",
        type=Config.FieldType.NUMERIC,
        help=_("Page reload Time (legacy)"),
        group=Config.GroupType.APPEARANCE,
    )

    # Custom message for error when limiting by calendar
    LIMITED_BY_CALENDAR_TEXT: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Calendar access denied text",
        "",
        type=Config.FieldType.TEXT,
        help=_("Custom message for error when limiting by calendar"),
        group=Config.GroupType.APPEARANCE,
    )  # Defaults to Nothing

    # If convert username to lowercase
    LOWERCASE_USERNAME: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Convert username to lowercase",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("If convert username to lowercase on logins"),
        group=Config.GroupType.ACCESS,
    )

    # Global UDS ID (common for all servers on the same cluster)
    UDS_ID: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "UDS ID",
        CryptoManager.manager().uuid(),
        type=Config.FieldType.READ,
        help=_("Global UDS ID (common for all servers on the same cluster)"),
        group=Config.GroupType.GENERAL,
    )

    # Site display name & copyright info
    SITE_NAME: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Site name",
        "UDS",
        type=Config.FieldType.TEXT,
        help=_("Site display name"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_COPYRIGHT: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Site copyright info",
        "© Virtual Cable S.L.",
        type=Config.FieldType.TEXT,
        help=_("Site copyright info"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_COPYRIGHT_LINK: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Site copyright link",
        "https://www.udsenterprise.com",
        type=Config.FieldType.TEXT,
        help=_("Site copyright link"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_LOGO_NAME: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Logo name",
        "UDS",
        type=Config.FieldType.TEXT,
        help=_("Top navbar logo name"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_CSS: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "CSS",
        "",
        type=Config.FieldType.LONGTEXT,
        help=_("Custom CSS styles applied to the user accesible site"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_INFO: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Site information",
        "",
        type=Config.FieldType.LONGTEXT,
        help=_("Site information"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_FILTER_ONTOP: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Show Filter on Top",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Show Filter box for user services on Top or bottom of the page"),
        group=Config.GroupType.APPEARANCE,
    )
    SITE_FILTER_MIN: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Min. Services to show filter",
        "8",
        type=Config.FieldType.NUMERIC,
        help=_("Minimal User Services needed to show filter"),
        group=Config.GroupType.APPEARANCE,
    )
    EXPERIMENTAL_FEATURES: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Experimental Features",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable experimental features. USE WITH CAUTION!!"),
        group=Config.GroupType.GENERAL,
    )

    # Admin config variables
    ADMIN_IDLE_TIMEOUT: Config.Value = Config.section(Config.SectionType.ADMIN).value(
        "Idle time before auto reload",
        "0",
        type=Config.FieldType.NUMERIC,
        help=_("Time in seconds of inactivity before auto reloading admin pages"),
        group=Config.GroupType.APPEARANCE,
    )
    ADMIN_AUTO_RELOAD_INTERVAL: Config.Value = Config.section(Config.SectionType.ADMIN).value(
        "Auto reload interval",
        "0",
        type=Config.FieldType.NUMERIC,
        help=_("Time in seconds between auto reloads of admin pages"),
        group=Config.GroupType.APPEARANCE,
    )
    ADMIN_PAGESIZE: Config.Value = Config.section(Config.SectionType.ADMIN).value(
        "List page size",
        "10",
        type=Config.FieldType.NUMERIC,
        help=_("Number of items per page in admin tables"),
        group=Config.GroupType.APPEARANCE,
    )
    ADMIN_TRUSTED_SOURCES: Config.Value = Config.section(Config.SectionType.ADMIN).value(
        "Trusted Hosts for Admin",
        "*",
        type=Config.FieldType.TEXT,
        help=_("List of trusted hosts/networks allowed to access the admin interface"),
        group=Config.GroupType.NETWORK,
    )
    ADMIN_ENABLE_USERSERVICES_VNC: Config.Value = Config.section(Config.SectionType.ADMIN).value(
        "Enable VNC for user services",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable VNC menu for user services"),
        group=Config.GroupType.GENERAL,
    )
    NOTIFY_CALLBACK_URL: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "notifyCallbackURL", "", type=Config.FieldType.HIDDEN, help=""
    )

    # Cookies consent
    COOKIES_CONSENT_TEXT: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Cookies consent text",
        "",
        type=Config.FieldType.LONGTEXT,
        help=_("Cookies consent text. If empty, a default multi language text will be used"),
        group=Config.GroupType.PRIVACY,
    )
    COOKIES_CONSENT_ENABLED: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Cookies consent enabled",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable cookies consent"),
        group=Config.GroupType.PRIVACY,
    )
    COOKIES_CONSENT_MORE_URL: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Cookies consent more info url",
        "",
        type=Config.FieldType.TEXT,
        help=_("URL for more info about cookies"),
        group=Config.GroupType.PRIVACY,
    )
    COOKIES_CONSENT_LEAVE_URL: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Cookies consent leave url",
        "",
        type=Config.FieldType.TEXT,
        help=_("URL to leave cookies consent"),
        group=Config.GroupType.PRIVACY,
    )
    ENABLE_FAVORITE_SERVICES: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Enable favorite services",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable or disable add favorite services feature"),
        group=Config.GroupType.APPEARANCE,
    )
    ENABLE_FAVORITE_TRANSPORTS: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Enable favorite transports",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable or disable choosing a favorite transport per service"),
        group=Config.GroupType.APPEARANCE,
    )
    ALLOW_ANIMATED_BACKGROUNDS: Config.Value = Config.section(Config.SectionType.CUSTOM).value(
        "Animated backgrounds",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("Allow animated backgrounds"),
        group=Config.GroupType.APPEARANCE,
    )
    ALLOW_BIOMETRIC_AUTH: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Allow biometric authentication",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Allow biometric authentication"),
        group=Config.GroupType.ACCESS,
    )
    BIOMETRIC_AUTO_LAUNCH: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Launch biometric login automatically",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_(
            "If enabled, the biometric login starts by itself when the login page opens. "
            "If disabled, the user must press the biometric login button"
        ),
        group=Config.GroupType.ACCESS,
    )

    # Immutable audit log configs
    TSA_PROVIDER_URL: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "TSA Provider URL",
        "https://freetsa.org/tsr",
        type=Config.FieldType.TEXT,
        help=_("TSA Provider URL for timestamping signatures"),
        group=Config.GroupType.LOGS,
    )
    TSA_PROVIDER_TIMEOUT: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "TSA Provider Timeout",
        "10",
        type=Config.FieldType.NUMERIC,
        help=_("TSA Provider Timeout in seconds"),
        group=Config.GroupType.LOGS,
    )
    TSA_PROVIDER_VERIFY_SSL: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "TSA Provider SSL Verify",
        "1",
        type=Config.FieldType.BOOLEAN,
        help=_("TSA Provider SSL Verify"),
        group=Config.GroupType.LOGS,
    )
    IMMUTABLE_LOG_ENABLED: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Enable immutable log",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable immutable audit log for critical data (admin events, logins, etc.)"),
        group=Config.GroupType.LOGS,
    )
    IMMUTABLE_LOG_REANCHOR: Config.Value = Config.section(Config.SectionType.SECURITY).value(
        "Immutable log reanchor interval",
        "14400",
        type=Config.FieldType.NUMERIC,
        help=_("Minimum interval in seconds between re-anchor points (min 120, 0 = disabled)"),
        group=Config.GroupType.LOGS,
    )
    ALT_LOCKED_PUBLISH_METHOD: Config.Value = Config.section(Config.SectionType.GLOBAL).value(
        "Alternate locked publish method",
        "0",
        type=Config.FieldType.BOOLEAN,
        help=_("Enable alternate publish method for LOCKED service pools."),
        group=Config.GroupType.PUBLICATIONS,
    )

    @staticmethod
    def is_initialized() -> bool:
        return Config._initialization_finished

    @staticmethod
    def initialize() -> None:
        if Config._initialization_finished is False:
            Config._initialization_finished = True
            try:
                # Tries to initialize database data for global config so it is stored asap and get cached for use
                for v in GlobalConfig.__dict__.values():
                    if isinstance(v, Config.Value):
                        v.get()
                        logger.debug("Initialized global config value %s=%s", v.key(), v.get())

                for c in Config._for_recovering_later:
                    logger.debug("Get later: %s", c)
                    c.get()

                Config._for_recovering_later[:] = []

                for c, v in Config._for_saving_later:
                    logger.debug("Saving delayed value: %s", c)
                    c.set(v)
                Config._for_saving_later[:] = []

                # Remove delayed values
                for section, key in Config._for_removal_later:
                    # Remove from database
                    DBConfig.objects.filter(section=section, key=key).delete()

                Config._for_removal_later[:] = []

                # Process some global config parameters
                # GlobalConfig.UDS_THEME.setParams(['html5', 'semantic'])

            except Exception:
                logger.debug("Config table do not exists!!!, maybe we are installing? :-)")


# Signals for avoid saving config values on migrations
def _pre_migrate(sender: typing.Any, **kwargs: typing.Any) -> None:
    # logger.info('Migrating database, AVOID saving config values')
    Config._is_migrating = True


def _post_migrate(sender: typing.Any, **kwargs: typing.Any) -> None:
    # logger.info('Migration DONE, ALLOWING saving config values')
    Config._is_migrating = False


signals.pre_migrate.connect(_pre_migrate)
signals.post_migrate.connect(_post_migrate)


# Removed fields, to ensure they are removed from database
# Will be here for at least one major version, so we can remove them from database for sure
Config.removed(Config.SectionType.CUSTOM, "Logout URL")  # Removed on 4.0
Config.removed(Config.SectionType.SECURITY, "Max Audit Logs duration")  # Removed on 4.0
Config.removed(Config.SectionType.GLOBAL, "checkUnusedDelay")  # Removed on 4.0
Config.removed(Config.SectionType.GLOBAL, "redirectToHttps")  # Removed on 4.0
# Moved from Security to the MCP section on 5.0 (old keys cleaned up)
Config.removed(Config.SectionType.SECURITY, "MCP Enabled")
Config.removed(Config.SectionType.SECURITY, "MCP Mutations")
Config.removed(Config.SectionType.SECURITY, "MCP Rate Limit")

# Old saml related data
Config.removed(Config.SectionType.OTHER, "Global logout on exit")  # Removed on 4.0
