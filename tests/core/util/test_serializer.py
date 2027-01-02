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
"""

import datetime
import lzma
import pickle  # nosec:  Used in tests to build legacy blobs
import typing
from unittest import mock

from django.conf import settings

from uds.core import consts
from uds.core.managers.crypto import CryptoManager
from uds.core.util import serializer

from ...utils.test import UDSTestCase


class SerializerV2Test(UDSTestCase):
    def test_default_version_is_v2(self) -> None:
        self.assertEqual(serializer.CURRENT_SERIALIZER_VERSION, b"v2")

    def test_round_trip(self) -> None:
        values: list[typing.Any] = [
            {"key": "value", "number": 42, "flag": True, "none": None},
            [1, 2, 3, "four", b"five"],
            "unicode ñöçóá^(€íöè)",
            b"\x00\x01\x02\xff",
            datetime.date(2026, 1, 1),
            [["multi", "choice", 1], ["other", 2]],
        ]
        for value in values:
            with self.subTest(value=value):
                blob = serializer.serialize(value)
                self.assertTrue(blob.startswith(b"v2"))
                self.assertEqual(serializer.deserialize(blob), value)

    def test_is_current_version(self) -> None:
        self.assertTrue(serializer.is_current_version(serializer.serialize({"a": 1})))
        self.assertFalse(serializer.is_current_version(b"v0" + b"whatever"))
        self.assertFalse(serializer.is_current_version(b"v1" + b"whatever"))
        self.assertFalse(serializer.is_current_version(pickle.dumps({"legacy": True})))
        self.assertFalse(serializer.is_current_version(b""))

    def test_v2_blob_layout(self) -> None:
        blob = serializer.serialize({"a": 1})
        self.assertEqual(blob[:2], b"v2")
        # version + nonce + ciphertext + GCM tag
        self.assertGreater(
            len(blob) - 2,
            consts.security.SERIALIZER_V2_NONCE_SIZE + consts.security.SERIALIZER_V2_TAG_SIZE,
        )

    def test_not_deterministic(self) -> None:
        obj = {"same": "content", "list": [1, 2, 3]}
        first = serializer.serialize(obj)
        second = serializer.serialize(obj)
        self.assertNotEqual(first, second)
        # Different nonces
        self.assertNotEqual(
            first[2 : 2 + consts.security.SERIALIZER_V2_NONCE_SIZE],
            second[2 : 2 + consts.security.SERIALIZER_V2_NONCE_SIZE],
        )
        self.assertEqual(serializer.deserialize(first), obj)
        self.assertEqual(serializer.deserialize(second), obj)

    def test_tampering_is_rejected_without_pickle(self) -> None:
        blob = serializer.serialize({"secret": "value"})
        # Flip one bit in nonce, ciphertext and tag independently
        positions = [
            2,  # first nonce byte
            2 + consts.security.SERIALIZER_V2_NONCE_SIZE,  # first ciphertext byte
            len(blob) - 1,  # last tag byte
        ]
        for pos in positions:
            with self.subTest(pos=pos):
                tampered = bytearray(blob)
                tampered[pos] ^= 0x01
                with mock.patch.object(
                    serializer.pickle, "loads", side_effect=AssertionError("pickle reached")
                ):
                    self.assertIsNone(serializer.deserialize(bytes(tampered)))

    def test_unknown_prefix_and_truncated_return_none(self) -> None:
        self.assertIsNone(serializer.deserialize(b"v2"))
        short = consts.security.SERIALIZER_V2_NONCE_SIZE + consts.security.SERIALIZER_V2_TAG_SIZE - 1
        self.assertIsNone(serializer.deserialize(b"v2" + b"\x00" * short))
        blob = serializer.serialize({"a": 1})
        self.assertIsNone(serializer.deserialize(blob[:-1]))
        self.assertIsNone(serializer.deserialize(b"vXnot-a-valid-pickle"))
        self.assertIsNone(serializer.deserialize(None))
        self.assertIsNone(serializer.deserialize(b""))

    def test_v0_and_v1_legacy_blobs_still_deserialize(self) -> None:
        obj = {"legacy": ["data", 1]}
        compressed = lzma.compress(pickle.dumps(obj))

        v0_blob = b"v0" + compressed
        self.assertEqual(serializer.deserialize(v0_blob), obj)

        v1_blob = b"v1" + CryptoManager.manager().fast_crypt(compressed)
        self.assertEqual(serializer.deserialize(v1_blob), obj)

    def test_different_secret_key_fails_cleanly(self) -> None:
        blob = serializer.serialize({"secret": "value"})
        with mock.patch.object(settings, "SECRET_KEY", settings.SECRET_KEY + "-other"):
            self.assertIsNone(serializer.deserialize(blob))

    def test_key_depends_on_full_secret_key(self) -> None:
        blob = serializer.serialize({"secret": "value"})
        # Same SECRET_KEY[8:24] substring (legacy v1 key) but different full key
        alternative = "x" * 8 + settings.SECRET_KEY[8:24] + "y" * 8
        self.assertEqual(alternative[8:24], settings.SECRET_KEY[8:24])
        with mock.patch.object(settings, "SECRET_KEY", alternative):
            self.assertIsNone(serializer.deserialize(blob))
