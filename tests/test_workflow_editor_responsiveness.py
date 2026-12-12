"""Exercise workflow creation and checkbox edits without Qt widgets."""
import json
from pathlib import Path
import tempfile
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from macroflow.core import storage
from macroflow.services.library import LibraryItem
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.models import WorkflowTableModel
from macroflow.ui.qt.pages.workflows import WorkflowsPage


class WorkflowEditorResponsivenessTests(unittest.TestCase):
    def test_repeated_checkbox_edits_only_refresh_dirty_indicator(self):
        session = WorkflowSession.new()
        session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
        session.mark_saved()
        page = SimpleNamespace(session=session, embedded=False, dirty_label=Mock(),
                               _update_header=Mock(), _sync_run_controls=Mock())
        model = WorkflowTableModel(session)
        model.stepEnabledChanged.connect(lambda row: WorkflowsPage._on_step_enabled_changed(page, row))
        index = model.index(0, model.ENABLED_COLUMN)
        for state in (False, True, False, True, False):
            self.assertTrue(model.setData(index, Qt.Checked if state else Qt.Unchecked, Qt.CheckStateRole))
            self.assertEqual(session.steps[0]['enabled'], state)
        page._update_header.assert_not_called()
        page._sync_run_controls.assert_not_called()
        page.dirty_label.setVisible.assert_called_with(True)
        self.assertTrue(session.undo())
        self.assertTrue(session.steps[0]['enabled'])
        self.assertTrue(session.redo())
        self.assertFalse(session.steps[0]['enabled'])

    def test_new_workflow_saves_editable_empty_json_without_library_scan(self):
        scratch = Path('.tmp/workflow-editor-lag-20261126')
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            target = Path(directory).resolve() / 'New.json'
            unrelated = LibraryItem('script', target.parent / 'unrelated.py', 'unrelated')
            context = SimpleNamespace(library=[unrelated], settings={}, libraryChanged=Mock(),
                                      _library_refresh=LibraryRefresh(Mock()),
                                      _library_needs_scan=False, _library_workflow_updates={},
                                      workflowChanged=Mock(), recovery=Mock(),
                                      _discard_pending_recording=Mock(), save_settings=Mock())
            context.refresh_library = MethodType(AppContext.refresh_library, context)
            context.open_workflow = Mock(wraps=MethodType(AppContext.open_workflow, context))
            page = SimpleNamespace(context=context, _can_edit=lambda: True,
                                   confirm_discard=lambda: True, banner=Mock(),
                                   _bind_session=Mock(), session=WorkflowSession.new())
            page._bind_session.side_effect = lambda session, **kwargs: setattr(page, 'session', session)
            context.workflowChanged.emit.side_effect = lambda: WorkflowsPage._sync_from_context(page)
            page._save_python_source = MethodType(WorkflowsPage._save_python_source, page)
            with patch('macroflow.ui.qt.pages.workflows.QFileDialog.getSaveFileName',
                       return_value=(str(target), '')), patch(
                           'macroflow.ui.qt.context.discover_library', side_effect=AssertionError('full scan')):
                self.assertTrue(WorkflowsPage._new(page))
            self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['steps'], [])
            session = page.session
            self.assertIs(context.workflow_session, session)
            self.assertFalse(session.is_python_source)
            self.assertEqual(session.steps, [])
            session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
            self.assertEqual(session.remove_indices([0]), 1)
            self.assertEqual(session.steps, [])
            context.open_workflow.assert_called_once_with(target)
            page._bind_session.assert_called_once_with(session, warn=False)
            self.assertEqual(context.library[0], unrelated)
            self.assertEqual(context.library[-1].path, target)
            context.libraryChanged.emit.assert_called_once_with()

    def test_cancel_new_workflow_keeps_current_document(self):
        page = SimpleNamespace(_can_edit=lambda: True, confirm_discard=lambda: True,
                               context=Mock(), banner=Mock(), session=WorkflowSession.new())
        page._save_python_source = MethodType(WorkflowsPage._save_python_source, page)
        with patch('macroflow.ui.qt.pages.workflows.QFileDialog.getSaveFileName', return_value=('', '')):
            self.assertFalse(WorkflowsPage._new(page))
        page.context.open_workflow.assert_not_called()
        page.context.refresh_library.assert_not_called()


if __name__ == '__main__':
    unittest.main()
