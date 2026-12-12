"""Workflow state changes through the bulk command without starting a GUI."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import Qt

from macroflow.core import storage
from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.models import WorkflowTableModel
from macroflow.ui.qt.pages.workflows import WorkflowsPage


class WorkflowToggleTests(unittest.TestCase):
    def test_checkbox_is_the_only_state_representation(self):
        model = WorkflowTableModel()
        model.set_steps([{"enabled": True}, {"enabled": False}])
        status_column = WorkflowTableModel.ENABLED_COLUMN
        for row, state in enumerate((Qt.Checked, Qt.Unchecked)):
            for column in range(model.columnCount()):
                index = model.index(row, column)
                if column == status_column:
                    self.assertEqual(model.data(index, Qt.CheckStateRole), state)
                    self.assertIsNone(model.data(index, Qt.DisplayRole))
                else:
                    self.assertIsNone(model.data(index, Qt.CheckStateRole))
                self.assertIsNone(model.data(index, Qt.BackgroundRole))
                self.assertIsNone(model.data(index, Qt.ForegroundRole))
                self.assertFalse(model.flags(index) & Qt.ItemIsUserCheckable)

    def test_checkbox_change_updates_session_history_and_emits_source_row(self):
        session = WorkflowSession.new("状态")
        session.add_step({"kind": "global_module"})
        session.add_step({"kind": "script", "script": "example.py", "enabled": True})
        session.mark_saved()
        model = WorkflowTableModel(session)
        rows = []
        model.stepEnabledChanged.connect(rows.append)
        updates = []
        model.dataChanged.connect(lambda first, last, roles: updates.append((first.row(), last.row(), roles)))
        index = model.index(1, model.ENABLED_COLUMN)
        self.assertTrue(model.flags(index) & Qt.ItemIsUserCheckable)
        self.assertFalse(model.setData(index, Qt.Checked, Qt.CheckStateRole))
        self.assertFalse(model.setData(index, Qt.PartiallyChecked, Qt.CheckStateRole))
        self.assertFalse(session.dirty)

        self.assertTrue(model.setData(index, Qt.Unchecked.value, Qt.CheckStateRole))
        self.assertEqual(rows, [1])
        self.assertEqual(updates, [(1, 1, [Qt.CheckStateRole]), (1, 1, [Qt.DisplayRole])])
        self.assertEqual(model.index(1, model.STATUS_COLUMN).data(), "已停用")
        self.assertEqual(index.data(Qt.CheckStateRole), Qt.Unchecked)
        self.assertTrue(session.dirty)
        self.assertTrue(session.undo())
        self.assertEqual(index.data(Qt.CheckStateRole), Qt.Checked)

        model.set_enable_editable(False)
        self.assertFalse(model.flags(index) & Qt.ItemIsUserCheckable)
        self.assertFalse(model.flags(index) & Qt.ItemIsEnabled)
        self.assertFalse(model.setData(index, Qt.Unchecked, Qt.CheckStateRole))
        self.assertEqual(rows, [1])
        model.set_enable_editable(True)
        self.assertTrue(model.flags(index) & Qt.ItemIsUserCheckable)

    def test_toggle_preserves_selection_scope_history_and_saved_state(self):
        session = WorkflowSession.new("状态")
        for kind, enabled in (("script", True), ("global_module", True), ("script", False)):
            session.add_step({"kind": kind, "enabled": enabled})
        session.mark_saved()
        page = SimpleNamespace(
            session=session, _selected_rows=lambda: [0, 2],
            _refresh_model=Mock(), _select_rows=Mock(), _update_header=Mock(),
            banner=SimpleNamespace(show_message=Mock()),
        )
        # A mixed selection becomes uniformly enabled; a second press disables it.
        WorkflowsPage._toggle_steps(page)
        self.assertEqual([step["enabled"] for step in session.steps], [True, True, True])
        self.assertTrue(session.dirty)
        page._select_rows.assert_called_once_with([0, 2])
        WorkflowsPage._toggle_steps(page)
        self.assertEqual([step["enabled"] for step in session.steps], [False, True, False])
        self.assertTrue(session.undo())
        self.assertEqual([step["enabled"] for step in session.steps], [True, True, True])
        self.assertTrue(session.redo())
        self.assertEqual([step["enabled"] for step in session.steps], [False, True, False])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "workflow.json"
            storage.save_workflow(session.workflow, path)
            restored = WorkflowSession.load(path)
        self.assertEqual([step["enabled"] for step in restored.steps], [False, True, False])

    def test_empty_selection_does_not_change_history(self):
        session = WorkflowSession.new()
        page = SimpleNamespace(session=session, _selected_rows=lambda: [],
                               banner=SimpleNamespace(show_message=Mock()))
        WorkflowsPage._toggle_steps(page)
        self.assertFalse(session.dirty)
        self.assertFalse(session.undo())


if __name__ == "__main__":
    unittest.main()
