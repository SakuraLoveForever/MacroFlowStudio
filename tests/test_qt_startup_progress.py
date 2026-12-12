"""Real stage completion and startup sequencing, without showing any window."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect, QSize
from macroflow.ui.qt import startup


class StartupProgressTests(unittest.TestCase):
    def test_startup_window_passes_native_input_through_without_taking_focus(self):
        result = subprocess.run(
            [sys.executable, '-c', textwrap.dedent('''
                from PySide6.QtCore import Qt
                from PySide6.QtWidgets import QApplication
                from macroflow.ui.qt.startup import StartupProgress, STAGES, RUNNER_STAGES

                app = QApplication([])
                for stages in (STAGES, RUNNER_STAGES):
                    progress = StartupProgress(stages)
                    progress.winId()
                    flags = progress.windowHandle().flags()
                    assert flags & Qt.WindowTransparentForInput, flags
                    assert flags & Qt.WindowDoesNotAcceptFocus, flags
                    assert progress.testAttribute(Qt.WA_ShowWithoutActivating)
                    assert progress.testAttribute(Qt.WA_TransparentForMouseEvents)
                    assert (progress.width(), progress.height()) == (360, 126)
                    assert not progress.isVisible()
                    assert app.overrideCursor() is None
                    progress.close()
            ''')],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            encoding='utf-8', timeout=20,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(['.deps', 'src'])},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_each_completed_stage_advances_once_and_finishes_at_100(self):
        for stages in (startup.STAGES, startup.RUNNER_STAGES):
            progress = SimpleNamespace(stages=stages, completed=set(), percent=0,
                                       update=Mock(), raise_=Mock(), setAccessibleDescription=Mock())
            with patch.object(startup.QApplication, 'processEvents'):
                for index, key in enumerate(stages, 1):
                    startup.StartupProgress.complete(progress, key)
                    self.assertEqual(progress.percent, round(index * 100 / len(stages)))
                    startup.StartupProgress.complete(progress, key)
                    self.assertEqual(len(progress.completed), index)
            self.assertEqual(progress.percent, 100)

    def test_ring_is_centered_in_the_work_area(self):
        for available in (QRect(0, 0, 1920, 1040), QRect(-1920, 0, 1920, 1040)):
            rect = startup.startup_rect(available, QSize(360, 126))
            self.assertTrue(available.contains(rect))
            self.assertEqual(rect.center(), available.center())

    def test_stage_completion_keeps_the_ring_on_top(self):
        progress = SimpleNamespace(stages=startup.STAGES, completed=set(startup.STAGES) - {'ready'}, percent=0,
                                   update=Mock(), raise_=Mock(), setAccessibleDescription=Mock())
        with patch.object(startup.QApplication, 'processEvents'):
            startup.StartupProgress.complete(progress, 'ready')
        progress.raise_.assert_called_once_with()

    def test_dpi_and_application_precede_the_first_progress_window(self):
        order = []
        app = Mock()
        progress = Mock()
        with patch.object(startup, 'enable_per_monitor_dpi_awareness', side_effect=lambda: order.append('dpi')), \
                patch.object(startup, 'QApplication') as application, \
                patch.object(startup, 'StartupProgress', side_effect=lambda stages: order.append('ring') or progress):
            application.instance.return_value = None
            application.side_effect = lambda args: order.append('application') or app
            self.assertEqual(startup.begin_startup(['macroflow']), (app, progress))
        self.assertEqual(order, ['dpi', 'application', 'ring'])
        progress.show.assert_called_once_with()

    def test_ready_closes_progress_before_entering_the_main_event_loop(self):
        from macroflow.ui.qt import app as shell
        app = Mock()
        app.exec.return_value = 0
        progress = Mock()
        order = []
        progress.close.side_effect = lambda: order.append('close')
        app.exec.side_effect = lambda: order.append('event-loop') or 0
        with patch.object(shell.QApplication, 'instance', return_value=app), \
                patch.object(shell, 'apply_theme'), patch.object(shell, 'AppContext'), \
                patch.object(shell, 'MainWindow') as window:
            self.assertEqual(shell.run(['macroflow'], startup=progress), 0)
        self.assertEqual(order, ['close', 'event-loop'])
        progress.complete.assert_any_call('ready')
        window.assert_called_once_with(unittest.mock.ANY, startup=progress)
        app.setQuitOnLastWindowClosed.assert_called_with(True)

    def test_studio_applies_saved_pin_after_showing_the_main_window(self):
        from macroflow.ui.qt import app as shell
        application = Mock()
        application.exec.return_value = 0
        order = []
        with patch.object(shell.QApplication, 'instance', return_value=application), \
                patch.object(shell, 'apply_theme'), patch.object(shell, 'AppContext'), \
                patch.object(shell, 'MainWindow') as factory:
            window = factory.return_value
            window.show.side_effect = lambda: order.append('show')
            window._execution_window.refresh_topmost.side_effect = lambda: order.append('pin')
            self.assertEqual(shell.run(['macroflow'], startup=Mock()), 0)
        self.assertEqual(order, ['show', 'pin'])
