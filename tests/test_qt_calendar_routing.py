"""Calendar event routing without applications, windows or simulated input."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QSpinBox, QWidget

from macroflow.ui.qt import theme


class Widget:
    def __init__(self, parent=None):
        self.parent = parent

    def parentWidget(self):
        return self.parent


class Calendar(Widget):
    pass


class CalendarRoutingTests(unittest.TestCase):
    def test_calendar_wheel_cannot_change_month_or_year(self):
        calendar = Calendar(Widget())
        grid = Widget(calendar)
        viewport = Widget(grid)
        year_editor = Widget(Widget(calendar))
        with patch.object(theme, 'QWidget', Widget), patch.object(theme, 'QCalendarWidget', Calendar), \
                patch.object(theme, 'isolate_nested_wheel') as route:
            for target in (calendar, grid, viewport, year_editor):
                with self.subTest(target=target):
                    event = Mock()
                    event.type.return_value = QEvent.Wheel
                    self.assertTrue(theme._ComboWheelGuard.eventFilter(SimpleNamespace(), target, event))
                    event.accept.assert_called_once()
                    event.ignore.assert_not_called()
            route.assert_not_called()

    def test_native_year_editor_keeps_its_geometry_and_spin_behavior(self):
        year = Mock(spec=QSpinBox)
        year.parentWidget.return_value = Calendar()
        event = Mock()
        event.type.return_value = QEvent.Polish
        with patch.object(theme, 'QCalendarWidget', Calendar), \
                patch.object(theme, 'QWidget', (Widget, QWidget)):
            self.assertFalse(theme._ComboWheelGuard.eventFilter(SimpleNamespace(), year, event))
        year.setFixedWidth.assert_not_called()
        year.setAlignment.assert_not_called()
        year.setButtonSymbols.assert_not_called()

    def test_ordinary_numeric_fields_still_block_accidental_wheel_changes(self):
        spin = Mock(spec=QSpinBox)
        spin.parentWidget.return_value = None
        event = Mock()
        event.type.return_value = QEvent.Wheel
        self.assertTrue(theme._ComboWheelGuard.eventFilter(SimpleNamespace(), spin, event))
        event.ignore.assert_called_once()

    def test_calendar_exception_does_not_change_other_nested_scrolling(self):
        outside = Widget(Widget())
        event = Mock()
        event.type.return_value = QEvent.Wheel
        with patch.object(theme, 'QWidget', Widget), patch.object(theme, 'QCalendarWidget', Calendar), \
                patch.object(theme, 'isolate_nested_wheel', return_value=True) as route:
            self.assertTrue(theme._ComboWheelGuard.eventFilter(SimpleNamespace(), outside, event))
            route.assert_called_once_with(outside, event)

    def test_non_widget_events_are_not_treated_as_calendar_controls(self):
        self.assertFalse(theme._inside_calendar(SimpleNamespace()))
