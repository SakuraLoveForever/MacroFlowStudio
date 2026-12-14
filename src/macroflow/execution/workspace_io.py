"""Read pixels and resolve input targets within the current private workspace."""
import ctypes
from concurrent.futures import CancelledError, Future
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from threading import Lock, Thread
import time

import win32gui

from macroflow.input.wininput import get_virtual_screen_rect, get_window_info
from .adventure_entry import background_frame
from .workspace_instance import current_workspace


_user32 = ctypes.WinDLL('user32', use_last_error=True)
_capture_lock = Lock()
_capture_pending = None
_CAPTURE_ATTEMPTS = 4
_CAPTURE_RETRY_DELAY = 0.08


def _desktop_windows(session):
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows = []

    @callback_type
    def visit(hwnd, _):
        windows.append(int(hwnd))
        return True

    _user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, callback_type, wintypes.LPARAM]
    _user32.EnumDesktopWindows.restype = wintypes.BOOL
    if not _user32.EnumDesktopWindows(int(session.desktop.handle), visit, 0):
        raise OSError('读取私有桌面窗口失败')
    if not windows:
        return []
    selected = set(windows)
    ordered = []
    visited = set()
    hwnd = win32gui.GetWindow(windows[0], 0)  # GW_HWNDFIRST on this desktop.
    while hwnd and hwnd not in visited:
        visited.add(hwnd)
        if hwnd in selected:
            ordered.append(hwnd)
        hwnd = win32gui.GetWindow(hwnd, 2)  # GW_HWNDNEXT.
    if set(ordered) != selected:
        raise OSError('私有桌面窗口顺序已变化，等待重新读取')
    return ordered


def workspace_window(hwnd, *, require_visible=True):
    """Return live geometry only for a window belonging to this workspace."""
    session = current_workspace()
    if session is None:
        raise RuntimeError('当前没有私有桌面会话')
    root = win32gui.GetAncestor(int(hwnd), 2)
    if root not in _desktop_windows(session):
        raise RuntimeError('目标窗口不属于当前私有桌面')
    info = get_window_info(int(hwnd))
    if info is None or (require_visible and (not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(root))):
        raise RuntimeError('私有桌面目标窗口当前不可用')
    return info


def _contains(rect, x, y):
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


def workspace_window_at_point(x, y, hwnd=None):
    """Resolve a client input target using this workspace's own Z order."""
    session = current_workspace()
    if session is None:
        raise RuntimeError('当前没有私有桌面会话')
    if hwnd:
        info = workspace_window(hwnd)
    else:
        info = next((window for window in (
            get_window_info(handle) for handle in _desktop_windows(session)
            if win32gui.IsWindowVisible(handle) and not win32gui.IsIconic(handle))
            if window is not None and _contains(window.window_rect, x, y)), None)
        if info is None:
            raise RuntimeError('点击位置没有当前私有桌面的窗口')
    origin = win32gui.ClientToScreen(info.hwnd, (0, 0))
    if not _contains((*origin, *info.client_size), x, y):
        raise RuntimeError('点击位置超出私有桌面目标窗口客户区')
    target = info.hwnd
    while True:
        local = win32gui.ScreenToClient(target, (int(x), int(y)))
        child = win32gui.ChildWindowFromPointEx(target, local, 0x0001 | 0x0002 | 0x0004)
        if not child or child == target:
            return target
        workspace_window(child)
        target = child


def _window_snapshot(session):
    snapshot = []
    for hwnd in _desktop_windows(session):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            continue
        info = get_window_info(hwnd)
        if info is not None and min(info.client_size) > 0:
            snapshot.append((hwnd, info.process_path, info.window_rect, info.client_size,
                             win32gui.ClientToScreen(hwnd, (0, 0))))
    return tuple(snapshot)


def _snapshot_is_current(session, snapshot):
    return snapshot == _window_snapshot(session)


def _intersection(first, second):
    left, top = max(first[0], second[0]), max(first[1], second[1])
    right, bottom = min(first[0] + first[2], second[0] + second[2]), min(first[1] + first[3], second[1] + second[3])
    return (left, top, right - left, bottom - top) if right > left and bottom > top else None


