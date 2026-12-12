"""Image editor field ownership and branches, without constructing Qt widgets."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.qt import action_editor as editor


class ImageActionLayoutTests(unittest.TestCase):
    def test_detection_builder_is_the_single_schema_layout_path(self):
        self.assertTrue(hasattr(editor.ActionDialog, '_add_detection_fields'))
        self.assertFalse(hasattr(editor.ActionDialog, '_add_image_fields'))

    def test_collect_commits_numeric_text_and_preserves_all_schema_values(self):
        for kind in ('image_match', 'global_detect'):
            with self.subTest(kind=kind):
                widgets, expected = {}, {'type': kind, 'action_id': 'kept', 'other': 'kept'}
                for index, (key, _label, field_kind, *options) in enumerate(editor.FIELDS[kind]):
                    value = ([10, 20, 30, 40] if field_kind == 'region' else
                             [10, 20] if field_kind == 'point' else
                             True if field_kind == 'bool' else
                             options[0][-1][0] if field_kind == 'choice' else
                             0.92 if field_kind == 'float' else
                             3000000001 if field_kind == 'int_optional' else
                             index + 1 if field_kind == 'int' else f'value-{key}')
                    expected[key] = value
                    widget = Mock()
                    widget.value.return_value = round(value * 100) if field_kind == 'float' else value
                    widget.isChecked.return_value = value
                    widget.currentData.return_value = value
                    widgets[key] = widget
                # Saving must commit pending QLineEdit text before reading the
                # underlying native spin, even if editingFinished did not fire.
                compact = Mock()
                compact.commit.side_effect = lambda: setattr(
                    widgets['interval_ms'].value, 'return_value', 1234)
                expected['interval_ms'] = 1234
                expected['delay_ms'] = 7
                dialog = SimpleNamespace(kind=kind, widgets=widgets,
                    action={'type': kind, 'action_id': 'kept', 'other': 'kept'},
                    findChildren=Mock(return_value=[compact]), failure_check=None,
                    failure_editor=None, delay_spin=Mock(value=Mock(return_value=7)),
                    _validate_module_row=Mock())
                self.assertEqual(editor.ActionDialog._collect(dialog), expected)
                compact.commit.assert_called_once_with()

    def test_switching_branches_only_changes_visibility_not_saved_values(self):
        widgets = {key: Mock() for key in (
            'on_found', 'on_timeout', 'click_target', 'blocking_timeout_enabled',
            'found_jump_action_id', 'timeout_jump_action_id', 'click_point',
            'blocking_timeout_ms')}
        rows = {key: Mock() for key in (
            'found_jump_action_id', 'timeout_jump_action_id', 'click_point',
            'blocking_timeout_ms')}
        dialog = SimpleNamespace(widgets=widgets, _conditional_rows=rows)
        for active in (False, True, False):
            widgets['on_found'].currentData.return_value = 'jump' if active else 'continue'
            widgets['on_timeout'].currentData.return_value = 'jump' if active else 'stop'
            widgets['click_target'].currentData.return_value = 'custom' if active else 'match'
            widgets['blocking_timeout_enabled'].isChecked.return_value = active
            editor.ActionDialog._sync_image_options(dialog)
            for row in rows.values():
                row.setVisible.assert_called_with(active)
        for key in rows:
            widgets[key].setValue.assert_not_called()
            widgets[key].setCurrentIndex.assert_not_called()
            widgets[key].setText.assert_not_called()

    def test_detached_boolean_field_does_not_insert_into_old_form(self):
        dialog = SimpleNamespace(action={'module_ref': True}, widgets={},
                                 _add_form_field=Mock())
        with patch.object(editor, 'QCheckBox') as checkbox:
            editor.ActionDialog._add_field(dialog, None,
                ('module_ref', '使用模块引用', 'bool'), add_row=False)
        checkbox.return_value.setChecked.assert_called_once_with(True)
        self.assertIs(dialog.widgets['module_ref'], checkbox.return_value)
        dialog._add_form_field.assert_not_called()
