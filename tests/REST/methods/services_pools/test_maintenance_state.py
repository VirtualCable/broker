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
Visual states of a service pool whose provider is in maintenance mode.

A pool in maintenance reports the visual state MAINTENANCE ("Y"), but a
*locked* pool in maintenance must report MAINTENANCE_LOCKED ("N") so API
clients (and the admin GUI) can still tell it is locked and treat it as such.
The stored state in DB never changes: both are presentation-only states.

Reference: src/uds/REST/methods/services_pools.py (get_item)

Author: Adolfo Gómez, dkmaster at dkmon dot com
"""

import typing

from uds import models
from uds.core.types.states import State

from ....fixtures import services as services_fixtures
from ....utils import rest


class MaintenanceStateTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()
        service = services_fixtures.create_db_service(self.provider, use_caching_version=True)
        self.pool = services_fixtures.create_db_servicepool(
            service, services_fixtures.create_db_osmanager(), []
        )

    def _set_maintenance(self, enabled: bool) -> None:
        models.Provider.objects.filter(uuid=self.provider.uuid).update(maintenance_mode=enabled)

    def _lock_pool(self, locked: bool) -> None:
        models.ServicePool.objects.filter(uuid=self.pool.uuid).update(
            state=State.LOCKED if locked else State.ACTIVE
        )

    def _get_state(self) -> str:
        response = self.client.rest_get(f"servicespools/{self.pool.uuid}")
        self.assertEqual(response.status_code, 200, response.content)
        return typing.cast(str, response.json()["state"])

    def test_active_pool_in_maintenance_reports_maintenance(self) -> None:
        self._set_maintenance(True)

        self.assertEqual(self._get_state(), State.MAINTENANCE)

    def test_locked_pool_in_maintenance_reports_maintenance_locked(self) -> None:
        self._lock_pool(True)
        self._set_maintenance(True)

        self.assertEqual(self._get_state(), State.MAINTENANCE_LOCKED)
        # Visual only: the stored state is still LOCKED
        self.assertEqual(models.ServicePool.objects.get(uuid=self.pool.uuid).state, State.LOCKED)

    def test_locked_pool_not_in_maintenance_reports_locked(self) -> None:
        self._lock_pool(True)

        self.assertEqual(self._get_state(), State.LOCKED)

    def test_active_pool_not_in_maintenance_reports_active(self) -> None:
        self.assertEqual(self._get_state(), State.ACTIVE)

    def test_overview_also_reports_maintenance_locked(self) -> None:
        self._lock_pool(True)
        self._set_maintenance(True)

        response = self.client.rest_get("servicespools/overview")
        self.assertEqual(response.status_code, 200, response.content)
        item = next(p for p in response.json() if p["id"] == self.pool.uuid)
        self.assertEqual(item["state"], State.MAINTENANCE_LOCKED)

    def test_maintenance_locked_has_a_translation(self) -> None:
        # The table "state" column maps codes through State.literals_dict(),
        # so the new visual state must be present there
        self.assertIn(State.MAINTENANCE_LOCKED, State.literals_dict())
