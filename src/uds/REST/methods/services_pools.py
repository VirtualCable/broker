#
# Copyright (c) 2014-2023 Virtual Cable S.L.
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
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import collections.abc
import dataclasses
import datetime
import logging
import typing

from django.db.models import Case
from django.db.models import Count
from django.db.models import ExpressionWrapper
from django.db.models import F
from django.db.models import FloatField
from django.db.models import IntegerField
from django.db.models import Model
from django.db.models import OuterRef
from django.db.models import Q
from django.db.models import Subquery
from django.db.models import Value
from django.db.models import When
from django.db.models.functions import Coalesce
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from uds.core import consts
from uds.core import exceptions
from uds.core import types
from uds.core import ui
from uds.core.consts.images import DEFAULT_THUMB_BASE64
from uds.core.managers.userservice import UserServiceManager
from uds.core.types.states import State
from uds.core.util import ensure
from uds.core.util import log
from uds.core.util import permissions
from uds.core.util import ui as ui_utils
from uds.core.util.config import GlobalConfig
from uds.core.util.model import process_uuid
from uds.core.util.model import sql_now
from uds.core.util.stats import predictor
from uds.models import Account
from uds.models import Image
from uds.models import OSManager
from uds.models import Service
from uds.models import ServicePool
from uds.models import ServicePoolGroup
from uds.models import User
from uds.models import UserService
from uds.REST.model import DetailHandler
from uds.REST.model import ModelHandler
from uds.REST.utils import sanitize_params

from .op_calendars import AccessCalendars
from .op_calendars import ActionsCalendars
from .services import ServiceInfo
from .services import Services
from .user_services import AssignedUserService
from .user_services import CachedUserService
from .user_services import Changelog
from .user_services import Groups
from .user_services import Publications
from .user_services import Transports

logger: logging.Logger = logging.getLogger(__name__)

if typing.TYPE_CHECKING:
    from django.db.models import QuerySet


@dataclasses.dataclass
class ServicePoolItem(types.rest.BaseRestItem):
    id: str
    name: str
    short_name: str
    tags: list[str]
    parent: str
    parent_type: str
    comments: str
    state: str
    thumb: str
    account: str
    account_id: str | None
    service_id: str
    provider_id: str
    image_id: str | None
    initial_srvs: int
    cache_l1_srvs: int
    cache_l2_srvs: int
    max_srvs: int
    show_transports: bool
    visible: bool
    allow_users_remove: bool
    allow_users_reset: bool
    ignores_unused: bool
    fallback_access: str
    meta_member: list[dict[str, str]]
    calendar_message: str
    custom_message: str
    display_custom_message: bool
    current_pub_revision: int
    osmanager_id: str | None

    user_services_count: int | types.rest.NotRequired = types.rest.NotRequired.field()
    user_services_in_preparation: int | types.rest.NotRequired = types.rest.NotRequired.field()
    restrained: bool | types.rest.NotRequired = types.rest.NotRequired.field()
    permission: types.permissions.PermissionType | types.rest.NotRequired = types.rest.NotRequired.field()
    info: ServiceInfo | types.rest.NotRequired = types.rest.NotRequired.field()
    pool_group_id: str | None | types.rest.NotRequired = types.rest.NotRequired.field()
    pool_group_name: str | types.rest.NotRequired = types.rest.NotRequired.field()
    pool_group_thumb: str | types.rest.NotRequired = types.rest.NotRequired.field()
    usage: str | types.rest.NotRequired = types.rest.NotRequired.field()


# Same label the table shows for pools without a group, so filter and order agree.
def _pool_group_label() -> Coalesce:
    return Coalesce(F("servicesPoolGroup__name"), Value(gettext("Default")))


# A correlated count, not an aggregate: an OR of it with plain columns stays in WHERE.
# Aggregates there move the whole $filter to HAVING, which MariaDB rejects.
def _pool_userservices_count(condition: Q) -> Coalesce:
    counted = (
        UserService.objects.filter(condition, deployed_service=OuterRef("pk"))
        .order_by()
        .values("deployed_service")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)


