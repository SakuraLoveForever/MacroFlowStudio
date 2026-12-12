"""Match-area highlight overlay.

Draws a thin, visible border around a matched region on the desktop:
a borderless, transparent, click-through, always-on-top layered window
that shows itself for a short while and then hides.

Pure Win32 via ctypes. Thread-safe: ``show_overlay`` / ``hide_overlay``
may be called from any thread; the window lives in its own message-loop
thread so no Tk main-loop dependency is needed (the player may be running
in a worker thread).

Coordinates are physical pixels, matching the capture/send conventions
used by image_match and wininput. On DPI-unaware processes the window
coordinates are converted to virtualized pixels before creation.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

DEFAULT_COLOR = 0x000000FF  # 亮红 (GDI COLORREF, BGR)
DEFAULT_DURATION_MS = 900
BORDER_PX = 2
LABEL_HEIGHT_PX = 20

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
LWA_COLORKEY = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011
KEY_COLOR = 0x00FF00FF  # 洋红：作为窗口背景键色，被变为全透明
PS_SOLID = 0
TRANSPARENT_BKMODE = 1
NULL_BRUSH = 5  # GetStockObject(NULL_BRUSH)：空心矩形只画边框
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_CLOSE = 0x0010
WM_USER = 0x0400
WM_OVERLAY_SHOW = WM_USER + 1
WM_OVERLAY_HIDE = WM_USER + 2
MDT_EFFECTIVE_DPI = 0

_log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
_shcore = ctypes.WinDLL('shcore', use_last_error=True)
_kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM,
)


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wintypes.HDC),
        ("fErase", wintypes.BOOL),
        ("rcPaint", wintypes.RECT),
        ("fRestore", wintypes.BOOL),
        ("fIncUpdate", wintypes.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
_user32.RegisterClassW.restype = wintypes.ATOM
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.BeginPaint.restype = wintypes.HDC
_user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
_user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.BOOL]
_user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
_user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
_user32.SetTimer.restype = ctypes.c_size_t
_user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
_user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
_user32.SetThreadDesktop.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.restype = ctypes.c_ssize_t
_user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
_user32.MonitorFromPoint.restype = wintypes.HMONITOR
_shcore.GetDpiForMonitor.argtypes = [wintypes.HMONITOR, ctypes.c_int,
                                  ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
_shcore.GetProcessDpiAwareness.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_int)]
_gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
_gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
_gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.DWORD]
_gdi32.CreatePen.restype = wintypes.HPEN
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
_gdi32.SelectObject.restype = wintypes.HANDLE
_gdi32.GetStockObject.argtypes = [ctypes.c_int]
_gdi32.GetStockObject.restype = wintypes.HANDLE
_gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
_gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
_gdi32.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
_gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
_gdi32.TextOutW.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int]


_class_name = "MacroFlowDetectOverlay"

_lock = threading.Lock()
_pending: tuple[int, int, int, int, int, int, str | None] | None = None
_pending_by_hwnd: dict[int, tuple[int, int, int, int, int, int, str | None] | None] = {}
_window_hwnd: int | None = None
_window_thread: threading.Thread | None = None
_ready = threading.Event()
_key_windows: dict[object, int] = {}
_key_threads: dict[object, threading.Thread] = {}
_key_ready: dict[object, threading.Event] = {}
_blink_active_hwnds: set[int] = set()


def _active_private_desktop_handle() -> int | None:
    """Return the active in-process private desktop handle when running on the native desktop."""
    try:
        from macroflow.execution.workspace_instance import companion_workspace, current_workspace

        if companion_workspace() is not None:
            return None
        workspace = current_workspace()
        handle = getattr(getattr(workspace, 'desktop', None), 'handle', None)
        return int(handle) if handle else None
    except Exception:
        return None


def _monitor_dpi(x: int, y: int) -> int:
    """Physical DPI of the monitor containing (x, y)."""
    try:
        point = wintypes.POINT(int(x), int(y))
        monitor = _user32.MonitorFromPoint(point, 2)  # MONITOR_DEFAULTTONEAREST
        if monitor:
            dpi_x = wintypes.UINT()
            dpi_y = wintypes.UINT()
            if _shcore.GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI,
                                         ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                return dpi_x.value or 96
    except (AttributeError, OSError):
        pass
    return 96


def _process_is_dpi_aware() -> bool:
    """Whether this process receives physical pixels (打包版为 SYSTEM_AWARE)."""
    try:
        awareness = ctypes.c_int(-1)
        if _shcore.GetProcessDpiAwareness(None, ctypes.byref(awareness)) == 0:
            return int(awareness.value) > 0
    except (AttributeError, OSError):
        pass
    return True


def _system_scale() -> float:
    try:
        return max(1.0, int(_user32.GetDpiForSystem()) / 96.0)
    except (AttributeError, OSError):
        return 1.0


def _to_virtualized(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Convert physical pixels to virtualized pixels on a DPI-unaware process.

    DPI 感知进程拿到的是物理像素，直接使用；只有 DPI 不感知的进程才需要按
    显示器缩放换算，否则高 DPI 下高亮框会画到错误的位置/尺寸。
    """
    if _process_is_dpi_aware():
        return rect
    left, top, width, height = rect
    dpi = _monitor_dpi(left, top)
    scale = dpi / 96.0
    if abs(scale - 1.0) < 0.01:
        return rect
    return (
        round(left / scale), round(top / scale),
        round(width / scale), round(height / scale),
    )


