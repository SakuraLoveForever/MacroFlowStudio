"""Resident plugin services: install once, keep working without pressing "run".

本地插件在 plugin.json 里用 "resident": {"service": "<id>"} 声明自己由一个常驻服务托管，
插件卡片于是显示「安装 / 解除」两个按钮，而不是「运行」。安装把服务写进 app_settings 并立刻
启动后台守护；下次打开软件按同一份配置自动恢复。这里实现 registry 和微端缓存守护服务。
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from macroflow.core import storage
from macroflow.execution import cache_guard


CACHE_GUARD_KEY = "microclient_cache_guard_installed"

CLOSE_PROCESS_NAMES = ("MicroClient.exe", "MicroClient64.exe", "WDlauncher.exe",
                       "HD_WDlauncher.exe", "AirAloneChat.exe", "AirLobbyPreloader.exe")
"""装/卸代理前要结束的进程：微端自己 + 它拉起来的 Flash AIR 子进程。"""

_guard: cache_guard.CacheGuard | None = None
_tools = None


def _auto_backup_ssjj_session() -> None:
    from macroflow.services.ssjj_accounts import SSJJAccountVault

    SSJJAccountVault().backup_current_if_changed()


def guard() -> cache_guard.CacheGuard:
    global _guard
    if _guard is None:
        _guard = cache_guard.CacheGuard(on_after_clean=_auto_backup_ssjj_session)
    return _guard


def reset_guard(value=None):
    """Test seam: replace (or drop) the module-level guard instance."""
    global _guard
    _guard = value


def tools_guard():
    global _tools
    if _tools is None:
        from macroflow.execution.microclient_tools_guard import ToolsGuard

        _tools = ToolsGuard()
    return _tools


def reset_tools_guard(value=None):
    """Test seam: replace (or drop) the module-level tools guard instance."""
    global _tools
    _tools = value


def plugin_values(plugin):
    """Read the plugin's panel values (schema defaults overlaid with config.json)."""
    if plugin is None:
        return {}
    from macroflow.core import plugin_config

    fields = (plugin.settings or {}).get("fields") or []
    if not fields:
        return {}
    return plugin_config.load_values(plugin.path, fields)


def _split_arguments(plugin, settings):
    """Allow the legacy install(settings, save=...) call shape from tests/callers."""
    if isinstance(plugin, dict) and settings is None:
        return None, plugin
    return plugin, settings


def _save_installed(settings, key, installed, save):
    settings = storage.load_app_settings() if settings is None else settings
    updates = {key: installed}
    if save is None:
        storage.update_app_settings(settings, updates)
    else:
        save({**settings, **updates})
        settings.update(updates)


def guard_status() -> dict:
    status = guard().state.snapshot()
    status["profile"] = str(guard().folder())
    return status


def install_cache_guard(plugin=None, settings=None, save=None) -> dict:
    plugin, settings = _split_arguments(plugin, settings)
    _save_installed(settings, CACHE_GUARD_KEY, True, save)
    started = guard().start()
    return {"installed": True, "started": started, "status": guard_status()}


def uninstall_cache_guard(plugin=None, settings=None, save=None) -> dict:
    plugin, settings = _split_arguments(plugin, settings)
    _save_installed(settings, CACHE_GUARD_KEY, False, save)
    guard().stop()
    return {"installed": False, "status": guard_status()}


def cache_guard_installed(settings=None) -> bool:
    settings = storage.load_app_settings() if settings is None else settings
    return bool(settings.get(CACHE_GUARD_KEY))


def ensure_cache_guard_started(plugin=None, settings=None) -> bool:
    """Start the guard for an installed plugin; idempotent, safe on every refresh."""
    plugin, settings = _split_arguments(plugin, settings)
    if not cache_guard_installed(settings):
        return False
    return guard().start()


def run_cache_clean_now() -> list[str]:
    return guard().clean_once()


TOOLS_KEY = "microclient_tools_installed"


