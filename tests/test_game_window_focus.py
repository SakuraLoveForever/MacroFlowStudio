"""Game window focus protection uses external events and background-only input."""
from types import SimpleNamespace
import os
import subprocess
import sys
import textwrap
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution import background_policy as policy
from macroflow.execution.player import MacroPlayer, apps, core, window
from macroflow.input import game_window_focus as focus, wininput
from macroflow.services.playback import PlaybackService


class GameWindowFocusTests(TestCase):
    def setUp(self):
        self.addCleanup(focus.set_game_focus_protection, False)
        self.api = self.enterContext(patch.object(wininput, 'user32'))
        self.api.GetForegroundWindow.return_value = 100
        self.api.SetWinEventHook.return_value = 700
        self.api.IsIconic.return_value = False
        self.identities = {
            100: (100, 1, r'c:\apps\editor.exe'),
            200: (200, 2, r'c:\game\microclient.exe'),
            201: (201, 3, r'c:\game\ssjj_battleclient_unity.exe'),
        }
        self.enterContext(patch.object(focus, 'window_identity', side_effect=self.identities.get))

    def event(self, guard, hwnd, *, hook=700):
        self.api.GetForegroundWindow.return_value = hwnd
        guard._foreground_changed(hook, 3, hwnd, 0, 0, 1, 0)

    def test_game_and_titleless_battle_windows_restore_last_non_game_foreground(self):
        guard = focus.GameWindowFocusGuard()
        guard.set_enabled(True)
        self.assertTrue(focus.game_focus_protection_enabled())
        self.event(guard, 200)
        self.event(guard, 201)
        self.assertEqual([item.args[0].value for item in self.api.SetForegroundWindow.call_args_list], [100, 100])
        guard.close()
        self.api.UnhookWinEvent.assert_called_once_with(700)
        self.assertFalse(focus.game_focus_protection_enabled())

    def test_stale_unknown_reused_and_suspended_events_never_restore_another_window(self):
        guard = focus.GameWindowFocusGuard()
        guard.set_enabled(True)
        self.api.GetForegroundWindow.return_value = 100
        guard._foreground_changed(700, 3, 200, 0, 0, 1, 0)
        self.event(guard, 200, hook=699)
        self.event(guard, 999)
        self.identities[100] = (100, 99, r'c:\apps\replacement.exe')
        self.event(guard, 200)
        self.api.SetForegroundWindow.assert_not_called()
        guard.close()
        self.api.GetForegroundWindow.return_value = 100
        guard = focus.GameWindowFocusGuard(suspended=lambda: True)
        guard.set_enabled(True)
        self.event(guard, 201)
        self.api.SetForegroundWindow.assert_not_called()
        guard.close()

    def test_hook_failure_and_toggle_off_leave_normal_activation_available(self):
        guard = focus.GameWindowFocusGuard()
        self.api.SetWinEventHook.return_value = 0
        with self.assertRaises(OSError):
            guard.set_enabled(True)
        self.assertFalse(focus.game_focus_protection_enabled())
        self.api.SetWinEventHook.return_value = 700
        guard.set_enabled(True)
        guard.set_enabled(False)
        self.event(guard, 200)
        self.api.SetForegroundWindow.assert_not_called()
        self.assertFalse(focus.blocks_game_activation(200))

    def test_protected_game_activation_is_rejected_and_show_uses_noactivate(self):
        focus.set_game_focus_protection(True)
        with (patch.object(wininput, 'is_window', return_value=True),
              patch.object(wininput, 'show_window_no_activate', return_value=True) as show):
            self.assertFalse(wininput.activate_window(201))
            self.assertTrue(wininput.show_window(201))
        show.assert_called_once_with(201)
        self.api.SetForegroundWindow.assert_not_called()
        self.api.ShowWindowAsync.assert_not_called()