def _module_handle() -> int:
    """Full native HINSTANCE used for window registration and creation."""
    return int(_kernel32.GetModuleHandleW(None))


def _pending_for(hwnd: int):
    """待显示的数据：带 key 的窗口各存一份，不带 key 的共用模块级 _pending。

    原来两处都写成 ``_pending_by_hwnd.get(int(hwnd), _pending)``，看着像回落，
    实际是「字典里没有就用 _pending」，带 key 的窗口因此会拿到无 key 窗口那份
    数据，在别人的位置上画框。这里显式区分两者。
    """
    keyed = _pending_by_hwnd.get(int(hwnd))
    if keyed is not None:
        return keyed
    if _window_hwnd is not None and int(hwnd) == _window_hwnd:
        return _pending
    return None


def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    global _pending
    if msg == WM_PAINT:
        paint = PAINTSTRUCT()
        hdc = _user32.BeginPaint(hwnd, ctypes.byref(paint))
        rect = wintypes.RECT()
        _user32.GetClientRect(hwnd, ctypes.byref(rect))
        with _lock:
            data = _pending_for(hwnd)
            border_color = data[4] if data else DEFAULT_COLOR
            label = data[6] if data else None
        # 只换算一次：data 里是物理像素，_pending 会被多帧反复读，就地换算会把
        # 上一帧已经换过的值再缩一遍。
        # 背景填充为键色（透明），再画一圈细边框。
        brush = _gdi32.CreateSolidBrush(KEY_COLOR)
        _user32.FillRect(hdc, ctypes.byref(rect), brush)
        _gdi32.DeleteObject(brush)
        border_px = max(2, round(BORDER_PX * _system_scale()))
        pen = _gdi32.CreatePen(PS_SOLID, border_px, border_color)
        old_pen = _gdi32.SelectObject(hdc, pen)
        # Rectangle 会用 DC 当前画刷填充框内：必须选入空画刷，否则 GDI 用默认的
        # 白色画刷把框内整个填成白块，把识别到的目标挡得严严实实（键色只抠洋红，
        # 填出来的白不会被抠掉）。选空画刷后只有一圈细边框可见。
        old_brush = _gdi32.SelectObject(hdc, _gdi32.GetStockObject(NULL_BRUSH))
        _gdi32.SetBkMode(hdc, TRANSPARENT_BKMODE)
        label_height = round(LABEL_HEIGHT_PX * _system_scale()) if label else 0
        frame_width = _to_virtualized(data[:4])[2] if data else rect.right
        frame_right = max(2, min(rect.right - 1, frame_width + border_px * 2 - 1))
        _gdi32.Rectangle(
            hdc, 1, label_height + 1,
            frame_right, max(label_height + 2, rect.bottom - 1),
        )
        if label:
            label_text = ctypes.c_wchar_p(label)
            _gdi32.SetTextColor(hdc, 0x00000000)
            _gdi32.TextOutW(hdc, 4, 2, label_text, len(label))
            _gdi32.SetTextColor(hdc, 0x0000FFFF)
            _gdi32.TextOutW(hdc, 3, 1, label_text, len(label))
        _gdi32.SelectObject(hdc, old_brush)
        _gdi32.SelectObject(hdc, old_pen)
        _gdi32.DeleteObject(pen)
        _user32.EndPaint(hwnd, ctypes.byref(paint))
        return 0
    if msg == WM_TIMER:
        if wparam == 2:
            if int(hwnd) in _blink_active_hwnds:
                visible = bool(_user32.IsWindowVisible(hwnd))
                _user32.ShowWindow(hwnd, SW_HIDE if visible else SW_SHOWNOACTIVATE)
            return 0
        _user32.KillTimer(hwnd, 1)
        _user32.KillTimer(hwnd, 2)
        _blink_active_hwnds.discard(int(hwnd))
        _user32.ShowWindow(hwnd, SW_HIDE)
        return 0
    if msg == WM_OVERLAY_SHOW:
        with _lock:
            data = _pending_for(hwnd)
        if data is None:
            return 0
        left, top, width, height, _color, duration_ms, label = data
        left, top, width, height = _to_virtualized((left, top, width, height))
        border_px = max(2, round(BORDER_PX * _system_scale()))
        label_height = round(LABEL_HEIGHT_PX * _system_scale()) if label else 0
        label_width = round((len(label) * 9 + 8) * _system_scale()) if label else 0
        _user32.MoveWindow(
            hwnd, left - border_px, top - border_px - label_height,
            max(1, width + border_px * 2, label_width),
            max(1, height + border_px * 2 + label_height),
            True,
        )
        _user32.InvalidateRect(hwnd, None, True)
        if label:
            if int(hwnd) not in _blink_active_hwnds:
                _blink_active_hwnds.add(int(hwnd))
                _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                _user32.SetTimer(hwnd, 2, 250, None)
        else:
            _blink_active_hwnds.discard(int(hwnd))
            _user32.KillTimer(hwnd, 2)
            _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        _user32.SetTimer(hwnd, 1, max(50, duration_ms), None)
        return 0
    if msg == WM_OVERLAY_HIDE:
        _blink_active_hwnds.discard(int(hwnd))
        _user32.KillTimer(hwnd, 1)
        _user32.KillTimer(hwnd, 2)
        _user32.ShowWindow(hwnd, SW_HIDE)
        return 0
    if msg == WM_CLOSE:
        _blink_active_hwnds.discard(int(hwnd))
        _user32.KillTimer(hwnd, 1)
        _user32.KillTimer(hwnd, 2)
        _user32.DestroyWindow(hwnd)
        _user32.PostQuitMessage(0)
        return 0
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_wnd_proc_callback = WNDPROC(_wnd_proc)


