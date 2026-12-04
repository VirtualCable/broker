
#
# Copyright (c) 2012-2019 Virtual Cable S.L.
# All rights reserved.
#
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
Author: Andres Schumann, aschumann at virtualcable dot es
"""

import os.path
import typing

from django.utils.translation import gettext_noop as _

from uds.core import managers
from uds.core.consts.system import VERSION

# Make this visible to loaders
from .windows import WindowsOsManager as WindowsOsManager
from .windows_domain import WinDomainOsManager as WinDomainOsManager
from .windows_random import WinRandomPassManager as WinRandomPassManager

_mypath: typing.Final[str] = os.path.dirname(__spec__.origin)  # type: ignore[type-var, assignment]  # mypy has some problem with dirname??
# Old version, using spec is better, but we can use __package__ as well
# _mypath = os.path.dirname(typing.cast(str, sys.modules[__package__].__file__))  # pyright: ignore


managers.downloads_manager().register(
    f"UDSActorSetup-{VERSION}.exe",
    _("UDS Actor for windows machines"),
    _mypath + f"/files/UDSActorSetup-{VERSION}.exe",
    mimetype="application/vnd.microsoft.portable-executable",
)

managers.downloads_manager().register(
    f"UDSActorUnmanagedSetup-{VERSION}.exe",
    _("UDS Actor for Unmanaged windows machines. Used ONLY for static machines."),
    _mypath + f"/files/UDSActorUnmanagedSetup-{VERSION}.exe",
    mimetype="application/vnd.microsoft.portable-executable",
)

# Only installers present in files/ are listed: the packer ships one of them, and a
# listed file that is missing would be a download link that cannot be served.
REMOTE_PROTOCOL_INSTALLERS: typing.Final[tuple[tuple[str, str], ...]] = (
    (
        f"UDSRemoteProtocolSetup-{VERSION}.exe",
        _("UDS Remote Protocol Server for windows machines. Required by the UDS Remote Protocol transport."),
    ),
    (
        f"UDSRemoteProtocolSetup-{VERSION}-TEST.exe",
        _("UDS Remote Protocol Server TEST build for windows machines. Not for production."),
    ),
)


def remote_protocol_installers(folder: str) -> list[tuple[str, str]]:
    return [
        (name, description)
        for name, description in REMOTE_PROTOCOL_INSTALLERS
        if os.path.isfile(os.path.join(folder, name))
    ]


for installer, description in remote_protocol_installers(_mypath + "/files"):
    managers.downloads_manager().register(
        installer,
        description,
        _mypath + f"/files/{installer}",
        mimetype="application/vnd.microsoft.portable-executable",
    )
