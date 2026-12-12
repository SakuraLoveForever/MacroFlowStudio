"""微端客户端窗口工具：附属窗口隐藏、客户区尺寸锁定、后台保活、补丁状态检查。

行为来源是本地样本 傻傻居居老棉裤 1.16（MFC 启动器 + version.dll 代理载荷）里可观测到的
四个开关，逐项对应见 docs/ssjj-laomianku-analysis-2026-11-21.md：

* 屏蔽外置聊天框 -> MicroClientWindowTools.hide_auxiliary（含独立进程 AirAloneChat.exe）
* 深度模式恢复原始分辨率 -> MicroClientWindowTools.lock_client_size
* 防止微端后台 6 秒关闭 -> MicroClientWindowTools.keepalive_tick
* 安装/解除补丁 -> patch_inventory（只读记录，不改文件）

样本把逻辑写进注入 CEF 进程的代理 DLL；本项目只移植窗口与文件层面等价、可以离线断言的
部分。决策函数都是纯函数，Win32 调用集中在 Win32WindowSource 后面，测试整体替换即可。
"""
from __future__ import annotations

import ctypes
import hashlib
import time
from contextlib import ExitStack
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path


MICROCLIENT_PROCESSES = ("microclient.exe",)
"""微端宿主进程名（小写比较），主窗口只在这个进程里找。"""

CHAT_PROCESSES = ("airalonechat.exe",)
"""外置聊天框的独立进程：微端启动后由「微端目录/chat/AirAloneChat.exe」单独跑，
只按微端进程名筛会一个窗口都找不到。"""

CHAT_WINDOW_CLASSES = ("apolloruntimecontentwindow",)
"""聊天框进程里真正画界面的 Flash AIR 窗口类；同进程还有 Messaging/Msg 这类
AIR 框架内部窗口，不能碰。"""

LOBBY_PROCESSES = ("airlobbypreloader.exe",)
"""大厅画面进程：右侧按钮条画在它的窗口里，定位居中状态要用到。"""

AUXILIARY_PROCESSES = MICROCLIENT_PROCESSES + CHAT_PROCESSES + LOBBY_PROCESSES
"""可能带附属窗口的进程。"""

MAIN_WINDOW_CLASSES = ("ssjj_mainwnd",)
"""主窗口类名，仓库其它模块已按该类名识别微端主窗口。"""

DEFAULT_AUX_TITLE_KEYWORDS = ("聊天", "chat", "悬浮")
"""附属窗口标题/类名关键字。外置聊天框是样本里点名要隐藏的遮挡窗口。"""

MIN_AUX_AREA = 60 * 60

SIDEBAR_TOLERANCE = 40
"""大厅画面窗口偏离居中多少像素才算「右侧按钮条还占着位置」。"""

RAIL_WIDTH_RATIO = 0.0762
"""按钮条宽度占画面窗口宽度的比例（实测 156 / 2048）。"""

RAIL_BUTTON_Y_RATIO = 0.1554
"""按钮条里「聊天」那一行的纵向位置（实测 202 / 1300）。"""

STRUCTURAL_CLASSES = ("cefbrowserwindow", "chrome_widgetwin_0", "chrome_widgetwin_1",
                      "chrome_renderwidgethosthwnd", "ime", "msctfime ui", "default ime",
                      "csettingdialog")
"""主窗口的骨架子窗口：CEF 宿主、输入法、设置对话框。

微端 1.0.1.477 把 CEF 与 Flash AIR 内容都挂在主窗口下面，遮住整块客户区；把这些窗口
当附属窗口藏掉只会让游戏变成一片空白，所以即使标题里带「聊天」也必须跳过。
"""

STRUCTURAL_CLASS_PREFIXES = ("chrome_", "base_power", "gdi+", "tray_icon", "msctfime", "ime")
"""同上，按前缀匹配的类名（Chrome_RenderWidgetHostHWND 等）。"""

DEFAULT_KEEPALIVE_INTERVAL_MS = 2000.0

KEEPALIVE_ACTIVATE = "activate_app"
KEEPALIVE_REShow = "reshow"
KEEPALIVE_RESTORE = "restore"

PATCH_PROXY_NAMES = ("version.dll",)
SECONDARY_PATCH_NAMES = ("d3d9.dll", "winmm.dll", "dbghelp.dll")