def tools_installed(settings=None) -> bool:
    settings = storage.load_app_settings() if settings is None else settings
    return bool(settings.get(TOOLS_KEY))


def _tools_text_status(guard, settings=None) -> dict:
    """Read live card fields without discovering client directories or windows."""
    status = guard.state.snapshot()
    status.update({
        "plugin_installed": tools_installed(settings),
        "hide_scaling": bool((getattr(guard, "values", {}) or {}).get("dpi_compat", True)),
    })
    return status


def tools_status(settings=None) -> dict:
    guard = tools_guard()
    status = _tools_text_status(guard, settings)
    status.update({
        "client_dir": str(guard.client_dir() or ""),
        "applied": dict(getattr(guard, "applied", {}) or {}),
        "scaling": guard.scaling.snapshot(),
    })
    return status


def install_tools_plugin(plugin=None, settings=None, save=None) -> dict:
    plugin, settings = _split_arguments(plugin, settings)
    guard = tools_guard()
    values = plugin_values(plugin)
    if plugin is not None:
        from macroflow.execution import microclient_tools_guard as tools_module

        values["_plugin_dir"] = str(getattr(plugin, "path", "") or "")
        if not str(values.get("proxy_dll") or "").strip():
            values["proxy_dll"] = str(tools_module.resolve_proxy_dll(values, values["_plugin_dir"]))
    guard.configure(values)
    # 代理要写进微端目录：先结束微端，否则 version.dll 被占用，写盘必然失败。
    closed = _force_close_client(values)
    applied = guard.apply_install()
    if plugin is not None and not str(values.get("client_dir") or "").strip() and applied.get("client_dir"):
        # 把这次解析到的目录记住：以后软件关了再点安装也不用重新找。
        try:
            from macroflow.core import plugin_config

            fields = (plugin.settings or {}).get("fields") or []
            current = plugin_config.load_values(plugin.path, fields)
            current["client_dir"] = applied["client_dir"]
            plugin_config.save_values(plugin.path, fields, current)
        except (OSError, ValueError):
            pass
    _save_installed(settings, TOOLS_KEY, True, save)
    guard.start()
    return {"installed": True, "closed": closed, "applied": applied, "status": tools_status()}


def uninstall_tools_plugin(plugin=None, settings=None, save=None) -> dict:
    plugin, settings = _split_arguments(plugin, settings)
    guard = tools_guard()
    guard.stop()
    # 解除也要先结束微端：删 version.dll 时游戏还开着同样删不掉。
    closed = _force_close_client()
    undone = guard.undo_install()
    if undone.get("proxy_present"):
        # 没删干净就不能把「已安装」标记清掉，否则界面显示未安装、文件却还在。
        raise RuntimeError(undone.get("reason") or "解除安装未完成：先结束微端再试一次")
    _save_installed(settings, TOOLS_KEY, False, save)
    return {"installed": False, "closed": closed, "undone": undone, "status": tools_status()}


def ensure_tools_started(plugin=None, settings=None) -> bool:
    plugin, settings = _split_arguments(plugin, settings)
    if not tools_installed(settings):
        return False
    guard = tools_guard()
    guard.configure(plugin_values(plugin))
    return guard.start()

def close_client(processes=CLOSE_PROCESS_NAMES) -> int:
    """Force-close the client and its AIR children; returns how many processes were ended."""
    from macroflow.execution.process_close import terminate_named_processes

    closed = 0
    for name in processes:
        try:
            closed += terminate_named_processes(name)
        except (OSError, RuntimeError):
            continue
    return closed


def wait_for_release(paths, timeout=6.0) -> bool:
    """Wait until the client released the files we are about to replace."""
    import time
    from pathlib import Path

    targets = [Path(path) for path in paths if path]
    deadline = time.monotonic() + float(timeout)
    while True:
        busy = False
        for path in targets:
            if not path.exists():
                continue
            try:
                with path.open("ab"):
                    pass
            except OSError:
                busy = True
                break
        if not busy or time.monotonic() >= deadline:
            return not busy
        time.sleep(0.1)


