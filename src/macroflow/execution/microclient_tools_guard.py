"""微端窗口/反检测的常驻守护：装好以后每轮自动整理窗口、保活、关缩放提示。

配置来自插件面板写下的扁平键（hide_auxiliary / lock_size / keepalive / target_size /
proxy_install / guard_* …）。窗口操作交给 MicroClientWindowTools，缩放提示交给
ScalingWarningGuard，补丁与 guard.ini 交给 anti_detect；三者都可注入，测试不需要真实窗口。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from . import anti_detect, dpi_compat
from . import microclient_window_tools
from .microclient_window_tools import MicroClientWindowTools, main_window as pick_main_window
from .scaling_warning_guard import ScalingWarningGuard


DEFAULT_TARGET_SIZE = (1920, 1080)
CLIENT_EXECUTABLES = ("MicroClient.exe", "MicroClient64.exe", "WDlauncher.exe", "HD_WDlauncher.exe")
# 这些是系统的消息/输入法窗口，不能拿来"恢复显示"
HIDDEN_SKIP_PREFIXES = ("IME", "MSCTFIME", "GDI+", "TRAY_ICON", "Chrome_SystemMessage", "Base_Power")
HIDDEN_SKIP_CLASSES = ("IME", "MSCTFIME UI", "Default IME", "CSettingDialog")

CHAT_PROCESS_NAME = "airalonechat.exe"
"""外置聊天框的独立进程：它开着时游戏会把大厅画面往左挤，结束它画面就居中。"""

CHAT_KILL_INTERVAL_S = 5.0
CHAT_KILL_LIMIT = 20

RAIL_TEMPLATE = Path(__file__).resolve().parent.parent / "assets" / "rail" / "chat_button.png"
"""大厅按钮条里「聊天」那一格的模板（录自 200% DPI 的实机截图）。"""

RAIL_TEMPLATE_THRESHOLD = 0.80
RAIL_CLICK_INTERVAL_S = 10.0
RAIL_CLICK_LIMIT = 3


def flag(values, *keys, default=False):
    """Read a consolidated switch, falling back to the older per-feature keys."""
    values = values or {}
    for key in keys:
        if key in values:
            return bool(values[key])
    return default


def feature_flags(values):
    """面板只暴露少数几个勾选，这里落成具体行为。

    「隐藏外置聊天框」和「锁定客户区分辨率」是两个独立开关：后者默认关闭，
    只有用户明确选了目标分辨率才动窗口大小。
    """
    hide_aux = flag(values, "hide_auxiliary", default=flag(values, "window_ops", default=True))
    return {
        "scaling": flag(values, "scaling_guard", "dpi_compat", default=True),
        "window_ops": hide_aux,
        "lock_size": flag(values, "lock_size", default=False),
        "keepalive": flag(values, "keepalive", default=False),
        "block_exit": flag(values, "block_exit", "guard_block_exit", default=False),
        "auto_repair": flag(values, "auto_repair", default=True),
        "target_size": target_size(values),
    }


def target_size(values):
    raw = (values or {}).get("target_size") or []
    try:
        width, height = int(raw[0]), int(raw[1])
    except (TypeError, ValueError, IndexError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def packaged_proxy_path(arch="x64"):
    """随软件发布的代理（打包后在 macroflow/assets/native 下）；x86 用独立文件名。"""
    name = "version_proxy_x86.dll" if str(arch).lower() in ("x86", "x32", "32") else "version_proxy.dll"
    return Path(__file__).resolve().parent.parent / "assets" / "native" / name


def proxy_candidates(plugin_dir=None, arch="x64"):
    """Where the built proxy may live：插件目录 → 随包资源 → tools 输出 → .tmp 构建目录。"""
    roots = []
    if plugin_dir:
        roots.append(Path(plugin_dir) / "version.dll")
    roots.append(packaged_proxy_path(arch))
    if str(arch).lower() not in ("x86", "x32", "32"):
        roots.append(Path.cwd() / "tools" / "version_proxy" / "dist" / "version.dll")
        roots.append(Path.cwd() / ".tmp" / "version_proxy" / "build" / "version.dll")
    return roots


def resolve_proxy_dll(values, plugin_dir=None, arch="x64"):
    configured = str((values or {}).get("proxy_dll") or "").strip()
    if configured:
        return Path(configured)
    for candidate in proxy_candidates(plugin_dir, arch):
        if candidate.is_file():
            return candidate
    return proxy_candidates(plugin_dir, arch)[-1]


def _exe_machine(path):
    """Read the COFF machine field without loading the executable."""
    try:
        with Path(path).open("rb") as handle:
            head = handle.read(0x40)
            if len(head) < 0x40 or head[:2] != b"MZ":
                return 0
            offset = int.from_bytes(head[0x3C:0x40], "little")
            if offset <= 0 or offset > 64 * 1024 * 1024:
                return 0
            handle.seek(offset)
            pe = handle.read(6)
    except OSError:
        return 0
    if len(pe) < 6 or pe[:4] != b"PE\0\0":
        return 0
    return int.from_bytes(pe[4:6], "little")


def client_architecture(folder):
    """Return 'x86' for a 32-bit client, otherwise 'x64' (including unknown/missing files)."""
    folder = Path(folder) if folder else None
    if folder is None or not folder.is_dir():
        return "x64"
    for name in ("MicroClient64.exe", "MicroClient.exe", "WDlauncher.exe", "HD_WDlauncher.exe"):
        candidate = folder / name
        if candidate.is_file():
            machine = _exe_machine(candidate)
            if machine == 0x14C:
                return "x86"
            if machine == 0x8664:
                return "x64"
    return "x64"


def _proxy_source_for(values, folder, plugin_dir=None):
    return resolve_proxy_dll(values, plugin_dir, arch=client_architecture(folder))


def client_executables_from_processes():
    """Running launcher/client exe paths, so their DPI layer is covered too."""
    try:
        import psutil
    except ImportError:
        return []
    names = {"microclient.exe", "microclient64.exe", "wdlauncher.exe", "hd_wdlauncher.exe",
             "wdlauncher64.exe", "4399gamebox.exe"}
    found = []
    try:
        for process in psutil.process_iter(["name", "exe"]):
            info = process.info
            if str(info.get("name") or "").casefold() not in names:
                continue
            exe = str(info.get("exe") or "").strip()
            if exe:
                path = Path(exe)
                if path not in found:
                    found.append(path)
    except psutil.Error:
        pass
    # 真正的游戏进程（MicroClient.exe）优先；启动器目录只作兜底。
    found.sort(key=lambda path: (0 if path.name.casefold().startswith("microclient") else 1, str(path)))
    return found


CLIENT_DIR_KEYWORDS = ("4399", "wooduan", "microclient", "ssjj", "\u751f\u6b7b\u72d9\u51fb",
                        "\u6781\u901f", "games", "\u6e38\u620f")
"""目录名关键字：命中就当成可能的安装根目录，再往里找 MicroClient*.exe。"""


def _drive_roots():
    """Every mounted drive letter (not just C-G): players install the client anywhere."""
    import os
    import string

    if os.name != "nt":
        return [Path(f"{letter}:/") for letter in "CD"]
    try:
        import ctypes

        mask = int(ctypes.windll.kernel32.GetLogicalDrives())
    except (OSError, AttributeError):
        return [Path(f"{letter}:/") for letter in "CDEFGH"]
    roots = []
    for index, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << index):
            continue
        root = Path(f"{letter}:/")
        try:
            if root.is_dir():
                roots.append(root)
        except OSError:
            continue
    return roots


def _matches_client_keyword(name) -> bool:
    lowered = str(name or "").casefold()
    return any(keyword in lowered for keyword in CLIENT_DIR_KEYWORDS)


def _registry_client_dirs():
    """Uninstall entries for 4399 / 生死狙击 / 极速微端 carry the install path."""
    import os

    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    found = []
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        try:
            for index in range(winreg.QueryInfoKey(key)[0]):
                try:
                    entry = winreg.OpenKey(key, winreg.EnumKey(key, index))
                except OSError:
                    continue
                try:
                    def read(name):
                        try:
                            return str(winreg.QueryValueEx(entry, name)[0] or "")
                        except OSError:
                            return ""

                    label = f"{read('DisplayName')} {index}".casefold()
                    if not any(word in label for word in ("\u751f\u6b7b\u72d9\u51fb", "4399", "wooduan", "\u6781\u901f")):
                        continue
                    for value in (read("InstallLocation"), read("DisplayIcon")):
                        text = value.strip().strip('"')
                        if not text:
                            continue
                        candidate = Path(text)
                        found.append(candidate.parent if candidate.suffix else candidate)
                finally:
                    entry.Close()
        finally:
            key.Close()
    return found


def client_dir_candidates():
    """Where the client may live, cheapest and most reliable first."""
    import os

    candidates = []
    seen = set()

    def add(path):
        if not path:
            return
        folder = Path(path)
        key = str(folder).casefold()
        if key in seen:
            return
        seen.add(key)
        candidates.append(folder)

    for exe in client_executables_from_processes():
        add(exe.parent)
    for folder in _registry_client_dirs():
        add(folder)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for leaf in ("Wooduan", "4399", "MicroClient"):
            add(Path(local) / leaf)
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(env_name)
        if not root:
            continue
        try:
            for child in Path(root).iterdir():
                if child.is_dir() and _matches_client_keyword(child.name):
                    add(child)
        except OSError:
            continue
    for root in _drive_roots():
        try:
            for child in root.iterdir():
                if child.is_dir() and _matches_client_keyword(child.name):
                    add(child)
        except OSError:
            continue
    return candidates


def locate_client_dir(timeout_seconds=3.0):
    """Find the client install directory without the game running.

    顺序：进程里正在跑的客户端 → 注册表卸载项 → LOCALAPPDATA/Program Files → 各盘符里名字带
    4399/Wooduan/生死狙击/极速/游戏 的目录；每个候选目录只往下找三层 MicroClient*.exe，
    全程带超时，不会卡住界面。
    """
    import time

    deadline = time.monotonic() + float(timeout_seconds)
    for base in client_dir_candidates():
        if time.monotonic() > deadline:
            break
        try:
            if not base.is_dir():
                continue
        except OSError:
            continue
        for depth in (0, 1, 2, 3):
            if time.monotonic() > deadline:
                break
            pattern = "/".join(["*"] * depth + ["MicroClient*.exe"]) if depth else "MicroClient*.exe"
            try:
                for match in base.glob(pattern):
                    return match.parent
            except OSError:
                continue
    return None


def guard_settings(values):
    flags = feature_flags(values)
    values = values or {}
    return {
        "block_exit": 1 if flags["block_exit"] else 0,
        "keepalive": 1 if flags["keepalive"] else 0,
        "skip_timer_ms": values.get("guard_skip_timer_ms", 6000),
        "keepalive_ms": values.get("guard_keepalive_ms", 2000),
        # 进程内把 LOGPIXELSX / GetDpiFor* 固定成 96，提示框在客户端里根本不会弹；
        # 同一个开关也负责进程内关掉万一出现的提示框。
        "hide_scaling": 1 if flags["scaling"] else 0,
        # 外置聊天框在独立进程里；交给代理每秒钟藏一次，软件不运行也照样生效。
        "hide_chat": 1 if flags["window_ops"] else 0,
        "dpi": int(values.get("dpi") or 96),
        # 默认不把 guard.log 写进微端目录，避免留下可被游戏/反作弊扫描的日志文件；
        # 代理从 PEB 模块链表摘除自身（hide_module=1）。
        "verbose": 0,
        "hide_module": 1,
    }


@dataclass
class ToolsGuardState:
    installed: bool = False
    running: bool = False
    ticks: int = 0
    hidden_total: int = 0
    locked_total: int = 0
    keepalive_total: int = 0
    closed_total: int = 0
    repaired_total: int = 0
    shown_total: int = 0
    rail_clicks: int = 0
    chat_kills: int = 0
    last_error: str = ""
    last_tick: float = 0.0

    def snapshot(self) -> dict:
        return dict(self.__dict__)


class ToolsGuard:
    def __init__(self, values=None, *, tools=None, scaling=None, patcher=None,
                 poll_seconds=2.0, sleep=None, installed_dir_getter=None,
                 dpi_apply=None, dpi_remove=None, dpi_restore=None,
                 screen_apply=None, screen_restore=None, kill_chat=None):
        self.values = dict(values or {})
        self._dpi = dpi_apply or dpi_compat.apply_dpi_compat
        self._dpi_remove = dpi_remove or dpi_compat.remove_dpi_compat
        self._dpi_restore = dpi_restore or dpi_compat.set_layers_value
        self._screen_apply = screen_apply
        self._screen_restore = screen_restore
        self.tools = tools if tools is not None else MicroClientWindowTools()
        self.scaling = scaling if scaling is not None else ScalingWarningGuard()
        self._patcher = patcher or anti_detect
        self.poll_seconds = float(poll_seconds)
        self.state = ToolsGuardState()
        self._thread = None
        self._stop = None
        self.applied = {}
        self._dpi_done = False
        self._last_rail_click = 0.0
        self._last_chat_kill = 0.0
        self.kill_chat = kill_chat or self.kill_chat_processes
        self.rail_click_interval = RAIL_CLICK_INTERVAL_S
        self.rail_click_limit = RAIL_CLICK_LIMIT
        self._last_repair = time.monotonic()
        self.repair_seconds = 30.0

    # ---- configuration -------------------------------------------------
    def configure(self, values):
        self.values = dict(values or {})
        size = target_size(self.values)
        if size:
            self.tools.target_size = size
        self.tools.restore_minimized = bool(self.values.get("restore_minimized"))
        try:
            self.tools.interval_ms = float(self.values.get("keepalive_interval_ms") or 2000)
        except (TypeError, ValueError):
            self.tools.interval_ms = 2000.0
        return self.values

    # ---- 窗口几何记忆 -------------------------------------------------
    def rect_file(self):
        folder = str(self.values.get("_plugin_dir") or "").strip()
        if not folder:
            client = self.client_dir()
            folder = str(client) if client else ""
        return (Path(folder) / "window_rect.json") if folder else None

    def remember_rect(self, window):
        """第一次改窗口大小前，把原始外框记下来，解除安装时还原。"""
        path = self.rect_file()
        if path is None or path.is_file() or window is None:
            return
        import json

        try:
            path.write_text(json.dumps({"rect": [int(value) for value in window.rect]}), encoding="utf-8")
        except OSError:
            pass

    def show_hidden_windows(self) -> list[str]:
        """把被我们隐藏过的附属窗口重新显示（外置聊天框之类），跳过系统消息窗。"""
        shown = []
        try:
            windows = self.tools.snapshot()
        except OSError:
            return shown
        for window in windows:
            if window.visible or window.minimized:
                continue
            width, height = window.client_size
            if width < 200 or height < 200:
                continue
            class_name = str(window.class_name or "")
            if class_name in HIDDEN_SKIP_CLASSES or any(
                    class_name.startswith(prefix) for prefix in HIDDEN_SKIP_PREFIXES):
                continue
            try:
                if self.tools.source.show(window.hwnd):
                    shown.append(window.title or class_name)
                    self.state.shown_total += 1
            except OSError:
                continue
        return shown

    def restore_window(self) -> dict:
        path = self.rect_file()
        fallback = False
        if path is None or not path.is_file():
            # 没记录过（旧版本装的）：直接把窗口最大化，别再卡在锁定的小窗口上。
            try:
                window = self.tools.main()
            except OSError:
                window = None
            if window is None:
                return {"restored": False, "reason": "微端未运行，打开游戏后再点恢复窗口"}
            ok = bool(self.tools.source.maximize(window.hwnd))
            return {"restored": ok, "rect": None, "hwnd": window.hwnd, "fallback": True,
                    "mode": "maximize"}
        else:
            import json

            try:
                rect = json.loads(path.read_text(encoding="utf-8")).get("rect") or []
                x, y, width, height = (int(value) for value in rect)
            except (OSError, ValueError, TypeError):
                return {"restored": False, "reason": "记录的窗口大小无效"}
        window = None
        try:
            window = self.tools.main()
        except OSError:
            window = None
        if window is None:
            return {"restored": False, "reason": "微端未运行，打开游戏后再恢复"}
        ok = bool(self.tools.source.move(window.hwnd, (x, y, width, height)))
        if ok and path is not None:
            try:
                path.unlink()
            except OSError:
                pass
        return {"restored": ok, "rect": (x, y, width, height), "hwnd": window.hwnd,
                "fallback": fallback}

    @staticmethod
    def _screen_rect():
        try:
            from macroflow.input import wininput

            size = wininput.get_display_resolution(None)
        except (ImportError, OSError, AttributeError):
            size = None
        if not size:
            return None
        width, height = int(size[0]), int(size[1])
        return (0, 0, width, height) if width > 0 and height > 0 else None

    def client_dir(self):
        configured = str(self.values.get("client_dir") or "").strip()
        if configured:
            return Path(configured)
        try:
            window = self.tools.main()
        except OSError:
            window = None
        if window is not None:
            try:
                return Path(self.tools.source.process_path(window.hwnd)).parent
            except (AttributeError, OSError):
                pass
        return locate_client_dir()

    def dpi_targets(self, folder):
        """客户端目录 + 上一级（启动器所在）里真实存在的 exe；启动器也可能弹缩放提示。"""
        folder = Path(folder)
        targets = list(self.client_executables(folder))
        parent = folder.parent
        if parent != parent.parent:            # 别把盘符根目录当启动器目录扫
            for exe in self.client_executables(parent):
                if exe not in targets:
                    targets.append(exe)
        for exe in client_executables_from_processes():
            if exe not in targets:
                targets.append(exe)
        return targets

    def client_executables(self, folder):
        """Every exe we should treat as the client (fixed names plus whatever is in the folder)."""
        folder = Path(folder)
        seen = []
        for name in CLIENT_EXECUTABLES:
            candidate = folder / name
            if candidate.is_file():
                seen.append(candidate)
        try:
            for candidate in sorted(folder.glob("*.exe")):
                if candidate not in seen:
                    seen.append(candidate)
        except OSError:
            pass
        return seen[:20]

    # ---- install / uninstall -------------------------------------------
    def apply_install(self) -> dict:
        """One-shot parts of "安装": proxy patch, DPI layer, guard.ini."""
        flags = feature_flags(self.values)
        applied = {"client_dir": "", "installed_proxy": False, "removed_proxy": False,
                   "guard_ini": False, "actions": []}
        actions = applied["actions"]
        folder = self.client_dir()
        if folder is None:
            applied["note"] = "微端目录未知，补丁与守卫配置跳过"
            actions.append("微端目录未知（开着游戏再点一次安装，或在设置里填目录）")
            self.applied = applied
            return applied
        applied["client_dir"] = str(folder)
        actions.append(f"目录 {folder.name}")

        if flags["scaling"] or flags["block_exit"] or flags["auto_repair"]:
            dll_path = _proxy_source_for(self.values, folder, self.values.get("_plugin_dir"))
            result = self._patcher.install_proxy(folder, dll_path)
            applied["installed_proxy"] = bool(result.get("ok"))
            if result.get("ok"):
                actions.append(f"代理 {dll_path.name} 已装入")
            else:
                applied["note"] = str(result.get("reason") or "补丁安装失败")
                actions.append(f"代理安装失败：{applied['note']}")
        else:
            actions.append("代理未启用")

        if flags["scaling"]:
            applied["dpi_compat"] = self._apply_dpi(folder)
            self._dpi_done = bool(applied["dpi_compat"].get("entries"))
            entries = applied["dpi_compat"].get("entries") or []
            actions.append(f"DPI 兼容层 {len(entries)} 个 exe" if entries
                           else f"DPI 兼容层跳过：{applied['dpi_compat'].get('reason', '没有可执行文件')}")
            actions.append("进程内缩放屏蔽 开")
        mode = str(self.values.get("display_mode") or "keep")
        if mode in ("native", "stretch"):
            try:
                from macroflow.execution import game_screen

                apply = self._screen_apply or game_screen.apply_screen_mode
                outcome = apply(mode, exes=self.dpi_targets(folder))
                applied["display"] = {"mode": mode, "before": outcome.get("screen_before")}
                actions.append("画面：" + ("原生清晰" if mode == "native" else "200% 拉伸"))
            except (OSError, ValueError) as exc:
                actions.append(f"画面切换失败：{exc}")
        try:
            self._patcher.write_guard_ini(folder, guard_settings(self.values))
            applied["guard_ini"] = True
            actions.append("guard.ini 已写")
        except (OSError, ValueError) as exc:
            applied["note"] = f"守卫配置写入失败：{exc}"
            actions.append(f"guard.ini 写入失败：{exc}")
        self.applied = applied
        return applied

    def _repair_proxy(self) -> str:
        """Launcher 常会把 version.dll 换回原版；这里发现不一致就重新装一次。"""
        folder = self.client_dir()
        if folder is None:
            return ""
        source = _proxy_source_for(self.values, folder, self.values.get("_plugin_dir"))
        if not source.is_file():
            return ""
        import hashlib

        try:
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            target = Path(folder) / "version.dll"
            same = target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == expected
            if not same:
                result = self._patcher.install_proxy(folder, source)
                if not result.get("ok"):
                    return ""
            # guard.ini 丢了会退回代理的内置默认值（老版本默认拦退出），必须补回来。
            ini = Path(folder) / "guard.ini"
            if not ini.is_file():
                self._patcher.write_guard_ini(folder, guard_settings(self.values))
                return "已重装代理" if not same else "已补写 guard.ini"
        except (OSError, ValueError):
            return ""
        return "已重装代理" if not same else ""

    def _apply_dpi(self, folder):
        if self._dpi is None:
            return {"ok": False, "reason": "DPI 兼容层不可用"}
        done = []
        for exe in self.dpi_targets(folder):
            result = self._dpi(exe)
            done.append({"exe": str(exe), "ok": bool(result.get("ok")),
                         "changed": bool(result.get("changed")),
                         "before": str(result.get("before") or "")})
        return {"entries": done} if done else {"ok": False, "reason": "微端目录里没有客户端可执行文件"}

    def undo_install(self) -> dict:
        """One-shot parts of "解除安装": remove version.dll, drop DPI layers, delete guard.ini."""
        undone = {"removed_proxy": False, "restored": False, "proxy_present": False,
                  "dpi_removed": 0, "actions": []}
        folder = self.client_dir()
        if folder is None:
            undone["reason"] = "微端目录未知"
            return undone
        result = self._patcher.uninstall_proxy(folder)
        undone["removed_proxy"] = bool(result.get("ok"))
        undone["restored"] = bool(result.get("restored"))
        undone["proxy_present"] = bool(result.get("present"))
        if not result.get("ok"):
            undone["reason"] = str(result.get("reason") or "删除 version.dll 失败（游戏可能还在运行）")
            undone["actions"].append(undone["reason"])
        else:
            undone["actions"].append("已还原 version.dll" if result.get("restored") else "已删除代理")
        if self._dpi_remove is not None:
            # 安装时可能给启动器 exe 也写过兼容层，解除时一起清掉。
            targets = self.dpi_targets(folder)
            recorded = (self.applied.get("dpi_compat") or {}).get("entries") or []
            for entry in recorded:
                path = Path(str(entry.get("exe") or ""))
                if path.name and path not in targets:
                    targets.append(path)
            recorded_before = {str(entry.get("exe")): str(entry.get("before") or "")
                               for entry in recorded if entry.get("exe")}
            for exe in targets:
                previous = recorded_before.get(str(exe))
                try:
                    if previous is None:
                        outcome = self._dpi_remove(exe)
                    else:
                        # 还原成安装前的原值：用户本来就有 200% 兼容层的话不能一并删掉。
                        outcome = self._dpi_restore(exe, previous)
                except OSError:
                    continue
                if outcome.get("changed") or previous is not None:
                    undone["dpi_removed"] += 1
                    undone["actions"].append(f"DPI 兼容层已还原 {Path(exe).name}")
        try:
            display = (self.applied or {}).get("display") or {}
            if display.get("before"):
                from macroflow.execution import game_screen

                restore = self._screen_restore or game_screen.restore_screen
                count = restore(display["before"])
                if count:
                    undone["actions"].append(f"画面设置已还原（{count} 项）")
        except (OSError, ValueError) as exc:
            undone["actions"].append(f"画面设置还原失败：{exc}")
        try:
            shown = self.show_hidden_windows()
            if shown:
                undone["actions"].append("已恢复隐藏窗口：" + "、".join(shown[:3]))
        except OSError as exc:
            undone["actions"].append(f"恢复隐藏窗口失败：{exc}")
        try:
            restored = self.restore_window()
            if restored.get("restored"):
                undone["actions"].append("窗口大小已还原")
            elif restored.get("reason"):
                undone["actions"].append(f"窗口大小未还原：{restored['reason']}")
        except OSError as exc:
            undone["actions"].append(f"窗口大小还原失败：{exc}")
        for name in ("guard.ini", "guard.log"):
            artifact = Path(folder) / name
            try:
                if artifact.is_file():
                    artifact.unlink()
                    undone["actions"].append(f"{name} 已删除")
            except OSError as exc:
                undone["actions"].append(f"{name} 删除失败：{exc}")
        return undone

    # ---- resident loop ---------------------------------------------------
    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def start(self) -> bool:
        import threading

        if self.running:
            self.state.installed = True
            return False
        self._stop = threading.Event()
        self.state.installed = True
        self._thread = threading.Thread(target=self._loop, name="MacroFlowToolsGuard", daemon=True)
        self._thread.start()
        self.scaling.start()
        self.state.running = True
        return True

    def stop(self) -> bool:
        stop, self._stop = self._stop, None
        if stop is not None:
            stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self.scaling.stop()

        self.state.running = False
        self.state.installed = False
        return True

    def _loop(self):
        stop = self._stop          # 捕获一份，stop() 会把 self._stop 置空
        while stop is not None and not stop.is_set():
            self.step_once()
            stop.wait(self.poll_seconds)

    def kill_chat_processes(self) -> int:
        """结束外置聊天框进程（老棉裤的做法：让聊天窗口根本不存在）。"""
        try:
            import psutil
        except ImportError:
            return 0
        killed = 0
        try:
            for process in psutil.process_iter(["name"]):
                name = str((process.info or {}).get("name") or "").casefold()
                if name != CHAT_PROCESS_NAME:
                    continue
                try:
                    process.terminate()
                    killed += 1
                except psutil.Error:
                    continue
        except psutil.Error:
            return killed
        return killed

    def _close_chat_processes(self, flags) -> None:
        """聊天进程活着就把大厅画面往左挤；结束它，游戏自己会把画面居中。"""
        if not flags.get("window_ops"):
            return
        if self.state.chat_kills >= CHAT_KILL_LIMIT:
            return
        now = time.monotonic()
        if now - self._last_chat_kill < CHAT_KILL_INTERVAL_S:
            return
        try:
            killed = int(self.kill_chat() or 0)
        except (OSError, RuntimeError):
            return
        if killed:
            self._last_chat_kill = now
            self.state.chat_kills += killed

    def _lobby_air_window(self, windows):
        """大厅画面窗口（AirLobbyPreloader 的 Apollo 窗口）。"""
        candidates = [window for window in windows
                      if window.visible and not window.minimized
                      and window.process_name.casefold() == "airlobbypreloader.exe"
                      and window.class_name.casefold() == "apolloruntimecontentwindow"]
        return max(candidates, key=lambda window: window.area, default=None)

    def _rail_match(self, region):
        """在按钮条区域里找「聊天」那一格；返回匹配框（屏幕坐标）或 None。"""
        from macroflow.core import image_match

        return image_match.find_template(RAIL_TEMPLATE, RAIL_TEMPLATE_THRESHOLD, region)

    def _maybe_collapse_rail(self, windows, flags) -> None:
        """右侧按钮条：先在画面窗口右侧找「聊天」那一格，找到才后台投递一次点击。"""
        if not flags.get("window_ops"):
            return
        window = pick_main_window(windows)
        air = self._lobby_air_window(windows)
        if window is None or air is None:
            return
        now = time.monotonic()
        if (now - self._last_rail_click < self.rail_click_interval
                or self.state.rail_clicks >= self.rail_click_limit):
            return
        try:
            if not (window.visible and not window.minimized
                    and self.tools.source.foreground(window.hwnd)):
                return
            if not microclient_window_tools.is_sidebar_expanded(air.rect, (
                    window.rect[0], window.rect[1] + (window.rect[3] - window.client_size[1]),
                    window.client_size[0], window.client_size[1])):
                return
            width, height = air.client_size
            region = (air.rect[0] + int(width * 0.85), air.rect[1] + int(height * 0.05),
                      int(width * 0.15) + 2, int(height * 0.65))
            match = self._rail_match(region)
        except (OSError, RuntimeError, ValueError):
            return
        if not match:
            return
        client_x = int(match["center_x"]) - air.rect[0]
        client_y = int(match["center_y"]) - air.rect[1]
        if self.tools.source.post_click(air.hwnd, client_x, client_y):
            self._last_rail_click = now
            self.state.rail_clicks += 1

    def step_once(self) -> dict:
        result = {"hidden": 0, "locked": False, "keepalive": None, "closed": 0}
        flags = feature_flags(self.values)
        if not self._dpi_done and flags["scaling"]:
            folder = self.client_dir()
            if folder is not None:
                outcome = self._apply_dpi(folder)
                if outcome.get("entries"):
                    self._dpi_done = True
                    self.applied = {**self.applied, "dpi_compat": outcome, "dpi_deferred": True}
        try:
            windows = self.tools.snapshot()
        except OSError as exc:
            self.state.last_error = str(exc)
            return result
        self._close_chat_processes(flags)
        self._maybe_collapse_rail(windows, flags)
        if flags["window_ops"]:
            try:
                hidden = self.tools.hide_auxiliary(windows)
                result["hidden"] = len(hidden)
                self.state.hidden_total += len(hidden)
            except OSError as exc:
                self.state.last_error = str(exc)
        size = flags["target_size"]
        if flags["lock_size"] and size:
            try:
                current = pick_main_window(windows)
                if current is not None:
                    self.remember_rect(current)
                outcome = self.tools.lock_client_size(size)
                result["locked"] = bool(outcome.get("changed"))
                if result["locked"]:
                    self.state.locked_total += 1
            except OSError as exc:
                self.state.last_error = str(exc)
        if flags["keepalive"]:
            try:
                action = self.tools.keepalive_tick()
                result["keepalive"] = action
                if action:
                    self.state.keepalive_total += 1
            except OSError as exc:
                self.state.last_error = str(exc)
        if flags["scaling"]:
            try:
                closed = self.scaling.step_once()
                result["closed"] = len(closed)
                self.state.closed_total += len(closed)
            except OSError as exc:
                self.state.last_error = str(exc)
        if flags["auto_repair"]:
            now = time.monotonic()
            if now - self._last_repair >= self.repair_seconds:
                self._last_repair = now
                repaired = self._repair_proxy()
                if repaired:
                    result["repaired"] = repaired
                    self.state.repaired_total += 1
        self.state.ticks += 1
        self.state.last_tick = time.time()
        return result
