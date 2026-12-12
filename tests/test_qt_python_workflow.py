from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject

from macroflow.core import storage
from macroflow.core.models import Workflow
from macroflow.services.library import discover_library
from macroflow.services.execution_preview import execution_preview
from macroflow.services.session import WorkflowSession
from macroflow.core.python_workflow_build import PythonWorkflowBuild
from macroflow.workflow_code import DEFAULT_WORKFLOW_BUILD_TIMEOUT, load_python_workflow
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.hotkeys import VK_F12
from macroflow.workflow_preview import load_workflow_preview


class WorkflowContext(AppContext):
    def __init__(self):
        QObject.__init__(self)
        self._pythonWorkflowBuilt.connect(self._finish_python_workflow)
        self._python_workflow_build = PythonWorkflowBuild(
            self._pythonWorkflowBuilt.emit, loader=load_python_workflow, timeout=DEFAULT_WORKFLOW_BUILD_TIMEOUT,
        )
        self.workflow_session = None
        self.script_session = None
        self.bound_window = None
        self._pending_recovery_workflow = None
        self.settings = {}
        self._setup_library_refresh()
        self._adventure_start_lock = threading.Lock()
        self._hotkey_pressed = set()
        self.playback = Mock(running=False, stop_generation=0, _adventure_plugin=None)
        self.recording = Mock(running=False)
        self.recovery = Mock(phase='idle')
        self.interval_plugins = Mock()
        self._discard_pending_recording = Mock()
        self.save_settings = Mock()
        self._append_log = Mock()
        self._sound = Mock()
        self._stop_hotkey_script = Mock()


class StudioPythonWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance()
        if self.app is None:
            self.app = QCoreApplication([])
            self.addCleanup(self.app.shutdown)
        scratch = Path('.tmp/qt-python-workflow-tests')
        scratch.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch))).resolve()
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))
        self.enterContext(patch.object(storage, 'WORKFLOWS_DIR', self.root))
        self.enterContext(patch.object(storage, 'SCRIPTS_DIR', self.root / 'scripts'))
        self.source = self.root / '日常.py'
        self.marker = self.root / 'evaluations'

    def write_workflow(self, ms=1):
        self.source.write_text(
            'from pathlib import Path\n'
            'from macroflow.workflow_code import action, workflow\n'
            f'with Path({str(self.marker)!r}).open("a") as marker: marker.write("x")\n'
            'def build_workflow():\n'
            f'    return workflow(action("delay", ms={ms}), name="已生成")\n',
            encoding='utf-8',
        )

    def wait_for(self, predicate):
        deadline = time.monotonic() + 8
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(predicate())

    def test_discovery_open_and_restore_do_not_evaluate_source(self):
        self.write_workflow()
        (self.root / 'helper.py').write_text('raise SystemExit\n', encoding='utf-8')
        (self.root / 'needs_argument.py').write_text('def build_workflow(arg): pass\n', encoding='utf-8')
        (self.root / 'broken.py').write_text('def build_workflow():\n', encoding='utf-8')
        items = discover_library(studio_scripts=True)
        self.assertEqual([item.path for item in items], [self.source])
        self.assertEqual(execution_preview('workflow', self.source)[0][1], '工作流')
        session = WorkflowSession.load(self.source)
        self.assertTrue(session.is_python_source)
        self.assertEqual(session.steps, [])
        context = WorkflowContext()
        context.open_workflow(self.source)
        context.workflow_session = None
        context._restore_documents()
        self.assertTrue(context.workflow_session.is_python_source)
        self.assertFalse(self.marker.exists())

    def test_restored_workflow_preview_reuses_the_existing_library_snapshot(self):
        from macroflow.ui.qt.pages.workflows import WorkflowsPage

        self.enterContext(patch.object(storage, 'WORKFLOWS_DIR', self.root / 'workflows'))
        script_path = storage.SCRIPTS_DIR / '现有脚本.py'
        script_path.parent.mkdir()
        script_path.write_text('def main(ctx): pass\n', encoding='utf-8')
        self.source.write_text('from macroflow.workflow_code import script, workflow\n'
                               'def build_workflow(): return workflow(script("现有脚本"))\n', encoding='utf-8')
        library = discover_library(studio_scripts=True)
        expected, note = load_workflow_preview(self.source, {})
        self.assertEqual(note, '')
        self.assertEqual(expected.steps[0]['script'], str(script_path))
        page = SimpleNamespace(context=SimpleNamespace(library=library, module_objects={}))
        session = WorkflowSession.load(self.source)

        with patch('macroflow.services.library.discover_library', side_effect=AssertionError('second scan')):
            WorkflowsPage._read_source_preview(page, session)
            preview, note = page._source_preview
            self.assertEqual(note, '')
            self.assertEqual(preview.steps, expected.steps)
            self.assertIs(page._previewed_workflow, session.workflow)
            _, note = load_workflow_preview(self.source, {}, library=[])
            self.assertIn('引用无法校验', note)

    def test_explicit_run_rebuilds_and_automatic_restart_reuses_model(self):
        self.write_workflow()
        context = WorkflowContext()
        session = context.open_workflow(self.source)
        changed = Mock()
        context.workflowChanged.connect(changed)
        self.assertTrue(context.start_workflow())
        self.assertTrue(context.python_workflow_building)
        self.wait_for(lambda: not context.python_workflow_building)
        first = session.workflow
        first.steps[0]['repeats'] = 0
        self.assertEqual(self.marker.read_text(), 'x')
        self.assertEqual(first.name, '已生成')
        self.assertIs(context.playback.start_workflow.call_args.args[0], first)
        self.assertIsNone(context.playback.start_workflow.call_args.kwargs['path'])
        changed.assert_called_once_with()

        self.write_workflow(ms=25)
        self.assertTrue(context.start_workflow(restart_generation=0))
        self.assertIs(context.playback.start_workflow.call_args.args[0], first)
        self.assertEqual(first.steps[0]['repeats'], 0)
        self.assertEqual(self.marker.read_text(), 'x')

        self.assertTrue(context.start_workflow())
        self.wait_for(lambda: not context.python_workflow_building)
        self.assertIsNot(session.workflow, first)
        self.assertEqual(session.steps[0]['action']['ms'], 25)
        self.assertEqual(self.marker.read_text(), 'xx')

    def test_run_from_python_preview_tracks_the_step_across_a_fresh_build(self):
        module = 'from macroflow.workflow_code import action, plugin, watch_process, workflow\n'
        entry = 'def build_workflow():\n    return workflow({})\n'
        guards = 'watch_process("lobby.exe")'
        target = 'plugin("lobby_adventure_open")'
        delay = 'action("delay", ms=25)'
        tail = 'action("delay", ms=50)'
        self.source.write_text(module + entry.format(', '.join((guards, target, tail))), encoding='utf-8')
        context = WorkflowContext()
        session = context.open_workflow(self.source)
        preview, _ = load_workflow_preview(self.source, {})
        step_id = preview.steps[1]['step_id']
        statuses = []
        context.statusChanged.connect(statuses.append)

        self.source.write_text(module + entry.format(', '.join((guards, delay, target, tail))), encoding='utf-8')
        self.assertTrue(context.start_workflow(start_index=1, start_step_id=step_id, run_start_row=True))
        self.wait_for(lambda: not context.python_workflow_building)
        self.assertIs(context.playback.start_workflow.call_args.args[0], session.workflow)
        self.assertEqual(context.playback.start_workflow.call_args.kwargs['start_index'], 2)
        self.assertTrue(context.playback.start_workflow.call_args.kwargs['run_start_row'])
        self.assertNotIn('run_start_row', context._workflow_run_options)
        self.assertNotIn('run_start_row', context.recovery.arm.call_args.kwargs['run_options'])
        self.assertEqual(session.steps[2]['step_id'], step_id)
        self.assertEqual(session.steps[3]['action']['ms'], 50)

        context.playback.start_workflow.reset_mock()
        self.source.write_text(module + entry.format(', '.join((guards, target, tail))), encoding='utf-8')
        self.assertTrue(context.start_workflow(start_index=2, start_step_id=step_id, single_step=True))
        self.wait_for(lambda: not context.python_workflow_building)
        options = context.playback.start_workflow.call_args.kwargs
        self.assertEqual(options['start_index'], 1)
        self.assertTrue(options['single_step'])
        self.assertTrue(options['test_mode'])

        context.playback.start_workflow.reset_mock()
        self.source.write_text(module + entry.format(', '.join((guards, delay, tail))), encoding='utf-8')
        self.assertTrue(context.start_workflow(start_index=2, start_step_id=step_id))
        self.wait_for(lambda: not context.python_workflow_building)
        context.playback.start_workflow.assert_not_called()
        self.assertEqual(len(session.steps), 3)
        self.assertIn('重新选择', statuses[-1])
        context._append_log.assert_called_with(statuses[-1])

    def test_f12_cancels_running_builder_before_playback(self):
        self.source.write_text(
            'from pathlib import Path\n'
            'def build_workflow():\n'
            f'    Path({str(self.marker)!r}).touch()\n'
            '    while True: pass\n', encoding='utf-8',
        )
        context = WorkflowContext()
        context.open_workflow(self.source)
        self.assertTrue(context.start_workflow())
        self.wait_for(self.marker.exists)
        context._on_hotkey_pressed(VK_F12)
        self.wait_for(lambda: not context.python_workflow_building)
        context.playback.start_workflow.assert_not_called()
        self.assertEqual(context.workflow_session.steps, [])

    def test_builder_failure_releases_busy_state_without_playback(self):
        self.source.write_text('def build_workflow(): return 42\n', encoding='utf-8')
        context = WorkflowContext()
        context.open_workflow(self.source)
        statuses = []
        context.statusChanged.connect(statuses.append)
        self.assertTrue(context.start_workflow())
        self.wait_for(lambda: not context.python_workflow_building)
        self.assertIn('build_workflow()', statuses[-1])
        context.playback.start_workflow.assert_not_called()

    def test_switching_documents_cancels_running_builder(self):
        self.source.write_text(
            'from pathlib import Path\n'
            'def build_workflow():\n'
            f'    Path({str(self.marker)!r}).touch()\n'
            '    while True: pass\n', encoding='utf-8',
        )
        context = WorkflowContext()
        context.open_workflow(self.source)
        self.assertTrue(context.start_workflow())
        self.wait_for(self.marker.exists)
        replacement = context.new_workflow('新的工作流')
        self.wait_for(lambda: not context.python_workflow_building)
        self.assertIs(context.workflow_session, replacement)
        context.playback.start_workflow.assert_not_called()

    def test_thread_start_failure_reports_error_without_busy_notification(self):
        context = WorkflowContext()
        worker = Mock()
        worker.start.side_effect = RuntimeError('thread unavailable')
        context._python_workflow_build.thread_factory = Mock(return_value=worker)
        statuses, notifications = [], []
        context.statusChanged.connect(statuses.append)
        context.pythonWorkflowBuildChanged.connect(lambda: notifications.append('changed'))
        self.assertFalse(context._start_python_workflow(SimpleNamespace(path=self.source), 0, {}))
        self.assertFalse(context.python_workflow_building)
        self.assertEqual(statuses, ['无法生成 工作流：thread unavailable'])
        context._append_log.assert_called_once_with(statuses[0])
        self.assertEqual(notifications, [])

    def test_cancelled_and_stale_delivery_keep_original_notification_semantics(self):
        context = WorkflowContext()
        context._python_workflow_build.thread_factory = Mock(return_value=Mock())
        context.workflow_session = session = SimpleNamespace(path=self.source)
        notifications = []
        context.pythonWorkflowBuildChanged.connect(lambda: notifications.append('changed'))
        self.assertTrue(context._start_python_workflow(session, 0, {}))
        stop = context._python_workflow_build.active
        context.start_workflow = Mock()
        context._finish_python_workflow(threading.Event(), session, 0, {}, None, '')
        self.assertTrue(context.python_workflow_building)
        self.assertEqual(len(notifications), 1)
        self.assertTrue(context._cancel_python_workflow_build())
        self.assertTrue(context.python_workflow_building)
        context._finish_python_workflow(stop, session, 0, {}, None, '')
        self.assertFalse(context.python_workflow_building)
        self.assertEqual(len(notifications), 2)
        context.start_workflow.assert_not_called()

    def test_python_source_and_json_save_cannot_overwrite_source(self):
        self.write_workflow()
        original = self.source.read_bytes()
        session = WorkflowSession.load(self.source)
        with self.assertRaises(ValueError):
            session.save()
        with self.assertRaises(ValueError):
            storage.save_workflow(Workflow(), self.source)
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
