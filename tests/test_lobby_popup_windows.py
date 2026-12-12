"""Native news matching and background frame fallback use metadata/mocks only."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution.adventure_entry import AdventureEntry
from macroflow.execution.lobby_popup_windows import NewsPopupCloser


class NewsPopupTests(unittest.TestCase):
    def setUp(self):
        self.window = SimpleNamespace(hwnd=5, title='提示', class_name='CNoticeDialog',
                                      process_path='E:/game/MicroClient.exe')
        self.recovery = SimpleNamespace(client=Mock(pid=7), desktop=None)
        self.recovery.client.exe.return_value = self.window.process_path
        self.token = threading.Event()
        self.stack = [patch('macroflow.execution.adventure_recovery._windows_for', return_value={5: 7}),
                      patch('macroflow.input.wininput.get_window_info', side_effect=lambda h: self.window),
                      patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True),
                      patch('macroflow.input.wininput.user32.GetAncestor', return_value=5),
                      patch('macroflow.input.wininput.user32.GetWindow', return_value=0),
                      patch('macroflow.input.wininput.user32.IsWindow', return_value=True),
                      patch('macroflow.input.wininput.user32.PostMessageW', return_value=True)]
        self.mocks = [p.start() for p in self.stack]
        for p in self.stack:
            self.addCleanup(p.stop)

    def test_only_bound_native_news_receives_close_and_disappearance_confirms(self):
        closer = NewsPopupCloser()
        self.assertTrue(closer.step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)
        self.mocks[0].return_value = {}
        self.assertFalse(closer.step(self.recovery, self.token))

    def test_generic_title_main_game_air_or_foreign_path_never_closes(self):
        for field, value in (('class_name', 'SSJJ_MainWnd'),
                             ('class_name', 'ApolloRuntimeContentWindow'),
                             ('class_name', '#32770'), ('title', '奖励'),
                             ('process_path', 'E:/other/MicroClient.exe')):
            with self.subTest(field=field, value=value):
                before = getattr(self.window, field)
                setattr(self.window, field, value)
                self.assertFalse(NewsPopupCloser().step(self.recovery, self.token))
                setattr(self.window, field, before)
        self.mocks[-1].assert_not_called()

    def test_bound_air_link_notice_is_closed_without_touching_air_content(self):
        self.window.class_name = 'CAirLinkDialog'
        self.assertTrue(NewsPopupCloser().step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_dedicated_announcement_class_with_same_strict_identity_also_closes(self):
        self.window.class_name = 'CAnnoinceDialog'
        self.assertTrue(NewsPopupCloser().step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_unresponsive_notice_waits_for_confirmation_without_resending_close(self):
        closer = NewsPopupCloser()
        self.assertTrue(closer.step(self.recovery, self.token))
        self.assertTrue(closer.step(self.recovery, self.token))
        self.assertTrue(closer.step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_disappeared_notice_handle_can_be_used_by_a_later_notice(self):
        for remaining_windows in ({}, {99: 7}):
            with self.subTest(remaining_windows=remaining_windows):
                closer = NewsPopupCloser()
                self.mocks[-1].reset_mock()
                self.mocks[5].return_value = True
                self.mocks[0].return_value = {5: 7}
                self.assertTrue(closer.step(self.recovery, self.token))
                self.mocks[0].return_value = remaining_windows
                self.mocks[5].return_value = False
                self.assertFalse(closer.step(self.recovery, self.token))
                self.mocks[0].return_value = {5: 7}
                self.mocks[5].return_value = True
                self.assertTrue(closer.step(self.recovery, self.token))
                self.assertEqual(self.mocks[-1].call_count, 2)

    def test_unreadable_metadata_does_not_authorize_a_second_close(self):
        closer = NewsPopupCloser()
        self.assertTrue(closer.step(self.recovery, self.token))
        with patch('macroflow.input.wininput.get_window_info', return_value=None):
            self.assertFalse(closer.step(self.recovery, self.token))
        self.assertTrue(closer.step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_incomplete_window_enumeration_does_not_authorize_a_second_close(self):
        closer = NewsPopupCloser()
        self.assertTrue(closer.step(self.recovery, self.token))
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={}):
            self.assertFalse(closer.step(self.recovery, self.token))
        self.assertTrue(closer.step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_failed_window_enumeration_preserves_pending_close(self):
        closer = NewsPopupCloser()
        self.assertTrue(closer.step(self.recovery, self.token))
        with patch('macroflow.execution.adventure_recovery._windows_for', side_effect=RuntimeError('scan failed')):
            with self.assertRaises(RuntimeError):
                closer.step(self.recovery, self.token)
        self.assertTrue(closer.step(self.recovery, self.token))
        self.mocks[-1].assert_called_once_with(5, 0x0010, 0, 0)

    def test_cancel_or_child_window_never_receives_close(self):
        self.token.set()
        with self.assertRaises(InterruptedError):
            NewsPopupCloser().step(self.recovery, self.token)
        self.token.clear()
        self.mocks[3].return_value = 9
        self.assertFalse(NewsPopupCloser().step(self.recovery, self.token))
        self.mocks[-1].assert_not_called()

    def test_expiry_during_metadata_scan_prevents_native_close(self):
        clock = [0.0]

        def slow_scan(*_args):
            clock[0] += 4
            return {5: 7}

        with patch('macroflow.execution.adventure_recovery._windows_for', side_effect=slow_scan):
            self.assertFalse(NewsPopupCloser().step(
                self.recovery, self.token, expired=lambda: clock[0] >= 3))
        self.mocks[-1].assert_not_called()


class EmbeddedBackgroundFrameTests(unittest.TestCase):
    def test_activity_close_match_is_allowed_in_air_stage_top_right(self):
        import cv2

        from macroflow.execution.adventure_entry import AdventureEntry
        template_path = 'images/部分/精彩活动叉叉.png'
        template = cv2.imdecode(np.fromfile(template_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        image[16:46, 943:974] = template
        entry = AdventureEntry(template_reference_width=1024)
        hit = entry._match('精彩活动叉叉', (image, (0, 0), 5, (0, 0, 1024, 650)))
        self.assertIsNotNone(hit)
        self.assertGreaterEqual(hit['center_x'], 943)

    def test_news_close_match_still_rejects_native_window_control_zone(self):
        import cv2

        from macroflow.execution.adventure_entry import AdventureEntry
        template_path = 'images/部分/资讯叉叉.png'
        template = cv2.imdecode(np.fromfile(template_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        image[16:38, 943:965] = template
        entry = AdventureEntry(template_reference_width=1024)
        hit = entry._match('资讯叉叉', (image, (0, 0), 5, (0, 0, 1024, 650)))
        self.assertIsNone(hit)

    def test_popup_templates_keep_native_size_in_1024_air_content(self):
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        entry = AdventureEntry(template_reference_width=1024)
        self.assertEqual(entry._frame_scale(image, entry.template_reference_width), 1)
        self.assertEqual(AdventureEntry._frame_scale(image), 1024 / 1920)

    def test_printclient_is_used_when_print_message_produces_no_pixels(self):
        import win32gui

        from macroflow.execution.adventure_entry import background_frame

        source_dc = win32gui.CreateCompatibleDC(0)
        self.addCleanup(win32gui.DeleteDC, source_dc)
        # A device-dependent bitmap can have twice the expected row stride.
        legacy_bitmap = Mock()
        legacy_bitmap.GetHandle.return_value = 0
        legacy_bitmap.GetBitmapBits.return_value = bytes(4 * 5 * 8)
        delete_object = win32gui.DeleteObject

        def paint(_hwnd, message, memory_dc, _flags, _timeout_flags, _timeout):
            if message == 0x0318:
                win32gui.SetPixel(memory_dc, 0, 0, 0x553311)
                win32gui.SetPixel(memory_dc, 4, 3, 0xCC6699)
            return 1, 0

        with patch('win32gui.GetDC', return_value=source_dc), \
                patch('win32gui.ReleaseDC') as release, \
                patch('win32gui.DeleteObject', side_effect=lambda h: delete_object(h) if h else None), \
                patch('win32gui.SendMessageTimeout', side_effect=paint) as send, \
                patch('win32ui.CreateDCFromHandle', return_value=Mock()), \
                patch('win32ui.CreateBitmap', return_value=legacy_bitmap):
            result = background_frame(3, 5, 4)

        expected = np.zeros((4, 5, 3), dtype=np.uint8)
        expected[0, 0] = (85, 51, 17)
        expected[3, 4] = (204, 102, 153)
        np.testing.assert_array_equal(result, expected)
        self.assertTrue(result.flags.owndata)
        self.assertEqual([call.args[1] for call in send.call_args_list], [0x0317, 0x0318])
        self.assertTrue(all(call.args[3:] == (0x1C, 0x22, 400) for call in send.call_args_list))
        release.assert_called_once_with(3, source_dc)

    def test_printwindow_is_used_when_air_ignores_both_print_messages(self):
        import pywintypes
        import win32gui

        from macroflow.execution.adventure_entry import background_frame

        source_dc = win32gui.CreateCompatibleDC(0)
        self.addCleanup(win32gui.DeleteDC, source_dc)

        def paint(_hwnd, memory_dc, _flags):
            win32gui.SetPixel(memory_dc, 3, 2, 0x995511)
            return 1

        with patch('win32gui.GetDC', return_value=source_dc), \
                patch('win32gui.ReleaseDC'), \
                patch('win32gui.SendMessageTimeout', side_effect=[
                    pywintypes.error(1460, 'SendMessageTimeout', 'timed out'), (1, 0)]) as send, \
                patch('win32gui.BitBlt') as copy, \
                patch('ctypes.windll.user32.PrintWindow', side_effect=paint) as print_window:
            result = background_frame(3, 5, 4)

        expected = np.zeros((4, 5, 3), dtype=np.uint8)
        expected[2, 3] = (153, 85, 17)
        np.testing.assert_array_equal(result, expected)
        print_window.assert_called_once_with(3, send.call_args.args[2], 3)
        copy.assert_not_called()

    def test_failed_bitmap_selection_releases_resources_without_painting(self):
        import win32gui

        from macroflow.execution.adventure_entry import background_frame

        source_dc = win32gui.CreateCompatibleDC(0)
        self.addCleanup(win32gui.DeleteDC, source_dc)
        with patch('win32gui.GetDC', return_value=source_dc), \
                patch('win32gui.ReleaseDC') as release, \
                patch('win32gui.SelectObject', return_value=0) as select, \
                patch('win32gui.DeleteDC', wraps=win32gui.DeleteDC) as delete_dc, \
                patch('win32gui.DeleteObject', wraps=win32gui.DeleteObject) as delete_object, \
                patch('win32gui.SendMessageTimeout', return_value=(1, 0)) as send, \
                patch('ctypes.windll.user32.PrintWindow', return_value=0) as print_window:
            with self.assertRaises(OSError):
                background_frame(3, 5, 4)

        memory_dc, bitmap = select.call_args.args
        select.assert_called_once()
        delete_dc.assert_called_once_with(memory_dc)
        delete_object.assert_called_once_with(bitmap)
        release.assert_called_once_with(3, source_dc)
        send.assert_not_called()
        print_window.assert_not_called()

    def test_private_client_dc_is_copied_when_print_messages_produce_no_pixels(self):
        import ctypes
        from contextlib import ExitStack
        from ctypes import wintypes
        import win32gui

        from macroflow.execution.adventure_entry import _BitmapInfo, _BitmapInfoHeader, background_frame

        with ExitStack() as cleanup:
            source_dc = win32gui.CreateCompatibleDC(0)
            cleanup.callback(win32gui.DeleteDC, source_dc)
            create_dib = ctypes.windll.gdi32.CreateDIBSection
            create_dib.argtypes = (wintypes.HDC, ctypes.POINTER(_BitmapInfo), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD)
            create_dib.restype = wintypes.HBITMAP
            info = _BitmapInfo(_BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), 5, -4, 1, 32))
            bits = ctypes.c_void_p()
            bitmap = create_dib(source_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
            self.assertTrue(bitmap)
            cleanup.callback(win32gui.DeleteObject, bitmap)
            previous = win32gui.SelectObject(source_dc, bitmap)
            cleanup.callback(win32gui.SelectObject, source_dc, previous)
            win32gui.PatBlt(source_dc, 0, 0, 5, 4, 0x00000042)
            win32gui.SetPixel(source_dc, 0, 0, 0x553311)
            win32gui.SetPixel(source_dc, 4, 3, 0xCC6699)
            ctypes.windll.gdi32.GdiFlush()

            with patch('win32gui.GetDC', return_value=source_dc), \
                    patch('win32gui.ReleaseDC'), \
                    patch('win32gui.SendMessageTimeout', return_value=(1, 0)) as send, \
                    patch('win32gui.BitBlt', wraps=win32gui.BitBlt) as copy, \
                    patch('ctypes.windll.user32.PrintWindow', return_value=0) as print_window:
                result = background_frame(3, 5, 4, copy_client_dc=True)

        expected = np.zeros((4, 5, 3), dtype=np.uint8)
        expected[0, 0] = (85, 51, 17)
        expected[3, 4] = (204, 102, 153)
        np.testing.assert_array_equal(result, expected)
        self.assertEqual([item.args[1] for item in send.call_args_list], [0x0317, 0x0318])
        copy.assert_called_once_with(send.call_args.args[2], 0, 0, 5, 4, source_dc, 0, 0, 0x00CC0020)
        print_window.assert_not_called()

    def test_native_host_frame_is_cropped_to_air_without_activation(self):
        surface = SimpleNamespace(hwnd=3, class_name='ApolloRuntimeContentWindow',
                                  window_rect=(10, 20, 640, 400), client_size=(640, 400))
        host = SimpleNamespace(hwnd=9, client_size=(800, 600), window_rect=(0, 0, 800, 600))
        pixels = np.arange(600 * 800 * 3, dtype=np.uint8).reshape(600, 800, 3)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={3: 7}), \
                patch('macroflow.input.wininput.get_window_info', side_effect=lambda h: surface if h == 3 else host), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=9), \
                patch('macroflow.input.wininput.activate_window') as activate, \
                patch('macroflow.execution.adventure_entry.background_frame', side_effect=[None, pixels]) as capture, \
                patch('win32gui.ClientToScreen', side_effect=lambda h, p: (10, 20) if h == 3 else (0, 0)):
            frame = AdventureEntry()._capture(
                SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None), threading.Event())
        self.assertIsNotNone(frame)
        np.testing.assert_array_equal(frame[0], pixels[20:420, 10:650])
        self.assertEqual(frame[1:], ((10, 20), 3, surface.window_rect))
        self.assertEqual([call.args for call in capture.call_args_list], [(3, 640, 400), (9, 800, 600)])
        activate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
