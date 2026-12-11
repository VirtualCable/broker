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
The service pools table declares its computed columns as filter fields.

The admin filter box and the column sort send ``$filter`` and ``$orderby`` to the
list endpoint, so every declared field has to answer there and match what the table
shows.

Author: Andres Schumann, aschumann at virtualcable dot es
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import typing

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.translation import gettext

from uds import models
from uds.core.types.rest.api import ODataParams
from uds.core.types.states import State
from uds.REST.methods.services_pools import ServicesPools

from tests.fixtures import services as services_fixtures
from tests.utils import rest

COMPUTED_FILTER_FIELDS: typing.Final[tuple[str, ...]] = (
    "user_services_count",
    "user_services_in_preparation",
    "pool_group_name",
    "parent",
)
COMPUTED_SORT_FIELDS: typing.Final[tuple[str, ...]] = (*COMPUTED_FILTER_FIELDS, "usage")
DECLARED_FILTER_FIELDS: typing.Final[list[str]] = ["name", "state", *COMPUTED_FILTER_FIELDS]


def _quoted(value: str) -> str:
    return value.replace("'", "''")


class ServicePoolFilterFieldsTest(rest.test.RESTTestCase):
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
        grouped.servicesPoolGroup.name = "Aardvark group"  # sorts before the "Default" label
        grouped.servicesPoolGroup.save()
        grouped.save()
        preparing.servicesPoolGroup = services_fixtures.create_db_servicepool_group()
        preparing.servicesPoolGroup.name = "Zebra group"  # sorts after it: NULLS LAST engines need this too
        preparing.servicesPoolGroup.save()
        preparing.save()

    def _list(self, params: dict[str, str] | None = None) -> list[dict[str, typing.Any]]:
        response = self.client.rest_get("servicespools", params or {})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _ids(self, params: dict[str, str]) -> set[str]:
        return {pool["id"] for pool in self._list(params)}

    def test_table_declares_the_computed_columns_as_filter_fields(self) -> None:
        table_info = self.client.rest_get("servicespools/tableinfo").json()

        self.assertEqual(table_info["filter_fields"], DECLARED_FILTER_FIELDS)

    def test_every_declared_filter_field_answers_filter_and_sort(self) -> None:
        for field in DECLARED_FILTER_FIELDS:
            with self.subTest(field=field):
                self._list({"$filter": f"contains({field}, 'no-such-value')"})
                self._list({"$orderby": field})

    def test_filter_matches_the_value_the_table_shows(self) -> None:
        shown = self._list()
        for field in COMPUTED_FILTER_FIELDS:
            for needle in {str(pool[field]) for pool in shown}:
                with self.subTest(field=field, needle=needle):
                    expected = {pool["id"] for pool in shown if needle.lower() in str(pool[field]).lower()}

                    self.assertEqual(
                        self._ids({"$filter": f"contains({field}, '{_quoted(needle)}')"}),
                        expected,
                    )

    def test_default_group_filter_finds_the_pools_without_a_group(self) -> None:
        ungrouped = {
            str(pool_uuid)
            for pool_uuid in models.ServicePool.objects.filter(servicesPoolGroup=None).values_list(
                "uuid", flat=True
            )
        }
        default_name = _quoted(gettext("Default"))

        self.assertTrue(ungrouped)
        self.assertTrue(ungrouped <= self._ids({"$filter": f"contains(pool_group_name, '{default_name}')"}))

    def test_global_filter_combines_with_a_computed_order(self) -> None:
        busy = next(pool for pool in self._list() if pool["user_services_count"] > 0)
        needle = _quoted(str(busy["parent"]))
        global_filter = " or ".join(f"contains({field}, '{needle}')" for field in DECLARED_FILTER_FIELDS)

        listed = self._list({"$filter": global_filter, "$orderby": "user_services_count desc"})

        self.assertIn(busy["id"], [pool["id"] for pool in listed])
        counts = [pool["user_services_count"] for pool in listed]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_global_filter_stays_out_of_having(self) -> None:
        # SQLite answers a $filter moved to HAVING; MariaDB rejects it with error 1054.
        global_filter = " or ".join(f"contains({field}, 'a')" for field in DECLARED_FILTER_FIELDS)

        with CaptureQueriesContext(connection) as queries:
            self._list({"$filter": global_filter})

        self.assertEqual([query["sql"] for query in queries if "HAVING" in query["sql"]], [])

    def test_pool_group_order_follows_the_name_the_table_shows(self) -> None:
        names = [pool["pool_group_name"] for pool in self._list({"$orderby": "pool_group_name asc"})]

        self.assertEqual(names, sorted(names))

    def test_every_computed_order_ends_on_the_pk(self) -> None:
        for field in COMPUTED_SORT_FIELDS:
            for direction in ("asc", "desc"):
                with self.subTest(field=field, direction=direction):
                    handler = typing.cast(typing.Any, object.__new__(ServicesPools))
                    handler._odata = ODataParams.from_dict({"$orderby": f"{field} {direction}"})

                    ordered = handler.apply_sort(models.ServicePool.objects.all())

                    self.assertEqual(typing.cast(typing.Any, ordered).query.order_by[-1], "pk")

    def test_pages_of_a_computed_order_cover_every_pool_once(self) -> None:
        # Sanity check only: SQLite keeps ties in insertion order, so the pk tiebreak
        # is asserted in test_every_computed_order_ends_on_the_pk.
        order = {"$orderby": "user_services_count desc"}
        everything = [pool["id"] for pool in self._list(order)]

        paged: list[str] = []
        for skip in range(0, len(everything), 2):
            paged += [pool["id"] for pool in self._list({**order, "$top": "2", "$skip": str(skip)})]

        self.assertEqual(paged, everything)
