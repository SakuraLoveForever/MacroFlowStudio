"""Background-first input: prefer the battle channel and use verified foreground fallback."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.core.models import MacroScript, Workflow
from macroflow.execution.background_policy import apply_policy
from macroflow.execution.player import MacroPlayer, core, guards, modules, window
from macroflow.execution.ssjj_aim import _AimInput
from macroflow.services.playback import PlaybackService


class StrictNoFocusTests(TestCase):
    def setUp(self):
        self.events = []
        self.service = PlaybackService(self.events.append)
        self.player = self.service.player
        self.player.execution_display = None
        apply_policy(self.player, {'background_no_focus': True})
        self.enterContext(patch('macroflow.execution.private_execution.private_execution_requested',
                                return_value=False))

    def test_startup_skips_focus_lock_and_window_activation_for_background_actions(self):
        self.service.focus_enabled = True
        guard = Mock()
        self.service.set_focus_guard(guard)
        with (patch.object(core, 'is_window', return_value=True),
              patch.object(core, 'is_window_process_foreground', return_value=False),
              patch.object(core, 'activate_window', return_value=True) as activate):
            script = MacroScript(actions=[{'type': 'delay', 'ms': 0}])
            self.assertTrue(self.service.start_script(script, hwnd=15, activation_hwnd=25))
            self.assertTrue(self.service.wait(5))
            self.assertTrue(self.service.last_ok, self.service.last_error)
        guard.start.assert_not_called()
        activate.assert_not_called()

    def test_foreground_action_switches_when_needed_then_workflow_continues(self):
        plan = Workflow(steps=[
            {'kind': 'script', 'action': {'type': 'key_press', 'vk': 87, 'hold_ms': 0}, 'repeats': 2},
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 1},
        ])
        with (patch.object(core, 'is_window', return_value=True),
              patch.object(window, 'is_window', return_value=True),
              patch.object(window, 'is_window_process_foreground', side_effect=[False, True, True]),
              patch.object(window, 'activate_window') as activate,
              patch.object(core, 'send_key') as send):
            self.assertTrue(self.service.start_workflow(plan, hwnd=15, include_global_modules=False))
            self.assertTrue(self.service.wait(5))
        self.assertTrue(self.service.last_ok, self.service.last_error)
        self.assertEqual([event['row'] for event in self.events if event['kind'] == 'workflow_step'], [1, 2])
        self.assertEqual([step['repeats'] for step in plan.steps], [0, 0])
        activate.assert_called_once_with(15)
        self.assertEqual(send.call_args_list, [call(87, True), call(87, False)] * 2)

    def test_guard_activation_and_module_click_share_foreground_fallback(self):
        with (patch.object(guards, 'is_window', return_value=True),
              patch.object(window, 'is_window', return_value=True),
              patch.object(window, 'is_window_process_foreground', side_effect=[False, True, True]),
              patch.object(window, 'activate_window') as activate,
              patch.object(modules, 'send_move_absolute') as move,
              patch.object(modules, 'send_button') as button,
              patch.object(self.player, '_park_mouse_after_click'),
              patch.object(self.player, '_wait')):
            self.player.handle_guard_hit({'log_subject': '任务模块', 'activation_hwnd': 15,
                                          'hwnd': 15, 'click': (100, 200)})
        activate.assert_called_once_with(15)
        move.assert_called_once_with(100, 200)
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_unconfirmed_foreground_stops_before_clicking(self):
        with (patch.object(core, 'is_window', return_value=True),
              patch.object(window, 'is_window', return_value=True),
              patch.object(window, 'is_window_process_foreground', return_value=False),
              patch.object(window, 'activate_window') as activate,
              patch.object(core, 'send_move_absolute') as move,
              patch.object(core, 'send_button') as click):
            with self.assertRaisesRegex(Exception, '未确认目标窗口进入前台'):
                self.player.play([{'type': 'click', 'x': 100, 'y': 200}], hwnd=15)
        activate.assert_called_once_with(15)
        move.assert_not_called()
        click.assert_not_called()

    def test_background_bind_failure_preserves_reason_and_never_requests_foreground(self):
        reader = Mock(pid=99)
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input',
                    side_effect=RuntimeError('测试后台连接失效'))):
            with self.assertRaisesRegex(Exception, '测试后台连接失效'):
                _AimInput(self.player, reader, 47)
        reader.require_foreground.assert_not_called()

    def test_frida_transport_failure_stops_workflow_without_replaying_the_row(self):
        from frida import TransportError
        from macroflow.execution import ssjj_navigation as navigation

        reader = Mock(pid=99)
        reader_scope = Mock()
        reader_scope.__enter__ = Mock(return_value=reader)
        reader_scope.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(SSJJReader=Mock(return_value=reader_scope),
                                 GameUnavailable=type('GameUnavailable', (RuntimeError,), {}))
        plan = Workflow(steps=[
            {'kind': 'script', 'action': {'type': 'ssjj_route', 'map_id': 47,
             'points': [(0, 0, 0), (100, 0, 0)]}, 'repeats': 1},
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 0}, 'repeats': 1},
        ])
        failure = TransportError('测试 Frida 连接中断')
        with (patch.object(navigation, 'plugin', plugin),
              patch.object(navigation, 'follow_route') as follow,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input',
                    side_effect=[failure, Mock()]) as bind):
            self.assertTrue(self.service.start_workflow(plan, include_global_modules=False))
            self.assertTrue(self.service.wait(5))
        self.assertFalse(self.service.last_ok)
        self.assertIn('后台绑定失败', self.service.last_error)
        self.assertIn('测试 Frida 连接中断', self.service.last_error)
        self.assertEqual([event['row'] for event in self.events if event['kind'] == 'workflow_step'], [1])
        self.assertEqual([step['repeats'] for step in plan.steps], [1, 1])
        self.assertFalse(any(event['kind'] == 'workflow_restarted' for event in self.events))
        bind.assert_called_once()
        follow.assert_not_called()
        reader.require_foreground.assert_not_called()

    def test_private_input_still_takes_precedence(self):
        reader = Mock(pid=99)
        workspace = SimpleNamespace(process=Mock(), verify=Mock())
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=workspace),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input') as private,
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input') as desktop):
            route = _AimInput(self.player, reader, 47)
        self.assertIs(route.route, private.return_value)
        desktop.assert_not_called()
        reader.require_foreground.assert_not_called()

    def test_managed_python_input_also_uses_the_desktop_when_needed(self):
        directory = Path('.tmp/strict-no-focus')
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory) as folder:
            path = Path(folder) / 'logic.py'
            path.write_text(
                'def main(ctx):\n'
                '    try:\n'
                "        ctx.action('key_press', vk=87, hold_ms=0)\n"
                '    except Exception:\n'
                '        pass\n'
                "    ctx.log('后续脚本继续')\n",
                encoding='utf-8',
            )
            script = MacroScript(actions=[{'type': 'python_script', 'path': str(path.resolve())}])
            with patch.object(core, 'send_key') as send:
                self.assertTrue(self.service.start_script(script))
                self.assertTrue(self.service.wait(10))
        self.assertTrue(self.service.last_ok, self.service.last_error)
        self.assertEqual(send.call_args_list, [call(87, True), call(87, False)])
        self.assertTrue(any('后续脚本继续' in event.get('text', '') for event in self.events))

    def test_unchecked_policy_keeps_regular_foreground_keys(self):
        player = MacroPlayer()
        apply_policy(player, {'background_no_focus': False})
        with patch.object(core, 'send_key') as send:
            player.play([{'type': 'key_press', 'vk': 87, 'hold_ms': 0}])
        self.assertEqual([call.args for call in send.call_args_list], [(87, True), (87, False)])

    def test_challenge_without_a_workspace_uses_its_verified_foreground_window(self):
        from tools.ssjj_challenge_battle import ChallengeBattle

        battle = ChallengeBattle(player=self.player)
        session = SimpleNamespace(process_input=None, reader=Mock(), owns_window=Mock(return_value=True),
                                  active=Mock(), has_focus=Mock(return_value=True))
        session.reader.game_window.return_value = 15
        with (patch('tools.ssjj_challenge_battle.desktop_key_down', return_value=False),
              patch('tools.ssjj_challenge_battle._battle_focus_target', return_value=15),
              patch('tools.ssjj_challenge_battle.activate_window') as activate,
              patch('tools.ssjj_challenge_battle._focus_window')):
            battle._acquire_focus(session, force=True)
        activate.assert_called_once_with(15)

    def test_mojin_background_bind_failure_is_terminal(self):
        from contextlib import ExitStack
        from tools.ssjj_mojin_attack import _bind_workspace

        with (ExitStack() as resources,
              patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input',
                    side_effect=OSError('测试摸金输入失败'))):
            with self.assertRaisesRegex(Exception, '测试摸金输入失败'):
                _bind_workspace(resources, self.player, Mock(pid=99))

    def test_standalone_rift_navigation_can_open_its_foreground_reader(self):
        from macroflow.execution import ssjj_rift_navigation as rift

        reader = Mock(side_effect=RuntimeError('测试已进入读条'))
        with patch.object(rift, 'plugin', SimpleNamespace(SSJJReader=reader)):
            with self.assertRaisesRegex(Exception, '测试已进入读条'):
                rift.run_rift_navigation(self.player, timeout_seconds=1)
        reader.assert_called_once()
