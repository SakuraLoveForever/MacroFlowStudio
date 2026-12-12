"""Backend tests for opt-in terminal recovery and checkpoint takeover."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow import cli
from macroflow.cli_recovery import CLI_CONTEXT_KEY
from macroflow.core import storage
from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, _resume_payload
from macroflow.services.recovery import RECOVERY_OPTIONS_KEY


class CliRecoveryTests(unittest.TestCase):
    def setUp(self):
        workspace = Path('.tmp/cli-recovery-tests')
        workspace.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=workspace))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))
        self.enterContext(patch.object(storage, 'load_app_settings', return_value={}))
        self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False))
        self.enterContext(patch('macroflow.execution.player.MacroPlayer._execute_close_app'))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=False))
        self.notify_failure = self.enterContext(patch(
            'macroflow.services.feishu_notifications.notify_workflow_failure'))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.error = self.enterContext(redirect_stderr(StringIO()))
        self.path = self.root / 'workflow.json'
        self.payload = {'name': '恢复测试', 'steps': [{'action': {'type': 'delay', 'ms': 1}, 'repeats': 1}]}
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')

    def run_recover(self, *options):
        return cli.main(['workflow', 'run', str(self.path), '--headless', '--recover', '--no-globals', *options])

    def snapshot_path(self, *, pid=7, suffix='.resume.json'):
        path = self.root / 'logs' / date.today().isoformat() / f'workflow_recovery_{pid}_{"f" * 32}{suffix}'
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def test_opt_in_requires_headless(self):
        self.assertEqual(cli.main(['workflow', 'run', str(self.path), '--recover']), 2)
        self.assertIn('--headless', self.error.getvalue())

    def test_real_delay_workflow_finishes_recovery_before_exit(self):
        with patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()) as spawn:
            self.assertEqual(self.run_recover('--trace'), 0)
        self.assertIn('[动作]', self.output.getvalue())
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['steps'][0]['repeats'], 0)
        self.assertFalse(list(self.root.glob('logs/*/workflow_recovery_*.json')))
        spawn.assert_called_once()
        command = spawn.call_args.args[0]
        self.assertEqual(command[1:5], ['-u', '-m', 'macroflow.cli', '--watchdog'])
        self.assertTrue(Path(command[-2]).is_relative_to(self.root))

    def test_timeout_marks_supervision_cancelled(self):
        self.payload['steps'][0]['action']['ms'] = 30000
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')
        with patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()):
            self.assertEqual(self.run_recover('--timeout', '.25'), 124)
        state, = self.root.glob('logs/*/workflow_recovery_*.json')
        self.assertEqual(json.loads(state.read_text(encoding='utf-8'))['phase'], 'cancelled')
        self.assertTrue(state.with_suffix('.cancel').exists())

    def test_feishu_opt_in_survives_watchdog_takeover(self):
        state = None

        def read_started_snapshot(command):
            nonlocal state
            state = json.loads(Path(command[-2]).read_text(encoding='utf-8'))
            return Mock()

        self.payload['steps'][0]['action']['ms'] = 30000
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')
        with patch('macroflow.cli_recovery.spawn_watchdog', side_effect=read_started_snapshot):
            self.assertEqual(self.run_recover('--notify-feishu', '--timeout', '0.25'), 124)
        self.assertIs(state['workflow'][CLI_CONTEXT_KEY]['notify_feishu'], True)
        context = state['workflow'][CLI_CONTEXT_KEY]
        context.update(timeout=None, deadline=None)
        resume = self.snapshot_path()

        def replay_then_fail(playback, *_args, **_kwargs):
            playback._emit('workflow_restarted', label='恢复测试', detail='接管')
            raise RuntimeError('接管后失败')

        for enabled in (True, False, None):
            with self.subTest(enabled=enabled):
                if enabled is None:
                    context.pop('notify_feishu', None)
                else:
                    context['notify_feishu'] = enabled
                resume.write_text(json.dumps(_resume_payload(state)), encoding='utf-8')
                self.notify_failure.reset_mock()
                with (patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()),
                      patch('macroflow.services.recovery.capture_bgr', return_value=None),
                      patch('macroflow.services.workflow.run_workflow', side_effect=replay_then_fail)):
                    self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 1)
                self.assertEqual(self.notify_failure.call_count, int(enabled is True))

    def test_invalid_feishu_opt_in_is_rejected_in_recovery_snapshot(self):
        resume = self.snapshot_path()
        self.payload[CLI_CONTEXT_KEY] = {'trace': False, 'save_logs': False, 'timeout': None,
                                         'deadline': None, 'notify_feishu': 'true'}
        resume.write_text(json.dumps(self.payload), encoding='utf-8')
        with patch('macroflow.cli_recovery.spawn_watchdog') as spawn:
            self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 2)
        spawn.assert_not_called()
        self.assertTrue(resume.exists())

    def test_external_or_manual_only_snapshot_is_not_played(self):
        with patch('macroflow.cli_recovery.spawn_watchdog') as spawn:
            self.assertEqual(cli.main(['--recover-workflow', str(self.path)]), 2)
            resume = self.snapshot_path()
            self.payload.update({
                RECOVERY_MANUAL_ONLY_KEY: True,
                CLI_CONTEXT_KEY: {
                    'trace': True, 'save_logs': True, 'timeout': None, 'deadline': None,
                },
            })
            resume.write_text(json.dumps(self.payload), encoding='utf-8')
            self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 1)
        spawn.assert_not_called()
        self.assertTrue(resume.is_file())

    def test_takeover_waits_for_screen_and_skips_consumed_repeats(self):
        from macroflow.services.playback import PlaybackService

        self.payload['steps'].insert(0, {
            'action': {'type': 'text', 'text': 'must not run'}, 'repeats': 0, 'original_repeats': 1,
        })
        self.payload.update({
            RECOVERY_OPTIONS_KEY: {'include_global_modules': False, 'include_script_globals': True},
            RECOVERY_REPLAY_PROGRESS_KEY: [0, 1],
            CLI_CONTEXT_KEY: {'trace': True, 'save_logs': True, 'timeout': 10.0,
                              'deadline': time.monotonic() + 10.0},
        })
        resume = self.snapshot_path()
        resume.write_text(json.dumps(self.payload), encoding='utf-8')
        start = PlaybackService.start_workflow
        observed = []

        def inspect_start(playback, workflow, **options):
            self.assertFalse(resume.exists())
            self.assertEqual(workflow.steps[0]['repeats'], 0)
            observed.append(options)
            return start(playback, workflow, **options)

        with (patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()) as spawn,
              patch('macroflow.services.recovery.capture_bgr', return_value=None) as capture,
              patch.object(PlaybackService, 'start_workflow', inspect_start),
              patch('macroflow.cli._load_workflow_code') as builder):
            self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 0)
        self.assertGreaterEqual(capture.call_count, 2)
        self.assertEqual(spawn.call_count, 2)
        self.assertEqual(len(observed), 1)
        self.assertFalse(observed[0]['include_global_modules'])
        self.assertTrue(observed[0]['include_script_globals'])
        self.assertFalse(observed[0]['manual_start'])
        self.assertIsNone(observed[0]['path'])
        self.assertEqual(self.output.getvalue().count('[动作]'), 1)
        self.assertTrue(list(self.root.glob('logs/*/MacroFlow_trace_*.log')))
        builder.assert_not_called()

    def test_expired_deadline_and_missing_window_keep_resume_snapshot(self):
        resume = self.snapshot_path()
        self.payload[CLI_CONTEXT_KEY] = {'trace': False, 'save_logs': False, 'timeout': 10.0,
                                         'deadline': time.monotonic() - 1}
        resume.write_text(json.dumps(self.payload), encoding='utf-8')
        with patch('macroflow.cli_recovery.spawn_watchdog') as spawn:
            self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 124)
            self.assertTrue(resume.exists())
            self.payload[CLI_CONTEXT_KEY]['deadline'] = time.monotonic() + 10
            resume.write_text(json.dumps(self.payload), encoding='utf-8')
            with patch.object(storage, 'load_app_settings', return_value={'bound_window': 'missing'}):
                self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 2)
        self.assertTrue(resume.exists())
        spawn.assert_not_called()

    def test_f12_after_arming_preserves_unadopted_snapshot(self):
        resume = self.snapshot_path()
        self.payload[CLI_CONTEXT_KEY] = {'trace': False, 'save_logs': False,
                                         'timeout': None, 'deadline': None}
        resume.write_text(json.dumps(self.payload), encoding='utf-8')
        with (patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()),
              patch('macroflow.execution.adventure_desktop.desktop_key_down', side_effect=[False, True])):
            self.assertEqual(cli.main(['--recover-workflow', str(resume)]), 130)
        self.assertTrue(resume.exists())

    def test_internal_watchdog_rejects_foreign_pid_and_pins_command(self):
        from macroflow.cli_recovery import watchdog_command

        pid = os.getpid()
        state = self.snapshot_path(pid=pid, suffix='.json')
        state.write_text('{}', encoding='utf-8')
        with (patch('macroflow.cli_recovery.os.getppid', return_value=pid),
              patch('macroflow.execution.recovery.run_watchdog') as run):
            self.assertEqual(cli.main(['--watchdog', str(state), str(pid + 1)]), 2)
            run.assert_not_called()
            self.assertEqual(cli.main(['--watchdog', str(self.path), str(pid)]), 2)
            run.assert_not_called()
            self.assertEqual(cli.main(['--watchdog', str(state), str(pid)]), 0)
        run.assert_called_once_with(state, pid, restart_command=watchdog_command())

    def test_in_process_replay_stops_when_no_progress_is_made(self):
        from macroflow.execution.recovery import WorkflowSupervisor
        from macroflow.services.playback import PlaybackService

        starts = []
        start_workflow = PlaybackService.start_workflow

        def start(playback, workflow, **options):
            starts.append(options)
            return start_workflow(playback, workflow, **options)

        def stalled_workflow(playback, _workflow, **_options):
            playback.player.stop_event.wait(10)
            return {'ok': False}

        def tick(supervisor):
            worker = supervisor.worker()
            if worker is None:
                return
            if supervisor.phase == 'running' and worker.is_alive():
                supervisor.request('模拟心跳超时')
            if supervisor.phase == 'recovering' and not worker.is_alive():
                supervisor.phase = 'ready'

        with (patch('macroflow.cli_recovery.spawn_watchdog', return_value=Mock()),
              patch('macroflow.services.workflow.run_workflow', stalled_workflow),
              patch.object(PlaybackService, 'start_workflow', start),
              patch.object(WorkflowSupervisor, 'tick', tick)):
            self.assertEqual(self.run_recover('--timeout', '8'), 1)
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[1]['restart_reason'], '模拟心跳超时')
        self.assertTrue(starts[0]['manual_start'])
        self.assertFalse(starts[1]['manual_start'])
        self.assertIn('没有新进展', self.output.getvalue())
        self.assertFalse(any(t.name == 'workflow-health' for t in threading.enumerate()))
