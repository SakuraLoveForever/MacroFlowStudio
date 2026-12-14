import threading
import unittest
from types import SimpleNamespace
from unittest.mock import call, patch

from macroflow.execution import foreground_fallback as fallback


class ForegroundFallbackTests(unittest.TestCase):
    def test_move_timeout_fallback_activates_window_and_clicks_foreground(self):
        from macroflow.input import wininput
        stopped = threading.Event()
        with patch.object(wininput, 'is_window', return_value=True), \
                patch.object(wininput, 'get_window_info', return_value=SimpleNamespace(hwnd=11)), \
                patch('macroflow.input.game_window_focus.window_identity', return_value=(11, 7, 'game.exe')), \
                patch('win32gui.GetAncestor', return_value=0), \
                patch('win32gui.ClientToScreen', return_value=(150, 160)), \
                patch.object(wininput, 'activate_window', return_value=True) as activate, \
                patch.object(wininput, 'is_window_process_foreground', return_value=True), \
                patch.object(wininput, 'set_cursor_pos') as cursor, \
                patch.object(wininput, 'send_move_absolute') as move, \
                patch.object(wininput, 'send_button') as button:
            self.assertTrue(fallback.foreground_click_surface(
                11, (50, 60), stopped, hold_ms=10, expected_identity=(11, 7, 'game.exe')))
        activate.assert_called_once_with(11)
        cursor.assert_called_once_with(150, 160)
        move.assert_called_once_with(150, 160)
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_entry_foreground_mode_uses_real_click_without_background_post(self):
        from macroflow.execution.adventure_entry import AdventureEntry
        from macroflow.input import wininput
        stopped = threading.Event()
        rect = (100, 100, 1024, 650)
        hit = {'center_x': 150, 'center_y': 160}
        entry = AdventureEntry()
        entry.foreground_mode = True
        with patch.object(wininput, 'get_window_info', return_value=SimpleNamespace(window_rect=rect)), \
                patch('win32gui.ScreenToClient', return_value=(50, 60)), \
                patch('macroflow.execution.foreground_fallback.foreground_click_surface', return_value=True) as foreground, \
                patch('win32gui.PostMessage') as post:
            self.assertTrue(entry._click('聊天', hit, (None, (100, 100), 11, rect), stopped))
        foreground.assert_called_once()
        self.assertEqual(foreground.call_args.args[0:2], (11, (50, 60)))
        post.assert_not_called()

    def test_fallback_stays_in_background_when_window_cannot_be_activated(self):
        from macroflow.input import wininput
        stopped = threading.Event()
        with patch.object(wininput, 'is_window', return_value=True), \
                patch.object(wininput, 'get_window_info', return_value=SimpleNamespace(hwnd=11)), \
                patch('macroflow.input.game_window_focus.window_identity', return_value=(11, 7, 'game.exe')), \
                patch('win32gui.GetAncestor', return_value=0), \
                patch.object(wininput, 'activate_window', return_value=False), \
                patch.object(wininput, 'is_window_process_foreground', return_value=False), \
                patch.object(wininput, 'send_button') as button:
            self.assertFalse(fallback.foreground_click_surface(11, (50, 60), stopped))
        button.assert_not_called()


if __name__ == '__main__':
    unittest.main()