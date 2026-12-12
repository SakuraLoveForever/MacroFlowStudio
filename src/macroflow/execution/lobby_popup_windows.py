"""Close recognized native notices owned by the selected game session."""
import ctypes
from ctypes import wintypes
from pathlib import Path, PureWindowsPath
import re

import psutil

from .adventure_bridge import GameRuntimeFailure

_SCALING_WARNING = re.compile(
    r'经检测您的操作系统显示比例被放大到[0-9]+[%％][，,]'
    r'请修改操作系统显示比例为100[%％]或者125[%％]后[，,]'
    r'注销或重启电脑[，,]如仍有问题请?联系4399咨询解决[。.]'
)
_SCALING_WARNING_IMAGES = (
    'WDlauncher.exe', 'HD_WDlauncher.exe', 'MicroClient64/MicroClient.exe', 'Lobby/AirLobbyPreloader.exe',
)
SCALING_WARNING_PROCESS_NAMES = frozenset(Path(image).name.casefold() for image in _SCALING_WARNING_IMAGES)
_SMTO_ERRORONEXIT = 0x0020


def scaling_warning_paths(directory):
    if isinstance(directory, Path) and directory.is_absolute():
        return {directory / image for image in _SCALING_WARNING_IMAGES}
    return set()


def scaling_warning_owners(paths, processes):
    owners = {}
    if paths:
        for process in processes:
            try:
                if process is not None and process.is_running():
                    path = Path(process.exe()).resolve()
                    if path in paths:
                        owners[process.pid] = process, path
            except (OSError, psutil.Error):
                continue
    return owners


def _has_scaling_warning_text(hwnd, pid, interrupted):
    import win32con
    import win32gui
    import win32process
    from macroflow.input.wininput import user32

    send = user32.SendMessageTimeoutW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    send.restype = ctypes.c_ssize_t
    child = 0
    for _ in range(8):
        if interrupted():
            return False
        child = win32gui.FindWindowEx(hwnd, child, 'Static', None)
        if not child:
            return False
        if not user32.IsWindowVisible(child) or win32process.GetWindowThreadProcessId(child)[1] != pid:
            continue
        # GetWindowText cannot read a control in a different process.
        text = ctypes.create_unicode_buffer(512)
        count = ctypes.c_size_t()
        flags = win32con.SMTO_BLOCK | win32con.SMTO_ABORTIFHUNG | _SMTO_ERRORONEXIT
        if (send(child, win32con.WM_GETTEXT, len(text), text, flags, 50, ctypes.byref(count))
                and 0 < count.value < len(text) - 1
                and _SCALING_WARNING.fullmatch(''.join(text.value.split()))):
            return True
    return False


def _post_scaling_warning_close(owners, desktop, interrupted):
    """Return the queued HWND or indicate that a verified warning is still open."""
    import pywintypes
    import win32con
    import win32process
    from macroflow.input.wininput import get_window_info, user32
    from .adventure_recovery import _windows_for

    if not owners or interrupted():
        return None, False

    def matches(hwnd, path):
        if not user32.IsWindowVisible(hwnd) or user32.GetAncestor(hwnd, win32con.GA_ROOT) != hwnd:
            return False
        info = get_window_info(hwnd)
        return (info is not None and info.class_name == '#32770' and info.title == 'Warning'
                and info.process_path and Path(info.process_path).resolve() == path)

    try:
        windows = _windows_for(owners.keys(), desktop)
    except (OSError, RuntimeError):
        return None, False  # An unreadable desktop cannot establish ownership.
    close_unqueued = False
    for hwnd, pid in windows.items():
        if interrupted():
            break
        process, path = owners[pid]
        try:
            if not matches(hwnd, path) or not process.is_running():
                continue
            thread, current_pid = win32process.GetWindowThreadProcessId(hwnd)
            if current_pid != pid or not _has_scaling_warning_text(hwnd, pid, interrupted):
                continue
            if (matches(hwnd, path) and process.is_running()
                    and tuple(win32process.GetWindowThreadProcessId(hwnd)) == (thread, pid)
                    and not interrupted()):
                close_unqueued = True
                if user32.PostMessageW(hwnd, win32con.WM_CLOSE, 0, 0):
                    return hwnd, False
        except (OSError, psutil.Error, pywintypes.error):
            continue  # The owner or HWND may disappear during the read.
    return None, close_unqueued


class ScalingWarningCloser:
    def __init__(self):
        self.pending = None
        self.close_unqueued = False

    def step(self, owners, desktop, interrupted):
        from macroflow.input.wininput import user32

        if self.pending is None:
            self.pending, self.close_unqueued = _post_scaling_warning_close(owners, desktop, interrupted)
        return self.pending is not None and (
            not user32.IsWindow(self.pending) or not user32.IsWindowVisible(self.pending))


def _native_news_window(hwnd, path):
    from macroflow.input.wininput import get_window_info, user32

    info = get_window_info(hwnd)
    if (info is None or info.class_name not in ('CNoticeDialog', 'CAnnoinceDialog', 'CAirLinkDialog')
            or info.title != '提示' or not user32.IsWindowVisible(hwnd)
            or int(user32.GetAncestor(hwnd, 2) or 0) != hwnd
            or not info.process_path or Path(info.process_path).resolve() != path):
        return False
    owner = int(user32.GetWindow(hwnd, 4) or 0)
    owner_info = get_window_info(owner) if owner else None
    return not owner or (owner_info is not None and owner_info.class_name == 'SSJJ_MainWnd'
                         and owner_info.process_path and Path(owner_info.process_path).resolve() == path)


