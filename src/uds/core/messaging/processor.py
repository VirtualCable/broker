#
# Copyright (c) 2022 Virtual Cable S.L.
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

import datetime
import logging
import time
import typing

from uds.core import consts
from uds.core import types
from uds.core.managers.notifications import NotificationsManager
from uds.core.managers.task import BaseThread
from uds.core.types.notifiers import NotificationGroup
from uds.core.util.model import sql_now
from uds.models import Notification
from uds.models import Notifier

from .config import DO_NOT_REPEAT
from .provider import Notifier as NotificationProviderModule

logger = logging.getLogger(__name__)


def reaches_provider(
    provider_level: int,
    accepts: frozenset[NotificationGroup],
    group: NotificationGroup,
    level: int,
) -> bool:
    # Only logs have a severity. Events (and any group added later) are notified
    # as LogLevel.OTHER, so the minimum level of a notifier must not filter them
    if group not in accepts:
        return False
    return group is not NotificationGroup.LOG or provider_level <= level


# Note that this thread will be running on the scheduler process
class MessageProcessorThread(BaseThread):
    _keep_running: bool = True

    _cached_providers: list[tuple[int, NotificationProviderModule]] | None
    _cached_stamp: float

    def __init__(self) -> None:
        super().__init__()
        self.name = "MessageProcessorThread"
        self._cached_providers = None
        self._cached_stamp = 0.0

    @property
    def providers(self) -> list[tuple[int, NotificationProviderModule]]:
        # If _cached_providers is invalid or _cached_time is older than CACHE_TIMEOUT,
        # we need to refresh it
        if (
            self._cached_providers is None
            or time.time() - self._cached_stamp > consts.cache.SHORT_CACHE_TIMEOUT
        ):
            self._cached_providers = [
                (p.level, p.get_instance()) for p in Notifier.objects.filter(enabled=True)
            ]
            self._cached_stamp = time.time()
        return self._cached_providers

    @typing.override
    def run(self) -> None:
        logger.info("Waiting for local notifications database to be ready...")
        while NotificationsManager.manager().ensure_local_db_exists() is False and self._keep_running:
            time.sleep(1)
        logger.info("Local notifications database is ready, starting notifications processing...")

        # Get a "look" at the DB, and log the notifications number awaiting
        # to be processed
        def notify_awaiting() -> None:
            waiting_notifications = Notification.get_persistent_queryset().count()
            if waiting_notifications > 1024:
                fnc = logger.error
            elif waiting_notifications > 256:
                fnc = logger.warning
            else:
                fnc = logger.info
            fnc("Notifications awaiting processing: %d", waiting_notifications)

        notify_awaiting()

        while self._keep_running:
            # Locate all notifications from "persistent" and try to process them
            # If no notification can be fully resolved, it will be kept in the database
            not_before = sql_now() - datetime.timedelta(seconds=DO_NOT_REPEAT.as_int())
            # Limit to 128 notifications per iteration, to avoid long processing times and memory issues. If there are more, they will be processed in the next iteration.
            for n in Notification.get_persistent_queryset().all()[:128]:
                # Resolve the group of this notification from its kind stored on db.
                # Unknown kinds are treated as LOG (same behavior as before groups existed)
                n_group = NotificationGroup.from_kind(n.group, default=NotificationGroup.LOG)
                # If the group is not repeatable, skip it if a similar notification has been sent recently
                # Similar means that group, identificator and message have been already logged less than
                # DO_NOT_REPEAT seconds ago from last time
                if (
                    not n_group.repeatable
                    and Notification.objects.filter(
                        group=n.group,
                        identificator=n.identificator,
                        message=n.message,
                        stamp__gt=not_before,
                    ).exists()
                ):
                    # Remove it from the persistent db
                    n.delete_persistent()
                    continue
                # Try to insert into Main DB
                notify = not n.processed  # If it was already processed, the only thing left to do is to add to main DB and remove it from persistent
                pk = n.pk
                n.processed = True
                try:
                    # Trick to save it to main DB
                    n.pk = None
                    n.save(using="default")
                    # Delete from Persistent DB, first restore PK
                    n.pk = pk
                    n.delete_persistent()
                    logger.debug("Saved notification %s to main DB", n)
                except Exception:
                    # try notificators, but keep on db with error
                    # Restore pk, and save locally so we can try again
                    n.pk = pk
                    try:
                        Notification.save_persistent(n)
                    except Exception:
                        logger.error("Error saving notification %s to persistent DB", n)
                        continue
                    # Process notificators, but this is kept on db with processed flat as True
                    # logger.warning(
                    #     'Could not save notification %s to main DB, trying notificators',
                    #    n,
                    # )

                if notify:
                    for p in (
                        i[1] for i in self.providers if reaches_provider(i[0], i[1].accepts, n_group, n.level)
                    ):
                        # if we are asked to stop, we don't try to send anymore
                        if not self._keep_running:
                            break
                        try:
                            p.notify(
                                n_group,
                                n.identificator,
                                types.log.LogLevel.from_int(n.level),
                                n.message,
                            )
                        except Exception:
                            logger.exception(
                                "Error sending notification %s to %s",
                                n,
                                p.type_name,
                            )
                            continue

            # Wait a bit before next check
            for _ in range(consts.system.DEFAULT_WAIT_TIME):
                if not self._keep_running:
                    break
                time.sleep(1)

    @typing.override
    def request_stop(self) -> None:
        self._keep_running = False