def _capture_desktop(session, region, cancel):
    import numpy as np

    area = get_virtual_screen_rect() if region is None else dict(zip(('left', 'top', 'width', 'height'), region))
    rect = tuple(int(area[key]) for key in ('left', 'top', 'width', 'height'))
    left, top, width, height = rect
    if width <= 0 or height <= 0:
        raise ValueError('私有桌面截图区域必须具有正数宽高')
    snapshot = _window_snapshot(session)
    image = np.zeros((height, width, 3), np.uint8)
    covered = np.zeros((height, width), dtype=bool)
    captured = False
    # Resolve visible pixels from front to back, including opaque window borders.
    for hwnd, _path, outer, size, origin in snapshot:
        if cancel is not None and cancel.is_set():
            raise CancelledError
        visible = _intersection(rect, outer)
        if visible is None:
            continue
        client = _intersection(rect, (*origin, *size))
        if client is not None:
            x, y, w, h = client
            visible_pixels = ~covered[y-top:y-top+h, x-left:x-left+w]
            if visible_pixels.any():
                frame = background_frame(hwnd, *size, copy_client_dc=True)
                if frame is None or frame.shape[:2] != (size[1], size[0]):
                    raise OSError('私有桌面窗口尚未返回有效内容帧')
                np.copyto(image[y-top:y-top+h, x-left:x-left+w],
                          frame[y-origin[1]:y-origin[1]+h, x-origin[0]:x-origin[0]+w],
                          where=visible_pixels[:, :, None])
                captured = True
        x, y, w, h = visible
        covered[y-top:y-top+h, x-left:x-left+w] = True
    if not captured:
        raise OSError('截图区域没有可读取的私有桌面窗口')
    if not _snapshot_is_current(session, snapshot):
        raise OSError('私有桌面窗口已变化，等待重新取图')
    return image, (left, top), snapshot


@contextmanager
def _desktop_thread(session):
    import win32api
    import win32con
    import win32service
    from .adventure_desktop import set_thread_desktop

    with ExitStack() as cleanup:
        desktop = win32service.OpenDesktop(session.desktop.name, 0, False, win32con.GENERIC_ALL)
        cleanup.callback(desktop.CloseDesktop)
        original = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
        cleanup.callback(original.Detach)
        if not set_thread_desktop(desktop):
            raise OSError('私有桌面取图线程绑定失败')
        try:
            yield
        finally:
            if not set_thread_desktop(original):
                raise OSError('私有桌面取图线程恢复失败')


def capture_workspace(region=None, *, cancel=None):
    """Capture the current workspace without reading the input desktop."""
    global _capture_pending
    session = current_workspace()
    if session is None:
        raise RuntimeError('当前没有私有桌面会话')
    if cancel is not None and cancel.is_set():
        raise CancelledError
    key = (id(session), session.desktop.name, tuple(region) if region is not None else None, id(cancel))
    with _capture_lock:
        if _capture_pending is not None:
            pending_key, result, thread = _capture_pending
            if result.done() and pending_key != key:
                _capture_pending = None
        if _capture_pending is None:
            result = Future()

            def capture():
                last_error = None
                try:
                    for attempt in range(_CAPTURE_ATTEMPTS):
                        try:
                            with _desktop_thread(session):
                                frame = _capture_desktop(session, region, cancel)
                        except CancelledError:
                            raise
                        except OSError as exc:
                            last_error = exc
                            if cancel is not None and cancel.is_set():
                                raise CancelledError from exc
                            if attempt + 1 < _CAPTURE_ATTEMPTS:
                                time.sleep(_CAPTURE_RETRY_DELAY)
                            continue
                        result.set_result(frame)
                        return
                    result.set_exception(last_error or OSError('私有桌面截图失败'))
                except Exception as exc:
                    result.set_exception(exc)

            thread = Thread(target=capture, name='MacroFlowWorkspaceCapture', daemon=True)
            _capture_pending = key, result, thread
            thread.start()
        pending_key, result, thread = _capture_pending
        thread.join(2)
        if not result.done():
            raise OSError('等待私有桌面内容帧')
        _capture_pending = None
        frame, origin, snapshot = result.result()
        if pending_key != key or not _snapshot_is_current(session, snapshot):
            raise OSError('私有桌面截图目标已变化，等待重新取图')
        if cancel is not None and cancel.is_set():
            raise CancelledError
        return frame, origin
