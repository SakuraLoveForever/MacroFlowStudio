"""Read-only foreground identity check for the bound Rift battle."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

import psutil

from macroflow.input import wininput


_BATTLE_TITLE = '生死狙击微端战斗'
_BATTLE_CLASS = 'UnityWndClass'


def _root_identity(hwnd):
    user = wininput.user32
    if not wininput.is_window(hwnd) or user.GetAncestor(hwnd, wininput.GA_ROOT) != hwnd:
        return 0, 0
    pid = wintypes.DWORD()
    thread = user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, thread


class BattleWindowGuard:
    def __init__(self, process):
        self._pid = process.pid
        self._created_at = process.create_time()

    def is_foreground(self):
        user = wininput.user32
        hwnd = user.GetForegroundWindow()
        if not hwnd:
            return False
        pid, thread = _root_identity(hwnd)
        if pid != self._pid or not thread or not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
            return False
        try:
            if psutil.Process(pid).create_time() != self._created_at:
                return False
        except psutil.Error:
            return False

        title = ctypes.create_unicode_buffer(len(_BATTLE_TITLE) + 2)
        class_name = ctypes.create_unicode_buffer(len(_BATTLE_CLASS) + 2)
        user.GetWindowTextW(hwnd, title, len(title))
        user.GetClassNameW(hwnd, class_name, len(class_name))
        return (title.value == _BATTLE_TITLE and class_name.value == _BATTLE_CLASS
                and _root_identity(hwnd) == (pid, thread) and user.GetForegroundWindow() == hwnd)