def _norm(text) -> str:
    return str(text or "").strip().casefold()


@dataclass(frozen=True)
class WindowSnapshot:
    """One top-level window as observed at one moment."""

    hwnd: int
    title: str
    class_name: str
    process_name: str
    visible: bool
    minimized: bool
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    client_size: tuple[int, int] = (0, 0)
    depth: int = 0
    """0 = 桌面顶层窗口；1 = 挂在某个顶层窗口下面的附属窗口。"""

    @property
    def area(self) -> int:
        width, height = self.client_size
        return max(0, int(width)) * max(0, int(height))


def process_name(path) -> str:
    """Return the lower-case image name for a process path or bare name."""
    text = str(path or "").strip().replace("/", "\\")
    if not text:
        return ""
    return _norm(text.rsplit("\\", 1)[-1])


def is_target_window(window: WindowSnapshot, processes=MICROCLIENT_PROCESSES) -> bool:
    wanted = {_norm(name) for name in processes}
    return bool(window) and process_name(window.process_name) in wanted


def is_structural_window(window) -> bool:
    """主窗口自带的骨架子窗口（CEF 宿主、Flash AIR 内容、输入法、设置框）。"""
    class_name = _norm(getattr(window, "class_name", ""))
    if not class_name:
        return False
    if class_name in STRUCTURAL_CLASSES:
        return True
    return any(class_name.startswith(prefix) for prefix in STRUCTURAL_CLASS_PREFIXES)


def main_window(windows, processes=MICROCLIENT_PROCESSES) -> WindowSnapshot | None:
    """Pick the 微端 主窗口：已知类名优先，其次客户区面积最大的可见窗口。"""
    candidates = [window for window in windows
                  if is_target_window(window, processes) and window.visible
                  and not int(getattr(window, "depth", 0))]
    preferred = [window for window in candidates
                 if _norm(window.class_name) in MAIN_WINDOW_CLASSES]
    pool = preferred or candidates
    return max(pool, key=lambda window: (window.area, window.hwnd), default=None)


def auxiliary_windows(windows, processes=AUXILIARY_PROCESSES, *,
                      main_hwnd: int | None = None,
                      main_processes=MICROCLIENT_PROCESSES,
                      chat_processes=CHAT_PROCESSES,
                      title_keywords=DEFAULT_AUX_TITLE_KEYWORDS,
                      min_area: int = MIN_AUX_AREA) -> list[WindowSnapshot]:
    """选出应当隐藏的附属窗口；主窗口、骨架子窗口和过小的提示窗一律不碰。

    两种命中方式：聊天框进程里的 AIR 窗口（标题常常是空的，只能靠进程 + 类名认），
    以及候选进程里标题/类名带「聊天 / chat / 悬浮」的窗口。
    """
    owner = main_hwnd
    if owner is None:
        picked = main_window(windows, main_processes)
        owner = picked.hwnd if picked is not None else None
    keywords = tuple(_norm(keyword) for keyword in title_keywords if _norm(keyword))
    result = []
    for window in windows:
        if not is_target_window(window, processes) or not window.visible:
            continue
        if owner is not None and int(window.hwnd) == int(owner):
            continue
        if window.minimized or window.area < int(min_area):
            continue
        if int(getattr(window, "depth", 0)) and is_structural_window(window):
            continue
        label = f"{window.title} {window.class_name}".casefold()
        chat_host = (process_name(window.process_name) in {_norm(name) for name in chat_processes}
                     and _norm(window.class_name) in CHAT_WINDOW_CLASSES)
        if not chat_host and keywords and not any(keyword in label for keyword in keywords):
            continue
        result.append(window)
    return sorted(result, key=lambda window: (-window.area, window.hwnd))


def is_sidebar_expanded(air_rect, client_rect) -> bool:
    """大厅画面窗口没居中，就说明右侧按钮条还占着位置。"""
    if air_rect is None or client_rect is None:
        return False
    air_x, _air_y, air_width, _air_h = (int(value) for value in air_rect)
    client_x, _client_y, client_width, _client_h = (int(value) for value in client_rect)
    expected = client_x + (client_width - air_width) / 2.0
    return abs(air_x - expected) > SIDEBAR_TOLERANCE


