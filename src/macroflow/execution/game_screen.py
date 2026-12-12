"""游戏画面模式：在「原生清晰」和「200% 拉伸」之间切换。

微端（CEF 大厅）和战斗端（Unity）的观感由两处决定：

* Unity 的 Screenmanager 注册表值：Use Native=1 表示按面板原生分辨率渲染（清晰、UI 相对小）；
  Use Native=0 则按固定 1260×840 渲染，再由 DPI 兼容层被 Windows 拉伸（UI 大、略糊，就是玩家常说的 200%）。
* 客户端 exe 的 AppCompatFlags：DPI_UNAWARE 让 Windows 负责拉伸；没有这条就按原生像素渲染。

这里把两处一起改，调用方只需要选一个模式。
"""
from __future__ import annotations

import winreg

from . import dpi_compat


WOODUAN_ROOT = r"Software\Wooduan"
GAME_KEY_HINT = "SSJJ-4399"
WIDTH_SUFFIX = "Screenmanager Resolution Width_h182942802"
HEIGHT_SUFFIX = "Screenmanager Resolution Height_h2627697771"
NATIVE_SUFFIX = "Screenmanager Resolution Use Native_h1405027254"
FULLSCREEN_SUFFIX = "Screenmanager Fullscreen mode_h3630240806"
STRETCH_SIZE = (1260, 840)

MODES = {"native": "原生清晰", "stretch": "200% 拉伸（兼容）"}


def game_keys(registry=None):
    """All Wooduan subkeys that carry Unity screen settings."""
    registry = registry or dpi_compat.RegistryAdapter()
    found = []
    for name in registry.subkeys(WOODUAN_ROOT):
        path = f"{WOODUAN_ROOT}\\{name}"
        if registry.get(path, NATIVE_SUFFIX) is not None:
            found.append(path)
    return found


def _read_dword(registry, path, name):
    value = registry.get(path, name)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def read_screen_mode(registry=None) -> dict:
    registry = registry or dpi_compat.RegistryAdapter()
    for path in game_keys(registry):
        native = _read_dword(registry, path, NATIVE_SUFFIX)
        width = _read_dword(registry, path, WIDTH_SUFFIX)
        height = _read_dword(registry, path, HEIGHT_SUFFIX)
        return {"key": path, "use_native": native, "width": width, "height": height,
                "mode": "native" if native else "stretch"}
    return {"key": "", "use_native": None, "width": None, "height": None, "mode": "unknown"}


def _set_dword(registry, path, name, value):
    registry.set_dword(path, name, value)


def snapshot_screen(registry=None) -> dict:
    """Record every screen-related value before we touch anything (for uninstall)."""
    registry = registry or dpi_compat.RegistryAdapter()
    snapshot = {}
    for path in game_keys(registry):
        snapshot[path] = {
            NATIVE_SUFFIX: _read_dword(registry, path, NATIVE_SUFFIX),
            WIDTH_SUFFIX: _read_dword(registry, path, WIDTH_SUFFIX),
            HEIGHT_SUFFIX: _read_dword(registry, path, HEIGHT_SUFFIX),
            FULLSCREEN_SUFFIX: _read_dword(registry, path, FULLSCREEN_SUFFIX),
        }
    return snapshot


def restore_screen(snapshot, *, registry=None) -> int:
    """Write the recorded values back; returns how many values were rewritten."""
    registry = registry or dpi_compat.RegistryAdapter()
    restored = 0
    for path, values in (snapshot or {}).items():
        for name, value in (values or {}).items():
            if value is None:
                continue
            _set_dword(registry, path, name, value)
            restored += 1
    return restored


def apply_screen_mode(mode, *, exes=(), registry=None, dpi_apply=None, dpi_remove=None,
                      before=None) -> dict:
    """Switch the Unity render size and the client DPI layer together."""
    if mode not in MODES:
        raise ValueError(f"未知画面模式：{mode}")
    registry = registry or dpi_compat.RegistryAdapter()
    apply_dpi = dpi_apply or dpi_compat.apply_dpi_compat
    remove_dpi = dpi_remove or dpi_compat.remove_dpi_compat
    result = {"mode": mode, "changed": [], "dpi": [],
              "screen_before": before if before is not None else snapshot_screen(registry)}
    for path in game_keys(registry):
        if mode == "native":
            _set_dword(registry, path, NATIVE_SUFFIX, 1)
        else:
            _set_dword(registry, path, NATIVE_SUFFIX, 0)
            _set_dword(registry, path, WIDTH_SUFFIX, STRETCH_SIZE[0])
            _set_dword(registry, path, HEIGHT_SUFFIX, STRETCH_SIZE[1])
        _set_dword(registry, path, FULLSCREEN_SUFFIX, 1)
        result["changed"].append(path)
    for exe in exes:
        if mode == "native":
            outcome = remove_dpi(exe)
            result["dpi"].append({"exe": str(exe), "dpi_unaware": False,
                                  "changed": bool(outcome.get("changed"))})
        else:
            outcome = apply_dpi(exe)
            result["dpi"].append({"exe": str(exe), "dpi_unaware": True,
                                  "changed": bool(outcome.get("changed"))})
    result["ok"] = bool(result["changed"] or result["dpi"])
    return result
