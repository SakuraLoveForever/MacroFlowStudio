"""Global hotkey service for the Qt shell.

The listener runs on a pynput thread; key events are forwarded to the Qt main
thread through signals so no Tk object is ever created here.
"""
from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from macroflow.input.input_guard import (
    RESERVED_HOTKEY_VKS, VK_F10, VK_F12, VK_F7, VK_F8, VK_F9,
)
from macroflow.input.hotkey_bindings import (
    HOTKEY_DISALLOWED_NAMES, VK_F7, VK_NAMES, binding_map, key_to_vk,
    normalize_bindings, vk_to_key_name,
)

def _pynput_vk(key: Any) -> int:
    try:
        value = getattr(key, "vk", None)
        if isinstance(value, int) and value > 0:
            return value
        inner = getattr(key, "value", None)
        value = getattr(inner, "vk", None)
        if isinstance(value, int) and value > 0:
            return value
    except Exception:
        pass
    return 0


class HotkeyService(QObject):
    """Low-level keyboard hook forwarding reserved and bound keys."""

    pressed = Signal(int)
    released = Signal(int)

    def __init__(self, on_log: Callable[[str], None] | None = None, parent=None):
        super().__init__(parent)
        self._listener = None
        self._on_log = on_log

    @property
    def running(self) -> bool:
        return bool(self._listener is not None and self._listener.running)

    def start(self) -> bool:
        if self.running:
            return True
        try:
            from pynput import keyboard
        except Exception as exc:  # pragma: no cover - depends on host hook
            self._log(f"热键监听器不可用：{exc}")
            return False

        def on_press(key, injected=False):
            try:
                if injected:
                    return
                vk = _pynput_vk(key)
                if vk:
                    self.pressed.emit(vk)
            except Exception:
                self._log("热键回调异常：" + traceback.format_exc())

        def on_release(key, injected=False):
            try:
                if injected:
                    return
                vk = _pynput_vk(key)
                if vk:
                    self.released.emit(vk)
            except Exception:
                pass

        try:
            self._listener = keyboard.Listener(on_press=on_press, on_release=on_release)
            self._listener.start()
        except Exception as exc:  # pragma: no cover - host security software
            self._listener = None
            self._log(f"热键监听器启动失败：{exc}")
            return False
        if not self._listener.running:
            self._log(
                "热键监听器启动失败：F8/F9/F10/F12 可能无法使用，"
                "请以管理员身份运行或检查安全软件是否拦截了低级键盘钩子。"
            )
            return False
        return True

    def stop(self) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass

    def _log(self, text: str) -> None:
        if self._on_log is not None:
            try:
                self._on_log(text)
            except Exception:
                pass


def reset_pressed() -> None:
    """Placeholder hook for tests; pressed-key state lives in AppContext."""
    return None


__all__ = [
    "HOTKEY_DISALLOWED_NAMES", "HotkeyService", "RESERVED_HOTKEY_VKS",
    "binding_map", "key_to_vk", "normalize_bindings", "vk_to_key_name",
    "VK_NAMES", "VK_F7", "VK_F8", "VK_F9", "VK_F10", "VK_F7", "VK_F12",
]
