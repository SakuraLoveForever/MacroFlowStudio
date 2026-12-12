"""Regression checks for long tables and batched, mixed-source log updates."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt

from macroflow.services.session import WorkflowSession
from macroflow.ui.qt.models import WorkflowTableModel


class WorkflowReadTests(unittest.TestCase):
    def test_cell_reads_avoid_snapshot_copy_and_follow_live_edits(self):
        session = WorkflowSession.new("长工作流")
        session.workflow.steps = [{"script": f"step-{index}.json"} for index in range(5000)]
        model = WorkflowTableModel(session)
        snapshot = model.steps()
        snapshot.clear()
        with patch.object(model, "steps", side_effect=AssertionError("cell read copied all steps")):
            self.assertEqual(model.rowCount(), 5000)
            self.assertIs(model.step_at(4999), session.steps[4999])
            self.assertEqual(model.index(4999, 2).data(Qt.DisplayRole), "step-4999")
            session.workflow.steps = [{"script": "replacement.json"}]
            self.assertEqual(model.rowCount(), 1)
            self.assertEqual(model.index(0, 2).data(Qt.DisplayRole), "replacement")


_LOG_SETUP = """
from types import SimpleNamespace
from unittest.mock import Mock
from PySide6.QtWidgets import QApplication
from macroflow.ui.qt.pages.logs import LogsPage
app = QApplication([])
signal = SimpleNamespace(connect=lambda *_: None)
context = SimpleNamespace(settings={'log_auto_scroll': False, 'log_display_limit': 100},
    set_log_preferences=Mock(), logPreferencesChanged=signal,
    logAppended=signal, traceAppended=signal, globalAppended=signal,
    log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []})
page = LogsPage(context)
"""


class LogStreamTests(unittest.TestCase):
    def run_hidden(self, code):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", _LOG_SETUP + textwrap.dedent(code)],
            cwd=root,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": ".deps;src;."},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mixed_stream_rollover_keeps_each_source_and_manual_selection(self):
        self.run_hidden("""
            for index in range(100):
                page._on_event(f'event {index}')
                page._on_trace(f'trace {index}')
                page._on_global('workflow', f'workflow {index}')
                page._on_global('script', f'script {index}')
            page._flush_pending()
            assert page.model.rowCount() == 400, page.model.rowCount()
            view = page.table
            view.resize(500, 150)
            view.doItemsLayout()
            view.verticalScrollBar().setValue(50)
            top_text = view.model().index(view.rowAt(0), 2).data()
            view.selectRow(58)
            selected = view.selectionModel().selectedRows(2)[0].data()
            reset = Mock()
            page.model.modelReset.connect(reset)
            for index in range(120):
                page._on_event(f'next event {index}')
            page._flush_pending()
            assert page.model.rowCount() == 400, page.model.rowCount()
            counts = {source: sum(entry.source == source for entry in page.model.entries)
                      for source in ('event', 'trace', 'workflow', 'script')}
            assert counts == dict(event=100, trace=100, workflow=100, script=100), counts
            assert view.model().index(view.rowAt(0), 2).data() == top_text
            assert view.selectionModel().selectedRows(2)[0].data() == selected
            reset.assert_not_called()
        """)

    def test_limit_change_flushes_pending_once_and_focus_sees_latest_entry(self):
        self.run_hidden("""
            page._on_event('pending entry')
            context.settings['log_display_limit'] = 500
            page._sync_preferences()
            page._flush_pending()
            assert [entry.message for entry in page.model.entries] == ['pending entry']
            page._on_event('latest failure')
            assert page.focus_message('latest failure')
            current = page.table.currentIndex()
            assert current.siblingAtColumn(2).data() == 'latest failure'
            assert [entry.message for entry in page.model.entries] == ['pending entry', 'latest failure']
        """)

    def test_pixel_scroll_keeps_partial_top_row_during_append(self):
        self.run_hidden("""
            from PySide6.QtWidgets import QAbstractItemView
            for index in range(80):
                page._on_event(f'event {index}')
            page._flush_pending()
            view = page.table
            view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            view.resize(500, 150)
            view.doItemsLayout()
            view.verticalScrollBar().setValue(313)
            top = view.model().index(view.rowAt(0), 2)
            top_text, top_offset = top.data(), view.visualRect(top).top()
            page._on_event('arrival')
            page._flush_pending()
            after = view.model().index(view.rowAt(0), 2)
            assert (after.data(), view.visualRect(after).top()) == (top_text, top_offset)
        """)


if __name__ == "__main__":
    unittest.main()
