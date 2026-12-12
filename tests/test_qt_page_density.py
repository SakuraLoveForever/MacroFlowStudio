"""Responsive page density measured without showing or rendering any window."""
import os
import subprocess
import sys
import textwrap
import unittest


class PageDensityTests(unittest.TestCase):
    def test_settings_tabs_and_simple_dialogs_fit_content(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QCheckBox, QLabel
            from macroflow.core import storage
            from macroflow.execution.ssjj_coordinate_recording import CoordinateRecorder
            from macroflow.ui.qt import widgets
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.pages.settings import SettingsPage
            from macroflow.ui.qt.pages.plugins import PluginsPage
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

            app = QApplication([])
            apply_theme(app)
            context = Mock(settings={}, hotkey_bindings=[], library=[], bound_window=None,
                           bound_title='', disconnect_enabled=False,
                           coordinate_recorder=CoordinateRecorder(storage.SCRIPTS_DIR / '坐标记录'))
            context.interval_plugins.configs.return_value = []
            settings = SettingsPage(context)
            settings.ensurePolished()
            nav, stack = settings.categories.navigation, settings.categories.stack
            assert [nav.item(i).text() for i in range(nav.count())] == [
                '录制与执行', '目标窗口', '快捷键', '目录与说明', '坐标记录', '私有桌面']
            assert all(stack.widget(i).widgetResizable() for i in range(stack.count()))
            assert settings.header.isAncestorOf(settings.font_scale_control)
            recording = stack.widget(0).widget().layout().itemAt(0).widget()
            assert recording.minimumSizeHint().height() <= 240, recording.minimumSizeHint().toTuple()
            target = stack.widget(1).widget().layout().itemAt(0).widget()
            assert target.minimumSizeHint().height() <= 230, target.minimumSizeHint().toTuple()
            assert settings.minimumSizeHint().width() <= 930, settings.minimumSizeHint().toTuple()
            assert stack.widget(2).isAncestorOf(settings.hotkey_table)
            assert stack.widget(3).isAncestorOf(settings.notes_edit)
            assert stack.widget(4).isAncestorOf(settings.coordinate_toggle)
            with patch.object(PluginsPage, '_reload_external'), patch.object(PluginsPage, '_refresh_status'):
                plugins = PluginsPage(context)
            assert plugins.category_combo.count() == 6
            assert plugins.category_combo.currentText() == '全部'
            assert plugins.plugin_list.topLevelItemCount() == 18

            simple = ActionDialog(None, {'type': 'delay', 'ms': 500})
            assert simple.height() <= 360, simple.size().toTuple()
            complex_dialog = ActionDialog(None, {'type': 'image_match'})
            assert simple.height() < complex_dialog.height()
            global_dialog = WorkflowStepDialog({'kind': 'global_module'}, module_objects={}, scripts=[])
            for widget in (global_dialog.repeats_spin, global_dialog.before_spin, global_dialog.interval_spin):
                ancestor = widget
                while ancestor is not global_dialog and not ancestor.isHidden():
                    ancestor = ancestor.parentWidget()
                assert ancestor is not global_dialog
            assert global_dialog.repeat_start_combo.parentWidget().isHidden()
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                text=True, encoding='utf-8', timeout=45,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
