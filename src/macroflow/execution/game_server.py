"""Launch one official server selection and wait for its verified native lobby."""
import configparser
from contextlib import closing
from pathlib import Path
import re
from threading import Event
import time
from types import SimpleNamespace

import psutil
import pywintypes

from macroflow.input.game_window_focus import game_focus_protection_enabled

from .adventure_desktop import launch_on_user_desktop
from .adventure_bridge import LobbyAttachTransportError, LobbyDetachPending
from .adventure_login_cache import AdventureLoginCache
from .adventure_recovery import (
    AdventureRecovery, GAME_NAMES, SERVERS, game_processes, microclient_launch_env, resume_url, server_id_value,
)
from .background_game_actions import GameConnectionLost
from .background_policy import NoFocusError, minimize_native_game_windows
from .background_game_guards import background_game_guard_scope, current_background_guard
from .game_network_watch import (
    LOBBY_STARTUP_SECONDS, game_launch_interrupted, publish_game_binding,
)
from .lobby_popup_windows import ScalingWarningCloser, scaling_warning_owners, scaling_warning_paths
from .workspace_instance import current_workspace
from .season_weekly import SeasonWeeklyClient
from .ssjj_room_create import RoomCreationBridge


_STARTUP_LOG_TAIL = 65_536
_SERVER_PAGE_LOAD_ERROR = re.compile(
    rb'^\[\d{4}/\d{6}:ERROR:CefClientHandler\.cpp\(\d+\)\] browser 1: load error '
    rb'https://my\.4399\.com/yxssjj/wd\?atonce=(\d+), ec (-\d+),', re.MULTILINE,
)


