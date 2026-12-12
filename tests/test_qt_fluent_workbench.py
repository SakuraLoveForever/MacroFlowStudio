"""Exercise native workbench behavior through the Studio shell; guarded GUI checks."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class FluentWorkbenchTests(unittest.TestCase):
    def test_navigation_task_toolbar_and_status_fit_both_window_sizes(self):
        command = textwrap.dedent('''
            from types import SimpleNamespace
            from unittest.mock import Mock, patch

            from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
            from PySide6.QtGui import QKeyEvent, QResizeEvent
            from PySide6.QtWidgets import QApplication, QDialog, QMenu, QPushButton, QWidget
            from macroflow.ui.qt.widgets.common import PageButton
            from macroflow.ui.qt.widgets.search import SearchField

            from macroflow.ui.qt.app import MainWindow, NAV_ITEMS
            from macroflow.ui.qt.theme import apply_font_scale, apply_theme

            class Workbench(MainWindow):
                def _build_pages(self):
                    self.scripts_page = QWidget()
                    self.scripts_page.file_menu = QMenu(self.scripts_page)
                    self.workflows_page = QWidget()
                    self.workflows_page.file_menu = QMenu(self.workflows_page)
                    self.workflows_page.can_run = True
                    self.workflows_page.can_pause = False
                    self.workflows_page.can_stop = False
                    self.workflows_page.run_paused = False
                    self.workflows_page._can_edit = lambda: True
                    self.workflows_page.run_state = SimpleNamespace(phase='idle', position='', detail='')
                    workspace = self._build_scripts_workspace()
                    for route, _ in NAV_ITEMS:
                        page = workspace if route in ('scripts', 'workflows') else QWidget()
                        self.pages[route] = page
                        if route != 'workflows':
                            self.stack.addWidget(page)
                    self.logs_page = self.pages['logs']
                    self.logs_page.focus_message = Mock()
                    self.logs_page.focus_latest_error = Mock()

                def _build_tray(self):
                    pass

                def _wire(self):
                    pass

                def _restore_geometry(self):
                    self.setMinimumSize(600, 312)
                    self.resize(820, 480)

            def layout_widget(widget):
                widget.ensurePolished()
                QCoreApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                if widget.layout() is not None:
                    widget.layout().invalidate()
                    widget.layout().setGeometry(widget.rect())
                for child in widget.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
                    if not child.isHidden():
                        layout_widget(child)

            def geometry(widget, window):
                return QRect(widget.mapTo(window, QPoint()), widget.size())

            app = QApplication([])
            apply_theme(app)
            context = SimpleNamespace(settings={}, start_hotkeys=lambda: True, log=Mock(),
                                      library=[], refresh_library=Mock(),
                                      script_session=None, workflow_session=None,
                                      playback=SimpleNamespace(running=False, paused=False),
                                      recording=SimpleNamespace(running=False), stop=Mock(), toggle_pause=Mock())
            window = Workbench(context)
            assert window.size().toTuple() == (820, 480)
            assert window.current_key() == 'scripts'
            assert all(isinstance(button, QPushButton) for button in window.nav_buttons.values())
            assert isinstance(window.task_run_button, PageButton) and window.task_run_button.property("studioPrimary")
            assert isinstance(window.task_pause_button, PageButton)
            assert window.phase_label.text() == '就绪'
            assert window.command_shortcut.key().toString() == 'Ctrl+K'
            with patch.object(QDialog, 'open'):
                window.command_shortcut.activated.emit()
            palette = window.command_palette
            assert isinstance(palette.search, SearchField)
            assert all(command.key != 'monitor' for command in palette._commands)
            assert not hasattr(window, 'monitor_button')
            assert not hasattr(window, 'run_monitor')
            QCoreApplication.sendEvent(palette.search, QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier))
            assert palette.results.currentRow() == 1
            palette.search.setText('设置')
            assert palette.results.count() == 1
            QCoreApplication.sendEvent(palette.search, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
            assert window.current_key() == 'settings'
            window.nav_buttons['workflows'].click()
            assert window.current_key() == 'workflows'
            assert window.task_file_button.menu() is window.workflows_page.file_menu
            assert [key for key, button in window.nav_buttons.items() if button.isChecked()] == ['workflows']
            QCoreApplication.sendEvent(window.nav_buttons['logs'],
                QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier))
            assert window.stack.currentWidget() is window.pages['logs']
            window.nav_buttons['workflows'].click()
            context.playback.running = True
            window._update_controls()
            assert window.phase_label.text() == '运行中'
            assert not window.task_run_button.isEnabled() and not window.task_file_button.isEnabled()
            context.playback.paused = True
            window._update_controls()
            assert window.phase_label.text() == '已暂停'
            assert window.task_pause_button.text() == '继续'
            assert '已暂停' in window.dock_status.text()
            assert window.dock_stop_button.isEnabled()
            window.task_pause_button.click()
            context.toggle_pause.assert_called_once_with()
            with patch('macroflow.ui.qt.app.confirmation_dialog') as confirm:
                confirm.return_value.exec.side_effect = (False, True)
                window.dock_stop_button.click()
                context.stop.assert_not_called()
                window.dock_stop_button.click()
                context.stop.assert_called_once_with()
            context.playback.running = context.playback.paused = False
            context.recording.running = True
            window._update_controls()
            assert window.phase_label.text() == '录制中'
            context.recording.running = False
            window._update_controls()
            assert window.phase_label.text() == '就绪'
            window._track_studio_playback({'kind': 'started', 'text': '样例脚本'})
            window._track_studio_playback({'kind': 'action_started', 'index': 3, 'total': 12})
            window._track_studio_playback({'kind': 'action_started', 'index': 0, 'total': 2, 'depth': 1})
            window._update_controls()
            assert window.phase_label.text() == '运行中'
            assert '子脚本' in window.dock_status.text()
            window._track_studio_playback({'kind': 'started', 'workflow_id': 1})
            state = window.workflows_page.run_state
            state.phase, state.position = 'failed', '第 3 步 / 共 5 步'
            window._update_controls()
            assert '第 3 步 / 共 5 步' in window.dock_status.text()
            assert not window.dock_stop_button.isEnabled()
            window._dispatch_studio_command("error")
            assert window.current_key() == 'logs'
            window.logs_page.focus_latest_error.assert_called_once_with()
            window._open_log_message('第三步失败')
            window.logs_page.focus_message.assert_called_once_with('第三步失败')
            window.select_page('scripts')
            for scale in (90, 100, 105, 110):
                apply_font_scale(app, scale)
                for width, height, rail_width in ((820, 480, 64), (600, 312, 48)):
                    window.resize(width, height)
                    QCoreApplication.sendEvent(window, QResizeEvent(window.size(), window.size()))
                    window.centralWidget().setGeometry(window.rect())
                    layout_widget(window.centralWidget())
                    layout_widget(window.centralWidget())
                    assert window.size().toTuple() == (width, height)
                    assert window.navigation.width() == rail_width
                    assert all((button.text() == '') == (width == 600) for button in window.nav_buttons.values())
                    assert window.page_breadcrumb.isHidden() == (width == 600)
                    navigation = geometry(window.navigation, window)
                    for button in window.nav_buttons.values():
                        assert navigation.contains(geometry(button, window))
                    assert geometry(window.stack, window).left() == rail_width
                    assert geometry(window.dock, window).bottom() == height - 1
                    # Document actions and execution actions have separate native owners.
                    # Keep reachability and non-overlap checks inside each real layout group.
                    groups = ((window.task_file_button, window.script_save_button, window.refresh_tasks_button),
                              (window.task_run_button, window.task_pause_button, window.dock_stop_button))
                    for controls in groups:
                        rects = [geometry(control, window) for control in controls]
                        assert all(window.rect().contains(rect) and rect.left() > navigation.right()
                                   for rect in rects), (scale, width, rects)
                        assert all(not a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:]), (scale, width, rects)
                        assert all(rect.height() >= control.fontMetrics().height()
                                   for rect, control in zip(rects, controls))
                    picker = geometry(window.task_combo, window)
                    assert window.rect().contains(picker) and picker.left() > navigation.right(), (scale, width, picker)
            assert not window.isVisible()
        ''')
        process = subprocess.run(
            [sys.executable, "-c", command], cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1"},
            encoding="utf-8", capture_output=True, timeout=40,
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
