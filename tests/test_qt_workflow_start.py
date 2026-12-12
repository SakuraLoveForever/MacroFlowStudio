"""Check the queue's real start/save chain without constructing Qt widgets."""
import ast
import inspect
import json
from pathlib import Path
import tempfile
from queue import Queue
import threading
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.models import Workflow
from macroflow.services.library import discover_library
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.runner import RunnerWindow


def start_page(session, library, settings=None):
    context = SimpleNamespace(
        workflow_session=session, library=library, settings=settings or {},
        _adventure_start_lock=threading.Lock(), adventure_plugin=None,
        playback=Mock(running=False, stop_generation=0, _adventure_plugin=None),
        recovery=Mock(), interval_plugins=Mock(), bound_hwnd=None,
        _pending_workflow_restart=0, _pending_workflow_restart_action={},
        _workflow_run_options={}, _restart_workflow_from_action=Mock(),
        _apply_background_policy=Mock(), _apply_execution_resolution=Mock(),
        statusChanged=Mock(), libraryChanged=Mock(), workflowChanged=Mock(), save_settings=Mock(),
        _library_workflow_updates={}, _library_needs_scan=False,
        _library_refresh=None, libraryRefreshChanged=Mock(), noticeRequested=Mock(),
        _append_log=Mock(), log=Mock(), _sound=Mock(),
    )
    context._library_completions = Queue()
    context._library_refresh = LibraryRefresh(lambda *args: context._library_completions.put(args))
    for name in ('save_workflow', 'refresh_library', 'start_workflow', '_launch_workflow'):
        setattr(context, name, MethodType(getattr(AppContext, name), context))
    page = SimpleNamespace(
        context=context, session=session, banner=Mock(), _can_edit=lambda: True,
        _update_header=Mock(),
        _run_options=dict(test_mode=False, include_global_modules=False,
                          include_script_globals=True),
    )
    for name in ('_prepare_run', '_save', '_run_all'):
        setattr(page, name, MethodType(getattr(WorkflowsPage, name), page))
    return page


def finish_library(context):
    # Worker completion is delivered on this controlled owner. True queued Qt
    # publication is covered separately in test_qt_submit_refresh.
    while context._library_refresh.running:
        AppContext._finish_library_refresh(context, *context._library_completions.get(timeout=3))


