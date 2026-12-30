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
Days each service pool spent full, for the dashboard.

A closed day counts as full for a pool when the peak of its ASSIGNED user
services reached ``consts.forecasts.POOL_FULL_THRESHOLD`` of the pool's maximum
capacity. The daily peaks come from the DAY rows of ``StatsCountersAccum``: the
whole period is read with one query, whatever its length, and the raw and hourly
counters are not read.

A DAY row is stamped with the end of its interval, and the day in progress has no
row yet. The last closed day is therefore the one that ends where today starts,
measured with ``sql_stamp_seconds`` (the clock the accumulator buckets with).

Author: Andres Schumann, aschumann at virtualcable dot es
"""

import typing

from django.db.models import Max

from uds import models
from uds.core import consts, types
from uds.core.util.model import sql_stamp_seconds

DAY_SECONDS: typing.Final[int] = models.StatsCountersAccum.IntervalType.DAY.seconds()


def full_days_per_pool(days: int) -> list[dict[str, typing.Any]]:
    """
    One row per service pool, over the last ``days`` closed days.

    Limited pools come first, the ones with more full days first. Pools without a
    limit come last, with ``full`` and ``days`` set to None.
    """
    last_closed_end = last_closed_end_stamp()
    peaks = _daily_peaks(since=last_closed_end - days * DAY_SECONDS, until=last_closed_end)
    service_limits: dict[int, int] = {}
    limited: list[dict[str, typing.Any]] = []
    unlimited: list[dict[str, typing.Any]] = []
    for pool in models.ServicePool.objects.select_related("service__provider").order_by("name"):
        limit = _pool_limit(pool, service_limits)
        # 0 means there is no capacity to fill (no machines behind the pool): nothing to count against.
        if limit in (consts.UNLIMITED, 0):
            unlimited.append({"pool": pool.name, "full": None, "days": None})
            continue
        threshold = limit * consts.forecasts.POOL_FULL_THRESHOLD
        full = sum(1 for peak in peaks.get(pool.id, []) if peak >= threshold)
        limited.append({"pool": pool.name, "full": full, "days": days})
    limited.sort(key=lambda row: (-row["full"], row["pool"]))
    unlimited.sort(key=lambda row: row["pool"])
    return limited + unlimited


def last_closed_end_stamp() -> int:
    """Stamp where the last closed day ends, on the clock the DAY rows are bucketed with."""
    now = sql_stamp_seconds()
    return now - now % DAY_SECONDS


def _pool_limit(pool: models.ServicePool, service_limits: dict[int, int]) -> int:
    """
    ``pool.get_max()``, read once per service for the pools that take the limit of
    their service (max_srvs 0): reading it can cost a query, and the pools of a
    service share it.
    """
    if pool.max_srvs != 0:
        return pool.get_max()
    if pool.service_id not in service_limits:
        service_limits[pool.service_id] = pool.get_max()
    return service_limits[pool.service_id]


def _daily_peaks(since: int, until: int) -> dict[int, list[int]]:
    """Daily peak of assigned user services of each service pool, for the DAY rows stamped in (since, until]."""
    rows = (
        models.StatsCountersAccum.objects.filter(
            owner_type=types.stats.CounterOwnerType.SERVICEPOOL,
            counter_type=types.stats.CounterType.ASSIGNED,
            interval_type=models.StatsCountersAccum.IntervalType.DAY,
            stamp__gt=since,
            stamp__lte=until,
        )
        .order_by()
        .values("owner_id", "stamp")
        .annotate(peak=Max("v_max"))
        .values_list("owner_id", "peak")
    )
    peaks: dict[int, list[int]] = {}
    for owner_id, peak in rows:
        peaks.setdefault(owner_id, []).append(peak)
    return peaks
