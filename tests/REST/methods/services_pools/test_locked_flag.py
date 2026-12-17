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
Service pool item: ``locked`` tells a LOCKED pool apart from ``state``.

``state`` shows ``M`` while the pool's provider is in maintenance, which hides
LOCKED. ``locked`` keeps the pool's own state in every case.

Author: Andres Schumann, aschumann at virtualcable dot es
"""

import typing

from uds.core import types
from uds.core.types.states import State
from uds.REST.methods.services_pools import ServicesPools

from ....fixtures import services as services_fixtures
from ....utils import rest


class ServicePoolLockedFlagTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()
        service = services_fixtures.create_db_service(self.provider)
        osmanager = services_fixtures.create_db_osmanager()
        self.pool = services_fixtures.create_db_servicepool(service, osmanager, self.groups)

    def _overview_item(self) -> dict[str, typing.Any]:
        return next(
            p for p in self.client.rest_get("servicespools/overview").json() if p["id"] == self.pool.uuid
        )

    def test_active_pool_is_not_locked(self) -> None:
        item = self.client.rest_get(f"servicespools/{self.pool.uuid}").json()
        self.assertIs(item["locked"], False)
        self.assertEqual(item["state"], State.ACTIVE)

    def test_locked_pool_is_locked(self) -> None:
        self.pool.state = State.LOCKED
        self.pool.save()
        item = self.client.rest_get(f"servicespools/{self.pool.uuid}").json()
        self.assertIs(item["locked"], True)
        self.assertEqual(item["state"], State.LOCKED)

    def test_locked_is_an_optional_boolean_in_the_item_schema(self) -> None:
        schema = ServicesPools.api_components().schemas["ServicePoolItem"]
        assert isinstance(schema, types.rest.api.Schema)
        self.assertEqual(schema.properties["locked"].type, "boolean")
        self.assertNotIn("locked", schema.required)

    def test_active_pool_in_maintenance_is_not_locked(self) -> None:
        self.provider.maintenance_mode = True
        self.provider.save()
        item = self._overview_item()
        self.assertIs(item["locked"], False)
        self.assertEqual(item["state"], State.MAINTENANCE)

    def test_locked_pool_in_maintenance_keeps_locked_and_state_shows_maintenance(self) -> None:
        self.pool.state = State.LOCKED
        self.pool.save()
        self.provider.maintenance_mode = True
        self.provider.save()
        item = self._overview_item()
        self.assertIs(item["locked"], True)
        self.assertEqual(item["state"], State.MAINTENANCE)
