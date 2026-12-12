"""Exercise mini transitions with Qt interpolation and fake window geometry."""
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QAbstractAnimation, QRect, QVariantAnimation

from macroflow.ui.qt import execution_mini as mini


class ExecutionMiniTransitionTests(unittest.TestCase):
    def window(self):
        window = SimpleNamespace(
            context=SimpleNamespace(settings={'execution_mini_edge_hide': True}),
            _anchor=QRect(1632, 1004, 288, 76), _tab=QRect(1902, 1062, 18, 18),
            _collapsed=False, _clock_timer=Mock(), _collapse_timer=Mock(),
            _work_area=lambda: dict(left=0, top=0, width=1920, height=1080),
            _recording=False, _map_expanded=False, container=Mock(), badge=Mock(),
            step_label=Mock(), action_label=Mock(), winId=lambda: 1,
        )
        window._rect = QRect(window._anchor)
        window.geometry = lambda: QRect(window._rect)
        window.frames = []

        def set_geometry(*values):
            window._rect = QRect(*values)
            window.frames.append(QRect(window._rect))

        window.setGeometry = set_geometry
        window._transition = QVariantAnimation()
        window._transition.setDuration(180)
        for name in ('_place', '_animate_to', '_badge_rect', '_set_collapsed',
                     '_expanded_height', '_finish_transition', 'collapse', 'expand'):
            setattr(window, name, MethodType(getattr(mini.ExecutionMiniWindow, name), window))
        window._transition.valueChanged.connect(window._place)
        return window

    def test_animation_frames_do_not_rebuild_the_native_clip(self):
        window = self.window()
        window._transition.setStartValue(window._anchor)
        window._transition.setEndValue(QRect(*window._badge_rect()))
        with patch.object(mini, 'set_rounded_window') as rounded:
            window._transition.start()
            for elapsed in range(15, 180, 15):
                window._transition.setCurrentTime(elapsed)
            self.assertEqual(window._transition.state(), QAbstractAnimation.Running)
            self.assertGreater(len(window.frames), 8)
            rounded.assert_not_called()
            window._transition.stop()
            window._place(window._anchor)
            rounded.assert_called_once_with(1, 1)

    def test_collapse_animation_finishes_at_the_visible_badge(self):
        window = self.window()
        window._animate_to = Mock()
        window.collapse()
        window._animate_to.assert_called_once_with(QRect(1888, 1048, 32, 32))

    def test_reversing_a_completed_transition_does_not_jump_during_configuration(self):
        window = self.window()
        animation = window._transition
        animation.setStartValue(window._anchor)
        animation.setEndValue(QRect(*window._badge_rect()))
        with patch.object(mini, 'set_rounded_window'):
            animation.start()
            animation.setCurrentTime(animation.duration())
            self.assertEqual(window.geometry(), QRect(1888, 1048, 32, 32))
            window.frames.clear()
            animation.start = Mock()
            with patch.object(mini.wininput.user32, 'SetWindowRgn', return_value=1) as clear:
                window._animate_to(window._anchor)
            self.assertEqual(window.frames, [])
            self.assertEqual(animation.startValue(), QRect(1888, 1048, 32, 32))
            self.assertEqual(animation.endValue(), window._anchor)
            animation.start.assert_called_once()
            clear.assert_called_once_with(1, None, False)

    def test_interrupted_transition_restarts_from_its_current_geometry(self):
        window = self.window()
        animation = window._transition
        with patch.object(mini, 'set_rounded_window'), \
                patch.object(mini.wininput.user32, 'SetWindowRgn', return_value=1):
            window._animate_to(QRect(*window._badge_rect()))
            animation.setCurrentTime(75)
            current = window.geometry()
            self.assertNotEqual(current, window._anchor)
            window.frames.clear()
            animation.start = Mock()
            window._animate_to(window._anchor)
            self.assertEqual(window.frames, [])
            self.assertEqual(animation.startValue(), current)
            self.assertEqual(animation.endValue(), window._anchor)

    def test_recording_density_changes_resize_the_expanded_panel_at_reflow(self):
        window = self.window()
        window.isVisible = lambda: True
        window._edge_tab = lambda x, y: None
        window._corner_rect = lambda: QRect(1632, 1080 - window._expanded_height(),
                                           mini.WIDTH, window._expanded_height())
        with patch.object(mini, 'set_rounded_window'):
            for recording, height in ((True, 92), (False, 76)):
                window._recording = recording
                mini.ExecutionMiniWindow._reflow_for_display(window)
                window.container.setGeometry.assert_called_with(0, 0, 288, height)
                self.assertEqual(window.geometry(), QRect(1632, 1080 - height, 288, height))


if __name__ == '__main__':
    unittest.main()