def dismiss_news_at_point(x, y, hwnd, stopped, wait):
    """Close a native notice first, or click its matched control through window messages."""
    import pywintypes
    import win32gui
    from contextlib import suppress
    from macroflow.input.game_window_focus import window_identity
    from macroflow.input.wininput import get_window_info, user32

    if stopped.is_set():
        raise InterruptedError('已停止资讯窗口后台操作')
    bound = get_window_info(hwnd) if hwnd else None
    bound_identity = window_identity(hwnd) if hwnd else None
    if hwnd and (bound is None or bound_identity is None):
        raise RuntimeError('资讯绑定窗口已失效')
    target = (win32gui.WindowFromPoint((int(x), int(y)))
              if bound is None or bound.class_name == 'SSJJ_MainWnd' else hwnd)
    info = get_window_info(target)
    while info is not None and info.class_name not in (
            'CNoticeDialog', 'CAnnoinceDialog', 'CAirLinkDialog', 'ApolloRuntimeContentWindow'):
        parent = win32gui.GetParent(info.hwnd)
        info = get_window_info(parent) if parent else None
    if info is None:
        raise RuntimeError('资讯识别位置没有可确认的游戏窗口')
    root = info.hwnd
    identity = window_identity(root)
    if identity is None or not info.process_path or not user32.IsWindowVisible(root):
        raise RuntimeError('资讯窗口已失效，等待重新识别')
    if bound is not None and (identity[1:] != bound_identity[1:]):
        raise RuntimeError('资讯识别窗口不属于绑定的游戏进程')
    image = PureWindowsPath(info.process_path).name.casefold()
    native = image in ('microclient.exe', 'microclient64.exe') and _native_news_window(
        root, Path(info.process_path).resolve())
    air = (image in ('airlobbypreloader.exe', 'unitylobby.exe')
           and info.class_name == 'ApolloRuntimeContentWindow')
    if not native and not air:
        raise RuntimeError('资讯识别位置未绑定独立资讯窗口或 AIR 内容窗口')
    local = win32gui.ScreenToClient(root, (int(x), int(y)))
    if not (0 <= local[0] < info.client_size[0] and 0 <= local[1] < info.client_size[1]):
        raise RuntimeError('资讯识别坐标超出游戏窗口客户区')
    if native:
        if user32.PostMessageW(root, 0x0010, 0, 0):
            wait(200)
            if not user32.IsWindow(root) or not user32.IsWindowVisible(root):
                return 'close'
    if stopped.is_set():
        raise InterruptedError('已停止资讯窗口后台操作')
    if window_identity(root) != identity:
        raise RuntimeError('资讯窗口身份已变化，等待重新识别')
    current = get_window_info(root)
    if current is None or current.window_rect != info.window_rect or current.client_size != info.client_size:
        raise RuntimeError('资讯窗口位置或尺寸已变化，等待重新识别')
    target = root
    while True:
        local = win32gui.ScreenToClient(target, (int(x), int(y)))
        child = win32gui.ChildWindowFromPointEx(target, local, 0x0001 | 0x0002 | 0x0004)
        if not child or child == target:
            break
        child_info = get_window_info(child)
        if (child_info is None or not child_info.process_path
                or Path(child_info.process_path).resolve() != Path(info.process_path).resolve()):
            raise RuntimeError('资讯控件进程已变化，等待重新识别')
        target = child
    target_identity = window_identity(target)
    if target_identity is None:
        raise RuntimeError('资讯点击控件已失效')
    position = (local[1] & 0xffff) << 16 | (local[0] & 0xffff)

    def deliver(message, keys):
        if window_identity(root) != identity or window_identity(target) != target_identity:
            raise RuntimeError('资讯点击窗口身份已变化')
        win32gui.SendMessageTimeout(target, message, keys, position, 0x22, 400)

    deliver(0x0200, 0)
    if stopped.is_set():
        raise InterruptedError('已停止资讯窗口后台操作')
    try:
        deliver(0x0201, 1)
        wait(50)
    except BaseException:
        with suppress(RuntimeError, OSError, pywintypes.error):
            deliver(0x0202, 0)
        raise
    else:
        deliver(0x0202, 0)
    return 'click'


class NewsPopupCloser:
    def __init__(self):
        self.attempts = {}

    def step(self, recovery, stopped, *, expired=lambda: False):
        from macroflow.input.wininput import user32
        from .adventure_recovery import _windows_for

        client = recovery.client
        if client is None or not client.is_running():
            raise GameRuntimeFailure('游戏客户端已退出，未关闭资讯窗口')
        path = Path(client.exe()).resolve()
        windows = _windows_for({client.pid}, recovery.desktop)
        # Enumeration can be incomplete. Retire a close request only after its
        # handle is invalid, so a later notice can safely reuse that handle.
        self.attempts = {hwnd: sent for hwnd, sent in self.attempts.items() if user32.IsWindow(hwnd)}
        for hwnd in windows:
            if not _native_news_window(hwnd, path):
                continue
            # Native notice/announcement dialogs are distinct from SSJJ_MainWnd
            # and AIR content (the client spells its class CAnnoinceDialog).
            # Never turn a generic “提示” title into permission to close a game.
            if stopped.is_set():
                raise InterruptedError('已停止弹窗清理')
            if expired():
                return False
            if self.attempts.get(hwnd):
                return True
            if not user32.PostMessageW(hwnd, 0x0010, 0, 0):
                raise GameRuntimeFailure('无法发送资讯窗口后台关闭消息')
            self.attempts[hwnd] = 1
            return True  # A later metadata scan, not WM_CLOSE delivery, confirms absence.
        return False
