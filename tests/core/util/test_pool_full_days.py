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
Tests for the days-full figures of the dashboard (``uds.core.util.stats.pool_full_days``).

Author: Andres Schumann, aschumann at virtualcable dot es
"""

from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext

from uds import models
from uds.core import consts, types
from uds.core.util.stats import pool_full_days

from ...fixtures import services as services_fixtures
from ...utils.test import UDSTestCase

DAY = models.StatsCountersAccum.IntervalType.DAY
HOUR = models.StatsCountersAccum.IntervalType.HOUR
ASSIGNED = types.stats.CounterType.ASSIGNED
INUSE = types.stats.CounterType.INUSE
SERVICE_POOL = types.stats.CounterOwnerType.SERVICEPOOL
SERVER = types.stats.CounterOwnerType.SERVER

# Stamps are DAY-aligned: LAST_CLOSED_END is where today starts, so the last
# closed day is the one that ends there. NOW is inside the day in progress.
LAST_CLOSED_END = 20_000 * 86_400
NOW = LAST_CLOSED_END + 5 * 3_600
PERIOD = 30


def _closed_day(back: int) -> int:
    """DAY stamp of the closed day ``back`` days ago (1 is yesterday)."""
    return LAST_CLOSED_END - (back - 1) * 86_400


def _store(
    rows: list[tuple[int, int]],
    *,
    owner_id: int,
    owner_type: int = SERVICE_POOL,
    counter_type: int = ASSIGNED,
    interval: int = DAY,
) -> None:
    models.StatsCountersAccum.objects.bulk_create(
        models.StatsCountersAccum(
            owner_type=owner_type,
            owner_id=owner_id,
            counter_type=counter_type,
            interval_type=interval,
            stamp=stamp,
            v_count=1,
            v_sum=3 * peak,  # a sum, not the peak: counting on it must not pass
            v_min=0,
            v_max=peak,
        )
        for stamp, peak in rows
    )


class _LimitFromDatabase:
    """Service instance whose limit costs a query on each read, as the machines service does."""

    @property
    def userservices_limit(self) -> int:
        models.Server.objects.count()
        return 10


class PoolFullDaysTest(UDSTestCase):
    def setUp(self) -> None:
        super().setUp()
        clock = mock.patch.object(pool_full_days, "sql_stamp_seconds", return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        self.service = services_fixtures.create_db_service(services_fixtures.create_db_provider())

    def _pool(self, max_srvs: int) -> models.ServicePool:
        pool = services_fixtures.create_db_servicepool(self.service)
        pool.max_srvs = max_srvs
        pool.save()
        return pool

    def _rows(self) -> dict[str, dict[str, object]]:
        return {row["pool"]: row for row in pool_full_days.full_days_per_pool(PERIOD)}

    def test_counts_closed_days_at_or_over_ninety_percent(self) -> None:
        pool = self._pool(max_srvs=10)
        _store(
            [(_closed_day(1), 9), (_closed_day(2), 8), (_closed_day(3), 10), (_closed_day(4), 12)],
            owner_id=pool.id,
        )

        row = self._rows()[pool.name]

        self.assertEqual((row["full"], row["days"]), (3, PERIOD))

    def test_threshold_is_exact_at_ninety_percent(self) -> None:
        pool = self._pool(max_srvs=20)
        _store([(_closed_day(1), 18), (_closed_day(2), 17)], owner_id=pool.id)

        self.assertEqual(self._rows()[pool.name]["full"], 1)

    def test_only_closed_days_inside_the_period_count(self) -> None:
        pool = self._pool(max_srvs=10)
        _store(
            [
                (LAST_CLOSED_END + 86_400, 10),  # today, still in progress
                (_closed_day(1), 3),  # yesterday: not full, though its sum is 9
                (_closed_day(2), 10),  # two days ago
                (_closed_day(PERIOD + 1), 10),  # one day before the period
            ],
            owner_id=pool.id,
        )

        self.assertEqual(self._rows()[pool.name]["full"], 1)

    def test_oldest_day_of_the_period_counts(self) -> None:
        pool = self._pool(max_srvs=10)
        _store([(_closed_day(PERIOD), 10), (_closed_day(PERIOD + 1), 10)], owner_id=pool.id)

        self.assertEqual(self._rows()[pool.name]["full"], 1)

    def test_hourly_rows_and_other_owners_or_counters_do_not_count(self) -> None:
        pool = self._pool(max_srvs=10)
        _store([(_closed_day(1), 10)], owner_id=pool.id, interval=HOUR)
        _store([(_closed_day(2), 10)], owner_id=pool.id, owner_type=SERVER)
        _store([(_closed_day(3), 10)], owner_id=pool.id, counter_type=INUSE)

        self.assertEqual(self._rows()[pool.name]["full"], 0)

    def test_pool_without_rows_has_zero_full_days_out_of_the_period(self) -> None:
        pool = self._pool(max_srvs=10)

        row = self._rows()[pool.name]

        self.assertEqual((row["full"], row["days"]), (0, PERIOD))

    def test_pool_without_limit_has_no_count_and_comes_last(self) -> None:
        limited = self._pool(max_srvs=10)
        unlimited = self._pool(max_srvs=10)
        _store([(_closed_day(1), 10)], owner_id=limited.id)
        _store([(_closed_day(1), 10)], owner_id=unlimited.id)

        def get_max(pool: models.ServicePool) -> int:
            return consts.UNLIMITED if pool.id == unlimited.id else pool.max_srvs

        with mock.patch.object(models.ServicePool, "get_max", autospec=True, side_effect=get_max):
            rows = pool_full_days.full_days_per_pool(PERIOD)

        self.assertEqual(
            rows,
            [
                {"pool": limited.name, "full": 1, "days": PERIOD},
                {"pool": unlimited.name, "full": None, "days": None},
            ],
        )

    def test_zero_limit_counts_as_no_limit(self) -> None:
        empty = self._pool(max_srvs=10)
        limited = self._pool(max_srvs=10)
        _store([(_closed_day(1), 10)], owner_id=empty.id)
        _store([(_closed_day(1), 10)], owner_id=limited.id)

        def get_max(pool: models.ServicePool) -> int:
            return 0 if pool.id == empty.id else pool.max_srvs

        with mock.patch.object(models.ServicePool, "get_max", autospec=True, side_effect=get_max):
            rows = pool_full_days.full_days_per_pool(PERIOD)

        self.assertEqual(
            rows,
            [
                {"pool": limited.name, "full": 1, "days": PERIOD},
                {"pool": empty.name, "full": None, "days": None},
            ],
        )

    def test_most_full_days_first_then_by_name(self) -> None:
        most = self._pool(max_srvs=10)
        first_tie = self._pool(max_srvs=10)
        second_tie = self._pool(max_srvs=10)
        _store([(_closed_day(n), 10) for n in (1, 2, 3)], owner_id=most.id)
        _store([(_closed_day(1), 10)], owner_id=first_tie.id)
        _store([(_closed_day(2), 10)], owner_id=second_tie.id)

        names = [row["pool"] for row in pool_full_days.full_days_per_pool(PERIOD)]

        self.assertEqual(names, [most.name, *sorted([first_tie.name, second_tie.name])])

    def test_pool_without_maximum_counts_against_its_service_limit(self) -> None:
        pool = self._pool(max_srvs=0)
        _store([(_closed_day(1), 9)], owner_id=pool.id)

        with mock.patch.object(models.Service, "get_instance", return_value=_LimitFromDatabase()):
            row = self._rows()[pool.name]

        self.assertEqual(row["full"], 1)

    def test_queries_do_not_grow_with_the_number_of_pools(self) -> None:
        self._pool(max_srvs=10)
        self._pool(max_srvs=0)
        with mock.patch.object(models.Service, "get_instance", return_value=_LimitFromDatabase()):
            with CaptureQueriesContext(connection) as few:
                pool_full_days.full_days_per_pool(PERIOD)
            for _ in range(5):
                pool = self._pool(max_srvs=0)
                _store([(_closed_day(1), 10)], owner_id=pool.id)
            with CaptureQueriesContext(connection) as many:
                pool_full_days.full_days_per_pool(PERIOD)

        self.assertEqual(len(many.captured_queries), len(few.captured_queries))
        self.assertEqual(len(many.captured_queries), 3, "pools, DAY rows and one limit read")
