"""Real Qt construction contracts; guarded headless runs skip this class."""
import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QPushButton

from macroflow.ui.qt.module_editor import ModuleEditorDialog
from macroflow.ui.qt.pages import settings
from macroflow.ui.qt.theme import apply_theme


class RemNativeDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        instance = QApplication.instance()
        if instance is not None and not isinstance(instance, QApplication):
            raise unittest.SkipTest('requires a QtWidgets application, not a QtCore application')
        cls.app = instance or QApplication([])
        apply_theme(cls.app)

    def test_process_form_builds_and_disclosure_preserves_values(self):
        dialog = ModuleEditorDialog(None, {'name': '进程模块', 'category': 'workflow_global',
                                          'recognize': 'process', 'process_name': 'Game.exe',
                                          'after_action': 'continue'})
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.process_edit.value(), 'Game.exe')
        self.assertFalse(dialog.close_process_check.isChecked())
        self.assertFalse(dialog.advanced_section.content.isHidden())
        dialog.interval_spin.setValue(4000)
        self.assertEqual(dialog._draft()['interval_ms'], 4000)
        self.assertFalse(dialog.rows['process'][1].isHidden())
        self.assertTrue(dialog.rows['template'][1].isHidden())

    def test_recognition_only_module_keeps_threshold_available(self):
        dialog = ModuleEditorDialog(None, {'name': '识图', 'category': 'recognition'})
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.threshold_spin.isEnabled())
        self.assertTrue(dialog.trigger_settings.isHidden())
        self.assertTrue(dialog.success_section.isHidden())

    def test_dependent_fields_update_when_their_own_controls_change(self):
        dialog = ModuleEditorDialog(None, {'name': '关联设置', 'category': 'switch'})
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.hold_spin.isEnabled())
        dialog.hold_check.setChecked(True)
        self.assertTrue(dialog.hold_spin.isEnabled())
        dialog.after_action_combo.setCurrentIndex(dialog.after_action_combo.findData('second_match'))
        self.assertFalse(dialog.second_click_region_edit.isEnabled())
        dialog.second_target_combo.setCurrentIndex(dialog.second_target_combo.findData('custom_region'))
        self.assertTrue(dialog.second_click_region_edit.isEnabled())

    def test_target_window_settings_select_and_clear_binding(self):
        selected = {'title': '测试窗口的完整标题'}
        context = SimpleNamespace(bound_window=None, bound_title=selected['title'])
        context.bind_window = Mock(side_effect=lambda info: setattr(context, 'bound_window', info))
        page = SimpleNamespace(context=context, _check=lambda *_: QCheckBox(),
                               _locate_coordinate=Mock(), _read_coordinates=Mock())
        for method in ('_pick_window', '_bind', '_refresh_window_label'):
            setattr(page, method, partial(getattr(settings.SettingsPage, method), page))
        card = settings.SettingsPage._build_window_card(page)
        self.addCleanup(card.deleteLater)
        self.assertEqual(card.title_label.text(), '默认目标窗口')
        buttons = {button.text(): button for button in card.findChildren(QPushButton)}
        self.assertFalse(buttons['清除绑定'].isEnabled())
        with patch.object(settings, 'WindowPickerDialog') as picker:
            picker.return_value.exec.return_value = QDialog.Accepted
            picker.return_value.selected = selected
            buttons['选择窗口'].clicked.emit()
        picker.assert_called_once_with(page)
        self.assertEqual(page.bind_label.accessibleName(), selected['title'])
        self.assertTrue(buttons['清除绑定'].isEnabled())
        self.assertFalse(page.bind_label.wordWrap())
        buttons['清除绑定'].clicked.emit()
        self.assertEqual(context.bind_window.call_args_list, [call(selected), call(None)])
        self.assertEqual(page.bind_label.text(), '未绑定窗口')
        self.assertEqual(page.bind_label.toolTip(), '')
        self.assertFalse(buttons['清除绑定'].isEnabled())
