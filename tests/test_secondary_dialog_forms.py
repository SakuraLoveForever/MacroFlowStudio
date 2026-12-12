"""Secondary form and point-picking contracts without creating Qt widgets."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt.action_editor import ActionDialog


class SecondaryDialogFormTests(unittest.TestCase):
    def dialog(self, hwnd=None):
        host = SimpleNamespace(context=SimpleNamespace(bound_hwnd=hwnd))
        return SimpleNamespace(parentWidget=lambda: host, banner=Mock(), widgets={
            'x': Mock(), 'y': Mock(), 'pos_mode': Mock(), 'coordinate_space': Mock(),
        })

    def test_desktop_point_does_not_require_a_bound_target(self):
        dialog = self.dialog()
        with patch('macroflow.ui.qt.action_editor.pick_point', return_value=[-320, 440]) as pick, \
                patch('macroflow.input.wininput.screen_to_client') as convert:
            ActionDialog._pick_click_position(dialog)
        pick.assert_called_once()
        convert.assert_not_called()
        dialog.widgets['x'].setValue.assert_called_once_with(-320)
        dialog.widgets['y'].setValue.assert_called_once_with(440)
        dialog.widgets['coordinate_space'].findData.assert_called_once_with('screen')

    def test_bound_point_uses_client_coordinates(self):
        dialog = self.dialog(77)
        with patch('macroflow.ui.qt.action_editor.pick_point', return_value=[450, 350]), \
                patch('macroflow.input.wininput.screen_to_client', return_value=(50, 60)) as convert:
            ActionDialog._pick_click_position(dialog)
        convert.assert_called_once_with(77, 450, 350)
        dialog.widgets['x'].setValue.assert_called_once_with(50)
        dialog.widgets['y'].setValue.assert_called_once_with(60)
        dialog.widgets['coordinate_space'].findData.assert_called_once_with('client')

    def test_cancelled_pick_preserves_existing_values(self):
        dialog = self.dialog()
        with patch('macroflow.ui.qt.action_editor.pick_point', return_value=None):
            ActionDialog._pick_click_position(dialog)
        for widget in dialog.widgets.values():
            widget.setValue.assert_not_called()
            widget.setCurrentIndex.assert_not_called()

    def test_point_outside_bound_client_still_records_desktop_coordinates(self):
        dialog = self.dialog(77)
        with patch('macroflow.ui.qt.action_editor.pick_point', return_value=[-320, 440]), \
                patch('macroflow.input.wininput.screen_to_client', side_effect=ValueError('outside')):
            ActionDialog._pick_click_position(dialog)
        dialog.widgets['x'].setValue.assert_called_once_with(-320)
        dialog.widgets['y'].setValue.assert_called_once_with(440)
        dialog.widgets['coordinate_space'].findData.assert_called_once_with('screen')

    def test_section_fields_use_their_own_form_without_forced_label_width(self):
        form, section, widget = Mock(), Mock(), Mock()
        dialog = SimpleNamespace(_section_form=section, _label_width=160)
        with patch('macroflow.ui.qt.action_editor.QLabel') as label:
            ActionDialog._add_form_field(dialog, form, '检测间隔', widget, 'int', '检测间隔')
        form.addRow.assert_called_once_with(label.return_value, widget)
        label.return_value.setFixedWidth.assert_not_called()
        widget.setMaximumWidth.assert_not_called()
        section.addRow.assert_not_called()
