"""Mouse return control on the adventure desktop's own Win32 thread."""

import ctypes
import uuid
from ctypes import wintypes

import win32api
import win32con as con
import win32gui

from macroflow.input.wininput import get_window_dpi, set_rounded_window


_TITLE = '私有桌面'
_RETURN_LABEL = '返回原生桌面'
_RETURN_BUTTON_ID = 1
_PANEL_BACKGROUND = 0x202327  # #272320
_PANEL_BORDER = 0x3D4A5A  # #5A4A3D
_TITLE_FOREGROUND = 0x9FAFBD  # #BDAF9F
_BUTTON_BACKGROUND = 0x252E3B  # #3B2E25
_BUTTON_BORDER = 0x6181A1  # #A18161
_BUTTON_HOVER = 0x2D4159  # #59412D
_BUTTON_HOVER_BORDER = 0xA0C5E6  # #E6C5A0
_BUTTON_PRESSED = 0x1C2430  # #30241C
_BUTTON_PRESSED_BORDER = 0x7AA0C5  # #C5A07A
_BUTTON_FOREGROUND = 0xB9DAF4  # #F4DAB9
_STATUS_FOREGROUND = 0x8FB5D5  # #D5B58F


class _DrawItem(ctypes.Structure):
    _fields_ = [
        ('control_type', wintypes.UINT),
        ('control_id', wintypes.UINT),
        ('item_id', wintypes.UINT),
        ('action', wintypes.UINT),
        ('state', wintypes.UINT),
        ('window', wintypes.HWND),
        ('dc', wintypes.HDC),
        ('rect', wintypes.RECT),
        ('data', ctypes.c_size_t),
    ]


