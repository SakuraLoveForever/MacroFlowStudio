"""DPI 兼容层：让微端以为自己运行在 100% 缩放，从而不弹「显示比例被放大」提示。

Windows 的 AppCompatFlags\Layers 里给指定 exe 记一条 DPIUNAWARE，进程拿到的
LOGPIXELSX 就是 96；客户端自己的放大检测因此不会触发。这里只写 HKCU，不动系统目录，
可读、可删、可回滚；注册表访问可注入，测试不碰真实注册表。
"""
from __future__ import annotations

import winreg


LAYERS_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
DPI_UNAWARE = "~ DPIUNAWARE"
HIGH_DPI_AWARE = "~ HIGHDPIAWARE"


class RegistryAdapter:
    """Thin winreg wrapper; tests replace it with a dict-backed fake."""

    def get(self, key_path, name):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _kind = winreg.QueryValueEx(key, name)
                return str(value)
        except FileNotFoundError:
            return None
        except OSError:
            return None

    def set(self, key_path, name, value):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def subkeys(self, key_path):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        except OSError:
            return []

    def set_dword(self, key_path, name, value):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))

    def delete(self, key_path, name):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return False


def normalize_path(exe_path) -> str:
    return str(exe_path or "").strip().rstrip("\\")


def merge_flags(existing, flag) -> str:
    tokens = [token for token in str(existing or "").split() if token and token != "~"]
    if flag.replace("~", "").strip() not in tokens:
        tokens.append(flag.replace("~", "").strip())
    return "~ " + " ".join(tokens)


def remove_flag(existing, flag) -> str:
    target = flag.replace("~", "").strip()
    tokens = [token for token in str(existing or "").split() if token and token != "~" and token != target]
    return ("~ " + " ".join(tokens)) if tokens else ""


def apply_dpi_compat(exe_path, *, registry=None, flag=DPI_UNAWARE) -> dict:
    exe = normalize_path(exe_path)
    if not exe:
        return {"ok": False, "reason": "未指定可执行文件路径"}
    registry = registry or RegistryAdapter()
    previous = registry.get(LAYERS_KEY, exe) or ""
    updated = merge_flags(previous, flag)
    registry.set(LAYERS_KEY, exe, updated)
    return {"ok": True, "exe": exe, "before": previous, "after": updated,
            "changed": updated != previous}


def set_layers_value(exe_path, value, *, registry=None) -> dict:
    """Restore the exact AppCompatFlags value an exe had before we touched it."""
    exe = normalize_path(exe_path)
    if not exe:
        return {"ok": False, "reason": "未指定可执行文件路径"}
    registry = registry or RegistryAdapter()
    text = str(value or "").strip()
    if text:
        registry.set(LAYERS_KEY, exe, text)
    else:
        registry.delete(LAYERS_KEY, exe)
    return {"ok": True, "exe": exe, "value": text}


def remove_dpi_compat(exe_path, *, registry=None, flag=DPI_UNAWARE) -> dict:
    exe = normalize_path(exe_path)
    if not exe:
        return {"ok": False, "reason": "未指定可执行文件路径"}
    registry = registry or RegistryAdapter()
    previous = registry.get(LAYERS_KEY, exe) or ""
    if not previous:
        return {"ok": True, "exe": exe, "before": "", "after": "", "changed": False}
    updated = remove_flag(previous, flag)
    if updated:
        registry.set(LAYERS_KEY, exe, updated)
    else:
        registry.delete(LAYERS_KEY, exe)
    return {"ok": True, "exe": exe, "before": previous, "after": updated, "changed": True}


def dpi_compat_status(exe_path, *, registry=None) -> dict:
    """enabled 只认我们自己写的 DPIUNAWARE / HIGHDPIAWARE；别的 DPI 相关标记不算。"""
    exe = normalize_path(exe_path)
    registry = registry or RegistryAdapter()
    value = registry.get(LAYERS_KEY, exe) if exe else None
    tokens = {token.upper() for token in str(value or "").split() if token != "~"}
    return {
        "exe": exe,
        "value": value or "",
        "enabled": bool(tokens & {"DPIUNAWARE", "HIGHDPIAWARE"}),
        "dpi_unaware": "DPIUNAWARE" in tokens,
        "other_tokens": sorted(tokens - {"DPIUNAWARE", "HIGHDPIAWARE"}),
    }
