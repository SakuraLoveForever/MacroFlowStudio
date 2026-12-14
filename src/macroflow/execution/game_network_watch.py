"""One read-only network watch per workflow, independent of its current row."""
from contextvars import ContextVar
from concurrent.futures import Future
from dataclasses import dataclass
from functools import wraps
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace
import threading
import time
import psutil

from . import adventure_network_error
from .adventure_battle_exit import AdventureBattleExit, BattleProcessPending
from .flash_crash import flash_crash_visible
from .player.control import PlaybackStopped

_active = ContextVar('workflow_game_network_watch', default=None)
_FLASH_CRASH = 'FlashPlayer 崩溃页面持续 3 秒'
_NETWORK_POPUP = '网络连接不稳定弹窗持续 3 秒'
_FRAME_CAPTURE_TIMEOUT = .25
_VISUAL_SAMPLE_GAP = 3
_RESOURCE_LOADING_SECONDS = 10
_RESOURCE_LOADING = f'正在加载资源持续 {_RESOURCE_LOADING_SECONDS} 秒'
_LOBBY_TCP_LOSS_SECONDS = 8
LOBBY_STARTUP_SECONDS = 60
GameIdentity = tuple[int, float, int, float, str | None]


@dataclass
class _LobbyStartup:
    executable: Path
    started_at: float
    deadline: float
    lobby: psutil.Process | None = None
    scan_at: float = -float('inf')

    def matches(self, process):
        return (process.create_time() >= self.started_at
                and Path(process.exe()).resolve() == self.executable)


class _SurfaceCapture:
    """Keep one native read in flight without treating a slow result as a missing frame."""

    def __init__(self):
        self.flight = None
        self.last_key = None
        self.pending_hwnd = None
        self.selected = False
        self.changed = False

    def read(self, key, capture, *args):
        self.selected = True
        self.changed = self.last_key is not None and self.last_key != key
        self.pending_hwnd = None
        now = time.monotonic()
        if self.flight is not None:
            previous, started, thread, result = self.flight
            if previous != key:
                # Invalidate as soon as we see another target, even if the same
                # geometry comes back while the old native read is still alive.
                self.flight = None, started, thread, result
            if thread.is_alive():
                if previous == key == self.last_key and now - started <= _VISUAL_SAMPLE_GAP:
                    self.pending_hwnd = key[-1][0]
                return None
            self.flight = None
            if previous == key and now - started <= _VISUAL_SAMPLE_GAP:
                self.last_key = key
                return result.result()

        result = Future()

        def worker():
            try:
                result.set_result(capture(*args))
            except Exception as exc:
                result.set_exception(exc)

        thread = threading.Thread(target=worker, name='MacroFlowNetworkFrame', daemon=True)
        self.flight = key, now, thread, result
        thread.start()
        thread.join(_FRAME_CAPTURE_TIMEOUT)
        if thread.is_alive():
            if self.last_key == key:
                self.pending_hwnd = key[-1][0]
            return None
        self.flight = None
        self.last_key = key
        return result.result()

    def skip_unselected(self):
        if self.flight is not None:
            _, started, thread, result = self.flight
            self.flight = None, started, thread, result
        self.last_key = None


class GameNetworkReplayRequested(PlaybackStopped):
    """Unwind an accepted network replay without returning to the old room."""

    def __init__(self, reason: str):
        super().__init__()
        self.reason = reason


def _game_identity(client, lobby, desktop) -> GameIdentity | None:
    if client is None or lobby is None:
        return None
    try:
        return (client.pid, client.create_time(), lobby.pid, lobby.create_time(),
                desktop.name if desktop is not None else None)
    except psutil.Error:
        return None


def publish_game_binding(recovery):
    watch = _active.get()
    if watch is not None and recovery.platform_supported:
        watch.bind(recovery)


def publish_game_launch(lobby_exe, started_at):
    watch = _active.get()
    return watch is not None and watch.expect_lobby(lobby_exe, started_at)


def game_launch_interrupted():
    watch = _active.get()
    return watch is not None and (
        watch.closed.is_set() or watch.player.paused or watch.player.stop_event.is_set()
        or watch.stop_generation() != watch.generation)


