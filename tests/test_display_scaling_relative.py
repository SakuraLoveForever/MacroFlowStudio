"""Windows permits current DPI scaling below the recommended percentage."""
import ctypes
import unittest
from unittest.mock import patch

from macroflow.input import wininput


class RelativeDisplayScalingTests(unittest.TestCase):
    def read_packet(self, minimum, current, maximum):
        def read(pointer):
            packet = ctypes.cast(pointer, ctypes.POINTER(
                wininput._DISPLAYCONFIG_SOURCE_DPI_SCALE_GET)).contents
            packet.minScaleRel = minimum
            packet.curScaleRel = current
            packet.maxScaleRel = maximum
            return 0
        return read

    def test_current_below_recommended_is_valid(self):
        for current, percent in ((-4, 100), (-3, 125), (-2, 150), (-1, 175), (0, 200)):
            with self.subTest(current=current), patch.object(
                    wininput.user32, 'DisplayConfigGetDeviceInfo',
                    side_effect=self.read_packet(-4, current, 2)):
                self.assertEqual(wininput._display_scale_info(wininput._LUID(), 0),
                                 (percent, 100, 200, 250))

    def test_invalid_bounds_remain_rejected(self):
        for values in ((-4, -5, 2), (-4, 3, 2), (1, 1, 2), (-4, -2, -1)):
            with self.subTest(values=values), patch.object(
                    wininput.user32, 'DisplayConfigGetDeviceInfo',
                    side_effect=self.read_packet(*values)):
                self.assertIsNone(wininput._display_scale_info(wininput._LUID(), 0))

    def test_setting_100_percent_uses_recommended_relative_offset(self):
        sent = []

        def write(pointer):
            packet = ctypes.cast(pointer, ctypes.POINTER(
                wininput._DISPLAYCONFIG_SOURCE_DPI_SCALE_SET)).contents
            sent.append(packet.scaleRel)
            return 0

        with patch.object(wininput, '_display_config_source_for_device',
                          return_value=(wininput._LUID(), 0)), patch.object(
                wininput.user32, 'DisplayConfigGetDeviceInfo',
                side_effect=self.read_packet(-4, -3, 2)), patch.object(
                wininput.user32, 'DisplayConfigSetDeviceInfo', side_effect=write):
            self.assertTrue(wininput.set_display_scaling(r'\\.\DISPLAY1', 100))
        self.assertEqual(sent, [-4])
