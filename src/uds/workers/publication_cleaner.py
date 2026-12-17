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
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""
Author: Adolfo Gómez, dkmaster at dkmon dot com
"""

import logging
import typing

from datetime import datetime
from datetime import timedelta

from uds.core.exceptions.services import PublishException
from uds.core.jobs import Job
from uds.core.managers import publication_manager
from uds.core.types.states import State
from uds.core.util import log
from uds.core.util.config import GlobalConfig
from uds.core.util.model import sql_now
from uds.models import ServicePoolPublication

logger: logging.Logger = logging.getLogger(__name__)


class PublicationInfoItemsCleaner(Job):
    friendly_name = "Publications Info Cleaner"

    @typing.override
    def next_execution_delay(self) -> int:
        return GlobalConfig.CLEANUP_CHECK.as_int()

    @typing.override
    def run(self) -> None:
        remove_since = sql_now() - timedelta(seconds=GlobalConfig.KEEP_INFO_TIME.as_int(True))
        ServicePoolPublication.objects.filter(state__in=State.INFO_STATES, state_date__lt=remove_since).delete()


class PublicationCleaner(Job):
    friendly_name = "Publication Cleaner"

    @typing.override
    def next_execution_delay(self) -> int:
        return GlobalConfig.REMOVAL_CHECK.as_int()

    @staticmethod
    def _clean_stale_services(removable: ServicePoolPublication, stale_since: datetime) -> None:
        """
        A removable publication older than twice the session expire time should have no live
        user services left. If it still has them (e.g. a database failure left the cleanup
        half-done), they are stale: force their removal so the publication can be unpublished.
        Without this, the publication would block forever on "services in process".
        """
        if removable.state_date >= stale_since:
            return
        # Only "live" services: those already removing/canceling are in course and
        # will reach info states on their own, don't interfere with them
        stale_services = removable.userServices.filter(state__in=State.VALID_STATES)
        if not stale_services.exists():
            return
        logger.warning(
            "Publication %s has been removable for more than twice the session expire time "
            "and still has %d live user services. Forcing their removal",
            removable,
            stale_services.count(),
        )
        for user_service in stale_services:
            try:
                if user_service.is_preparing():
                    # Same as mark_old_userservices_as_removable does with preparing items
                    user_service.cancel()
                else:
                    # Same flow as the session timeout cleaner: mark as not in use and
                    # removable, so UserServiceRemover destroys them with provider checks
                    user_service.set_in_use(False)
                    user_service.log(
                        "Service marked as removable: stale publication cleanup",
                        log.LogLevel.WARNING,
                    )
                    user_service.set_state(State.REMOVABLE)
            except Exception:
                logger.exception("Error forcing removal of stale user service %s", user_service)

    @typing.override
    def run(self) -> None:
        stale_since = sql_now() - timedelta(hours=GlobalConfig.SESSION_EXPIRE_TIME.as_int(True) * 2)
        removables = ServicePoolPublication.objects.filter(
            state=State.REMOVABLE,
            deployed_service__service__provider__maintenance_mode=False,
        )
        for removable in removables:
            self._clean_stale_services(removable, stale_since)
            try:
                publication_manager().unpublish(removable)
            except PublishException:  # Can say that it cant be removed right now
                logger.debug("Delaying removal")
