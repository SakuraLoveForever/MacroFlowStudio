"""Check the font controls in a separate Qt process with all widgets hidden."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


class NativeFontScaleContractTests(unittest.TestCase):
    """Supported stored choices affect new fonts without constructing a widget."""

    def test_supported_choices_scale_the_application_font_and_reject_other_values(self):
        from macroflow.ui.qt import theme

        self.assertEqual(tuple(theme.FONT_SCALES), (90, 95, 100, 105, 110))
        app = Mock()
        for stored, points in ((90, 9.0), (95, 9.5), (100, 10.0), (105, 10.5), (110, 11.0),
                               (89, 10.0), (111, 10.0), (103, 10.0), ('90', 10.0),
                               (True, 10.0), (None, 10.0)):
            with self.subTest(stored=stored), patch.object(theme.QApplication, 'instance', return_value=app):
                app.property.return_value = stored
                font = theme.app_font()
                self.assertEqual(font.family(), 'Microsoft YaHei UI')
                self.assertEqual(font.pointSizeF(), points)
                self.assertEqual(theme.normalize_font_scale(stored), int(points * 10))


class UiFontScaleTests(unittest.TestCase):
    def run_hidden_qt(self, check):
        result = subprocess.run(
            [sys.executable, '-c', f'from {__name__} import {check}; {check}()'],
            capture_output=True, text=True, encoding='utf-8', timeout=30,
            env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                 'PYTHONPATH': os.pathsep.join(sys.path), 'PYTHONIOENCODING': 'utf-8'},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_settings_changes_existing_fonts_and_saves_each_step(self):
        self.run_hidden_qt('check_settings_control')

    def test_live_scale_keeps_theme_installed_on_complete_page_stack(self):
        self.run_hidden_qt('check_live_page_stack')

    def test_startup_applies_valid_saved_scale_before_constructing_the_window(self):
        self.run_hidden_qt('check_startup_font_scale')

    def test_adventure_plugin_row_only_opens_adventure_settings(self):
        self.run_hidden_qt('check_adventure_entry')


def check_settings_control():
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QMainWindow, QPushButton, QVBoxLayout
    from macroflow.core import storage
    from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder
    from macroflow.ui.qt.pages.settings import SettingsPage
    from macroflow.ui.qt.theme import CONTROL_HEIGHT, apply_theme
    from macroflow.ui.qt.widgets.dialog import prepare_dialog

    case = unittest.TestCase()
    app = QApplication([])
    apply_theme(app)
    with tempfile.TemporaryDirectory() as folder, patch.object(
            storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
        context = Mock(settings=storage.load_app_settings(), hotkey_bindings=[],
                       bound_window=None, coordinate_recorder=CoordinateRecorder(Path(folder) / '坐标记录'))
        window = QMainWindow()
        page = SettingsPage(context, window)
        window.setCentralWidget(page)
        window.resize(1040, 700)
        scale = page.font_scale_control
        case.assertTrue(page.header.isAncestorOf(scale))
        increase = next(b for b in scale.findChildren(QPushButton) if b.text() == '+')
        decrease = next(b for b in scale.findChildren(QPushButton) if b.text() == '−')
        value = next(label for label in scale.findChildren(QLabel) if label.text() == '100%')
        body = QLabel('正文', page)
        title = page.categories.stack.widget(0).widget().layout().itemAt(0).widget().title_label
        for widget in (body, title):
            widget.ensurePolished()
        case.assertEqual((body.font().pointSizeF(), title.font().pointSizeF()), (10.0, 11.0))

        increase.click()
        case.assertEqual(value.text(), '105%')
        case.assertEqual((body.font().pointSizeF(), title.font().pointSizeF()), (10.5, 11.55))
        increase.click()
        case.assertEqual(value.text(), '110%')
        case.assertFalse(increase.isEnabled())
        case.assertEqual((body.font().pointSizeF(), title.font().pointSizeF()), (11.0, 12.1))
        case.assertEqual(window.size(), QSize(1040, 700))
        case.assertEqual(increase.size(), QSize(CONTROL_HEIGHT, CONTROL_HEIGHT))
        case.assertEqual(decrease.size(), QSize(CONTROL_HEIGHT, CONTROL_HEIGHT))
        # The approved header permits the percentage label to grow with its
        # font metrics; it is no longer pinned to a 44-pixel width.
        case.assertGreaterEqual(value.minimumWidth(), value.fontMetrics().horizontalAdvance(value.text()))
        case.assertGreater(value.maximumWidth(), value.minimumWidth())
        case.assertEqual(storage.load_app_settings()['ui_font_scale'], 110)

        dialog = QDialog(window)
        dialog_title = QLabel('副标题', dialog)
        dialog_title.setObjectName('PageTitle')
        QVBoxLayout(dialog).addWidget(dialog_title)
        prepare_dialog(dialog)
        dialog_title.ensurePolished()
        case.assertEqual(dialog_title.font().pointSizeF(), 12.1)
        with patch.object(storage, '_write_json', side_effect=OSError('disk unavailable')):
            decrease.click()
        case.assertEqual(value.text(), '110%')
        case.assertEqual(context.settings['ui_font_scale'], 110)
        case.assertEqual(body.font().pointSizeF(), 11.0)

        for _ in range(4):
            decrease.click()
        case.assertFalse(decrease.isEnabled())
        case.assertTrue(increase.isEnabled())
        case.assertEqual(value.text(), '90%')
        case.assertEqual((body.font().pointSizeF(), title.font().pointSizeF()), (9.0, 9.9))
        case.assertEqual(dialog_title.font().pointSizeF(), 9.9)
        for _ in range(2):
            increase.click()
        case.assertEqual((body.font().pointSizeF(), title.font().pointSizeF()), (10.0, 11.0))
        case.assertEqual(storage.load_app_settings()['ui_font_scale'], 100)
        case.assertFalse(window.isVisible())


def check_adventure_entry():
    from PySide6.QtWidgets import QApplication, QPushButton
    from macroflow.ui.qt.pages.plugins import PluginsPage, _PluginRow

    case = unittest.TestCase()
    app = QApplication([])
    context = Mock(disconnect_enabled=False)
    with patch.object(PluginsPage, '_reload_external'), patch.object(PluginsPage, '_refresh_status'):
        page = PluginsPage(context)
    row = next(row for row in page.findChildren(_PluginRow) if row.title_label.accessibleName() == '冒险自动进房')
    buttons = row.action_box.findChildren(QPushButton)
    case.assertEqual([button.text() for button in buttons], ['打开'])
    with patch('macroflow.ui.qt.pages.plugins.open_adventure_window') as open_adventure:
        buttons[0].click()
    open_adventure.assert_called_once_with(context, page)


def check_live_page_stack():
    from PySide6.QtWidgets import QApplication, QLabel, QWidget
    from macroflow.core import storage
    from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder
    from macroflow.services.session import WorkflowSession
    from macroflow.ui.qt.app import MainWindow
    from macroflow.ui.qt.theme import apply_theme

    case = unittest.TestCase()
    app = QApplication([])
    apply_theme(app)
    context = Mock(settings={}, library=[], autoroute_catalog=(), module_objects={}, script_session=None,
                   workflow_session=WorkflowSession.new(), hotkey_bindings=[],
                   bound_window=None, bound_title='', disconnect_enabled=False,
                   warehouse_service=None, homeland_service=None, reward_service=None,
                   coordinate_recorder=CoordinateRecorder(storage.SCRIPTS_DIR / '坐标记录'),
                   log_lines=[], trace_lines=[], global_lines={'workflow': [], 'script': []})
    context.interval_plugins.configs.return_value = []
    context.playback.running = context.recording.running = False
    with tempfile.TemporaryDirectory() as folder, patch.object(
            storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'), patch.object(
            MainWindow, '_build_tray'):
        window = MainWindow(context)
        window.select_page('settings')
        for widget in window.findChildren(QWidget):
            widget.ensurePolished()
        app.processEvents()
        original_theme = app.styleSheet()
        original_size = window.size()
        page = window.settings_page
        with patch.object(app, 'setStyleSheet', wraps=app.setStyleSheet) as set_stylesheet:
            page._increase_font.click()
            app.processEvents()
        set_stylesheet.assert_not_called()
        case.assertEqual(app.styleSheet(), original_theme,
                         'Live font changes must not repolish the complete theme')
        case.assertEqual(page._font_scale_value.text(), '105%')
        case.assertEqual(page._font_scale_value.font().pointSizeF(), 10.5)
        case.assertEqual(window.workflows_page.view.horizontalHeader().font().pointSizeF(), 9.45)
        new_label = QLabel('正文', page)
        new_label.ensurePolished()
        case.assertEqual(new_label.font().pointSizeF(), 10.5)
        case.assertEqual(window.size(), original_size)
        case.assertFalse(window.isVisible())


def check_startup_font_scale():
    from PySide6.QtWidgets import QApplication, QLabel
    from macroflow.core import storage
    from macroflow.ui.qt import app as studio

    case = unittest.TestCase()
    app = QApplication([])
    window = Mock()
    with tempfile.TemporaryDirectory() as folder, patch.object(
            storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'), patch.object(app, 'exec', return_value=0):
        for config, expected in (({'ui_font_scale': 95}, 9.5), ({'ui_font_scale': 110}, 11.0),
                                 ({}, 10.0), ({'ui_font_scale': 111}, 10.0),
                                 ({'ui_font_scale': 103}, 10.0), ({'ui_font_scale': '90'}, 10.0)):
            storage.save_app_settings(config)
            context = Mock(settings=storage.load_app_settings())

            def build_window(loaded_context, *, startup):
                case.assertIs(loaded_context, context)
                label = QLabel('正文')
                label.ensurePolished()
                case.assertEqual(label.font().pointSizeF(), expected)
                return window

            with patch.object(studio, 'AppContext', return_value=context), patch.object(
                    studio, 'MainWindow', side_effect=build_window) as main_window:
                case.assertEqual(studio.run([], startup=Mock()), 0)
            main_window.assert_called_once()
