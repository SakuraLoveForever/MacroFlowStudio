"""Headless edge geometry and animation/lifecycle checks; never create a Tk root."""
import unittest
from unittest.mock import Mock, patch

from macroflow.ui import edge_hide
from macroflow.input import wininput


class EdgeHideTests(unittest.TestCase):
    def test_all_edges_and_corners_leave_a_small_reachable_tab(self):
        area = dict(left=-1000, top=-200, width=1000, height=800)
        cases = [
            ((-995, 100, 420, 152), (-1000, 160, 8, 32)),
            ((-425, 100, 420, 152), (-8, 160, 8, 32)),
            ((-700, -195, 420, 152), (-506, -200, 32, 8)),
            ((-700, 443, 420, 152), (-506, 592, 32, 8)),
            ((-1000, -200, 420, 152), (-1000, -200, 18, 18)),
            ((-420, -200, 420, 152), (-18, -200, 18, 18)),
            ((-1000, 448, 420, 152), (-1000, 582, 18, 18)),
            ((-420, 448, 420, 152), (-18, 582, 18, 18)),
        ]
        for rect, expected in cases:
            with self.subTest(rect=rect):
                self.assertEqual(edge_hide.hidden_rect(rect, area), expected)
        self.assertIsNone(edge_hide.hidden_rect((-700, 100, 420, 152), area))

    def make_controller(self):
        self.now = 0.0
        self.pointer = (500, 400)
        self.moves = []
        self.label_patch = patch.object(edge_hide.tk, 'Label')
        self.label_patch.start()
        self.addCleanup(self.label_patch.stop)
        self.time_patch = patch.object(edge_hide.time, 'perf_counter', side_effect=lambda: self.now)
        self.time_patch.start()
        self.addCleanup(self.time_patch.stop)
        self.cursor_patch = patch.object(edge_hide, 'get_cursor_pos', side_effect=lambda: self.pointer)
        self.cursor_patch.start()
        self.addCleanup(self.cursor_patch.stop)
        self.move_patch = patch.object(edge_hide, 'move_window_no_activate',
                                       side_effect=lambda hwnd, x, y, size=None: self.moves.append((x, y, *size)))
        self.move_patch.start()
        self.addCleanup(self.move_patch.stop)
        self.window = Mock()
        rounded = patch.object(edge_hide, 'set_rounded_window')
        rounded.start()
        self.addCleanup(rounded.stop)
        self.window.winfo_exists.return_value = True
        controller = edge_hide.EdgeHide(self.window, Mock())
        controller.set_anchor((0, 0, 420, 152), dict(left=0, top=0, width=1000, height=800))
        return controller

    def tick(self, controller, now):
        self.now = now
        controller._tick()

    def test_shrink_hover_reverse_restore_and_drag_without_saving_tab_position(self):
        controller = self.make_controller()
        self.tick(controller, .8)
        self.tick(controller, .91)
        intermediate = self.moves[-1]
        self.assertTrue(18 < intermediate[2] < 420)
        self.pointer = (5, 5)
        self.tick(controller, .95)
        self.tick(controller, 1.3)
        self.assertEqual(self.moves[-1], (0, 0, 420, 152))
        self.pointer = (500, 400)
        self.tick(controller, 1.4)
        self.tick(controller, 2.2)
        self.tick(controller, 2.5)
        self.assertEqual(self.moves[-1], (0, 0, 18, 18))
        self.pointer = (25, 5)  # Near the tab, not just inside it.
        self.tick(controller, 2.6)
        self.tick(controller, 2.9)
        self.assertEqual(self.moves[-1], (0, 0, 420, 152))
        controller.begin_drag()
        controller.set_anchor((300, 300, 420, 152), dict(left=0, top=0, width=1000, height=800))
        self.tick(controller, 4)
        controller.end_drag()
        self.tick(controller, 5)
        self.assertEqual(self.moves[-1], (300, 300, 420, 152))

    def test_close_cancels_timer_and_display_change_replaces_hidden_anchor(self):
        controller = self.make_controller()
        self.tick(controller, .8)
        self.tick(controller, 1.1)
        controller.set_anchor((-420, 448, 420, 152), dict(left=-1000, top=-200, width=1000, height=800))
        self.assertEqual(self.moves[-1], (-420, 448, 420, 152))
        controller.close()
        self.window.after_cancel.assert_called()
        count = len(self.moves)
        self.tick(controller, 3)
        self.assertEqual(len(self.moves), count)

    def test_hover_keeps_controls_open_and_refresh_does_not_expand_hidden_tab(self):
        controller = self.make_controller()
        self.pointer = (200, 70)
        self.tick(controller, 2)
        self.assertEqual(self.moves[-1], (0, 0, 420, 152))
        self.pointer = (600, 600)
        self.tick(controller, 3)
        self.tick(controller, 4)
        self.tick(controller, 4.3)
        controller.set_anchor((0, 0, 420, 152), dict(left=0, top=0, width=1000, height=800))
        self.assertEqual(self.moves[-1], (0, 0, 18, 18))
        self.assertTrue(controller.hidden)

    def test_native_resize_uses_absolute_negative_coordinates_without_activation(self):
        with patch.object(wininput, 'user32') as api, \
             patch.object(wininput, 'is_window', return_value=True):
            api.GetAncestor.return_value = 456
            wininput.move_window_no_activate(123, -1000, -200, size=(18, 18))
            args = api.SetWindowPos.call_args.args
            self.assertEqual(args[2:6], (-1000, -200, 18, 18))
            self.assertTrue(args[6] & wininput.SWP_NOACTIVATE)
            self.assertTrue(args[6] & wininput.SWP_NOZORDER)
            self.assertFalse(args[6] & wininput.SWP_NOSIZE)

    def test_pointer_at_edge_keeps_revealed_window_open_across_docking_gap(self):
        controller = self.make_controller()
        controller.set_anchor((16, 250, 420, 152), dict(left=0, top=0, width=1000, height=800))
        self.pointer = (0, 326)
        self.tick(controller, 2)
        self.assertFalse(controller.hidden)
        self.tick(controller, 3)
        self.assertFalse(controller.hidden)
