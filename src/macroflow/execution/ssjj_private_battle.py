"""Own and protect one private x86 launcher and its exact suspended Unity child."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import RLock

import psutil
import pywintypes
import win32api
import win32con
import win32event
import win32process

from .adventure_background_guard import BattleSessionDetach, frida_native_deadline, wait_battle_agent
from .adventure_desktop import BackgroundProcess
from .ssjj_private_desktop import is_private_desktop


_FRIDA_VERSION = '17.26.1'
_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
for _name in ('GetProcessId', 'GetThreadId', 'GetProcessIdOfThread'):
    _function = getattr(_kernel, _name)
    _function.argtypes, _function.restype = (wintypes.HANDLE,), wintypes.DWORD


def _alive(handle):
    return win32event.WaitForSingleObject(handle, 0) == win32event.WAIT_TIMEOUT


class _SuspendedChild:
    def __init__(self, process, process_handle, thread_handle, tid):
        self.process, self._process_handle, self._thread_handle, self._tid = process, process_handle, thread_handle, tid
        self._attempted = self._closed = False

    def _held(self):
        return (not self._closed and _alive(self._process_handle) and _alive(self._thread_handle)
                and _kernel.GetProcessId(int(self._process_handle)) == self.process.pid
                and _kernel.GetThreadId(int(self._thread_handle)) == self._tid
                and _kernel.GetProcessIdOfThread(int(self._thread_handle)) == self.process.pid
                and self.process.is_running())

    def resume(self, *, guard_ready):
        if self._attempted or not self._held() or guard_ready() is not True or not self._held():
            return False
        self._attempted = True
        return win32process.ResumeThread(self._thread_handle) == 1

    def abort(self):
        if self._attempted or self._closed:
            return False
        if self._held():
            win32api.TerminateProcess(self._process_handle, 1)
        return win32event.WaitForSingleObject(self._process_handle, 3000) == win32event.WAIT_OBJECT_0

    def close(self):
        if self._closed:
            return True
        if _alive(self._process_handle):
            return False
        self._thread_handle.Close()
        self._process_handle.Close()
        self._closed = True
        return True


class _CreateGate:
    def __init__(self, launcher_process, launcher_handle, child_exe, token, *, desktop_name=None):
        if (type(token) is not str or not token or len(token) > 17000 or not token.isascii()
                or any(character.isspace() for character in token)):
            raise ValueError('Invalid expected launch token')
        self.launcher = launcher_process
        self._handle = launcher_handle  # Borrowed; the caller keeps the original owner handle open.
        self._child_path = Path(child_exe).resolve(strict=True)
        self._token = token
        if desktop_name is not None and (type(desktop_name) is not str or desktop_name.count('\\') != 1
                                         or not all(desktop_name.split('\\')) or '\x00' in desktop_name):
            raise ValueError('Invalid expected launcher desktop')
        self._desktop_name = desktop_name
        self._queue = Queue()
        self._last_denial = self._resume_outcome = None
        self._session = self._detach = self._script = self._child = None
        self._state = 'idle'

    def prepare(self):
        """Call while the exact launcher's initial thread is still suspended."""
        import frida

        if (self._state != 'idle' or frida.__version__ != _FRIDA_VERSION or not self.launcher.is_running()
                or not _alive(self._handle) or _kernel.GetProcessId(int(self._handle)) != self.launcher.pid):
            return False
        expected = {'launcherPid': self.launcher.pid, 'launcherPath': str(Path(self.launcher.exe()).resolve(strict=True)),
                    'ownerPid': os.getpid(), 'childPath': str(self._child_path), 'token': self._token,
                    'desktopName': self._desktop_name}
        self._state = 'preparing'
        try:
            with frida_native_deadline(7):
                self._session = frida.attach(self.launcher.pid)
            self._detach = BattleSessionDetach(self._session, self.launcher)
            source = Path(__file__).with_name('ssjj_private_battle_create.js').read_text(encoding='utf-8')
            marker = '__OWNED_CREATE_PROCESS__'
            if source.count(marker) != 1:
                raise RuntimeError()
            with frida_native_deadline(3):
                self._script = self._session.create_script(source.replace(marker, json.dumps(expected)))

            def receive(message, _data):
                payload = message.get('payload')
                if (message.get('type') == 'send' and isinstance(payload, dict)
                        and payload.get('kind') == 'owned_suspended_child'):
                    self._queue.put_nowait(payload)
                elif (message.get('type') == 'send' and isinstance(payload, dict)
                        and payload.get('kind') == 'owned_create_denied'):
                    self._last_denial = {key: payload[key] for key in ('reason', 'flags')}
                elif (message.get('type') == 'send' and isinstance(payload, dict)
                        and payload.get('kind') == 'owned_create_resume'):
                    self._resume_outcome = payload.get('outcome')
                elif message.get('type') == 'error':
                    self._state = 'native_error'

            if not wait_battle_agent(self._script, receive, timeout=5) or self._state != 'preparing':
                raise RuntimeError()
        except Exception:
            self._state = 'prepare_failed'
            raise RuntimeError('Owned launcher native gate was not confirmed') from None
        self._state = 'ready'
        return True

    def take(self, *, timeout=15):
        if self._state not in ('ready', 'native_error') or self._child is not None or not 0 < timeout <= 60:
            return None
        try:
            result = self._queue.get(timeout=timeout)
        except Empty:
            return None
        proc = pywintypes.HANDLE(int(result['process_handle'], 16))
        thread = pywintypes.HANDLE(int(result['thread_handle'], 16))
        pid, tid = result['pid'], result['tid']
        try:
            if (_kernel.GetProcessId(int(proc)) != pid or _kernel.GetThreadId(int(thread)) != tid
                    or _kernel.GetProcessIdOfThread(int(thread)) != pid or not _alive(proc) or not _alive(thread)):
                raise RuntimeError()
            process = psutil.Process(pid)
            child = self._child = _SuspendedChild(process, proc, thread, tid)
            argv = process.cmdline()
            if (Path(process.exe()).resolve() != self._child_path or process.ppid() != self.launcher.pid
                    or argv.count('--la') != 1 or argv[argv.index('--la') + 1] != self._token):
                raise RuntimeError()
        except Exception:
            self._state = 'child_unconfirmed'
            if self._child is not None:
                self._child.abort()
            else:
                thread.Close()
                proc.Close()
            raise RuntimeError('Owned suspended child identity was not confirmed') from None
        self._state = 'held'
        return child

    def status(self):
        result = {'state': self._state}
        if self._last_denial is not None:
            result['last_denial'] = self._last_denial.copy()
        if self._resume_outcome is not None:
            result['launcher_resume'] = self._resume_outcome
        if self._script is not None and not self._session.is_detached:
            try:
                with frida_native_deadline(2):
                    native = self._script.exports_sync.status()
                result.update({key: native[key] for key in (
                    'denied', 'accepted', 'native_create_failed', 'denied_resume', 'deferred_resume')})
                result['native_state'] = native['state']
            except Exception:
                result['native_state'] = 'unavailable'
        return result

    def close(self):
        if self._state == 'closed':
            return True
        if _alive(self._handle) or not self._queue.empty() or (self._child is not None and not self._child.close()):
            return False
        if self._detach is not None and not self._detach.wait():
            return False
        self._state = 'closed'
        return True


