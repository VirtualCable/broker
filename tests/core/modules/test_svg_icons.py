#
# Copyright (c) 2026 Virtual Cable S.L.U.
# All rights reserved.
#
# Author: Janier Rodríguez, jrodriguez at virtualcable dot es
#
import pathlib
import re
import xml.etree.ElementTree as ET

from tests.utils.test import UDSTestCase

import uds

SVG_TAG = '{http://www.w3.org/2000/svg}svg'
HEX_COLOR = re.compile(r'#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})')
COLOR_ATTRIBUTES = ('fill', 'stroke', 'stop-color')
NOT_MODULE_DIRS = ('static', 'templates')


def module_icons() -> list[pathlib.Path]:
    root = pathlib.Path(uds.__file__).parent
    return [
        icon
        for icon in sorted(root.rglob('*.svg'))
        if icon.relative_to(root).parts[0] not in NOT_MODULE_DIRS
    ]


class SvgIconsTest(UDSTestCase):
    def test_module_icons_exist(self) -> None:
        self.assertGreater(len(module_icons()), 0)

    def test_module_icons_are_square_svg_documents(self) -> None:
        for icon in module_icons():
            with self.subTest(icon=icon.name, folder=icon.parent.name):
                svg = ET.parse(icon).getroot()
                self.assertEqual(svg.tag, SVG_TAG)
                _, _, width, height = svg.attrib['viewBox'].split()
                self.assertEqual(width, height)

    def test_module_icons_use_valid_hex_colors(self) -> None:
        for icon in module_icons():
            for element in ET.parse(icon).iter():
                for attribute in COLOR_ATTRIBUTES:
                    color = element.attrib.get(attribute, '')
                    if color.startswith('#'):
                        with self.subTest(icon=icon.name, folder=icon.parent.name, color=color):
                            self.assertIsNotNone(HEX_COLOR.fullmatch(color))