def _window_loop(key: object = None, ready: threading.Event | None = None,
                 desktop_handle: int | None = None) -> None:
    global _window_hwnd, _window_thread
    ready = ready or _ready
    if desktop_handle is not None:
        if not _user32.SetThreadDesktop(wintypes.HANDLE(int(desktop_handle))):
            _log.warning("高亮窗口切换私有桌面失败，系统返回 %s", ctypes.get_last_error())
            if key is not None:
                with _lock:
                    if _key_ready.get(key) is ready:
                        _key_threads.pop(key, None)
                        _key_ready.pop(key, None)
            ready.set()
            return
    wc = WNDCLASSW()
    wc.lpfnWndProc = _wnd_proc_callback
    instance = wintypes.HINSTANCE(_module_handle())
    wc.hInstance = instance
    wc.lpszClassName = _class_name
    _user32.RegisterClassW(ctypes.byref(wc))
    hwnd = None
    try:
        hwnd = _user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
            | WS_EX_TOPMOST | WS_EX_NOACTIVATE,
            _class_name, "", WS_POPUP,
            0, 0, 1, 1, None, None, instance, None,
        )
    except (OSError, ctypes.ArgumentError) as exc:
        # 建窗口失败就写出来：这一块窗口不存在时高亮/倒计时全都静默不出现，
        # 没有日志就只能猜。
        _log.warning("高亮窗口创建失败：%s", exc)
    if not hwnd:
        _log.warning(
            "高亮窗口创建失败（HWND 为空），系统返回 %s",
            ctypes.get_last_error(),
        )
        if key is not None:
            with _lock:
                if _key_ready.get(key) is ready:
                    _key_threads.pop(key, None)
                    _key_ready.pop(key, None)
        ready.set()
        return
    # 高亮框对用户可见，但不能出现在下一轮屏幕截图中；否则边框会污染模板，
    # 造成“命中 → 显示倒计时 → 下一帧未命中 → 计时重置”的自干扰循环。
    _user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    _user32.SetLayeredWindowAttributes(hwnd, KEY_COLOR, 0, LWA_COLORKEY)
    with _lock:
        if key is None:
            _window_hwnd = int(hwnd)
        else:
            _key_windows[key] = int(hwnd)
            _pending_by_hwnd[int(hwnd)] = None
    ready.set()
    message = wintypes.MSG()
    while _user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(message))
        _user32.DispatchMessageW(ctypes.byref(message))
    _user32.DestroyWindow(hwnd)
    with _lock:
        # 不带 key 的那块窗口销毁后也要把模块级状态复位：原来只清了带 key 的
        # 条目，_window_hwnd 留着已销毁的句柄、_window_thread 留着已结束的
        # 线程，之后每次 show_overlay 都往一个不存在的窗口 PostMessage，
        # _ensure_window 也再不会新建窗口——高亮框从此彻底不再出现。
        _pending_by_hwnd.pop(int(hwnd), None)
        if key is None:
            if _window_hwnd == int(hwnd):
                _window_hwnd = None
            _window_thread = None
            _ready.clear()
        elif _key_windows.get(key) == int(hwnd):
            _key_windows.pop(key, None)
            _key_threads.pop(key, None)
            _key_ready.pop(key, None)


