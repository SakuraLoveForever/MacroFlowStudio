"""Hidden-widget regressions for log reading and repeated HUD collapse."""
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class LogAndMiniStateTests(unittest.TestCase):
    def run_hidden(self, script):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', textwrap.dedent(script)],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONPATH': '.deps;src;.'},
            capture_output=True, text=True, timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_log_reading_survives_append_and_explicit_resume(self):
        self.run_hidden('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.pages.logs import LogsPage
            app = QApplication([])
            signal = SimpleNamespace(connect=lambda *_: None)
            lines = [f'line {i}' for i in range(200)]
            context = SimpleNamespace(settings={'log_auto_scroll': False, 'log_display_limit': 500},
                set_log_preferences=lambda **_: None, logPreferencesChanged=signal,
                log_lines=lines, trace_lines=lines,
                global_lines={'workflow': lines, 'script': lines},
                logAppended=signal, traceAppended=signal, globalAppended=signal)
            page = LogsPage(context)
            view = page.table
            view.resize(400, 100)
            view.doItemsLayout()
            bar = view.verticalScrollBar()
            assert bar.maximum() > 10
            view.selectRow(11)
            bar.setValue(10)
            model = view.model()
            first_line = model.index(view.rowAt(0), 2).data()
            selection = view.selectionModel().selectedRows(2)[0].data()
            page._on_event('new arrival')
            page._on_trace('trace arrival')
            page._on_global('workflow', 'global arrival')
            page._flush_pending()
            assert model.index(view.rowAt(0), 2).data() == first_line
            assert view.selectionModel().selectedRows(2)[0].data() == selection
            page.autoscroll.setChecked(False)
            page.autoscroll.setChecked(True)
            assert bar.value() == bar.maximum()
            assert view.selectionModel().selectedRows(2)[0].data() == selection
            page._on_event('following')
            page._flush_pending()
            assert bar.value() == bar.maximum()
        ''')

    def test_append_keeps_emoji_and_selection_in_surviving_rows(self):
        self.run_hidden('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.pages.logs import LogsPage
            app = QApplication([])
            signal = SimpleNamespace(connect=lambda *_: None)
            context = SimpleNamespace(settings={}, set_log_preferences=lambda **_: None,
                logPreferencesChanged=signal, log_lines=['😀 first', 'second'], trace_lines=[],
                global_lines={'workflow': [], 'script': []},
                logAppended=signal, traceAppended=signal, globalAppended=signal)
            page = LogsPage(context)
            view = page.table
            view.selectRow(1)
            page._on_event('third')
            page._flush_pending()
            model = view.model()
            assert [model.index(row, 2).data() for row in range(model.rowCount())] == ['😀 first', 'second', 'third']
            assert view.selectionModel().selectedRows(2)[0].data() == 'second'
        ''')

    def test_bounded_history_keeps_reading_the_same_surviving_log(self):
        self.run_hidden('''
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt.pages.logs import LogsPage
            app = QApplication([])
            signal = SimpleNamespace(connect=lambda *_: None)
            lines = [f'line {i}' for i in range(100)]
            context = SimpleNamespace(settings={'log_auto_scroll': False},
                set_log_preferences=lambda **_: None, logPreferencesChanged=signal,
                log_lines=lines, trace_lines=[],
                global_lines={'workflow': [], 'script': []},
                logAppended=signal, traceAppended=signal, globalAppended=signal)
            page = LogsPage(context)
            view = page.table
            view.resize(400, 100)
            view.doItemsLayout()
            view.verticalScrollBar().setValue(10)
            model = view.model()
            before = model.index(view.rowAt(0), 2).data()
            page._on_event('rollover')
            page._flush_pending()
            after = model.index(view.rowAt(0), 2).data()
            assert after == before == 'line 10', (before, after)
            assert model.index(0, 2).data() == 'line 1'
        ''')

    def test_repeated_corner_collapse_keeps_original_expanded_and_badge_positions(self):
        self.run_hidden('''
            from types import SimpleNamespace
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import QRect
            from macroflow.ui.qt.execution_mini import ExecutionMiniWindow, WIDTH
            app = QApplication([])
            context = SimpleNamespace(settings={'execution_mini_edge_hide': True}, toggle_pause=lambda: None)
            window = ExecutionMiniWindow(context)
            area = {'left': -1920, 'top': -200, 'width': 1600, 'height': 1000}
            window._work_area = lambda at=None: area
            height = window._expanded_height()
            anchor = QRect(-1920 + 12, -200 + 12, WIDTH, height)
            window._anchor = QRect(anchor)
            window._tab = window._edge_tab(anchor.x(), anchor.y())
            original_tab = QRect(window._tab)
            original_badge = window._badge_rect()
            window._animate_to = lambda rect: window.setGeometry(rect)
            with patch('macroflow.ui.qt.execution_mini.make_window_no_activate'), \
                 patch('macroflow.ui.qt.execution_mini.set_rounded_window'):
                for _ in range(3):
                    window.collapse()
                    window._finish_transition()
                    assert window._anchor == anchor, (window._anchor, anchor)
                    assert window._badge_rect() == original_badge
                    window.update_action('a new action')
                    window.expand()
                    assert window.geometry() == anchor, (window.geometry(), anchor)
                    assert window._tab == original_tab
            assert not window.isVisible()
        ''')
