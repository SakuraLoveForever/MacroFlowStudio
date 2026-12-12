import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.settings import SettingsPage
from macroflow.ui.qt.quit_guard import PrivateRiftQuitGuard


class PrivateWorkspaceResolutionTests(unittest.TestCase):
    def test_starting_a_workflow_in_the_workspace_does_not_change_monitor_settings(self):
        context = SimpleNamespace(
            settings={'execution_resolution': 'Test display mode'},
            playback=Mock(),
            _fit_windows_to_screen=Mock(),
            _append_log=Mock(),
        )
        with (patch('macroflow.execution.workspace_instance.current_workspace', return_value=object()),
              patch('macroflow.core.resolution.build_resolution_action') as build,
              patch('macroflow.services.workflow._apply_resolution') as apply):
            AppContext._apply_execution_resolution(context)
        build.assert_not_called()
        apply.assert_not_called()


class PrivateDesktopSwitchWorkerTests(unittest.TestCase):
    def setUp(self):
        self.desktop = Mock(visible=False)
        self.page = SimpleNamespace(
            private_desktop=self.desktop, private_desktop_switching=False,
            notice=Mock(), _private_desktop_switched=Mock(),
            private_desktop_label=Mock(), private_desktop_button=Mock(),
        )
        self.page._switch_private_desktop = lambda: SettingsPage._switch_private_desktop(self.page)
        self.page._refresh_private_desktop = lambda: SettingsPage._refresh_private_desktop(self.page)

    def test_only_the_native_studio_wires_f11_to_the_same_asynchronous_settings_switch(self):
        native = Mock()
        companion = Mock()
        with patch('macroflow.ui.qt.app.current_workspace', return_value=None):
            MainWindow._wire(native)
        native.context.desktopToggleRequested.connect.assert_called_once_with(
            native.settings_page.toggle_private_desktop, Qt.ConnectionType.QueuedConnection)
        with patch('macroflow.ui.qt.app.current_workspace', return_value=object()):
            MainWindow._wire(companion)
        companion.context.desktopToggleRequested.connect.assert_not_called()

    def test_slow_switch_leaves_settings_and_quit_responsive_and_ignores_reentry(self):
        entered, release, finished = Event(), Event(), Event()

        def toggle():
            entered.set()
            if not release.wait(4):
                raise RuntimeError('test worker timed out')
            self.desktop.visible = True
            return True

        self.desktop.toggle.side_effect = toggle
        self.page._private_desktop_switched.emit.side_effect = lambda *_: finished.set()
        try:
            SettingsPage.toggle_private_desktop(self.page)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.page.private_desktop_switching)
            self.page.notice.show_message.assert_called_once_with("正在切换桌面…", "info")

            SettingsPage.toggle_private_desktop(self.page)
            SettingsPage._refresh_private_desktop(self.page)
            with patch('macroflow.ui.qt.pages.settings.QFileDialog.getOpenFileName') as select:
                SettingsPage._launch_private_desktop_program(self.page)
                select.assert_not_called()
            self.assertFalse(MainWindow._close_private_desktop(Mock(settings_page=self.page)))
            self.desktop.toggle.assert_called_once_with()
            self.desktop.close.assert_not_called()
            self.page.private_desktop_label.setText.assert_not_called()
        finally:
            release.set()
            self.assertTrue(finished.wait(2))

        self.page._private_desktop_switched.emit.assert_called_once_with(True, "")
        SettingsPage._on_private_desktop_switched(self.page, True, "")
        self.assertFalse(self.page.private_desktop_switching)
        self.page.private_desktop_label.setText.assert_called_once_with("当前桌面  私有桌面")
        self.assertTrue(MainWindow._close_private_desktop(Mock(settings_page=self.page)))
        self.desktop.close.assert_called_once_with()

    def test_failure_is_reported_on_completion_and_can_be_retried(self):
        self.desktop.toggle.side_effect = [RuntimeError("Windows 桌面切换失败"), True]
        with patch('macroflow.ui.qt.pages.settings.Thread') as thread:
            thread.return_value.start.side_effect = self.page._switch_private_desktop

            SettingsPage.toggle_private_desktop(self.page)
            SettingsPage._on_private_desktop_switched(self.page, *self.page._private_desktop_switched.emit.call_args.args)
            self.page.notice.show_message.assert_called_with("无法切换桌面：Windows 桌面切换失败", "error")
            self.assertFalse(self.page.private_desktop_switching)

            SettingsPage.toggle_private_desktop(self.page)
            SettingsPage._on_private_desktop_switched(self.page, *self.page._private_desktop_switched.emit.call_args.args)
            self.page.notice.show_message.assert_called_with("已切换到私有桌面。按 F7 返回原生桌面。", "success")
            self.assertFalse(self.page.private_desktop_switching)
        self.assertEqual(self.desktop.toggle.call_count, 2)


class PrivateDesktopSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        desktop = self.enterContext(patch("macroflow.ui.qt.pages.settings.PrivateDesktop", autospec=True))
        self.desktop = desktop.return_value
        self.desktop.visible = False
        self.page = SettingsPage(Mock(settings={}, hotkey_bindings=[], library=[], bound_window=None,
                                      coordinate_recorder=Mock(active=False, path=None, last_position=None)))
        self.addCleanup(self.page.deleteLater)

    def test_tab_describes_the_native_desktop_and_f11_return(self):
        navigation, stack = self.page.categories.navigation, self.page.categories.stack
        tab = next((stack.widget(i) for i in range(navigation.count())
                    if navigation.item(i).text() == "私有桌面"), None)
        self.assertIsNotNone(tab, "设置中缺少私有桌面标签")
        buttons = {button.text() for button in tab.findChildren(QPushButton)}
        self.assertEqual(buttons, {"切换到私有桌面", "选择并启动程序…"})
        labels = [label.text() for label in tab.findChildren(QLabel)]
        self.assertTrue(any("当前桌面" in label and "原生桌面" in label for label in labels))
        self.assertTrue(any("F7" in label and "往返切换" in label for label in labels))
        self.assertEqual(self.desktop.mock_calls, [])

    def test_canceling_native_file_picker_leaves_desktop_untouched(self):
        with patch("macroflow.ui.qt.pages.settings.QFileDialog.getOpenFileName", return_value=("", "")) as select:
            self.page._launch_private_desktop_program()
        select.assert_called_once_with(self.page, "选择并启动程序", "", "程序 (*.exe)")
        self.assertEqual(self.desktop.mock_calls, [])
        self.page.context.report_notice.assert_not_called()

    def test_launch_uses_only_the_selected_executable_and_reports_result(self):
        path = r"C:\Program Files\Example\Example.exe"
        with patch("macroflow.ui.qt.pages.settings.QFileDialog.getOpenFileName", return_value=(path, "")):
            self.desktop.launch_program.return_value = 381
            self.page._launch_private_desktop_program()
            self.desktop.launch_program.assert_called_once_with(path)
            self.assertIn("381", self.page.context.report_notice.call_args.args[0])
            self.desktop.launch_program.side_effect = ValueError("请选择本机现有的 .exe 文件")
            self.page._launch_private_desktop_program()
            self.assertIn("请选择本机现有的 .exe 文件", self.page.context.report_notice.call_args.args[0])
        self.desktop.show.assert_not_called()

    def test_actual_desktop_updates_button_and_label_after_f11(self):
        self.desktop.visible = True
        self.page._refresh_private_desktop()
        self.assertEqual(self.page.private_desktop_label.text(), "当前桌面  私有桌面")
        self.assertEqual(self.page.private_desktop_button.text(), "切换到原生桌面")
        self.desktop.visible = False
        self.page._refresh_private_desktop()
        self.assertEqual(self.page.private_desktop_label.text(), "当前桌面  原生桌面")
        self.assertEqual(self.page.private_desktop_button.text(), "切换到私有桌面")

    def test_companion_lifecycle_stop_uses_quit_and_activation_restores_window(self):
        window = Mock()
        window._workspace.requested_action.return_value = 'stop'
        MainWindow._poll_workspace(window)
        window.quit_app.assert_called_once_with()
        window._workspace.requested_action.return_value = 'activate'
        MainWindow._poll_workspace(window)
        window.showNormal.assert_called_once_with()
        window.raise_.assert_called_once_with()
        window.activateWindow.assert_called_once_with()

    def test_private_companion_closes_even_when_settings_choose_tray(self):
        window = SimpleNamespace(
            _save_geometry=Mock(), context=Mock(settings={'close_action': 'tray'}),
            _quitting=False, tray=Mock(), _workspace=Mock(), hide=Mock(),
            _quit_guard=Mock(), _shutdown=Mock())
        window._quit_guard.defer.return_value = False
        event = Mock()
        MainWindow.closeEvent(window, event)
        window.hide.assert_not_called()
        window.tray.showMessage.assert_not_called()
        window._shutdown.assert_called_once_with()
        event.accept.assert_called_once_with()

    def test_qt_quit_waits_for_desktop_restore_then_releases_and_resumes(self):
        window = Mock(settings_page=self.page, context=self.page.context)
        self.desktop.close.side_effect = [RuntimeError("无法切回原生桌面"), None]
        window.context.defer_private_rift_shutdown.return_value = False
        app = Mock()
        retry_close = Mock(return_value=True)
        with patch("macroflow.ui.qt.quit_guard.QCoreApplication.instance", return_value=app):
            guard = PrivateRiftQuitGuard(self.page, retry_close,
                                         close_workspace=lambda: MainWindow._close_private_desktop(window))
        self.assertTrue(guard.eventFilter(app, QEvent(QEvent.Type.Quit)))
        window.banner.show_message.assert_called_once_with("无法关闭私有桌面：无法切回原生桌面", "error")
        retry_close.assert_not_called()
        app.quit.assert_not_called()
        guard._resume()
        self.assertEqual(self.desktop.close.call_count, 2)
        retry_close.assert_called_once_with()
        app.quit.assert_called_once_with()
