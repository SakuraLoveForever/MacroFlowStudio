"""Bound game-instance recovery and nonvisual client-state evidence."""
import ctypes
import configparser
from ctypes import wintypes
import os
from pathlib import Path
import re
import time
import threading
from urllib.parse import parse_qs, urlsplit
import winreg

from .adventure_desktop import BackgroundDesktop, launch_on_user_desktop
from .lobby_popup_windows import ScalingWarningCloser, scaling_warning_owners, scaling_warning_paths
from .process_close import named_processes
from .workspace_instance import current_workspace

_desktop_user32 = ctypes.WinDLL('user32', use_last_error=True)


PAGE_LABELS = {
    'unknown': '状态未知（尚无足够页面证据）', 'client_loading': '客户端加载/切换过渡',
    'client_unresponsive': '客户端未响应', 'minimized': '客户端已最小化（后台运行）',
    'lobby': '大厅（具体子页面未识别）', 'adventure': '冒险频道（具体子页面未识别）',
    'joining': '正在准备或加入房间', 'battle_loading': '战斗端加载中', 'battle': '战斗中',
    'returning': '正在返回大厅', 'restarting': '正在关闭并重启游戏',
    'waiting_login': '等待游戏启动、登录和冒险连接恢复',
}
# Pages that classify_page() can report after a finished battle: a farm resuming
# from one of them must not restart a client that only waited while paused.
STALL_PAGES = ('client_loading', 'client_unresponsive', 'returning')
GAME_NAMES = {'wdlauncher.exe', 'microclient.exe', 'airlobbypreloader.exe',
              'ssjj_battleclient_unity.exe', 'airalonechat.exe', 'hd_wdlauncher.exe', 'unitylobby.exe'}
_COMPAT_LAYERS_KEY = r'Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers'
_DPI_COMPAT_FLAGS = {
    'DPIUNAWARE', 'HIGHDPIAWARE', 'GDIDPISCALING',
    'PERPROCESSSYSTEMDPIFORCEOFF', 'PERPROCESSSYSTEMDPIFORCEON',
}


def game_processes(names):
    """Read current game identities without trusting psutil's shared metadata cache."""
    processes = list(named_processes(names))
    workspace = current_workspace()
    if workspace is None:
        return processes
    return [process for process in processes if workspace.desktop.owns_process(process)]


# Official public config._server, captured 2026-10-24 (no login data).
SERVERS = {1: '双线一区', 12: '双线二区', 17: '双线三区', 18: '双线四区',
           19: '双线五区', 20: '双线六区', 21: '双线七区',
           2: '电信一区', 4: '电信二区', 6: '电信三区', 7: '电信四区',
           9: '电信五区', 11: '电信六区', 13: '电信七区', 15: '电信八区',
           3: '联通一区', 5: '联通二区', 8: '联通三区', 10: '联通四区',
           14: '联通五区', 16: '联通六区', 994: '新版本测试'}


def server_id_value(value):
    if type(value) is not int or value not in SERVERS:
        raise ValueError('请选择列表中的有效区服')
    return value


def resume_url(server_id):
    if type(server_id) is not int or not 1 <= server_id <= 9999:
        raise ValueError('无法确认原区服，不能自动选服')
    return f'https://my.4399.com/yxssjj/wd?atonce={server_id}'


def microclient_launch_env(directory):
    """Carry the launcher DPI compatibility flags into a direct MicroClient launch."""
    env = {**os.environ, 'SSJJ_PLATFORM': '4399'}
    launcher = str(directory / 'WDlauncher.exe')
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, _COMPAT_LAYERS_KEY) as key:
                profile, value_type = winreg.QueryValueEx(key, launcher)
        except OSError:
            continue
        if value_type != winreg.REG_SZ or not isinstance(profile, str):
            continue
        flags = [flag for flag in profile.upper().split() if flag in _DPI_COMPAT_FLAGS]
        if not flags:
            continue
        inherited = [flag for flag in env.get('__COMPAT_LAYER', '').split()
                     if flag.upper() not in _DPI_COMPAT_FLAGS]
        env['__COMPAT_LAYER'] = ' '.join(inherited + flags)
        break
    return env


