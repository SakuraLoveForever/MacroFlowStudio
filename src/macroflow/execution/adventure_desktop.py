"""Run programs on the normal desktop or on a private Windows desktop."""
import ctypes
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psutil
import win32con
import win32gui

from macroflow.input.hotkey_bindings import VK_F7

from .adventure_desktop_panel import AdventureReturnPanel
from .process_threads import process_thread_ids

VK_F12 = 0x7B
DESKTOP_SWITCHDESKTOP = 0x0100
DESKTOP_PREFIX = 'MacroFlowAdventure-'
_WORKSPACE_DESKTOP_PREFIX = 'MacroFlowWorkspace-'
_RETURN_HOTKEY_ID = 1


def _user32():
    return ctypes.WinDLL('user32', use_last_error=True)


def switch_desktop(handle):
    """Make one desktop the visible input desktop of this Windows session."""
    user32 = _user32()
    user32.SwitchDesktop.argtypes = [ctypes.c_void_p]
    user32.SwitchDesktop.restype = ctypes.c_int
    if not user32.SwitchDesktop(ctypes.c_void_p(int(handle))):
        raise RuntimeError('无法切换 Windows 桌面，请检查桌面权限后重试')


def set_thread_desktop(handle):
    """Pin the calling thread to one desktop so key polling sees that desktop."""
    user32 = _user32()
    user32.SetThreadDesktop.argtypes = [ctypes.c_void_p]
    user32.SetThreadDesktop.restype = ctypes.c_int
    return bool(user32.SetThreadDesktop(ctypes.c_void_p(int(handle))))


def desktop_key_down(vk=VK_F7):
    """Read a physical key on the current desktop; low-level hooks are desktop-local."""
    user32 = _user32()
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    return bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)


def _return_hotkey_requested():
    """Process window messages and detect the return shortcut in the same queue."""
    while True:
        found, message = win32gui.PeekMessage(0, 0, 0, win32con.PM_REMOVE)
        if not found:
            return False
        hwnd, kind, identifier = message[:3]
        if not hwnd and kind == win32con.WM_HOTKEY and identifier == _RETURN_HOTKEY_ID:
            return True
        if hwnd:
            win32gui.TranslateMessage(message)
            win32gui.DispatchMessage(message)


def input_desktop():
    """Open the desktop that is currently displayed so it can be restored later."""
    import win32service
    return win32service.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)


class BackgroundProcess:
    def __init__(self, handle, pid):
        self.handle, self.pid = handle, pid

    def poll(self):
        import win32event
        import win32process
        if win32event.WaitForSingleObject(self.handle, 0) == win32event.WAIT_TIMEOUT:
            return None
        return win32process.GetExitCodeProcess(self.handle)


def _create(args, *, cwd, env, startup):
    import win32con
    import win32process
    handle, thread, pid, _tid = win32process.CreateProcess(
        args[0], subprocess.list2cmdline(args), None, None, False,
        win32con.CREATE_NO_WINDOW | win32con.CREATE_UNICODE_ENVIRONMENT,
        env, cwd, startup)
    thread.Close()
    return BackgroundProcess(handle, pid)


def launch_on_user_desktop(args, *, cwd, env):
    """Start the lobby on the native desktop with a non-activating initial window."""
    import win32con
    import win32process
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = 'WinSta0\\Default'
    startup.dwFlags = win32con.STARTF_USESHOWWINDOW | win32con.STARTF_FORCEOFFFEEDBACK
    startup.wShowWindow = win32con.SW_SHOWNOACTIVATE
    return _create(args, cwd=cwd, env=env, startup=startup)


