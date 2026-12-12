"""Launch and identify the independent client hosted by a private desktop."""
from __future__ import annotations

from contextlib import contextmanager
import os
import sys
from pathlib import Path
from threading import RLock

WORKSPACE_ARGUMENT = '--private-desktop'
_session: WorkspaceSession | None = None
_execution_lock = RLock()
_execution_sessions: list['ExecutionWorkspace'] = []


class ExecutionWorkspace:
    """In-process private desktop binding scoped to an active run."""

    def __init__(self, desktop):
        self.desktop = desktop


def companion_workspace():
    """Return the companion child session only when this process launched inside a private desktop."""
    return _session


def current_workspace():
    if _session is not None:
        return _session
    with _execution_lock:
        return _execution_sessions[-1] if _execution_sessions else None


@contextmanager
def execution_workspace(desktop):
    """Bind a shared private desktop as the active workspace during execution."""
    if desktop is None:
        raise RuntimeError('私有桌面尚未就绪')
    session = ExecutionWorkspace(desktop)
    with _execution_lock:
        _execution_sessions.append(session)
    try:
        yield session
    finally:
        with _execution_lock:
            for index in range(len(_execution_sessions) - 1, -1, -1):
                if _execution_sessions[index] is session:
                    _execution_sessions.pop(index)
                    break


def workspace_command(name, home, owner_pid):
    root = Path(__file__).resolve().parents[3]
    executable = Path(sys.executable)
    if getattr(sys, 'frozen', False):
        args = [str(executable)]
        root = executable.parent
    else:
        windowless = executable.with_name('pythonw.exe')
        if windowless.is_file():
            executable = windowless
        args = [str(executable), '-m', 'macroflow.ui.app']
    args.extend([WORKSPACE_ARGUMENT, name, home, str(owner_pid)])
    env = os.environ.copy()
    if not getattr(sys, 'frozen', False):
        env['PYTHONPATH'] = os.pathsep.join([
            str(root / '.deps'), str(root / 'src'), env.get('PYTHONPATH', '')])
    return args, str(root), env


def _event_name(desktop, action):
    return f'Local\\{desktop}-{action}'


class WorkspaceCompanion:
    """One owner-side process and three small lifecycle signals."""

    def __init__(self, desktop, home):
        self.desktop = desktop
        self.home = home
        self.process = None
        self.events = {}
        self.stopping = False

    def _release(self):
        if self.process is not None:
            self.process.handle.Close()
            self.process = None
        for event in self.events.values():
            event.Close()
        self.events.clear()
        self.stopping = False

    def ensure_ready(self):
        import win32event

        if self.process is not None and self.process.poll() is not None:
            self._release()
        if self.stopping:
            raise RuntimeError('上一私有桌面实例正在退出，请稍后重试')
        if self.process is None:
            try:
                for action in ('ready', 'stop', 'activate'):
                    event = win32event.CreateEvent(None, True, False, _event_name(self.desktop.name, action))
                    self.events[action] = event
                    win32event.ResetEvent(event)
                args, cwd, env = workspace_command(self.desktop.name, self.home, os.getpid())
                self.process = self.desktop.start(args, cwd=cwd, env=env)
            except Exception:
                self._release()
                raise
        result = win32event.WaitForMultipleObjects(
            [self.process.handle, self.events['ready']], False, 30000)
        if result == win32event.WAIT_OBJECT_0 + 1:
            win32event.SetEvent(self.events['activate'])
            return
        if result == win32event.WAIT_OBJECT_0:
            self._release()
            raise RuntimeError('私有桌面中的 MacroFlow 启动失败，已保留原生桌面')
        self.stopping = True
        win32event.SetEvent(self.events['stop'])
        raise RuntimeError('等待私有桌面的 MacroFlow 启动超时，已保留原生桌面')

    def close(self):
        import win32event

        if self.process is not None and self.process.poll() is None:
            self.stopping = True
            win32event.SetEvent(self.events['stop'])
            if win32event.WaitForSingleObject(self.process.handle, 250) == win32event.WAIT_TIMEOUT:
                raise RuntimeError('私有桌面的 MacroFlow 正在退出，请稍后重试')
        self._release()


class WorkspaceSession:
    """Child-side attachment, created before QApplication or any windows."""

    def __init__(self, name, home, owner_pid):
        import win32api
        import win32con
        import win32event
        import win32service
        from macroflow.execution.adventure_desktop import BackgroundDesktop

        self.desktop = None
        self.owner = None
        self.events = {}
        if owner_pid <= 0 or owner_pid == os.getpid():
            raise ValueError('私有桌面所属进程无效')
        thread_desktop = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
        try:
            actual = win32service.GetUserObjectInformation(thread_desktop, 2)
        finally:
            # GetThreadDesktop lends the startup handle owned by Windows.
            thread_desktop.Detach()
        if actual != name:
            raise RuntimeError('MacroFlow 未在指定私有桌面启动')
        try:
            self.owner = win32api.OpenProcess(win32con.SYNCHRONIZE, False, owner_pid)
            for action in ('ready', 'stop', 'activate'):
                self.events[action] = win32event.OpenEvent(
                    win32con.SYNCHRONIZE | win32con.EVENT_MODIFY_STATE, False, _event_name(name, action))
            self.desktop = BackgroundDesktop.open_workspace(name, home)
        except Exception:
            self.close()
            raise

    def ready(self):
        import win32event
        win32event.SetEvent(self.events['ready'])

    def requested_action(self):
        import win32event

        if (win32event.WaitForSingleObject(self.owner, 0) != win32event.WAIT_TIMEOUT
                or win32event.WaitForSingleObject(self.events['stop'], 0) == win32event.WAIT_OBJECT_0):
            return 'stop'
        if win32event.WaitForSingleObject(self.events['activate'], 0) == win32event.WAIT_OBJECT_0:
            win32event.ResetEvent(self.events['activate'])
            return 'activate'
        return None

    def close(self):
        if self.desktop is not None:
            self.desktop.close()
            self.desktop = None
        if self.owner is not None:
            self.owner.Close()
            self.owner = None
        for event in self.events.values():
            event.Close()
        self.events.clear()


def prepare_workspace(args):
    """Consume internal arguments before creating any Qt objects."""
    global _session
    if WORKSPACE_ARGUMENT not in args:
        return None
    index = args.index(WORKSPACE_ARGUMENT)
    values = args[index + 1:index + 4]
    if len(values) != 3 or WORKSPACE_ARGUMENT in args[index + 1:]:
        raise ValueError('私有桌面启动参数不完整')
    name, home, owner = values
    session = WorkspaceSession(name, home, int(owner))
    del args[index:index + 4]
    _session = session
    return session


def release_workspace():
    global _session
    if _session is not None:
        _session.close()
        _session = None
