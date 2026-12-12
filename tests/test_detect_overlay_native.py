"""Native overlay contracts without creating or displaying desktop windows."""
import ctypes
from ctypes import wintypes
import unittest
from unittest.mock import Mock, patch

from macroflow.ui import detect_overlay as overlay


class NativeOverlayTests(unittest.TestCase):
    def test_window_instance_retains_the_full_native_module_handle(self):
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel.GetModuleHandleW.restype = wintypes.HMODULE
        self.assertEqual(overlay._module_handle(), kernel.GetModuleHandleW(None))

    def test_unhandled_messages_retain_pointer_sized_parameters(self):
        pointer = 0x1234567887654321
        native = Mock()
        with patch.object(overlay, '_user32', native):
            overlay._wnd_proc(123, 0x0081, 0, pointer)
        native.DefWindowProcW.assert_called_once_with(123, 0x0081, 0, pointer)

    def test_native_paint_functions_preserve_pointer_sized_handles(self):
        self.assertIs(overlay._user32.BeginPaint.restype, wintypes.HDC)
        self.assertIs(overlay._gdi32.SelectObject.restype, wintypes.HANDLE)
        self.assertIs(overlay._user32.CreateWindowExW.restype, wintypes.HWND)

    def test_creation_failure_is_reported_to_the_caller(self):
        with patch.object(overlay, '_ensure_window', return_value=None):
            self.assertIs(overlay.show_overlay(1, 2, 30, 40, key='preview'), False)

    def test_message_failure_is_reported_to_the_caller(self):
        with patch.object(overlay, '_ensure_window', return_value=123), \
                patch.object(overlay._user32, 'PostMessageW', return_value=0), \
                patch.dict(overlay._pending_by_hwnd, {}, clear=True), \
                self.assertLogs(overlay.__name__, level='WARNING'):
            self.assertIs(overlay.show_overlay(1, 2, 30, 40, key='preview'), False)

    def test_successful_post_is_reported_to_the_caller(self):
        with patch.object(overlay, '_ensure_window', return_value=123), \
                patch.object(overlay._user32, 'PostMessageW', return_value=1), \
                patch.dict(overlay._pending_by_hwnd, {}, clear=True):
            self.assertIs(overlay.show_overlay(1181, 238, 113, 226, label='识别区域', key='preview'), True)
            self.assertEqual(overlay._pending_by_hwnd[123][:5], (1181, 238, 113, 226, 0x000000FF))


if __name__ == '__main__':
    unittest.main()
