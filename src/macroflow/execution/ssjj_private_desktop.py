"""Read-only Win32 window proof for an already identified private Unity process."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
from functools import lru_cache
import re
from threading import get_native_id

import psutil


_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2
_UOI_IO = 6
_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x0008
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@dataclass(frozen=True)
class DesktopMembership:
    verified: bool = False
    unity_topmost: int = 0
    helper_topmost: int = 0


@lru_cache(maxsize=1)
def _desktop_api():
    api = ctypes.WinDLL('user32', use_last_error=True)
    api.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.GetUserObjectInformationW.restype = wintypes.BOOL
    api.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenInputDesktop.restype = wintypes.HANDLE
    api.CloseDesktop.argtypes = [wintypes.HANDLE]
    api.CloseDesktop.restype = wintypes.BOOL
    api.GetThreadDesktop.argtypes = [wintypes.DWORD]
    api.GetThreadDesktop.restype = wintypes.HANDLE
    api.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    api.GetWindowThreadProcessId.restype = wintypes.DWORD
    api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    api.GetClassNameW.restype = ctypes.c_int
    api.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    api.GetWindowLongW.restype = wintypes.LONG
    api.EnumDesktopWindows.argtypes = [wintypes.HANDLE, _ENUM_PROC, wintypes.LPARAM]
    api.EnumDesktopWindows.restype = wintypes.BOOL
    api.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
    api.EnumWindows.restype = wintypes.BOOL
    return api


def _input_state(api, handle):
    value = wintypes.BOOL()
    if not handle or not api.GetUserObjectInformationW(
        handle, _UOI_IO, ctypes.byref(value), ctypes.sizeof(value), None,
    ):
        return None
    return bool(value.value)


def _private_handle(api, desktop):
    if desktop is None or desktop.handle is None or getattr(desktop, 'visible', False):
        return None
    handle = int(desktop.handle)
    name = ctypes.create_unicode_buffer(256)
    if (_input_state(api, handle) is False and api.GetUserObjectInformationW(
            handle, _UOI_NAME, name, ctypes.sizeof(name), None) and name.value == desktop.name):
        return handle
    return None


def is_private_desktop(desktop):
    """Confirm the named desktop handle is still non-input without switching to it."""
    try:
        return _private_handle(_desktop_api(), desktop) is not None
    except (OSError, TypeError, ValueError):
        return False


def _owned_windows(api, enumerate_windows, pid):
    matches = []
    complete = True

    @_ENUM_PROC
    def visit(hwnd, _):
        nonlocal complete
        owner = wintypes.DWORD()
        if not api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)) or not owner.value:
            complete = False
            ctypes.set_last_error(1400)  # ERROR_INVALID_WINDOW_HANDLE
            return False
        if owner.value == pid:
            matches.append(hwnd)
        return True

    ctypes.set_last_error(0)
    return matches if enumerate_windows(visit) and complete else None


def _prove_membership(api, private, active, pid):
    if _input_state(api, active) is not True:
        return DesktopMembership()
    private_windows = _owned_windows(api, lambda visit: api.EnumDesktopWindows(private, visit, 0), pid)
    if not private_windows:
        return DesktopMembership()
    name = ctypes.create_unicode_buffer(256)
    unity = False
    unity_topmost = helper_topmost = 0
    for hwnd in private_windows:
        if not api.GetClassNameW(hwnd, name, len(name)):
            return DesktopMembership()
        is_unity = name.value == 'UnityWndClass'
        unity |= is_unity
        ctypes.set_last_error(0)
        style = api.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if not style and ctypes.get_last_error():
            return DesktopMembership()
        if style & _WS_EX_TOPMOST:
            if is_unity:
                unity_topmost += 1
            else:
                helper_topmost += 1
    if not unity:
        return DesktopMembership(helper_topmost=helper_topmost)

    input_windows = _owned_windows(api, lambda visit: api.EnumDesktopWindows(active, visit, 0), pid)
    if input_windows is None:
        # A false return, even with last error zero, cannot prove absence.
        # EnumWindows is an independent scan only when this thread is on input.
        host = api.GetThreadDesktop(get_native_id())  # Borrowed handle, never close.
        if _input_state(api, host) is not True or _input_state(api, active) is not True:
            return DesktopMembership(unity_topmost=unity_topmost, helper_topmost=helper_topmost)
        input_windows = _owned_windows(api, lambda visit: api.EnumWindows(visit, 0), pid)
    verified = (not unity_topmost and input_windows == [] and _input_state(api, active) is True
                and _input_state(api, private) is False)
    return DesktopMembership(verified, unity_topmost, helper_topmost)


def inspect_private_unity_windows(process, desktop):
    """Prove the private Unity roots are non-topmost and absent from the input desktop."""
    if process is None or desktop is None or desktop.handle is None:
        return DesktopMembership()
    try:
        if not process.is_running():
            return DesktopMembership()
        api = _desktop_api()
        private = _private_handle(api, desktop)
        if private is None:
            return DesktopMembership()
        active = api.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
        if not active or active == private:
            return DesktopMembership()  # Never close the owner's borrowed private handle.
        try:
            report = _prove_membership(api, private, active, process.pid)
        finally:
            released = api.CloseDesktop(active)
        return report if released and process.is_running() else replace(report, verified=False)
    except (OSError, TypeError, ValueError, psutil.Error):
        return DesktopMembership()


def owns_private_unity_windows(process, desktop):
    return inspect_private_unity_windows(process, desktop).verified


def open_private_unity_desktop(process):
    """Find a previous MacroFlow desktop without relying on cross-process thread handles."""
    import win32service

    from .adventure_desktop import BackgroundDesktop, DESKTOP_PREFIX

    matched = None
    try:
        for name in win32service.GetProcessWindowStation().EnumDesktops():
            if re.fullmatch(DESKTOP_PREFIX + '[0-9a-f]{32}', name) is None:
                continue
            desktop = BackgroundDesktop(name=name)
            keep = False
            try:
                if owns_private_unity_windows(process, desktop):
                    if matched is not None:
                        return None
                    matched, keep = desktop, True
            finally:
                if not keep:
                    desktop.close()
        result, matched = matched, None
        return result
    finally:
        if matched is not None:
            matched.close()
