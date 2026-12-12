"""Execution policy regressions without windows, hooks, or real input."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.context import AppContext, VK_F12
from macroflow.execution.player import MacroPlayer
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.core.models import Workflow
from macroflow.input import wininput


class ExecutionPolicyTests(unittest.TestCase):
    def test_disabled_execution_mini_is_not_reused_from_recording(self):
        context = SimpleNamespace(settings={'execution_mini_enabled': False}, bound_title='game')
        window = SimpleNamespace(context=context, mini=Mock(), _ensure_mini=Mock(),
                                 _move_away_for_task=Mock(), _update_controls=Mock(), _execution_window=Mock(),
                                 navigation_minimap=Mock())
        MainWindow._on_playback_event(window, {'kind': 'started'})
        window.mini.show_for.assert_not_called()
        window.mini.hide.assert_called_once()
        window._ensure_mini.assert_not_called()

    def test_held_f12_stops_once_until_key_release(self):
        context = SimpleNamespace(_hotkey_pressed=set(), emergency_stop=Mock(), _append_log=Mock())
        for _ in range(4):
            AppContext._on_hotkey_pressed(context, VK_F12)
        context.emergency_stop.assert_called_once_with()
        context._hotkey_pressed.discard(VK_F12)
        AppContext._on_hotkey_pressed(context, VK_F12)
        self.assertEqual(context.emergency_stop.call_count, 2)

    def test_focus_hook_has_only_one_f12_stop_callback(self):
        context = SimpleNamespace(focus_guard=Mock(), hotkey_map={})
        AppContext._sync_focus_hotkeys(context)
        self.assertNotIn(VK_F12, context.focus_guard.set_hotkeys.call_args.args[0])

    def test_focus_and_ordinary_hooks_share_f12_press_deduplication(self):
        context = SimpleNamespace(_hotkey_pressed=set(), emergency_stop=Mock(), _append_log=Mock())
        context._on_hotkey_pressed = lambda vk: AppContext._on_hotkey_pressed(context, vk)
        AppContext._on_focus_hotkey(context, VK_F12)
        AppContext._on_hotkey_pressed(context, VK_F12)
        context.emergency_stop.assert_called_once_with()

    def test_game_lobby_click_completion_does_not_move_or_click_again(self):
        for process in ('MicroClient.exe', 'AirLobbyPreloader.exe', 'SSJJ_BattleClient_Unity.exe',
                        'HD_WDlauncher.exe', 'WDlauncher.exe', 'UnityLobby.exe', 'AirAloneChat.exe'):
            with self.subTest(process=process):
                player = MacroPlayer()
                player.running = True
                with patch('macroflow.execution.player.modules.get_cursor_pos', return_value=(100, 200)), \
                     patch('macroflow.execution.player.modules.window_from_point', return_value=SimpleNamespace(
                         process_path='C:/Games/' + process)), \
                     patch('macroflow.execution.player.modules.send_move_absolute') as move, \
                     patch('macroflow.execution.player.modules.send_button') as button:
                    player._park_mouse_after_click()
                move.assert_not_called()
                button.assert_not_called()

    def test_workflow_start_applies_resolution_before_the_first_plugin(self):
        service = PlaybackService()
        service.player._wait = Mock()
        workflow = Workflow(start_resolution={'width': 1280, 'height': 720, 'scale_percent': 100},
                            steps=[{'kind': 'plugin', 'plugin': 'unused', 'repeats': 1}])
        order = []
        mode = (1920, 1080, 60)
        area = {'left': 0, 'top': 0, 'width': 1280, 'height': 720}

        def set_mode(device, width, height, refresh):
            nonlocal mode
            order.append(('mode', (device, width, height, refresh)))
            mode = (width, height, refresh or mode[2])
            return True

        device = r'\\.\DISPLAY1'
        with patch.object(wininput, 'get_execution_display_device_name', return_value=device), \
             patch.object(wininput, 'get_display_rect', return_value=area), \
             patch.object(wininput, 'get_display_resolution', side_effect=lambda _device: mode), \
             patch.object(wininput, 'get_display_scaling', return_value=100), \
             patch.object(wininput, 'set_display_resolution', side_effect=set_mode), \
             patch('macroflow.execution.player.window.time.sleep'), \
             patch('macroflow.services.workflow._run_plugin_step', side_effect=lambda *a: order.append(('plugin', ()))):
            run_workflow(service, workflow, include_global_modules=False)
        self.assertEqual(order, [('mode', (device, 1280, 720, 0)), ('plugin', ()),
                                 ('mode', (device, 1920, 1080, 60))])


if __name__ == '__main__':
    unittest.main()
