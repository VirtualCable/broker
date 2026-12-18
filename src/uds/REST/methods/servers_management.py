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

import codecs
import collections.abc
import csv
import dataclasses
import datetime
import io
import logging
import pickle  # nosec: pickle is used to cache data, not to load it
import pickletools
import typing

from django.db import transaction
from django.db.models import Model
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from uds import models
from uds.core import consts
from uds.core import exceptions
from uds.core import types
from uds.core.exceptions.rest import NotFound
from uds.core.exceptions.rest import RequestError
from uds.core.types.rest import TableInfo
from uds.core.util import ensure
from uds.core.util import net
from uds.core.util import permissions
from uds.core.util import ui as ui_utils
from uds.core.util.cache import Cache
from uds.core.util.model import process_uuid
from uds.core.util.model import sql_now
from uds.core.util.stats import counters
from uds.core.util.stats import saturation
from uds.REST.model import DetailHandler
from uds.REST.model import ModelHandler

if typing.TYPE_CHECKING:
    from uds.core import services

logger = logging.getLogger(__name__)

MB: typing.Final[int] = 1024 * 1024

SINCE: typing.Final[int] = 14  # Days to go back for server stats charts
USE_MAX: typing.Final[bool] = True
CACHE_TIME: typing.Final[int] = 60 * 60  # 1 hour

SERVER_COUNTERS: typing.Final[dict[str, types.stats.CounterType]] = {
    "cpu": types.stats.CounterType.CPU,
    "memory": types.stats.CounterType.MEMORY,
    "users": types.stats.CounterType.USERS,
    "connections": types.stats.CounterType.CONNECTIONS,
    "disk": types.stats.CounterType.DISK,
}

# Counters the saturation forecast can restrict itself to (the composite load
# plus the raw metrics with a threshold; cpu/memory have no threshold of their
# own, they only enter through the load)
FORECAST_COUNTERS: typing.Final[dict[str, types.stats.CounterType]] = {
    "load": types.stats.CounterType.LOAD,
    "disk": types.stats.CounterType.DISK,
    "users": types.stats.CounterType.USERS,
    "connections": types.stats.CounterType.CONNECTIONS,
}


def _forecast_hours(params: dict[str, typing.Any]) -> int:
    hours = int(params.get("hours", consts.forecasts.SATURATION_FORECAST_HOURS_DEFAULT))
    return max(1, min(hours, consts.forecasts.SATURATION_FORECAST_HOURS_MAX))


def _saturation_metric_row(metric: saturation.MetricSaturation) -> dict[str, typing.Any]:
    """JSON row of one metric of a server saturation view."""
    return {
        "counter": metric.counter.name.lower(),
        "status": str(metric.status),
        "current_p90": metric.current_p90,
        "current_max": metric.current_max,
        "threshold": metric.threshold,
        "days_to_saturation": metric.days_to_saturation,
        "saturation_date": int(metric.saturation_date.timestamp()) if metric.saturation_date else None,
        "projected": metric.projected,
        "confidence": metric.confidence,
        "weeks_of_history": metric.weeks_of_history,
        "growth": (
            {
                "slope_per_day": metric.growth.slope_per_day,
                "intercept": metric.growth.intercept,
                "r2": metric.growth.r2,
                "method": metric.growth.method,
                "days": metric.growth.days,
            }
            if metric.growth
            else None
        ),
    }


def _server_saturation_row(view: saturation.ServerSaturation) -> dict[str, typing.Any]:
    """JSON row of a full server saturation view."""
    return {
        "id": view.server_uuid,
        "label": view.label,
        "group": view.group_name,
        "status": str(view.status),
        "has_data": view.has_data,
        "saturating_in_days": view.saturating_in_days(),
        "thresholds": {
            "load": view.thresholds.load,
            "disk": view.thresholds.disk,
            "users": view.thresholds.users,
            "connections": view.thresholds.connections,
        },
        "weights": view.weights.as_dict() if view.weights else None,
        "metrics": [_saturation_metric_row(m) for m in view.metrics],
        "forecast": {
            counter.name.lower(): [
                {"stamp": int(p.when.timestamp()), "value": p.value, "saturated": p.saturated} for p in points
            ]
            for counter, points in view.forecast.items()
        },
    }


cache = Cache("ServersStatsDispatcher")


@dataclasses.dataclass
class TokenItem(types.rest.BaseRestItem):
    id: str
    name: str
    stamp: datetime.datetime
    username: str
    ip: str
    hostname: str
    listen_port: int
    mac: str
    token: str
    type: str
    os: str