class BackgroundDesktop:
    def __init__(self, *, name=None, workspace=False):
        import win32con
        import win32service
        if name is not None and (workspace or name.casefold().startswith(_WORKSPACE_DESKTOP_PREFIX.casefold())):
            raise RuntimeError('无法通过游戏桌面入口打开独立工作桌面')
        try:
            self._initialize(name, workspace)
            if name is not None:
                self.handle = win32service.OpenDesktop(self.name, 0, False, win32con.GENERIC_ALL)
            elif workspace:
                # CreateDesktop also attaches the caller. Keep the UI thread on its own desktop.
                with ThreadPoolExecutor(max_workers=1) as worker:
                    self.handle = worker.submit(win32service.CreateDesktop, self.name, 0, win32con.GENERIC_ALL, None).result()
            else:
                self.handle = win32service.CreateDesktop(self.name, 0, win32con.GENERIC_ALL, None)
        except Exception:
            if workspace:
                raise RuntimeError('无法创建独立工作桌面，请检查 Windows 桌面权限和资源') from None
            if name is not None:
                raise RuntimeError('无法打开已有后台桌面；未迁移或重新启动游戏，也不会回退到前台操作') from None
            raise RuntimeError('无法创建独立后台桌面，未启动游戏；不会回退到前台启动，请检查 Windows 桌面权限和资源') from None

    def _initialize(self, name, workspace):
        import win32service

        self.handle = None
        self.home = None
        self.visible = False
        self.shown_at = 0.0
        self.f12_requested = False
        self.closing = False
        self._watch = None
        self._lock = threading.RLock()
        self._launched_roots = {}
        self._workspace = workspace
        prefix = _WORKSPACE_DESKTOP_PREFIX if workspace else DESKTOP_PREFIX
        self.name = name or prefix + uuid.uuid4().hex
        self.station = win32service.GetUserObjectInformation(win32service.GetProcessWindowStation(), 2)

    @classmethod
    def open_workspace(cls, name, home):
        """Attach a new workspace client without permitting game recovery to adopt it."""
        import win32con
        import win32service

        if (not name.startswith(_WORKSPACE_DESKTOP_PREFIX)
                or not home or home.startswith(_WORKSPACE_DESKTOP_PREFIX)
                or any(character in name + home for character in '\\/\0')):
            raise ValueError('私有桌面名称或原生桌面名称无效')
        desktop = cls.__new__(cls)
        desktop._initialize(name, True)
        try:
            desktop.handle = win32service.OpenDesktop(name, 0, False, win32con.GENERIC_ALL)
            desktop.home = win32service.OpenDesktop(home, 0, False, win32con.GENERIC_ALL)
        except Exception:
            if desktop.handle is not None:
                desktop.handle.CloseDesktop()
            raise RuntimeError('无法连接私有桌面或原生桌面') from None
        return desktop

    def workspace_visible(self):
        """Query the real input desktop so independent clients agree after F7."""
        import win32con
        import win32service

        if self.handle is None:
            return False
        current = win32service.OpenInputDesktop(0, False, win32con.DESKTOP_READOBJECTS)
        try:
            return win32service.GetUserObjectInformation(current, 2) == self.name
        finally:
            current.CloseDesktop()

    def prepare_workspace_home(self):
        import win32con
        import win32service

        if not self._workspace:
            raise RuntimeError('此操作仅用于独立工作桌面')
        if self.home is None:
            self.home = win32service.OpenInputDesktop(
                0, False, win32con.DESKTOP_READOBJECTS | DESKTOP_SWITCHDESKTOP)
        return win32service.GetUserObjectInformation(self.home, 2)

    @classmethod
    def open_for_process(cls, process):
        names = {name for name in _process_desktop_names(process) if name.startswith(DESKTOP_PREFIX)}
        if not names:
            return None
        if len(names) != 1:
            raise RuntimeError('本次游戏线程分属多个后台桌面，无法确认目标；未迁移或重新启动游戏')
        if not process.is_running():
            raise RuntimeError('本次游戏进程已退出，未接管后台桌面')
        desktop = cls(name=names.pop())
        if not process.is_running():
            desktop.close()
            raise RuntimeError('本次游戏进程已退出，未接管后台桌面')
        return desktop

    def start(self, args, *, cwd, env):
        import win32con
        import win32process
        if self.handle is None:
            raise RuntimeError('后台桌面已关闭，未启动程序')
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = self.station + '\\' + self.name
        startup.dwFlags = win32con.STARTF_USESHOWWINDOW | win32con.STARTF_FORCEOFFFEEDBACK
        startup.wShowWindow = win32con.SW_SHOWNOACTIVATE
        self._live_launched_roots()
        launched = _create(args, cwd=cwd, env=env, startup=startup)
        try:
            process = psutil.Process(launched.pid)
            process.create_time()
            # The native handle must still identify a live original process;
            # a recycled PID observed by psutil must not become launch evidence.
            if launched.poll() is None and process.is_running():
                with self._lock:
                    self._launched_roots[process.pid] = process
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass  # An exited or unreadable process supplies no launch ownership proof.
        return launched

    @property
    def switchable(self):
        return self.handle is not None

    def show(self):
        with self._lock:
            if self.handle is None or self.closing:
                raise RuntimeError('后台桌面已关闭，无法切换')
            already_visible = False
            if self._workspace:
                self.visible = self.workspace_visible()
                already_visible = self.visible
            if self.visible and (not self._workspace or self._watch is not None and self._watch.is_alive()):
                return
            self._join_watch()
            if not self._workspace:
                self._release_home()
            self._ready = threading.Event()
            self._switch_complete = threading.Event()
            self._watch_error = None
            watch = threading.Thread(target=self._watch_keys, name='private-desktop-keys', daemon=True)
            watch.start()
            self._watch = watch
            try:
                if not self._ready.wait(1.0):
                    # Without a key listener the user could be trapped there.
                    raise RuntimeError('后台桌面无法接收 F7 按键，未切换桌面')
                if self._watch_error is not None:
                    message, cause = self._watch_error
                    raise RuntimeError(message) from cause
                if self.home is None:
                    try:
                        self.home = input_desktop()
                    except Exception:
                        raise RuntimeError('无法读取当前桌面，请检查桌面权限') from None
                if not already_visible:
                    switch_desktop(self.handle)
                self.shown_at = time.monotonic()
                self.visible = True
            finally:
                self._switch_complete.set()

    def hide(self):
        with self._lock:
            if self._workspace:
                self.visible = self.workspace_visible()
            if not self.visible:
                return
            if self.home is None:
                raise RuntimeError('未记录原始桌面，无法返回')
            switch_desktop(self.home)
            self.visible = False

    def _watch_keys(self):
        """Watch F7 and the game desktop's mouse return and F12 controls.

        A low-level hook only receives input while its own desktop is displayed,
        so the shown desktop needs its own polling thread while it is visible.
        """
        if not set_thread_desktop(self.handle):
            return
        panel = None
        hotkey_registered = False
        try:
            if not self._workspace:
                try:
                    win32gui.RegisterHotKey(0, _RETURN_HOTKEY_ID, win32con.MOD_NOREPEAT, VK_F7)
                    hotkey_registered = True
                    panel = AdventureReturnPanel()
                except Exception as exc:
                    action = '创建私有桌面返回按钮' if hotkey_registered else '注册返回快捷键 F7'
                    self._watch_error = (f'无法{action}，未切换桌面', exc)
                    self._ready.set()
                    return
            self._ready.set()
            # Readiness precedes SwitchDesktop; do not mistake that interval for hide.
            self._switch_complete.wait()
            f7_armed = f7_pressed = False
            while self.visible and not self.closing:
                time.sleep(0.05)
                # The controlling thread can join this watcher while holding the lock.
                if not self._lock.acquire(blocking=False):
                    continue
                try:
                    if not self.visible or self.closing:
                        continue
                    if self._workspace:
                        if not self.workspace_visible():
                            self.visible = False
                            continue
                        # A key already held when entering is not a return request.
                        down = desktop_key_down(VK_F7)
                        if f7_armed and down:
                            f7_pressed = True
                        if not down:
                            f7_armed = True
                    else:
                        if _return_hotkey_requested():
                            f7_pressed = True
                        down = f7_pressed and desktop_key_down(VK_F7)
                    if f7_pressed and not down:
                        f7_pressed = False
                        self._safe_hide()
                        continue
                    if panel is not None and panel.poll_return():
                        self._safe_hide()
                        continue
                    if not self._workspace and time.monotonic() - self.shown_at >= 0.5 and desktop_key_down(VK_F12):
                        self.f12_requested = True
                        self._safe_hide()
                except Exception:
                    self._safe_hide()
                finally:
                    self._lock.release()
        finally:
            try:
                if hotkey_registered:
                    win32gui.UnregisterHotKey(0, _RETURN_HOTKEY_ID)
            finally:
                if panel is not None:
                    panel.close()

    def _safe_hide(self):
        try:
            self.hide()
        except RuntimeError:
            pass

    def close(self):
        with self._lock:
            self.hide()
            self.closing = True
            self._join_watch()
            self._release_home()
            if self.handle is not None:
                self.handle.CloseDesktop()
                self.handle = None

    def _join_watch(self):
        watch = self._watch
        if watch is not None:
            watch.join(timeout=1)
            if watch.is_alive():
                raise RuntimeError('桌面按键监听尚未退出，请重试')
        self._watch = None

    def _release_home(self):
        if self.home is not None:
            self.home.CloseDesktop()
            self.home = None

    def owns_process(self, process):
        import pywintypes

        try:
            if not process.is_running():
                return False
            names = set()
            try:
                for name in _process_desktop_names(process):
                    if name != self.name:
                        return False  # Later unreadable threads cannot erase explicit foreign ownership.
                    names.add(name)
            except OSError:
                return False  # Incomplete thread metadata cannot prove launch ownership.
            except RuntimeError as exc:
                cause = exc.__cause__
                if not isinstance(cause, pywintypes.error):
                    raise
                if cause.winerror != 5:
                    return False  # Unexpected API failures cannot be overridden by launch provenance.
            if names:
                return names == {self.name} and process.is_running()

            roots = self._live_launched_roots()
            if not roots:
                return False
            def lineage():
                yield process
                yield from process.parents()

            for candidate in lineage():
                for root in roots:
                    if (candidate.pid == root.pid
                            and candidate.create_time() == root.create_time()
                            and candidate.is_running() and root.is_running()
                            and process.is_running()):
                        return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        return False

    def _live_launched_roots(self):
        """Retain only live identities explicitly created on this desktop."""
        with self._lock:
            for pid, root in tuple(self._launched_roots.items()):
                try:
                    live = root.is_running()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    live = False
                if not live:
                    del self._launched_roots[pid]
            return tuple(self._launched_roots.values())


