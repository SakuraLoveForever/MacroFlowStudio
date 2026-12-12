"""Windows key names and stored bindings without the Qt event listener."""
from __future__ import annotations

import ctypes
from typing import Any

from macroflow.input.input_guard import RESERVED_HOTKEY_VKS


# F7 是私有桌面切换键，单独处理，不参与输入守卫的保留键集合。
VK_F7 = 0x76

VK_NAMES = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "SHIFT": 0x10,
    "CTRL": 0x11, "ALT": 0x12, "PAUSE": 0x13, "CAPSLOCK": 0x14,
    "ESC": 0x1B, "SPACE": 0x20, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "END": 0x23, "HOME": 0x24, "LEFT": 0x25, "UP": 0x26,
    "RIGHT": 0x27, "DOWN": 0x28, "INSERT": 0x2D, "DELETE": 0x2E,
    "LWIN": 0x5B, "RWIN": 0x5C, "NUMLOCK": 0x90, "SCROLLLOCK": 0x91,
}
for _index in range(1, 25):
    VK_NAMES[f"F{_index}"] = 0x6F + _index

HOTKEY_DISALLOWED_NAMES = {
    "SHIFT", "CTRL", "ALT", "LWIN", "RWIN", "CAPSLOCK", "NUMLOCK",
    "SCROLLLOCK", "PAUSE",
}


def key_to_vk(text: str) -> tuple[int, str]:
    """Parse a captured key name into (virtual-key code, canonical name)."""
    value = str(text or "").strip().upper()
    if not value:
        raise ValueError("请输入按键")
    if value in VK_NAMES:
        return VK_NAMES[value], value
    if value.startswith("VK_"):
        return int(value[3:], 0), value
    if len(value) == 1:
        code = ctypes.windll.user32.VkKeyScanW(ctypes.c_wchar(value)) & 0xFF
        if code == 0xFF:
            raise ValueError(f"无法识别按键：{text}")
        return code, value
    if value.startswith("0X") or value.isdigit():
        return int(value, 0), f"VK_{int(value, 0):#x}"
    raise ValueError("请使用单个字符、F1、ENTER、SPACE、CTRL、方向键或 VK_0xNN")


def vk_to_key_name(vk: int) -> str:
    vk = int(vk) & 0xFF
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    for name, code in VK_NAMES.items():
        if code == vk:
            return name
    return f"VK_0x{vk:x}"


def normalize_bindings(raw: Any) -> list[dict]:
    """Validate saved shortcut bindings: [{"key", "vk", "script", "enabled"}]."""
    bindings: list[dict] = []
    if not isinstance(raw, (list, tuple)):
        return bindings
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip().upper()
        script = str(item.get("script", "")).strip()
        if not key or not script:
            continue
        try:
            vk = int(item.get("vk") or 0)
        except (TypeError, ValueError, OverflowError):
            vk = 0
        if vk <= 0:
            try:
                vk, _ = key_to_vk(key)
            except ValueError:
                continue
        bindings.append({
            "key": key, "vk": vk, "script": script,
            "enabled": bool(item.get("enabled", True)),
        })
    return bindings


def binding_map(bindings: list[dict]) -> dict[int, dict]:
    """Active bindings by virtual key; reserved global keys can never be bound."""
    result: dict[int, dict] = {}
    for binding in bindings:
        if not binding.get("enabled", True):
            continue
        vk = int(binding.get("vk") or 0)
        if vk <= 0 or vk == VK_F7 or vk in RESERVED_HOTKEY_VKS:
            continue
        result[vk] = binding
    return result