def _startup_log_end(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def _startup_page_errors(path, before_launch, server_id):
    """Read only new login-page numeric errors; never expose URLs or log messages."""
    if before_launch is None:
        return ()
    try:
        with path.open('rb') as log:
            end = log.seek(0, 2)
            log.seek(max(before_launch, end - _STARTUP_LOG_TAIL))
            recent = log.read(_STARTUP_LOG_TAIL)
    except OSError:
        return ()
    target = str(server_id).encode('ascii')
    return tuple(int(match[2]) for match in _SERVER_PAGE_LOAD_ERROR.finditer(recent) if match[1] == target)


def _startup_connection_closed(path, before_launch, server_id):
    return -100 in _startup_page_errors(path, before_launch, server_id)


def _starting_client(executable):
    """Identify the unique primary MicroClient of the configured installation."""
    try:
        clients = {}
        for process in game_processes({'microclient.exe'}):
            try:
                if type(process.pid) is not int or not process.is_running():
                    continue
                if Path(process.exe()).resolve() == executable:
                    clients[process.pid] = process, process.ppid()
                elif process.is_running():
                    return None
            except psutil.NoSuchProcess:
                continue
        roots = [process for process, parent in clients.values() if parent not in clients]
        if len(roots) == 1 and roots[0].is_running():
            if any(arg.startswith('--type=') for arg in roots[0].cmdline()[1:]):
                return None  # A Chromium helper can outlive its primary.
            roots[0].create_time()
            return roots[0]
    except (OSError, psutil.Error):
        pass
    return None


def _same_running_process(first, second):
    try:
        return (first is not None and second is not None and first.pid == second.pid
                and first.create_time() == second.create_time()
                and first.is_running() and second.is_running())
    except (OSError, psutil.Error):
        return False


def _launch_alive(launched):
    try:
        return launched is not None and launched.poll() is None
    except (OSError, RuntimeError, pywintypes.error):
        return False


def _launched_client(launched, executable):
    # The handle must still name a live process on both sides of the PID lookup.
    try:
        if type(getattr(launched, 'pid', None)) is int and _launch_alive(launched):
            client = psutil.Process(launched.pid)
            if Path(client.exe()).resolve() == executable:
                client.create_time()
                if client.is_running() and _launch_alive(launched):
                    return client
    except (OSError, psutil.Error):
        pass
    return None


def _warning_processes(client):
    try:
        if client is None or not client.is_running():
            return
    except (OSError, psutil.Error):
        return
    yield client
    try:
        yield from client.children(recursive=True)
    except (OSError, psutil.Error):
        pass
    try:
        yield from (parent for parent in client.parents()
                    if parent.name().lower() in ('wdlauncher.exe', 'hd_wdlauncher.exe'))
    except (OSError, psutil.Error):
        pass


def _bind_existing_lobby(recovery, lobby, client, lobby_executable, server_id):
    try:
        if not lobby.is_running() or Path(lobby.exe()).resolve() != lobby_executable:
            return False
        recovery.bind(lobby.pid, publish=False, require_native_server=True)
    except (OSError, psutil.Error, RuntimeError, configparser.Error, ValueError, pywintypes.error):
        return False
    return (recovery.platform_supported and recovery.server_id == server_id
            and _same_running_process(lobby, recovery.lobby) and _same_running_process(client, recovery.client))


def _lobby_unchanged(lobby):
    current = game_processes({'airlobbypreloader.exe'})
    return len(current) == 1 and _same_running_process(lobby, current[0])


# 等大厅的硬上限：超时按断线抛错，交给工作流从第 1 行重跑，避免无限挂起。
LOBBY_WAIT_LIMIT_SECONDS = 60


class _LobbyAccountConfirmation:
    """One read-only account session within the server selection's active deadline."""

    def __init__(self, stopped, wait, paused_seconds):
        self.stopped, self.wait, self.paused_seconds = stopped, wait, paused_seconds
        self.started_at = time.monotonic() - paused_seconds()
        self.deadline = self.started_at + LOBBY_WAIT_LIMIT_SECONDS
        cancelled = Event()
        self.cancelled = cancelled
        self.stop = SimpleNamespace(is_set=lambda: cancelled.is_set() or stopped(),
                                    set=cancelled.set, wait=cancelled.wait)
        self.bridge = self.identity = None
        self.failed = self.confirmed = self.query_posted = False
        self.account_verified = False
        self.attach_retried = False
        self.status = '等待匹配的区服大厅'

    def wall_deadline(self):
        return self.deadline + self.paused_seconds()

    def can_query(self):
        return (not self.stop.is_set() and not game_launch_interrupted()
                and time.monotonic() < self.wall_deadline())

    def close(self):
        self.cancelled.set()
        self._close_bridge()

    def _close_bridge(self):
        if self.bridge is not None:
            # closed cancels transport; only close() returning confirms native retirement.
            self.bridge.close(detach_timeout=0.)
            self.bridge = None

    def ready(self, lobby):
        if (self.failed or not self.wait(0) or self.stopped() or game_launch_interrupted()
                or time.monotonic() >= self.wall_deadline()):
            return False
        identity = lobby.pid, lobby.create_time()
        if self.identity is not None and self.identity != identity:
            return False
        if self.confirmed:
            return True
        try:
            if self.account_verified:
                self.status = '等待大厅通信解绑完成'
                self.close()
                self.confirmed = True
                return not self.stopped() and not game_launch_interrupted() and time.monotonic() < self.wall_deadline()
            if not self.can_query():
                return False
            if self.bridge is None:
                self.status = '挂接大厅通信'
                self.identity = identity
                receiver = SeasonWeeklyClient()
                receiver.stopped = self.stop
                self.bridge = receiver.bridge = RoomCreationBridge(receiver, require_unity=False)
                self.bridge.connect(lobby.pid, expected_identity=identity,
                                    deadline=self.wall_deadline(), stopped=self.stop)
            bridge = self.bridge
            if not self.can_query() or not bridge.transport_usable:
                self.status = '大厅通信不可用，尚未确认账号'
                return False
            self.status = bridge.master_probe_status
            if bridge.adventure_user_id is None:
                if bridge.master_socket is None:
                    bridge.probe_master(self.stop, before_post=self.can_query, read_deadline=self.wall_deadline())
                elif not self.query_posted and bridge.master_socket not in bridge.master_probed_sockets:
                    def mark_posted():
                        if not self.can_query():
                            return False
                        self.query_posted = True
                        return True
                    bridge.send('master', 'getClientRpgUserInfo', [], self.stop,
                                expected_target=bridge._send_target(bridge.master_socket),
                                before_post=mark_posted, read_deadline=self.wall_deadline())
            if bridge.adventure_user_id is not None and bridge.transport_usable and self.can_query():
                self.account_verified = True
                self.status = '等待大厅通信解绑完成'
                self.close()
                self.confirmed = True
                return not self.stopped() and not game_launch_interrupted() and time.monotonic() < self.wall_deadline()
        except LobbyAttachTransportError:
            # connect's typed transport failure precedes ownership of a native session.
            # Retire this bridge before allowing one later poll to attach again. Never
            # retry queries or uncertain sends, or cancel the shared confirmation stop.
            self._close_bridge()
            self.status = '本地大厅挂接连接异常（LobbyAttachTransportError）'
            if not self.attach_retried:
                self.attach_retried = True
                self.status += '，下一轮重试一次'
            else:
                self.failed = True
                self.status += '；重试仍失败，请停止工作流后重启 MacroFlow'
        except LobbyDetachPending:
            # Keep polling this exact native detach instead of poisoning confirmed account evidence.
            return False
        except (RuntimeError, OSError, ValueError, psutil.Error) as exc:
            self.status = f'{self.status}失败（{type(exc).__name__}）'
            self.failed = True
        return False


def _wait_for_server(recovery, server_id, *, stopped, wait, progress, paused_seconds,
                     existing_client_only, confirmation, game_dir=None, background=False):
    guard_context = current_background_guard()
    workspace = current_workspace()
    workspace_desktop = workspace.desktop if workspace is not None else None
    last_error = None
    while wait(0) and not stopped():
        if time.monotonic() - paused_seconds() >= confirmation.deadline:
            raise GameConnectionLost(f'{SERVERS[server_id]}大厅等待超时（{LOBBY_WAIT_LIMIT_SECONDS} 秒未确认登录）')
        try:
            recovery.configure(AdventureLoginCache(game_dir=game_dir).configured_directory(), server_id)
            break
        except (OSError, RuntimeError, configparser.Error, ValueError) as exc:
            if str(exc) != last_error:
                last_error = str(exc)
                progress(f'等待有效的 4399 游戏目录：{last_error}')
            if not wait(1):
                return
    else:
        return
    if stopped():
        return
    executable = recovery.client_entry.resolve()
    lobby_executable = (recovery.directory / 'Lobby' / 'AirLobbyPreloader.exe').resolve()
    warning_paths = {path.resolve() for path in scaling_warning_paths(recovery.directory)}
    warning = ScalingWarningCloser()
    can_launch = not existing_client_only
    attempted = False
    launched = started_client = None
    launch_deadline = float('inf')
    launch_log = executable.with_name('debug.log')
    log_end = None
    milestone = time.monotonic() - paused_seconds() + LOBBY_STARTUP_SECONDS
    started_at = confirmation.started_at
    reported_wait = False
    reported_confirmation = None

    def account_ready(lobby):
        nonlocal reported_confirmation
        ready = confirmation.ready(lobby)
        phase = re.sub(r'\d+', '#', str(confirmation.status))
        if not ready and phase != reported_confirmation:
            reported_confirmation = phase
            progress(f'大厅账号确认：{confirmation.status}')
        return ready

    def interrupted():
        return stopped() or game_launch_interrupted()

    def warning_blocks(owners, desktop):
        if interrupted():
            return True
        was_pending = warning.pending is not None
        closed = warning.step(owners, desktop, interrupted)
        if warning.pending is not None and not was_pending:
            progress('已发送显示比例警告后台关闭消息，等待窗口消失')
        if closed:
            progress('已确认显示比例警告关闭')
            warning.pending = None
        # On the next scan there may be another exact warning to close.
        return closed or warning.pending is not None or warning.close_unqueued or interrupted()

    progress(f'等待确认{SERVERS[server_id]}大厅')
    while wait(0) and not stopped():
        if background and workspace_desktop is None:
            minimize_native_game_windows()
        if guard_context is not None:
            guard_context.bind(None, confirmation.stop, foreground=not background)
        active = game_processes(GAME_NAMES) if not attempted else ()
        if stopped():
            return
        if can_launch and active:
            can_launch = False
            progress('已检测到游戏进程，等待现有客户端进入所选区服')
        if attempted:
            if started_client is None:
                started_client = _launched_client(launched, executable)
            client = started_client if _launch_alive(launched) else None
        else:
            client = _starting_client(executable)
        lobbies = game_processes({'airlobbypreloader.exe'})
        processes = _warning_processes(client)
        if client is None and not attempted and not lobbies and len(active) == 1:
            # An existing native launcher may show the DPI warning before MicroClient exists.
            processes = game_processes({'wdlauncher.exe', 'hd_wdlauncher.exe'})
            if len(processes) != 1 or not _same_running_process(active[0], processes[0]):
                processes = ()
        owners = scaling_warning_owners(warning_paths, processes)
        if not warning_blocks(owners, workspace_desktop):
            if client is not None and len(lobbies) == 1:
                lobby = lobbies[0]
                if (_bind_existing_lobby(recovery, lobby, client, lobby_executable, server_id)
                        and (recovery.desktop is None or not warning_blocks(owners, recovery.desktop))
                        and _lobby_unchanged(lobby)
                        and _same_running_process(client, recovery.client)
                        and _same_running_process(client, _starting_client(executable))
                        and (not attempted or _launch_alive(launched))
                        and not interrupted()):
                    # Publish only the already verified server/platform/client tree.
                    # ready() has cooperative checkpoints, so its wait can clear popups
                    # without ever recognizing pixels from the foreground desktop.
                    if guard_context is not None:
                        guard_context.bind(recovery, confirmation.stop, foreground=not background)
                    if (account_ready(lobby) and _lobby_unchanged(lobby)
                            and _same_running_process(client, recovery.client) and not interrupted()):
                        if (game_focus_protection_enabled() and recovery.desktop is not None
                                and workspace_desktop is None):
                            raise NoFocusError(
                                '当前大厅位于此前启动的私有桌面。请结束该游戏实例后重新选服，'
                                '微端和大厅将在原生桌面后台运行，冒险战斗端使用私有桌面。')
                        publish_game_binding(recovery)
                        progress(f'已确认{SERVERS[server_id]}大厅（微端 PID {client.pid}，大厅 PID {lobby.pid}），继续工作流')
                        return
            elif can_launch:
                env = microclient_launch_env(recovery.directory)
                if lobbies or client is not None or game_processes(GAME_NAMES):
                    can_launch = False
                    progress('已检测到游戏进程，等待现有客户端进入所选区服')
                elif not interrupted():
                    can_launch = False
                    attempted = True
                    log_end = _startup_log_end(launch_log)
                    launch_deadline = time.monotonic() - paused_seconds() + LOBBY_STARTUP_SECONDS
                    try:
                        recovery._require_workspace_launch_available()
                        launch = workspace_desktop.start if workspace_desktop is not None else launch_on_user_desktop
                        launched = launch(
                            [str(executable), resume_url(server_id)],
                            cwd=str(executable.parent), env=env)
                        if workspace_desktop is not None:
                            recovery.launched = launched
                    except (OSError, RuntimeError, pywintypes.error) as exc:
                        if game_focus_protection_enabled() or workspace_desktop is not None:
                            raise NoFocusError(f'后台选服启动游戏失败：{exc}') from exc
                        if not stopped():
                            progress(f'{SERVERS[server_id]}官方启动结果未确认，继续等待大厅：{exc}')
                    else:
                        started_client = _launched_client(launched, executable)
                        if not stopped():
                            pid = getattr(launched, 'pid', None)
                            identity = f'（微端 PID {pid}）' if type(pid) is int else ''
                            location = '当前私有桌面' if workspace_desktop is not None else '原生桌面后台'
                            progress(f'已在{location}发起{SERVERS[server_id]}官方启动{identity}，等待确认对应大厅')
            if (attempted and client is not None and not lobbies
                    and time.monotonic() - paused_seconds() >= launch_deadline
                    and _startup_connection_closed(launch_log, log_end, server_id)
                    and _launch_alive(launched) and _same_running_process(client, _starting_client(executable))
                    and not game_processes({'airlobbypreloader.exe'}) and not interrupted()):
                raise GameConnectionLost(f'{SERVERS[server_id]}启动页连接已关闭（net::ERR_CONNECTION_CLOSED，-100）')
        waited = time.monotonic() - paused_seconds() - started_at
        if waited >= LOBBY_WAIT_LIMIT_SECONDS and not stopped():
            raise GameConnectionLost(
                f'{SERVERS[server_id]}大厅等待超时（{int(waited)} 秒未确认登录），'
                f'确认状态：{confirmation.status}；按断线处理重跑工作流')
        if not reported_wait and time.monotonic() - paused_seconds() >= milestone and not stopped():
            progress(f'等待 {LOBBY_STARTUP_SECONDS} 秒后仍未确认{SERVERS[server_id]}大厅，继续等待；'
                     f'超过 {LOBBY_WAIT_LIMIT_SECONDS} 秒按断线处理，F12 停止')
            reported_wait = True
        remaining = confirmation.deadline - (time.monotonic() - paused_seconds())
        if not wait(min(1 if reported_wait else .25, max(0., remaining))):
            return


@background_game_guard_scope()
def enter_game_server(server_id, *, stopped, wait, progress, existing_client_only=False,
                      paused_seconds=lambda: 0, game_dir=None, background=False):
    server_id = server_id_value(server_id)
    if stopped() or not wait(0) or stopped():
        return
    with closing(AdventureRecovery()) as recovery, closing(_LobbyAccountConfirmation(stopped, wait, paused_seconds)) as confirmation:
        _wait_for_server(recovery, server_id, stopped=stopped, wait=wait, progress=progress,
                         paused_seconds=paused_seconds, existing_client_only=existing_client_only,
                         confirmation=confirmation, game_dir=game_dir, background=background)
