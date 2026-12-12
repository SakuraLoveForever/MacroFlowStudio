"""Keep SSJJ's automatic foreground changes from interrupting other windows."""
import ctypes
from ctypes import wintypes
from pathlib import PureWindowsPath

from . import wininput


GAME_FOCUS_KEY = 'game_windows_no_focus'
GAME_PROCESSES = frozenset({
    'microclient.exe', 'microclient64.exe', 'wdlauncher.exe', 'wdlauncher64.exe',
    'hd_wdlauncher.exe', 'airlobbypreloader.exe', 'unitylobby.exe',
    'ssjj_battleclient_unity.exe', 'airalonechat.exe', 'ssjjlauncher.exe',
})
_enabled = False
_EVENT_FOREGROUND = 0x0003
_WINEVENT_OUTOFCONTEXT = 0x0000
_WinEventProc = ctypes.WINFUNCTYPE(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
    wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
)
wininput.user32.SetWinEventHook.argtypes = [
    wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, _WinEventProc,
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
]
wininput.user32.SetWinEventHook.restype = wintypes.HANDLE
wininput.user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
wininput.user32.UnhookWinEvent.restype = wintypes.BOOL


def set_game_focus_protection(enabled):
    global _enabled
    _enabled = bool(enabled)


def game_focus_protection_enabled():
    return _enabled


def window_identity(hwnd):
    if not hwnd or not wininput.is_window(hwnd):
        return None
    pid = wintypes.DWORD()
    wininput.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    path = wininput.get_process_image_path(pid.value)
    return (int(hwnd), pid.value, path.casefold()) if pid.value and path else None


def is_game_identity(identity):
    return identity is not None and PureWindowsPath(identity[2]).name in GAME_PROCESSES


def is_game_window(hwnd):
    return is_game_identity(window_identity(hwnd))


def blocks_game_activation(hwnd):
    return _enabled and is_game_window(hwnd)


class GameWindowFocusGuard:
    """Install on the UI thread so Windows delivers events through its message loop."""

    def __init__(self, *, suspended=lambda: False):
        self._suspended = suspended
        self._hook = None
        self._previous = None
        self._callback = _WinEventProc(self._foreground_changed)

    def set_enabled(self, enabled):
        if bool(enabled) == bool(self._hook):
            set_game_focus_protection(enabled)
            return
        if not enabled:
            self.close()
            return
        current = window_identity(int(wininput.user32.GetForegroundWindow() or 0))
        self._previous = current if current is not None and not is_game_identity(current) else None
        hook = wininput.user32.SetWinEventHook(
            _EVENT_FOREGROUND, _EVENT_FOREGROUND, None, self._callback, 0, 0,
            _WINEVENT_OUTOFCONTEXT,
        )
        if not hook:
            raise ctypes.WinError()
        self._hook = hook
        set_game_focus_protection(True)

    def _foreground_changed(self, _hook, _event, hwnd, _object, _child, _thread, _time):
        if not self._hook or int(_hook or 0) != int(self._hook) or not hwnd:
            return
        # An event can be queued after the user has already selected a different app.
        current = int(wininput.user32.GetForegroundWindow() or 0)
        if current != int(hwnd):
            return
        identity = window_identity(current)
        if identity is None:
            return
        if not is_game_identity(identity):
            self._previous = identity
            return
        if self._suspended() or self._previous is None:
            return
        previous = self._previous
        if window_identity(previous[0]) != previous:
            self._previous = None
            return
        if wininput.user32.IsIconic(wintypes.HWND(previous[0])):
            return
        if int(wininput.user32.GetForegroundWindow() or 0) == current:
            wininput.user32.SetForegroundWindow(wintypes.HWND(previous[0]))

    def close(self):
        if self._hook:
            wininput.user32.UnhookWinEvent(self._hook)
            self._hook = None
        self._previous = None
        set_game_focus_protection(False)
