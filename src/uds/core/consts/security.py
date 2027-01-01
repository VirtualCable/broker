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
Author: Adolfo Gómez, dkmaster at dkmon dot com

Constants used by the security self-assessment checks and related code.
"""

import hashlib
import typing

# Shipped default of ``GlobalConfig.PASSWORD_MIN_LENGTH``. Common guidance:
# 8 characters minimum for administered accounts.
PASSWORD_MIN_LENGTH: typing.Final[int] = 8

# Maximum accepted password length, bounded by ``models.User.password``
# (128 chars raw before hashing). Longer input would be silently truncated by
# the database, so the validator rejects it outright instead.
PASSWORD_MAX_LENGTH: typing.Final[int] = 128

# Passwords must span at least this many character categories out of the four:
# lowercase letters, uppercase letters, digits and symbols (classic AD-style rule).
PASSWORD_MIN_CATEGORIES: typing.Final[int] = 3

# Shipped default of ``settings.SECRET_KEY`` (``src/server/settings.py.sample:183``).
# OSS installs that copied the sample verbatim are running with this key, which
# means any attacker who read the public source can forge session tokens.
DEFAULT_SECRET_KEY: typing.Final[str] = "s5ky!7b5f#s35!e38xv%e-+iey6yi-#630x)kk3kk5_j8rie2*"

# SHA256 of the shipped default of ``settings.RSA_KEY`` (``settings.py.sample:188``).
# We hash because the key is a multi-line PEM literal that is awkward to keep as a
# constant; comparing fingerprints is enough to flag an install that never
# rotated the key.
DEFAULT_RSA_KEY_SHA256: typing.Final[str] = "f8a73d4bb154a710bf235ac1fbbd6bf5b93774284358478f622492b941b19528"

# Fixed IV used to encrypt/decrypt values with the legacy (pre-5.x) CBC scheme.
# Kept so old stored data keeps loading; new writes use a per-value random IV.
COMPAT_CBC_INIT_VECTOR: typing.Final[bytes] = b"udsinitvectoruds"

# Magic prefix of the secure password format stored by
# ``CryptoManager.encrypt_password``:
#   base64( MAGIC(3) + IV(16) + AES-CBC ciphertext )
# ``decrypt_password`` uses it (plus a minimum length check) to tell the new
# format apart from legacy ciphertexts and from plaintext passwords migrated
# from older versions. A legacy ciphertext is AES output (pseudorandom), so the
# probability of it starting with these 3 bytes is negligible (2^-24); short
# passwords produce 16-byte ciphertexts that never pass the >20 bytes check.
PASSWORD_ENCRYPTION_MAGIC: typing.Final[bytes] = b"UPW"

# Serializer v2 format (``uds.core.util.serializer``): AES-256-GCM with a
# random per-record nonce and a key derived via HKDF-SHA256 from the full
# SECRET_KEY. Blob layout: ``v2 || nonce || ciphertext+tag``.
SERIALIZER_VERSION_V2: typing.Final[bytes] = b"v2"
SERIALIZER_V2_NONCE_SIZE: typing.Final[int] = 12
SERIALIZER_V2_TAG_SIZE: typing.Final[int] = 16
SERIALIZER_V2_KEY_SIZE: typing.Final[int] = 32
SERIALIZER_V2_KEY_INFO: typing.Final[bytes] = b"uds-serializer-v2"


def rsa_key_fingerprint(key: str) -> str:
    """Returns the SHA256 fingerprint of an RSA key PEM for comparison purposes."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
