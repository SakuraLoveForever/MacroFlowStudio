"""Offscreen wheel and live-log reading regressions."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


FIXTURE = '''
from types import SimpleNamespace
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication
from macroflow.ui.qt.pages.logs import LogsPage

app = QApplication([])
signal = SimpleNamespace(connect=lambda *_: None)
context = SimpleNamespace(settings={'log_display_limit': 500, 'log_auto_scroll': True},
    set_log_preferences=lambda **_: None, logPreferencesChanged=signal,
    logAppended=signal, traceAppended=signal, globalAppended=signal,
    log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []})
page = LogsPage(context)
view = page.table
view.resize(680, 300)
for index in range(500):
    for source in ('event', 'trace', 'workflow', 'script'):
        page._receive(source, f'line {index} {source}')
page._flush_pending()
view.doItemsLayout()
bar = view.verticalScrollBar()
bar.setValue(bar.maximum())

def wheel(delta):
    event = QWheelEvent(QPointF(11, 11), QPointF(11, 11), QPoint(), QPoint(0, delta),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(view.viewport(), event)

def top_message():
    return page.proxy.index(view.rowAt(0), 2).data()
'''


class LogScrollResponseTests(unittest.TestCase):
    def run_offscreen(self, script):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', FIXTURE + textwrap.dedent(script)],
            cwd=root, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                           'PYTHONPATH': f'{root / ".deps"};{root / "src"};{root}'},
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wheel_moves_immediately_in_both_directions(self):
        self.run_offscreen('''
            before = bar.value()
            wheel(120)
            assert bar.value() < before, (before, bar.value())
            before = bar.value()
            wheel(-120)
            assert bar.value() > before, (before, bar.value())
        ''')

    def test_live_batches_keep_manual_reading_and_resume_at_bottom(self):
        self.run_offscreen('''
            bar.setValue(bar.maximum() // 2)
            view.selectRow(view.rowAt(0) + 1)
            before = top_message()
            selected = view.selectionModel().selectedRows(2)[0].data()
            for index in range(30):
                page._receive('event', f'arrival {index}')
            page._flush_pending()
            assert top_message() == before, (before, top_message())
            assert view.selectionModel().selectedRows(2)[0].data() == selected
            assert page.autoscroll.isChecked()
            bar.setValue(bar.maximum())
            page._receive('trace', 'resume at bottom')
            page._flush_pending()
            assert bar.value() == bar.maximum()
            bar.setValue(bar.maximum() // 2)
            page.autoscroll.setChecked(False)
            page.autoscroll.setChecked(True)
            assert bar.value() == bar.maximum()
            page._receive('script', 'explicit resume')
            page._flush_pending()
            assert bar.value() == bar.maximum()
        ''')

    def test_focused_log_remains_visible_during_new_logs(self):
        self.run_offscreen('''
            assert page.focus_message('line 250 workflow')
            before = top_message()
            selected = view.selectionModel().selectedRows(2)[0].data()
            page._receive('event', 'arrival while inspecting error')
            page._flush_pending()
            assert top_message() == before, (before, top_message())
            assert view.selectionModel().selectedRows(2)[0].data() == selected
        ''')

    def test_clear_resumes_enabled_follow_and_cancel_keeps_reading_position(self):
        self.run_offscreen('''
            from unittest.mock import patch

            bar.setValue(0)
            before = top_message()
            with patch('macroflow.ui.qt.pages.logs.confirmation_dialog') as confirm:
                confirm.return_value.exec.return_value = False
                page._clear()
                assert top_message() == before
                page._receive('trace', 'arrival after cancel')
                page._flush_pending()
                assert top_message() == before
                assert bar.value() < bar.maximum()

                confirm.return_value.exec.return_value = True
                page._clear()
                assert page.model.rowCount() == 0
                for index in range(30):
                    page._receive('event', f'after clear {index}')
                page._flush_pending()
                assert bar.maximum() > 0
                assert bar.value() == bar.maximum(), (bar.value(), bar.maximum())

                page.autoscroll.setChecked(False)
                page._clear()
                for index in range(30):
                    page._receive('event', f'without follow {index}')
                page._flush_pending()
                assert bar.value() == 0 and bar.maximum() > 0
        ''')