class ServicesPools(ModelHandler[ServicePoolItem]):
    """
    Handles Services Pools REST requests
    """

    MODEL = ServicePool
    DETAIL: typing.ClassVar[dict[str, type["DetailHandler[typing.Any]"]] | None] = {
        "services": AssignedUserService,
        "cache": CachedUserService,
        "groups": Groups,
        "transports": Transports,
        "publications": Publications,
        "changelog": Changelog,
        "access": AccessCalendars,
        "actions": ActionsCalendars,
    }

    FIELDS_TO_SAVE: typing.ClassVar[list[str]] = [
        "name",
        "short_name",
        "comments",
        "tags",
        "service_id",
        "osmanager_id",
        "image_id",
        "pool_group_id",
        "initial_srvs",
        "cache_l1_srvs",
        "cache_l2_srvs",
        "max_srvs",
        "show_transports",
        "visible",
        "allow_users_remove",
        "allow_users_reset",
        "ignores_unused",
        "account_id",
        "calendar_message",
        "custom_message",
        "display_custom_message",
        "state:_",  # Optional field, defaults to Nothing (to apply default or existing value)
    ]

    EXCLUDED_FIELDS: typing.ClassVar[list[str]] = ["osmanager_id", "service_id"]

    TABLE = (
        ui_utils.TableBuilder(_("Service Pools"))
        .text_column(name="name", title=_("Name"))
        .dict_column(name="state", title=_("Status"), dct=State.literals_dict())
        .numeric_column(name="user_services_count", title=_("User services"))
        .numeric_column(name="user_services_in_preparation", title=_("In Preparation"))
        .text_column(name="usage", title=_("Usage"))
        .boolean(name="visible", title=_("Visible"))
        .boolean(name="show_transports", title=_("Shows transports"))
        .text_column(name="pool_group_name", title=_("Pool group"))
        .text_column(name="parent", title=_("Parent service"))
        .text_column(name="tags", title=_("tags"), visible=False)
        .row_style(prefix="row-state-", field="state")
        .with_filter_fields(
            "name",
            "state",
            "user_services_count",
            "user_services_in_preparation",
            "pool_group_name",
            "parent",
        )
        .build()
    )

    CUSTOM_METHODS: typing.ClassVar[list[types.rest.ModelCustomMethod]] = [
        # GET must come first: in NO_COMPAT mode a GET request that hits a
        # POST-only ``fallback_access`` raises GoneError. Declaring both at
        # the same name lets the framework dispatch by HTTP verb.
        types.rest.ModelCustomMethod(
            "fallback_access",
            True,
            method=types.rest.CustomMethodMethod.GET,
            description="Retrieve the current fallback access policy for a service pool",
            required_permission=types.permissions.PermissionType.READ,
        ),
        types.rest.ModelCustomMethod(
            "fallback_access",
            True,
            method=types.rest.CustomMethodMethod.POST,
            description="Update the fallback access policy for a service pool",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "fallback_access": types.rest.api.SchemaProperty(
                        type="string", description="Fallback access policy: ALLOW (default) or DENY"
                    )
                },
            ),
            required_permission=types.permissions.PermissionType.ALL,
        ),
        types.rest.ModelCustomMethod(
            "actions_list",
            True,
            description="List all calendar actions available for this service pool based on its service type and current state",
        ),
        types.rest.ModelCustomMethod(
            "list_assignables",
            True,
            description="Enumerate the pool service inventory elements that can be assigned to a user",
        ),
        types.rest.ModelCustomMethod(
            "create_from_assignable",
            True,
            method=types.rest.CustomMethodMethod.POST,
            description="Assign an existing inventory element of the pool's service to an user",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "user_id": types.rest.api.SchemaProperty(
                        type="string", description="UUID of the user that will own the new assigned service"
                    ),
                    "assignable_id": types.rest.api.SchemaProperty(
                        type="string", description="Identifier of the assignable element to assign"
                    ),
                },
            ),
        ),
        types.rest.ModelCustomMethod(
            "add_log",
            True,
            method=types.rest.CustomMethodMethod.POST,
            description="Append a log entry to the service pool audit trail",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "message": types.rest.api.SchemaProperty(type="string", description="Log message text"),
                    "level": types.rest.api.SchemaProperty(
                        type="string", description="Log severity level (INFO, WARN, ERROR)"
                    ),
                    "log_name": types.rest.api.SchemaProperty(
                        type="string", description="Optional log source name"
                    ),
                },
            ),
        ),
        types.rest.ModelCustomMethod(
            "forecast",
            True,
            method=types.rest.CustomMethodMethod.GET,
            description="Forecast future usage for this service pool based on historical weekly patterns",
            params=types.rest.api.SchemaProperty(
                type="object",
                properties={
                    "counter": types.rest.api.SchemaProperty(
                        type="string",
                        description="Counter type to forecast (inuse, assigned, cached). Default: inuse",
                    ),
                    "hours": types.rest.api.SchemaProperty(
                        type="integer",
                        description="Number of hours to forecast from now. Default: 72",
                    ),
                },
            ),
            required_permission=types.permissions.PermissionType.READ,
        ),
        types.rest.ModelCustomMethod(
            "cache_recommendations",
            True,
            method=types.rest.CustomMethodMethod.GET,
            description="Cache sizing recommendations for this service pool based on its usage forecast",
            required_permission=types.permissions.PermissionType.READ,
        ),
    ]

    # Rest api related information to complete the auto-generated API
    REST_API_INFO = types.rest.api.RestApiInfo(
        typed=types.rest.api.RestApiInfoGuiType.SINGLE_TYPE,
    )

    @typing.override
    def odata_filter(self, qs: "QuerySet[typing.Any]") -> list[typing.Any]:
        # Not model fields: alias them so $filter reaches the values the table shows.
        if self.odata.filter:
            qs = qs.alias(
                user_services_count=_pool_userservices_count(~Q(state__in=State.INFO_STATES)),
                user_services_in_preparation=_pool_userservices_count(Q(state=State.PREPARING)),
                pool_group_name=_pool_group_label(),
                parent=F("service__name"),
            )
        return super().odata_filter(qs)

    @typing.override
    def apply_sort(self, qs: "QuerySet[typing.Any]") -> "list[typing.Any] | QuerySet[typing.Any]":
        if field_info := self.get_sort_field_info("user_services_count"):
            # Annotate the count
            qs = qs.annotate(
                valid_count=Count("userServices", filter=~Q(userServices__state__in=State.INFO_STATES))
            )
            _, is_descending = field_info
            order_by_field = "-valid_count" if is_descending else "valid_count"
            return qs.order_by(order_by_field, "pk")
        if field_info := self.get_sort_field_info("user_services_in_preparation"):
            # Annotate the count
            qs = qs.annotate(
                preparing_count=Count("userServices", filter=Q(userServices__state=State.PREPARING))
            )
            _, is_descending = field_info
            order_by_field = "-preparing_count" if is_descending else "preparing_count"
            return qs.order_by(order_by_field, "pk")
        if field_info := self.get_sort_field_info("pool_group_name"):
            _, is_descending = field_info
            group_label = _pool_group_label()
            return qs.order_by(group_label.desc() if is_descending else group_label.asc(), "pk")
        if field_info := self.get_sort_field_info("parent"):
            _, is_descending = field_info
            order_by_field = "-service__name" if is_descending else "service__name"
            return qs.order_by(order_by_field, "pk")

        if field_info := self.get_sort_field_info("usage"):
            # Not perfect, but almost.. some times max comes from elsewhere, and we
            # cannot control that.
            qs = qs.annotate(
                usage_count=Count(
                    "userServices",
                    filter=Q(
                        userServices__state__in=State.VALID_STATES,
                        userServices__cache_level=0,
                    ),
                ),
                max_srvs_safe=Case(
                    When(max_srvs__lt=1, then=Value(999999999)),  # o cualquier valor enorme
                    default=F("max_srvs"),
                    output_field=IntegerField(),
                ),
                usage_ratio=ExpressionWrapper(
                    F("usage_count") / F("max_srvs_safe"),
                    output_field=FloatField(),
                ),
            )
            _, is_descending = field_info
            order_by_field = "-usage_ratio" if is_descending else "usage_ratio"
            return qs.order_by(order_by_field, "pk")

        return super().apply_sort(qs)

    @typing.override
    def get_items(
        self, *args: typing.Any, **kwargs: typing.Any
    ) -> collections.abc.Generator[ServicePoolItem, None, None]:
        # Optimized query, due that there is a lot of info needed for theee
        d = sql_now() - datetime.timedelta(seconds=GlobalConfig.RESTRAINT_TIME.as_int())
        return super().get_items(
            sumarize=kwargs.get("sumarize", True),
            query=(
                ServicePool.objects.prefetch_related(
                    "service",
                    "service__provider",
                    "servicesPoolGroup",
                    "servicesPoolGroup__image",
                    "osmanager",
                    "image",
                    "tags",
                    "memberOfMeta__meta_pool",
                    "account",
                )
                .annotate(
                    valid_count=Count(
                        "userServices",
                        filter=~Q(userServices__state__in=State.INFO_STATES),
                    )
                )
                .annotate(preparing_count=Count("userServices", filter=Q(userServices__state=State.PREPARING)))
                .annotate(
                    error_count=Count(
                        "userServices",
                        filter=Q(
                            userServices__state=State.ERROR,
                            userServices__state_date__gt=d,
                        ),
                    )
                )
                .annotate(
                    usage_count=Count(
                        "userServices",
                        filter=Q(
                            userServices__state__in=State.VALID_STATES,
                            userServices__cache_level=0,
                        ),
                    )
                )
            ),
        )
        # return super().get_items(overview=kwargs.get('overview', True), prefetch=['service', 'service__provider', 'servicesPoolGroup', 'image', 'tags'])
        # return super(ServicesPools, self).get_items(*args, **kwargs)

    @typing.override
    def get_item(self, item: "Model") -> ServicePoolItem:
        item = ensure.is_instance(item, ServicePool)
        summary = "summarize" in self._params
        # if item does not have an associated service, hide it (the case, for example, for a removed service)
        # Access from dict will raise an exception, and item will be skipped

        state = item.state
        if item.is_in_maintenance():
            # Keep the "locked" information visible: a locked pool in maintenance
            # gets its own visual state so the API/GUI can treat it as locked
            state = State.MAINTENANCE_LOCKED if item.is_locked() else State.MAINTENANCE
        # This needs a lot of queries, and really does not apport anything important to the report
        # elif UserServiceManager.manager().canInitiateServiceFromDeployedService(item) is False:
        #     state = State.SLOWED_DOWN
        val: ServicePoolItem = ServicePoolItem(
            id=item.uuid,
            name=item.name,
            short_name=item.short_name,
            tags=[tag.tag for tag in item.tags.all()],
            parent=item.service.name,
            parent_type=item.service.data_type,
            comments=item.comments,
            state=state,
            thumb=item.image.thumb64 if item.image is not None else DEFAULT_THUMB_BASE64,
            account=item.account.name if item.account is not None else "",
            account_id=item.account.uuid if item.account is not None else None,
            service_id=item.service.uuid,
            provider_id=item.service.provider.uuid,
            image_id=item.image.uuid if item.image is not None else None,
            initial_srvs=item.initial_srvs,
            cache_l1_srvs=item.cache_l1_srvs,
            cache_l2_srvs=item.cache_l2_srvs,
            max_srvs=item.max_srvs,
            show_transports=item.show_transports,
            visible=item.visible,
            allow_users_remove=item.allow_users_remove,
            allow_users_reset=item.allow_users_reset,
            ignores_unused=item.ignores_unused,
            fallback_access=item.fallbackAccess,
            meta_member=[{"id": i.meta_pool.uuid, "name": i.meta_pool.name} for i in item.memberOfMeta.all()],
            calendar_message=item.calendar_message,
            custom_message=item.custom_message,
            display_custom_message=item.display_custom_message,
            current_pub_revision=item.current_pub_revision,
            osmanager_id=item.osmanager.uuid if item.osmanager else None,
        )
        if summary:
            return val

        if hasattr(item, "valid_count"):
            valid_count = getattr(item, "valid_count", 1)
            preparing_count = getattr(item, "preparing_count", 1)
            restrained = (
                getattr(item, "error_count", GlobalConfig.RESTRAINT_COUNT.as_int())
                >= GlobalConfig.RESTRAINT_COUNT.as_int()
            )
            usage_count = getattr(item, "usage_count", 0)
        else:
            valid_count = item.userServices.exclude(state__in=State.INFO_STATES).count()
            preparing_count = item.userServices.filter(state=State.PREPARING).count()
            restrained = item.is_restrained()
            usage_count = -1

        poolgroup_id: str | None = None
        poolgroup_name: str = _("Default")
        poolgroup_thumb: str = DEFAULT_THUMB_BASE64
        if item.servicesPoolGroup is not None:
            poolgroup_id = item.servicesPoolGroup.uuid
            poolgroup_name = item.servicesPoolGroup.name
            if item.servicesPoolGroup.image is not None:
                poolgroup_thumb = item.servicesPoolGroup.image.thumb64

        val.thumb = item.image.thumb64 if item.image is not None else DEFAULT_THUMB_BASE64
        val.user_services_count = valid_count
        val.user_services_in_preparation = preparing_count
        val.tags = [tag.tag for tag in item.tags.all()]
        val.restrained = restrained
        val.permission = permissions.effective_permissions(self._user, item)
        val.info = Services.service_info(item.service)
        val.pool_group_id = poolgroup_id
        val.pool_group_name = poolgroup_name
        val.pool_group_thumb = poolgroup_thumb
        val.usage = str(item.usage(usage_count).percent) + "%"

        return val

    # Gui related
    @typing.override
    def get_gui(self, for_type: str) -> list[types.ui.GuiElement]:
        # if OSManager.objects.count() < 1:  # No os managers, can't create db
        #    raise exceptions.rest.ResponseError(gettext('Create at least one OS Manager before creating a new service pool'))
        if Service.objects.count() < 1:
            raise exceptions.rest.ResponseError(
                gettext("Create at least a service before creating a new service pool")
            )

        gui = (
            (
                ui_utils.GuiBuilder()
                .add_stock_field(types.rest.stock.StockField.NAME)
                .add_stock_field(types.rest.stock.StockField.COMMENTS)
                .add_stock_field(types.rest.stock.StockField.TAGS)
            )
            .set_order(-95)
            .add_text(
                name="short_name",
                label=gettext("Short name"),
                tooltip=gettext("Short name for user service visualization"),
                length=32,
            )
            .set_order(100)
            .add_choice(
                name="service_id",
                choices=[ui.gui.choice_item("", "")]
                + ui.gui.sorted_choices(
                    [ui.gui.choice_item(v.uuid, v.provider.name + "\\" + v.name) for v in Service.objects.all()]
                ),
                label=gettext("Base service"),
                tooltip=gettext("Service used as base of this service pool"),
                readonly=True,
            )
            .add_choice(
                name="osmanager_id",
                choices=[ui.gui.choice_item(-1, "")]
                + ui.gui.sorted_choices([ui.gui.choice_item(v.uuid, v.name) for v in OSManager.objects.all()]),
                label=gettext("OS Manager"),
                tooltip=gettext("OS Manager used as base of this service pool"),
                readonly=True,
            )
            .add_checkbox(
                name="publish_on_save",
                default=True,
                readonly=True,
                label=gettext("Publish on save"),
                tooltip=gettext(
                    "If active, the service will be published when saved (only for new service pools)"
                ),
            )
            # Mutability overlay: readonly already keeps the field out of the
            # agent definitions, but it would still take part in the CAS
            # fingerprint. The field is a create-time-only operation flag
            # (publishing is an operation, never a proposed change), so it
            # must not travel in the update payload at all.
            .with_overlay("publish_on_save", types.mutability.FieldMutability.hidden())
            .new_tab(types.ui.Tab.DISPLAY)
            .add_checkbox(
                name="visible",
                default=True,
                label=gettext("Visible"),
                tooltip=gettext("If active, transport will be visible for users"),
            )
            .add_image_choice()
            # Mutability overlays: the reference columns travel on every
            # form-shaped payload the pool PUT requires. The icon image is
            # creation-only context (the gui unlocks it on "new" so the
            # creation view offers it; the update view keeps it out). The
            # base service and the OS manager stay out of the update view
            # through the readonly flag (the creation view unlocks them
            # too; the REST side refuses any change). ``publish_on_save``
            # stays hidden: it is a create-time operator convenience
            # (publishing is its own operation), so it belongs to no agent
            # payload at all. The pool group, by contrast, is a pure
            # display classification over a nullable SET_NULL fk, exactly
            # like the icon of a pool group itself: the administrator can
            # reclassify or unclassify a pool at any time, so the agent
            # surface proposes it on update too (""/"-1" clear it).
            .with_overlay(
                "image_id",
                types.mutability.FieldMutability.context(
                    agent_tooltip=gettext("Icon image of the service pool (reference, fixed at creation)")
                ),
            )
            .add_image_choice(
                name="pool_group_id",
                choices=[
                    ui.gui.choice_image(v.uuid, v.name, v.thumb64) for v in ServicePoolGroup.objects.all()
                ],
                label=gettext("Pool group"),
                tooltip=gettext("Pool group for this pool (for pool classify on display)"),
            )
            .with_overlay(
                "pool_group_id",
                types.mutability.FieldMutability.proposable(
                    agent_tooltip=gettext("Pool group for display classification ('-1' or empty for no group)")
                ),
            )
            .add_text(
                name="calendar_message",
                label=gettext("Calendar access denied text"),
                tooltip=gettext("Custom message to be shown to users if access is limited by calendar rules."),
            )
            .add_text(
                name="custom_message",
                label=gettext("Custom launch message text"),
                tooltip=gettext(
                    "Custom message to be shown to users, if active, when trying to start a service from this pool."
                ),
            )
            .add_checkbox(
                name="display_custom_message",
                default=False,
                label=gettext("Enable custom launch message"),
                tooltip=gettext("If active, the custom launch message will be shown to users"),
            )
            .new_tab(gettext("Availability"))
            .add_numeric(
                name="initial_srvs",
                default=0,
                min_value=0,
                label=gettext("Initial available services"),
                tooltip=gettext("Services created initially for this service pool"),
            )
            .add_numeric(
                name="cache_l1_srvs",
                default=0,
                min_value=0,
                label=gettext("Services to keep in cache"),
                tooltip=gettext("Services kept in cache for improved user service assignation"),
            )
            .add_numeric(
                name="cache_l2_srvs",
                default=0,
                min_value=0,
                label=gettext("Services to keep in L2 cache"),
                tooltip=gettext("Services kept in cache of level2 for improved service assignation"),
            )
            .add_numeric(
                name="max_srvs",
                default=0,
                min_value=0,
                label=gettext("Maximum number of services to provide"),
                tooltip=gettext(
                    "Maximum number of service (assigned and L1 cache) that can be created for this service"
                ),
            )
            .add_checkbox(
                name="show_transports",
                default=True,
                label=gettext("Show transports"),
                tooltip=gettext("If active, transports will be shown to users"),
            )
            .new_tab(types.ui.Tab.ADVANCED)
            .add_checkbox(
                name="allow_users_remove",
                default=False,
                label=gettext("Allow removal by users"),
                tooltip=gettext(
                    'If active, the user will be allowed to remove the service "manually". Be careful with this, because the user will have the "power" to delete its own service'
                ),
            )
            .add_checkbox(
                name="allow_users_reset",
                default=False,
                label=gettext("Allow reset by users"),
                tooltip=gettext("If active, the user will be allowed to reset the service"),
            )
            .add_checkbox(
                name="ignores_unused",
                default=False,
                label=gettext("Ignores unused"),
                tooltip=gettext(
                    "If the option is enabled, UDS will not attempt to detect and remove the user services assigned but not in use."
                ),
            )
            .add_choice(
                name="account_id",
                choices=[ui.gui.choice_item("", "")]
                + ui.gui.sorted_choices([ui.gui.choice_item(v.uuid, v.name) for v in Account.objects.all()]),
                label=gettext("Account"),
                tooltip=gettext("Account used for this service pool"),
                readonly=True,
            )
        )
        return gui.build()

    @typing.override
    def pre_save(self, fields: dict[str, typing.Any]) -> None:
        # logger.debug(self._params)

        if types.pools.UsageInfoVars.processed_macros_len(fields["name"]) > 128:
            raise exceptions.rest.RequestError(gettext("Name too long"))

        if types.pools.UsageInfoVars.processed_macros_len(fields["short_name"]) > 32:
            raise exceptions.rest.RequestError(gettext("Short name too long"))

        try:
            try:
                service = Service.objects.get(uuid=process_uuid(fields["service_id"]))
                fields["service_id"] = service.id
            except Exception:
                raise exceptions.rest.RequestError(gettext("Base service does not exist anymore")) from None

            try:
                service_type = service.get_type()

                if service_type.publication_type is None:
                    self._params["publish_on_save"] = False

                if service_type.can_reset is False:
                    self._params["allow_users_reset"] = False

                if service_type.needs_osmanager is True:
                    try:
                        osmanager = OSManager.objects.get(uuid=process_uuid(fields["osmanager_id"]))
                        fields["osmanager_id"] = osmanager.id
                    except Exception:
                        if fields.get("state") != State.LOCKED:
                            raise exceptions.rest.RequestError(
                                gettext("This service requires an OS Manager")
                            ) from None
                        del fields["osmanager_id"]
                else:
                    del fields["osmanager_id"]

                # If service has "overrided fields", overwrite received ones now
                if service_type.overrided_pools_fields:
                    for k, v in service_type.overrided_pools_fields.items():
                        fields[k] = v

                if service_type.uses_cache_l2 is False:
                    fields["cache_l2_srvs"] = 0

                if service_type.uses_cache is False:
                    for k in (
                        "initial_srvs",
                        "cache_l1_srvs",
                        "cache_l2_srvs",
                        "max_srvs",
                    ):
                        fields[k] = 0
                else:  # uses cache, adjust values
                    fields["max_srvs"] = int(fields["max_srvs"]) or 1  # ensure max_srvs is at least 1
                    fields["initial_srvs"] = int(fields["initial_srvs"])
                    fields["cache_l1_srvs"] = int(fields["cache_l1_srvs"])

                    # if service_type.userservices_limit != consts.UNLIMITED:
                    #    fields['max_srvs'] = min((fields['max_srvs'], service_type.userservices_limit))
                    #    fields['initial_srvs'] = min(fields['initial_srvs'], service_type.userservices_limit)
                    #    fields['cache_l1_srvs'] = min(fields['cache_l1_srvs'], service_type.userservices_limit)
            except Exception as e:
                raise exceptions.rest.RequestError(gettext("This service requires an OS Manager")) from e

            # If max < initial or cache_1 or cache_l2
            fields["max_srvs"] = max(
                (
                    int(fields["initial_srvs"]),
                    int(fields["cache_l1_srvs"]),
                    int(fields["max_srvs"]),
                )
            )

            # *** ACCOUNT ***
            account_id = fields["account_id"]
            fields["account_id"] = None
            logger.debug("Account id: %s", account_id)

            if account_id:
                try:
                    fields["account_id"] = Account.objects.get(uuid=process_uuid(account_id)).id
                except Exception:
                    logger.error('Getting account ID: "%s" (%s)', account_id, account_id.__class__)

            # **** IMAGE ***
            image_id = fields["image_id"]
            fields["image_id"] = None
            logger.debug("Image id: %s", image_id)
            try:
                if image_id != "-1":
                    image = Image.objects.get(uuid=process_uuid(image_id))
                    fields["image_id"] = image.id
            except Exception:
                logger.exception("At image recovering")

            # Servicepool Group
            pool_group_id = fields["pool_group_id"]
            del fields["pool_group_id"]
            fields["servicesPoolGroup_id"] = None
            logger.debug("pool_group_id: %s", pool_group_id)
            try:
                if pool_group_id != "-1":
                    spgrp = ServicePoolGroup.objects.get(uuid=process_uuid(pool_group_id))
                    fields["servicesPoolGroup_id"] = spgrp.id
            except Exception:
                logger.exception("At service pool group recovering")

        except (exceptions.rest.RequestError, exceptions.rest.ResponseError):
            raise
        except Exception as e:
            raise exceptions.rest.RequestError(str(e)) from e

    @typing.override
    def post_save(self, item: "Model") -> None:
        item = ensure.is_instance(item, ServicePool)
        if self.is_new() and self._params.get("publish_on_save", False) is True:
            try:
                item.publish()
            except Exception as e:
                logger.error("Could not publish service pool %s: %s", item.name, e)

    @typing.override
    def delete_item(self, item: "Model") -> None:
        item = ensure.is_instance(item, ServicePool)
        try:
            logger.debug("Deleting %s", item)
            item.remove()  # This will mark it for deletion, but in fact will not delete it directly
        except Exception:
            # Eat it and logit
            logger.exception("deleting service pool")

    # Logs
    @typing.override
    def get_logs(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)
        self.check_access(item, types.permissions.PermissionType.READ)
        try:
            return log.get_logs(item)
        except Exception:
            return []

    # Read/Write the fallback access policy for the pool.
    # GET returns the current value; POST writes the new one.
    def fallback_access(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)

        if self._operation == "get":
            return item.fallbackAccess

        # POST — write
        self.check_access(item, types.permissions.PermissionType.MANAGEMENT)
        # Keep legacy "fallback" key as a transitional alias for the body.
        fallback = self._params.get("fallback_access", self.params.get("fallback", None))
        if fallback:
            logger.debug("Setting fallback of %s to %s", item.name, fallback)
            item.fallbackAccess = fallback
            item.save()
        return item.fallbackAccess

    #  Returns the action list based on current element, for calendar
    def actions_list(self, item: "Model") -> list[types.calendar.CalendarAction]:
        item = ensure.is_instance(item, ServicePool)

        # If item is locked, only allow publish
        if item.state == types.states.State.LOCKED:
            # Only allow publish
            return [
                consts.calendar.CALENDAR_ACTION_PUBLISH,
            ]

        valid_actions: list[types.calendar.CalendarAction] = []
        item_info = item.service.get_type()
        if item_info.uses_cache is True:
            valid_actions += [
                consts.calendar.CALENDAR_ACTION_INITIAL,
                consts.calendar.CALENDAR_ACTION_CACHE_L1,
                consts.calendar.CALENDAR_ACTION_MAX,
            ]
            if item_info.uses_cache_l2 is True:
                valid_actions += [
                    consts.calendar.CALENDAR_ACTION_CACHE_L2,
                ]

        if item_info.publication_type is not None:
            valid_actions += [
                consts.calendar.CALENDAR_ACTION_PUBLISH,
            ]

        # Transport & groups actions
        valid_actions += [
            consts.calendar.CALENDAR_ACTION_ADD_TRANSPORT,
            consts.calendar.CALENDAR_ACTION_DEL_TRANSPORT,
            consts.calendar.CALENDAR_ACTION_DEL_ALL_TRANSPORTS,
            consts.calendar.CALENDAR_ACTION_ADD_GROUP,
            consts.calendar.CALENDAR_ACTION_DEL_GROUP,
            consts.calendar.CALENDAR_ACTION_DEL_ALL_GROUPS,
        ]

        # Advanced actions
        valid_actions += [
            consts.calendar.CALENDAR_ACTION_IGNORE_UNUSED,
            consts.calendar.CALENDAR_ACTION_REMOVE_USERSERVICES,
            consts.calendar.CALENDAR_ACTION_REMOVE_STUCK_USERSERVICES,
            consts.calendar.CALENDAR_ACTION_DISPLAY_CUSTOM_MESSAGE,
        ]
        return valid_actions

    def list_assignables(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)
        service = item.service.get_instance()
        return list(service.enumerate_assignables())

    def create_from_assignable(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)
        if "user_id" not in self._params or "assignable_id" not in self._params:
            raise exceptions.rest.RequestError("Invalid parameters")

        logger.debug("Creating from assignable: %s", sanitize_params(self._params))
        created = UserServiceManager.manager().create_from_assignable(
            item,
            User.objects.get(uuid__iexact=process_uuid(self._params["user_id"])),
            self._params["assignable_id"],
        )

        return {"id": created.uuid}

    def add_log(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)
        if "message" not in self._params:
            raise exceptions.rest.RequestError("Invalid parameters")
        if "level" not in self._params:
            raise exceptions.rest.RequestError("Invalid parameters")

        log.log(
            item,
            level=types.log.LogLevel.from_str(self._params["level"]),
            message=self._params["message"],
            source=types.log.LogSource.REST,
            log_name=self._params.get("log_name", None),
        )

    def forecast(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)

        counter_map: dict[str, types.stats.CounterType] = {
            "inuse": types.stats.CounterType.INUSE,
            "assigned": types.stats.CounterType.ASSIGNED,
            "cached": types.stats.CounterType.CACHED,
        }
        counter_name = str(self._params.get("counter", "inuse")).lower()
        counter = counter_map.get(counter_name, types.stats.CounterType.INUSE)
        hours = int(self._params.get("hours", 72))
        hours = max(1, min(hours, 24 * 7))  # Cap to one week

        profile = predictor.get_profile(item.id, counter)
        points = predictor.forecast(profile, sql_now().replace(minute=0, second=0, microsecond=0), hours)

        return {
            "counter": counter_name,
            "confidence": round(predictor.confidence(profile), 3),
            "has_data": profile.total_samples > 0,
            "samples": profile.total_samples,
            "points": [
                {
                    "stamp": int(p.when.timestamp()),
                    "has_data": p.cell is not None,
                    "p50": round(p.cell.p50, 2) if p.cell else 0.0,
                    "p75": round(p.cell.p75, 2) if p.cell else 0.0,
                    "p90": round(p.cell.p90, 2) if p.cell else 0.0,
                    "max": round(p.cell.max, 2) if p.cell else 0.0,
                }
                for p in points
            ],
        }

    def cache_recommendations(self, item: "Model") -> typing.Any:
        item = ensure.is_instance(item, ServicePool)

        inuse_profile = predictor.get_profile(item.id, types.stats.CounterType.INUSE)
        cached_profile = predictor.get_profile(item.id, types.stats.CounterType.CACHED)

        recommendations = predictor.cache_recommendations(
            inuse_profile,
            cached_profile,
            cache_l1_srvs=item.cache_l1_srvs,
            cache_l2_srvs=item.cache_l2_srvs,
            initial_srvs=item.initial_srvs,
            max_srvs=item.max_srvs,
        )

        verdicts = [r.verdict for r in recommendations]
        return {
            "confidence": round(predictor.confidence(inuse_profile), 3),
            "has_data": inuse_profile.total_samples > 0,
            "current_config": {
                "initial_srvs": item.initial_srvs,
                "cache_l1_srvs": item.cache_l1_srvs,
                "cache_l2_srvs": item.cache_l2_srvs,
                "max_srvs": item.max_srvs,
            },
            "slots": [
                {
                    "hour": r.hour,
                    "verdict": r.verdict,
                    "inuse_p50": r.inuse_p50,
                    "inuse_p90": r.inuse_p90,
                    "cached_mean": r.cached_mean,
                    "action": r.action,
                    "priority": r.priority,
                }
                for r in recommendations
            ],
            "summary": {
                "starved_hours": verdicts.count("STARVED"),
                "excess_hours": verdicts.count("EXCESS"),
                "saturated_hours": verdicts.count("SATURATED"),
                "ok_hours": verdicts.count("OK"),
                "no_data_hours": verdicts.count("NO_DATA"),
            },
        }
