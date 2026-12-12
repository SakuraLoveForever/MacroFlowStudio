"""Native-control routing and sizing with fake widgets only."""
import inspect
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, Qt
from macroflow.ui.qt import controls
from macroflow.ui.qt.widgets import numeric


class Widget:
    def __init__(self, parent=None):
        self.parent = parent

    def parentWidget(self):
        return self.parent


class Area(Widget):
    def __init__(self, parent=None, value=50):
        super().__init__(parent)
        self.surface = Widget(self)
        self.bar = SimpleNamespace(value=lambda: value, minimum=lambda: 0, maximum=lambda: 100)

    def viewport(self):
        return self.surface

    def horizontalScrollBar(self):
        return self.bar

    def verticalScrollBar(self):
        return self.bar


class NestedWheelTests(unittest.TestCase):
    def route(self, inner_value, delta, *, outer_value=50, horizontal=False):
        outer = Area(value=outer_value)
        inner = Area(outer.surface, inner_value)
        event = Mock()
        event.pixelDelta.return_value = QPoint()
        event.angleDelta.return_value = QPoint(delta, 0) if horizontal else QPoint(0, delta)
        event.modifiers.return_value = Qt.NoModifier
        with ExitStack() as stack:
            stack.enter_context(patch.object(controls, 'QWidget', Widget))
            for name in ('QAbstractScrollArea', 'QAbstractItemView', 'QScrollArea', 'QPlainTextEdit', 'QTextEdit'):
                stack.enter_context(patch.object(controls, name, Area))
            send = stack.enter_context(patch.object(controls.QApplication, 'sendEvent'))
            handled = controls.isolate_nested_wheel(inner.surface, event)
        return outer, inner, event, send, handled

    def test_inner_scrolls_while_it_can_move(self):
        outer, inner, event, send, handled = self.route(50, -120)
        self.assertTrue(handled)
        send.assert_called_once_with(inner.bar, event)

    def test_bottom_edge_scrolls_outer_page(self):
        outer, inner, event, send, handled = self.route(100, -120)
        self.assertTrue(handled)
        send.assert_called_once_with(outer.bar, event)

    def test_top_edge_scrolls_outer_page(self):
        outer, inner, event, send, handled = self.route(0, 120)
        self.assertTrue(handled)
        send.assert_called_once_with(outer.bar, event)

    def test_horizontal_edge_scrolls_outer_horizontal_bar(self):
        outer, inner, event, send, handled = self.route(100, -120, horizontal=True)
        self.assertTrue(handled)
        send.assert_called_once_with(outer.bar, event)

    def test_unscrollable_ancestors_leave_event_unhandled(self):
        _outer, _inner, event, send, handled = self.route(100, -120, outer_value=100)
        self.assertFalse(handled)
        send.assert_not_called()
        event.accept.assert_not_called()


class NumericSizingTests(unittest.TestCase):
    def test_width_fits_short_repeat_coordinate_and_delay_ranges(self):
        for minimum, maximum, width in ((0, 100, 64), (1, 999999, 80),
                                        (-100000, 100000, 88), (0, 86400000, 104)):
            with self.subTest(minimum=minimum, maximum=maximum):
                field = Mock(spec=numeric.QSpinBox)
                field.minimum.return_value = minimum
                field.maximum.return_value = maximum
                field.minimumWidth.return_value = 0
                field.maximumWidth.return_value = 16777215
                field.prefix.return_value = field.suffix.return_value = ''
                field.textFromValue.side_effect = str
                field.fontMetrics.return_value.horizontalAdvance.side_effect = lambda value: len(value) * 8
                numeric.fit_numeric_input(field)
                field.setFixedWidth.assert_called_once_with(width)

    def test_form_fields_share_column_width_and_wrap_on_narrow_windows(self):
        source = inspect.getsource(numeric.FormLayout.__init__)
        self.assertIn('AllNonFixedFieldsGrow', source)
        self.assertIn('WrapLongRows', source)
        self.assertIn('setHorizontalSpacing(12)', source)
        self.assertIn('setVerticalSpacing(10)', source)

    def test_numeric_editor_right_alignment_is_explicit(self):
        for method in (numeric.numeric_field, numeric.IntegerSpinBox.__init__):
            self.assertIn('AlignRight | Qt.AlignVCenter', inspect.getsource(method))
