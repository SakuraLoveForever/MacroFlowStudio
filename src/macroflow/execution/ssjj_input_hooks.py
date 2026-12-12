"""ZeusTool-style background input hooks for one verified SSJJ battle.

The project's reverse analysis confirmed that the vendor client virtualizes the
Windows keyboard-state and foreground-window queries from inside the game
process. This module installs the same kind of Frida hooks for a battle that
MacroFlow owns, so scripted keys keep reaching the client when its window is
not the foreground window.

Only the input/focus queries with confirmed behavior are hooked. The raw-input
and SendInput entries stay on their original path because their packet
semantics were not recovered, so this module does not synthesize mouse motion.

The live game ignores these keyboard queries while unfocused, so this module is a
diagnostic tool only; background execution uses the Mono input channel instead.
"""

import ctypes
from pathlib import Path
import time

import psutil

from .adventure_background_guard import BattleSessionDetach, frida_native_deadline
from .ssjj_private_desktop import _desktop_api, _owned_windows


BATTLE_EXE = 'SSJJ_BattleClient_Unity.exe'
HOOK_COUNT = 6
MAX_KEYS = 8
MAX_LEASE_MS = 5000
DEFAULT_LEASE_MS = 600
KEYS = {
    'W': 0x57, 'A': 0x41, 'S': 0x53, 'D': 0x44, 'Space': 0x20, 'Shift': 0x10,
    'CapsLock': 0x14, 'E': 0x45, 'P': 0x50, 'F': 0x46, 'R': 0x52, 'Y': 0x59,
    'One': 0x31, 'Two': 0x32, 'LButton': 0x01, 'RButton': 0x02,
}


class InputHookUnavailable(RuntimeError):
    """The verified battle cannot accept a background input hook."""


def unity_window(process):
    """Return the pid's top-level UnityWndClass window on the current desktop."""
    api = _desktop_api()
    windows = _owned_windows(api, lambda visit: api.EnumWindows(visit, 0), process.pid)
    if not windows:
        return None
    name = ctypes.create_unicode_buffer(256)
    for hwnd in windows:
        if api.GetClassNameW(hwnd, name, len(name)) and name.value == 'UnityWndClass':
            return int(hwnd)
    return None


def battle_pids():
    """All running Unity battle processes; the hook session requires exactly one."""
    pids = []
    for entry in psutil.process_iter(['name']):
        if (entry.info.get('name') or '').lower() == BATTLE_EXE.lower():
            pids.append(entry.pid)
    return pids


def desktop_battle(pid):
    """Bind one normal-desktop battle: exact process identity and Unity window."""
    try:
        process = psutil.Process(pid)
    except psutil.Error as exc:
        raise InputHookUnavailable('无法确认战斗进程') from exc
    try:
        if not process.is_running():
            raise InputHookUnavailable('战斗进程已退出')
        if (process.name() or '').lower() != BATTLE_EXE.lower():
            raise InputHookUnavailable('目标进程不是 Unity 战斗端')
    except psutil.Error as exc:
        raise InputHookUnavailable('无法确认战斗进程身份') from exc
    try:
        pids = battle_pids()
    except psutil.Error as exc:
        raise InputHookUnavailable('无法枚举战斗进程') from exc
    if pids != [pid]:
        raise InputHookUnavailable('战斗端不是唯一实例，无法确认后台输入归属')
    hwnd = unity_window(process)
    if hwnd is None:
        raise InputHookUnavailable('未找到战斗端 Unity 窗口')
    return process, hwnd


def _read_source():
    return Path(__file__).with_suffix('.js').read_text(encoding='utf-8')


class BackgroundInput:
    """One armed hook session; every key carries a lease that expires on its own."""

    def __init__(self, process, hwnd, script, exports, detach):
        self.process = process
        self.hwnd = int(hwnd)
        self.script = script
        self._exports = exports
        self._detach = detach
        self._closed = False

    def _running(self):
        try:
            return self.process.is_running()
        except psutil.Error:
            return False

    @property
    def valid(self):
        return not self._closed and self._running()

    def _require(self):
        if not self.valid:
            raise InputHookUnavailable('战斗进程已退出，后台输入不可用')

    def status(self):
        self._require()
        with frida_native_deadline(.5):
            result = self._exports.status()
        if not isinstance(result, dict):
            raise InputHookUnavailable('未收到后台输入钩子状态')
        if result.get('failure') is not None:
            raise InputHookUnavailable(f'后台输入钩子异常：{result["failure"]}')
        return result

    def set_keys(self, names, *, lease_ms=DEFAULT_LEASE_MS):
        self._require()
        if (not isinstance(names, (list, tuple)) or len(names) > MAX_KEYS or len(set(names)) != len(names)
                or any(name not in KEYS for name in names)):
            raise ValueError('不支持的导航按键')
        if type(lease_ms) is not int or not 20 <= lease_ms <= MAX_LEASE_MS:
            raise ValueError('后台按键租约超出范围')
        with frida_native_deadline(.5):
            result = self._exports.set_keys(list(names), lease_ms)
        if not isinstance(result, dict) or result.get('keys') != list(names):
            raise InputHookUnavailable('未收到后台按键确认')

    def arm(self):
        self._require()
        with frida_native_deadline(.5):
            result = self._exports.arm(self.hwnd)
        if not isinstance(result, dict) or result.get('armed') is not True or result.get('target') != self.hwnd:
            raise InputHookUnavailable('未收到后台窗口确认')

    def release_all(self):
        self._require()
        with frida_native_deadline(.5):
            result = self._exports.release_all()
        if not isinstance(result, dict) or result.get('released') is not True:
            raise InputHookUnavailable('未收到后台按键释放确认')

    def close(self):
        if self._closed:
            return
        try:
            if self._running():
                try:
                    self.release_all()
                finally:
                    with frida_native_deadline(.5):
                        result = self._exports.dispose()
                    if not isinstance(result, dict) or result.get('disposed') is not True:
                        raise InputHookUnavailable('未收到后台输入钩子停止确认')
        except Exception:
            if self._running():
                raise
        finally:
            if not self._detach.wait():
                raise InputHookUnavailable('后台输入钩子尚未完成分离')
            self._closed = True


def open_input_hooks(process, hwnd, *, verify=None):
    """Attach, prove the game polls the hooked queries, then arm the target window."""
    if verify is not None and verify() is not True:
        raise InputHookUnavailable('未确认本局战斗归属，停止后台输入')
    if unity_window(process) != int(hwnd):
        raise InputHookUnavailable('战斗端 Unity 窗口已变化')
    import frida

    with frida_native_deadline(4):
        session = frida.attach(process.pid)
    detach = BattleSessionDetach(session, process)
    input_hooks = None
    try:
        with frida_native_deadline(3):
            script = session.create_script(_read_source())
            script.load()
            exports = script.exports_sync
        input_hooks = BackgroundInput(process, hwnd, script, exports, detach)
        status = input_hooks.status()
        if status.get('hooks') != HOOK_COUNT:
            raise InputHookUnavailable('后台输入钩子数量与实现不符')
        deadline = time.monotonic() + 2
        while not status.get('calls'):
            if time.monotonic() >= deadline:
                raise InputHookUnavailable('未收到战斗端输入查询确认')
            time.sleep(.05)
            status = input_hooks.status()
        input_hooks.arm()
        return input_hooks
    except BaseException:
        if input_hooks is not None:
            try:
                input_hooks.close()
            except Exception:
                pass
        else:
            try:
                detach.wait(timeout=.5)
            except Exception:
                pass
        raise