# REST API for Server Tokens management (for admin interface)
class ServersTokens(ModelHandler[TokenItem]):
    # servers/groups/[id]/servers
    MODEL = models.Server
    EXCLUDE: typing.ClassVar[dict[str, typing.Any] | None] = {
        "type__in": [
            types.servers.ServerType.ACTOR,
            types.servers.ServerType.UNMANAGED,
        ]
    }
    PATH = "servers"
    NAME = "tokens"

    TABLE = (
        ui_utils.TableBuilder(_("Registered Servers"))
        .text_column(name="hostname", title=_("Hostname"), visible=True)
        .text_column(name="ip", title=_("IP"), visible=True)
        .text_column(name="mac", title=_("MAC"), visible=True)
        .text_column(name="type", title=_("Type"), visible=False)
        .text_column(name="os", title=_("OS"), visible=True)
        .text_column(name="username", title=_("Issued by"), visible=True)
        .datetime_column(name="stamp", title=_("Date"), visible=True)
        .with_field_mappings(username="register_username", os="os_type")
        .with_filter_fields("hostname", "ip", "mac", "register_username", "os_type")
        .build()
    )

    @typing.override
    def get_item(self, item: "Model") -> TokenItem:
        item = typing.cast("models.Server", item)  # We will receive for sure
        return TokenItem(
            id=item.uuid,
            name=str(_("Token isued by {} from {}")).format(item.register_username, item.ip),
            stamp=item.stamp,
            username=item.register_username,
            ip=item.ip,
            hostname=item.hostname,
            listen_port=item.listen_port,
            mac=item.mac,
            token=item.properties.get("token_hint", "REDACTED"),
            type=types.servers.ServerType(item.type).as_str(),
            os=item.os_type,
        )

    @typing.override
    def delete(self) -> str:
        """
        Processes a DELETE request
        """
        if len(self._args) != 1:
            raise RequestError("Delete need one and only one argument")

        self.check_access(
            self.MODEL(), types.permissions.PermissionType.ALL, root=True
        )  # Must have write permissions to delete

        try:
            self.MODEL.objects.get(uuid=process_uuid(self._args[0])).delete()
        except self.MODEL.DoesNotExist:
            raise NotFound("Element do not exists") from None

        return consts.OK


@dataclasses.dataclass
class ServerItem(types.rest.BaseRestItem):
    id: str
    hostname: str
    ip: str
    listen_port: int
    mac: str
    maintenance_mode: bool
    register_username: str
    stamp: datetime.datetime