class GameBackgroundInputTests(TestCase):
    def setUp(self):
        self.addCleanup(focus.set_game_focus_protection, False)
        self.player = MacroPlayer()
        self.player.execution_display = None
        self.enterContext(patch.object(policy, 'is_game_window', side_effect=lambda hwnd: hwnd == 200))
        policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: True, policy.NO_FOCUS_KEY: False})
        self.enterContext(patch('macroflow.execution.private_execution.private_execution_requested', return_value=False))
        self.enterContext(patch.object(core, 'is_window', return_value=True))
        self.enterContext(patch.object(window, 'is_window', return_value=True))

    def test_unsupported_game_input_and_unbound_input_stop_before_desktop_events(self):
        for hwnd in (200, None):
            with (self.subTest(hwnd=hwnd),
                  patch.object(self.player, '_route_background_battle_input', return_value=False),
                  patch.object(core, 'send_key') as send,
                  patch.object(window, 'activate_window') as activate,
                  self.assertRaisesRegex(policy.NoFocusError, '游戏窗口不抢焦点')):
                self.player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 0}], hwnd=hwnd)
            send.assert_not_called()
            activate.assert_not_called()

    def test_explicit_non_game_binding_keeps_normal_input_and_focus(self):
        policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: True, policy.NO_FOCUS_KEY: False})
        with (patch.object(core, 'activate_window', return_value=True) as activate,
              patch.object(core, 'is_window_process_foreground', return_value=False),
              patch.object(window, 'is_window_process_foreground', return_value=True),
              patch.object(core, 'send_key') as send):
            self.player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 0}], hwnd=100)
        activate.assert_called_once_with(100)
        self.assertEqual(send.call_args_list, [call(87, True), call(87, False)])

    def test_existing_game_background_route_runs_with_background_preference_off(self):
        from macroflow.execution import ssjj_background_replay as replay
        channel = Mock()
        scope = Mock()
        scope.__enter__ = Mock(return_value=channel)
        scope.__exit__ = Mock()
        with (patch.object(replay, 'bound_battle_pid', return_value=2),
              patch.object(replay, 'open_player_battle_replay', return_value=scope),
              patch.object(core, 'send_key') as send,
              patch.object(core, 'activate_window') as activate):
            self.player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 0}], hwnd=200)
        channel.execute.assert_called_once()
        send.assert_not_called()
        activate.assert_not_called()

    def test_rebind_and_immediate_policy_changes_update_current_target(self):
        self.player.running = True
        self.player._runtime_target_hwnd = 100
        self.player.on_target_window_request = Mock(return_value=200)
        self.player._execute_action({'type': 'rebind_window'}, 100)
        self.assertTrue(policy.player_no_focus(self.player))
        policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: False, policy.NO_FOCUS_KEY: False})
        self.assertFalse(policy.player_no_focus(self.player))
        policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: True, policy.NO_FOCUS_KEY: False})
        self.assertTrue(policy.player_no_focus(self.player))
        self.player.on_target_window_request.return_value = 100
        self.player._execute_action({'type': 'rebind_window'}, 200)
        self.assertFalse(policy.player_no_focus(self.player))

    def test_explicit_activate_game_reports_policy_before_calling_windows(self):
        with (patch.object(apps, 'resolve_window_signature', return_value=SimpleNamespace(hwnd=200)),
              patch.object(apps, 'activate_window') as activate,
              self.assertRaisesRegex(policy.NoFocusError, '游戏窗口不抢焦点')):
            self.player._execute_activate_window({'window': {}})
        activate.assert_not_called()

    def test_rebind_from_game_restores_only_the_runs_requested_activation(self):
        for requested in (True, False):
            with (self.subTest(activate_target=requested),
                  patch.object(self.player, '_route_background_battle_input', return_value=False),
                  patch.object(self.player, '_log_foreground_thief'),
                  patch.object(core, 'activate_window') as startup_activate,
                  patch.object(window, 'is_window_process_foreground', return_value=False),
                  patch.object(window, 'activate_window', return_value=True) as activate,
                  patch.object(core, 'send_key') as send):
                events = Mock()
                events.attach_mock(activate, 'activate')
                events.attach_mock(send, 'send')
                self.player.on_target_window_request = Mock(return_value=100)
                self.player.play([
                    {'type': 'rebind_window'},
                    {'type': 'key_press', 'vk': 87, 'hold_ms': 0},
                ], hwnd=200, activate_target=requested)
                expected = [call.activate(100)] if requested else []
                self.assertEqual(events.mock_calls, expected + [call.send(87, True), call.send(87, False)])
                startup_activate.assert_not_called()
                self.assertIsNone(self.player._foreground_activation_requested)

    def test_toggle_off_during_run_restores_only_the_runs_requested_activation(self):
        for requested in (True, False):
            policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: True, policy.NO_FOCUS_KEY: False})

            def disable_after_delay(index, total):
                if index == 1:
                    policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: False, policy.NO_FOCUS_KEY: False})

            with (self.subTest(activate_target=requested),
                  patch.object(self.player, '_route_background_battle_input', return_value=False),
                  patch.object(self.player, '_log_foreground_thief'),
                  patch.object(core, 'activate_window') as startup_activate,
                  patch.object(window, 'is_window_process_foreground', return_value=False),
                  patch.object(window, 'activate_window', return_value=True) as activate,
                  patch.object(core, 'send_key') as send):
                events = Mock()
                events.attach_mock(activate, 'activate')
                events.attach_mock(send, 'send')
                self.player.play([
                    {'type': 'delay', 'ms': 0},
                    {'type': 'key_press', 'vk': 87, 'hold_ms': 0},
                ], hwnd=200, activate_target=requested, on_action=disable_after_delay)
                expected = [call.activate(200)] if requested else []
                self.assertEqual(events.mock_calls, expected + [call.send(87, True), call.send(87, False)])
                startup_activate.assert_not_called()
                self.assertIsNone(self.player._foreground_activation_requested)

    def test_rebind_to_game_and_live_toggle_on_stop_hardware_input(self):
        for transition in ('rebind', 'toggle'):
            with (self.subTest(transition=transition),
                  patch.object(self.player, '_route_background_battle_input', return_value=False),
                  patch.object(core, 'is_window_process_foreground', return_value=True),
                  patch.object(core, 'activate_window') as startup_activate,
                  patch.object(window, 'activate_window') as activate,
                  patch.object(core, 'send_key') as send):
                if transition == 'rebind':
                    hwnd = 100
                    self.player.on_target_window_request = Mock(return_value=200)
                    first = {'type': 'rebind_window'}
                    on_action = None
                else:
                    hwnd = 200
                    policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: False, policy.NO_FOCUS_KEY: False})
                    first = {'type': 'delay', 'ms': 0}

                    def on_action(index, total):
                        if index == 1:
                            policy.apply_policy(self.player, {focus.GAME_FOCUS_KEY: True, policy.NO_FOCUS_KEY: False})

                with self.assertRaisesRegex(policy.NoFocusError, '游戏窗口不抢焦点'):
                    self.player.play([first, {'type': 'key_press', 'vk': 87, 'hold_ms': 0}],
                                     hwnd=hwnd, on_action=on_action)
                startup_activate.assert_not_called()
                activate.assert_not_called()
                send.assert_not_called()
                self.assertIsNone(self.player._foreground_activation_requested)

    def test_policy_does_not_invent_run_authorization_for_existing_callers(self):
        for player in (SimpleNamespace(running=True, _activate_target=False),
                       Mock(running=True, _activate_target=False)):
            with self.subTest(player=type(player).__name__):
                policy.apply_policy(player, {focus.GAME_FOCUS_KEY: False, policy.NO_FOCUS_KEY: False})
                self.assertFalse(player._activate_target)

    def test_setting_updates_both_players_and_persists_only_a_successful_toggle(self):
        from macroflow.ui.qt.context import AppContext
        service = SimpleNamespace(player=self.player)
        hotkey = SimpleNamespace(player=MacroPlayer())
        context = SimpleNamespace(
            _game_focus_guard=Mock(), settings={}, playback=service, hotkey_playback=hotkey,
            save_settings=Mock(), noticeRequested=Mock(),
        )
        self.assertTrue(AppContext.set_game_window_focus(context, True))
        self.assertTrue(context.settings[focus.GAME_FOCUS_KEY])
        self.assertTrue(vars(hotkey.player)['_game_windows_no_focus'])
        context.save_settings.assert_called_once_with()
        context._game_focus_guard.set_enabled.side_effect = OSError('hook unavailable')
        self.assertFalse(AppContext.set_game_window_focus(context, False))
        self.assertTrue(context.settings[focus.GAME_FOCUS_KEY])
        context.noticeRequested.emit.assert_called_once()


class GameFocusSettingsTests(TestCase):
    def test_checkbox_loads_saved_setting_and_calls_immediate_toggle(self):
        code = '''
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QCheckBox
            from macroflow.input.game_window_focus import GAME_FOCUS_KEY
            from macroflow.ui.qt.pages.settings import SettingsPage
            app = QApplication([])
            context = SimpleNamespace(settings={GAME_FOCUS_KEY: True},
                                      set_game_window_focus=Mock(return_value=True))
            page = SimpleNamespace(context=context)
            page._check = lambda key, text, default=False: QCheckBox(text)
            page._set = Mock()
            card = SettingsPage._build_execution_card(page)
            option = next(box for box in card.findChildren(QCheckBox)
                           if box.accessibleName() == '游戏窗口不抢焦点')
            assert option.isChecked()
            option.setChecked(False)
            context.set_game_window_focus.assert_called_once_with(False)
            context.set_game_window_focus.return_value = False
            option.setChecked(True)
            assert not option.isChecked()
            assert not card.isVisible()
        '''
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', textwrap.dedent(code)],
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
            capture_output=True, text=True, encoding='utf-8', timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
