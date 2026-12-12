"""Shared playback failures are inspectable without running the job again."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.models import MacroScript, Workflow
from macroflow.execution.adventure_bridge import GameRuntimeFailure
from macroflow.execution.player import PlaybackStopped
from macroflow.services.playback import PlaybackService


class PlaybackDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        work = Path('.tmp/playback-diagnostics')
        work.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=work))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))
        self.events = []
        self.service = PlaybackService(on_event=self.events.append)
        self.addCleanup(self.service.shutdown)

    def finished(self):
        self.assertTrue(self.service._finished.wait(5))
        return next(event for event in reversed(self.events) if event['kind'] == 'finished')

    def failures(self):
        return list((self.root / 'logs' / 'execution-failures').glob('*.json'))

    def test_workflow_exception_has_bounded_allowlisted_history_and_source(self):
        def fail(*_args, **_kwargs):
            for row in range(1, 141):
                self.service.set_current_workflow_row(row)
                self.service._emit('workflow_step', row=row, total=140, source_index=row - 1,
                                   name='PRIVATE-LABEL', text='PRIVATE-TEXT')
            self.service._emit('action_started', index=2, action={'type': 'delay', 'text': 'PRIVATE-ACTION'})
            self.service._emit('action_trace', index=2, action={'type': 'delay'}, elapsed_ms=4.2)
            self.service._emit('action_started', index=3, action={'type': 'PRIVATE-UNKNOWN-TYPE'})
            self.service._emit('workflow_step', row='PRIVATE-ROW')
            raise ValueError('PRIVATE-FAILURE')

        with patch('macroflow.services.workflow.run_workflow', side_effect=fail):
            self.assertTrue(self.service.start_workflow(Workflow(name='PRIVATE-WORKFLOW')))
            finished = self.finished()
        self.assertFalse(finished['ok'])
        self.assertEqual(finished['detail'], 'PRIVATE-FAILURE')
        path = Path(finished['diagnostic_path'])
        self.assertEqual([path], self.failures())
        self.assertEqual(path.stem, finished['diagnostic_id'])
        self.assertIn({'kind': 'log', 'workflow_id': finished['workflow_id'],
                       'workflow_run': finished['workflow_run'],
                       'text': f'执行故障记录 {path.stem}'}, self.events)
        raw = path.read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE-', raw)
        record = json.loads(raw)
        self.assertEqual(record['format'], 'execution-failure')
        self.assertEqual(record['run_id'], path.stem)
        self.assertEqual(record['execution_kind'], 'workflow')
        self.assertEqual(len(record['events']), 128)
        self.assertGreater(record['events'][0]['row'], 1)
        self.assertEqual(record['events'][-3], {'kind': 'action_started', 'row': 3, 'action_type': 'delay'})
        self.assertEqual(record['events'][-2], {'kind': 'action_trace', 'row': 3, 'action_type': 'delay',
                                               'elapsed_ms': 4.2})
        self.assertEqual(record['events'][-1], {'kind': 'action_started', 'row': 4})
        failure = record['failure']
        self.assertEqual(failure['workflow_row'], 140)
        self.assertEqual(failure['error_type'], 'ValueError')
        self.assertEqual(failure['function'], 'fail')
        self.assertEqual(Path(failure['file']).resolve(), Path(__file__).resolve())
        self.assertGreater(failure['line'], 0)
        self.assertGreaterEqual(failure['elapsed_ms'], 0)

    def test_explicit_failure_without_callback_or_exception_is_recorded(self):
        self.service.on_event = None
        self.assertTrue(self.service.start_background_job(lambda: {'ok': False, 'detail': 'failed'}, label='job'))
        self.finished_without_event()
        self.assertFalse(self.service.last_ok)
        record = json.loads(self.failures()[0].read_text(encoding='utf-8'))
        self.assertEqual(record['execution_kind'], 'background')
        self.assertEqual(record['failure']['error_type'], 'reported_failure')
        self.assertNotIn('file', record['failure'])

    def finished_without_event(self):
        self.assertTrue(self.service._finished.wait(5))
        self.assertFalse(self.events)

    def test_script_and_action_entry_points_report_their_kind(self):
        for kind, start in (
            ('script', lambda: self.service.start_script(MacroScript(name='fixture', actions=[{'type': 'delay'}]))),
            ('actions', lambda: self.service.play_actions([{'type': 'delay'}])),
        ):
            with self.subTest(kind=kind), patch.object(self.service.player, 'play', side_effect=LookupError('test')):
                self.assertTrue(start())
                result = self.finished()
                self.service.stop(wait=True)
                record = json.loads(Path(result['diagnostic_path']).read_text(encoding='utf-8'))
                self.assertEqual(record['execution_kind'], kind)
                self.assertEqual(record['failure']['error_type'], 'LookupError')

    def test_python_child_error_keeps_original_script_location_and_message(self):
        path = self.root / 'broken.py'
        path.write_text("def main(ctx):\n    raise ValueError('PRIVATE-SCRIPT-ERROR')\n", encoding='utf-8')
        self.assertTrue(self.service.play_actions([{'type': 'python_script', 'path': str(path)}]))
        result = self.finished()
        self.assertEqual(result['detail'], 'PRIVATE-SCRIPT-ERROR')
        raw = Path(result['diagnostic_path']).read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE-SCRIPT-ERROR', raw)
        failure = json.loads(raw)['failure']
        self.assertEqual(failure['error_type'], 'ValueError')
        self.assertEqual(Path(failure['file']), path)
        self.assertEqual(failure['line'], 2)
        self.assertEqual(failure['function'], 'main')

    def test_python_child_uses_traceback_when_syntax_location_is_not_a_line_number(self):
        path = self.root / 'bad-metadata.py'
        path.write_text(
            "def main(ctx):\n"
            "    error = SyntaxError('fixture')\n"
            "    error.filename = __file__\n"
            "    error.lineno = 'PRIVATE-LINE'\n"
            "    raise error\n",
            encoding='utf-8',
        )
        self.assertTrue(self.service.play_actions([{'type': 'python_script', 'path': str(path)}]))
        raw = Path(self.finished()['diagnostic_path']).read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE-LINE', raw)
        self.assertEqual(json.loads(raw)['failure']['line'], 5)

    def test_success_and_cancellation_leave_no_failure_document(self):
        self.assertTrue(self.service.start_background_job(lambda: {'ok': True}, label='ok'))
        self.assertNotIn('diagnostic_id', self.finished())
        self.service.stop(wait=True)

        def cancelled():
            raise PlaybackStopped()

        self.assertTrue(self.service.start_background_job(cancelled, label='cancel'))
        self.assertNotIn('diagnostic_id', self.finished())
        self.assertFalse(self.failures())

    def test_capture_storage_failure_leaves_original_event_unchanged(self):
        with patch.object(storage, '_write_json', side_effect=PermissionError('locked')):
            self.assertTrue(self.service.start_background_job(lambda: {'ok': False, 'detail': 'old detail'},
                                                             label='job'))
            result = self.finished()
        self.assertEqual(result['detail'], 'old detail')
        self.assertFalse(result['ok'])
        self.assertNotIn('diagnostic_id', result)
        self.assertFalse(self.failures())

    def test_observer_failure_does_not_prevent_execution_or_ordinary_logs(self):
        from macroflow.core.run_diagnostics import PlaybackDiagnostics

        def fail():
            self.service._emit('log', text='original job log')
            raise ValueError('original job error')

        with patch.object(PlaybackDiagnostics, 'observe', side_effect=ValueError('observer error')):
            self.assertTrue(self.service.start_background_job(fail, label='job'))
            result = self.finished()
        self.assertIn({'kind': 'log', 'text': 'original job log'}, self.events)
        self.assertEqual(result['detail'], 'original job error')
        self.assertFalse(result['ok'])

    def test_serializer_failure_does_not_interrupt_the_worker_cleanup(self):
        with patch.object(storage, '_write_json', side_effect=ValueError('invalid report')):
            self.assertTrue(self.service.start_background_job(lambda: {'ok': False, 'detail': 'job failed'},
                                                             label='job'))
            result = self.finished()
        self.assertEqual(result['detail'], 'job failed')
        self.assertFalse(result['ok'])
        self.assertNotIn('diagnostic_id', result)

    def test_workflow_recovers_and_captures_each_repeated_source_only_once(self):
        from macroflow.services import workflow as engine

        attempts = []
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])

        def run_module(*_args):
            attempts.append(True)
            if len(attempts) <= 2:
                raise OSError('PRIVATE-RETRY')
            return True

        with (patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(engine, '_run_module_step', side_effect=run_module)):
            self.assertTrue(self.service.start_workflow(plan, include_global_modules=False))
            result = self.finished()
        self.assertTrue(result['ok'])
        self.assertEqual(len(attempts), 3)
        self.assertNotIn('diagnostic_id', result)
        path, = self.failures()
        raw = path.read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE-RETRY', raw)
        failure = json.loads(raw)['failure']
        self.assertEqual(failure['phase'], 'recovering')
        self.assertEqual(failure['workflow_row'], 1)
        self.assertEqual(failure['function'], 'run_module')
        self.assertEqual(failure['error_type'], 'OSError')

    def test_plugin_runtime_failure_is_captured_before_recovery(self):
        from macroflow.services import workflow as engine

        attempts = []
        plan = Workflow(steps=[{'kind': 'plugin', 'plugin': 'game_server', 'repeats': 1}])

        def dispatch(*_args, **_kwargs):
            attempts.append(True)
            if len(attempts) == 1:
                raise GameRuntimeFailure('PRIVATE-PLUGIN-RETRY')
            return True

        with (patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(engine, '_dispatch_plugin_step', side_effect=dispatch)):
            self.assertTrue(self.service.start_workflow(plan, include_global_modules=False))
            result = self.finished()
        self.assertTrue(result['ok'])
        self.assertEqual(len(attempts), 2)
        path, = self.failures()
        failure = json.loads(path.read_text(encoding='utf-8'))['failure']
        self.assertEqual(failure['phase'], 'recovering')
        self.assertEqual(failure['function'], 'dispatch')
        self.assertEqual(failure['error_type'], 'GameRuntimeFailure')


class DiagnosticCoreTests(unittest.TestCase):
    def test_run_step_emits_timing_and_source_and_reraises(self):
        from macroflow.core.run_diagnostics import run_step

        observed = []
        self.assertEqual(run_step(observed.append, 'sum', sum, [2, 3]), 5)
        self.assertEqual(observed[0]['step'], 'sum')
        self.assertTrue(observed[0]['ok'])
        self.assertGreaterEqual(observed[0]['elapsed_ms'], 0)
        original = ValueError('fixture')

        def fail():
            raise original

        with self.assertRaises(ValueError) as caught:
            run_step(observed.append, 'fail', fail)
        self.assertIs(caught.exception, original)
        self.assertEqual(observed[-1]['error_type'], 'ValueError')
        self.assertEqual(observed[-1]['error'], 'fixture')
        self.assertEqual(observed[-1]['function'], 'fail')
        self.assertFalse(observed[-1]['ok'])

    def test_reporting_failure_does_not_replace_the_step_error(self):
        from macroflow.core.run_diagnostics import run_step

        def report(_event):
            raise OSError('output closed')

        with self.assertRaises(ZeroDivisionError):
            run_step(report, 'divide', lambda: 1 / 0)

    def test_reporting_failure_does_not_replace_the_step_result(self):
        from macroflow.core.run_diagnostics import run_step

        def report(_event):
            raise OSError('output closed')

        result = object()
        self.assertIs(run_step(report, 'pass', lambda: result), result)

    def test_reader_rejects_other_formats(self):
        from macroflow.core.run_diagnostics import read_execution_failure

        work = Path('.tmp/playback-diagnostics')
        work.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=work) as folder:
            path = Path(folder) / 'other.json'
            path.write_text(json.dumps({'format': 'daily-reward-failure'}), encoding='utf-8')
            with self.assertRaises(ValueError):
                read_execution_failure(path)
