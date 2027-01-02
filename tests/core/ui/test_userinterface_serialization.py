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

import base64
import logging
import lzma
import pickle  # nosec:  Used in tests to build legacy blobs
import typing

from unittest import mock

from uds.core import consts
from uds.core import types
from uds.core.managers.crypto import CryptoManager
from uds.core.managers.crypto import UDSK
from uds.core.ui.user_interface import FIELD_DECODERS
from uds.core.ui.user_interface import UserInterface
from uds.core.util import serializer

# We use commit/rollback
from ...utils.test import UDSTestCase
from .fixtures import DEFAULTS
from .fixtures import TestingOldUserInterface
from .fixtures import TestingUserInterface
from .fixtures import TestingUserInterfaceFieldName
from .fixtures import TestingUserInterfaceFieldNameOrig
from .fixtures import TestingUserInterfaceFieldNameSeveral

logger: logging.Logger = logging.getLogger(__name__)


def old_serialize_form(ui: "UserInterface") -> bytes:
    """
    All values stored at form fields are serialized and returned as a single
    string
    Separating char is

    The returned string is zipped and then converted to base 64

    Note:
      Hiddens are not serialized, they are ignored
      DateFields has been adapted to convert "new" storage format (as datetime.date)
      to old one (as string)


    """
    import codecs
    import datetime
    import pickle  # nosec: Testing

    from uds.core.managers.crypto import CryptoManager
    from uds.core.ui.user_interface import UDSK

    # Separators for fields, old implementation
    MULTIVALUE_FIELD: typing.Final[bytes] = b"\001"
    # OLD_PASSWORD_FIELD: typing.Final[bytes] = b'\004'
    PASSWORD_FIELD: typing.Final[bytes] = b"\005"

    FIELD_SEPARATOR: typing.Final[bytes] = b"\002"
    NAME_VALUE_SEPARATOR: typing.Final[bytes] = b"\003"

    # import inspect
    # logger.debug('Caller is : {}'.format(inspect.stack()))

    arr: list[bytes] = []
    val: typing.Any
    for k, v in ui._gui.items():
        logger.debug("serializing Key: %s/%s", k, v.value)
        if v.is_type(types.ui.FieldType.HIDDEN) and v.is_serializable() is False:
            # logger.debug('Field {0} is not serializable'.format(k))
            continue
        if v.is_type(types.ui.FieldType.INFO):
            # logger.debug('Field {} is a dummy field and will not be serialized')
            continue
        if v.is_type(types.ui.FieldType.EDITABLELIST) or v.is_type(types.ui.FieldType.MULTICHOICE):
            # logger.debug('Serializing value {0}'.format(v.value))
            val = MULTIVALUE_FIELD + pickle.dumps(v.value, protocol=0)
        elif v.is_type(types.ui.FieldType.PASSWORD):
            val = PASSWORD_FIELD + CryptoManager.manager().aes256_cbc_encrypt(
                v.value.encode("utf8"), UDSK, True
            )
        elif v.is_type(types.ui.FieldType.NUMERIC):
            val = str(v.as_int()).encode("utf8")
        elif v.is_type(types.ui.FieldType.CHECKBOX):
            val = v.as_bool()
        elif v.is_type(types.ui.FieldType.DATE):
            val = typing.cast(datetime.date, v.value).isoformat().encode("utf8")
        else:
            val = v.value.encode("utf8")
        if val is True:
            val = consts.TRUE_STR.encode("utf8")
        elif val is False:
            val = consts.FALSE_STR.encode("utf8")

        arr.append(k.encode("utf8") + NAME_VALUE_SEPARATOR + val)
    logger.debug("Arr, >>%s<<", arr)

    return codecs.encode(FIELD_SEPARATOR.join(arr), "zip")