def stall_seconds_value(value):
    text = str(value).strip()
    if not text.isascii() or not text.isdigit() or not 20 <= int(text) <= 1800:
        raise ValueError('客户端卡住时限须为 20 至 1800 的整数秒')
    return int(text)


def classify_page(*, phase, battle_exists, battle_loaded, master, rpg, windows):
    if battle_exists:
        return ('returning' if phase in ('exiting', 'leaving_team') else
                'battle' if battle_loaded else 'battle_loading')
    # Minimized clients legitimately look hung/hidden to Windows; never let that
    # classify as a stuck page and restart a game the user (or the farm) minimized.
    if windows.get('minimized'):
        return 'minimized'
    if windows.get('client_visible') and windows.get('hung'):
        return 'client_unresponsive'
    if windows.get('client_visible') and windows.get('hall_visible') is False:
        return 'client_loading'
    if phase in ('exiting', 'leaving_team'):
        return 'returning'
    if windows.get('hall_visible') is not True:
        return 'unknown'
    if phase in ('restoring_team', 'joining'):
        return 'joining'
    return 'adventure' if rpg else 'lobby' if master else 'unknown'


def _windows_for(pids, desktop=None):
    """Include hidden AIR child windows embedded in the native wrapper."""
    from macroflow.input.wininput import user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
    found = {}

    @callback_type
    def visit(hwnd, include_children):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            found[int(hwnd)] = pid.value
        if include_children:
            user32.EnumChildWindows(hwnd, visit, 0)
        return True

    if desktop is None:
        user32.EnumWindows(visit, 1)
    else:
        _desktop_user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, callback_type, wintypes.LPARAM]
        _desktop_user32.EnumDesktopWindows.restype = wintypes.BOOL
        ctypes.set_last_error(0)
        if not _desktop_user32.EnumDesktopWindows(int(desktop.handle), visit, 1) and ctypes.get_last_error():
            raise RuntimeError('无法读取游戏后台桌面的窗口状态，已停止自动操作')
    return found


def window_snapshot(lobby_pid, client_pid, desktop=None):
    from macroflow.input.wininput import user32
    user32.IsHungAppWindow.argtypes = [wintypes.HWND]
    user32.IsHungAppWindow.restype = wintypes.BOOL
    result = {'hall_visible': None, 'client_visible': False, 'minimized': False, 'hung': False}
    hall, client = [], []
    for hwnd, pid in _windows_for({lobby_pid, client_pid}, desktop).items():
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)) or rect.right < 100 or rect.bottom < 100:
            continue
        visible = bool(user32.IsWindowVisible(hwnd))
        if pid == lobby_pid:
            hall.append(visible)
        if pid == client_pid:
            client.append(visible)
        root = user32.GetAncestor(hwnd, 2)
        result['minimized'] |= bool(root and user32.IsIconic(root))
        result['hung'] |= bool(visible and user32.IsHungAppWindow(hwnd))
    if hall:
        result['hall_visible'] = any(hall)
    result['client_visible'] = any(client)
    return result


def close_windows(pids, desktop=None):
    from macroflow.input.wininput import user32
    windows = _windows_for(set(pids))
    if desktop is not None:
        windows.update(_windows_for(set(pids), desktop))
    for hwnd in windows:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # Normal WM_CLOSE first.


