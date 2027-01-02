#
# Copyright (c) 2012-2022 Virtual Cable S.L.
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

import collections.abc
import logging
import lzma
import pickle  # nosec:  Used with care :)
import typing

from django.conf import settings

from uds.core import consts
from uds.core.managers.crypto import CryptoManager

logger: logging.Logger = logging.getLogger(__name__)

CURRENT_SERIALIZER_VERSION: typing.Final[bytes] = getattr(
    settings, "SERIALIZER_VERSION", consts.security.SERIALIZER_VERSION_V2.decode()
).encode()

SERIALIZERS: typing.Final[collections.abc.Mapping[bytes, collections.abc.Callable[[typing.Any], bytes]]] = {
    b"v0": lambda x: x,
    b"v1": CryptoManager.manager().fast_crypt,
    consts.security.SERIALIZER_VERSION_V2: CryptoManager.manager().serializer_v2_encrypt,
}

DESERIALIZERS: typing.Final[collections.abc.Mapping[bytes, collections.abc.Callable[[bytes], bytes]]] = {
    b"v0": lambda x: x,
    b"v1": CryptoManager.manager().fast_decrypt,
    consts.security.SERIALIZER_VERSION_V2: CryptoManager.manager().serializer_v2_decrypt,
}


def is_current_version(data: bytes) -> bool:
    """Returns True if the serialized blob uses the current serializer version."""
    return data[: len(CURRENT_SERIALIZER_VERSION)] == CURRENT_SERIALIZER_VERSION


def serialize(obj: typing.Any) -> bytes:
    """
    Serializes an object to a json string
    """
    # generate pickle dump and encrypt it to keep it safe
    # Compress data using lzma first

    data = SERIALIZERS[CURRENT_SERIALIZER_VERSION](
        lzma.compress(pickle.dumps(obj))
    )  # Pickle with latest available protocol
    return CURRENT_SERIALIZER_VERSION + data


def deserialize(data: bytes | None) -> typing.Any:
    """
    Deserializes an object from a json string
    """
    if not data or len(data) < 2:
        return None

    try:
        if data[0:2] in DESERIALIZERS:
            return pickle.loads(lzma.decompress(DESERIALIZERS[data[0:2]](data[2:])))  # nosec:  Secured by encryption
        # Old version, try to unpickle it
        return pickle.loads(data)  # nosec:  Backward compatibility
    except Exception:  # If error deserialize, return None
        logger.warning("Deserialization error", exc_info=True)
        return None