def _force_close_client(values=None) -> int:
    """结束微端并等它放出 version.dll；装/卸代理前必须走这一步。"""
    closed = close_client()
    folder = str((values or {}).get("client_dir") or "").strip()
    if not folder:
        try:
            folder = str(tools_guard().client_dir() or "")
        except (OSError, RuntimeError):
            folder = ""
    if folder:
        from pathlib import Path

        directory = Path(folder)
        wait_for_release([directory / "version.dll", directory / "version.dll.orig",
                          directory / "guard.ini"])
    return closed


def restore_client_window() -> dict:
    """把锁定前的窗口大小还原回去（解除安装时也会自动做一次）。"""
    return tools_guard().restore_window()


CLIENT_WATCH_PROCESSES = ("microclient.exe", "microclient64.exe", "airalonechat.exe",
                          "airlobbypreloader.exe", "wdlauncher.exe")


def _process_counts() -> dict[str, int]:
    try:
        import psutil
    except ImportError:
        return {}
    counts: dict[str, int] = {}
    try:
        for process in psutil.process_iter(["name"]):
            name = str((process.info or {}).get("name") or "").casefold()
            if name in CLIENT_WATCH_PROCESSES:
                counts[name] = counts.get(name, 0) + 1
    except psutil.Error:
        return counts
    return counts


