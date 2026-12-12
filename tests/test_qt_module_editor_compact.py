import os
import subprocess
import sys
import textwrap
import unittest


class CompactModuleEditorTests(unittest.TestCase):
    def test_layout_defaults_and_nested_recognition_persistence(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication, QDialog, QFormLayout, QWidget, QScrollArea
            from PySide6.QtCore import QRect, QSize
            from PySide6.QtGui import QResizeEvent
            from macroflow.core import module_schema as schema
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            recognition = schema.new_recognition_module(name='Old', recognize='image', template='old.png')
            modules = {'r': recognition}
            reloaded = {'r': schema.new_recognition_module(name='New', recognize='number')}
            persist = Mock(return_value=reloaded)
            dialog = ModuleEditorDialog(None, {'module_kind': 'action', 'recognition_key': 'r'},
                modules=modules, key='a', on_modules_changed=persist)
            assert dialog.start_delay_spin.value() == 500
            assert dialog.match_interval_spin.value() == 100
            area = dialog.screen().availableGeometry()
            assert dialog.width() == min(1000, area.width() - 40)
            assert dialog.height() == min(632, area.height() - 72)
            assert dialog.y() == area.top() + 24
            assert len(dialog.findChildren(QScrollArea)) == 1
            body_width = dialog.width() - 40
            assert dialog.action_body.minimumSizeHint().width() <= body_width
            assert dialog.action_form.rowCount() == 1
            assert dialog.workspace_pages.count() == 2
            assert dialog.workspace_pages.currentWidget() is dialog.branch_panel
            assert not hasattr(dialog, 'template_preview')
            for form in dialog.findChildren(QFormLayout):
                assert form.rowWrapPolicy() == (
                    QFormLayout.WrapAllRows if form in (dialog.action_form, dialog.recognition_form)
                    else QFormLayout.DontWrapRows)
            for w in [dialog, *dialog.findChildren(QWidget)]:
                if w.layout(): w.layout().setGeometry(w.rect())
                app.sendEvent(w, QResizeEvent(w.size(), QSize()))
            assert dialog.save_button.mapTo(dialog, dialog.save_button.rect().bottomRight()).y() <= dialog.height()
            child = Mock()
            child.exec.return_value = QDialog.Accepted
            child.value.return_value = reloaded['r']
            with patch('macroflow.ui.qt.module_editor.ModuleEditorDialog', return_value=child):
                dialog._edit_recognition()
            persist.assert_called_once()
            assert persist.call_args.args[0]['r']['name'] == 'New'
            assert dialog.modules is reloaded
            assert dialog.success_editor.complex.module_objects is reloaded
            persist.reset_mock()
            child.exec.return_value = QDialog.Rejected
            with patch('macroflow.ui.qt.module_editor.ModuleEditorDialog', return_value=child):
                dialog._edit_recognition()
            persist.assert_not_called()
            assert dialog.recognition_combo.currentText() == 'New'
            assert not dialog.preview_template_button.isEnabled()
            assert dialog.action_form.isRowVisible(dialog.expected_number_spin.parentWidget())
            assert not dialog.isVisible()
            saved = ModuleEditorDialog(None, schema.new_action_module(start_delay_ms=27, match_interval_ms=35), modules=modules)
            assert saved.start_delay_spin.value() == 27 and saved.match_interval_spin.value() == 35
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
            encoding='utf-8', timeout=40, env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_active_branch_and_action_count_preserve_editor_geometry(self):
        code = textwrap.dedent('''
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.core.module_schema import new_action_module, new_recognition_module
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            modules = {'r': new_recognition_module(name='图像')}
            short = [{'type': 'delay', 'ms': 7}]
            long = [{'type': 'delay', 'ms': index} for index in range(12)]
            module = new_action_module(recognition_key='r', on_success_actions=short,
                                       on_timeout_actions=long)
            dialog = ModuleEditorDialog(None, module, modules=modules)
            success = dialog.success_editor.complex
            failure = dialog.timeout_editor.complex
            assert success.view.maximumHeight() == failure.view.maximumHeight() == 16777215
            assert failure.view.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
            short_dialog = dialog.height()
            position = dialog.pos()
            dialog.pages.setCurrentIndex(1)
            assert dialog.height() == short_dialog
            assert dialog.pos() == position
            assert failure.view.verticalHeader().length() > failure.view.height()
            dialog.pages.setCurrentIndex(0)
            assert dialog.height() == short_dialog
            success.set_actions(long)
            assert dialog.height() == short_dialog
            success.set_actions(short)
            assert dialog.height() == short_dialog
            assert dialog._draft()['on_timeout_actions'] == long
            dialog.workspace_tabs.setCurrentIndex(1)
            dialog.resize(760, 568)
            assert dialog._draft()['on_timeout_actions'] == long
            dialog.workspace_tabs.setCurrentIndex(0)
            assert dialog.branch_pages.widget(0) is dialog.success_editor
            assert dialog.branch_pages.widget(1) is dialog.timeout_editor
        ''')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
            encoding='utf-8', timeout=40, env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
