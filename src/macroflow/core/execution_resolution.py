"""Execution display transitions and window bounds, without Qt or platform imports."""
from __future__ import annotations

from macroflow.core.resolution import build_resolution_action


def apply_execution_resolution(settings, *, capture, apply, fit, log):
    """Return (applied, saved style); skips/failures leave the owner's state intact."""
    name = str(settings.get("execution_resolution") or "").strip()
    if not name:
        return False, None
    try:
        action = build_resolution_action(settings, name)
    except (ValueError, KeyError):
        return False, None
    try:
        device, restore = capture(action)
    except Exception:
        device, restore = None, None
    try:
        apply(action)
        fit()
    except Exception as exc:       # 分辨率失败不该挡住脚本/工作流本身
        log(f"执行前分辨率应用失败：{exc}")
        return False, None
    # 勾了「执行结束恢复」才记下执行前的显示状态。
    saved = ((device, restore)
             if restore and settings.get("restore_resolution_after_run", True)
             else None)
    return True, saved


def restore_execution_resolution(saved, *, restore, fit, log):
    """Restore a style already consumed by its owner, including the original logs."""
    if not saved:
        return
    device, action = saved
    try:
        restore(device, action)
        fit()
        log(f"执行结束：恢复 {action.get('name', '')} 分辨率与缩放。")
    except Exception as exc:
        log(f"执行结束恢复分辨率失败：{exc}")


def fit_geometry(geometry, area):
    """Clamp (x, y, width, height) to the screen's available rectangle."""
    x, y, width, height = geometry
    left, top, available_width, available_height = area
    width = min(width, available_width)
    height = min(height, available_height)
    x = min(max(x, left), left + available_width - width)
    y = min(max(y, top), top + available_height - height)
    return x, y, width, height
