#
# Copyright (c) 2026 AuroraIQ Cloud Solutions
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
#    * Neither the name of the copyright holder nor the names of its contributors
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
Author: Aymen Frikha, aymen.frikha at auroraiq dot cloud
"""

import collections.abc
import logging

from uds.core import exceptions
from uds.core import types

logger: logging.Logger = logging.getLogger(__name__)


# Works around an open issue in the core's dynamic user service and publication.
#
# When an executor raises RetryableError, the core's _execute_queue() (in
# src/uds/core/services/generics/dynamic/userservice.py, and its fixed/ and publication
# equivalents) calls retry_later(), which queues a RETRY and returns FINISHED. The op checker takes
# that FINISHED as the end of the whole operation, so a destroy is reported done with the instance
# still in LXD, a deployment becomes ready with its instance never started, or a release never frees
# the machine.
#
# Until the core handles this, the LXD executors do not raise RetryableError. They submit through
# submit(), which records the operation as pending (each class keeps it in its own _pending
# StringField), and the checker submits it again through resubmit(). A RetryableError raised there
# only makes the core check again (RUNNING).


def submit(
    operation: types.services.Operation,
    submission: collections.abc.Callable[[], None],
) -> str:
    """
    Runs "submission" from an executor. Returns "" once submitted, or the name of "operation" if
    a RetryableError left it pending.
    """
    try:
        submission()
    except exceptions.services.generics.RetryableError as e:
        logger.debug("%s not submitted (%s), left to its checker", operation.name, e)
        return operation.name
    return ""


def resubmit(
    pending: str,
    operation: types.services.Operation,
    submission: collections.abc.Callable[[], None],
) -> bool:
    """
    Submits "operation" from its checker if it is the pending one, and returns True so the caller
    clears its pending operation and returns RUNNING. A RetryableError propagates, so the core
    checks again.
    """
    if pending != operation.name:
        return False
    submission()
    return True