def chat_button_point(window: WindowSnapshot) -> tuple[int, int]:
    """按钮条里「聊天」那一行在画面窗口客户区里的坐标（贴右边缘）。"""
    width, height = (int(value) for value in window.client_size)
    strip = max(1, int(round(width * RAIL_WIDTH_RATIO)))
    return max(0, width - strip // 2), int(round(height * RAIL_BUTTON_Y_RATIO))


def client_frame_rect(window: WindowSnapshot,
                      target_size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    """Return the outer rect that produces target_size client pixels.

    None means the window already matches, or the observation is unusable.
    """
    try:
        target_width, target_height = (int(target_size[0]), int(target_size[1]))
    except (TypeError, ValueError, IndexError):
        return None
    if target_width <= 0 or target_height <= 0:
        return None
    client_width, client_height = (int(window.client_size[0]), int(window.client_size[1]))
    rect_x, rect_y, rect_width, rect_height = (int(value) for value in window.rect)
    if client_width <= 0 or client_height <= 0 or rect_width <= 0 or rect_height <= 0:
        return None
    if client_width == target_width and client_height == target_height:
        return None
    frame_width = max(0, rect_width - client_width)
    frame_height = max(0, rect_height - client_height)
    return (rect_x, rect_y, target_width + frame_width, target_height + frame_height)


def keepalive_plan(window: WindowSnapshot | None, *, foreground: bool,
                   elapsed_ms: float, interval_ms: float = DEFAULT_KEEPALIVE_INTERVAL_MS,
                   restore_minimized: bool = False, hidden: bool = False) -> str | None:
    """Decide the least intrusive keep-alive action for one observation."""
    if window is None or not window.visible or elapsed_ms < interval_ms:
        return None
    if window.minimized:
        return KEEPALIVE_RESTORE if restore_minimized else None
    if hidden:
        return KEEPALIVE_REShow
    if foreground:
        return None
    return KEEPALIVE_ACTIVATE


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _system32_version_dll() -> Path | None:
    import os

    root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(root) / "System32" / "version.dll"
    return candidate if candidate.is_file() else None


def patch_inventory(directory, *, names=PATCH_PROXY_NAMES,
                    secondary_names=SECONDARY_PATCH_NAMES) -> list[dict]:
    """Record proxy-patch files without touching them.

    同名的 version.dll 存在、并且大小/哈希与 System32 原件不同，就是代理补丁装上（或换过
    版本）的状态；旁边有 .bak/.old 备份说明有人做过解除补丁的准备。
    """
    folder = Path(directory) if directory else None
    entries: list[dict] = []
    if folder is None or not folder.is_dir():
        return entries
    system = _system32_version_dll()
    system_hash = _sha256(system) if system is not None else ""
    proxy_names = {item.casefold() for item in names}
    for name in tuple(names) + tuple(secondary_names):
        path = folder / name
        if not path.is_file():
            continue
        try:
            stat = path.stat()
            digest = _sha256(path)
        except OSError:
            continue
        backup = next((sibling for sibling in (folder / f"{name}.bak",
                                               folder / f"{name}.old",
                                               folder / f"{name}_backup.dll")
                       if sibling.is_file()), None)
        entries.append({
            "name": name,
            "path": str(path),
            "size": int(stat.st_size),
            "modified": float(stat.st_mtime),
            "sha256": digest,
            "backup": str(backup) if backup is not None else "",
            "system_match": bool(system_hash) and digest == system_hash,
            "proxy": name.casefold() in proxy_names,
        })
    return entries


class Win32WindowSource:
    """Thin ctypes facade over the top-level window API.

    真实调用全部集中在这里；测试用同形状的假对象替换即可，不需要打开任何窗口。
    """

    def __init__(self):
        from macroflow.input.wininput import user32, kernel32  # local import keeps tests headless

        self._user32 = user32
        self._kernel32 = kernel32
        self._callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def snapshots(self, processes=AUXILIARY_PROCESSES) -> list[WindowSnapshot]:
        from macroflow.input.wininput import (
            PROCESS_QUERY_LIMITED_INFORMATION, _query_process_image_path,
        )

        with ExitStack() as process_handles:
            process_paths = {}
            kernel32 = self._kernel32

            def image_path(process_id):
                known = process_paths.get(process_id)
                if known is not None:
                    return known
                handle = kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
                if not handle:
                    return ""
                with ExitStack() as pending:
                    pending.callback(kernel32.CloseHandle, handle)
                    path = _query_process_image_path(handle)
                    if path:
                        # Retain the process object so its PID cannot be reused
                        # while this snapshot memo refers to its image.
                        process_handles.callback(pending.pop_all().close)
                        process_paths[process_id] = path
                    return path

            wanted = {_norm(name) for name in processes}
            found: list[WindowSnapshot] = []
            user32 = self._user32

            def observe(hwnd, depth):
                process_id = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
                if not process_id.value:
                    return None
                image = process_name(image_path(int(process_id.value)))
                if image not in wanted:
                    return None
                class_buffer = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, class_buffer, len(class_buffer))
                length = user32.GetWindowTextLengthW(hwnd)
                title_buffer = ctypes.create_unicode_buffer(max(1, length + 1))
                user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
                rect = wintypes.RECT()
                client = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                user32.GetClientRect(hwnd, ctypes.byref(client))
                return WindowSnapshot(
                    hwnd=int(hwnd),
                    title=title_buffer.value,
                    class_name=class_buffer.value,
                    process_name=image,
                    visible=bool(user32.IsWindowVisible(hwnd)),
                    minimized=bool(user32.IsIconic(hwnd)),
                    rect=(int(rect.left), int(rect.top),
                          int(rect.right - rect.left), int(rect.bottom - rect.top)),
                    client_size=(int(client.right - client.left), int(client.bottom - client.top)),
                    depth=depth,
                )

            tops: list[int] = []

            def collect_top(hwnd, _lparam):
                window = observe(hwnd, 0)
                if window is not None:
                    found.append(window)
                    if window.visible:
                        tops.append(int(hwnd))
                return True

            user32.EnumWindows(self._callback(collect_top), 0)

            # 外置聊天框（AirAloneChat.exe 的 Apollo 窗口）挂在主窗口下面，EnumWindows 看不到，
            # 必须再走一遍可见顶层窗口的子孙窗口。
            seen = {window.hwnd for window in found}

            def collect_child(hwnd, _lparam):
                if int(hwnd) in seen:
                    return True
                window = observe(hwnd, 1)
                if window is not None:
                    seen.add(int(hwnd))
                    found.append(window)
                return True

            child_callback = self._callback(collect_child)
            for hwnd in tops:
                user32.EnumChildWindows(wintypes.HWND(hwnd), child_callback, 0)
            return found

    def hide(self, hwnd: int) -> bool:
        handle = wintypes.HWND(int(hwnd))
        self._user32.ShowWindow(handle, 0)  # SW_HIDE
        return not bool(self._user32.IsWindowVisible(handle))

    def show(self, hwnd: int) -> bool:
        handle = wintypes.HWND(int(hwnd))
        self._user32.ShowWindow(handle, 4)  # SW_SHOWNOACTIVATE，不抢前台
        return bool(self._user32.IsWindowVisible(handle))

    def restore(self, hwnd: int) -> bool:
        self._user32.ShowWindowAsync(wintypes.HWND(int(hwnd)), 9)  # SW_RESTORE
        return True

    def maximize(self, hwnd: int) -> bool:
        """Restore then maximize; used when we have no记录 of the original geometry."""
        handle = wintypes.HWND(int(hwnd))
        self._user32.ShowWindow(handle, 9)   # SW_RESTORE
        self._user32.ShowWindow(handle, 3)   # SW_MAXIMIZE
        return True

    def move(self, hwnd: int, rect: tuple[int, int, int, int]) -> bool:
        x, y, width, height = (int(value) for value in rect)
        return bool(self._user32.MoveWindow(wintypes.HWND(int(hwnd)), x, y, width, height, True))

    def foreground(self, hwnd: int) -> bool:
        foreground = int(self._user32.GetForegroundWindow() or 0)
        if foreground and foreground == int(hwnd):
            return True
        target_process = wintypes.DWORD()
        foreground_process = wintypes.DWORD()
        if foreground:
            self._user32.GetWindowThreadProcessId(wintypes.HWND(foreground),
                                                  ctypes.byref(foreground_process))
        self._user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)),
                                              ctypes.byref(target_process))
        return bool(target_process.value and target_process.value == foreground_process.value)

    def process_path(self, hwnd: int) -> str:
        from macroflow.input.wininput import get_process_image_path

        process_id = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(process_id))
        return get_process_image_path(int(process_id.value)) if process_id.value else ""


    def post_click(self, hwnd: int, x: int, y: int) -> bool:
        """Post a left click into another window without moving the cursor."""
        user32 = self._user32
        handle = wintypes.HWND(int(hwnd))
        point = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)
        user32.PostMessageW(handle, 0x0200, 0, point)              # WM_MOUSEMOVE
        down = user32.PostMessageW(handle, 0x0201, 0x0001, point)  # WM_LBUTTONDOWN
        up = user32.PostMessageW(handle, 0x0202, 0, point)         # WM_LBUTTONUP
        return bool(down or up)

    def post_activate(self, hwnd: int) -> bool:
        """Tell the window it is the active application without stealing focus."""
        handle = wintypes.HWND(int(hwnd))
        posted = self._user32.PostMessageW(handle, 0x001C, 1, 0)  # WM_ACTIVATEAPP, TRUE
        posted = self._user32.PostMessageW(handle, 0x0006, 1, 0) or posted  # WM_ACTIVATE, WA_ACTIVE
        return bool(posted)


