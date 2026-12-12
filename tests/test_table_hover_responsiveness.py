"""Pointer invalidation contracts without constructing a Qt widget."""
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPointF, QRect
from PySide6.QtWidgets import QTableView

from macroflow.ui.qt.widgets.table import SelectionTableView


def fake_view(*, width=880, height=240, tops=None, heights=None):
    view = Mock(spec=SelectionTableView)
    view._hover_row = -1
    view.viewport.return_value.width.return_value = width
    view.viewport.return_value.rect.return_value = QRect(0, 0, width, height)
    view.rowViewportPosition.side_effect = lambda row: (tops or {}).get(row, row * 30)
    view.rowHeight.side_effect = lambda row: (heights or {}).get(row, 30)
    if hasattr(SelectionTableView, '_set_hover_row'):
        view._set_hover_row = MethodType(SelectionTableView._set_hover_row, view)
    return view


def move(view, row):
    event = SimpleNamespace(position=lambda: QPointF(50, 15))
    view.indexAt.return_value.row.return_value = row
    SelectionTableView.mouseMoveEvent(view, event)


class TableHoverResponsivenessTests(unittest.TestCase):
    def test_cross_row_updates_only_old_and_new_rows_before_native_dispatch(self):
        view = fake_view()
        view._hover_row = 1
        with patch.object(QTableView, 'mouseMoveEvent') as native:
            native.side_effect = lambda event: self.assertEqual(view._hover_row, 4)
            move(view, 4)
        self.assertEqual([c.args for c in view.viewport().update.call_args_list],
                         [(QRect(0, 30, 880, 30),), (QRect(0, 120, 880, 30),)])
        native.assert_called_once()

    def test_same_row_motion_does_not_request_project_repaint(self):
        view = fake_view()
        view._hover_row = 2
        with patch.object(QTableView, 'mouseMoveEvent') as native:
            for _ in range(100):
                move(view, 2)
        view.viewport().update.assert_not_called()
        self.assertEqual(native.call_count, 100)

    def test_enter_blank_and_leave_clear_highlight_without_full_repaint(self):
        view = fake_view()
        with patch.object(QTableView, 'mouseMoveEvent'), patch.object(QTableView, 'leaveEvent') as native:
            move(view, 2)
            move(view, -1)
            move(view, 3)
            SelectionTableView.leaveEvent(view, object())
            SelectionTableView.leaveEvent(view, object())
        self.assertEqual(view._hover_row, -1)
        self.assertEqual([c.args for c in view.viewport().update.call_args_list],
                         [(QRect(0, 60, 880, 30),), (QRect(0, 60, 880, 30),),
                          (QRect(0, 90, 880, 30),), (QRect(0, 90, 880, 30),)])
        self.assertEqual(native.call_count, 2)

    def test_live_row_geometry_clips_scrolled_variable_height_rows(self):
        view = fake_view(width=640, height=80, tops={0: -12, 1: 18}, heights={0: 30, 1: 90})
        view._hover_row = 0
        with patch.object(QTableView, 'mouseMoveEvent'):
            move(view, 1)
        self.assertEqual([c.args for c in view.viewport().update.call_args_list],
                         [(QRect(0, 0, 640, 18),), (QRect(0, 18, 640, 62),)])
        # Full viewport width, independent of hidden columns or horizontal offset.
        view.visualRect.assert_not_called()

    def test_hidden_and_offscreen_rows_do_not_request_empty_updates(self):
        view = fake_view(height=90, tops={1: -60, 2: 20, 3: 120}, heights={2: 0})
        view._hover_row = 1
        with patch.object(QTableView, 'mouseMoveEvent'):
            move(view, 2)
            move(view, 3)
            move(view, -1)
        view.viewport().update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