class AdventureReturnPanel:
    def __init__(self):
        self._return_requested = False
        self._window = self._button = self._class_atom = 0
        self._old_button_proc = 0
        self._hovered = False
        self._hand_cursor = win32gui.LoadCursor(0, con.IDC_HAND)
        self._instance = win32api.GetModuleHandle(None)
        self._scale = get_window_dpi(None) / 96

        window_class = win32gui.WNDCLASS()
        window_class.hInstance = self._instance
        window_class.lpszClassName = f'MacroFlowAdventureReturn-{uuid.uuid4().hex}'
        window_class.hCursor = win32gui.LoadCursor(0, con.IDC_ARROW)
        window_class.lpfnWndProc = self._window_proc
        self._class_atom = win32gui.RegisterClass(window_class)
        try:
            width, height = self._px(224), self._px(72)
            inset = self._px(24)
            right = win32api.GetSystemMetrics(con.SM_CXSCREEN)
            self._window = win32gui.CreateWindowEx(
                con.WS_EX_TOPMOST | con.WS_EX_TOOLWINDOW | con.WS_EX_NOACTIVATE,
                self._class_atom, _TITLE, con.WS_POPUP | con.WS_CLIPCHILDREN,
                right - inset - width, inset, width, height, 0, 0, self._instance, None,
            )
            self._button = win32gui.CreateWindowEx(
                0, 'BUTTON', _RETURN_LABEL, con.WS_CHILD | con.WS_VISIBLE | con.BS_OWNERDRAW,
                self._px(12), self._px(29), self._px(200), self._px(32),
                self._window, _RETURN_BUTTON_ID, self._instance, None,
            )
            self._old_button_proc = win32gui.SetWindowLong(
                self._button, con.GWL_WNDPROC, self._button_proc,
            )
            set_rounded_window(self._window, self._px(8))
        except Exception:
            self.close()
            raise

    def _px(self, value):
        return round(value * self._scale)

    def poll_return(self):
        requested = self._return_requested
        self._return_requested = False
        if not requested:
            # The active game can cover the topmost panel after a desktop switch.
            left, top, right, bottom = win32gui.GetWindowRect(self._button)
            point = ((left + right) // 2, (top + bottom) // 2)
            if win32gui.WindowFromPoint(point) != self._button:
                win32gui.SetWindowPos(
                    self._window, con.HWND_TOPMOST, 0, 0, 0, 0,
                    con.SWP_SHOWWINDOW | con.SWP_NOACTIVATE | con.SWP_NOMOVE | con.SWP_NOSIZE,
                )
        return requested

    def close(self):
        if self._window:
            # Keep the pywin32 shim through WM_NCDESTROY so it releases its callback.
            win32gui.DestroyWindow(self._window)
            self._window = self._button = self._old_button_proc = 0
        self._hovered = False
        if self._class_atom:
            win32gui.UnregisterClass(self._class_atom, self._instance)
            self._class_atom = 0

    def _button_proc(self, window, message, wparam, lparam):
        if message == con.WM_SETCURSOR and lparam & 0xFFFF == con.HTCLIENT:
            win32gui.SetCursor(self._hand_cursor)
            return 1
        if message == con.WM_MOUSEMOVE:
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            left, top, right, bottom = win32gui.GetClientRect(window)
            hovered = left <= x < right and top <= y < bottom
            if hovered and not self._hovered:
                try:
                    win32gui._TrackMouseEvent((con.TME_LEAVE, window, 0))
                except win32gui.error:
                    # A failed hover effect must not interrupt native click/capture handling.
                    hovered = False
            if hovered != self._hovered:
                self._hovered = hovered
                win32gui.InvalidateRect(window, None, False)
        elif message == con.WM_MOUSELEAVE and self._hovered:
            self._hovered = False
            win32gui.InvalidateRect(window, None, False)
        return win32gui.CallWindowProc(self._old_button_proc, window, message, wparam, lparam)

    def _window_proc(self, window, message, wparam, lparam):
        if message == con.WM_MOUSEACTIVATE:
            return con.MA_NOACTIVATE
        if message == con.WM_COMMAND and wparam == _RETURN_BUTTON_ID and lparam == self._button:
            self._return_requested = True
            return 0
        if message == con.WM_PAINT:
            dc, paint = win32gui.BeginPaint(window)
            try:
                rect = win32gui.GetClientRect(window)
                self._draw_panel(dc, rect)
            finally:
                win32gui.EndPaint(window, paint)
            return 0
        if message == con.WM_DRAWITEM and wparam == _RETURN_BUTTON_ID:
            self._draw_button(_DrawItem.from_address(lparam))
            return 1
        return win32gui.DefWindowProc(window, message, wparam, lparam)

    def _draw_panel(self, dc, rect):
        self._rounded_box(dc, rect, _PANEL_BACKGROUND, _PANEL_BORDER, 8)
        title_rect = (self._px(12), self._px(4), rect[2] - self._px(28), self._px(24))
        self._draw_text(dc, _TITLE, title_rect, 11, _TITLE_FOREGROUND, con.DT_LEFT)
        dot = (rect[2] - self._px(19), self._px(11), rect[2] - self._px(14), self._px(16))
        self._rounded_box(dc, dot, _STATUS_FOREGROUND, _STATUS_FOREGROUND, 3)

    def _draw_button(self, item):
        rect = (item.rect.left, item.rect.top, item.rect.right, item.rect.bottom)
        brush = win32gui.CreateSolidBrush(_PANEL_BACKGROUND)
        try:
            win32gui.FillRect(item.dc, rect, brush)
        finally:
            win32gui.DeleteObject(brush)
        pressed = bool(item.state & con.ODS_SELECTED)
        if pressed:
            fill, border = _BUTTON_PRESSED, _BUTTON_PRESSED_BORDER
        elif self._hovered:
            fill, border = _BUTTON_HOVER, _BUTTON_HOVER_BORDER
        else:
            fill, border = _BUTTON_BACKGROUND, _BUTTON_BORDER
        self._rounded_box(item.dc, rect, fill, border, 6)
        offset = self._px(1) if pressed else 0
        self._draw_arrow(item.dc, rect[0] + self._px(21), (rect[1] + rect[3]) // 2 + offset)
        text_rect = (rect[0] + self._px(47), rect[1] + offset, rect[2] - self._px(12), rect[3] + offset)
        self._draw_text(item.dc, _RETURN_LABEL, text_rect, 13, _BUTTON_FOREGROUND, con.DT_LEFT)
        if item.state & con.ODS_FOCUS:
            inset = self._px(4)
            win32gui.DrawFocusRect(item.dc, (rect[0] + inset, rect[1] + inset,
                                            rect[2] - inset, rect[3] - inset))

    def _draw_arrow(self, dc, x, y):
        saved = win32gui.SaveDC(dc)
        pen = 0
        try:
            pen = win32gui.CreatePen(con.PS_SOLID, max(1, self._px(2)), _BUTTON_FOREGROUND)
            win32gui.SelectObject(dc, pen)
            win32gui.Polyline(dc, [(x + self._px(6), y - self._px(5)),
                                  (x, y), (x + self._px(6), y + self._px(5))])
            win32gui.Polyline(dc, [(x, y), (x + self._px(15), y)])
        finally:
            win32gui.RestoreDC(dc, saved)
            if pen:
                win32gui.DeleteObject(pen)

    def _rounded_box(self, dc, rect, fill, stroke, radius):
        saved = win32gui.SaveDC(dc)
        brush = win32gui.CreateSolidBrush(fill)
        pen = 0
        try:
            pen = win32gui.CreatePen(con.PS_SOLID, 1, stroke)
            win32gui.SelectObject(dc, brush)
            win32gui.SelectObject(dc, pen)
            diameter = self._px(radius * 2)
            win32gui.RoundRect(dc, *rect, diameter, diameter)
        finally:
            win32gui.RestoreDC(dc, saved)
            if pen:
                win32gui.DeleteObject(pen)
            win32gui.DeleteObject(brush)

    def _draw_text(self, dc, value, rect, size, color, alignment):
        saved = win32gui.SaveDC(dc)
        font_spec = win32gui.LOGFONT()
        font_spec.lfFaceName = 'Microsoft YaHei UI'
        font_spec.lfHeight = -self._px(size)
        font = win32gui.CreateFontIndirect(font_spec)
        try:
            win32gui.SelectObject(dc, font)
            win32gui.SetBkMode(dc, con.TRANSPARENT)
            win32gui.SetTextColor(dc, color)
            flags = alignment | con.DT_SINGLELINE | con.DT_VCENTER | con.DT_NOPREFIX
            win32gui.DrawText(dc, value, -1, rect, flags)
        finally:
            win32gui.RestoreDC(dc, saved)
            win32gui.DeleteObject(font)
