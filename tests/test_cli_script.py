import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from macroflow import cli
from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.services.actions import ACTION_SPECS
from macroflow.services.playback import PlaybackService


class ScriptCliTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/script-cli-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.path = self.directory / '测试 脚本.json'
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.settings = self.enterContext(patch('macroflow.core.storage.load_app_settings', return_value={}))
        self.enterContext(patch('macroflow.core.storage.BASE_DIR', self.directory))
        self.enterContext(patch.dict(sys.modules, {'macroflow.ui.qt.cli_execution_mini': None}))
        self.f12 = self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False))

    def save(self, *actions):
        self.path.write_text(json.dumps({'name': '代码执行', 'actions': actions}), encoding='utf-8')

    def test_run_json_reuses_playback_and_bound_window(self):
        self.save({'type': 'delay', 'ms': 1})
        binding = {'title': '测试'}
        self.settings.return_value = {'bound_window': binding, 'activate_target_enabled': False}
        service = PlaybackService(on_event=cli._print_playback_event)
        with (patch('macroflow.services.playback.PlaybackService', return_value=service),
              patch('macroflow.input.wininput.resolve_window_signature', return_value=SimpleNamespace(hwnd=42)) as window,
              patch.object(service.player, 'play') as play):
            self.assertEqual(cli.main(['script', 'run', str(self.path), '--repeats', '2']), 0)
        window.assert_called_once_with(binding)
        self.assertEqual(play.call_args.kwargs['hwnd'], 42)
        self.assertEqual(play.call_args.kwargs['repeats'], 2)
        self.assertFalse(play.call_args.kwargs['activate_target'])
        self.assertIn('代码执行', self.stdout.getvalue())

    def test_run_uses_saved_no_focus_policy_before_activation_or_input(self):
        self.save({'type': 'key_press', 'vk': 87, 'hold_ms': 1})
        self.settings.return_value = {'background_no_focus': True}
        with (patch('macroflow.services.activation.resolve_activation_hwnd') as resolve,
              patch('macroflow.execution.player.core.send_key') as send):
            self.assertEqual(cli.main(['script', 'run', str(self.path), '--no-globals']), 1)
        self.assertIn('前台', self.stdout.getvalue())
        resolve.assert_not_called()
        send.assert_not_called()

    def test_no_window_binding_and_respawn_flags_apply_to_this_run_only(self):
        self.save({'type': 'delay', 'ms': 1})
        self.settings.return_value = {'bound_window': {'title': '已关闭'}}
        service = PlaybackService()
        with (patch('macroflow.services.playback.PlaybackService', return_value=service),
              patch('macroflow.input.wininput.resolve_window_signature') as resolve,
              patch.object(service, 'start_script', wraps=service.start_script) as start,
              patch.object(service.player, 'play')):
            self.assertEqual(cli.main(['script', 'run', str(self.path), '--no-window-binding',
                                       '--restart-on-respawn']), 0)
        resolve.assert_not_called()
        self.assertIsNone(start.call_args.kwargs['hwnd'])
        self.assertIs(start.call_args.args[0].settings['mojin_restart_on_respawn'], True)
        self.assertNotIn('settings', json.loads(self.path.read_text(encoding='utf-8')))

    def test_validate_and_run_use_same_editor_validation(self):
        self.save({'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': [1, 2]})
        with patch('macroflow.services.playback.PlaybackService') as service:
            self.assertEqual(cli.main(['script', 'validate', str(self.path)]), 2)
            validation = json.loads(self.stdout.getvalue())
            self.assertFalse(validation['ok'])
            self.assertIn('第 1 行', validation['errors'][0])
            self.assertEqual(cli.main(['script', 'run', str(self.path)]), 2)
        service.assert_not_called()

    def test_python_validation_does_not_run_top_level(self):
        path = self.directory / 'business.py'
        path.write_text('raise RuntimeError("must not execute")\ndef main(ctx):\n    pass\n', encoding='utf-8')
        self.assertEqual(cli.main(['script', 'validate', str(path)]), 0)
        self.assertEqual(json.loads(self.stdout.getvalue())['action_count'], 1)
        self.assertEqual(cli.main(['script', 'run', str(path)]), 1)

    def test_python_main_runs_through_script_context(self):
        path = self.directory / 'business.py'
        path.write_text('def main(ctx):\n    ctx.wait(ms=1)\n    ctx.log("Python ran")\n', encoding='utf-8')
        self.assertEqual(cli.main(['script', 'run', str(path)]), 0)
        self.assertIn('Python ran', self.stdout.getvalue())

    def test_copied_python_sources_run_independently(self):
        handwritten = self.directory / '手写A.py'
        handwritten.write_text('def main(ctx):\n    ctx.wait(ms=1)\n    ctx.log("手写执行")\n', encoding='utf-8')
        native = self.directory / '录制A.py'
        storage.save_script(MacroScript(actions=[{'type': 'delay', 'ms': 1}]), native)
        for source, before, after in ((handwritten, 'ms=1', 'ms=2'), (native, 'wait(1,', 'wait(2,')):
            with self.subTest(source=source.stem):
                original = source.read_bytes()
                copy = source.with_name(source.name.replace('A', 'B'))
                copy.write_text(original.decode('utf-8').replace(before, after), encoding='utf-8')
                self.assertNotEqual(copy.read_bytes(), original)
                for path in (source, copy):
                    self.assertEqual(cli.main(['script', 'validate', str(path)]), 0)
                    self.assertEqual(cli.main(['script', 'run', str(path), '--no-window-binding',
                                               '--no-globals']), 0)
                    self.assertIn(path.stem, self.stdout.getvalue())
                    self.assertFalse(path.with_suffix('.py.meta').exists())
                self.assertEqual(source.read_bytes(), original)

    def test_save_logs_exposes_cli_script_and_workflow_sessions(self):
        self.save({'type': 'delay', 'ms': 1})
        run_script = ['script', 'run', str(self.path), '--no-window-binding', '--no-globals']
        self.assertEqual(cli.main(run_script), 0)
        self.assertFalse((self.directory / 'logs').exists())
        self.assertEqual(cli.main([*run_script, '--save-logs']), 0)

        workflow = self.directory / 'debug.json'
        workflow.write_text(json.dumps({'name': '终端工作流', 'steps': [
            {'action': {'type': 'delay', 'ms': 1}, 'repeats': 1},
        ]}), encoding='utf-8')
        self.assertEqual(cli.main(['workflow', 'run', str(workflow),
                                   '--headless', '--no-globals', '--save-logs']), 0)

        self.stdout.truncate(0)
        self.stdout.seek(0)
        self.assertEqual(cli.main(['logs', 'list']), 0)
        sessions = json.loads(self.stdout.getvalue())
        self.assertEqual(len(sessions), 2)
        self.assertTrue(all({'event', 'trace'}.issubset(session['streams']) for session in sessions))
        for session in sessions:
            self.stdout.truncate(0)
            self.stdout.seek(0)
            self.assertEqual(cli.main(['logs', 'tail', '--session', session['id'],
                                       '--stream', 'trace', '--lines', '1']), 0)
            self.assertIn('行 1/1', self.stdout.getvalue())
            self.assertIn('delay', self.stdout.getvalue())

    def test_stop_and_timeout_wait_for_real_playback(self):
        self.save({'type': 'delay', 'ms': 30000})
        service = PlaybackService()
        with patch('macroflow.services.playback.PlaybackService', return_value=service):
            self.assertEqual(cli.main(['script', 'run', str(self.path), '--timeout', '.05']), 124)
            self.assertFalse(service.running)
            self.f12.return_value = True
            self.assertEqual(cli.main(['script', 'run', str(self.path)]), 130)
            self.assertFalse(service.running)

    def test_control_c_requests_stop_and_waits_for_worker(self):
        self.save({'type': 'delay', 'ms': 30000})
        service = PlaybackService()
        with (patch('macroflow.services.playback.PlaybackService', return_value=service),
              patch.object(service, 'wait', side_effect=KeyboardInterrupt),
              patch.object(service, 'stop', wraps=service.stop) as stop):
            self.assertEqual(cli.main(['script', 'run', str(self.path)]), 130)
        stop.assert_called_once()
        self.assertFalse(service.running)

    def test_action_catalogue_includes_registered_mojin_actions(self):
        self.assertEqual(cli.main(['action', 'list', '--json']), 0)
        actions = {item['key']: item for item in json.loads(self.stdout.getvalue())}
        self.assertEqual(set(actions), set(ACTION_SPECS))
        self.assertEqual(actions['ssjj_mojin_navigate']['defaults']['type'], 'ssjj_mojin_navigate')

    def test_run_action_uses_same_executor_and_validation(self):
        self.assertEqual(cli.main(['action', 'run', '{"type":"delay","ms":1}']), 0)
        self.assertEqual(cli.main(['action', 'run', '{"type":"not_registered"}']), 2)

    def test_mojin_position_outputs_coordinates_without_ui(self):
        position = {'map_id': 109000, 'target': [1, 2, 3]}
        with patch('macroflow.execution.mojin_position.capture_mojin_position', return_value=position):
            self.assertEqual(cli.main(['mojin', 'position']), 0)
        self.assertEqual(json.loads(self.stdout.getvalue()), position)

    def test_workflow_headless_overrides_enabled_mini(self):
        self.settings.return_value = {'execution_mini_enabled': True}
        self.path.write_text(json.dumps({'name': '测试工作流', 'steps': [
            {'action': {'type': 'delay', 'ms': 0}, 'repeats': 1},
        ]}), encoding='utf-8')
        with self.assertNoLogs('macroflow.cli', level='WARNING'):
            self.assertEqual(cli.main(['workflow', 'run', str(self.path), '--headless', '--no-globals']), 0)


if __name__ == '__main__':
    unittest.main()
