"""Fast, Qt-free checks for Python workflow build and delivery decisions."""
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock

from macroflow.core.models import Workflow
from macroflow.core.python_workflow_build import PythonWorkflowBuild


class InlineThread:
    def __init__(self, *, target, name, daemon):
        self.target, self.name, self.daemon = target, name, daemon

    def start(self):
        self.target()


class PythonWorkflowBuildTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(path=Path('workflow.py'))
        self.workflow = Workflow(steps=[{'step_id': 'first'}, {'step_id': 'selected'}])
        self.finished = Mock()
        self.loader = Mock(return_value=self.workflow)
        self.build = PythonWorkflowBuild(self.finished, loader=self.loader, timeout=30, thread_factory=InlineThread)
        self.options = {'start_index': 0, 'start_step_id': 'selected'}

    def deliver(self, *, session=None, generation=3, **changes):
        values = dict(zip(('stop', 'session', 'generation', 'options', 'workflow', 'error'),
                          self.finished.call_args.args))
        values.update(changes)
        return self.build.finish(**values, current_session=self.session if session is None else session,
                                 current_generation=generation)

    def test_start_loads_with_timeout_and_delivers_without_consuming_busy_state(self):
        self.build.start(self.session, 3, self.options)
        self.assertTrue(self.build.running)
        self.loader.assert_called_once_with(self.session.path, timeout=30,
                                            stopped=self.build.active.is_set)
        self.finished.assert_called_once_with(self.build.active, self.session, 3,
                                               self.options, self.workflow, '')

    def test_success_reselects_step_without_mutating_original_options(self):
        self.build.start(self.session, 3, self.options)
        result = self.deliver()
        self.assertFalse(self.build.running)
        self.assertIs(result.workflow, self.workflow)
        self.assertEqual(result.options, dict(self.options, start_index=1))
        self.assertEqual(self.options['start_index'], 0)
        self.assertEqual(result.error, '')
        self.assertFalse(result.cancelled)
        self.assertFalse(result.refresh_preview)

    def test_plain_success_keeps_options(self):
        options = {'single_step': True}
        self.build.start(self.session, 3, options)
        self.assertIs(self.deliver().options, options)

    def test_cancel_keeps_busy_until_delivery_and_rejects_playback(self):
        self.assertFalse(self.build.cancel())
        self.build.start(self.session, 3, self.options)
        self.assertTrue(self.build.cancel())
        self.assertTrue(self.build.running)
        self.assertTrue(self.deliver().cancelled)
        self.assertFalse(self.build.running)

    def test_document_and_stop_generation_changes_reject_completion(self):
        for current_session, generation in ((SimpleNamespace(), 3), (self.session, 4)):
            with self.subTest(generation=generation):
                self.build.start(self.session, 3, self.options)
                self.assertTrue(self.deliver(session=current_session, generation=generation).cancelled)
                self.assertFalse(self.build.running)

    def test_old_token_does_not_clear_newer_build(self):
        self.build.start(self.session, 3, self.options)
        old = self.finished.call_args.args
        self.build.start(self.session, 4, self.options)
        current = self.build.active
        self.assertIsNone(self.build.finish(*old, current_session=self.session, current_generation=4))
        self.assertIs(self.build.active, current)

    def test_missing_selected_step_refreshes_preview_and_reports_existing_message(self):
        self.build.start(self.session, 3, dict(self.options, start_step_id='deleted'))
        result = self.deliver()
        self.assertTrue(result.refresh_preview)
        self.assertIs(result.workflow, self.workflow)
        self.assertEqual(result.error, '选中的工作流步骤已变化，请重新选择起始行。')

    def test_loader_error_is_delivered_and_releases_state(self):
        self.loader.side_effect = ValueError('broken definition')
        self.build.start(self.session, 3, self.options)
        result = self.deliver()
        self.assertIsNone(result.workflow)
        self.assertEqual(result.error, '无法生成 工作流：broken definition')
        self.assertFalse(self.build.running)

    def test_keyboard_interrupt_marks_cancel_instead_of_loader_error(self):
        self.loader.side_effect = KeyboardInterrupt
        self.build.start(self.session, 3, self.options)
        self.assertTrue(self.build.active.is_set())
        self.assertTrue(self.deliver().cancelled)

    def test_thread_start_error_releases_busy_state_and_preserves_error(self):
        worker = Mock()
        worker.start.side_effect = RuntimeError('no worker')
        self.build.thread_factory = Mock(return_value=worker)
        with self.assertRaisesRegex(RuntimeError, 'no worker'):
            self.build.start(self.session, 3, self.options)
        self.assertFalse(self.build.running)
        self.finished.assert_not_called()

    def test_destroyed_qt_receiver_does_not_escape_worker(self):
        self.finished.side_effect = RuntimeError('deleted Qt object')
        self.build.start(self.session, 3, self.options)
        self.assertTrue(self.build.cancel())

    def test_real_worker_cancellation_reaches_loader_before_result(self):
        entered, cancelled, done = threading.Event(), threading.Event(), threading.Event()
        values = []
        def load(path, *, timeout, stopped):
            entered.set()
            self.assertTrue(cancelled.wait(2))
            self.assertTrue(stopped())
            raise KeyboardInterrupt
        def finished(*args):
            values.extend(args)
            done.set()
        build = PythonWorkflowBuild(finished, loader=load, timeout=30)
        build.start(self.session, 3, {})
        self.assertTrue(entered.wait(2))
        self.assertTrue(build.cancel())
        cancelled.set()
        self.assertTrue(done.wait(2))
        result = build.finish(*values, current_session=self.session, current_generation=3)
        self.assertTrue(result.cancelled)
        self.assertFalse(build.running)


if __name__ == '__main__':
    unittest.main()