def _guard_ini_values(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = {}
    try:
        for row in path.read_text(encoding="utf-8").splitlines():
            if "=" in row:
                key, value = row.split("=", 1)
                data[key.strip()] = value.strip()
    except OSError:
        return {}
    return data


def _status_card(label: str, value: str, tone: str, detail: str = "") -> dict:
    return {"label": label, "value": value, "tone": tone, "detail": detail}


def _ini_switch(ini: dict, key: str) -> str:
    raw = str(ini.get(key, "")).strip().lower()
    if raw in ("", "0", "false", "no", "off", "?"):
        return "关"
    return "开"


def diagnose_tools_report() -> dict:
    """收集窗口助手诊断的结构化报告；`lines` 继续供日志与复制使用。"""
    from macroflow.execution import anti_detect
    from macroflow.execution import microclient_tools_guard as tools_module
    from macroflow.execution.scaling_warning_guard import probe

    guard = tools_guard()
    values = dict(getattr(guard, "values", {}) or {})
    flags = tools_module.feature_flags(values)
    lines: list[str] = ["微端窗口助手诊断"]
    proxy_installed = False
    proxy_present = False
    proxy_bad = False
    directory = None
    has_exe = False
    status: dict = {}
    ini: dict = {}
    backup_path = None

    try:
        state = guard.state.snapshot()
    except (AttributeError, RuntimeError):
        state = {}
    running = bool(state.get("running"))
    last_error = str(state.get("last_error") or "").strip()

    folder = None
    try:
        folder = guard.client_dir()
    except (OSError, RuntimeError):
        folder = None
    if folder is None:
        lines.append("目录：未找到（游戏没开、也没填微端目录）")
    else:
        directory = Path(folder)
        has_exe = directory.is_dir() and any(directory.glob("MicroClient*.exe"))
        lines.append(f"目录：{directory}（MicroClient.exe {'在' if has_exe else '不在'}）")
        status = anti_detect.proxy_status(directory)
        proxy_installed = bool(status.get("installed"))
        proxy_present = bool(status.get("present"))
        proxy_bad = proxy_present and not proxy_installed
        if proxy_installed:
            size = int(status.get("size") or 0) // 1024
            lines.append(f"代理：已安装 {size} KB · sha {str(status.get('sha256') or '')[:12]}")
        elif proxy_present:
            lines.append("代理：version.dll 在，但不是本工具装的（导出/架构校验没过）")
        else:
            lines.append("代理：未安装 —— 装好以后聊天框由游戏进程自己隐藏，不依赖本软件")
        backup_path = Path(str(status.get("backup") or ""))
        if backup_path.is_file():
            lines.append(f"备份：{backup_path.name} {backup_path.stat().st_size // 1024} KB（解除安装会还原它）")
        else:
            lines.append("备份：无原版备份（解除安装只删代理）")
        ini = _guard_ini_values(directory / "guard.ini")
        if ini:
            keys = ("hide_chat", "hide_scaling", "keepalive", "block_exit", "dpi")
            lines.append("guard.ini：" + " ".join(f"{key}={ini.get(key, '?')}" for key in keys))
        else:
            lines.append("guard.ini：缺失（代理会退回内置默认值，可能不符合当前开关）")

    counts = _process_counts()
    if counts:
        lines.append("进程：" + " · ".join(f"{name} ×{count}" for name, count in sorted(counts.items())))
    else:
        lines.append("进程：微端未运行（这里看不到窗口，属正常）")

    windows = []
    main_window = None
    targets = []
    try:
        tools_ = getattr(guard, "tools", None)
        if tools_ is not None:
            windows = list(tools_.snapshot())
            main_window = tools_module.main_window(windows)
            targets = tools_module.auxiliary_windows(windows, tools_.auxiliary_processes)
    except (OSError, RuntimeError, AttributeError):
        windows = []
    if main_window is None:
        lines.append("窗口：没找到微端主窗口")
    else:
        width, height = main_window.client_size
        lines.append(f"窗口：主窗口 0x{main_window.hwnd:08x} 客户区 {width}×{height}")
    chat_windows = [window for window in windows
                    if window.process_name == "airalonechat.exe"]
    visible_chat = sum(1 for window in chat_windows if window.visible)
    if chat_windows:
        lines.append(f"聊天框进程窗口：{len(chat_windows)} 个，其中可见 {visible_chat} 个")
    lines.append("应隐藏窗口：" + (f"{len(targets)} 个（" + "、".join(
        f"{window.title or window.class_name}" for window in targets[:3]) + "）" if targets else "0 个"))

    switch_parts = [
        "缩放屏蔽 " + ("开" if flags["scaling"] else "关"),
        "隐藏聊天框 " + ("开" if flags["window_ops"] else "关"),
        "锁分辨率 " + ("开" if flags["lock_size"] else "关"),
        "保活 " + ("开" if flags["keepalive"] else "关"),
        "防 6 秒关闭 " + ("开" if flags["block_exit"] else "关"),
    ]
    lines.append("开关：" + " · ".join(switch_parts))
    lines.append(
        f"守护：{'运行中' if running else '未运行'} · 轮次 {state.get('ticks', 0)}"
        f" · 隐藏 {state.get('hidden_total', 0)} 次 · 拦提示 {state.get('closed_total', 0)} 个"
        + (f" · 上次错误 {last_error}" if last_error else ""))

    try:
        data = probe()
    except (OSError, RuntimeError):
        data = {"candidates": 0, "rows": []}
    candidates = int(data.get("candidates", 0) or 0)
    rows = list(data.get("rows") or [])[:3]
    lines.append(f"缩放提示探测：候选 {candidates} 个")
    for row in rows:
        lines.append(f"  hwnd={row['hwnd']} title={row['title']!r} class={row['class']!r}")

    sections: list[dict] = []

    install_items = []
    if directory is None:
        install_items.append(_status_card("微端目录", "未找到", "warn", "游戏未运行或尚未填写微端目录"))
    else:
        install_items.append(_status_card(
            "微端目录", "有效" if has_exe else "缺少 EXE", "on" if has_exe else "warn",
            "MicroClient.exe 在 · 完整路径见上方" if has_exe else "未发现 MicroClient*.exe"))
    if proxy_installed:
        size = int(status.get("size") or 0) // 1024
        install_items.append(_status_card("代理 DLL", "已安装", "on",
                                          f"{size} KB · SHA {str(status.get('sha256') or '')[:12]}"))
    elif proxy_bad:
        install_items.append(_status_card("代理 DLL", "校验异常", "danger",
                                          "version.dll 存在但不是本工具安装的代理"))
    else:
        install_items.append(_status_card("代理 DLL", "未安装", "off",
                                          "安装后随游戏进程自动加载，不依赖本软件常驻"))
    if backup_path is not None and backup_path.is_file():
        install_items.append(_status_card("原版备份", "已保留", "on",
                                          f"{backup_path.name} · {backup_path.stat().st_size // 1024} KB · 解除安装时还原"))
    else:
        install_items.append(_status_card("原版备份", "无备份", "off", "解除安装时只移除代理"))
    if ini:
        ini_detail = (f"隐藏聊天 {_ini_switch(ini, 'hide_chat')} · 缩放屏蔽 {_ini_switch(ini, 'hide_scaling')}"
                      f" · 保活 {_ini_switch(ini, 'keepalive')} · 防退出 {_ini_switch(ini, 'block_exit')}"
                      f" · DPI {ini.get('dpi', '?')}")
        install_items.append(_status_card("守卫配置 guard.ini", "已就绪", "on", ini_detail))
    else:
        install_items.append(_status_card("守卫配置 guard.ini", "缺失", "warn",
                                          "代理会退回内置默认值，可能不符合面板开关"))
    sections.append({"title": "安装与代理", "layout": "cards", "items": install_items})

    toggles = [
        ("缩放屏蔽", flags["scaling"], "进程内固定缩放值并关闭提示框"),
        ("隐藏外置聊天框", flags["window_ops"], "隐藏独立 AirAloneChat 窗口"),
        ("锁定分辨率", flags["lock_size"], "客户区固定为目标尺寸"),
        ("后台保活", flags["keepalive"], "周期补发激活消息，防止失活"),
        ("防 6 秒关闭", flags["block_exit"], "拦截退出并丢弃 6000ms 看门狗定时器"),
        ("自动修复补丁", flags["auto_repair"], "启动器还原 version.dll 时自动重装"),
    ]
    toggle_items = [
        _status_card(label, "开" if enabled else "关", "on" if enabled else "off", detail)
        for label, enabled, detail in toggles
    ]
    sections.append({"title": "功能开关", "layout": "toggles", "items": toggle_items})

    window_items = []
    if counts:
        total = sum(counts.values())
        window_items.append(_status_card("微端进程", f"运行中 ×{total}", "on",
                                         " · ".join(f"{name} ×{count}" for name, count in sorted(counts.items()))))
    else:
        window_items.append(_status_card("微端进程", "未运行", "off", "看不到窗口属正常"))
    if main_window is None:
        window_items.append(_status_card("主窗口", "未找到", "off", "启动微端后可重新刷新"))
    else:
        width, height = main_window.client_size
        window_items.append(_status_card("主窗口", "已识别", "on",
                                         f"客户区 {width}×{height} · HWND 0x{main_window.hwnd:08x}"))
    window_items.append(_status_card(
        "应隐藏窗口", f"{len(targets)} 个", "warn" if targets else "off",
        "、".join(f"{window.title or window.class_name}" for window in targets[:3]) if targets else "当前没有需要隐藏的附属窗口"))
    window_items.append(_status_card(
        "聊天框窗口", f"{len(chat_windows)} 个", "info" if chat_windows else "off",
        f"其中可见 {visible_chat} 个" if chat_windows else "未发现外置聊天窗"))
    if rows:
        probe_detail = "、".join(str(row.get("title") or row.get("class") or "未命名") for row in rows[:3])
    else:
        probe_detail = "未检测到缩放提示窗口"
    window_items.append(_status_card("缩放提示探测", f"候选 {candidates} 个", "warn" if candidates else "off", probe_detail))
    sections.append({"title": "进程与窗口", "layout": "cards", "items": window_items})

    guard_items = [
        _status_card("守护线程", "运行中" if running else "未运行", "on" if running else "off",
                     "后台常驻守护，每 2 秒检查一次" if running else "安装后自动启动"),
        _status_card("运行统计", f"轮次 {state.get('ticks', 0)}", "info",
                     f"隐藏窗口 {state.get('hidden_total', 0)} 次 · 拦截提示 {state.get('closed_total', 0)} 个"
                     f" · 锁定尺寸 {state.get('locked_total', 0)} 次"),
    ]
    if last_error:
        guard_items.append(_status_card("最近错误", "需要处理", "danger", last_error[:160]))
    else:
        guard_items.append(_status_card("最近错误", "无异常", "on", "最近运行未记录错误"))
    sections.append({"title": "守护状态", "layout": "cards", "items": guard_items})

    if proxy_bad:
        summary_value, summary_tone = "代理校验异常", "danger"
    elif proxy_installed and running:
        summary_value, summary_tone = "已安装 · 守护中", "on"
    elif proxy_installed:
        summary_value, summary_tone = "已安装 · 守护未运行", "warn"
    elif running:
        summary_value, summary_tone = "守护中 · 代理未生效", "warn"
    else:
        summary_value, summary_tone = "未安装", "off"
    summary_detail = str(directory) if directory is not None else "未找到微端目录 · 游戏未运行或尚未填写"
    return {
        "title": "微端窗口助手诊断",
        "summary": {"value": summary_value, "tone": summary_tone, "detail": summary_detail},
        "sections": sections,
        "lines": lines,
    }


def diagnose_tools() -> list[str]:
    """装没装上、窗口长什么样、守卫在干什么——一次说清，日志里直接能看。"""
    return diagnose_tools_report()["lines"]


SERVICES: dict[str, dict[str, Callable | dict]] = {
    "microclient_cache": {
        "title": "微端缓存清理",
        "installed": cache_guard_installed,
        "install": install_cache_guard,
        "uninstall": uninstall_cache_guard,
        "ensure": ensure_cache_guard_started,
        "status": guard_status,
        "clean_now": run_cache_clean_now,
    },
    "microclient_tools": {
        "title": "微端窗口助手",
        "installed": tools_installed,
        "install": install_tools_plugin,
        "uninstall": uninstall_tools_plugin,
        "ensure": ensure_tools_started,
        "status": tools_status,
        "diagnose": diagnose_tools,
        "diagnose_report": diagnose_tools_report,
        "close_client": close_client,
        "restore_window": restore_client_window,
    },
}


def service(service_id) -> dict | None:
    return SERVICES.get(str(service_id or "").strip())


def status_text(service_id, status=None) -> str:
    entry = service(service_id)
    if entry is None:
        return ""
    if status is None:
        status = (_tools_text_status(tools_guard()) if service_id == "microclient_tools"
                  else entry["status"]())
    installed = status.get("installed", status.get("plugin_installed", False))
    if not installed:
        return "未安装"
    if service_id == "microclient_tools":
        if status.get("last_error"):
            return f"已安装 · 守护中 · 上次出错：{status['last_error']}"
        parts = ["缩放屏蔽 " + ("开" if status.get("hide_scaling", True) else "关"),
                 f"已拦下 {status.get('closed_total', 0)} 个缩放提示"]
        if status.get("hidden_total"):
            parts.append(f"隐藏窗口 {status['hidden_total']} 次")
        if status.get("locked_total"):
            parts.append(f"纠正尺寸 {status['locked_total']} 次")
        return "已安装 · 守护中 · " + " · ".join(parts)
    if status.get("last_error"):
        return f"已安装 · 上次出错：{status['last_error']}"
    if status.get("cleaned_runs"):
        return f"已安装 · 已清理 {status['cleaned_runs']} 次（{status.get('removed_total', 0)} 项）"
    return "已安装 · 等待微端退出"


def ensure_all_started(plugins=(), settings=None) -> None:
    """Start every installed service; plugin objects supply their panel config."""
    for plugin in plugins:
        entry = service(getattr(plugin, "resident_service", ""))
        if entry is None:
            continue
        try:
            entry["ensure"](plugin, settings)
        except Exception:  # noqa: BLE001 - one broken service must not stop the others
            continue
