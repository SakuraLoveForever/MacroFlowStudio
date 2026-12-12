"""常驻关闭微端的「显示比例被放大」提示框（含诊断）。

提示框是客户端自己弹的原生对话框：标题 Warning，正文「经检测您的操作系统显示比例被放大到
150%…」，按钮「确定」。这里每 0.4 秒扫一遍：

1. 读取窗口子孙控件文本，逐条完整匹配 lobby_popup_windows 的缩放正文正则；
   登录错误、退出确认、空正文和读取失败的窗口原样保留，标题不作为关闭依据；
2. 关闭动作逐级升级：WM_CLOSE → 点「确定」按钮（BM_CLICK，不动鼠标）→ WM_COMMAND(IDOK) →
   WM_COMMAND(IDCANCEL)。

所有 Win32 访问都收在函数里，lister/matcher/closer 可注入，测试不开真窗口。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

from .lobby_popup_windows import _SCALING_WARNING
from macroflow.input.wininput import get_window_info, user32


CLIENT_PROCESSES = ("microclient.exe", "microclient64.exe", "wdlauncher.exe",
                    "hd_wdlauncher.exe", "wdlauncher64.exe", "airlobbypreloader.exe",
                    "4399gamebox.exe", "ssjjlauncher.exe", "ssjj.exe")
CLIENT_PATH_HINTS = ("wooduan", "4399", "microclient", "wdlauncher", "airlobby", "ssjj")
DIALOG_CLASSES = ("#32770", "CNoticeDialog", "CAnnoinceDialog", "TaskDialog")
DIALOG_TITLES = ("warning", "提示", "警告")
CONFIRM_TEXTS = ("确定", "确认", "ok", "是(&y)")

WM_CLOSE = 0x0010
WM_GETTEXT = 0x000D
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
IDOK = 1
IDCANCEL = 2
_SMTO_BLOCK = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
_SMTO_ERRORONEXIT = 0x0020

_ARGTYPES_READY = False


def _ready_argtypes():
    global _ARGTYPES_READY
    if _ARGTYPES_READY:
        return
    user32.EnumChildWindows.argtypes = (wintypes.HWND,
                                        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
                                        wintypes.LPARAM)
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.PostMessageW.restype = wintypes.BOOL
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    _ARGTYPES_READY = True


def process_name(path) -> str:
    text = str(path or "").strip().replace("/", "\\").rsplit("\\", 1)[-1]
    return text.casefold()


def is_client_window(window, processes=CLIENT_PROCESSES) -> bool:
    path = str(getattr(window, "process_path", "") or getattr(window, "process_name", "") or "")
    name = process_name(path)
    if name in {str(item).casefold() for item in processes}:
        return True
    lowered = path.casefold()
    return any(hint in lowered for hint in CLIENT_PATH_HINTS)


def dialog_candidates(windows, processes=CLIENT_PROCESSES):
    """所有像对话框的顶层窗口：先按类名/标题收窄，进程归属留给 match_reason 判。

    提示框未必由 MicroClient.exe 弹出（启动器、4399 盒子都可能弹），所以这里不按进程过滤；
    真正的关闭判据是完整缩放正文，候选窗口的标题与类名只用于收窄扫描。
    """
    result = []
    for window in windows:
        class_name = str(getattr(window, "class_name", "") or "")
        title = str(getattr(window, "title", "") or "")
        if class_name in DIALOG_CLASSES or title.casefold() in DIALOG_TITLES:
            result.append(window)
    return result


def read_window_texts(hwnd, limit=64) -> list[tuple[str, str]]:
    """Read every descendant control text; works across processes for classic controls."""
    _ready_argtypes()
    texts: list[tuple[str, str]] = []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(child, _param):
        info = get_window_info(int(child))
        buffer = ctypes.create_unicode_buffer(512)
        count = ctypes.c_size_t()
        flags = _SMTO_BLOCK | _SMTO_ABORTIFHUNG | _SMTO_ERRORONEXIT
        if user32.SendMessageTimeoutW(wintypes.HWND(int(child)), WM_GETTEXT, len(buffer), buffer,
                                      flags, 50, ctypes.byref(count)) and buffer.value:
            texts.append((info.class_name if info else "", buffer.value))
        return True

    try:
        user32.EnumChildWindows(wintypes.HWND(int(hwnd)), callback(collect), 0)
    except OSError:
        return texts
    return texts[:limit]


def text_matches(texts) -> bool:
    return any(_SCALING_WARNING.fullmatch("".join(str(text).split())) for _cls, text in texts)


def match_reason(window, reader=None) -> str:
    """Return "" when the window is not a scaling warning, else why it matched."""
    read = reader or read_window_texts
    try:
        texts = read(window.hwnd)
    except OSError:
        texts = []
    if text_matches(texts):
        return "text"
    return ""


def candidate_summary(window) -> dict:
    """Diagnostic row: who owns the dialog and why it would (not) be closed."""
    texts = read_window_texts(window.hwnd)
    return {
        "hwnd": int(window.hwnd),
        "title": window.title,
        "class": window.class_name,
        "process": getattr(window, "process_path", "") or getattr(window, "process_name", ""),
        "client": is_client_window(window),
        "texts": [f"{cls}:{text}" for cls, text in texts],
        "reason": "text" if text_matches(texts) else "",
    }


def is_scaling_warning(window) -> bool:
    return bool(match_reason(window))


def _wait_gone(hwnd, seconds=0.25) -> bool:
    _ready_argtypes()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not user32.IsWindow(wintypes.HWND(int(hwnd))):
            return True
        time.sleep(0.03)
    return not bool(user32.IsWindow(wintypes.HWND(int(hwnd))))


def escalate_close(hwnd, *, post, wait_gone, find_confirm_button) -> str:
    """Try progressively stronger ways to dismiss the dialog; returns the method used."""
    post(hwnd, WM_CLOSE, 0, 0)
    if wait_gone(hwnd, 0.2):
        return "close"
    button = find_confirm_button(hwnd)
    if button:
        post(button, BM_CLICK, 0, 0)
        if wait_gone(hwnd, 0.25):
            return "click"
    post(hwnd, WM_COMMAND, IDOK, 0)
    if wait_gone(hwnd, 0.2):
        return "command-ok"
    post(hwnd, WM_COMMAND, IDCANCEL, 0)
    return "command-cancel"


def _post(hwnd, message, wparam, lparam):
    return bool(user32.PostMessageW(wintypes.HWND(int(hwnd)), message, wparam, lparam))


def _find_confirm_button(hwnd) -> int:
    buttons = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found = {"hwnd": 0}

    def collect(child, _param):
        info = get_window_info(int(child))
        if info and info.class_name.casefold() == "button":
            buffer = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(wintypes.HWND(int(child)), buffer, 128)
            if buffer.value.strip().casefold() in {item.casefold() for item in CONFIRM_TEXTS}:
                found["hwnd"] = int(child)
                return False
        return True

    user32.EnumChildWindows(wintypes.HWND(int(hwnd)), buttons(collect), 0)
    return int(found["hwnd"])


def close_window(hwnd) -> str:
    """Escalate until the dialog is gone; returns the method that worked."""
    _ready_argtypes()
    return escalate_close(hwnd, post=_post, wait_gone=_wait_gone,
                          find_confirm_button=_find_confirm_button)


def _list_candidates(processes=CLIENT_PROCESSES):
    from macroflow.input.wininput import enum_windows

    return dialog_candidates(enum_windows(), processes)


def probe(processes=CLIENT_PROCESSES) -> dict:
    """Diagnostics: every dialog-like window, its owner and why it would be closed."""
    rows = [candidate_summary(window) for window in _list_candidates(processes)]
    return {"candidates": len(rows), "rows": rows}


class ScalingWarningGuard:
    """Poll client dialogs and close the DPI-warning one."""

    def __init__(self, *, lister=None, matcher=None, closer=None, processes=CLIENT_PROCESSES,
                 poll_seconds=0.4):
        self._lister = lister or (lambda: _list_candidates(processes))
        self._matcher = matcher or match_reason
        self._closer = closer or close_window
        self.poll_seconds = float(poll_seconds)
        self.closed = 0
        self.last_closed = 0.0
        self.last_error = ""
        self.last_reason = ""
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def start(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="MacroFlowScalingGuard", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> bool:
        with self._lock:
            self._stop.set()
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        return True

    def step_once(self) -> list[int]:
        """Close every matching dialog once; returns the hwnds that were closed."""
        closed = []
        try:
            candidates = list(self._lister())
        except OSError as exc:
            self.last_error = str(exc)
            return closed
        for window in candidates:
            try:
                reason = self._matcher(window)
            except OSError:
                continue
            if not reason:
                continue
            method = self._closer(window.hwnd)
            if method:
                closed.append(int(window.hwnd))
                self.last_reason = f"{reason}/{method}"
        if closed:
            self.closed += len(closed)
            self.last_closed = time.time()
        return closed

    def _loop(self):
        while not self._stop.is_set():
            self.step_once()
            self._stop.wait(self.poll_seconds)

    def snapshot(self) -> dict:
        return {"running": self.running, "closed": self.closed, "last_closed": self.last_closed,
                "last_error": self.last_error, "last_reason": self.last_reason}
