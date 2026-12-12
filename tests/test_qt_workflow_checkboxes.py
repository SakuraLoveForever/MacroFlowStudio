"""Unified workflow editor checks without constructing Qt widgets."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.pages import workflows


class EmbeddedWorkflowTests(unittest.TestCase):
    def test_open_path_returns_false_for_cancel_invalid_json_and_busy_editor(self):
        page = Mock()
        page._can_edit.return_value = True
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'daily.json'
            path.write_text('{"steps": []}', encoding='utf-8')
            page.confirm_discard.return_value = False
            self.assertFalse(workflows.WorkflowsPage.open_path(page, path))
            page.confirm_discard.return_value = True
            path.write_text('{"actions": []}', encoding='utf-8')
            self.assertFalse(workflows.WorkflowsPage.open_path(page, path))
            path.write_text('{"steps": []}', encoding='utf-8')
            page._can_edit.return_value = False
            self.assertFalse(workflows.WorkflowsPage.open_path(page, path))
        page.context.open_workflow.assert_not_called()
        page._bind_session.assert_not_called()

    def test_open_path_returns_true_after_a_valid_workflow_is_bound(self):
        page = Mock()
        page._can_edit.return_value = True
        page.confirm_discard.return_value = True
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'daily.json'
            path.write_text('{"steps": []}', encoding='utf-8')
            self.assertTrue(workflows.WorkflowsPage.open_path(page, path))
            page.context.open_workflow.assert_called_once_with(path)
        page._bind_session.assert_called_once_with(page.context.open_workflow.return_value)

    def test_adding_multiple_modules_creates_one_undo_entry(self):
        session = WorkflowSession.new()
        session.add_step({'kind': 'script', 'script': 'first.py'})
        session.add_step({'kind': 'script', 'script': 'last.py'})
        session.mark_saved()
        page = Mock(session=session, _selected_row=lambda: 0)
        page.context.module_objects = {'one': {}, 'two': {}}
        with patch.object(workflows, 'build_module_action', side_effect=lambda key, *_: {'module_key': key}):
            workflows.WorkflowsPage._insert_modules(page, ['one', 'missing', 'two'], global_modules=False)
        self.assertTrue(session.dirty)
        self.assertEqual([step['action']['module_key'] for step in session.steps[1:3]], ['one', 'two'])
        self.assertTrue(all(step['enabled'] and step['step_id'] for step in session.steps))
        page._select_rows.assert_called_once_with([1, 2])
        self.assertTrue(session.undo())
        self.assertEqual([step['script'] for step in session.steps], ['first.py', 'last.py'])

    def test_adding_global_module_uses_existing_global_action_shape(self):
        session = WorkflowSession.new()
        page = Mock(session=session, _selected_row=lambda: None)
        page.context.module_objects = {'notice': {}}
        with patch.object(workflows, 'build_global_action', return_value={'module_key': 'notice'}):
            workflows.WorkflowsPage._insert_modules(page, ['notice'], global_modules=True)
        step, = session.steps
        self.assertEqual(step['kind'], 'global_module')
        self.assertEqual(step['config']['module_key'], 'notice')
        self.assertTrue(step['enabled'] and step['unlimited'])
        self.assertNotIn('action', step)

    def test_recording_locks_checkbox_editing_and_prevents_run(self):
        page = Mock(_run_state=workflows.WorkflowRunState(), embedded=True)
        page.context.playback.running = False
        page.context.recording.running = True
        page._can_edit = lambda: workflows.WorkflowsPage._can_edit(page)
        page.steps_proxy.rowCount.return_value = 1
        page.steps_toolbar.count.return_value = page.globals_toolbar.count.return_value = 0

        workflows.WorkflowsPage._sync_run_controls(page)
        self.assertFalse(page.can_run)
        page.model.set_enable_editable.assert_called_once_with(False)
        page.settings_button.setEnabled.assert_called_once_with(False)
        page.view.setAcceptDrops.assert_called_once_with(False)

        page.context.recording.running = False
        workflows.WorkflowsPage._sync_run_controls(page)
        self.assertTrue(page.can_run)
        page.model.set_enable_editable.assert_called_with(True)

    def test_run_returns_worker_acceptance(self):
        page = Mock(_run_options=dict(test_mode=True, include_global_modules=True, include_script_globals=True))
        page._prepare_run.return_value = False
        self.assertFalse(workflows.WorkflowsPage._run_all(page))
        page.context.start_workflow.assert_not_called()
        page._prepare_run.return_value = True
        page.context.start_workflow.return_value = False
        self.assertFalse(workflows.WorkflowsPage._run_all(page))
        page.context.start_workflow.return_value = True
        self.assertTrue(workflows.WorkflowsPage._run_all(page))