class WorkflowStartSaveTests(unittest.TestCase):
    def setUp(self):
        scratch = Path('.tmp/workflow-start-lag-20261125')
        scratch.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch))).resolve()
        for name, path in (('BASE_DIR', self.root), ('WORKFLOWS_DIR', self.root / 'workflows'),
                           ('SCRIPTS_DIR', self.root / 'scripts')):
            self.enterContext(patch.object(storage, name, path))
        self.session = WorkflowSession(Workflow(name='Queue', steps=[
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 1}},
        ]))
        self.session.save()
        self.page = start_page(self.session, discover_library(studio_scripts=True))
        self.addCleanup(self.page.context._library_refresh.close)

    def test_start_saves_dirty_steps_without_rescanning_unchanged_library_entry(self):
        self.session.update_step(0, dict(self.session.steps[0], repeats=4))
        with patch('macroflow.ui.qt.context.discover_library',
                   side_effect=AssertionError('start must not scan unrelated scripts')):
            self.assertTrue(self.page._run_all())
        self.assertFalse(self.session.dirty)
        self.assertEqual(json.loads(self.session.path.read_text(encoding='utf-8'))['steps'][0]['repeats'], 4)
        playback = self.page.context.playback
        playback.start_workflow.assert_called_once()
        self.assertIs(playback.start_workflow.call_args.args[0], self.session.workflow)
        self.assertEqual(playback.start_workflow.call_args.kwargs['start_index'], 0)
        self.assertFalse(playback.start_workflow.call_args.kwargs['include_global_modules'])
        self.assertTrue(playback.start_workflow.call_args.kwargs['include_script_globals'])
        self.page.context.libraryChanged.emit.assert_not_called()
        self.page.context.workflowChanged.emit.assert_called_once_with()
        self.page.context.save_settings.assert_called_once_with()

    def test_clean_start_does_not_save_or_scan(self):
        with patch('macroflow.ui.qt.context.discover_library', side_effect=AssertionError('scan')):
            self.assertTrue(self.page._run_all())
        self.page.context.save_settings.assert_not_called()
        self.page.context.libraryChanged.emit.assert_not_called()
        self.page.context.playback.start_workflow.assert_called_once()

    def test_save_failure_does_not_start(self):
        self.session.history.dirty = True
        with patch.object(storage, 'save_workflow', side_effect=OSError('disk write failed')):
            self.assertFalse(self.page._run_all())
        self.assertTrue(self.session.dirty)
        self.page.context.playback.start_workflow.assert_not_called()
        self.page.context.libraryChanged.emit.assert_not_called()

    def test_saved_content_refreshes_runner_preview_without_refreshing_catalog(self):
        # Execute the constructor's real signal wiring without constructing a window.
        import textwrap

        tree = ast.parse(textwrap.dedent(inspect.getsource(RunnerWindow.__init__)))
        wiring = [node for node in tree.body[0].body if isinstance(node, ast.Expr)
                  and isinstance(node.value, ast.Call)
                  and ast.unparse(node.value.func) == 'self.context.workflowChanged.connect']
        self.assertEqual(len(wiring), 1, 'runner must listen for saved workflow content')
        window = SimpleNamespace(context=self.page.context, preview_table=Mock(),
                                 selected_entry=lambda: ('workflow', str(self.session.path)))
        window.context.module_objects = {}
        window._refresh_preview = MethodType(RunnerWindow._refresh_preview, window)
        signal = self.page.context.workflowChanged
        signal.connect.side_effect = lambda callback: setattr(signal.emit, 'side_effect', callback)
        exec(compile(ast.Module(body=wiring, type_ignores=[]), '<runner wiring>', 'exec'), {'self': window})
        self.session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 2}})
        with patch('macroflow.ui.qt.context.discover_library', side_effect=AssertionError('scan')):
            self.assertTrue(self.page._run_all())
        signal.connect.assert_called_once_with(window._refresh_preview)
        window.preview_table.setRowCount.assert_called_with(2)
        self.page.context.libraryChanged.emit.assert_not_called()

    def test_changed_library_metadata_is_refreshed(self):
        # Category comes from configured roots, even for a workflow file.
        self.page.context.settings['event_scripts_dir'] = str(storage.WORKFLOWS_DIR)
        self.session.history.dirty = True
        self.assertTrue(self.page._run_all())
        finish_library(self.page.context)
        self.assertEqual(self.page.context.library, discover_library(self.page.context.settings, studio_scripts=True))
        self.assertEqual(self.page.context.library[0].category, 'event')
        self.page.context.libraryChanged.emit.assert_called_once_with()

    def test_new_renamed_and_save_as_entries_are_refreshed(self):
        for operation in ('new', 'rename', 'save_as'):
            with self.subTest(operation=operation):
                session = WorkflowSession.load(self.session.path)
                page = start_page(session, discover_library(studio_scripts=True))
                self.addCleanup(page.context._library_refresh.close)
                target = None
                if operation == 'new':
                    session.path = None
                    session.workflow.name = 'New queue'
                elif operation == 'rename':
                    session.workflow.name = 'Renamed queue'
                else:
                    target = storage.WORKFLOWS_DIR / 'Save As.json'
                page.context.save_workflow(target)
                finish_library(page.context)
                self.assertEqual(page.context.library, discover_library(studio_scripts=True))
                self.assertIn(session.path, [item.path for item in page.context.library])
                page.context.libraryChanged.emit.assert_called_once_with()
                # Recreate the source removed by rename for the next subcase.
                self.session.save()
