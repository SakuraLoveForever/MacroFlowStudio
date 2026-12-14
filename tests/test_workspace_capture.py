"""Private workspace recognition reads only the selected desktop's windows."""
from concurrent.futures import CancelledError
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from macroflow.core import image_match
from macroflow.execution import workspace_io as io
from macroflow.input.wininput import WindowInfo


class WorkspaceCaptureTests(TestCase):
    def setUp(self):
        self.session = SimpleNamespace(desktop=SimpleNamespace(handle=123, name='MacroFlowWorkspace-test'))
        self.enterContext(patch.object(io, 'current_workspace', return_value=self.session))
        self.enterContext(patch('macroflow.execution.workspace_instance.current_workspace', return_value=self.session))
        self.windows = [
            WindowInfo(20, 'front', 'app', 'front.exe', (15, 10, 20, 20), (16, 16)),
            WindowInfo(10, 'back', 'app', 'back.exe', (0, 0, 50, 40), (50, 40)),
        ]
        self.enterContext(patch.object(io, '_desktop_windows', return_value=[20, 10]))
        self.enterContext(patch.object(io.win32gui, 'IsWindowVisible', return_value=True))
        self.enterContext(patch.object(io.win32gui, 'IsIconic', return_value=False))
        self.enterContext(patch.object(io, 'get_window_info', side_effect=lambda hwnd: next(
            (window for window in self.windows if window.hwnd == hwnd), None)))
        self.enterContext(patch.object(io.win32gui, 'ClientToScreen', side_effect=lambda hwnd, point:
            (17, 12) if hwnd == 20 else (0, 0)))
        self.enterContext(patch.object(io.win32gui, 'GetAncestor', side_effect=lambda hwnd, _: hwnd))

    def test_region_composes_private_clients_in_z_order_and_masks_window_borders(self):
        colors = {10: np.full((40, 50, 3), (5, 7, 9), np.uint8),
                  20: np.full((16, 16, 3), (30, 40, 50), np.uint8)}
        with patch.object(io, 'background_frame', side_effect=lambda hwnd, *_args, **_options: colors[hwnd]) as read:
            image, origin, snapshot = io._capture_desktop(self.session, (0, 0, 50, 40), None)
        self.assertEqual(origin, (0, 0))
        np.testing.assert_array_equal(image[3, 3], (5, 7, 9))
        np.testing.assert_array_equal(image[10, 15], (0, 0, 0))
        np.testing.assert_array_equal(image[12, 17], (30, 40, 50))
        self.assertEqual([call.args[0] for call in read.call_args_list], [20, 10])
        self.assertTrue(all(call.kwargs['copy_client_dc'] for call in read.call_args_list))
        self.assertTrue(io._snapshot_is_current(self.session, snapshot))

    def test_capture_keeps_region_origin_and_skips_windows_outside_it(self):
        with patch.object(io, 'background_frame', side_effect=lambda _hwnd, width, height, **_: np.full(
                (height, width, 3), 70, np.uint8)) as read:
            image, origin, _ = io._capture_desktop(self.session, (20, 15, 5, 6), None)
        self.assertEqual(origin, (20, 15))
        self.assertEqual(image.shape, (6, 5, 3))
        self.assertEqual([call.args[0] for call in read.call_args_list], [20])
        self.assertTrue((image == 70).all())

    def test_unreadable_private_window_does_not_become_native_screenshot(self):
        with patch.object(io, 'background_frame', return_value=None), self.assertRaises(OSError):
            io._capture_desktop(self.session, (0, 0, 50, 40), None)

    def test_unreadable_back_window_is_skipped_when_front_covers_the_region(self):
        front = np.full((16, 16, 3), (30, 40, 50), np.uint8)
        with patch.object(io, 'background_frame', side_effect=lambda hwnd, *_args, **_options:
                          front if hwnd == 20 else None) as read:
            image, origin, _ = io._capture_desktop(self.session, (20, 15, 5, 6), None)
        self.assertEqual(origin, (20, 15))
        self.assertEqual([call.args[0] for call in read.call_args_list], [20])
        self.assertTrue((image == front[0, 0]).all())

    def test_multiple_front_windows_can_fully_cover_an_unreadable_back_window(self):
        self.windows = [
            WindowInfo(20, 'left', 'app', 'left.exe', (0, 0, 10, 10), (10, 10)),
            WindowInfo(30, 'right', 'app', 'right.exe', (10, 0, 10, 10), (10, 10)),
            WindowInfo(10, 'back', 'app', 'back.exe', (0, 0, 20, 10), (20, 10)),
        ]
        colors = {20: np.full((10, 10, 3), 20, np.uint8),
                  30: np.full((10, 10, 3), 30, np.uint8)}
        with (patch.object(io, '_desktop_windows', return_value=[20, 30, 10]),
              patch.object(io.win32gui, 'ClientToScreen', side_effect=lambda hwnd, _:
                           (10, 0) if hwnd == 30 else (0, 0)),
              patch.object(io, 'background_frame', side_effect=lambda hwnd, *_args, **_options:
                           colors.get(hwnd)) as read):
            image, _, _ = io._capture_desktop(self.session, (0, 0, 20, 10), None)
        self.assertEqual([call.args[0] for call in read.call_args_list], [20, 30])
        self.assertTrue((image[:, :10] == 20).all())
        self.assertTrue((image[:, 10:] == 30).all())

    def test_unreadable_back_window_still_fails_when_part_of_it_is_visible(self):
        front = np.full((16, 16, 3), 20, np.uint8)
        with (patch.object(io, 'background_frame', side_effect=lambda hwnd, *_args, **_options:
                           front if hwnd == 20 else None) as read,
              self.assertRaises(OSError)):
            io._capture_desktop(self.session, (10, 15, 15, 6), None)
        self.assertIn(10, [call.args[0] for call in read.call_args_list])

    def test_cancelled_capture_does_not_read_pixels(self):
        cancel = Event()
        cancel.set()
        with patch.object(io, 'background_frame') as read, self.assertRaises(CancelledError):
            io._capture_desktop(self.session, (0, 0, 50, 40), cancel)
        read.assert_not_called()

    def test_snapshot_detects_changed_geometry(self):
        snapshot = io._window_snapshot(self.session)
        self.windows[0].client_size = (18, 18)
        self.assertFalse(io._snapshot_is_current(self.session, snapshot))

    def test_foreign_window_and_outside_bound_point_are_rejected(self):
        with self.assertRaises(RuntimeError):
            io.workspace_window(999)
        with self.assertRaises(RuntimeError):
            io.workspace_window_at_point(0, 0, hwnd=20)

    def test_cleanup_lookup_accepts_hidden_or_minimized_owned_window_only(self):
        with patch.object(io.win32gui, 'IsWindowVisible', return_value=False), \
                patch.object(io.win32gui, 'IsIconic', return_value=True):
            with self.assertRaises(RuntimeError):
                io.workspace_window(20)
            self.assertIs(io.workspace_window(20, require_visible=False), self.windows[0])
            with self.assertRaises(RuntimeError):
                io.workspace_window(999, require_visible=False)

    def test_point_target_uses_private_z_order_and_resolves_child(self):
        with patch.object(io.win32gui, 'ScreenToClient', return_value=(3, 3)), patch.object(
                io.win32gui, 'ChildWindowFromPointEx', return_value=20):
            self.assertEqual(io.workspace_window_at_point(20, 15), 20)

    def test_capture_workspace_retries_while_a_window_has_not_painted(self):
        expected = np.zeros((4, 5, 3), np.uint8)
        with patch.object(io, '_desktop_thread', lambda _session: nullcontext()), \
                patch.object(io, '_capture_desktop', side_effect=[OSError('私有桌面窗口尚未返回有效内容帧'),
                                                                 (expected, (0, 0), 'snapshot')]) as capture, \
                patch.object(io, '_snapshot_is_current', return_value=True), \
                patch.object(io, '_CAPTURE_RETRY_DELAY', 0):
            frame, origin = io.capture_workspace((0, 0, 5, 4))
        self.assertIs(frame, expected)
        self.assertEqual(origin, (0, 0))
        self.assertEqual(capture.call_count, 2)

    def test_capture_bgr_routes_workspace_before_using_mss(self):
        expected = np.zeros((3, 4, 3), np.uint8), (2, 1)
        with patch.object(io, 'capture_workspace', return_value=expected) as capture, patch.object(image_match.mss, 'mss') as native:
            self.assertIs(image_match.capture_bgr((2, 1, 4, 3)), expected)
        capture.assert_called_once_with((2, 1, 4, 3), cancel=None)
        native.assert_not_called()