@dataclass
class MicroClientWindowTools:
    """Stateful helper used by the plugin card and by workflows."""

    source: object = field(default_factory=Win32WindowSource)
    processes: tuple[str, ...] = MICROCLIENT_PROCESSES
    auxiliary_processes: tuple[str, ...] = AUXILIARY_PROCESSES
    title_keywords: tuple[str, ...] = DEFAULT_AUX_TITLE_KEYWORDS
    target_size: tuple[int, int] | None = None
    interval_ms: float = DEFAULT_KEEPALIVE_INTERVAL_MS
    restore_minimized: bool = False
    hidden: list[int] = field(default_factory=list)
    _last_keepalive: float = 0.0

    def snapshot(self) -> list[WindowSnapshot]:
        return list(self.source.snapshots(self.auxiliary_processes))

    def main(self, windows=None) -> WindowSnapshot | None:
        return main_window(self.snapshot() if windows is None else windows, self.processes)

    def hide_auxiliary(self, windows=None) -> list[WindowSnapshot]:
        windows = self.snapshot() if windows is None else list(windows)
        targets = auxiliary_windows(windows, self.auxiliary_processes,
                                   main_processes=self.processes,
                                   title_keywords=self.title_keywords)
        hidden = []
        for window in targets:
            if self.source.hide(window.hwnd):
                hidden.append(window)
                if window.hwnd not in self.hidden:
                    self.hidden.append(int(window.hwnd))
        return hidden

    def restore_hidden(self) -> int:
        restored = 0
        for hwnd in list(self.hidden):
            if self.source.show(hwnd):
                restored += 1
            self.hidden.remove(hwnd)
        return restored

    def lock_client_size(self, target_size=None) -> dict:
        size = target_size or self.target_size
        if not size:
            return {"changed": False, "reason": "未设置目标分辨率"}
        window = self.main()
        if window is None:
            return {"changed": False, "reason": "微端主窗口未找到"}
        rect = client_frame_rect(window, size)
        if rect is None:
            return {"changed": False, "reason": "客户区已是目标尺寸", "hwnd": window.hwnd}
        moved = bool(self.source.move(window.hwnd, rect))
        return {"changed": moved, "hwnd": window.hwnd, "rect": rect,
                "before": window.client_size, "target": (int(size[0]), int(size[1]))}

    def keepalive_tick(self, *, now: float | None = None, force: bool = False) -> str | None:
        moment = time.monotonic() if now is None else float(now)
        elapsed = float("inf") if force else (moment - self._last_keepalive) * 1000.0
        window = self.main()
        if window is None:
            return None
        action = keepalive_plan(
            window, foreground=bool(self.source.foreground(window.hwnd)),
            elapsed_ms=elapsed, interval_ms=self.interval_ms,
            restore_minimized=self.restore_minimized,
            hidden=window.hwnd in self.hidden,
        )
        if action == KEEPALIVE_ACTIVATE:
            self.source.post_activate(window.hwnd)
        elif action == KEEPALIVE_REShow:
            self.source.show(window.hwnd)
        elif action == KEEPALIVE_RESTORE:
            self.source.restore(window.hwnd)
        if action:
            self._last_keepalive = moment
        return action
