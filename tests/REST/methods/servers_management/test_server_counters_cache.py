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
The hourly figures of a server reach the charts some time after the server
starts reporting. An answer asked before that has nothing in it.

Reference: src/uds/REST/methods/servers_management.py

Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

from uds import models
from uds.core import types
from uds.core.util.model import sql_now
from uds.REST.methods import servers_management

from ....utils.test import UDSTestCase

HOUR = models.StatsCountersAccum.IntervalType.HOUR
MEMORY = types.stats.CounterType.MEMORY
USED_MEMORY = 60


class ServerCountersCacheTest(UDSTestCase):
    def setUp(self) -> None:
        super().setUp()
        servers_management.cache.clear()
        self.server = models.Server.objects.create(
            register_username="user",
            register_ip="127.0.0.1",
            ip="127.0.0.1",
            hostname="server",
            stamp=sql_now(),
        )

    def _record_last_hour(self) -> None:
        this_hour = int(sql_now().replace(minute=0, second=0, microsecond=0).timestamp())
        models.StatsCountersAccum.objects.create(
            owner_id=self.server.id,
            owner_type=types.stats.CounterOwnerType.SERVER,
            counter_type=MEMORY,
            interval_type=HOUR,
            stamp=this_hour - HOUR.seconds(),
            v_count=1,
            v_sum=USED_MEMORY,
            v_max=USED_MEMORY,
            v_min=USED_MEMORY,
        )

    def _charted_values(self) -> set[int]:
        return {
            point["value"]
            for point in servers_management.get_server_counters(self.server, MEMORY, since_days=1)
        }

    def test_figures_recorded_after_an_empty_answer_are_charted(self) -> None:
        self.assertEqual(self._charted_values(), {0})

        self._record_last_hour()

        self.assertIn(USED_MEMORY, self._charted_values())

    def test_answer_with_figures_is_kept(self) -> None:
        self._record_last_hour()
        self._charted_values()

        models.StatsCountersAccum.objects.all().delete()

        self.assertIn(USED_MEMORY, self._charted_values())
