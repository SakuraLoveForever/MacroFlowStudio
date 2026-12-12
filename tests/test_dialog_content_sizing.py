"""Sizing and field preservation without applications, windows or screenshots."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QMargins, QSize, Qt

from macroflow.ui.qt.action_editor import ActionDialog, FIELDS
from macroflow.ui.qt.widgets.dialog import fit_dialog


class DialogContentSizingTests(unittest.TestCase):
    def setUp(self):
        preparation = patch('macroflow.ui.qt.widgets.dialog.prepare_dialog')
        preparation.start()
        self.addCleanup(preparation.stop)

    def dialog(self, hint, minimum=(160, 80), screen=(1920, 1080)):
        dialog = Mock()
        dialog.findChild.return_value = None
        dialog.findChildren.return_value = []
        dialog.windowFlags.return_value = Qt.Dialog
        layout = dialog.layout.return_value
        layout.count.return_value = 1
        layout.sizeHint.return_value = QSize(*hint)
        layout.minimumSize.return_value = QSize(*minimum)
        layout.contentsMargins.return_value = QMargins(16, 16, 16, 16)
        layout.hasHeightForWidth.return_value = False
        dialog.screen.return_value.availableGeometry.return_value.size.return_value = QSize(*screen)
        return dialog

    def scroll(self, content):
        scroll = Mock()
        scroll.sizeHint.return_value = QSize(256, 192)
        scroll.frameWidth.return_value = 0
        scroll.widget.return_value.sizeHint.return_value = QSize(*content)
        scroll.widget.return_value.minimumSizeHint.return_value = QSize(100, 50)
        scroll.widget.return_value.minimumSize.return_value = QSize(0, 0)
        scroll.widget.return_value.hasHeightForWidth.return_value = False
        scroll.style.return_value.pixelMetric.return_value = 14
        return scroll

    def test_short_form_fits_content_without_generic_dialog_whitespace(self):
        dialog = self.dialog((280, 280))
        fit_dialog(dialog, self.scroll((340, 220)))
        dialog.resize.assert_called_once_with(QSize(372, 308))

    def test_long_form_reserves_scrollbar_width_and_caps_height(self):
        dialog = self.dialog((280, 280))
        fit_dialog(dialog, self.scroll((560, 1200)))
        dialog.resize.assert_called_once_with(QSize(606, 720))

    def test_wide_content_uses_the_compact_window_limit(self):
        dialog = self.dialog((280, 280))
        scroll = self.scroll((720, 1200))
        scroll.widget.return_value.minimumSize.return_value = QSize(960, 0)
        fit_dialog(dialog, scroll)
        dialog.resize.assert_called_once_with(QSize(680, 720))

    def test_wide_columns_still_respect_the_available_screen(self):
        dialog = self.dialog((280, 280), screen=(800, 600))
        scroll = self.scroll((720, 1200))
        scroll.widget.return_value.minimumSize.return_value = QSize(960, 0)
        fit_dialog(dialog, scroll)
        dialog.resize.assert_called_once_with(QSize(680, 520))

    def test_flexible_content_does_not_force_an_oversized_window(self):
        dialog = self.dialog((280, 280))
        fit_dialog(dialog, self.scroll((1600, 1200)))
        dialog.resize.assert_called_once_with(QSize(680, 720))

    def test_height_is_measured_at_the_final_compact_width(self):
        dialog = self.dialog((280, 280))
        scroll = self.scroll((800, 100))
        scroll.widget.return_value.hasHeightForWidth.return_value = True
        scroll.widget.return_value.heightForWidth.side_effect = lambda width: 800 if width < 700 else 100
        fit_dialog(dialog, scroll)
        self.assertTrue(all(call.args[0] <= 648
                            for call in scroll.widget.return_value.heightForWidth.call_args_list))
        dialog.resize.assert_called_once_with(QSize(680, 720))

    def test_small_screen_caps_both_dimensions(self):
        dialog = self.dialog((280, 280), screen=(800, 600))
        fit_dialog(dialog, self.scroll((1600, 1200)))
        dialog.resize.assert_called_once_with(QSize(680, 520))

    def test_non_scrolling_form_keeps_its_natural_height_and_minimum_width(self):
        dialog = self.dialog((280, 260), minimum=(350, 180))
        fit_dialog(dialog)
        dialog.resize.assert_called_once_with(QSize(350, 260))

    def test_fit_dialog_keeps_initial_focus_on_dialog_for_keyboard_navigation(self):
        dialog = self.dialog((280, 260))
        fit_dialog(dialog)
        dialog.setFocusPolicy.assert_called_once_with(Qt.StrongFocus)
        dialog.setFocus.assert_called_once_with(Qt.OtherFocusReason)

    def test_wrapped_body_and_footer_use_the_actual_available_width(self):
        dialog = self.dialog((280, 280), screen=(600, 800))
        scroll = self.scroll((900, 220))
        scroll.widget.return_value.hasHeightForWidth.return_value = True
        scroll.widget.return_value.heightForWidth.return_value = 400
        dialog.layout.return_value.hasHeightForWidth.return_value = True
        dialog.layout.return_value.totalHeightForWidth.return_value = 320
        fit_dialog(dialog, scroll)
        scroll.widget.return_value.heightForWidth.assert_called_once_with(520)
        dialog.resize.assert_called_once_with(QSize(552, 528))

    def test_grouping_keeps_every_schema_field_and_coordinate_values(self):
        for kind, fields in FIELDS.items():
            with self.subTest(kind=kind), \
                    patch('macroflow.ui.qt.action_editor.QWidget'), \
                    patch('macroflow.ui.qt.action_editor.QHBoxLayout'), \
                    patch('macroflow.ui.qt.action_editor.QVBoxLayout'), \
                    patch('macroflow.ui.qt.action_editor.standard_button'), \
                    patch('macroflow.ui.qt.action_editor.QLabel'), \
                    patch('macroflow.ui.qt.action_editor.numeric_field', side_effect=lambda w: w):
                added = []
                dialog = SimpleNamespace(kind=kind, widgets={}, _pick_click_position=Mock())

                def add_field(form, field, *, add_row=True):
                    added.append(field[0])
                    dialog.widgets[field[0]] = Mock(value=Mock(return_value=-321))

                dialog._add_field = add_field
                form = Mock()
                ActionDialog._add_fields(dialog, form)
                self.assertEqual(added, [field[0] for field in fields])
                pairs = sum(field[0] in {'x', 'dx'} for field in fields)
                self.assertEqual(form.addRow.call_count, pairs)
                if kind == 'click':
                    dialog.action = {'type': kind, 'action_id': 'preserved'}
                    dialog.failure_check = None
                    dialog.findChildren = Mock(return_value=[])
                    dialog.delay_spin = Mock(value=Mock(return_value=30))
                    for key, value in [('button', 'left'), ('pos_mode', 'fixed'),
                                       ('coordinate_space', 'client')]:
                        dialog.widgets[key].currentData.return_value = value
                    result = ActionDialog._collect(dialog)
                    self.assertEqual((result['x'], result['y']), (-321, -321))
                    self.assertEqual(result['coordinate_space'], 'client')
                    self.assertEqual(result['delay_ms'], 30)
                    self.assertEqual(result['action_id'], 'preserved')
