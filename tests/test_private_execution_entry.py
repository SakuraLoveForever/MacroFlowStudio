"""Exercise service, workflow and Python entry points without desktop input."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core.models import MacroScript, Workflow
from macroflow.core.storage import save_script
from macroflow.execution import private_execution as policy
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player import core, guards, window
from macroflow.execution.player.base import INPUT_ACTION_KINDS
from macroflow.input import wininput
from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext


class PrivateExecutionEntryTests(TestCase):
    def setUp(self):
        self.session = self.enterContext(patch.object(policy, 'current_workspace', return_value=object()))
        self.events = []
        self.service = PlaybackService(self.events.append)
        self.service.player.execution_display = None
        self.service.focus_enabled = True
        self.guard = Mock()
        self.prepare = Mock(side_effect=AssertionError('focus preparation'))
        self.service.set_focus_guard(self.guard, prepare=self.prepare)
        self.service.set_guard_poll(Mock(side_effect=AssertionError('global guard poll')))
        self.service.set_scheduled_sweep(Mock(side_effect=AssertionError('scheduled plugin')))
        for module in (core, guards, window):
            for name in ('activate_window', 'send_key', 'send_button', 'send_move_relative', 'set_cursor_pos'):
                if hasattr(module, name):
                    self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
        for name in ('BlockInput', 'SendInput', 'SetForegroundWindow', 'SetCursorPos', 'SwitchDesktop'):
            self.enterContext(patch.object(wininput.user32, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(wininput, '_send_input_direct', side_effect=AssertionError('native input')))
        Path('.tmp/private-desktop-combat').mkdir(parents=True, exist_ok=True)
        self.temp = self.enterContext(TemporaryDirectory(dir='.tmp/private-desktop-combat'))

    def wait(self, expected=True):
        self.assertTrue(self.service.wait(10))
        self.assertEqual(self.service.last_ok, expected, self.service.last_error)
        self.assertNotIn('_private_execution', vars(self.service.player))
        self.assertTrue(self.service.focus_enabled)
        self.guard.start.assert_not_called()
        self.guard.block.assert_not_called()
        self.prepare.assert_not_called()

    def test_python_script_entry_reaches_navigate_and_aim_with_focus_enabled(self):
        path = Path(self.temp) / 'logic.py'
        path.write_text('def main(ctx):\n    ctx.navigate(1, 2, 3, map_id=109000)\n    ctx.aim(1)\n    ctx.wait(ms=1)\n', encoding='utf-8')
        script = MacroScript(name='private-python', actions=[{'type': 'python_script', 'path': str(path.resolve())}], settings={})
        observed = []
        def receive(player, action, **options):
            self.assertTrue(policy.is_private_execution(player))
            self.assertFalse(player._activate_target)
            self.assertIsNone(player._activation_hwnd)
            observed.append(action['type'])
            # Simulate desktop visibility/session observations changing mid-run.
            self.session.return_value = None
        with (patch('tools.ssjj_mojin_actions.execute_mojin_action', side_effect=receive),
              patch('macroflow.execution.ssjj_challenge_actions.run_challenge_action', side_effect=receive)):
            self.assertTrue(self.service.start_script(script, activate_target=True, activation_hwnd=444))
            self.wait()
        self.assertEqual(observed, ['ssjj_mojin_navigate', 'ssjj_challenge_aim'])

    def test_workflow_entry_skips_activation_preparation_and_minimizer(self):
        path = Path(self.temp) / 'script.json'
        save_script(MacroScript(name='private', actions=[{'type': 'ssjj_mojin_navigate', 'map_id': 109000,
                                                        'target': [1, 2, 3]}]), path)
        workflow = Workflow(name='private-flow', steps=[{'script': str(path.resolve()), 'repeats': 1}],
                            foreground_minimize_processes=['notepad'])
        with (patch('macroflow.services.activation.activation_settings', return_value=(True, {}, 0)),
              patch('macroflow.services.activation.resolve_activation_hwnd', side_effect=AssertionError('resolve activation')),
              patch('macroflow.services.activation.prepare_activation', side_effect=AssertionError('prepare activation')),
              patch('macroflow.input.foreground_guard.minimize_listed_foreground', side_effect=AssertionError('minimize')),
              patch('tools.ssjj_mojin_actions.execute_mojin_action') as navigate):
            self.assertTrue(self.service.start_workflow(workflow, test_mode=True))
            self.wait()
        navigate.assert_called_once()

    def test_every_generic_os_input_action_is_rejected_at_real_service_entry(self):
        for kind in INPUT_ACTION_KINDS | {'recorded_input', 'activate_window'}:
            with self.subTest(kind=kind):
                script = MacroScript(actions=[{'type': kind}], settings={})
                self.assertTrue(self.service.start_script(script))
                self.wait(expected=False)
                self.assertIn('无法投递系统键鼠动作', self.service.last_error)
                self.assertEqual(self.service.player._held_keys, set())
                self.assertEqual(self.service.player._held_buttons, set())

    def test_bound_unity_workspace_is_selected_before_focus_lock(self):
        self.session.return_value = None
        script = MacroScript(actions=[{'type': 'delay', 'ms': 1}], settings={})
        with (patch('win32gui.GetClassName', return_value='UnityWndClass'),
              patch('win32process.GetWindowThreadProcessId', return_value=(12, 321)),
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=object()) as probe,
              patch.object(core, 'is_window', return_value=True)):
            self.assertTrue(self.service.start_script(script, hwnd=555, activation_hwnd=444))
            self.wait()
        probe.assert_called_once_with(321)

    def test_direct_player_play_cleans_scope_on_failure_and_keeps_native_next_run(self):
        player = MacroPlayer()
        with self.assertRaisesRegex(RuntimeError, '无法投递系统键鼠动作'):
            player.play([{'type': 'key_press', 'vk': 87}])
        self.assertNotIn('_private_execution', vars(player))
        self.session.return_value = None
        with patch.object(core, 'send_key') as send:
            player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 0}])
        self.assertEqual(send.call_count, 2)
        self.assertNotIn('_private_execution', vars(player))

    def test_service_native_next_run_restores_focus_and_activation(self):
        script = MacroScript(actions=[{'type': 'delay', 'ms': 0}], settings={})
        self.assertTrue(self.service.start_script(script))
        self.wait()
        self.session.return_value = None
        self.prepare.side_effect = None
        self.service.set_guard_poll(lambda: None)
        self.service.set_scheduled_sweep(lambda: None)
        with (patch.object(core, 'is_window', return_value=True),
              patch.object(core, 'activate_window', return_value=True) as activate):
            self.assertTrue(self.service.start_script(script, activation_hwnd=444))
            self.assertTrue(self.service.wait(5))
            self.assertTrue(self.service.last_ok, self.service.last_error)
        self.prepare.assert_called_once_with()
        self.guard.block.assert_called_once_with()
        self.guard.release.assert_called_once_with()
        activate.assert_called_once_with(444)
        self.assertNotIn('_private_execution', vars(self.service.player))

    def test_default_without_binding_does_not_probe_processes(self):
        self.session.return_value = None
        with patch('macroflow.execution.ssjj_workspace_input.workspace_battle', side_effect=AssertionError('scan')):
            self.assertFalse(policy.private_execution_requested())
            with patch('win32gui.GetClassName', return_value='OtherWindow'):
                self.assertFalse(policy.private_execution_requested(555))

    def test_nested_scope_stays_private_through_reset_and_visibility_changes(self):
        player = MacroPlayer()
        with policy.private_execution_scope(player):
            self.session.return_value = None
            player.reset_workflow_runtime()
            with policy.private_execution_scope(player):
                self.assertTrue(policy.is_private_execution(player))
            self.assertTrue(policy.is_private_execution(player))
        self.assertFalse(policy.is_private_execution(player))
        self.assertNotIn('_private_execution', vars(player))

    def test_private_display_validation_ignores_physical_foreground(self):
        player = MacroPlayer(execution_display='auto')
        with (policy.private_execution_scope(player),
              patch.object(window, 'get_foreground_window_info', side_effect=AssertionError('foreground'))):
            player._validate_execution_display(None, keyboard=True)

    def test_qt_prepare_and_focus_callbacks_skip_english_and_activation(self):
        context = SimpleNamespace(bound_hwnd=555, settings={'switch_english_input_enabled': True},
                                  _append_log=Mock(), playback=self.service)
        with patch('macroflow.ui.qt.context.force_english_input', side_effect=AssertionError('English input')):
            AppContext._prepare_focus(context)
            AppContext._ensure_input_focus(context, self.service.player)

    def test_player_positional_call_keeps_existing_call_signature(self):
        player = MacroPlayer()
        player.play([{'type': 'delay', 'ms': 0}], 1, None)
        self.assertNotIn('_private_execution', vars(player))