# REST API For servers (except tunnel servers nor actors)
class ServersServers(DetailHandler[ServerItem]):
    CUSTOM_METHODS: typing.ClassVar[list[types.rest.ModelCustomMethod]] = [
        types.rest.ModelCustomMethod(
            "maintenance",
            method=types.rest.CustomMethodMethod.POST,
            description="Toggle maintenance mode for a server (enable if disabled, disable if enabled)",
        ),
        types.rest.ModelCustomMethod(
            "importcsv",
            method=types.rest.CustomMethodMethod.POST,
            description="Import server configuration from CSV data",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "data": types.rest.api.SchemaProperty(
                        type="string", description="CSV content with server entries"
                    ),
                    "has_header": types.rest.api.SchemaProperty(
                        type="boolean", description="Whether the CSV has a header row"
                    ),
                    "separator": types.rest.api.SchemaProperty(
                        type="string", description="CSV field separator character (default comma)"
                    ),
                },
            ),
        ),
        types.rest.ModelCustomMethod(
            "stats",
            method=types.rest.CustomMethodMethod.GET,
            description="Retrieve accumulated resource usage time-series for a server (cpu, memory, users, connections, disk) for charts",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "counter": types.rest.api.SchemaProperty(
                        type="string",
                        description="Counter to retrieve (all, cpu, memory, users, connections, disk). Default: all",
                    ),
                    "interval": types.rest.api.SchemaProperty(
                        type="string", description="Accumulation interval (hour or day). Default: hour"
                    ),
                    "since": types.rest.api.SchemaProperty(
                        type="integer", description="Number of days to go back. Default: 14"
                    ),
                },
            ),
            required_permission=types.permissions.PermissionType.READ,
        ),
        types.rest.ModelCustomMethod(
            "forecast",
            method=types.rest.CustomMethodMethod.GET,
            description="Saturation forecast of a managed server: per-metric trend, days until the configured thresholds are crossed and hourly forecast points",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "hours": types.rest.api.SchemaProperty(
                        type="integer",
                        description="Hours of hourly forecast points to return, from 1 to 168 (a week). Default: 72",
                    ),
                    "metric": types.rest.api.SchemaProperty(
                        type="string",
                        description="Restrict the forecast to one metric (load, disk, users, connections). Default: all enabled metrics",
                    ),
                },
            ),
            required_permission=types.permissions.PermissionType.READ,
        ),
    ]

    # Rest api related information to complete the auto-generated API
    REST_API_INFO = types.rest.api.RestApiInfo(
        typed=types.rest.api.RestApiInfoGuiType.SINGLE_TYPE,
    )

    def as_server_item(self, item: "models.Server") -> ServerItem:
        return ServerItem(
            id=item.uuid,
            hostname=item.hostname,
            ip=item.ip,
            listen_port=item.listen_port,
            mac=item.mac if item.mac != consts.NULL_MAC else "",
            maintenance_mode=item.maintenance_mode,
            register_username=item.register_username,
            stamp=item.stamp,
        )

    @typing.override
    def get_item_position(self, parent: "Model", item_uuid: str) -> int:
        parent = typing.cast("models.ServerGroup", parent)  # We will receive for sure
        return self.calc_item_position(item_uuid, parent.servers.all())

    @typing.override
    def get_items(self, parent: "Model") -> types.rest.ItemsResult[ServerItem]:
        parent = typing.cast("models.ServerGroup", parent)  # We will receive for sure
        return [self.as_server_item(i) for i in self.filter_odata_queryset(parent.servers.all())]

    @typing.override
    def get_item(self, parent: "Model", item: str) -> ServerItem:
        parent = typing.cast("models.ServerGroup", parent)  # We will receive for sure
        return self.as_server_item(parent.servers.get(uuid=process_uuid(item)))

    @typing.override
    def get_table(self, parent: "Model") -> TableInfo:
        parent = ensure.is_instance(parent, models.ServerGroup)
        table_info = (
            ui_utils.TableBuilder(_("Servers of {0}").format(parent.name))
            .text_column(name="hostname", title=_("Hostname"))
            .text_column(name="ip", title=_("Ip"))
            .text_column(name="mac", title=_("Mac"))
        )
        if parent.is_managed():
            table_info.text_column(name="listen_port", title=_("Port"))

        return (
            table_info.dict_column(
                name="maintenance_mode",
                title=_("State"),
                dct={True: _("Maintenance"), False: _("Normal")},
            )
            .row_style(prefix="row-maintenance-", field="maintenance_mode")
            .with_filter_fields("hostname", "ip", "mac", "listen_port", "maintenance_mode")
            .build()
        )

    @typing.override
    def get_gui(self, parent: "Model", for_type: str) -> list[types.ui.GuiElement]:
        parent = ensure.is_instance(parent, models.ServerGroup)
        kind, subkind = parent.server_type, parent.subtype
        title = _("of type") + f" {subkind.upper()} {kind.name.capitalize()}"
        gui_builder = ui_utils.GuiBuilder(order=100)
        if kind == types.servers.ServerType.UNMANAGED:
            return (
                gui_builder.add_text(
                    name="hostname",
                    label=gettext("Hostname"),
                    tooltip=gettext("Hostname of the server. It must be resolvable by UDS"),
                    default="",
                )
                .add_text(
                    name="ip",
                    label=gettext("IP"),
                )
                .add_text(
                    name="mac",
                    label=gettext("Server MAC"),
                    tooltip=gettext("Optional MAC address of the server"),
                    default="",
                )
                .add_info(
                    name="title",
                    default=title,
                )
                .build()
            )

        return (
            gui_builder.add_choice(
                name="server",
                label=gettext("Server"),
                tooltip=gettext("Server to include on group"),
                choices=[
                    types.ui.ChoiceItem(item.uuid, item.hostname)
                    for item in models.Server.objects.filter(type=parent.type, subtype=parent.subtype)
                    if item.groups.count() == 0
                ],
            )
            .add_info(name="title", default=title)
            .build()
        )

    @typing.override
    def save_item(self, parent: "Model", item: str | None) -> typing.Any:
        # Membership and answer-read share one transaction, so a failure on
        # the serialized answer rolls the whole write back (as Users does)
        with transaction.atomic():
            return self._save_item(parent, item)

    def _save_item(self, parent: "Model", item: str | None) -> typing.Any:
        parent = ensure.is_instance(parent, models.ServerGroup)
        # Item is the uuid of the server to add
        server: models.Server | None = None  # Avoid warning on reference before assignment
        mac: str = ""
        if item is None:
            # Create new, depending on server type
            if parent.type == types.servers.ServerType.UNMANAGED:
                # Ensure mac is empty or valid
                mac = self._params["mac"].strip().upper()
                if mac and not net.is_valid_mac(mac):
                    raise exceptions.rest.RequestError(_("Invalid MAC address"))
                # Create a new one, and add it to group
                server = models.Server.objects.create(
                    register_username=self._user.pretty_name,
                    register_ip=self._request.ip,
                    ip=self._params["ip"],
                    hostname=self._params["hostname"],
                    listen_port=0,
                    mac=mac,
                    type=parent.type,
                    subtype=parent.subtype,
                    stamp=sql_now(),
                )
                # Add to group
                parent.servers.add(server)
                return self.get_item(parent, server.uuid)
            elif parent.type == types.servers.ServerType.SERVER:
                # Get server
                try:
                    server = models.Server.objects.get(uuid=process_uuid(self._params["server"]))
                    # Check server type is also SERVER
                    if server and server.type != types.servers.ServerType.SERVER:
                        logger.error("Server type for %s is not SERVER", server.host)
                        raise exceptions.rest.RequestError("Invalid server type") from None
                    parent.servers.add(server)
                except models.Server.DoesNotExist:
                    raise exceptions.rest.NotFound(f"Server not found: {self._params['server']}") from None
                except Exception as e:
                    logger.error("Error getting server: %s", e)
                    raise exceptions.rest.ResponseError("Error getting server") from None

                return self.get_item(parent, server.uuid)
        else:
            if parent.type == types.servers.ServerType.UNMANAGED:
                mac = self._params["mac"].strip().upper()
                if mac and not net.is_valid_mac(mac):
                    raise exceptions.rest.RequestError("Invalid MAC address")
                try:
                    updated = parent.servers.filter(uuid=process_uuid(item)).update(
                        # Update register info also on update
                        register_username=self._user.pretty_name,
                        register_ip=self._request.ip,
                        hostname=self._params["hostname"],
                        ip=self._params["ip"],
                        mac=mac,
                        stamp=sql_now(),  # Modified now
                    )
                    if updated == 0:
                        raise models.Server.DoesNotExist  # Not found or not in this group
                except models.Server.DoesNotExist:
                    raise exceptions.rest.NotFound(f"Server not found: {item}") from None
                except Exception as e:
                    logger.error("Error updating server: %s", e)
                    raise exceptions.rest.ResponseError("Error updating server") from None

            else:
                # Remove current server and add the new one in a single transaction
                try:
                    server = models.Server.objects.get(uuid=process_uuid(item))
                    parent.servers.add(server)
                except models.Server.DoesNotExist:
                    raise exceptions.rest.NotFound(f"Server not found: {item}") from None

            return self.get_item(parent, item)

    @typing.override
    def delete_item(self, parent: "Model", item: str) -> None:
        parent = ensure.is_instance(parent, models.ServerGroup)
        try:
            server = models.Server.objects.get(uuid=process_uuid(item))
            if parent.server_type == types.servers.ServerType.UNMANAGED:
                parent.servers.remove(server)  # Remove reference
                server.delete()  # and delete server
            else:
                parent.servers.remove(server)  # Just remove reference
        except models.Server.DoesNotExist:
            raise exceptions.rest.NotFound(f"Server not found: {item}") from None
        except Exception as e:
            logger.error("Error deleting server %s from %s: %s", item, parent, e)
            raise exceptions.rest.ResponseError("Error deleting server") from None

    # Custom methods
    def maintenance(self, parent: "Model", id: str) -> typing.Any:
        """
        Custom method that swaps maintenance mode state for a server
        :param item:
        """
        ensure.is_instance(parent, models.ServerGroup)  # Just ensures type
        item = models.Server.objects.get(uuid=process_uuid(id))
        self.check_access(item, types.permissions.PermissionType.MANAGEMENT)
        item.maintenance_mode = not item.maintenance_mode
        item.save()
        return "ok"

    def importcsv(self, parent: "Model") -> typing.Any:
        """
        We receive the file
        Has no header, only the data.
        """
        parent = ensure.is_instance(parent, models.ServerGroup)
        data: str = self._params.get("data", "")
        has_header: bool = self._params.get("has_header", False)
        separator: str = self._params.get("separator", ",")
        logger.debug("Data received: %s, has_header: %s..., separator: %s", data[:64], has_header, separator)

        csv_file = io.StringIO(data)
        reader = csv.reader(csv_file, delimiter=separator)
        # String lines can have 1, 2 or 3 fields.
        # if 1, it's a hostname
        # if 2, it's a hostname + IP. Hostame can be empty, in this case, it will be the same as IP
        # if 3 or more, it's a hostname + IP + MAC. Hostame can be empty, in this case, it will be the same as IP. MAC can be empty, in this case, it will be set to NULL_MAC
        # if ip is empty and has a hostname, it will be kept, but if it has no hostname, it will be skipped
        import_errors: list[str] = []
        if has_header:
            try:
                next(reader)  # Skip header
            except StopIteration:
                return ["CSV has no data rows"]

        for line_number, row in enumerate(reader, 1):
            if len(row) == 0:
                continue
            hostname = row[0].strip()
            ip = ""
            mac = consts.NULL_MAC
            if len(row) > 1:
                ip = row[1].strip()
            if len(row) > 2:
                mac = row[2].strip().upper().strip() or consts.NULL_MAC
                if mac and not net.is_valid_mac(mac):
                    import_errors.append(f"Line {line_number}: MAC {mac} is invalid, skipping")
                    continue  # skip invalid macs
            if ip and not net.is_valid_ip(ip):
                import_errors.append(f"Line {line_number}: IP {ip} is invalid, skipping")
                continue  # skip invalid ips if not empty
            # Must have at least a valid ip or a valid hostname
            if not ip and not hostname:
                import_errors.append(f"Line {line_number}: No IP or hostname, skipping")
                continue

            if hostname and not net.is_valid_host(hostname):
                # Log it has been skipped
                import_errors.append(f"Line {line_number}: Hostname {hostname} is invalid, skipping")
                continue  # skip invalid hostnames

            # Seems valid, create server if not exists already (by ip OR hostname)
            logger.debug("Creating server with ip %s, hostname %s and mac %s", ip, hostname, mac)
            try:
                q = parent.servers.all()
                if ip != "":
                    q = q.filter(ip=ip)
                if hostname != "":
                    q = q.filter(hostname=hostname)
                if q.count() == 0:
                    server = models.Server.objects.create(
                        register_username=self._user.pretty_name,
                        register_ip=self._request.ip,
                        ip=ip,
                        hostname=hostname,
                        listen_port=0,
                        mac=mac,
                        type=parent.type,
                        subtype=parent.subtype,
                        stamp=sql_now(),
                    )
                    parent.servers.add(server)  # And register it on group
                else:
                    # Log it has been skipped
                    import_errors.append(f"Line {line_number}: duplicated server, skipping")
            except Exception as e:
                import_errors.append(f"Error creating server on line {line_number}: {e!s}")
                logger.exception("Error creating server on line %s", line_number)

        return import_errors

    def stats(self, parent: "Model", item: str) -> typing.Any:
        """
        Returns accumulated resource usage time-series for a server as chart points.

        Query params (all optional):
            - counter: all (default), cpu, memory, users, connections or disk
            - interval: hour or day (default: hour)
            - since: number of days to go back (default: 14)

        For "all", returns an object with one points list per counter, keyed by
        counter name. For a single counter, returns just the points list.
        """
        parent = ensure.is_instance(parent, models.ServerGroup)
        server = parent.servers.get(uuid=process_uuid(item))

        counter_name = str(self._params.get("counter", "all") or "all").lower()
        interval_name = str(self._params.get("interval", "hour")).lower()
        interval = (
            models.StatsCountersAccum.IntervalType.DAY
            if interval_name == "day"
            else models.StatsCountersAccum.IntervalType.HOUR
        )

        since_days = int(self._params.get("since", SINCE))
        since_days = max(1, min(since_days, 365))  # Cap to one year

        if counter_name != "all":
            counter = SERVER_COUNTERS.get(counter_name, types.stats.CounterType.CPU)
            return get_server_counters(server, counter, interval=interval, since_days=since_days)

        return {
            name: get_server_counters(server, counter, interval=interval, since_days=since_days)
            for name, counter in SERVER_COUNTERS.items()
        }

    def forecast(self, parent: "Model", item: str) -> typing.Any:
        """Saturation forecast of one server of a group.

        Query params (all optional):
            - hours: hourly forecast points to return, 1-168 (default: 72)
            - metric: restrict to one metric (load, disk, users, connections)
        """
        parent = ensure.is_instance(parent, models.ServerGroup)
        server = parent.servers.get(uuid=process_uuid(item))

        hours = _forecast_hours(self._params)
        metric_name = str(self._params.get("metric", "") or "").lower()
        metric = FORECAST_COUNTERS.get(metric_name)
        if metric_name and metric is None:
            raise RequestError(f"unknown forecast metric '{metric_name}'")
        metrics = None if metric is None else [metric]

        view = saturation.server_saturation_cached(server, forecast_hours=hours, metrics=metrics)
        return _server_saturation_row(view)


