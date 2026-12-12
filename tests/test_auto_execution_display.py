"""Display topology is mocked; these tests never change modes or send input."""
import unittest
from unittest.mock import Mock, patch

from macroflow.input import wininput
from macroflow.services.playback import PlaybackService

DISPLAY1, DISPLAY2 = r'\\.\DISPLAY1', r'\\.\DISPLAY2'
AREA1 = {'left': -1920, 'top': 0, 'width': 1920, 'height': 1080}
AREA2 = {'left': 0, 'top': 0, 'width': 2560, 'height': 1440}


class AutoExecutionDisplayTests(unittest.TestCase):
    def discover(self, devices):
        def enumerate_monitors(hdc, clip, callback, data):
            for index in range(len(devices)):
                callback(index + 1, None, None, data)
            return True

        def monitor_info(handle, info):
            info._obj.szDevice = devices[int(handle) - 1]
            return True

        with patch.object(wininput.user32, 'EnumDisplayMonitors', side_effect=enumerate_monitors), \
                patch.object(wininput.user32, 'GetMonitorInfoW', side_effect=monitor_info):
            return wininput.get_execution_display_device_name()

    def test_extended_mode_prefers_first_display_regardless_of_enumeration_order(self):
        self.assertEqual(self.discover([DISPLAY2, DISPLAY1]), DISPLAY1)

    def test_second_only_mode_uses_only_enabled_display(self):
        self.assertEqual(self.discover([DISPLAY2]), DISPLAY2)

    def test_no_active_display_does_not_choose_a_disabled_device(self):
        self.assertIsNone(self.discover([]))

    def test_player_created_before_topology_switch_uses_current_display_and_scales_coordinates(self):
        player = PlaybackService().player
        player._source_screen = dict(AREA1)
        active = [DISPLAY1]
        with patch.object(wininput, 'get_execution_display_device_name', side_effect=lambda: active[0]), \
                patch.object(wininput, 'get_display_rect',
                             side_effect=lambda device: AREA1 if device == DISPLAY1 else AREA2):
            self.assertEqual(player.execution_screen_rect(), AREA1)
            active[0] = DISPLAY2
            self.assertEqual(player.execution_screen_rect(), AREA2)
            self.assertEqual(player._scale_point(-960, 540), (1280, 720))
            self.assertEqual(player.execution_region(None), (0, 0, 2560, 1440))

    def test_second_only_mode_accepts_target_window_and_keyboard_on_second_display(self):
        player = PlaybackService().player
        with patch.object(wininput, 'get_execution_display_device_name', return_value=DISPLAY2), \
                patch.object(wininput, 'get_display_rect', return_value=AREA2), \
                patch.object(wininput, 'get_display_device_name_for_window', return_value=DISPLAY2), \
                patch('macroflow.execution.player.window.get_foreground_window_info', return_value=Mock(hwnd=222)):
            player._validate_execution_display(222)
            player._validate_execution_display(None, keyboard=True)

    def test_auto_execution_follows_the_target_window_on_the_second_display(self):
        player = PlaybackService().player
        with patch.object(wininput, 'get_execution_display_device_name', return_value=DISPLAY1),                 patch.object(wininput, 'get_display_rect',
                             side_effect=lambda device: AREA1 if device == DISPLAY1 else AREA2),                 patch.object(wininput, 'get_display_device_name_for_window',
                             return_value=DISPLAY2),                 patch('macroflow.execution.player.window.get_foreground_window_info',
                      return_value=Mock(hwnd=222)):
            player._validate_execution_display(222)
            self.assertEqual(player.execution_screen_rect(), AREA2)
            player._validate_execution_display(None, keyboard=True)

    def test_resolution_action_targets_second_display_in_second_only_mode(self):
        player = PlaybackService().player
        player._wait = Mock()
        with patch.object(wininput, 'get_execution_display_device_name', return_value=DISPLAY2), \
                patch.object(wininput, 'get_display_rect', return_value=AREA2), \
                patch.object(wininput, 'get_display_resolution', side_effect=[(1920, 1080, 60), (2560, 1440, 60)]), \
                patch.object(wininput, 'get_display_scaling', return_value=100), \
                patch.object(wininput, 'set_display_resolution', return_value=True) as mode:
            player._execute_action({'type': 'set_resolution', 'width': 2560,
                                    'height': 1440, 'scale_percent': 100}, None)
        mode.assert_called_once_with(DISPLAY2, 2560, 1440, 0)

    def test_no_available_display_stops_before_coordinate_use(self):
        player = PlaybackService().player
        with patch.object(wininput, 'get_execution_display_device_name', return_value=None), \
                patch.object(wininput, 'get_display_rect') as rect:
            with self.assertRaises(RuntimeError):
                player.execution_screen_rect()
        rect.assert_not_called()