def connection_failure_callback(pid):
    watch = _active.get()
    if watch is None:
        return None
    with watch.lock:
        if watch.binding is None or watch.binding.lobby.pid != pid:
            return None
        epoch = watch.epoch
    return lambda reason: watch.fail(reason, epoch)


def game_channel_callback(pid):
    watch = _active.get()
    if watch is None:
        return None
    with watch.lock:
        if watch.binding is None or watch.binding.lobby.pid != pid:
            return None
        epoch = watch.epoch

    def observed(port):
        with watch.lock:
            if (not watch.closed.is_set() and epoch == watch.epoch and watch.binding is not None
                    and type(port) is int and 1 <= port <= 65535):
                watch.binding.game_ports.add(port)
    return observed


def reset_game_watch():
    watch = _active.get()
    if watch is not None:
        watch.reset()


class GameNetworkWatch:
    def __init__(self, player, *, lifecycle_lock, stop_generation):
        self.player = player
        self.lifecycle_lock = lifecycle_lock
        self.stop_generation = stop_generation
        self.generation = stop_generation()
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.wake = threading.Event()
        self.binding = None
        self.lobby_startup = None
        self.epoch = 0
        self.failure = ''
        self.popup_evidence = {}
        self.loading_evidence = {}
        self.pause_total = player._total_pause_seconds
        self.surface_epoch = None
        self.surface_pause_total = None
        self.desktop = None
        self._desktop_borrowed = False
        self.previous_check = player.on_execution_check
        from .adventure_entry import AdventureEntry
        self.entry = AdventureEntry(capture_surface=self._capture_lobby_surface)
        self.lobby_capture = _SurfaceCapture()
        self.client_capture = _SurfaceCapture()
        self.thread = threading.Thread(target=self._run, name='workflow-game-network', daemon=True)

    def bind(self, recovery):
        client, lobby = recovery.client, recovery.lobby
        identity = _game_identity(client, lobby, recovery.desktop)
        if identity is None:
            return  # A failed identity read cannot authorize watching another instance.
        with self.lock:
            if (self.closed.is_set() or self.player.stop_event.is_set()
                    or (self.binding is not None and self.binding.identity == identity)):
                return
            startup = self.lobby_startup
            if startup is not None:
                try:
                    if self.failure or not startup.matches(lobby):
                        return
                    if startup.lobby is not None and identity[2:4] != (startup.lobby.pid, startup.lobby.create_time()):
                        return
                except (psutil.Error, OSError):
                    return
            self.epoch += 1
            self.binding = SimpleNamespace(identity=identity, client=client,
                                           lobby=lobby, desktop_name=identity[-1],
                                           renderers=set(), missing_since={}, tcp_seen=False,
                                           tcp_since=None, game_ports=set(), health_at=-float('inf'))
            self.lobby_startup = None
            self.failure = ''
            self.popup_evidence.clear()
            self.loading_evidence.clear()
        self.wake.set()

    def expect_lobby(self, lobby_exe, started_at):
        with self.lock:
            if self.closed.is_set() or self.binding is not None or self.player.stop_event.is_set():
                return False
            if self.lobby_startup is None:
                self.lobby_startup = _LobbyStartup(Path(lobby_exe).resolve(), started_at,
                                                   self._active_time() + LOBBY_STARTUP_SECONDS)
        self.wake.set()
        return True

    def _active_time(self):
        return time.monotonic() - self.player._total_pause_seconds

    def _check_lobby_startup(self, epoch):
        from .adventure_recovery import game_processes

        with self.lock:
            startup = self.lobby_startup
            if (startup is None or self.closed.is_set() or epoch != self.epoch or self.binding is not None
                    or self.player.stop_event.is_set() or self.player.paused or self.failure):
                return
            previous = startup.lobby
            if previous is None:
                now = self._active_time()
                if now < startup.scan_at:
                    return
                startup.scan_at = now + .5
        try:
            if previous is not None and previous.is_running():
                return
            candidates = []
            if previous is None:
                for process in game_processes({'airlobbypreloader.exe'}):
                    try:
                        if startup.matches(process):
                            candidates.append(process)
                    except psutil.NoSuchProcess:
                        continue
        except (psutil.Error, OSError):
            return  # A failed process query cannot establish absence.
        with self.lock:
            if (self.closed.is_set() or epoch != self.epoch or self.lobby_startup is not startup
                    or startup.lobby is not previous or self.binding is not None or self.failure
                    or self.player.stop_event.is_set() or self.player.paused):
                return
            if len(candidates) == 1:
                startup.lobby = candidates[0]
            elif candidates:
                return
            elif previous is not None:
                self.failure = '本次启动的游戏大厅进程已关闭，连接中断'
            elif self._active_time() >= startup.deadline:
                self.failure = f'后台选服发出后 {LOBBY_STARTUP_SECONDS} 秒内未检测到游戏大厅'

    def lobby_popup_ticket(self, recovery) -> tuple[int, float] | None:
        """Identify the bound lobby before the Adventure worker reads its frame."""
        identity = _game_identity(recovery.client, recovery.lobby, recovery.desktop)
        with self.lock:
            if not self.closed.is_set() and self.binding is not None and self.binding.identity == identity:
                return self.epoch, self.player._total_pause_seconds
        return None

    def observe_lobby_popup(self, ticket: tuple[int, float]) -> None:
        """Accept a confirmed popup from Adventure's bound session."""
        with self.lock:
            if (self.closed.is_set() or self.binding is None or self.failure
                    or self.player.stop_event.is_set() or self.player.paused
                    or ticket != (self.epoch, self.player._total_pause_seconds)):
                return
            self.fail(_NETWORK_POPUP, self.epoch)

    def lobby_popup_pending(self, ticket: tuple[int, float]) -> bool:
        with self.lock:
            return ticket[0] == self.epoch and self.failure == _NETWORK_POPUP

    def reset(self):
        with self.lock:
            self.epoch += 1
            self.binding = None
            self.lobby_startup = None
            self.failure = ''
            self.popup_evidence.clear()
            self.loading_evidence.clear()
        self.wake.set()

    def fail(self, reason, epoch):
        with self.lock:
            if not self.closed.is_set() and epoch == self.epoch and self.binding is not None:
                self.failure = self.failure or reason

    def _connection_lost(self, binding, epoch):
        query_error = None
        for process, label in ((binding.lobby, '大厅'), (binding.client, '微端')):
            try:
                running = process.is_running()
            except psutil.Error as exc:
                query_error = exc
                continue  # An unreadable process does not establish its death.
            if not running:
                self.fail(f'本次游戏{label}进程已关闭', epoch)
                return True
        if query_error is not None:
            raise query_error
        return False

    def _process_health(self, binding, epoch, now):
        """Require a healthy baseline before treating missing resources as loss."""
        with self.lock:
            if (self.closed.is_set() or epoch != self.epoch or self.player.stop_event.is_set()
                    or now - binding.health_at < .5):
                return
            binding.health_at = now
            pause_total = self.player._total_pause_seconds
            if self.player.paused or pause_total != self.pause_total:
                binding.missing_since.clear()
                binding.tcp_since = None
                self.popup_evidence.clear()
                self.loading_evidence.clear()
                self.pause_total = pause_total
                if self.player.paused:
                    return
            try:
                kinds = set()
                for child in binding.client.children(recursive=True):
                    try:
                        for arg in child.cmdline():
                            if arg in ('--type=renderer', '--type=ppapi'):
                                kinds.add(arg)
                    except psutil.NoSuchProcess:
                        continue
            except (psutil.Error, OSError):
                binding.missing_since.clear()
            else:
                binding.renderers.update(kinds)
                for kind in binding.renderers:
                    if kind in kinds:
                        binding.missing_since.pop(kind, None)
                    elif now - binding.missing_since.setdefault(kind, now) >= 3:
                        label = 'Flash 插件' if kind == '--type=ppapi' else '游戏渲染'
                        self.fail(f'本次微端{label}进程消失持续 3 秒，未检测到替代进程', epoch)
            try:
                connected = any(
                    item.raddr and item.status == psutil.CONN_ESTABLISHED
                    and (item.raddr.port in binding.game_ports if binding.game_ports
                         else item.raddr.port not in (80, 443))
                    and not ip_address(item.raddr.ip).is_loopback
                    for item in binding.lobby.net_connections(kind='tcp'))
                # Unity owns its own connection. AIR TCP alone cannot prove a
                # disconnect while this lobby's battle client is still running.
                battle_pid = (AdventureBattleExit.find_battle(binding.lobby.pid)
                              if binding.tcp_seen and not connected else None)
            except (psutil.Error, OSError, ValueError, BattleProcessPending):
                binding.tcp_since = None
            else:
                if connected or battle_pid is not None:
                    binding.tcp_seen = True
                    binding.tcp_since = None
                elif binding.tcp_seen:
                    if binding.tcp_since is None:
                        binding.tcp_since = now
                    if now - binding.tcp_since >= _LOBBY_TCP_LOSS_SECONDS:
                        self.fail(f'本次游戏大厅已建立的游戏 TCP 连接全部断开持续 {_LOBBY_TCP_LOSS_SECONDS} 秒', epoch)

    def checkpoint(self, *, room_restart=None):
        from .background_game_actions import GameConnectionLost
        if self.previous_check is not None:
            self.previous_check()
        with self.lifecycle_lock:
            if self.player.stop_event.is_set() or self.stop_generation() != self.generation:
                raise PlaybackStopped()
            with self.lock:
                binding, epoch, reason = self.binding, self.epoch, self.failure
            if self.player.paused:
                return
            # Native frame rendering may block the polling thread. Process
            # liveness must still be checked from ordinary execution checkpoints.
            if not reason and binding is not None:
                try:
                    self._connection_lost(binding, epoch)
                except psutil.Error:
                    pass
                self._process_health(binding, epoch, time.monotonic())
            elif not reason:
                self._check_lobby_startup(epoch)
            if self.player.stop_event.is_set() or self.stop_generation() != self.generation:
                raise PlaybackStopped()
            with self.lock:
                reason = self.failure
                if not reason or self.player.paused:
                    return
                startup_failed = self.binding is None and self.lobby_startup is not None
                self.reset()
            action = {'type': 'restart_workflow', 'restart_workflow_target_row': 1,
                      'restart_workflow_restore_repeats': True,
                      'trigger_module': '正在加载资源' if reason == _RESOURCE_LOADING else '全局游戏网络检测',
                      'trigger_reason': reason}
            if startup_failed or room_restart is not None:
                # Replay setup even if the old lobby's native cleanup is still pending.
                # A later room step still checks that cleanup before attaching.
                action['plugin_failure_replay'] = True
            callback = room_restart if room_restart is not None else self.player.on_restart_workflow_request
            if callback is not None and callback(action):
                raise GameNetworkReplayRequested(reason)
            raise GameConnectionLost(reason)

    def _release_surface(self):
        if self.desktop is not None:
            if not self._desktop_borrowed:
                self.desktop.close()
            self.desktop = None
        self._desktop_borrowed = False
        self.entry.capture_desktop = None
        self.surface_epoch = None

    def _capture_lobby_surface(self, surface):
        target = surface.hwnd, surface.client_size, surface.window_rect, surface.process_path
        key = self.surface_epoch, self.surface_pause_total, target
        return self.lobby_capture.read(key, self.entry._capture_surface, surface)

    def _capture_client(self, binding, interrupted):
        """Read only the bound native MicroClient root, never the desktop."""
        from pathlib import Path
        from macroflow.input.wininput import get_window_info, user32
        from .adventure_recovery import _windows_for
        from .adventure_entry import background_frame
        if interrupted() or not binding.client.is_running():
            return None
        expected = Path(binding.client.exe()).resolve()
        for hwnd in _windows_for({binding.client.pid}, self.desktop):
            info = get_window_info(hwnd)
            if (info is None or info.class_name != 'SSJJ_MainWnd'
                    or int(user32.GetAncestor(hwnd, 2) or hwnd) != hwnd
                    or not info.process_path or Path(info.process_path).resolve() != expected
                    or info.client_size[0] < 640 or info.client_size[1] < 400):
                continue
            if interrupted() or not binding.client.is_running():
                return None
            target = hwnd, info.client_size
            key = self.surface_epoch, self.surface_pause_total, target
            if self.entry.capture_desktop is not None:
                from .adventure_entry import _private_background_frame
                image = self.client_capture.read(key, _private_background_frame,
                                                 self.entry.capture_desktop, hwnd, *info.client_size)
            else:
                image = self.client_capture.read(key, background_frame, hwnd, *info.client_size)
            return (image, hwnd) if image is not None else None
        return None

    def _loading_sources(self, binding, client_frame, lobby_frame):
        sources = set()
        for kind, frame, handle_index in (('client', client_frame, 1), ('lobby', lobby_frame, 2)):
            try:
                if frame is not None and adventure_network_error.resource_loading_visible(frame[0]):
                    sources.add((kind, frame[handle_index]))
            except Exception:
                continue  # A missing or unreadable frame breaks evidence for that window.
        if not sources:
            return sources
        try:
            # The lobby can retain a stale loading frame while Unity owns the game.
            if AdventureBattleExit.find_battle(binding.lobby.pid) is None:
                return sources
        except (psutil.Error, OSError, BattleProcessPending):
            pass  # Uncertain battle ownership cannot authorize a lobby-loading replay.
        return set()

    def _observe_loading(self, sources, pending, now, pause_total, epoch):
        previous = self.loading_evidence
        self.loading_evidence = {source: evidence for source, evidence in previous.items()
                                 if source in pending and now - evidence[1] <= _VISUAL_SAMPLE_GAP}
        for source in sources:
            since, last, prior_pause = previous.get(source, (now, now, pause_total))
            if now - last > _VISUAL_SAMPLE_GAP or prior_pause != pause_total:
                since = now
            self.loading_evidence[source] = since, now, pause_total
            if now - since >= _RESOURCE_LOADING_SECONDS:
                self.fail(_RESOURCE_LOADING, epoch)

    def _observe_popups(self, observations, pending, now, epoch):
        previous = self.popup_evidence
        self.popup_evidence = {source: evidence for source, evidence in previous.items()
                               if source[1:] in pending and now - evidence[1] <= _VISUAL_SAMPLE_GAP}
        for kind, surface, hwnd, observed_at in observations:
            source = kind, surface, hwnd
            since, last = previous.get(source, (observed_at, observed_at))
            if observed_at - last > _VISUAL_SAMPLE_GAP:
                since = observed_at
            self.popup_evidence[source] = since, observed_at
            if observed_at - since >= adventure_network_error.NETWORK_ERROR_SECONDS:
                self.fail(kind, epoch)

    def tick(self, now=None):
        with self.lock:
            binding, epoch = self.binding, self.epoch
            if self.closed.is_set() or self.player.stop_event.is_set():
                return
            pause_total = self.player._total_pause_seconds
            if self.player.paused or pause_total != self.pause_total:
                self.popup_evidence.clear()
                self.loading_evidence.clear()
                self.pause_total = pause_total
                if binding is not None:
                    binding.missing_since.clear()
                    binding.tcp_since = None
                if self.player.paused:
                    return
            if self.failure:
                return
        if binding is None:
            self._check_lobby_startup(epoch)
            return
        def interrupted():
            return self.closed.is_set() or self.player.stop_event.is_set() or self.epoch != epoch

        def sampling_interrupted():
            return interrupted() or self.player.paused or self.player._total_pause_seconds != pause_total

        observations = []

        def observe_popup(detector, image, kind, surface, hwnd):
            try:
                if not detector(image):
                    return False
            except Exception:
                return False  # A failed detector cannot hide evidence from another detector or window.
            observed_at = time.monotonic() if now is None else now
            observations.append((kind, surface, hwnd, observed_at))
            return True

        try:
            if self._connection_lost(binding, epoch):
                return
            self._process_health(binding, epoch, time.monotonic() if now is None else now)
            if self.surface_epoch != epoch:
                self._release_surface()
                if binding.desktop_name is not None:
                    from .workspace_instance import current_workspace
                    workspace = current_workspace()
                    if workspace is not None and getattr(workspace.desktop, 'name', None) == binding.desktop_name:
                        self.desktop = workspace.desktop
                        self._desktop_borrowed = True
                    else:
                        from .adventure_desktop import BackgroundDesktop
                        self.desktop = BackgroundDesktop(name=binding.desktop_name)
                        self._desktop_borrowed = False
                    self.entry.capture_desktop = binding.desktop_name
                else:
                    self.desktop = None
                    self._desktop_borrowed = False
                    self.entry.capture_desktop = None
                self.surface_epoch = epoch
            self.surface_pause_total = pause_total
            captures = (('client', self.client_capture), ('lobby', self.lobby_capture))
            for _, capture in captures:
                capture.selected = capture.changed = False
                capture.pending_hwnd = None
            # A dead Flash renderer can leave AIR alive with a TCP connection.
            # Read its native host first; AIR's own frame can already be stalled.
            try:
                client_frame = self._capture_client(binding, sampling_interrupted)
            except Exception:
                client_frame = None
            if interrupted():
                return
            crashed = False
            if client_frame is not None and not sampling_interrupted():
                image, hwnd = client_frame
                crashed = observe_popup(flash_crash_visible, image, _FLASH_CRASH, 'client', hwnd)
                if not crashed and not sampling_interrupted():
                    observe_popup(adventure_network_error.network_popup_visible, image, _NETWORK_POPUP, 'client', hwnd)
            frame = None
            if not crashed and not sampling_interrupted():
                surface = SimpleNamespace(lobby=binding.lobby, desktop=self.desktop)
                try:
                    frame = self.entry._capture(surface, SimpleNamespace(is_set=sampling_interrupted))
                    if frame is not None and not sampling_interrupted():
                        observe_popup(adventure_network_error.network_popup_visible, frame[0], _NETWORK_POPUP,
                                      'lobby', frame[2])
                except Exception:
                    pass  # Unreadable frames cannot confirm the popup.
            loading_sources = (self._loading_sources(binding, client_frame, frame)
                               if not observations and not sampling_interrupted() else set())
            if interrupted() or self._connection_lost(binding, epoch):
                return
        except Exception:
            with self.lock:
                if epoch == self.epoch:
                    self.popup_evidence.clear()
                    self.loading_evidence.clear()
            if not interrupted():
                try:
                    self._connection_lost(binding, epoch)
                except psutil.Error:
                    pass  # A permission/query error does not confirm disconnection.
            return  # A missing/failed frame is not continuous popup evidence.
        now = time.monotonic() if now is None else now
        for _, capture in captures:
            if not capture.selected:
                capture.skip_unselected()
        pending = {(kind, capture.pending_hwnd) for kind, capture in captures if capture.pending_hwnd is not None}
        changed = {kind for kind, capture in captures if capture.changed}
        with self.lock:
            if interrupted() or self.failure:
                return
            if self.player.paused or self.player._total_pause_seconds != pause_total:
                self.popup_evidence.clear()
                self.loading_evidence.clear()
                return
            if changed:
                self.popup_evidence = {source: evidence for source, evidence in self.popup_evidence.items()
                                       if source[1] not in changed}
                self.loading_evidence = {source: evidence for source, evidence in self.loading_evidence.items()
                                         if source[0] not in changed}
            self._observe_loading(loading_sources, pending if not observations else set(), now, pause_total, epoch)
            self._observe_popups(observations, pending, now, epoch)

    def _run(self):
        try:
            while not self.closed.is_set():
                self.wake.wait(.5)
                self.wake.clear()
                self.tick()
        finally:
            self._release_surface()

    def close(self):
        self.closed.set()
        self.reset()
        if self.thread.ident is not None and self.thread is not threading.current_thread():
            self.thread.join(2)
        if self.thread.ident is None:
            self._release_surface()


def watch_workflow_game(*, lifecycle_lock, stop_generation):
    """Keep lifecycle adapters at the workflow entry, outside individual plugins."""
    def decorate(run):
        @wraps(run)
        def watched(host, *args, **kwargs):
            player = host.player
            watch = GameNetworkWatch(player, lifecycle_lock=lifecycle_lock(host),
                                     stop_generation=lambda: stop_generation(host))
            token = _active.set(watch)
            player.on_execution_check = watch.checkpoint
            try:
                watch.thread.start()
                return run(host, *args, **kwargs)
            finally:
                watch.close()
                if player.on_execution_check == watch.checkpoint:
                    player.on_execution_check = watch.previous_check
                _active.reset(token)
        return watched
    return decorate