@dataclasses.dataclass
class GroupItem(types.rest.BaseRestItem):
    id: str
    name: str
    comments: str
    type: str
    subtype: str
    type_name: str
    tags: list[str]
    servers_count: int
    permission: types.permissions.PermissionType
    weights_cpu: int
    weights_memory: int
    weights_users: int
    weights_max_expected_users: int


class ServersGroups(ModelHandler[GroupItem]):
    CUSTOM_METHODS: typing.ClassVar[list[types.rest.ModelCustomMethod]] = [
        types.rest.ModelCustomMethod(
            "stats",
            True,
            description="Retrieve aggregate server statistics including counts by state, type, and resource usage",
        ),
        types.rest.ModelCustomMethod(
            "usages",
            True,
            description="List providers whose 'server_group' field points to this server group",
        ),
        types.rest.ModelCustomMethod(
            "forecast",
            True,
            method=types.rest.CustomMethodMethod.GET,
            description="Saturation forecast rollup of a server group: the first server to cross its threshold is the honest collective saturation point",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "hours": types.rest.api.SchemaProperty(
                        type="integer",
                        description="Hours of hourly forecast points behind the per-server data, from 1 to 168 (a week). Default: 72",
                    ),
                },
            ),
            required_permission=types.permissions.PermissionType.READ,
        ),
    ]
    MODEL = models.ServerGroup
    FILTER: typing.ClassVar[dict[str, typing.Any] | None] = {
        "type__in": [
            types.servers.ServerType.SERVER,
            types.servers.ServerType.UNMANAGED,
        ]
    }
    DETAIL: typing.ClassVar[dict[str, type["DetailHandler[typing.Any]"]] | None] = {"servers": ServersServers}

    PATH = "servers"
    NAME = "groups"

    FIELDS_TO_SAVE: typing.ClassVar[list[str]] = [
        "name",
        "comments",
        "type:_",
        "subtype:_",
        "data_type:_",
        "tags",
    ]  # Subtype is appended on pre_save

    TABLE = (
        ui_utils.TableBuilder(_("Servers Groups"))
        .text_column(name="name", title=_("Name"), visible=True)
        .text_column(name="comments", title=_("Comments"))
        .text_column(name="type_name", title=_("Type"), visible=True)
        .text_column(name="type", title="", visible=False)
        .text_column(name="subtype", title=_("Subtype"), visible=True)
        .numeric_column(name="servers_count", title=_("Servers"), width="5rem")
        .text_column(name="tags", title=_("tags"), visible=False)
        .with_filter_fields("name", "comments", "subtype")
        .build()
    )

    # Rest api related information to complete the auto-generated API
    REST_API_INFO = types.rest.api.RestApiInfo(
        typed=types.rest.api.RestApiInfoGuiType.MULTIPLE_TYPES,
    )

    @typing.override
    def enum_types(
        self, *args: typing.Any, **kwargs: typing.Any
    ) -> collections.abc.Generator[types.rest.TypeInfo, None, None]:
        for i in types.servers.ServerSubtype.manager().enum():
            yield types.rest.TypeInfo(
                name=i.description,
                type=f"{i.type.name}@{i.subtype}",
                description="",
                icon=i.icon,
                group=gettext("Managed") if i.managed else gettext("Unmanaged"),
            )

    @typing.override
    def get_gui(self, for_type: str) -> list[types.ui.GuiElement]:
        if "@" not in for_type:  # If no subtype, use default
            for_type += "@default"
        kind, subkind = for_type.split("@")[:2]
        if kind == types.servers.ServerType.SERVER.name:
            kind = _("Standard")
        elif kind == types.servers.ServerType.UNMANAGED.name:
            kind = _("Unmanaged")
        title = _("of type") + f" {subkind.upper()} {kind}"

        return (
            ui_utils.GuiBuilder()
            .add_stock_field(types.rest.stock.StockField.NAME)
            .add_stock_field(types.rest.stock.StockField.TAGS)
            .add_stock_field(types.rest.stock.StockField.COMMENTS)
            # Add weigths fields
            # class ServerStatsWeights:
            # cpu: float = 0.3
            # memory: float = 0.6
            # users: float = 0.1
            # max_expected_users: int = 100  # Max expected users to consider in load calculation
            # min_memory: int = 0  # Minimum free memory in bytes to consider server as available, 0 means no limit
            # users_limit: int = 0  # Maximum number of users to consider server as available, 0 means no limit
            .new_tab(_("Load calculation weights"))
            .add_numeric(
                name="weights_cpu",
                label=_("CPU weight"),
                tooltip=_("Weight of CPU load on server load calculation. Value between 0 and 1"),
                default=30,
            )
            .add_numeric(
                name="weights_memory",
                label=_("Memory weight"),
                tooltip=_("Weight of memory load on server load calculation. Value between 0 and 1"),
                default=60,
            )
            .add_numeric(
                name="weights_users",
                label=_("Users weight"),
                tooltip=_("Weight of users load on server load calculation. Value between 0 and 1"),
                default=10,
            )
            .add_numeric(
                name="weights_max_expected_users",
                label=_("Max expected users"),
                tooltip=_("Max expected users to consider in load calculation"),
                default=100,
            )
            .add_info(
                name="title",
                default=title,
            )
            .build()
        )

    @typing.override
    def pre_save(self, fields: dict[str, typing.Any]) -> None:
        # Allow from admin gui (data_type) or from API (type and subtype)
        # Extract weights if they are on fields
        if "data_type" in fields:
            type, subtype = typing.cast(str, fields["data_type"]).split("@")
            fields["type"] = types.servers.ServerType[type.upper()].value
            fields["subtype"] = subtype
            del fields["data_type"]
        elif not ("type" in fields and "subtype" in fields):
            raise exceptions.rest.RequestError("Type and subtype must be provided") from None

        return super().pre_save(fields)

    @typing.override
    def post_save(self, item: "Model") -> None:
        # Save weights if they are on fields
        item = ensure.is_instance(item, models.ServerGroup)
        weights_params = [
            "weights_cpu",
            "weights_memory",
            "weights_users",
            "weights_max_expected_users",
        ]
        args = self.fields_from_params(weights_params)
        # Load parameters to be normalized
        cpu = int(args["weights_cpu"]) if args["weights_cpu"] is not None else 0
        memory = int(args["weights_memory"]) if args["weights_memory"] is not None else 0
        users = int(args["weights_users"]) if args["weights_users"] is not None else 0
        # rest of parameters, not normalized
        max_expected_users = (
            int(args["weights_max_expected_users"]) if args["weights_max_expected_users"] is not None else 100
        )
        # Normalize weights to sum 100 if they are not
        all_sum = cpu + memory + users
        cpu = cpu * 100 // all_sum if all_sum > 0 else 0
        memory = memory * 100 // all_sum if all_sum > 0 else 0
        users = 100 - cpu - memory
        max_expected_users = max_expected_users if max_expected_users > 0 else 100
        # Set property, autosaves
        item.weights = types.servers.ServerStatsWeights(
            cpu=float(cpu) / 100,
            memory=float(memory) / 100,
            users=float(users) / 100,
            max_expected_users=max_expected_users,
        )

    @typing.override
    def get_item(self, item: "Model") -> GroupItem:
        item = ensure.is_instance(item, models.ServerGroup)
        return GroupItem(
            id=item.uuid,
            name=item.name,
            comments=item.comments,
            type=f"{types.servers.ServerType(item.type).name}@{item.subtype}",
            subtype=item.subtype.capitalize(),
            type_name=types.servers.ServerType(item.type).name.capitalize(),
            tags=[tag.tag for tag in item.tags.all()],
            servers_count=item.servers.count(),
            permission=permissions.effective_permissions(self._user, item),
            weights_cpu=int(item.weights.cpu * 100 + 0.5),
            weights_memory=int(item.weights.memory * 100 + 0.5),
            weights_users=int(item.weights.users * 100 + 0.5),
            weights_max_expected_users=item.weights.max_expected_users,
        )

    @typing.override
    def delete_item(self, item: "Model") -> None:
        item = ensure.is_instance(item, models.ServerGroup)
        """
        Processes a DELETE request
        """
        self.check_access(
            self.MODEL(), permissions.PermissionType.ALL, root=True
        )  # Must have write permissions to delete

        usages = _providers_using_server_group(item.uuid)
        if usages:
            reference_list = ", ".join(f"{u['name']} ({u['kind']}/{u['type']})" for u in usages)
            raise exceptions.rest.RequestError(
                _(
                    'Cannot delete ServerGroup "{name}" ({uuid}): it is still '
                    "referenced by {references}. Remove or reassign the references "
                    "before deleting the group."
                ).format(
                    name=item.name,
                    uuid=item.uuid,
                    references=reference_list,
                )
            )

        try:
            if item.type == types.servers.ServerType.UNMANAGED:
                # Unmanaged has to remove ALSO the servers
                for server in item.servers.all():
                    server.delete()
            item.delete()
        except self.MODEL.DoesNotExist:
            raise NotFound("Element do not exists") from None

    def stats(self, item: "Model") -> typing.Any:
        # Avoid circular imports
        from uds.core.managers.servers import ServerManager

        item = ensure.is_instance(item, models.ServerGroup)

        return [
            {
                "stats": s[0].as_dict() if s[0] else None,
                "server": {
                    "id": s[1].uuid,
                    "hostname": s[1].hostname,
                    "mac": s[1].mac if s[1].mac != consts.NULL_MAC else "",
                    "ip": s[1].ip,
                    "load": s[0].load(weights=item.weights) if s[0] else 0,
                    "weights": item.weights.as_dict(),
                },
            }
            for s in ServerManager.manager().get_server_stats(item.servers.all())
        ]

    def usages(self, item: "Model") -> list[dict[str, str]]:
        item = ensure.is_instance(item, models.ServerGroup)
        return _providers_using_server_group(item.uuid)

    def forecast(self, item: "Model") -> typing.Any:
        """Saturation forecast rollup of a server group.

        Query params (all optional):
            - hours: hourly forecast points behind the per-server data,
              1-168 (default: 72). The hourly series itself is per server,
              via the server's own forecast endpoint.
        """
        item = ensure.is_instance(item, models.ServerGroup)

        hours = _forecast_hours(self._params)
        rollup = saturation.group_saturation(item, forecast_hours=hours)
        return {
            "group": rollup.group_name,
            "status": str(rollup.status),
            "worst_server": rollup.worst_server_label,
            "min_days_to_saturation": rollup.min_days_to_saturation,
            "per_server": [
                {
                    "id": row.server_uuid,
                    "label": row.label,
                    "status": str(row.status),
                    "saturating_in_days": row.saturating_in_days,
                }
                for row in rollup.per_server
            ],
        }


