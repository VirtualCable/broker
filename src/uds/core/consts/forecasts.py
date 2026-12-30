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
# CAUSED AND ON THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""
Constants for the usage forecasting subsystem.

Author: Adolfo Gómez, dkmaster at dkmon dot com
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import typing

# Number of weeks of historical data used by default to build profiles
TRAINING_WEEKS: typing.Final[int] = 8

# Minimum samples per (day-of-week, hour) cell to consider it reliable
MIN_SAMPLES_PER_CELL: typing.Final[int] = 5

# Relative deviation above which the recent pattern is considered "broken"
# (holidays, policy change, outage). Used by callers to compare against the
# float returned by predictor.detect_anomaly().
ANOMALY_THRESHOLD: typing.Final[float] = 0.5

# Linear recency bias for weighted mean (0 = uniform, 1 = last sample weighs 2x)
RECENCY_BIAS: typing.Final[float] = 0.5

# Number of (day-of-week, hour) cells in a week
CELLS_IN_WEEK: typing.Final[int] = 7 * 24

# Cache owner and TTL for get_profile() cached profiles
PROFILE_CACHE_OWNER: typing.Final[str] = "uds.predictor"
PROFILE_CACHE_TIMEOUT: typing.Final[int] = 30 * 24 * 3600  # 30 days

# Day bands used by the cache recommendations report: (key, hours of the band).
# Night wraps around midnight, hence the two ranges joined together.
DAY_BANDS: typing.Final[tuple[tuple[str, tuple[int, ...]], ...]] = (
    ("morning", tuple(range(6, 14))),
    ("afternoon", tuple(range(14, 22))),
    ("night", tuple(range(22, 24)) + tuple(range(6))),
)

# Extra services added on top of the observed peak when suggesting a bigger L1 cache
CACHE_HEADROOM: typing.Final[int] = 1

# Minimum span of history (in days) required to fit the annual component.
# Below this, the harmonic fit overfits the series instead of describing it.
MIN_DAYS_FOR_ANNUAL_FIT: typing.Final[int] = 180

# Order of the yearly harmonics (sin/cos pairs) of the annual component
ANNUAL_HARMONICS: typing.Final[int] = 2

# Bounds the annual factor is clamped to, so a bad fit can never wreck a forecast
ANNUAL_FACTOR_MIN: typing.Final[float] = 0.5
ANNUAL_FACTOR_MAX: typing.Final[float] = 2.0

# ------------------------------------------------------------- saturation

# Default / maximum horizon (hours) of the saturation forecast window. The REST
# layer clamps the requested hours between 1 and SATURATION_FORECAST_HOURS_MAX.
SATURATION_FORECAST_HOURS_DEFAULT: typing.Final[int] = 72
SATURATION_FORECAST_HOURS_MAX: typing.Final[int] = 168

# Beyond this many days, a projected saturation date is not reported (the
# extrapolation is not trustworthy that far out; the status becomes
# GROWING_BEYOND_HORIZON with a null date).
SATURATION_MAX_HORIZON_DAYS: typing.Final[int] = 365

# Absolute daily growth (percent or units) at or below which a growing series
# is considered flat: "it will not saturate at the current pace".
SATURATION_STABLE_SLOPE_EPS: typing.Final[float] = 0.01

# Profile confidence below which a saturation projection is not trusted: the
# metric is reported as UNRELIABLE (current values are still exposed, but no
# future date).
SATURATION_MIN_CONFIDENCE: typing.Final[float] = 0.5

# Recent window (days) checked for a broken weekly pattern before projecting
# a future saturation date (uses ANOMALY_THRESHOLD).
SATURATION_ANOMALY_WINDOW_DAYS: typing.Final[int] = 7

# Default saturation thresholds (percentages or units), overridable through
# the "Stats" section of the global config. Load is the weighted composite
# (0..100) of cpu/memory/users from the server group weights.
SATURATION_LOAD_DEFAULT: typing.Final[int] = 85
SATURATION_DISK_DEFAULT: typing.Final[int] = 95
# 0 means "fall back to the group's weights.max_expected_users"
SATURATION_USERS_DEFAULT: typing.Final[int] = 0
# 0 means disabled (not projected at all)
SATURATION_CONNECTIONS_DEFAULT: typing.Final[int] = 0

# TTL for the cached server/group saturation computations (the underlying
# profiles are cached separately by get_profile)
SATURATION_CACHE_TIMEOUT: typing.Final[int] = 6 * 3600  # 6 hours

# Share of a service pool's maximum capacity that the daily peak of assigned user
# services has to reach for the day to count as full (dashboard "days full").
POOL_FULL_THRESHOLD: typing.Final[float] = 0.9
