"""Prove a battle belongs to one MacroFlow workspace, visible or hidden."""
from pathlib import Path
from threading import RLock, Thread
import time

import psutil

from .adventure_background_guard import BattleSessionDetach, frida_native_deadline

from .ssjj_private_desktop import _desktop_api, _owned_windows


def _desktop_names(process):
    from .adventure_desktop import _process_desktop_names
    return set(_process_desktop_names(process))


class WorkspaceBattle:
    def __init__(self, process, name):
        self.process, self.name = process, name
        self.created = process.create_time()

    def verify(self):
        import win32con
        import win32service
        import ctypes

        if not self.process.is_running() or self.process.create_time() != self.created:
            return False
        names = _desktop_names(self.process)
        if self.name not in names:
            return False
        desktop = win32service.OpenDesktop(self.name, 0, False, win32con.DESKTOP_READOBJECTS)
        try:
            api = _desktop_api()
            windows = _owned_windows(api, lambda visit: api.EnumDesktopWindows(int(desktop), visit, 0), self.process.pid)
            name = ctypes.create_unicode_buffer(256)
            return bool(windows and any(api.GetClassNameW(hwnd, name, len(name)) and name.value == 'UnityWndClass'
                                        for hwnd in windows))
        finally:
            desktop.CloseDesktop()


def workspace_battle(pid):
    process = psutil.Process(pid)
    names = _desktop_names(process)
    workspaces = {name for name in names if name.startswith('MacroFlowWorkspace-')}
    if not workspaces:
        from .workspace_instance import current_workspace
        if current_workspace() is not None:
            raise RuntimeError('战斗端不属于当前私有桌面')
        return None
    if len(workspaces) != 1:
        raise RuntimeError('战斗端的私有桌面归属不明确')
    battle = WorkspaceBattle(process, workspaces.pop())
    if not battle.verify():
        raise RuntimeError('未能确认私有桌面的 Unity 战斗窗口')
    return battle


_cursor_guards = {}
_cursor_lock = RLock()


class _CursorGuard:
    def __init__(self, process):
        import frida
        self.process = process
        self.created = process.create_time()
        self.session = self.script = None
        self.ready = False
        try:
            with frida_native_deadline(4):
                self.session = frida.attach(process.pid)
                source = Path(__file__).with_name('ssjj_private_battle_cursor.js').read_text(encoding='utf-8')
                self.script = self.session.create_script(source)
                self.script.load()
                result = self.script.exports_sync.install(process.pid, process.exe())
                if result.get('state') != 'ready' or result.get('hooks') != 4:
                    raise RuntimeError('未收到私有战斗端光标保护确认')
            self.ready = True
        except BaseException:
            if self.session is not None:
                Thread(target=self._retire, name='workspace-cursor-cleanup', daemon=True).start()
            raise

    def valid(self):
        return (self.ready and self.process.is_running() and self.process.create_time() == self.created
                and not self.session.is_detached)

    def _retire(self):
        self.ready = False
        detach = BattleSessionDetach(self.session, self.process)
        while self.session.is_detached is not True and not detach.wait(timeout=.5):
            if not detach.pending:
                detach = BattleSessionDetach(self.session, self.process)
            time.sleep(.5)

    def watch(self):
        try:
            while self.valid():
                time.sleep(.5)
        finally:
            self._retire()
            with _cursor_lock:
                key = self.process.pid, self.created
                if _cursor_guards.get(key) is self:
                    del _cursor_guards[key]


def protect_workspace_cursor(process):
    key = process.pid, process.create_time()
    with _cursor_lock:
        guard = _cursor_guards.get(key)
        if guard is not None:
            if guard.valid():
                return guard
            if guard.session.is_detached is not True:
                raise RuntimeError('私有战斗端光标保护正在清理')
            del _cursor_guards[key]
        guard = _CursorGuard(process)
        _cursor_guards[key] = guard
        Thread(target=guard.watch, name='workspace-cursor-protection', daemon=True).start()
        return guard