def get_server_counters(
    server: models.Server,
    counter_type: types.stats.CounterType,
    interval: models.StatsCountersAccum.IntervalType = models.StatsCountersAccum.IntervalType.HOUR,
    since_days: int = SINCE,
) -> list[dict[str, typing.Any]]:
    val: list[dict[str, typing.Any]] = []
    try:
        cache_key = f"{server.id}-{counter_type}-{interval}-{since_days}"
        cached_value: bytes | None = cache.get(cache_key)
        if not cached_value:
            # Now, aligned to the accumulation interval (hour, or UTC day boundary for DAY buckets)
            now = sql_now()
            if interval is models.StatsCountersAccum.IntervalType.HOUR:
                to = now.replace(minute=0, second=0, microsecond=0)
            else:  # DAY buckets are aligned to UTC day boundaries (epoch % 86400)
                epoch = int(now.timestamp())
                to = datetime.datetime.fromtimestamp(epoch - (epoch % 86400), tz=datetime.timezone.utc)
            since: datetime.datetime = to - datetime.timedelta(days=since_days)
            points = since_days * (24 if interval is models.StatsCountersAccum.IntervalType.HOUR else 1)

            stats = counters.enumerate_accumulated_counters(
                interval_type=interval,
                counter_type=counter_type,
                owner_type=types.stats.CounterOwnerType.SERVER,
                owner_id=server.id,
                since=since,
                to=to,
                points=points,
            )
            val = [
                {
                    "stamp": x.stamp,
                    "value": (x.sum / x.count if x.count > 0 else 0) if not USE_MAX else x.max,
                }
                for x in stats
            ]

            # Gaps come filled with zeroes, so an answer with no figures yet is as long as any other:
            # keeping it would hide for hours the first figures of a server that has just started.
            if any(point["value"] for point in val):
                cache.put(
                    cache_key,
                    codecs.encode(pickletools.optimize(pickle.dumps(val, protocol=-1)), "zip"),
                    CACHE_TIME * 2,
                )
            elif len(val) < 2:
                # Generate as much points as needed with 0 value
                interval_seconds = interval.seconds()
                start_stamp = int(since.timestamp())
                val = [{"stamp": start_stamp + interval_seconds * i, "value": 0} for i in range(points)]
        else:
            val = pickle.loads(codecs.decode(cached_value, "zip"))  # nosec: pickle is used to cache data, not to load it

        return val
    except Exception as e:
        logger.exception("getServerCounters")
        raise exceptions.rest.ResponseError("can't create stats for objects!!!") from e


