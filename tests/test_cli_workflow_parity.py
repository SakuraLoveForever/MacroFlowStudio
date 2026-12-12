"""Run terminal workflows through the shared guard and restart executor."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow import cli
from macroflow.core import storage
from macroflow.core.module_schema import new_action_module
from macroflow.services.playback import PlaybackService


class WorkflowParityTests(unittest.TestCase):
    def setUp(self):
        workspace = Path('.tmp/cli-workflow-parity-tests')
        workspace.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=workspace))).resolve()
        self.path = self.root / 'workflow.json'
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))
        self.enterContext(patch.object(storage, 'TEMPLATE_REGIONS_PATH', self.root / 'modules.json'))
        self.enterContext(patch.object(storage, 'load_app_settings', return_value={}))
        self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.error = self.enterContext(redirect_stderr(StringIO()))

    def write_workflow(self, steps):
        self.path.write_text(json.dumps({'name': '命令行功能验证', 'steps': steps}), encoding='utf-8')

    def run_cli(self, *options):
        return cli.main(['workflow', 'run', str(self.path), '--headless', '--timeout', '10', *options])

    def test_independent_guard_options_reach_normal_and_supervised_runs(self):
        cases = (
            ((), (True, True)),
            (('--no-workflow-globals',), (False, True)),
            (('--no-script-globals',), (True, False)),
            (('--no-globals',), (False, False)),
            (('--no-workflow-globals', '--no-script-globals'), (False, False)),
        )
        original_start = PlaybackService.start_workflow
        for recovery in (False, True):
            for flags, expected in cases:
                with self.subTest(recovery=recovery, flags=flags):
                    self.write_workflow([{'action': {'type': 'delay', 'ms': 1}}])
                    observed = []

                    def inspect_start(playback, workflow, **options):
                        observed.append((options['include_global_modules'], options['include_script_globals']))
                        return original_start(playback, workflow, **options)

                    with (patch.object(PlaybackService, 'start_workflow', inspect_start),
                          patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock())):
                        result = self.run_cli(*flags, *(('--recover',) if recovery else ()))
                    self.assertEqual(result, 0, self.error.getvalue())
                    self.assertEqual(observed, [expected])

    def test_script_only_globals_fire_without_registering_workflow_globals(self):
        guard_log = self.root / 'guard_log.py'
        guard_log.write_text('def main(ctx):\n    ctx.log("SCRIPT_SCOPE_FIRED")\n', encoding='utf-8')
        module = new_action_module(
            name='脚本级验证', category='special', start_delay_ms=0,
            on_success_actions=[{'type': 'python_script', 'path': str(guard_log)}],
        )
        storage.save_module_objects({'script_guard': module})
        script = self.root / 'script.json'
        script.write_text(json.dumps({'name': '脚本级验证', 'actions': [
            {'type': 'global_detect', 'module_ref': True, 'module_key': 'script_guard'},
            {'type': 'delay', 'ms': 20},
        ]}), encoding='utf-8')
        # A disabled workflow scope must not resolve this missing reference.
        self.write_workflow([
            {'kind': 'global_module', 'config': {'module_key': 'missing_workflow_guard'}},
            {'kind': 'script', 'script': str(script)},
        ])
        self.assertEqual(self.run_cli('--no-workflow-globals'), 0, self.output.getvalue())
        self.assertIn('SCRIPT_SCOPE_FIRED', self.output.getvalue())

    def test_workflow_only_globals_fire_without_resolving_script_globals(self):
        handler = self.root / 'workflow_guard.py'
        handler.write_text('def main(ctx):\n    ctx.log("WORKFLOW_SCOPE_FIRED")\n', encoding='utf-8')
        storage.save_module_objects({'workflow_guard': new_action_module(
            name='工作流级验证', category='special', start_delay_ms=0,
            on_success_actions=[{'type': 'python_script', 'path': str(handler)}],
        )})
        script = self.root / 'script.json'
        script.write_text(json.dumps({'name': '工作流级验证', 'actions': [
            {'type': 'global_detect', 'module_ref': True, 'module_key': 'missing_script_guard'},
            {'type': 'delay', 'ms': 20},
        ]}), encoding='utf-8')
        self.write_workflow([
            {'kind': 'global_module', 'config': {'module_key': 'workflow_guard'}},
            {'kind': 'script', 'script': str(script)},
        ])
        self.assertEqual(self.run_cli('--no-script-globals'), 0, self.output.getvalue())
        self.assertIn('WORKFLOW_SCOPE_FIRED', self.output.getvalue())

    def test_disabled_workflow_guard_plugin_is_skipped_without_consuming_repeats(self):
        for flags in (('--no-workflow-globals',), ('--no-globals',)):
            with self.subTest(flags=flags):
                self.write_workflow([
                    {'kind': 'plugin', 'plugin': 'process_absence_restart', 'repeats': 3},
                    {'action': {'type': 'delay', 'ms': 1}, 'repeats': 1},
                ])
                self.assertEqual(self.run_cli(*flags, '--timeout', '.25'), 0, self.output.getvalue())
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                self.assertEqual([step['repeats'] for step in saved['steps']], [3, 0])

    def test_restart_action_runs_again_and_reports_reason_with_or_without_supervision(self):
        source = self.root / 'restart.py'
        counter = self.root / 'runs.txt'
        source.write_text(
            'from pathlib import Path\n'
            'def main(ctx):\n'
            f'    counter = Path({str(counter)!r})\n'
            '    count = int(counter.read_text()) if counter.exists() else 0\n'
            '    counter.write_text(str(count + 1))\n'
            '    if count == 0:\n'
            '        ctx.action("restart_workflow", restart_workflow_target_row=1,\n'
            '                   restart_workflow_restore_repeats=True, trigger_reason="CLI_RESTART_VERIFIED")\n'
            '    ctx.log("RESTART_STEP_FINISHED")\n', encoding='utf-8')
        for recover in (False, True):
            with self.subTest(recover=recover):
                counter.unlink(missing_ok=True)
                self.output.seek(0)
                self.output.truncate()
                self.write_workflow([
                    {'kind': 'script', 'script': str(source), 'repeats': 1},
                    {'action': {'type': 'delay', 'ms': 1}, 'repeats': 1},
                ])
                with (patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()),
                      patch('macroflow.execution.player.MacroPlayer._execute_close_app'),
                      patch('macroflow.services.workflow.close_targets', return_value=False)):
                    result = self.run_cli('--no-globals', *(('--recover',) if recover else ()))
                self.assertEqual(result, 0, self.output.getvalue())
                self.assertEqual(counter.read_text(), '2')
                self.assertEqual(self.output.getvalue().count('RESTART_STEP_FINISHED'), 1)
                self.assertIn('[重启] CLI_RESTART_VERIFIED', self.output.getvalue())
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                self.assertEqual([step['repeats'] for step in saved['steps']], [0, 0])


if __name__ == '__main__':
    unittest.main()
