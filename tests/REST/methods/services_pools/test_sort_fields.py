#
# Copyright (c) 2026 Virtual Cable S.L.U.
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
#    * Neither the name of Virtual Cable S.L.U. nor the names of its contributors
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
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import collections.abc
import typing

from uds import models
from uds.core.types.rest.api import ODataParams
from uds.core.types.states import State
from uds.core.util import ui as ui_utils
from uds.REST.methods.services_pools import ServicesPools

from tests.fixtures import services as services_fixtures
from tests.utils import rest

COMPUTED_SORT_FIELDS: typing.Final[list[str]] = [
    "user_services_count",
    "user_services_in_preparation",
    "pool_group_name",
    "parent",
]


def _user_services(pool: models.ServicePool) -> int:
    return models.UserService.objects.filter(deployed_service=pool).exclude(state__in=State.INFO_STATES).count()


def _in_preparation(pool: models.ServicePool) -> int:
    return models.UserService.objects.filter(deployed_service=pool, state=State.PREPARING).count()


def _pool_group_name(pool: models.ServicePool) -> tuple[bool, str]:
    group = pool.servicesPoolGroup
    return (group is not None, group.name if group else "")


def _parent(pool: models.ServicePool) -> str:
    return pool.service.name


SORT_KEYS: typing.Final[dict[str, collections.abc.Callable[[models.ServicePool], typing.Any]]] = {
    "user_services_count": _user_services,
    "user_services_in_preparation": _in_preparation,
    "pool_group_name": _pool_group_name,
    "parent": _parent,
}


class ServicePoolSortFieldsTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()
        self._make_the_computed_columns_differ()

    def _make_the_computed_columns_differ(self) -> None:
        busy, preparing, grouped = list(models.ServicePool.objects.order_by("pk")[:3])
        for _ in range(3):
            services_fixtures.create_db_userservice(busy, services_fixtures.create_db_publication(busy))
        for _ in range(2):
            services_fixtures.create_db_userservice(
                preparing, services_fixtures.create_db_publication(preparing)
            ).set_state(State.PREPARING)
        grouped.servicesPoolGroup = services_fixtures.create_db_servicepool_group()
        grouped.save()

    def _list(self, orderby: str, **paging: int) -> list[str]:
        params: dict[str, typing.Any] = {"$orderby": orderby, **{f"${k}": v for k, v in paging.items()}}
        response = self.client.get(self.client.compose_rest_url("servicespools"), params)
        self.assertEqual(response.status_code, 200, response.content)
        return [pool["id"] for pool in response.json()]

    def _expected(self, pool_ids: list[str], field: str, descending: bool) -> list[str]:
        pools = list(models.ServicePool.objects.filter(uuid__in=pool_ids).order_by("pk"))
        pools.sort(key=SORT_KEYS[field], reverse=descending)  # stable: ties keep the pk order
        return [pool.uuid for pool in pools]

    def _declared_sort_fields(self) -> list[str]:
        return self.client.rest_get("servicespools/tableinfo").json()["sort_fields"]

    def test_table_info_declares_the_computed_columns_as_sortable(self) -> None:
        self.assertEqual(self._declared_sort_fields(), COMPUTED_SORT_FIELDS)

    def test_table_info_keeps_computed_columns_out_of_the_filter(self) -> None:
        table_info = self.client.rest_get("servicespools/tableinfo").json()

        self.assertFalse(set(table_info["filter_fields"]) & set(table_info["sort_fields"]))

    def test_every_declared_sort_field_orders_the_pools_with_a_pk_tiebreak(self) -> None:
        for field in self._declared_sort_fields():
            for direction in ("asc", "desc"):
                with self.subTest(field=field, direction=direction):
                    listed = self._list(f"{field} {direction}")
                    self.assertEqual(listed, self._expected(listed, field, direction == "desc"))

    def test_pages_of_a_computed_order_neither_repeat_nor_skip_pools(self) -> None:
        everything = self._list("user_services_count desc")
        paged: list[str] = []
        for skip in range(0, len(everything), 2):
            paged += self._list("user_services_count desc", top=2, skip=skip)

        self.assertEqual(paged, everything)

    def test_every_computed_order_ends_on_pk(self) -> None:
        # SQLite returns ties in insertion order anyway: only the query shows the tiebreak
        for field in COMPUTED_SORT_FIELDS:
            for direction in ("asc", "desc"):
                with self.subTest(field=field, direction=direction):
                    handler = object.__new__(ServicesPools)
                    typing.cast(typing.Any, handler)._odata = ODataParams.from_dict(
                        {"$orderby": f"{field} {direction}"}
                    )
                    ordered = handler.apply_sort(models.ServicePool.objects.all())

                    self.assertEqual(typing.cast(typing.Any, ordered).query.order_by[-1], "pk")

    def test_orderby_accepts_a_sort_field_that_is_not_rendered(self) -> None:
        handler = object.__new__(ServicesPools)
        typing.cast(typing.Any, handler).TABLE = (
            ui_utils.TableBuilder("pools")
            .text_column(name="name", title="Name")
            .with_filter_fields("name")
            .with_sort_fields("computed_only")
            .build()
        )

        allowed = handler.odata_orderby_allowed_fields()

        self.assertIsNotNone(allowed)
        self.assertIn("computed_only", typing.cast(collections.abc.Set[str], allowed))
