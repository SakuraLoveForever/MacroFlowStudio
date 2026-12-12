"""Hover scrolling contracts without creating applications or widgets."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QRect
from PySide6.QtWidgets import QComboBox

from macroflow.ui.qt.controls import ElidedComboDelegate, _HoverTextScroll


class HoverTextTests(unittest.TestCase):
    def test_full_line_reaches_both_ends_and_resets_on_content_or_width_change(self):
        scroll = _HoverTextScroll()
        scroll.fit('工业区·工业区01完整路线名称', 200, 80)
        offsets = []
        for _ in range(300):
            scroll.advance()
            offsets.append(scroll.offset)
        self.assertEqual(max(offsets), 120)
        self.assertEqual(offsets[-1], 0)
        scroll.fit('工业区·工业区01完整路线名称', 200, 100)
        self.assertEqual((scroll.maximum, scroll.offset, scroll.direction), (100, 0, 1))
        scroll.advance()
        scroll.fit('短', 10, 100)
        for _ in range(100):
            scroll.advance()
        self.assertEqual((scroll.maximum, scroll.offset), (0, 0))

    def test_hover_starts_only_for_long_text_and_leave_resets(self):
        combo = Mock(spec=QComboBox)
        combo.currentData.return_value = None
        combo.currentText.return_value = '工业区完整名称'
        combo.fontMetrics.return_value.horizontalAdvance.return_value = 200
        combo.style.return_value.subControlRect.return_value = QRect(0, 0, 84, 24)
        combo.isEnabled.return_value = True
        def init_option(option):
            option.currentIcon = Mock()
            option.currentIcon.isNull.return_value = True
            option.palette = Mock()
        combo.initStyleOption.side_effect = init_option
        delegate = SimpleNamespace(scroll=_HoverTextScroll(), hovered=False,
                                   timer=Mock(), parent=lambda: combo)
        delegate.timer.isActive.return_value = False
        delegate._reset = lambda: ElidedComboDelegate._reset(delegate)
        event = lambda kind: SimpleNamespace(type=lambda: kind)
        paint = lambda: ElidedComboDelegate.paint(
            delegate, Mock(), SimpleNamespace(widget=combo), Mock())
        with patch('macroflow.ui.qt.controls.QStyleOptionComboBox', side_effect=SimpleNamespace):
            paint()
            delegate.timer.start.assert_not_called()
            ElidedComboDelegate.eventFilter(delegate, combo, event(QEvent.Enter))
            paint()
            delegate.timer.start.assert_called_once_with()
            for _ in range(25):
                ElidedComboDelegate._advance(delegate)
            self.assertGreater(delegate.scroll.offset, 0)
            ElidedComboDelegate.eventFilter(delegate, combo, event(QEvent.Leave))
            self.assertEqual(delegate.scroll.offset, 0)
            self.assertFalse(delegate.hovered)
            for kind in (QEvent.Resize, QEvent.FontChange, QEvent.Hide, QEvent.Close):
                delegate.scroll.offset = 20
                delegate.timer.reset_mock()
                ElidedComboDelegate.eventFilter(delegate, combo, event(kind))
                self.assertEqual(delegate.scroll.offset, 0)
                delegate.timer.stop.assert_called_once_with()
            delegate.timer.reset_mock()
            combo.fontMetrics.return_value.horizontalAdvance.return_value = 40
            ElidedComboDelegate.eventFilter(delegate, combo, event(QEvent.Enter))
            paint()
            delegate.timer.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
