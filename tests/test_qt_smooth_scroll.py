"""Mouse-wheel interpolation without constructing application windows."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QAbstractAnimation, QEvent, QPoint, Qt

from macroflow.ui.qt import controls


class Animation:
    def __init__(self, bar, *_args):
        self.bar = bar
        self.running = False
        self.target = None
        self.start_value = self.target

    def state(self): return QAbstractAnimation.Running if self.running else QAbstractAnimation.Stopped
    def endValue(self): return self.target
    def stop(self): self.running = False
    def setDuration(self, value): self.duration = value
    def setEasingCurve(self, value): self.easing = value
    def setStartValue(self, value): self.start_value = value
    def setEndValue(self, value): self.target = value
    def start(self): self.running = True


class Bar:
    def __init__(self, value=100):
        self.position = value
        self.sliderPressed = Mock()
        self.actionTriggered = Mock()
        self.rangeChanged = Mock()
    def value(self): return self.position
    def minimum(self): return 0
    def maximum(self): return 1000
    def singleStep(self): return 20
    def pageStep(self): return 200


class Area:
    ScrollPerPixel = 1
    def __init__(self, parent=None):
        self.bar = Bar()
        self.parent = parent
        self.surface = SimpleNamespace(parentWidget=lambda: self)
    def verticalScrollBar(self): return self.bar
    def horizontalScrollBar(self): return self.bar
    def viewport(self): return self.surface
    def parentWidget(self): return self.parent
    def property(self, name): return getattr(self, name, None)


class SmoothWheelTests(unittest.TestCase):
    def setUp(self):
        self.area = Area()
        self.app = SimpleNamespace(property=lambda _: False, wheelScrollLines=lambda: 3)
        self.enterContext(patch.object(controls.QApplication, 'instance', return_value=self.app))
        self.enterContext(patch.object(controls.QApplication, 'wheelScrollLines', return_value=3))
        self.enterContext(patch.object(controls, 'QPropertyAnimation', Animation, create=True))
        self.enterContext(patch.object(controls, 'QScrollArea', Area))

    def event(self, amount=-120, pixels=QPoint(), modifiers=Qt.NoModifier):
        return SimpleNamespace(angleDelta=lambda: QPoint(0, amount), pixelDelta=lambda: pixels,
                               modifiers=lambda: modifiers, accept=Mock())

    def test_mouse_notches_accumulate_then_reverse_from_current_position(self):
        self.assertTrue(controls.smooth_wheel(self.area, self.event()))
        animation = self.area.bar._wheel_animation
        self.assertEqual(animation.endValue(), 160)
        self.area.bar.position = 125
        self.assertTrue(controls.smooth_wheel(self.area, self.event()))
        self.assertEqual(animation.endValue(), 220)
        self.assertTrue(controls.smooth_wheel(self.area, self.event(120)))
        self.assertEqual(animation.endValue(), 65)

    def test_touchpad_modifiers_and_reduced_motion_use_native_scrolling(self):
        for event in (self.event(pixels=QPoint(0, -9)), self.event(-30),
                      self.event(modifiers=Qt.ControlModifier)):
            self.assertFalse(controls.smooth_wheel(self.area, event))
        self.app.property = lambda _: True
        self.assertFalse(controls.smooth_wheel(self.area, self.event()))
        self.assertFalse(hasattr(self.area.bar, '_wheel_animation'))

    def test_drag_keyboard_and_range_changes_stop_pending_scroll(self):
        controls.smooth_wheel(self.area, self.event())
        animation = self.area.bar._wheel_animation
        for signal in (self.area.bar.sliderPressed, self.area.bar.actionTriggered,
                       self.area.bar.rangeChanged):
            animation.running = True
            signal.connect.call_args.args[0]()
            self.assertEqual(animation.state(), QAbstractAnimation.Stopped)

    def test_targets_stay_within_scroll_range(self):
        self.area.bar.position = 990
        controls.smooth_wheel(self.area, self.event())
        self.assertEqual(self.area.bar._wheel_animation.endValue(), 1000)

    def test_touchpad_input_stops_a_pending_mouse_animation(self):
        controls.smooth_wheel(self.area, self.event())
        animation = self.area.bar._wheel_animation
        self.assertFalse(controls.smooth_wheel(self.area, self.event(pixels=QPoint(0, -7))))
        self.assertEqual(animation.state(), QAbstractAnimation.Stopped)

    def test_view_uses_one_native_bar_animation(self):
        self.assertTrue(controls.smooth_wheel(self.area, self.event()))
        animation = self.area.bar._wheel_animation
        self.assertEqual(animation.endValue(), 160)
        self.assertEqual(animation.duration, 160)
        self.assertEqual(animation.easing, controls.QEasingCurve.OutCubic)
        self.assertTrue(controls.smooth_wheel(self.area, self.event()))
        self.assertIs(self.area.bar._wheel_animation, animation)

    def test_explicit_no_smooth_property_stays_native_and_stops_pending_animation(self):
        self.assertTrue(controls.smooth_wheel(self.area, self.event()))
        animation = self.area.bar._wheel_animation
        self.area.studio_smooth_scroll = False
        self.assertFalse(controls.smooth_wheel(self.area, self.event()))
        self.assertEqual(animation.state(), QAbstractAnimation.Stopped)

    def route(self, event, area=None):
        area = area or self.area
        with patch.object(controls, 'QWidget', SimpleNamespace), \
                patch.object(controls, 'QAbstractItemView', Area), \
                patch.object(controls, 'QAbstractScrollArea', Area):
            return controls.isolate_nested_wheel(area.viewport(), event)

    def test_top_level_native_input_is_left_to_the_original_viewport(self):
        events = (self.event(pixels=QPoint(0, -9)), self.event(-30),
                  self.event(modifiers=Qt.ControlModifier))
        for event in events:
            with self.subTest(event=event), patch.object(controls.QApplication, 'sendEvent') as send:
                self.assertFalse(self.route(event))
                send.assert_not_called()
        self.app.property = lambda _: True
        with patch.object(controls.QApplication, 'sendEvent') as send:
            self.assertFalse(self.route(self.event()))
            send.assert_not_called()

    def test_nested_native_input_reaches_the_inner_bar_once(self):
        outer = Area()
        inner = Area(outer.viewport())
        event = self.event(pixels=QPoint(0, -9))
        with patch.object(controls.QApplication, 'sendEvent') as send:
            self.assertTrue(self.route(event, inner))
        send.assert_called_once_with(inner.bar, event)
        event.accept.assert_called_once_with()

    def test_immediate_reversal_at_top_cancels_pending_down_motion(self):
        self.area.bar.position = 0
        self.assertTrue(self.route(self.event()))
        animation = self.area.bar._wheel_animation
        self.assertEqual(animation.endValue(), 60)
        self.route(self.event(120))
        self.assertEqual(animation.state(), QAbstractAnimation.Stopped)

    def test_system_zero_wheel_distance_keeps_successive_events_native(self):
        with patch.object(controls.QApplication, 'wheelScrollLines', return_value=0):
            self.assertFalse(self.route(self.event()))
            self.assertFalse(self.route(self.event()))

    def test_native_views_gain_pixel_scrolling_but_log_mode_is_preserved(self):
        from macroflow.ui.qt import theme
        for smooth in (None, False):
            area = Area()
            area.studio_smooth_scroll = smooth
            area.setVerticalScrollMode = Mock()
            area.setHorizontalScrollMode = Mock()
            with patch.object(theme, 'QAbstractItemView', Area), patch.object(theme, 'apply_role_font'):
                theme._ComboWheelGuard.eventFilter(None, area, QEvent(QEvent.Polish))
            self.assertEqual(area.setVerticalScrollMode.call_count, 0 if smooth is False else 1)
            self.assertEqual(area.setHorizontalScrollMode.call_count, 0 if smooth is False else 1)

    def test_nested_edge_hands_smooth_motion_to_the_outer_page(self):
        outer = Area()
        inner = Area(outer.viewport())
        inner.bar.position = 1000
        event = self.event()
        event.accept = Mock()
        with patch.object(controls, 'QWidget', SimpleNamespace), \
                patch.object(controls, 'QAbstractItemView', Area), \
                patch.object(controls, 'QAbstractScrollArea', Area):
            self.assertTrue(controls.isolate_nested_wheel(inner.viewport(), event))
        self.assertEqual(outer.bar._wheel_animation.endValue(), 160)
        self.assertFalse(hasattr(inner.bar, '_wheel_animation'))
        event.accept.assert_called_once_with()