def _classes_with_server_group_field() -> list[tuple[str, "type[services.ServiceProvider|services.Service]"]]:
    """Find every registered Provider and Service that declares a server-group field.

    The discovery is driven by the field's label (``server_group_field``
    is the canonical name, ``Server group`` is the canonical label). The
    helper walks the providers factory plus each provider's offered
    services and returns ``(kind, class)`` pairs for every class whose
    ``vars`` contain a ``gui.ChoiceField`` with that label.

    No class is hardcoded here: a future provider or service that adds
    such a field is picked up automatically. The contract test verifies
    this discovery matches reality.
    """
    # Lazy imports: ``fields`` and ``gui`` are heavy, and the helper
    # runs on the REST request path.
    from uds.core import services as core_services
    from uds.core.ui import gui
    from uds.core.util import fields

    canonical_label = fields.server_group_field().label
    found: list[tuple[str, type[services.ServiceProvider | services.Service]]] = []

    for provider_cls in core_services.factory().providers().values():
        for value in vars(provider_cls).values():
            if isinstance(value, gui.ChoiceField) and value.label == canonical_label:
                found.append(("provider", provider_cls))
                break

    for provider_cls in core_services.factory().providers().values():
        for service_cls in provider_cls.get_provided_services():
            for value in vars(service_cls).values():
                if isinstance(value, gui.ChoiceField) and value.label == canonical_label:
                    found.append(("service", service_cls))
                    break

    return found


def _providers_using_server_group(uuid: str) -> list[dict[str, str]]:
    """Return providers and services whose ``server_group`` field references the given UUID.

    The set of providers/services that carry a server-group field is
    discovered at call time from the registered factories — see
    ``_classes_with_server_group_field``. No list of type_types is
    hardcoded; if a new provider or service adds such a field, it is
    picked up automatically.
    """
    usages: list[dict[str, str]] = []

    for kind, cls in _classes_with_server_group_field():
        type_type = cls.type_type
        if kind == "provider":
            qs = models.Provider.objects.filter(data_type=type_type)
        else:
            qs = models.Service.objects.filter(data_type=type_type)

        for item in qs:
            try:
                instance = item.get_instance()
            except Exception:
                logger.warning(
                    "Cannot inspect %s %s while scanning server_group usages",
                    kind,
                    item.uuid,
                    exc_info=True,
                )
                continue
            if typing.cast(typing.Any, instance).server_group.value == uuid:
                usages.append(
                    {
                        "uuid": item.uuid,
                        "name": item.name,
                        "type": type_type,
                        "kind": kind,
                    }
                )

    return usages