def _process_desktop_names(process):
    import pywintypes
    import win32api
    import win32service
    identified = False
    denied = None
    for tid in process_thread_ids(process.pid):
        try:
            api = 'GetThreadDesktop'
            win32api.SetLastError(0)
            desktop = win32service.GetThreadDesktop(tid)
            try:
                api = 'GetUserObjectInformation'
                name = win32service.GetUserObjectInformation(desktop, 2)
            finally:
                desktop.Detach()  # GetThreadDesktop returns a borrowed handle.
            identified = True
            yield name
        except pywintypes.error as exc:
            # Native worker threads can return NULL without setting an error,
            # even while alive. They are not evidence of another desktop.
            if api == 'GetThreadDesktop' and exc.winerror == 0:
                continue
            if exc.winerror == 5:
                if denied is None:
                    denied = (tid, api, exc)
                # A denied object name must not hide a later readable foreign
                # desktop. Exhaust the thread evidence before using provenance.
                continue
            if exc.winerror not in (6, 18, 87, 1168):
                raise RuntimeError(
                    f'无法确认后台进程的桌面归属（PID {process.pid}，TID {tid}，'
                    f'{api}，Win32 {exc.winerror}）；未关闭该进程') from exc
    if not identified:
        if denied is not None:
            tid, failed_api, exc = denied
            raise RuntimeError(
                f'无法确认后台进程的桌面归属（PID {process.pid}，TID {tid}，'
                f'{failed_api}，Win32 {exc.winerror}）；未关闭该进程') from exc
