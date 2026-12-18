#
# Copyright (c) 2012-2023 Virtual Cable S.L.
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
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""
"""
Author: Adolfo Gómez, dkmaster at dkmon dot com
Author: Andres Schumann, aschumann at virtualcable dot es
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

# DEFAULT_PORT = 8006

import datetime
import typing

from uds.core import consts

from . import types

# OAuth tokens issued by Openshift last much longer (24h by default), but we prefer to
# renew ours often enough to not have to care about the cluster's configured lifetime
TOKEN_VALIDITY: typing.Final[datetime.timedelta] = datetime.timedelta(minutes=30)

CACHE_DURATION: typing.Final[int] = consts.cache.DEFAULT_CACHE_TIMEOUT
CACHE_INFO_DURATION: typing.Final[int] = consts.cache.SHORT_CACHE_TIMEOUT
CACHE_VM_INFO_DURATION: typing.Final[int] = consts.cache.SHORTEST_CACHE_TIMEOUT
# Cache duration is 3 minutes, so this is 60 mins * 24 = 1 day (default)
CACHE_DURATION_LONG: typing.Final[int] = consts.cache.EXTREME_CACHE_TIMEOUT

MAX_ITEMS_PER_REQUEST: typing.Final[int] = 25  # Max instances per request
MAX_STATUS_MESSAGE_LENGTH: typing.Final[int] = 200
# Total attempts at a write that the API refuses because the VM changed since it was read
MAX_UPDATE_ATTEMPTS: typing.Final[int] = 3

# KubeVirt states that do not clear by themselves, so a start fails on them. Image pulls, crash loops and
# unschedulable VMs can clear while waiting, so they are waited for within the check limit
START_FAILURE_STATES: typing.Final[frozenset[types.State]] = frozenset(
    {
        types.State.ERROR_PVC_NOT_FOUND,
        types.State.DATA_VOLUME_ERROR,
    }
)
# Checks in a row that a start may be refused while the VM stays off: about two minutes at the checker interval
MAX_REFUSED_STARTS: typing.Final[int] = 30
# Checks in a row that a stop may be refused before its VM is released: about two minutes
MAX_REFUSED_STOPS: typing.Final[int] = 30
