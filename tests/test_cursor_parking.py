"""Click completion policy; all input and window APIs are mocked."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.player import MacroPlayer


class CursorParkingTests(unittest.TestCase):
    def test_stop_cancels_parking_deferred_by_an_active_click_group(self):
        player = MacroPlayer()
        player.running = True
        player.park_cursor_after_click = True
        with patch('macroflow.execution.player.modules.get_cursor_pos') as cursor, \
             patch('macroflow.execution.player.modules.send_move_absolute') as move:
            with player._mouse_click_group():
                player._park_mouse_after_click()
                self.assertTrue(player._pending_mouse_park)
                player.stop()
            cursor.assert_not_called()
            move.assert_not_called()
        self.assertFalse(player._pending_mouse_park)

    def test_idle_paused_and_stopped_players_never_park_the_cursor(self):
        for state in ('idle', 'paused', 'stopped'):
            with self.subTest(state=state):
                player = MacroPlayer()
                player.park_cursor_after_click = True
                player.running = state != 'idle'
                if state == 'paused':
                    player.pause()
                elif state == 'stopped':
                    player.stop()
                with patch('macroflow.execution.player.modules.get_cursor_pos', return_value=(100, 200)) as cursor, \
                     patch('macroflow.execution.player.modules.window_from_point', return_value=SimpleNamespace(
                         process_path='C:/Editor.exe')), \
                     patch('macroflow.execution.player.modules.send_move_absolute') as move:
                    with player._mouse_click_group():
                        player._park_mouse_after_click()
                    cursor.assert_not_called()
                    move.assert_not_called()
                self.assertFalse(player._pending_mouse_park)

    def test_nested_recording_or_key_sequence_defers_parking_until_whole_group_ends(self):
        player = MacroPlayer()
        player.running = True
        player.park_cursor_after_click = True
        with patch('macroflow.execution.player.modules.get_cursor_pos', return_value=(100, 200)), \
             patch('macroflow.execution.player.modules.window_from_point', return_value=SimpleNamespace(hwnd=1, process_path='C:/Game.exe')), \
 \
             patch('macroflow.execution.player.modules.send_move_absolute') as move:
            with player._mouse_click_group():
                player._park_mouse_after_click()
                with player._mouse_click_group():
                    player._park_mouse_after_click()
                move.assert_not_called()
            move.assert_called_once_with(0, 0)

    def test_enabled_by_default_and_battle_client_is_exempt(self):
        player = MacroPlayer()
        self.assertTrue(player.park_cursor_after_click)
        player.running = True
        player.park_cursor_after_click = False
        with patch('macroflow.execution.player.modules.send_move_absolute') as move:
            player._park_mouse_after_click()
        move.assert_not_called()
        player.park_cursor_after_click = True
        with patch('macroflow.execution.player.modules.get_cursor_pos', return_value=(100, 200)), \
             patch('macroflow.execution.player.modules.window_from_point', return_value=SimpleNamespace(
                 hwnd=1, process_path='C:/Games/SSJJ_BattleClient_Unity.exe')), \
             patch('macroflow.execution.player.modules.send_move_absolute') as move:
            player._park_mouse_after_click()
        move.assert_not_called()

    def test_multiclick_parks_once_after_all_button_releases_at_screen_origin(self):
        player = MacroPlayer()
        player.running = True
        player.park_cursor_after_click = True
        player._wait = Mock()
        player._clamp_click_point = lambda x, y, hwnd: (x, y)
        events = []
        with patch('macroflow.execution.player.modules.send_button', side_effect=lambda b, down: events.append(('button', down))), \
             patch('macroflow.execution.player.modules.send_move_absolute', side_effect=lambda x, y: events.append(('move', x, y))), \
             patch('macroflow.execution.player.modules.get_cursor_pos', return_value=(-100, 200)), \
             patch('macroflow.execution.player.modules.window_from_point', return_value=SimpleNamespace(hwnd=1, process_path='C:/Editor.exe')):
            player._click_module_point(-100, 200, 'left', 3)
        self.assertEqual(events, [('move', -100, 200), ('button', True), ('button', False),
                                  ('button', True), ('button', False), ('button', True),
                                  ('button', False), ('move', 0, 0)])
