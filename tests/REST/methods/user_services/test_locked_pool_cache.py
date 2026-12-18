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
In a locked pool the services of an older publication stay alive while they
are in use. Whoever manages the pool takes them out of the cache, so they stop
counting as cache and the pool builds their replacement.

Reference: src/uds/REST/methods/user_services.py

Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import typing

from uds import models
from uds.core import types
from uds.core.managers.userservice import UserServiceManager
from uds.core.types.states import State

from ....fixtures import services as services_fixtures
from ....utils import rest


class LockedPoolCacheTest(rest.test.RESTTestCase):
    @typing.override
    def setUp(self) -> None:
        super().setUp()
        self.login()
        service = services_fixtures.create_db_service(self.provider, use_caching_version=True)
        self.pool = services_fixtures.create_db_servicepool(
            service, services_fixtures.create_db_osmanager(), []
        )
        self.cached = services_fixtures.create_db_userservice(
            self.pool, services_fixtures.create_db_publication(self.pool), None
        )
        self.cached.cache_level = types.services.CacheLevel.L1
        self.cached.save(update_fields=["cache_level"])

    def _lock_pool(self) -> None:
        self.pool.state = State.LOCKED
        self.pool.save(update_fields=["state"])

    def _cache_url(self) -> str:
        return f"servicespools/{self.pool.uuid}/cache/{self.cached.uuid}"

    def _cache_level(self) -> int:
        return models.UserService.objects.get(uuid=self.cached.uuid).cache_level

    def test_cached_service_of_a_locked_pool_leaves_the_cache(self) -> None:
        self._lock_pool()

        response = self.client.rest_put(self._cache_url(), {"cache_level": types.services.CacheLevel.NONE})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], self.cached.uuid)
        self.assertEqual(self._cache_level(), types.services.CacheLevel.NONE)

    def test_pool_builds_the_replacement_of_a_service_out_of_the_cache(self) -> None:
        self._lock_pool()
        models.ServicePool.objects.filter(uuid=self.pool.uuid).update(
            initial_srvs=1, cache_l1_srvs=1, max_srvs=2
        )
        self.pool.refresh_from_db()
        self.assertFalse(
            UserServiceManager.manager().get_cache_servicepool_stats(self.pool).is_l1_cache_growth_required()
        )

        self.client.rest_put(self._cache_url(), {"cache_level": types.services.CacheLevel.NONE})

        self.assertTrue(
            UserServiceManager.manager().get_cache_servicepool_stats(self.pool).is_l1_cache_growth_required()
        )

    def test_cached_service_stays_in_the_cache_of_an_unlocked_pool(self) -> None:
        response = self.client.rest_put(self._cache_url(), {"cache_level": types.services.CacheLevel.NONE})

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self._cache_level(), types.services.CacheLevel.L1)

    def test_cached_service_cannot_change_to_another_cache_level(self) -> None:
        self._lock_pool()

        response = self.client.rest_put(self._cache_url(), {"cache_level": types.services.CacheLevel.L2})

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self._cache_level(), types.services.CacheLevel.L1)

    def test_service_out_of_the_cache_is_removed_through_the_cache_url(self) -> None:
        self._lock_pool()
        self.client.rest_put(self._cache_url(), {"cache_level": types.services.CacheLevel.NONE})

        response = self.client.rest_delete(self._cache_url())

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(models.UserService.objects.get(uuid=self.cached.uuid).state, State.REMOVABLE)