def _ensure_window(key: str | None = None, *, desktop_handle: int | None = None) -> int | None:
    global _window_thread
    scoped_key: object = (int(desktop_handle), key) if desktop_handle is not None else key
    if scoped_key is not None:
        with _lock:
            hwnd = _key_windows.get(scoped_key)
            if hwnd is not None:
                return hwnd
            ready = _key_ready.get(scoped_key)
            if ready is None:
                ready = _key_ready[scoped_key] = threading.Event()
                thread = threading.Thread(
                    target=_window_loop,
                    args=(scoped_key, ready, desktop_handle),
                    daemon=True,
                )
                _key_threads[scoped_key] = thread
                thread.start()
        ready.wait(2.0)
        with _lock:
            hwnd = _key_windows.get(scoped_key)
            if hwnd is None:
                # 线程已经没了（创建失败后 _window_loop 会清掉自己那一项），
                # 不清掉这个 Event 的话，下一次调用还会等同一个永远不会再 set
                # 的对象，2 秒白等之后照样画不出框。
                _key_ready.pop(scoped_key, None)
            return hwnd
    with _lock:
        hwnd = _window_hwnd
        created = hwnd is None and _window_thread is None
        if hwnd is None and _window_thread is None:
            _window_thread = threading.Thread(target=_window_loop, daemon=True)
            _window_thread.start()
    if created:
        _ready.wait(2.0)
        with _lock:
            hwnd = _window_hwnd
            if hwnd is None:
                # 同上：窗口没建起来就把线程、事件一起复位，下一次是新建而不是
                # 继续等一个已经结束的线程。
                _window_thread = None
                _ready.clear()
    return hwnd


def show_overlay(x: int, y: int, width: int, height: int,
                 color: int = DEFAULT_COLOR, duration_ms: int = DEFAULT_DURATION_MS,
                 label: str | None = None, key: str | None = None) -> bool:
    """Show a thin border around (x, y, width, height) for a short while.

    Coordinates are physical desktop pixels. Repeated calls refresh the
    border position and restart the auto-hide timer.
    """
    if width <= 0 or height <= 0:
        return False
    desktop_handle = _active_private_desktop_handle()
    hwnd = _ensure_window(key) if desktop_handle is None else _ensure_window(key, desktop_handle=desktop_handle)
    if not hwnd:
        return False
    with _lock:
        global _pending
        data = (
            int(x), int(y), int(width), int(height), int(color), int(duration_ms),
            str(label) if label else None,
        )
        if key is None and desktop_handle is None:
            _pending = data
        else:
            _pending_by_hwnd[hwnd] = data
    if not _user32.PostMessageW(hwnd, WM_OVERLAY_SHOW, 0, 0):
        _log.warning("高亮窗口消息发送失败，系统返回 %s", ctypes.get_last_error())
        return False
    return True


def hide_overlay(key: str | None = None) -> None:
    """Hide the border immediately."""
    if key is not None:
        removed: list[int] = []
        with _lock:
            hwnd = _key_windows.pop(key, None)
            _key_threads.pop(key, None)
            _key_ready.pop(key, None)
            if hwnd:
                removed.append(hwnd)
            for scoped_key in [k for k in _key_windows if isinstance(k, tuple) and k[1] == key]:
                scoped_hwnd = _key_windows.pop(scoped_key, None)
                _key_threads.pop(scoped_key, None)
                _key_ready.pop(scoped_key, None)
                if scoped_hwnd:
                    removed.append(scoped_hwnd)
        for hwnd in removed:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        return
    private_hwnds: list[int] = []
    with _lock:
        for scoped_key, scoped_hwnd in _key_windows.items():
            if isinstance(scoped_key, tuple) and scoped_key[1] is None and scoped_hwnd:
                private_hwnds.append(scoped_hwnd)
    if private_hwnds:
        for scoped_hwnd in private_hwnds:
            _user32.PostMessageW(scoped_hwnd, WM_OVERLAY_HIDE, 0, 0)
        with _lock:
            native_hwnd = _window_hwnd
        if native_hwnd:
            _user32.PostMessageW(native_hwnd, WM_OVERLAY_HIDE, 0, 0)
        return
    hwnd = _ensure_window()
    if hwnd:
        _user32.PostMessageW(hwnd, WM_OVERLAY_HIDE, 0, 0)
