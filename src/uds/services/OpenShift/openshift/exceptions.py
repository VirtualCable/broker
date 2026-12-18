#
# Copyright (c) 2025 Virtual Cable S.L.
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
"""

from uds.core import exceptions


class OpenshiftError(exceptions.services.generics.Error):
    pass


class OpenshiftConnectionError(OpenshiftError, exceptions.services.generics.RetryableError):
    pass


class OpenshiftAuthError(OpenshiftError, exceptions.services.generics.FatalError):
    pass


class OpenshiftOAuthUnavailableError(OpenshiftAuthError):
    pass


class OpenshiftPermissionError(OpenshiftError, exceptions.services.generics.FatalError):
    pass


class OpenshiftNotFoundError(OpenshiftError, exceptions.services.generics.NotFoundError):
    pass


class OpenshiftConflictError(OpenshiftError):
    pass


class OpenshiftRefusedError(OpenshiftError):
    pass


class OpenshiftUnreadableError(OpenshiftError):
    """
    The VM could not be read and the cause is not an answer of the API (an unexpected exception): it does
    not clear by itself.
    """


def is_transient(error: OpenshiftError) -> bool:
    """
    A failure that clears by itself: the API gave no usable answer (a timeout, a server error, throttling,
    an OAuth service that is down). A refusal, a missing permission, a VM that is gone or one that cannot be
    read for good does not clear.
    """
    if isinstance(error, OpenshiftOAuthUnavailableError):
        return True
    return not isinstance(
        error,
        (
            OpenshiftAuthError,
            OpenshiftPermissionError,
            OpenshiftNotFoundError,
            OpenshiftRefusedError,
            OpenshiftUnreadableError,
        ),
    )
