"""Pre-window ("execution activation") settings shared by scripts and workflows.

The pre-window is activated before OCR playback so a game client can be brought
forward without changing the bound target window.  Pure Windows helpers only;
no Tk objects are involved.
"""
from __future__ import annotations

import ntpath
import os

from macroflow.core.process_library import normalize_process_name
from macroflow.input.wininput import (
    WindowInfo,
    activate_window,
    enum_windows,
    get_foreground_window_info,
    is_window,
)

ACTIVATION_KEYS = ("activation_window", "activation_window_enabled",
                   "activation_window_interval_ms")


def activation_signature(raw: dict | None) -> dict[str, str] | None:
    """Keep only the persistent selector from a window or saved process."""
    if not isinstance(raw, dict):
        return None
    if "process_name" in raw:
        try:
            return {"process_name": normalize_process_name(raw["process_name"])}
        except ValueError:
            return None
    if not raw.get("title"):
        return None
    return {key: str(raw.get(key, "")) for key in ("title", "class_name", "process_path")}


def activation_settings(settings: dict | None) -> tuple[bool, dict[str, str] | None, int]:
    """Return (enabled, signature, interval_ms) stored in a script's settings."""
    data = settings if isinstance(settings, dict) else {}
    enabled = bool(data.get("activation_window_enabled", False))
    signature = activation_signature(data.get("activation_window"))
    try:
        interval = int(data.get("activation_window_interval_ms", 0) or 0)
    except (TypeError, ValueError):
        interval = 0
    return enabled, signature, max(0, interval)


def find_activation_window(signature: dict[str, str] | None) -> WindowInfo | None:
    """Locate the pre-window that still matches a saved signature."""
    if not signature:
        return None
    if "process_name" in signature:
        try:
            name = normalize_process_name(signature["process_name"]).casefold()
        except ValueError:
            return None
        matches = [item for item in enum_windows()
                   if item.title and ntpath.basename(item.process_path or "").casefold() == name]
        return matches[0] if len(matches) == 1 else None
    title = str(signature.get("title", ""))
    class_name = str(signature.get("class_name", ""))
    process_path = os.path.normcase(str(signature.get("process_path", ""))).casefold()
    foreground = get_foreground_window_info()

    def matches(item: WindowInfo, require_title: bool = True) -> bool:
        item_path = os.path.normcase(item.process_path).casefold() if item.process_path else ""
        return (
            (not require_title or not title or item.title == title)
            and (not class_name or item.class_name == class_name)
            and (not process_path or not item_path or item_path == process_path)
        )

    windows = enum_windows()
    exact = [item for item in windows if matches(item)]
    if exact:
        return next((item for item in exact if foreground and item.hwnd == foreground.hwnd), exact[0])
    compatible = [item for item in windows if matches(item, require_title=False)]
    if foreground and matches(foreground, require_title=False):
        return foreground
    return compatible[0] if len(compatible) == 1 else None


def resolve_activation_hwnd(settings: dict | None) -> int | None:
    """Resolve the script's pre-window handle, raising when it is missing."""
    enabled, signature, _interval = activation_settings(settings)
    if not enabled or not signature:
        return None
    found = find_activation_window(signature)
    if found is None:
        if "process_name" in signature:
            raise RuntimeError(f"进程 {signature['process_name']} 当前没有唯一可用的前置窗口。")
        raise RuntimeError("脚本的前置窗口当前未打开。")
    return found.hwnd


def saved_process_window_is_current(hwnd: int, process_name: str) -> bool:
    """Confirm a retained handle still identifies the unique saved process window."""
    window = find_activation_window({"process_name": process_name})
    return window is not None and window.hwnd == hwnd


def prepare_activation(hwnd: int | None, process_name: str = "") -> tuple[bool, str]:
    """Activate the pre-window before playback; returns (activated, log text)."""
    if not hwnd:
        return False, ""
    if process_name and not saved_process_window_is_current(hwnd, process_name):
        return False, "保存的进程窗口已关闭或不再唯一，已跳过前置窗口，继续执行。"
    if not process_name and not is_window(hwnd):
        return False, "前置窗口已关闭，已跳过前置窗口，继续执行。"
    if activate_window(hwnd):
        return True, "已在前置窗口准备阶段激活前置窗口。"
    return False, "前置窗口激活失败，将在脚本开始时重试。"