def minimize_game_windows(root, directory):
    """Fold only the bound game tree out of the user's way."""
    import psutil
    from macroflow.input.wininput import user32
    if root is None or directory is None or not root.is_running():
        return
    pids = set()
    try:
        if (root.name().lower() not in GAME_NAMES
                or not Path(root.exe()).resolve().is_relative_to(directory)):
            return
        members = [root, *root.children(recursive=True)]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return
    for process in members:
        try:
            if (process.is_running() and process.name().lower() in GAME_NAMES
                    and Path(process.exe()).resolve().is_relative_to(directory)):
                pids.add(process.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    if not pids:
        return
    windows = _windows_for(pids)
    roots = {int(user32.GetAncestor(hwnd, 2) or hwnd) for hwnd in windows}
    foreground = user32.GetForegroundWindow()
    if foreground in roots and foreground in windows:
        # Release a point-sized lock while its game's foreground ownership is still provable.
        clip = wintypes.RECT()
        if (user32.GetClipCursor(ctypes.byref(clip)) and clip.right - clip.left <= 1
                and clip.bottom - clip.top <= 1 and user32.GetForegroundWindow() == foreground):
            user32.ClipCursor(None)
    for root in roots:
        # Hidden helper windows stay hidden: SW_SHOWMINNOACTIVE would reveal them.
        if user32.IsWindowVisible(root) and not user32.IsIconic(root):
            user32.ShowWindowAsync(root, 7)


class AdventureRecovery:
    def __init__(self):
        self.root = self.lobby = self.client = None
        self.directory = self.root_exe = self.client_entry = None
        self.server_id = None
        self.target_server_id = 1
        self.platform_supported = False
        self.attempts = 0
        self.waiting_until = None
        self.page, self.page_since = 'unknown', 0.0
        self.error = ''
        self.launched = None
        self._startup_scaling_warning = ScalingWarningCloser()
        workspace = current_workspace()
        self._workspace_desktop = workspace.desktop if workspace is not None else None
        self.desktop = self._workspace_desktop
        self.close_lock = threading.RLock()

    def in_background(self, pid):
        return self.desktop is not None and bool(_windows_for({pid}, self.desktop))

    def close(self):
        import psutil
        with self.close_lock:
            if self._workspace_desktop is not None:
                if self.launched is not None:
                    self.launched.handle.Close()
                self.desktop = None
                self.launched = None
                return
            if self.desktop is not None:
                if self.launched is not None:
                    for attempt in range(3):
                        members = []
                        # A failed rebind invalidates directory/root, but our
                        # private desktop still identifies the processes we own.
                        for process in game_processes(GAME_NAMES):
                            try:
                                if process.is_running() and self.desktop.owns_process(process):
                                    members.append(process)
                            except psutil.NoSuchProcess:
                                continue
                        if not members:
                            break
                        if attempt == 2:
                            raise RuntimeError('后台游戏进程退出尚未确认，未释放桌面句柄')
                        self._close_processes(members, threading.Event())
                self.desktop.close()
                self.desktop = None
            self.launched = None

    def configure(self, game_dir, server_id):
        self.target_server_id = server_id_value(server_id)
        self.directory = Path(game_dir).resolve()
        self.client_entry = self.directory / 'MicroClient64' / 'MicroClient.exe'
        config = configparser.ConfigParser(interpolation=None)
        config.read(self.directory / 'platform.ini', encoding='utf-8')
        self.platform_supported = config.get('platform', 'name', fallback='') == '4399'
        if not self.platform_supported or not self.client_entry.is_file():
            raise RuntimeError('游戏目录缺少 4399 平台配置或 MicroClient64/MicroClient.exe；未启动，请修正客户端目录')

    def starting_clients(self):
        import psutil
        clients = []
        for p in game_processes(GAME_NAMES):
            try:
                if Path(p.exe()).resolve().is_relative_to(self.directory):
                    p.create_time()
                    clients.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return clients

    def _require_workspace_processes(self, processes):
        if self._workspace_desktop is not None:
            for process in processes:
                if not self._workspace_desktop.owns_process(process):
                    raise RuntimeError(f'游戏进程 (PID {process.pid}) 不属于当前私有桌面')

    def _require_workspace_launch_available(self):
        if self._workspace_desktop is not None:
            for process in named_processes(GAME_NAMES):
                if (Path(process.exe()).resolve().is_relative_to(self.directory)
                        and not self._workspace_desktop.owns_process(process)):
                    raise RuntimeError(f'同目录游戏已在其他桌面运行 (PID {process.pid})，已停止当前私有桌面启动')

    def _prepare_rebind(self, previous_client, client, root):
        if self.launched is not None and self.launched.poll() is None:
            if self.launched.pid == root.pid:
                return  # The new lobby belongs to the restart already in progress.
            raise RuntimeError('另一个客户端仍由本次后台启动管理，不能改绑游戏实例')
        if previous_client is None or (previous_client.pid, previous_client.create_time()) == (client.pid, client.create_time()):
            return
        # Release only our handle, never terminate the old or new game here.
        if self.desktop is not None and self.desktop is not self._workspace_desktop:
            self.desktop.close()
            self.desktop = None
        if self._workspace_desktop is not None and self.launched is not None:
            self.launched.handle.Close()
        self.launched = None
        self.waiting_until = None
        self.attempts = 0
        self.record_page('unknown', time.monotonic())

    def bind_starting_client(self, process):
        """Bind an installed native ancestor even before AIR lobby exists."""
        current, root = process, None
        for _ in range(12):
            if current is None:
                break
            path = Path(current.exe()).resolve()
            if not path.is_relative_to(self.directory):
                break
            if (current.name().lower() == 'microclient.exe'
                    or (current.name().lower() in ('wdlauncher.exe', 'hd_wdlauncher.exe')
                        and path.parent == self.directory)):
                root = current
            current = current.parent()
        if root is None:
            raise RuntimeError('未确认未登录客户端的启动祖先；未关闭游戏，请检查残留进程')
        self._require_workspace_processes((root, process))
        root.create_time()
        # Every discovered game process must belong to this one ancestor.
        members = {p.pid for p in [root, *root.children(recursive=True)]}
        if any(p.pid not in members for p in self.starting_clients()):
            raise RuntimeError('同目录存在多个或孤立游戏实例；未关闭，请只保留一个客户端')
        self._prepare_rebind(self.client, process, root)
        self.root, self.root_exe = root, Path(root.exe()).resolve()
        self.client, self.lobby = process, None
        self.server_id = None
        self.error = ''
        if self.desktop is None:
            self.desktop = BackgroundDesktop.open_for_process(process)

    def _orphan_chat(self, process):
        if (process.name().lower() != 'airalonechat.exe'
                or Path(process.exe()).resolve() != self.directory / 'chat' / 'AirAloneChat.exe'):
            return False
        parent = process.parent()
        for _ in range(12):
            if parent is None:
                return True
            if parent.name().lower() in GAME_NAMES:
                return False
            parent = parent.parent()
        return False

    def _drain_remaining(self, stopped):
        """Recheck after exit: children can outlive or detach from their launcher."""
        import psutil
        for attempt in range(3):
            self._check_cancel(stopped)
            members = []
            for process in self.starting_clients():
                try:
                    if not process.is_running():
                        continue
                    if self.desktop is not None and self.desktop.owns_process(process):
                        # Only our private desktop identifies a detached late child.
                        # The same directory (including orphan chat) is not ownership.
                        members.append(process)
                    else:
                        raise RuntimeError(f'仍有无法归属本次退出的游戏进程：{process.name()} (PID {process.pid})；'
                                           '未关闭该进程，未处理缓存或启动新客户端')
                except psutil.NoSuchProcess:
                    continue
            if not members:
                return
            if attempt == 2:
                raise RuntimeError('退出后仍有本次后台游戏残留，未处理缓存或启动新客户端')
            self._close_processes(members, stopped)

    def launch(self, stopped, launch_lock, *, before_launch=None, lobby_on_user_desktop=False):
        self._check_cancel(stopped)
        self._require_workspace_launch_available()
        clients = self.starting_clients()
        if clients:
            # A detached chat helper can outlive both launcher and lobby.
            # It still blocks HandyTools' cache guard, so close it before backup.
            for p in clients:
                if not self._orphan_chat(p):
                    raise RuntimeError('检测到游戏主进程或无法确认的残留进程，未关闭或重复启动；请重新点击启动以检测实例')
            self._close_processes(clients, stopped)
            if self.starting_clients():
                raise RuntimeError('残留进程尚未完全退出或游戏已启动，未处理缓存或重复启动')
        if before_launch is not None:
            before_launch()
        with launch_lock:
            self._check_cancel(stopped)
            if lobby_on_user_desktop:
                self._launch(stopped, lobby_on_user_desktop=True)
            else:
                self._launch(stopped)

    def _launch(self, stopped, *, lobby_on_user_desktop=False):
        self._check_cancel(stopped)
        if not self.platform_supported or not self.client_entry.is_file():
            raise RuntimeError('客户端入口或平台配置不可用，未启动游戏')
        if self.starting_clients():
            raise RuntimeError('缓存处理期间游戏已启动，未重复启动；请重新点击启动')
        self._check_cancel(stopped)
        args = [str(self.client_entry), resume_url(self.target_server_id)]
        env = microclient_launch_env(self.directory)
        self._check_cancel(stopped)
        self._require_workspace_launch_available()
        if self._workspace_desktop is not None:
            self.desktop = self._workspace_desktop
            if self.launched is not None:
                self.launched.handle.Close()
                self.launched = None
            self.launched = self.desktop.start(args, cwd=str(self.client_entry.parent), env=env)
        elif lobby_on_user_desktop:
            if self.desktop is not None:
                self.desktop.close()
                self.desktop = None
            self.launched = launch_on_user_desktop(args, cwd=str(self.client_entry.parent), env=env)
        else:
            # Isolate the first window, before lobby/loading/battle can capture input.
            if self.desktop is None:
                self.desktop = BackgroundDesktop()
            self.launched = self.desktop.start(args, cwd=str(self.client_entry.parent), env=env)
        self._startup_scaling_warning = ScalingWarningCloser()
        self.waiting_until = time.monotonic() + 180
        self.record_page('waiting_login', time.monotonic())

    def poll_startup_scaling_warning(self, stopped):
        """Dismiss a recognized display warning only for this managed launch."""
        import psutil
        import pywintypes

        launched, desktop = self.launched, self.desktop
        if (launched is None or type(launched.pid) is not int or self.waiting_until is None
                or self.client_entry is None or self.directory is None):
            return

        def interrupted():
            return (stopped() or self.launched is not launched or self.desktop is not desktop
                    or launched.poll() is not None)

        try:
            if interrupted():
                return
            client = psutil.Process(launched.pid)
            if Path(client.exe()).resolve() != self.client_entry.resolve() or not client.is_running():
                return
            try:
                processes = [client, *client.children(recursive=True)]
            except (OSError, psutil.Error):
                processes = [client]
            paths = {path.resolve() for path in scaling_warning_paths(self.directory)}
            owners = scaling_warning_owners(paths, processes)
            warning = self._startup_scaling_warning
            if not interrupted() and warning.step(owners, desktop, interrupted):
                warning.pending = None
        except (OSError, RuntimeError, psutil.Error, pywintypes.error):
            # A process or desktop can disappear during the scan. Lobby attachment
            # and its startup timeout still proceed independently.
            return

    def bind(self, lobby_pid, *, publish=True, require_native_server=False):
        try:
            self._bind(lobby_pid, require_native_server=require_native_server)
        except Exception:
            if self.launched is None:
                if self.desktop is not None and self.desktop is not self._workspace_desktop:
                    self.desktop.close()
                    self.desktop = None
                self.waiting_until = None
                self.attempts = 0
            raise
        if publish:
            from .game_network_watch import publish_game_binding
            publish_game_binding(self)

    def _bind(self, lobby_pid, *, require_native_server):
        import psutil
        previous_client = self.client
        self.lobby = self.root = self.client = None
        self.directory = self.root_exe = self.client_entry = None
        self.server_id = None
        self.platform_supported = False
        self.record_page('unknown', time.monotonic())
        lobby = psutil.Process(lobby_pid)
        self._require_workspace_processes((lobby,))
        if lobby.name().lower() != 'airlobbypreloader.exe':
            raise RuntimeError('重启目标必须是已绑定的游戏大厅')
        directory = Path(lobby.exe()).resolve().parent.parent
        root = client = None
        server_launcher_seen = False
        current = lobby
        for _ in range(12):
            if current is None:
                break
            path = Path(current.exe()).resolve()
            if not path.is_relative_to(directory):
                break
            name = current.name().lower()
            if name in ('wdlauncher.exe', 'hd_wdlauncher.exe') and path.parent == directory:
                root = current
                # In strict mode only the lobby's nearest launcher below its
                # MicroClient can confirm the server selected by that client.
                if self.server_id is None and (
                        not require_native_server or (client is None and not server_launcher_seen)):
                    server_launcher_seen = True
                    try:
                        command = ' '.join(current.cmdline()[1:])
                        ids = re.findall(r'"serverId"\s*:\s*"?([0-9]+)', command)
                        if len(ids) == 1 and 1 <= int(ids[0]) <= 9999:
                            self.server_id = int(ids[0])
                    except (psutil.Error, ValueError):
                        pass  # Never reuse a previous account's server on a read failure.
            if name == 'microclient.exe':
                client = current
                root = current
            current = current.parent()
        if root is None or client is None:
            raise RuntimeError('未确认本次游戏的原启动器，不能自动关闭或重启')
        self._require_workspace_processes((root, client, lobby))
        for p in (lobby, root, client):
            p.create_time()  # psutil caches identity; is_running detects PID reuse.
        self._prepare_rebind(previous_client, client, root)
        self.lobby, self.root, self.client = lobby, root, client
        self.directory, self.root_exe = directory, Path(root.exe()).resolve()
        self.client_entry = Path(client.exe()).resolve()
        if self.server_id is None and not require_native_server:
            try:
                args = client.cmdline()
                url = urlsplit(args[1]) if len(args) == 2 else None
                if url and url.hostname == 'my.4399.com' and url.path == '/yxssjj/wd':
                    values = parse_qs(url.query).get('atonce', [])
                    if len(values) == 1 and values[0].isascii() and values[0].isdigit():
                        number = int(values[0])
                        if 1 <= number <= 9999:
                            self.server_id = number
            except (psutil.Error, ValueError):
                pass
        config = configparser.ConfigParser(interpolation=None)
        config.read(directory / 'platform.ini', encoding='utf-8')
        self.platform_supported = config.get('platform', 'name', fallback='') == '4399'
        self.error = '' if self.platform_supported else '未确认 4399 平台，不能自动选服重启'

        if self.platform_supported and self.desktop is None:
            self.desktop = BackgroundDesktop.open_for_process(lobby)

    def record_page(self, page, now, resume=False):
        """Account for one page; resume clears the stall when the page was stuck."""
        if page != self.page or (resume and page in STALL_PAGES):
            self.page, self.page_since = page, now

    def observe(self, *, phase, battle_exists, battle_loaded, master, rpg, now):
        if self.lobby is None or not self.lobby.is_running():
            self.record_page('waiting_login' if self.waiting_until is not None else 'unknown', now)
            return
        page = classify_page(phase=phase, battle_exists=battle_exists, battle_loaded=battle_loaded,
                             master=master, rpg=rpg,
                             windows=window_snapshot(self.lobby.pid, self.client.pid, self.desktop))
        self.record_page(page, now)

    def stalled(self, now, seconds):
        return (self.waiting_until is None
                and self.page in STALL_PAGES
                and now - self.page_since >= seconds)

    @staticmethod
    def _check_cancel(stopped):
        if stopped.is_set():
            raise InterruptedError('已取消游戏重启')

    def _wait_for_exit(self, processes, stopped):
        deadline = time.monotonic() + 5
        while True:
            self._check_cancel(stopped)
            alive = [p for p in processes if p.is_running()]
            if not alive or time.monotonic() >= deadline:
                return alive
            stopped.wait(0.1)

    def _close_processes(self, processes, stopped):
        import psutil
        self._check_cancel(stopped)
        self._require_workspace_processes(processes)
        close_windows([p.pid for p in processes if p.is_running()], desktop=self.desktop)
        alive = self._wait_for_exit(processes, stopped)
        try:
            for p in alive:
                self._check_cancel(stopped)
                if p.is_running():
                    p.terminate()
        except (psutil.Error, OSError):
            raise RuntimeError('无法关闭本次游戏实例，未启动新客户端；请检查权限或手动关闭游戏') from None
        if self._wait_for_exit(processes, stopped):
            raise RuntimeError('旧游戏尚未完全退出，未启动新客户端')
        self._check_cancel(stopped)

    def process_summary(self):
        """Capture bound identities before restart, without assuming a missing PID is alive."""
        import psutil
        details = []
        for label, process in (('启动器', self.root), ('微端', self.client), ('大厅', self.lobby)):
            if process is None:
                details.append(f'{label} 未绑定')
                continue
            try:
                state = '存活' if process.is_running() else '已退出或PID已复用'
            except (psutil.Error, OSError) as exc:
                state = f'检查失败（{type(exc).__name__}）'
            details.append(f'{label} PID={process.pid} {state}')
        return '；'.join(details)

    def restart(self, stopped, launch_lock, *, before_launch=None, lobby_on_user_desktop=False):
        import psutil
        self._check_cancel(stopped)
        if self.root is None or not self.root.is_running():
            raise RuntimeError('原游戏启动器已退出或进程标识已变化，不能关闭其他进程')
        self._require_workspace_launch_available()
        self._require_workspace_processes(p for p in (self.root, self.client, self.lobby) if p is not None)
        lobby_alive = self.lobby is not None and self.lobby.is_running()
        if Path(self.root.exe()).resolve() != self.root_exe or not self.root_exe.is_file():
            raise RuntimeError('原游戏启动器路径已变化，已停止')
        if not self.platform_supported:
            raise RuntimeError('无法确认 4399 平台，未关闭游戏；请检查客户端平台配置')
        resume_url(self.target_server_id)
        if (not self.client_entry.is_file() or not self.client_entry.is_relative_to(self.directory)
                or self.client_entry.name.lower() != 'microclient.exe'):
            raise RuntimeError('原微端入口不可用，未关闭游戏')
        members = []
        for p in [self.root, *self.root.children(recursive=True)]:
            try:
                if (p.is_running() and p.name().lower() in GAME_NAMES
                        and Path(p.exe()).resolve().is_relative_to(self.directory)):
                    p.create_time()
                    members.append(p)
            except psutil.NoSuchProcess:
                continue
        if lobby_alive and not any(p.pid == self.lobby.pid for p in members):
            raise RuntimeError('大厅不再属于原启动器，已停止重启')
        self._require_workspace_processes(members)
        if self.lobby is not None and not lobby_alive:
            # AIR can exit while its original native launcher survives. It is
            # safe to restart that tree only if no other installed instance has
            # appeared; a reused lobby PID never authorizes closing its owner.
            identities = {(p.pid, p.create_time()) for p in members}
            for p in self.starting_clients():
                try:
                    if p.is_running() and (p.pid, p.create_time()) not in identities:
                        raise RuntimeError(f'大厅已退出，但存在无法归属原启动器的游戏进程 (PID {p.pid})；已停止重启')
                except psutil.NoSuchProcess:
                    continue
        self._check_cancel(stopped)
        self.attempts += 1
        self.record_page('restarting', time.monotonic())
        try:
            self._close_processes(members, stopped)
            self._drain_remaining(stopped)
            if before_launch is not None:
                before_launch()
            # Same lock as F12: cancellation and launch have one commit order.
            with launch_lock:
                self._check_cancel(stopped)
                if lobby_on_user_desktop:
                    self._launch(stopped, lobby_on_user_desktop=True)
                else:
                    self._launch(stopped)
        except Exception:
            self.waiting_until = None
            self.record_page('unknown', time.monotonic())
            raise