def _filetimes(handle):
    function = _kernel.GetProcessTimes
    function.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    function.restype = wintypes.BOOL
    stamps = [wintypes.FILETIME() for _ in range(4)]
    if not function(int(handle), *(ctypes.byref(stamp) for stamp in stamps)):
        raise ctypes.WinError(ctypes.get_last_error())
    return tuple(stamp.dwHighDateTime << 32 | stamp.dwLowDateTime for stamp in stamps[:2])


class PrivateBattle:
    """Keep the exact native handles until the private launcher and Unity have exited."""

    def __init__(self, desktop, launcher_path, unity_path):
        self.desktop = desktop
        self.launcher_path = Path(launcher_path).resolve(strict=True)
        self.unity_path = Path(unity_path).resolve(strict=True)
        if (self.launcher_path.name.casefold() != 'wdlauncher.exe'
                or self.unity_path.name.casefold() != 'ssjj_battleclient_unity.exe'):
            raise ValueError('Expected the verified launcher and Unity images')
        self.launcher = self._launcher_thread = self._create_gate = self._child = None
        self._guard = self._script = self._cursor_detach = None
        self._lock = RLock()
        self._cancelled = self._launcher_resume_attempted = self._protecting = False
        self._state, self._error, self._hooks = 'new', None, 0

    def start(self, argv, token, *, env=None):
        import frida

        with self._lock:
            if (self._state != 'new' or self._cancelled or frida.__version__ != _FRIDA_VERSION
                    or not is_private_desktop(self.desktop)):
                raise RuntimeError('The private launcher preflight was not confirmed')
            if (not isinstance(argv, (tuple, list)) or len(argv) != 2 or not all(type(arg) is str for arg in argv)
                    or Path(argv[0]).resolve() != self.launcher_path):
                raise ValueError('Unexpected private launcher command')
            self._state = 'preparing'
            startup = win32process.STARTUPINFO()
            startup.lpDesktop = self.desktop.station + '\\' + self.desktop.name
            startup.dwFlags = win32con.STARTF_USESHOWWINDOW | win32con.STARTF_FORCEOFFFEEDBACK
            startup.wShowWindow = win32con.SW_SHOWNOACTIVATE
            try:
                handle, self._launcher_thread, pid, _ = win32process.CreateProcess(
                    str(self.launcher_path), subprocess.list2cmdline(argv), None, None, False,
                    win32con.CREATE_NO_WINDOW | win32con.CREATE_UNICODE_ENVIRONMENT | win32con.CREATE_SUSPENDED,
                    {**(os.environ if env is None else env), 'SSJJ_DISABLE_UPDATE2': 'true'},
                    str(self.launcher_path.parent), startup)
                self.launcher = BackgroundProcess(handle, pid)
                launcher = psutil.Process(pid)
                if Path(launcher.exe()).resolve() != self.launcher_path:
                    raise RuntimeError('Unexpected suspended launcher image')
                self._create_gate = _CreateGate(launcher, handle, self.unity_path, token, desktop_name=startup.lpDesktop)
                if not self._create_gate.prepare() or not is_private_desktop(self.desktop):
                    raise RuntimeError('The private launcher creation fence was not confirmed')
                self._launcher_resume_attempted = True
                if win32process.ResumeThread(self._launcher_thread) != 1:
                    raise RuntimeError('The private launcher resume was not confirmed')
                self._launcher_thread.Close()
                self._launcher_thread = None
                self._state = 'awaiting_child'
                return self.launcher
            except Exception:
                self._state, self._error = 'unresolved', 'Could not arm the private Unity launcher'
                self.abort_unstarted_launcher()
                raise RuntimeError(self._error) from None

    def abort_unstarted_launcher(self):
        with self._lock:
            if self.launcher is None or self._launcher_thread is None or self._launcher_resume_attempted:
                return False
            try:
                handle = self.launcher.handle
                if _alive(handle):
                    win32api.TerminateProcess(handle, 1)
                return win32event.WaitForSingleObject(handle, 3000) == win32event.WAIT_OBJECT_0
            except Exception:
                return False

    def cancel_pending(self):
        with self._lock:
            self._cancelled = True

    def _claim_child(self, timeout):
        return self._create_gate.take(timeout=timeout)

    def _install_cursor_guard(self, process):
        import frida

        with frida_native_deadline(5):
            self._guard = frida.attach(process.pid)
            self._cursor_detach = BattleSessionDetach(self._guard, process)
            source = Path(__file__).with_name('ssjj_private_battle_cursor.js').read_text(encoding='utf-8')
            self._script = self._guard.create_script(source)
            self._script.load()
            self._script.exports_sync.install(process.pid, str(self.unity_path))

    def _cursor_ready(self):
        if self._cancelled or self._guard.is_detached or self._script.is_destroyed:
            return False
        if not is_private_desktop(self.desktop):
            return False
        with frida_native_deadline(3):
            status = self._script.exports_sync.status()
        return (status.get('state') == 'ready' and status.get('hooks') == 4
                and status.get('native_hooks') in (3, 4) and status.get('blocked') == 0)

    def protect_child(self, *, timeout=40):
        with self._lock:
            if self._state != 'awaiting_child' or self._protecting or not 0 < timeout <= 60:
                raise RuntimeError('No exact private Unity child is expected')
            self._protecting = True
        stage = 'holding the exact child'
        try:
            self._child = self._claim_child(timeout)
            if self._child is None:
                raise RuntimeError('The exact private child was not produced')
            with self._lock:
                if self._cancelled:
                    raise InterruptedError()
            stage = 'installing the cursor guard'
            self._install_cursor_guard(self._child.process)
            with self._lock:
                if self._cancelled or not self._child.resume(guard_ready=self._cursor_ready):
                    raise RuntimeError('The guarded primary thread was not released')
                self._state, self._hooks = 'guarded', 4
                return self._child.process
        except Exception:
            with self._lock:
                self._state, self._error = 'unresolved', f'Private Unity could not start while {stage}'
                self.abort_suspended_unity()
            raise RuntimeError(self._error) from None
        finally:
            with self._lock:
                self._protecting = False

    def abort_suspended_unity(self):
        with self._lock:
            try:
                return self._child is not None and self._child.abort()
            except Exception:
                return False

    @property
    def guarded_process(self):
        with self._lock:
            if self._state != 'guarded':
                return None
            if not self._child.process.is_running():
                self._state = 'returning'
                return None
            if self._guard.is_detached or self._script.is_destroyed:
                self._state, self._error = 'unresolved', 'Private Unity lost its cursor protection'
                return None
            return self._child.process

    def status(self):
        with self._lock:
            if self._state == 'guarded':
                self.guarded_process
            return {'state': self._state, 'error': self._error, 'hook_count': self._hooks,
                    'launcher_pid': self.launcher.pid if self.launcher is not None else None,
                    'unity_pid': self._child.process.pid if self._child is not None else None}

    @property
    def physically_exited(self):
        with self._lock:
            if self._protecting:
                return False
            if self._state == 'closed' or self.launcher is None:
                return True
            try:
                if _alive(self.launcher.handle) or self._child is not None and self._child.process.is_running():
                    return False
                birth, exit_time = _filetimes(self.launcher.handle)
                for pid, parent in psutil._ppid_map().items():
                    if parent != self.launcher.pid:
                        continue
                    try:
                        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION | win32con.SYNCHRONIZE,
                                                      False, pid)
                    except Exception:
                        if psutil.pid_exists(pid):
                            return False
                        continue
                    try:
                        if _alive(handle) and birth <= _filetimes(handle)[0] <= exit_time:
                            return False
                    finally:
                        handle.Close()
                return True
            except Exception:
                return False

    def close(self):
        with self._lock:
            if self._state == 'closed':
                return True
            if not self.physically_exited or self._create_gate is not None and not self._create_gate.close():
                return False
            if self._cursor_detach is not None and not self._cursor_detach.wait():
                return False
            for handle in (self._launcher_thread, self.launcher.handle if self.launcher is not None else None):
                if handle is not None:
                    handle.Close()
            self._state = 'closed'
            return True