class UserinterfaceTest(UDSTestCase):
    # Helpers
    def ensure_values_fine(self, ui: TestingUserInterface) -> None:
        # Ensure that all values are fine for the ui fields
        self.assertEqual(ui.str_field.value, DEFAULTS["str_field"], "str_field")
        self.assertEqual(ui.str_auto_field.value, DEFAULTS["str_auto_field"], "str_auto_field")
        self.assertEqual(ui.num_field.as_int(), DEFAULTS["num_field"], "num_field")
        self.assertEqual(ui.password_field.value, DEFAULTS["password_field"], "password_field")
        # Hidden field is not stored, so it's not checked
        self.assertEqual(ui.choice_field.value, DEFAULTS["choice_field"], "choice_field")
        self.assertEqual(
            ui.multi_choice_field.value,
            DEFAULTS["multi_choice_field"],
            "multi_choice_field",
        )
        self.assertEqual(
            ui.editable_list_field.value,
            DEFAULTS["editable_list_field"],
            "editable_list_field",
        )
        self.assertEqual(ui.checkbox_field.value, DEFAULTS["checkbox_field"], "checkbox_field")
        self.assertEqual(
            ui.image_choice_field.value,
            DEFAULTS["image_choice_field"],
            "image_choice_field",
        )
        self.assertEqual(ui.date_field.value, DEFAULTS["date_field"], "date_field")

    def test_old_serialization(self) -> None:
        # This test is to ensure that old serialized data can be loaded
        # This data is from a
        ui = TestingOldUserInterface()
        data = old_serialize_form(ui)
        ui2 = TestingUserInterface()
        ui2.randomize_values()  # Ensure data is different
        ui2.deserialize_from_old_format(data)

        self.assertEqual(
            ui2, ui
        )  # Important, TestingUserInterface has __eq__ method, but TestingOldUserInterface has not
        self.ensure_values_fine(ui2)

        # Now deserialize old data with new method, (will internally call oldUnserializeForm)
        ui3 = TestingUserInterface()
        ui3.randomize_values()  # Ensure data is different
        self.assertTrue(ui3.deserialize_fields(data))  # Should need upgrade

        self.assertEqual(ui, ui3)
        self.ensure_values_fine(ui3)

    def test_new_serialization(self) -> None:
        # This test is to ensure that new serialized data can be loaded
        # First
        ui = TestingUserInterface()
        data = ui.serialize_fields()
        ui2 = TestingUserInterface()
        ui2.randomize_values()  # Ensure data is different
        self.assertFalse(ui2.deserialize_fields(data))  # Should not need upgrade

        self.assertEqual(ui, ui2)
        self.ensure_values_fine(ui2)

    def test_old_field_name(self) -> None:
        # This test is to ensure that new serialized data can be loaded
        # mock logging warning
        ui = TestingUserInterfaceFieldNameOrig()
        data_ui = ui.serialize_fields()
        ui2 = TestingUserInterfaceFieldName()
        ui3 = TestingUserInterfaceFieldNameSeveral()

        self.assertFalse(ui2.deserialize_fields(data_ui))  # Should not need upgrade
        self.assertEqual(ui.strField.value, ui2.str_field.value)

        # Now, we will try to load data from ui to ui3, that has 2 "old_field_names" on the field
        self.assertFalse(ui3.deserialize_fields(data_ui))  # Should not need upgrade
        self.assertEqual(ui.strField.value, ui3.str2_field.value)

        data_ui2 = ui2.serialize_fields()
        self.assertFalse(ui3.deserialize_fields(data_ui2))  # Should not need upgrade
        self.assertEqual(ui2.str_field.value, ui3.str2_field.value)

        # On current version, we do noallow backwards compatibility, so a warning is issued
        # and the field is not loaded
        with mock.patch("logging.Logger.debug") as mock_log:
            ui2.str_field.value = "new value"
            data_ui = ui2.serialize_fields()  # Should store str_field as strField

            self.assertFalse(ui.deserialize_fields(data_ui))  # Should need upgrade, current format serialized

            # Logger.debug should has been called (because there is an unknown field)
            mock_log.assert_called()

            # And field is not loaded
            self.assertNotEqual(ui.strField.value, ui2.str_field.value)

            # Previously:
            # mock.assert_not_called()

            # And strField should be loaded from str_field
            # self.assertEqual(ui.strField.value, ui2.str_field.value)

    def test_old_serializer_version_requests_upgrade(self) -> None:
        ui = TestingUserInterface()
        data = ui.serialize_fields()
        prefix_len = len(consts.ui.SERIALIZATION_HEADER) + len(consts.ui.SERIALIZATION_VERSION)
        fields = serializer.deserialize(data[prefix_len:])
        compressed = lzma.compress(pickle.dumps(fields))

        for version, payload in (
            (b"v0", compressed),
            (b"v1", CryptoManager.manager().fast_crypt(compressed)),
        ):
            with self.subTest(version=version):
                old_data = consts.ui.SERIALIZATION_HEADER + consts.ui.SERIALIZATION_VERSION + version + payload
                ui2 = TestingUserInterface()
                ui2.randomize_values()
                self.assertTrue(ui2.deserialize_fields(old_data))  # Should request upgrade
                self.assertEqual(ui, ui2)

        # Current serializer version does not request upgrade
        ui3 = TestingUserInterface()
        ui3.randomize_values()
        self.assertFalse(ui3.deserialize_fields(data))
        self.assertEqual(ui, ui3)

    def test_corrupted_serializer_blob_does_not_request_upgrade(self) -> None:
        ui = TestingUserInterface()
        corrupted = consts.ui.SERIALIZATION_HEADER + consts.ui.SERIALIZATION_VERSION + b"v0garbage"
        self.assertFalse(ui.deserialize_fields(corrupted))

    def test_lazy_upgrade_re_saves_model_as_v2(self) -> None:
        from uds import models  # pylint: disable=import-outside-toplevel

        provider = models.Provider.objects.create(
            name="lazy-upgrade-provider",
            comments="",
            data_type="NonExistentProviderType",
            data="",
        )
        compressed = lzma.compress(pickle.dumps([]))
        old_marshal = consts.ui.SERIALIZATION_HEADER + consts.ui.SERIALIZATION_VERSION + b"v0" + compressed
        provider.data = base64.b64encode(old_marshal).decode()
        provider.save(update_fields=["data"])

        instance = provider.get_instance()
        self.assertFalse(instance.needs_upgrade())  # Reset after parent saved it

        provider.refresh_from_db()
        new_raw = base64.b64decode(provider.data)
        self.assertTrue(
            new_raw.startswith(consts.ui.SERIALIZATION_HEADER + consts.ui.SERIALIZATION_VERSION + b"v2")
        )

    def test_legacy_password_loads_via_production_decoder(self) -> None:
        """
        Regression: values stored with the current (pre-magic) password format
        must keep loading once the secure (magic-prefixed) format lands.

        The value is built with the existing legacy path and decoded through
        the production decoder used by ``deserialize_fields``.
        """
        legacy = CryptoManager.manager().aes256_cbc_encrypt(b"legacy-password", UDSK, True).decode()
        self.assertEqual(FIELD_DECODERS[types.ui.FieldType.PASSWORD](legacy), "legacy-password")

    def test_plaintext_migrated_password_passthrough(self) -> None:
        """
        Passwords migrated from plaintext storage (never encrypted) must keep
        loading: the decoder fails to decrypt them and returns them unchanged.
        """
        plaintext = "Migrated p@ssword!"
        self.assertEqual(FIELD_DECODERS[types.ui.FieldType.PASSWORD](plaintext), plaintext)
