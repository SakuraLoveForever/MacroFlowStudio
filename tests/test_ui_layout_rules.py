"""Exercise layout calculations without creating widgets or applications."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QMargins, QRect, QSize

from macroflow.ui.qt.widgets.flow import FlowLayout
from macroflow.ui.qt.widgets.common import PageHeader


class UiLayoutRulesTests(unittest.TestCase):
    def item(self, width, height=32, minimum=40, wrapped_height=None):
        item = Mock()
        item.isEmpty.return_value = False
        item.sizeHint.return_value = QSize(width, height)
        item.minimumSize.return_value = QSize(minimum, height)
        item.hasHeightForWidth.return_value = wrapped_height is not None
        item.heightForWidth.return_value = wrapped_height
        return item

    def arrange(self, items, width, measure=False):
        layout = SimpleNamespace(_items=items, contentsMargins=lambda: QMargins(0, 0, 0, 0),
                                 spacing=lambda: 6)
        return FlowLayout._arrange(layout, QRect(0, 0, width, 0), measure)

    def test_wide_wrapping_field_uses_full_row_and_keeps_next_control_below(self):
        text, button = self.item(900, wrapped_height=72), self.item(80)
        self.assertEqual(self.arrange([text, button], 240), 110)
        self.assertEqual(text.setGeometry.call_args.args[0], QRect(0, 0, 240, 72))
        self.assertEqual(button.setGeometry.call_args.args[0], QRect(0, 78, 80, 32))

    def test_measurement_matches_geometry_and_ignores_hidden_controls(self):
        items = [self.item(110), self.item(80), self.item(90)]
        items[1].isEmpty.return_value = True
        height = self.arrange(items, 180, measure=True)
        for item in items:
            item.setGeometry.assert_not_called()
        self.assertEqual(height, self.arrange(items, 180))
        self.assertEqual(height, 70)
        items[1].setGeometry.assert_not_called()

    def test_fixed_minimums_are_respected_instead_of_truncating_controls(self):
        button = self.item(160, minimum=160)
        self.arrange([button], 140)
        self.assertEqual(button.setGeometry.call_args.args[0].width(), 160)

    def test_checkbox_and_numeric_group_share_the_same_vertical_center(self):
        check, number = self.item(120, height=18), self.item(150, height=32)
        self.assertEqual(self.arrange([check, number], 300), 32)
        self.assertEqual(check.setGeometry.call_args.args[0], QRect(0, 7, 120, 18))
        self.assertEqual(number.setGeometry.call_args.args[0], QRect(126, 0, 150, 32))

    def test_each_wrapped_row_centers_against_its_own_tallest_item(self):
        items = [self.item(100, height=h) for h in (18, 32, 20, 40)]
        self.assertEqual(self.arrange(items, 220, measure=True), 78)
        self.assertEqual(self.arrange(items, 220), 78)
        self.assertEqual([item.setGeometry.call_args.args[0].y() for item in items],
                         [7, 0, 48, 38])

    def test_empty_subtitle_releases_space_and_reappears_with_status(self):
        header = SimpleNamespace(subtitle_label=Mock())
        PageHeader.set_subtitle(header, '')
        header.subtitle_label.setVisible.assert_called_with(False)
        PageHeader.set_subtitle(header, '已保存')
        header.subtitle_label.setVisible.assert_called_with(True)
        header.subtitle_label.setText.assert_called_with('已保存')
