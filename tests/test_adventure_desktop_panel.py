import ctypes
import unittest
from ctypes import wintypes
from unittest.mock import call, patch

import pywintypes
import win32con

from macroflow.execution.adventure_desktop_panel import AdventureReturnPanel, _DrawItem


class AdventureReturnPanelTests(unittest.TestCase):
    def setUp(self):
        self.gui = self.enterContext(patch('macroflow.execution.adventure_desktop_panel.win32gui'))
        self.system = self.enterContext(patch('macroflow.execution.adventure_desktop_panel.win32api'))
        self.enterContext(patch('macroflow.execution.adventure_desktop_panel.get_window_dpi', return_value=96))
        self.enterContext(patch('macroflow.execution.adventure_desktop_panel.set_rounded_window'))
        self.system.GetSystemMetrics.return_value = 1920
        self.gui.CreateWindowEx.side_effect = [11, 12]
        self.gui.GetWindowRect.return_value = (1684, 53, 1884, 85)
        self.gui.WindowFromPoint.return_value = 12
        self.gui.GetClientRect.return_value = (0, 0, 200, 32)
        self.gui.RegisterClass.return_value = 21
        self.system.GetModuleHandle.return_value = 31
        self.gui.error = pywintypes.error
        self.gui.SetWindowLong.return_value = 71
        self.gui.CallWindowProc.return_value = 99

    def test_panel_layout_does_not_activate_and_native_button_reports_one_click(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        window, button = [call.args for call in self.gui.CreateWindowEx.call_args_list]
        self.assertEqual(window[4:8], (1672, 24, 224, 72))
        self.assertTrue(window[0] & win32con.WS_EX_NOACTIVATE)
        self.assertTrue(window[0] & win32con.WS_EX_TOPMOST)
        self.assertFalse(window[3] & win32con.WS_VISIBLE)
        self.assertEqual(button[1:3], ('BUTTON', '返回原生桌面'))
        self.assertEqual(button[4:9], (12, 29, 200, 32, 11))
        self.gui.ShowWindow.assert_not_called()

        callback = self.gui.WNDCLASS.return_value.lpfnWndProc
        self.assertEqual(callback(11, win32con.WM_MOUSEACTIVATE, 0, 0), win32con.MA_NOACTIVATE)
        self.assertFalse(panel.poll_return())
        callback(11, win32con.WM_COMMAND, button[9], 12)
        self.assertTrue(panel.poll_return())
        self.assertFalse(panel.poll_return())

        panel.close()
        self.gui.DestroyWindow.assert_called_once_with(11)
        self.gui.UnregisterClass.assert_called_once()

    def test_hidden_or_covered_return_button_is_raised_without_activation(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        self.gui.WindowFromPoint.side_effect = [0, 12, 99]
        flags = (win32con.SWP_SHOWWINDOW | win32con.SWP_NOACTIVATE |
                 win32con.SWP_NOMOVE | win32con.SWP_NOSIZE)

        self.assertFalse(panel.poll_return())
        self.gui.SetWindowPos.assert_called_once_with(11, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        self.assertFalse(panel.poll_return())
        self.gui.SetWindowPos.assert_called_once()
        self.assertFalse(panel.poll_return())
        self.gui.WindowFromPoint.assert_called_with((1784, 69))
        self.assertEqual(self.gui.SetWindowPos.call_count, 2)

    def test_button_draw_message_uses_the_blueprint_colors_and_label(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        callback = self.gui.WNDCLASS.return_value.lpfnWndProc
        item = _DrawItem(dc=61, rect=wintypes.RECT(0, 0, 200, 32))
        button_id = self.gui.CreateWindowEx.call_args.args[9]

        self.assertEqual(callback(11, win32con.WM_DRAWITEM, button_id, ctypes.addressof(item)), 1)
        self.gui.CreateSolidBrush.assert_any_call(0x252E3B)
        self.gui.CreatePen.assert_any_call(win32con.PS_SOLID, 1, 0x6181A1)
        self.gui.RoundRect.assert_called_once_with(61, 0, 0, 200, 32, 12, 12)
        self.gui.DrawText.assert_called_once_with(
            61, '返回原生桌面', -1, (47, 0, 188, 32),
            win32con.DT_LEFT | win32con.DT_SINGLELINE | win32con.DT_VCENTER | win32con.DT_NOPREFIX,
        )

    def test_client_cursor_is_a_hand_and_other_cursor_messages_use_native_proc(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        button_proc = self.gui.SetWindowLong.call_args.args[2]
        self.gui.LoadCursor.assert_any_call(0, win32con.IDC_HAND)
        cursor_message = (win32con.WM_MOUSEMOVE << 16) | win32con.HTCLIENT
        self.assertEqual(button_proc(12, win32con.WM_SETCURSOR, 12, cursor_message), 1)
        self.gui.SetCursor.assert_called_once_with(panel._hand_cursor)
        self.gui.CallWindowProc.assert_not_called()
        self.assertEqual(button_proc(12, win32con.WM_SETCURSOR, 12, win32con.HTCAPTION), 99)
        self.gui.CallWindowProc.assert_called_once_with(71, 12, win32con.WM_SETCURSOR, 12, win32con.HTCAPTION)

    def test_hover_tracks_leave_once_and_repaints_only_on_state_changes(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        point = (8 << 16) | 10
        self.assertEqual(panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, point), 99)
        panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, point)
        self.assertTrue(panel._hovered)
        self.gui._TrackMouseEvent.assert_called_once_with((win32con.TME_LEAVE, 12, 0))
        self.gui.InvalidateRect.assert_called_once_with(12, None, False)
        panel._button_proc(12, win32con.WM_MOUSELEAVE, 0, 0)
        panel._button_proc(12, win32con.WM_MOUSELEAVE, 0, 0)
        self.assertFalse(panel._hovered)
        self.assertEqual(self.gui.InvalidateRect.call_count, 2)
        panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, point)
        self.assertEqual(self.gui._TrackMouseEvent.call_count, 2)
        self.assertTrue(panel._hovered)

    def test_drag_outside_does_not_leave_button_highlighted(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, (8 << 16) | 10)
        for x, y in ((-1, 8), (200, 8), (10, -1), (10, 32)):
            with self.subTest(x=x, y=y):
                point = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
                panel._button_proc(12, win32con.WM_MOUSEMOVE, win32con.MK_LBUTTON, point)
                self.assertFalse(panel._hovered)
        self.gui._TrackMouseEvent.assert_called_once()
        for message in (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.WM_MOUSEACTIVATE):
            self.assertEqual(panel._button_proc(12, message, 3, 5), 99)
            self.gui.CallWindowProc.assert_called_with(71, 12, message, 3, 5)

    def test_hover_and_pressed_colors_follow_blueprint_and_pressed_wins(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        panel._hovered = True
        for state, fill, border, text_rect in (
            (0, 0x2D4159, 0xA0C5E6, (47, 0, 188, 32)),
            (win32con.ODS_SELECTED, 0x1C2430, 0x7AA0C5, (47, 1, 188, 33)),
        ):
            with self.subTest(state=state):
                with patch.object(panel, '_rounded_box') as box, patch.object(panel, '_draw_text') as text:
                    panel._draw_button(_DrawItem(dc=61, rect=wintypes.RECT(0, 0, 200, 32), state=state))
                box.assert_called_once_with(61, (0, 0, 200, 32), fill, border, 6)
                text.assert_called_once_with(61, '返回原生桌面', text_rect, 13, 0xB9DAF4, win32con.DT_LEFT)

    def test_arrow_and_focus_indicator_are_drawn_and_gdi_state_is_restored(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        item = _DrawItem(dc=61, rect=wintypes.RECT(0, 0, 200, 32), state=win32con.ODS_FOCUS)
        panel._draw_button(item)
        self.gui.Polyline.assert_has_calls([call(61, [(27, 11), (21, 16), (27, 21)]),
                                           call(61, [(21, 16), (36, 16)])])
        self.gui.DrawFocusRect.assert_called_once_with(61, (4, 4, 196, 28))
        self.gui.RestoreDC.reset_mock()
        self.gui.DeleteObject.reset_mock()
        self.gui.Polyline.side_effect = OSError('draw failed')
        with self.assertRaisesRegex(OSError, 'draw failed'):
            panel._draw_arrow(61, 21, 16)
        self.gui.RestoreDC.assert_called_once_with(61, self.gui.SaveDC.return_value)
        self.gui.DeleteObject.assert_called_once_with(self.gui.CreatePen.return_value)

    def test_arrow_pen_allocation_failure_still_restores_saved_dc(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        self.gui.CreatePen.side_effect = pywintypes.error(8, 'CreatePen', 'failed')
        with self.assertRaises(pywintypes.error):
            panel._draw_arrow(61, 21, 16)
        self.gui.RestoreDC.assert_called_once_with(61, self.gui.SaveDC.return_value)
        self.gui.DeleteObject.assert_not_called()

    def test_dpi_scales_layout_drawing_and_hit_testing(self):
        with patch('macroflow.execution.adventure_desktop_panel.get_window_dpi', return_value=192):
            panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        window, button = [entry.args for entry in self.gui.CreateWindowEx.call_args_list]
        self.assertEqual(window[4:8], (1424, 48, 448, 144))
        self.assertEqual(button[4:9], (24, 58, 400, 64, 11))
        self.gui.GetClientRect.return_value = (0, 0, 400, 64)
        panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, (40 << 16) | 300)
        self.assertTrue(panel._hovered)
        with patch.object(panel, '_draw_text') as text:
            panel._draw_button(_DrawItem(dc=61, rect=wintypes.RECT(0, 0, 400, 64)))
        text.assert_called_once_with(61, '返回原生桌面', (94, 0, 376, 64), 13, 0xB9DAF4, win32con.DT_LEFT)
        self.gui.RoundRect.assert_called_once_with(61, 0, 0, 400, 64, 24, 24)
        self.gui.Polyline.assert_any_call(61, [(42, 32), (72, 32)])

    def test_close_preserves_subclass_until_native_destruction_and_is_idempotent(self):
        panel = AdventureReturnPanel()
        self.gui.reset_mock()
        panel._hovered = True

        def destroy(window):
            self.assertEqual(window, 11)
            self.assertEqual(panel._old_button_proc, 71)
            self.assertEqual(panel._button_proc(12, win32con.WM_NCDESTROY, 0, 0), 99)

        self.gui.DestroyWindow.side_effect = destroy
        panel.close()
        panel.close()
        self.gui.assert_has_calls([call.DestroyWindow(11),
                                   call.CallWindowProc(71, 12, win32con.WM_NCDESTROY, 0, 0),
                                   call.UnregisterClass(21, 31)])
        self.gui.SetWindowLong.assert_not_called()
        self.gui.DestroyWindow.assert_called_once_with(11)
        self.assertFalse(panel._hovered)
        self.assertEqual((panel._button, panel._old_button_proc), (0, 0))

    def test_three_states_keep_blueprint_geometry_at_common_dpis(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        for scale in (1, 1.5, 2):
            panel._scale = scale
            rect = (0, 0, panel._px(200), panel._px(32))
            for hovered, state, fill, border in (
                (False, 0, 0x252E3B, 0x6181A1),
                (True, 0, 0x2D4159, 0xA0C5E6),
                (True, win32con.ODS_SELECTED, 0x1C2430, 0x7AA0C5),
            ):
                with self.subTest(scale=scale, state=state, hovered=hovered):
                    panel._hovered = hovered
                    offset = panel._px(1) if state else 0
                    with patch.object(panel, '_rounded_box') as box, \
                         patch.object(panel, '_draw_arrow') as arrow, \
                         patch.object(panel, '_draw_text') as text:
                        panel._draw_button(_DrawItem(dc=61, rect=wintypes.RECT(*rect), state=state))
                    box.assert_called_once_with(61, rect, fill, border, 6)
                    arrow.assert_called_once_with(61, panel._px(21), rect[3] // 2 + offset)
                    text.assert_called_once_with(61, '返回原生桌面',
                                                 (panel._px(47), offset, rect[2] - panel._px(12), rect[3] + offset),
                                                 13, 0xB9DAF4, win32con.DT_LEFT)

    def test_panel_title_and_status_dot_follow_blueprint(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        with patch.object(panel, '_rounded_box') as box, patch.object(panel, '_draw_text') as text:
            panel._draw_panel(61, (0, 0, 224, 72))
        box.assert_has_calls([call(61, (0, 0, 224, 72), 0x202327, 0x3D4A5A, 8),
                              call(61, (205, 11, 210, 16), 0x8FB5D5, 0x8FB5D5, 3)])
        text.assert_called_once_with(61, '私有桌面', (12, 4, 196, 24), 11, 0x9FAFBD, win32con.DT_LEFT)

    def test_late_constructor_failure_destroys_panel_with_subclass_intact(self):
        with patch('macroflow.execution.adventure_desktop_panel.set_rounded_window',
                   side_effect=OSError('rounding failed')):
            with self.assertRaisesRegex(OSError, 'rounding failed'):
                AdventureReturnPanel()
        self.gui.SetWindowLong.assert_called_once()
        self.gui.DestroyWindow.assert_called_once_with(11)
        self.gui.UnregisterClass.assert_called_once_with(21, 31)

    def test_tracking_failure_preserves_native_mouse_handling_and_retries(self):
        panel = AdventureReturnPanel()
        self.addCleanup(panel.close)
        self.gui._TrackMouseEvent.side_effect = pywintypes.error(5, '_TrackMouseEvent', 'failed')
        point = (8 << 16) | 10
        self.assertEqual(panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, point), 99)
        self.assertFalse(panel._hovered)
        self.gui.InvalidateRect.assert_not_called()
        self.gui.CallWindowProc.assert_called_once_with(71, 12, win32con.WM_MOUSEMOVE, 0, point)
        self.gui._TrackMouseEvent.side_effect = None
        panel._button_proc(12, win32con.WM_MOUSEMOVE, 0, point)
        self.assertTrue(panel._hovered)
        self.assertEqual(self.gui._TrackMouseEvent.call_count, 2)

    def test_subclass_install_failure_cleans_up_without_restoring_uninstalled_proc(self):
        self.gui.SetWindowLong.side_effect = OSError('subclass failed')
        with self.assertRaisesRegex(OSError, 'subclass failed'):
            AdventureReturnPanel()
        self.gui.SetWindowLong.assert_called_once()
        self.gui.DestroyWindow.assert_called_once_with(11)
        self.gui.UnregisterClass.assert_called_once()

    def test_button_creation_failure_destroys_its_partial_panel(self):
        self.gui.CreateWindowEx.side_effect = [11, OSError('button creation failed')]
        with self.assertRaisesRegex(OSError, 'button creation failed'):
            AdventureReturnPanel()
        self.gui.DestroyWindow.assert_called_once_with(11)
        self.gui.UnregisterClass.assert_called_once()
