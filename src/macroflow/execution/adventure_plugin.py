"""Background lifecycle for the adventure room plugin, independent of Tk and combat."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import threading
import time
import traceback

import psutil

from .adventure_bridge import (AdventureBridge, GameRuntimeFailure, LobbyAttachTransportError,
                               LobbyDetachPending, NativeReadReceiptTimeout, SendContextChanged)
from .adventure_entry import AdventureEntry
from .adventure_battle_exit import (AdventureBattleExit, BattleOwnershipPending, BattleProcessPending,
                                    battle_loading_tcp_eof, battle_process_connected, failed_battle_launch,
                                    initialized_battle_launch)
from .adventure_background_guard import AdventureBackgroundGuard
from .adventure_network_error import NETWORK_ERROR_SECONDS, loading_shell_visible, network_popup_visible
from .flash_crash_protocol import check_flash_crash
from .game_network_watch import _active as active_network_watch
from .game_network_watch import game_launch_interrupted
from .adventure_recovery import (AdventureRecovery, PAGE_LABELS, SERVERS,
                                 game_processes, minimize_game_windows,
                                 server_id_value, stall_seconds_value)
from .adventure_login_cache import AdventureLoginCache
from .adventure_rooms import (JOIN_CHECKS, JOIN_CHECK_SECONDS, JOIN_REQUESTS, ROOM_ACK_SECONDS,
                              RoomPolicy, RoomSession, load_catalog, stay_minutes_value,
                              min_peer_level_value, min_peer_vip_value, chapter_sort_value, _account_number)
from .adventure_wave import read_adventure_wave


_WORKFLOW_READ_RECEIPT_GRACE_SECONDS = 20
_POSTBATTLE_DETACH_SECONDS = 8
_CLEANUP_RETRY_SECONDS = 30
_CLEANUP_RETRY_INTERVAL = 0.5
_STAY_CLOCK_MAX_AGE = 2
_WAVE_SAMPLE_MAX_AGE = 2
_BATTLE_READ_ERRORS = (RuntimeError, OSError, psutil.Error, AttributeError, KeyError, TypeError, ValueError)

_SLOW_REFRESH_SECONDS = 15
_FAST_REFRESH_SECONDS = 3
_FAST_REFRESH_WINDOW = 20


def refresh_interval(session, now: float) -> float:
    """刚打完一局、或房间列表还没拿到时短轮询；平时 15 秒一次，别把协议刷爆。"""
    if session is None:
        return _SLOW_REFRESH_SECONDS
    returned = getattr(session, "battle_returned_at", None)
    if returned is not None and 0 <= now - float(returned) <= _FAST_REFRESH_WINDOW:
        return _FAST_REFRESH_SECONDS
    if not getattr(session, "rooms_ready", True) or getattr(session, "join_sync_pending", False):
        return _FAST_REFRESH_SECONDS
    return _SLOW_REFRESH_SECONDS


class _PrivateLauncherPreparationPending(BattleProcessPending):
    """The Adventure private launcher can retry preparation before joining."""


class _PrivateLauncherArmFailure(SendContextChanged):
    """The join guard refused to post because the launcher could not arm."""

    def __init__(self, reason, *, unarmed):
        super().__init__(reason)
        self.unarmed = unarmed


@dataclass
class _PostbattleDetach:
    lobby: psutil.Process
    identity: tuple[int, float]
    account: tuple
    started_at: float
    deadline: float
    detached: bool = False
    reason: str = '返厅后未收到大厅只读查询回执'
    recover_read: bool = False


@dataclass
class _PostbattleInPlace:
    bridge: AdventureBridge
    lobby: psutil.Process
    master: tuple
    rpg_generation: int
    rpg: tuple
    account: tuple
    next_poll: float


@dataclass
class _PrivateRpgHandoff:
    attempt: object
    entered_at: float
    battle_ready: bool
    exited_at: float | None = None
    last_loading_tcp_probe: float = -float('inf')
    loading_tcp_eof: tuple[str, str] | None = None
    loading_tcp_absences: int = 0


@dataclass
class _IdleRpgRecovery:
    bridge: AdventureBridge
    lobby: psutil.Process
    native: object
    master: tuple
    old_channel: tuple
    generation: int
    account: tuple
    window_seconds: int
    deadline: float


@dataclass
class _RpgChannelGrace:
    bridge: AdventureBridge
    session: RoomSession
    master: tuple
    generation: int
    phase: str
    deadline: float
    status: str


@dataclass
class _AdventureBattleProbe:
    session: RoomSession
    bridge: AdventureBridge
    lobby_pid: int
    room: dict
    process: psutil.Process
    visit: tuple[int, int, float]
    started_at: float
    thread: threading.Thread | None = field(default=None, init=False)


@dataclass
class _AdventureStayClockProbe(_AdventureBattleProbe):
    sample: tuple[float, float] | None = None


@dataclass
class _AdventureWaveProbe(_AdventureBattleProbe):
    room_visit: int
    wave: tuple[int, int] | None = None

    @property
    def wave_message(self):
        current, total = self.wave
        return f'冒险波次 {current}/{total}'


class _ActivityStop:
    """Use existing cancellation checkpoints to also wait for a global pause."""
    def __init__(self, plugin):
        self.plugin = plugin

    def is_set(self):
        plugin = self.plugin
        plugin._sync_pause()
        while plugin.paused and not plugin.stop_event.is_set() and not plugin.closed.is_set():
            plugin.stop_event.wait(.05)
            plugin._sync_pause()
        return plugin.stop_event.is_set() or plugin.closed.is_set()

    def wait(self, timeout=None):
        # Release any held mouse button before waiting at the next checkpoint.
        return self.plugin.stop_event.wait(timeout)


def selection_path():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'adventure-rooms.json'


def tick_error_path():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'adventure-tick-error.json'


def load_chapter_sort(path=None, *, strict=False):
    try:
        data = json.loads(Path(path or selection_path()).read_text('utf-8'))
        return chapter_sort_value(data.get('chapter_sort', 'desc'))
    except (OSError, ValueError, TypeError, AttributeError):
        if strict:
            raise
        return 'desc'


def load_selection(known, path=None, *, strict=False):
    try:
        data = json.loads(Path(path or selection_path()).read_text('utf-8'))
        if not isinstance(data, dict):
            raise ValueError('冒险设置须为对象')
        chapter_sort = chapter_sort_value(data.get('chapter_sort', 'desc'))
        selected = list(dict.fromkeys(int(c) for c in data['selected'] if int(c) in known))
        minutes = stay_minutes_value(data.get('stay_minutes', 7))
        min_peer_level = min_peer_level_value(data.get('min_peer_level', 60))
        peer_level_enabled = data.get('peer_level_enabled', True)
        if type(peer_level_enabled) is not bool:
            raise ValueError('队友等级筛选开关无效')
        auto_restart = data.get('auto_restart', True)
        if type(auto_restart) is not bool:
            raise ValueError('自动重启设置无效')
        stall_seconds = stall_seconds_value(data.get('stall_seconds', 20))
        server_id = server_id_value(data.get('server_id', 1))
        private_desktop = data.get('private_desktop', False)
        if type(private_desktop) is not bool:
            raise ValueError('私有桌面设置无效')
        hide_after_battle = data.get('hide_after_battle', False)
        if type(hide_after_battle) is not bool:
            raise ValueError('进战后隐藏设置无效')
        peer_vip_enabled = data.get('peer_vip_enabled', True)
        if type(peer_vip_enabled) is not bool:
            raise ValueError('队友 VIP 筛选开关无效')
        min_peer_vip = min_peer_vip_value(data.get('min_peer_vip', 7))
        difficulty_ids = data.get('difficulty_ids')
        if difficulty_ids is not None and (not isinstance(difficulty_ids, list)
                or any(type(key) is not int or key <= 0 for key in difficulty_ids)):
            raise ValueError('关卡选择无效')
    except (OSError, ValueError, TypeError, KeyError):
        if strict:
            raise
        selected, minutes, min_peer_level, chapter_sort = [], 7, 60, 'desc'
        auto_restart, stall_seconds = True, 20
        server_id, private_desktop = 1, False
        hide_after_battle = False
        peer_level_enabled, peer_vip_enabled, min_peer_vip = True, True, 7
        difficulty_ids = None
    order = sorted(set(known), reverse=chapter_sort == 'desc')
    selected = [key for key in order if key in selected]
    return (order, selected, minutes, min_peer_level, auto_restart, stall_seconds,
            server_id, private_desktop, hide_after_battle, peer_vip_enabled, min_peer_vip, peer_level_enabled,
            difficulty_ids)


def save_selection(order, selected, path=None, *, stay_minutes=7, min_peer_level=60,
                   auto_restart=True, stall_seconds=20, server_id=1,
                   private_desktop=False, hide_after_battle=False, peer_level_enabled=True,
                   peer_vip_enabled=True, min_peer_vip=7, difficulty_ids=None, chapter_sort='desc'):
    chapter_sort = chapter_sort_value(chapter_sort)
    minutes = stay_minutes_value(stay_minutes)
    threshold = min_peer_level_value(min_peer_level)
    if type(peer_level_enabled) is not bool:
        raise ValueError('队友等级筛选开关无效')
    seconds = stall_seconds_value(stall_seconds)
    server_id = server_id_value(server_id)
    if type(auto_restart) is not bool:
        raise ValueError('自动重启设置无效')
    if type(private_desktop) is not bool:
        raise ValueError('私有桌面设置无效')
    if type(hide_after_battle) is not bool:
        raise ValueError('进战后隐藏设置无效')
    if type(peer_vip_enabled) is not bool:
        raise ValueError('队友 VIP 筛选开关无效')
    min_peer_vip = min_peer_vip_value(min_peer_vip)
    if difficulty_ids is not None and (not isinstance(difficulty_ids, list)
            or any(type(key) is not int or key <= 0 for key in difficulty_ids)):
        raise ValueError('关卡选择无效')
    if (len(set(order)) != len(order) or len(set(selected)) != len(selected)
            or any(type(c) is not int for c in order + selected) or not set(selected) <= set(order)):
        raise ValueError('章节顺序或勾选无效')
    order = sorted(order, reverse=chapter_sort == 'desc')
    selected = [key for key in order if key in selected]
    target = Path(path or selection_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps({'selected': selected, 'stay_minutes': minutes,
                                     'min_peer_level': threshold, 'auto_restart': auto_restart,
                                     'peer_level_enabled': peer_level_enabled,
                                     'stall_seconds': seconds, 'server_id': server_id,
                                     'private_desktop': private_desktop,
                                     'hide_after_battle': hide_after_battle,
                                     'peer_vip_enabled': peer_vip_enabled, 'min_peer_vip': min_peer_vip,
                                     'difficulty_ids': difficulty_ids, 'chapter_sort': chapter_sort},
                                    ensure_ascii=False), 'utf-8')
    temporary.replace(target)


def current_adventure_config(*, strict=False):
    """Resolve the shared plugin settings when a workflow loads or starts."""
    known = [int(chapter['id']) for chapter in load_catalog()['chapters']]
    (order, selected, minutes, peer_level, auto_restart, seconds,
     server_id, private_desktop, hide_after_battle, peer_vip_enabled, min_peer_vip,
     peer_level_enabled, difficulty_ids) = load_selection(known, strict=strict)
    return dict(chapters=[key for key in order if key in selected], stay_minutes=minutes,
                chapter_sort=load_chapter_sort(strict=strict),
                min_peer_level=peer_level, auto_restart=auto_restart, stall_seconds=seconds,
                peer_level_enabled=peer_level_enabled,
                server_id=server_id, private_desktop=private_desktop,
                hide_after_battle=hide_after_battle, peer_vip_enabled=peer_vip_enabled, min_peer_vip=min_peer_vip,
                difficulty_ids=difficulty_ids)


def save_adventure_workflow_config(config):
    """Workflow editors update the same settings as the standalone plugin."""
    settings = current_adventure_config()
    settings.update(config)
    selected = settings.pop('chapters')
    known = sorted(int(chapter['id']) for chapter in load_catalog()['chapters'])
    save_selection(known, selected, **settings)
    return current_adventure_config()


class AdventureRoomPlugin:
    def __init__(self, app, policy=None, *, paused=None, on_message=None, run_state=None,
                 current_lobby_only=False, workflow_owned=False, on_stop_request=None):
        self.app = app
        self.on_message = on_message
        self.on_stop_request = on_stop_request
        self.current_lobby_only = current_lobby_only
        self.workflow_owned = workflow_owned
        self.room_only = False
        self.prefer_current_server = False
        self.session = RoomSession(policy or RoomPolicy(load_catalog()), run_state=run_state)
        self.bridge = self._make_bridge(self.session)
        self.battle_exit = AdventureBattleExit()
        self.recovery = AdventureRecovery()
        self.login_cache = AdventureLoginCache()
        self.entry = AdventureEntry(template_reference_width=1024)
        self.network_entry = AdventureEntry(capture_timeout=2)
        if self.recovery.desktop is not None:
            # 工作区私有桌面：入口/断线检测帧必须从同一私有桌面读取，
            # 不能在默认桌面调用 PrintWindow 导致读取空白或失败。
            self.entry.capture_desktop = self.recovery.desktop.name
            self.network_entry.capture_desktop = self.recovery.desktop.name
        self.auto_restart, self.stall_seconds = True, 20
        self.private_desktop = False
        self._private_battle = None
        self._private_battle_desktop = None
        self._private_battle_display_ready = False
        self._startup_battles = None
        self._leftover_close = None
        self.hide_after_battle = False
        self.paused = False
        self.pause_started = None
        self.pause_generation = 0
        self.pause_source = paused
        self.restore_pending = False
        self.restore_stage = self.restore_deadline = None
        self.workflow_restart_reason = None
        self.workflow_terminal_failure = None
        self.workflow_lobby_attach_relaunch = False
        self._lobby_attachment_confirmed = False
        self.restart_requested = None
        self.restarting = False
        self.stop_event = threading.Event()
        self.abandon_event = threading.Event()
        self.stop_without_return_requested = False
        self.lifecycle_lock = threading.RLock()
        self.pause_lock = threading.RLock()
        self.closed = threading.Event()
        self.activity_stop = _ActivityStop(self)
        self.thread = None
        self.cleanup_pending = False
        self._cleanup_failure = None
        self._cleanup_lock = threading.Lock()
        self._cleanup_thread = None
        self._cleanup_active = False
        self._cleanup_retry_deadline = None
        self.network_watch = None
        self.last_master = self.last_rooms = self.last_attach = -1000.0
        self.last_rpg_socket = self.last_master_socket = None
        self._join_recovery_since = None
        self._private_load_recovery_since = None
        self._private_shard_wait = None
        self._private_rpg_handoff = None
        self._postbattle_detach = None
        self._postbattle_resync_started_at = None
        self._postbattle_resync_until = None
        self._postbattle_expected_account = None
        self._postbattle_in_place = None
        self.last_exit_probe = -1000.0
        self.last_roster_probe = -1000.0
        self._last_stay_clock_probe = -float('inf')
        self._stay_clock_probe = None
        self._game_stay_sample = None
        self._last_wave_probe = -float('inf')
        self._wave_probe = None
        self._last_wave_sample = None
        self.last_page_probe = -1000.0
        self.failure_stage = '检测当前游戏阶段'
        self.generation = 0
        self.last_battle_probe = -1000.0
        self.battle_waiting = False
        # 工作流模式下是否由插件自己做冒险入口点击：默认交给工作流步骤，
        # 只有插件自己重启过客户端后才补做。
        self.entry_after_restart = False
        self.channel_waiting_since = None
        self.disconnected_since = None
        self.tick_error_since = None
        self.battle_disconnects = 0
        self.battle_tcp_identity, self.battle_tcp_seen = None, False
        self.last_network_probe = -1000.0
        self._idle_rpg_recovery = None
        self._rpg_channel_grace = None
        self._rpg_grace_probe_at = -1000.0
        self.network_popup_since = None
        self._network_popup_ticket = None
        self.loading_shell_since = None
        self.last_popup_probe = -1000.0
        self.startup_battle_since = None
        self.last_tick_error = None
        self.last_minimize = -1000.0
        self._selection_stamp = self._config_stamp()

    def start(self, chapters, stay_minutes=7, min_peer_level=60, *, auto_restart=True,
              stall_seconds=20, server_id=1, private_desktop=False,
              hide_after_battle=False, room_only=False, peer_level_enabled=True,
              peer_vip_enabled=True, min_peer_vip=7, difficulty_ids=None, chapter_sort='desc',
              chapter_minutes=None, prefer_current_server=False, _session_factory=RoomSession):
        if not self.lifecycle_lock.acquire(blocking=False):
            raise RuntimeError('冒险自动进房正在初始化或收尾，请稍后再启动；F12 可取消')
        try:
            if self.closed.is_set():
                raise RuntimeError('插件已关闭，请重新启动软件')
            if self.restore_pending:
                raise RuntimeError('正在正常返回冒险大厅，请等待返回完成后再启动')
            if self.cleanup_pending:
                self.retry_cleanup()
                raise RuntimeError('冒险后台资源尚未释放，请等待旧会话分离后再启动')
            if (self.restart_requested is not None or self.restarting
                    or self.recovery.waiting_until is not None):
                raise RuntimeError('正在重启或等待新客户端恢复；F12 可取消，不会重复重启')
            warehouse = self.app.__dict__.get('_warehouse_plugin')
            if warehouse is not None and not warehouse.closed:
                raise RuntimeError('请先关闭仓库一键开启窗口，再启动冒险自动进房')
            seconds = stall_seconds_value(stall_seconds)
            if type(auto_restart) is not bool:
                raise ValueError('自动重启设置无效')
            if type(private_desktop) is not bool:
                raise ValueError('私有桌面设置无效')
            if type(hide_after_battle) is not bool:
                raise ValueError('进战后隐藏设置无效')
            if self.session.running or (self._postbattle_detach is not None and not self.stop_event.is_set()):
                raise RuntimeError('自动进房已运行；F12 可停止')
            target = server_id_value(server_id)
            if private_desktop and not room_only and not prefer_current_server and target != 1:
                raise ValueError('冒险战斗私有桌面仅支持 4399 双线一区')
            # Cancellation after initialization begins must survive this start.
            self.stop_event.clear()
            self.stop_without_return_requested = False
            candidate = _session_factory(self.session.policy, run_state=self.session.run_state,
                                         chapter_minutes=chapter_minutes)
            chapters = sorted(chapters, reverse=chapter_sort_value(chapter_sort) == 'desc')
            candidate.start(chapters, stay_minutes=stay_minutes, min_peer_level=min_peer_level,
                            peer_level_enabled=peer_level_enabled,
                            peer_vip_enabled=peer_vip_enabled, min_peer_vip=min_peer_vip,
                            difficulty_ids=difficulty_ids)
            candidate.notify = self._notify
            self.private_desktop = private_desktop
            self.hide_after_battle = hide_after_battle or room_only
            self.room_only = room_only
            self.prefer_current_server = prefer_current_server
            self.workflow_restart_reason = None
            self.workflow_terminal_failure = None
            self.workflow_lobby_attach_relaunch = False
            self._lobby_attachment_confirmed = False
            self.auto_restart, self.stall_seconds = auto_restart and not room_only, seconds
            self.entry_after_restart = False
            self.channel_waiting_since = None
            self.recovery.attempts = 0
            self.recovery.target_server_id = target
            self.failure_stage = '检测当前游戏阶段'
            self.recovery.record_page('unknown', time.monotonic())
            self.generation += 1
            self.restart_requested = candidate
            self._selection_stamp = self._config_stamp()
            self.network_watch = active_network_watch.get()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.run, name='MacroFlowAdventureRooms', daemon=True)
                self.thread.start()
        finally:
            self.lifecycle_lock.release()

    def stop(self):
        # Called directly from the global keyboard hook: never wait for a
        # connection or protocol callback. The worker completes deferred cleanup.
        self.stop_without_return_requested = False
        self.stop_event.set()
        if not self.lifecycle_lock.acquire(blocking=False):
            return
        try:
            if not self.session.lock.acquire(blocking=False):
                return
            try:
                self._finish_stop()
            finally:
                self.session.lock.release()
        finally:
            self.lifecycle_lock.release()

    def stop_without_return(self, abandon=False):
        """Stop automation while leaving the current game room untouched.

        abandon drops the old room outright: used when the whole workflow is
        torn down and no return would ever be observed.
        """
        self.stop_without_return_requested = True
        self.stop_event.set()
        if not self.lifecycle_lock.acquire(blocking=False):
            return
        try:
            if not self.session.lock.acquire(blocking=False):
                return
            try:
                self._finish_stop_without_return(abandon)
            finally:
                self.session.lock.release()
        finally:
            self.lifecycle_lock.release()

    def _finish_stop_without_return(self, abandon=False):
        # Do not start an exit on F12, but finish a return already in flight.
        restarting_workflow = self.workflow_restart_reason is not None
        if self.restore_pending and not restarting_workflow:
            return
        pending = self.session.pending
        if not abandon and not restarting_workflow and (self.session.phase in ('exiting', 'leaving_team')
                or self.session.quota_wait_started is not None
                or self.session.target is not None and self.recovery.page == 'returning'
                or pending and pending[0] in ('return_to_lobby', 'leaveRpgTeam')):
            self._finish_stop()
            return
        self.restore_pending = False
        self.generation += 1
        self.restart_requested = None
        self.recovery.waiting_until = None
        self.battle_waiting = False
        self.channel_waiting_since = None
        self.restore_stage = self.restore_deadline = None
        if abandon:
            # The old room is dropped outright, so no in-flight request is worth confirming.
            self.session.pending = None
        self.session.stop()
        self.battle_exit.cancel()

    def _finish_stop(self):
        """Complete cancellation with both lifecycle and room locks held."""
        if (self._postbattle_detach is not None or self._postbattle_resync_until is not None
                or self.private_desktop and (self._private_battle is None or self._private_battle.attempt is None)):
            self._finish_stop_without_return(abandon=True)
            return
        self.generation += 1
        self.restart_requested = None
        self.recovery.waiting_until = None
        self.battle_waiting = False
        self.channel_waiting_since = None
        joining = self.session.pending and self.session.pending[0] in ('joinRpgRoom', 'joinRpgRestrictionRoom')
        returning = (self.session.quota_wait_started is not None
                     or self.session.target is not None and (
                         self.recovery.page in ('battle_loading', 'battle', 'returning')
                         or self.battle_exit.process is not None))
        if (joining or returning or self.session.phase in ('occupied', 'exiting', 'leaving_team')) \
                and self.bridge.pid is not None:
            if not self.restore_pending:
                self.restore_stage = ('join' if joining else 'battle' if self.session.phase == 'exiting' else
                                      'team' if self.session.phase == 'leaving_team' and self.session.pending else None)
                self.restore_deadline = None
            self.restore_pending = True
        self.session.stop()
        if not self.restore_pending:
            self.battle_exit.cancel()

    def set_paused(self, paused):
        """Freeze automation and its deadlines; the game's own session keeps running."""
        paused = bool(paused)
        with self.pause_lock:
            if self.paused == paused:
                return
            now = time.monotonic()
            self.paused = paused
            self.pause_generation += 1
            self.battle_exit.set_paused(paused)
            if paused:
                self.network_popup_since = None
                self.loading_shell_since = None
                self.pause_started = now
                return
            elapsed = now - self.pause_started
            self.pause_started = None
            self._last_stay_clock_probe = -float('inf')
            self._game_stay_sample = None
            with self.session.lock:
                for attr in ('entered_at', 'quota_wait_started', 'battle_returned_at'):
                    value = getattr(self.session, attr)
                    if value is not None:
                        setattr(self.session, attr, value + elapsed)
                shard_wait = self._private_shard_wait
                if shard_wait is not None:
                    connection, started = shard_wait
                    self._private_shard_wait = connection, started + elapsed
                handoff = self._private_rpg_handoff
                if handoff is not None:
                    handoff.entered_at += elapsed
                    if handoff.exited_at is not None:
                        handoff.exited_at += elapsed
                    handoff.loading_tcp_eof = None
                    handoff.loading_tcp_absences = 0
                if self._idle_rpg_recovery is not None:
                    self._idle_rpg_recovery.deadline += elapsed
                if self._rpg_channel_grace is not None:
                    self._rpg_channel_grace.deadline += elapsed
                if self.session.pending is not None:
                    name, deadline = self.session.pending
                    self.session.pending = (name, deadline + elapsed)
                # Roster observations age in real time.
                self.session._clear_peer_snapshot()
            # 走 record_page 而不是直接加时间：暂停期间停在返回大厅/加载页面是
            # 正常的，恢复时要把卡住计时清零，否则一恢复就被判超时重启客户端。
            self.recovery.record_page(self.recovery.page, now, resume=True)
            if self.recovery.waiting_until is not None:
                self.recovery.waiting_until += elapsed
            if self.channel_waiting_since is not None:
                self.channel_waiting_since += elapsed
            for attr in ('disconnected_since', 'tick_error_since', 'startup_battle_since',
                         '_join_recovery_since', '_private_load_recovery_since', '_postbattle_resync_until'):
                value = getattr(self, attr)
                if value is not None:
                    setattr(self, attr, value + elapsed)
            if self._postbattle_detach is not None:
                self._postbattle_detach.deadline += elapsed
            self.battle_disconnects = 0

    def _sync_pause(self):
        if self.pause_source is not None:
            self.set_paused(bool(self.pause_source()))

    def _restore_lobby(self, now):
        """Stop joining, then use the game's normal return and acknowledged team leave.

        Cleanup stays on the worker: F12 never blocks on a native RPC. Never restart
        or terminate an existing native desktop game to recover its hall.
        """
        if not self.restore_pending:
            return
        if self.abandon_event.is_set():
            self.restore_pending = False
            return
        try:
            launch = self._private_battle
            if (launch is not None and launch.attempt is not None
                    and self.restore_stage in (None, 'join', 'loading') and self.session.pending is None
                    and self.session.joined_room is launch.attempt.target and launch.bound_process is None
                    and launch.confirm_suppressed_without_child()):
                self.restore_stage = 'battle'
            # Use the cached process identity: detach can clear bridge.pid, and
            # Windows may already have reused the old numeric PID.
            if self.recovery.lobby is not None and not self.recovery.lobby.is_running():
                self.restore_pending = False
                self.restore_stage = self.restore_deadline = None
                self.session.stop()
                self.battle_exit.cancel()
                self.session.status = '已停止；本次游戏大厅已关闭，取消返回大厅等待'
                return
            if self.restore_deadline is None:
                self.restore_deadline = now + 20
                self.battle_exit.set_paused(False)  # Explicit stop must also return safely from a paused battle.
                # The room enters 'exiting' before Unity is ready to accept the post.
                if self.restore_stage == 'battle' and not self.battle_exit.return_requested:
                    self.restore_stage = None
            if now >= self.restore_deadline:
                self.restore_pending = False
                self.restore_stage = self.restore_deadline = None
                self.session.status = '已停止；返回冒险大厅未获确认，请在游戏内正常返回（未重启或关闭游戏）'
                self.battle_exit.cancel()
                return
            cleanup = self.abandon_event
            if self.restore_stage == 'join':
                if self.session.pending is not None:
                    self.session.status = '已停止进房，等待在途进房请求确认后正常返回冒险大厅'
                    return
                self.restore_stage = 'loading' if self.session.phase == 'occupied' else None
            if self.restore_stage == 'loading':
                if self.battle_exit.find_battle(self.bridge.pid) is None:
                    self.session.status = '已停止进房，等待已确认的战斗端载入后正常返回冒险大厅'
                    return
                self.restore_stage = None
            if self.restore_stage is None:
                if self.battle_exit.find_battle(self.bridge.pid) is not None:
                    return_options = self._battle_return_options()
                    self.battle_exit.protect(self.bridge.pid, cleanup, **return_options)
                    if self.battle_exit.request(self.bridge.pid, cleanup, **return_options) is None:
                        self.session.status = '已停止进房，等待战斗端就绪后正常返回冒险大厅'
                        return
                    self.restore_stage = 'battle'
                    self.session.status = '已停止进房，正在正常退出当前战斗返回冒险大厅'
                    return
                self.restore_stage = 'battle'
            if self.restore_stage == 'battle':
                if not self._battle_absence_confirmed(self.battle_exit.find_battle(self.bridge.pid)):
                    return
                if self.battle_exit.close() is False:
                    self.session.status = '已停止进房，等待旧战斗会话分离后退队'
                    return
                if self.bridge.rpg_socket is None:
                    return  # Keep the lobby bridge attached while its own channel reconnects.
                session, bridge = self.session, self.bridge
                guard = self._restore_leave_guard()
                with session.lock:
                    previous = session.phase, session.pending
                    session.phase = 'leaving_team'
                    pending = session.pending = ('leaveRpgTeam', self.restore_deadline)
                if guard is None:
                    bridge.send('rpg', 'leaveRpgTeam', [], cleanup)
                else:
                    try:
                        sent = bridge.send('rpg', 'leaveRpgTeam', [], cleanup, before_post=guard)
                    except (SendContextChanged, BattleProcessPending):
                        sent = False  # A native pre-post fence proves this request was not sent.
                    if sent is False:
                        with session.lock:
                            if (self.session is session and session.phase == 'leaving_team'
                                    and session.pending is pending):
                                session.phase, session.pending = previous
                                session.status = '已停止进房，等待战斗端及冒险连接状态确认后退队'
                        return
                self.restore_stage = 'team'
                return
            if self.session.phase == 'idle' and self.session.pending is None:
                self.restore_pending = False
                self.restore_stage = self.restore_deadline = None
                self.session.quota_wait_started = None
                self.session.target = None
                self.session.battle_started = self.session.returned = self.session.ended = False
                self.session.status = '已停止，已返回冒险大厅'
        except BattleProcessPending as exc:
            self.session.status = f'已停止进房，等待战斗端状态明确后正常返回：{exc}'
        except Exception as exc:
            self.restore_pending = False
            self.restore_stage = self.restore_deadline = None
            self.battle_exit.cancel()
            self.session.status = f'已停止；正常返回冒险大厅失败：{exc}；未重启或关闭游戏'

    def retire_if_idle(self) -> bool:
        """Hand off only after this idle plugin has released its native resources."""
        if not self.lifecycle_lock.acquire(blocking=False):
            return False
        try:
            if not self.closed.is_set():
                if self.running or self.restore_pending:
                    return False
                self.close(wait=False)
            if self.cleanup_pending:
                self.retry_cleanup()
                return False
            return not self.owns_game_resources
        finally:
            self.lifecycle_lock.release()

    def close(self, wait=True):
        # Teardown never schedules a lobby return: a return started earlier
        # stays alive, an unstarted one is dropped with the old room.
        if not wait:
            self.abandon_event.set()
        self.stop_without_return(abandon=True)
        self.closed.set()
        if not wait:
            self.restore_pending = False
            if self.thread is not None or self.cleanup_pending:
                threading.Thread(target=self._close_resources, kwargs={'worker_timeout': None},
                                 name='MacroFlowAdventureClose', daemon=True).start()
            return
        self._close_resources()

    def _close_resources(self, *, worker_timeout=25):
        worker = self.thread
        if worker is not None:
            if worker is not threading.current_thread():
                worker.join(timeout=worker_timeout)
            if worker.is_alive():
                return  # The worker still owns the bridge and private desktop.
        if self.cleanup_pending:
            self.retry_cleanup(follow_exit=True)
            return
        if worker is None:
            self.recovery.close()  # A finished worker already released these resources.
        self._cleanup_message(f'冒险停止收尾：{self.session.status}')

    def retry_cleanup(self, *, follow_exit=False):
        """Retry release in the background while the old client finishes exiting."""
        with self._cleanup_lock:
            if (not self.cleanup_pending
                    or (self.thread is not None and self.thread.is_alive())):
                return
            if follow_exit and self._cleanup_retry_deadline is None:
                self._cleanup_retry_deadline = time.monotonic() + _CLEANUP_RETRY_SECONDS
            if self._cleanup_active:
                return
            self._cleanup_thread = threading.Thread(target=self._retry_game_resources,
                                                    name='MacroFlowAdventureCleanup', daemon=True)
            self._cleanup_active = True
            try:
                self._cleanup_thread.start()
            except RuntimeError:
                self._cleanup_thread = None
                self._cleanup_active = False
                raise

    def _retry_game_resources(self):
        while True:
            self._release_game_resources()
            with self._cleanup_lock:
                released = not self.cleanup_pending
                deadline = self._cleanup_retry_deadline
                remaining = deadline - time.monotonic() if deadline is not None else 0
                if released or remaining <= 0:
                    self._cleanup_active = False
                    break
            time.sleep(min(_CLEANUP_RETRY_INTERVAL, remaining))
        if released:
            self._cleanup_message('冒险后台资源已释放。')

    def retired_lobby_exited(self) -> bool:
        """An exited lobby is safe to replace after the host stops using Frida."""
        import psutil

        lobby = self.recovery.lobby
        if (lobby is None or self._private_battle is not None
                or not self.closed.is_set() or not self.stop_event.is_set()):
            return False
        if not self.bridge.closed or self.bridge.native_operation_pending:
            return False
        try:
            return not lobby.is_running()
        except (psutil.Error, OSError):
            return False

    def _release_game_resources(self):
        self.cleanup_pending = True
        try:
            self._close_battle_session()
            self._close_private_battle()
            self.bridge.close()
            self.recovery.close()
        except Exception as exc:
            reason = str(exc)
            if reason != self._cleanup_failure:
                self._cleanup_failure = reason
                self._cleanup_message(f'冒险后台资源尚未释放：{reason}')
        else:
            self._cleanup_failure = None
            self.cleanup_pending = False

    def _cleanup_message(self, message):
        if self.on_message is not None:
            try:
                self.on_message(message)
            except Exception:
                pass  # Diagnostic output must not interrupt shutdown.

    @staticmethod
    def _config_stamp():
        try:
            stat = selection_path().stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def _refresh_config(self):
        if self.current_lobby_only:
            return  # Attached plugins own their settings independently of adventure room preferences.
        stamp = self._config_stamp()
        if stamp is None or stamp == self._selection_stamp:
            return
        try:
            # A partial/invalid external edit must never apply default settings.
            data = json.loads(selection_path().read_text('utf-8'))
            if not isinstance(data, dict):
                return
            config = current_adventure_config(strict=True)
            session = self.restart_requested or self.session
            checked = RoomSession(session.policy)
            checked.start(config['chapters'] or session.chapters or [next(iter(session.policy.chapters))],
                          stay_minutes=config['stay_minutes'],
                          min_peer_level=config['min_peer_level'],
                          peer_level_enabled=config['peer_level_enabled'],
                          peer_vip_enabled=config['peer_vip_enabled'], min_peer_vip=config['min_peer_vip'],
                          difficulty_ids=config['difficulty_ids'] if config['chapters'] else None)
            if not config['chapters']:
                if config['difficulty_ids']:
                    return
                checked.chapters, checked.difficulty_ids = [], []
        except (OSError, ValueError, TypeError, KeyError):
            return
        with session.lock:
            for name in ('chapters', 'difficulty_ids', 'stay_seconds', 'min_peer_level',
                         'peer_level_enabled', 'peer_vip_enabled', 'min_peer_vip'):
                setattr(session, name, getattr(checked, name))
            session.rejected.clear()
        self.auto_restart = config['auto_restart'] and not self.room_only
        self.stall_seconds = config['stall_seconds']
        if not self.private_desktop and not self.prefer_current_server:
            self.recovery.target_server_id = config['server_id']
        self.hide_after_battle = config['hide_after_battle'] or self.room_only
        # The current desktop cannot be moved while its process is running.
        self._selection_stamp = stamp

    @property
    def running(self):
        return (self.session.running or self.restart_requested is not None or self.restarting
                or self.room_only and not self.stop_event.is_set() and not self.closed.is_set())

    @property
    def owns_game_resources(self) -> bool:
        worker = self.thread
        return (worker is not None and worker.is_alive()) or self.cleanup_pending

    @property
    def private_startup_pending(self):
        launch, session = self._private_battle, self.session
        attempt = launch.attempt if launch is not None else None
        with session.lock:
            return (self.private_desktop and attempt is not None and attempt.session is session
                    and session.running and session.target is attempt.target
                    and (self._private_load_recovery_since is not None
                         or session.phase in ('joining', 'occupied')
                         and launch.bound_process is None and not session.battle_loaded
                         and not self._private_battle_display_ready))

    def snapshot(self):
        desktop = self.display_desktop
        session = self.session
        with session.lock:
            state = session.snapshot()
            sample = self._game_stay_sample
            remaining = state.get('remaining_seconds')
            if sample is not None and remaining is not None and self._same_adventure_stay_visit(sample):
                sampled_at, deadline = sample.sample
                now = session.clock()
                if now - sampled_at <= _STAY_CLOCK_MAX_AGE:
                    state['remaining_seconds'] = min(remaining, max(0, deadline - now))
            wave = self._last_wave_sample
            state['wave_progress'] = (wave.wave_message
                                      if wave is not None and self._current_wave_sample(wave, session.clock()) else None)
        terminal_failure = self.workflow_terminal_failure
        if self.bridge.battle_engine == 0:
            state['status'] = self.bridge.error
            state['remaining_seconds'] = None
            terminal_failure = self.bridge.error or terminal_failure
        return {**state, 'connected': self.bridge.rpg_socket is not None,
                'battle_engine': self.bridge.battle_engine,
                'running': self.running,
                'pid': self.bridge.pid, 'error': self.bridge.error,
                'page': self.recovery.page, 'page_label': PAGE_LABELS[self.recovery.page],
                'restart_count': self.recovery.attempts, 'recovery_error': self.recovery.error,
                'workflow_restart_reason': self.workflow_restart_reason,
                'workflow_terminal_failure': terminal_failure,
                'login_cache_status': self.login_cache.status,
                'game_visible': bool(getattr(desktop, 'visible', False)),
                'game_desktop': desktop is not None,
                'private_desktop': self.private_desktop,
                'hide_after_battle': self.hide_after_battle,
                'paused': self.paused, 'restoring_lobby': self.restore_pending,
                'recovering_battle_return': self.battle_exit.close_process is not None}

    @property
    def display_desktop(self):
        if not self.private_desktop:
            return self.recovery.desktop
        desktop = self._private_battle_desktop
        if desktop is not None and (desktop.visible or self._private_battle_display_ready):
            return desktop
        return None

    def toggle_game_desktop(self, *, expected_desktop=None, target_visible: bool | None = None):
        """Show or hide the private game desktop without interrupting the farm loop."""
        with self.lifecycle_lock:
            desktop = self.display_desktop
            if expected_desktop is not None and desktop is not expected_desktop:
                return None
            if desktop is None:
                if not self.private_desktop:
                    return '当前未使用私有桌面：游戏窗口直接显示在 Windows 桌面；勾选「使用私有桌面」后重新启动可隐藏'
                return '等待本插件的私有桌面战斗端，当前没有可切换的战斗窗口'
            try:
                visible = bool(getattr(desktop, 'visible', False))
                if target_visible == visible:
                    return None
                if visible:
                    desktop.hide()
                    message = '已隐藏游戏界面，游戏仍在后台桌面自动混房'
                else:
                    if self.private_desktop and self._private_battle.process is None:
                        return '当前私有桌面战斗端已退出'
                    desktop.show()
                    message = '已显示游戏界面；按 F7 返回原生桌面，游戏仍在后台桌面自动混房'
            except RuntimeError as exc:
                message = str(exc)
            if self.session.running:
                self.session.status = message
            return message

    def _poll_display_events(self):
        desktop = self.display_desktop
        if desktop is None:
            return
        if getattr(desktop, 'f12_requested', False) is True:
            desktop.f12_requested = False
            if self.on_stop_request is not None:
                self.on_stop_request()
            self.stop()
            self.session.status = '已在游戏界面按 F12 停止自动进房'

    def _startup_warning_interrupted(self):
        desktop = self.display_desktop
        return (self.stop_event.is_set() or self.closed.is_set() or self.paused
                or game_launch_interrupted() or (self.pause_source is not None and bool(self.pause_source()))
                or getattr(desktop, 'f12_requested', False) is True)

    def _notify(self, kind, result):
        if kind == 'late_settlement':
            self._cleanup_message(f'房间 {result["room_id"]} 补收战报，{result["message"]}')

    def _close_battle_session(self):
        if self.battle_exit.close() is False:
            raise RuntimeError('旧战斗会话分离尚未确认，请等待释放后再启动')

    def _make_bridge(self, session, *, after_restart=False):
        session.keep_join_on_idle = not self.current_lobby_only
        bridge = AdventureBridge(session, after_restart=after_restart)
        bridge.keep_visit_on_rpg_close = self._keep_private_visit_on_rpg_close
        bridge.defer_rpg_idle = lambda: self.bridge is bridge and self._private_rpg_handoff is not None
        if self.room_only and not self.current_lobby_only:
            bridge.recover_idle_rpg_close = self._begin_idle_rpg_recovery
        if self.room_only or self.workflow_owned:
            bridge.read_receipt_grace_seconds = _WORKFLOW_READ_RECEIPT_GRACE_SECONDS
        return bridge

    def _activate(self, candidate, *, fresh):
        with self.lifecycle_lock:
            if self.stop_event.is_set() or self.closed.is_set():
                raise InterruptedError('已停止')
            self._close_battle_session()
            self.bridge.close()
            self.session = candidate
            self.bridge = self._make_bridge(candidate, after_restart=fresh)
            self.entry = AdventureEntry(template_reference_width=1024)
            if self.recovery.desktop is not None:
                self.entry.capture_desktop = self.recovery.desktop.name
            self.entry_after_restart = False
            self.last_master = self.last_rooms = self.last_attach = -1000.0
            self.last_master_socket = self.last_rpg_socket = None
            self._join_recovery_since = None
            self._private_load_recovery_since = None
            self._private_shard_wait = None
            self._private_rpg_handoff = None
            self._idle_rpg_recovery = None
            self._rpg_channel_grace = None
            self._rpg_grace_probe_at = -1000.0
            self._postbattle_detach = None
            self._postbattle_resync_started_at = None
            self._postbattle_resync_until = None
            self._postbattle_expected_account = None
            self._postbattle_in_place = None
            self.last_page_probe = self.last_roster_probe = -1000.0
            self._last_stay_clock_probe = -float('inf')
            self._game_stay_sample = None
            self._last_wave_sample = None
            self.battle_waiting = False
            self.last_battle_probe = -1000.0
            self._startup_battles = None
            self._leftover_close = None
            self.channel_waiting_since = None
            self.disconnected_since = self.tick_error_since = self.startup_battle_since = None
            self.battle_disconnects = 0
            self.battle_tcp_identity, self.battle_tcp_seen = None, False
            self.network_popup_since = None
            self.loading_shell_since = None
            self.last_popup_probe = -1000.0

    def _battle_in_progress(self, lobby_pid):
        import psutil
        try:
            return self.battle_exit.find_battle(lobby_pid) is not None
        except psutil.NoSuchProcess:
            return False

    def _resume_note(self):
        if self.bridge.pid is not None and self._battle_in_progress(self.bridge.pid):
            return ('检测到游戏已在运行且正在战斗中，跳过启动和选服；等本局结束回到大厅后继续，F12 可停止')
        return '检测到游戏已在大厅运行，跳过启动与选服，从当前进度继续（不会重启游戏）'

    def _server_mismatch(self):
        server = self.recovery.server_id
        return server is not None and server != self.recovery.target_server_id

    def _begin_start(self, candidate):
        if (self.private_desktop and not self.room_only and not self.prefer_current_server
                and self.recovery.target_server_id != 1):
            raise RuntimeError('冒险战斗私有桌面仅支持 4399 双线一区，未启动大厅')
        pids = [process.pid for process in game_processes({'airlobbypreloader.exe'})]
        if len(pids) > 1:
            raise RuntimeError('检测到多个游戏大厅，无法确认目标；未关闭或启动游戏，请只保留一个')
        if self.current_lobby_only and not pids:
            if self._can_restart_workflow:
                self._restart_game('未找到已运行的游戏大厅，重新执行工作流中的选服和冒险入口步骤')
                return
            raise RuntimeError('请先登录游戏大厅，再启动次元裂隙自动跑图')
        if self.current_lobby_only and self._battle_in_progress(pids[0]):
            raise RuntimeError('请先结束当前战斗并返回大厅，再启动次元裂隙自动跑图')
        if (self.room_only or self.current_lobby_only) and pids:
            self.failure_stage = '接入当前游戏大厅'
            self.recovery.bind(pids[0])
            if not self.recovery.platform_supported:
                raise RuntimeError('未确认 4399 平台，未挂接')
            self._check_private_battle_server()
            with self.lifecycle_lock:
                if self.restart_requested is not candidate or self.stop_event.is_set():
                    raise InterruptedError('进房请求已取消')
                self.restart_requested = None
                self._activate(candidate, fresh=False)
                self._connect_lobby(pids[0])
                self.recovery.waiting_until = time.monotonic() + 180
            self.session.status = '正在同步当前冒险频道的账号与房间信息'
            return
        if pids:
            self.failure_stage = '接管已运行的游戏大厅'
            self.recovery.bind(pids[0])
            if not self.recovery.platform_supported:
                raise RuntimeError('未确认 4399 平台，未挂接；请使用所配置的 4399 客户端')
            self._check_private_battle_server()
            if self.prefer_current_server and self.recovery.server_id is not None:
                self.recovery.target_server_id = self.recovery.server_id
            if self._server_mismatch():
                now = time.monotonic()
                if not self.battle_waiting or now - self.last_battle_probe >= 2:
                    self.last_battle_probe = now
                    self.battle_waiting = self._battle_in_progress(pids[0])
                if self.battle_waiting:
                    # Switching servers would abandon a running battle and its rewards.
                    self.failure_stage = '等待当前战斗结束'
                    self.session.status = ('检测到当前正在战斗中，等本局结束回到游戏大厅后再切换到目标区服；F12 可停止')
                    return
                target = SERVERS[self.recovery.target_server_id]
                self._restart_game(f'当前游戏不在目标{target}，需要重新选择区服', candidate)
                return
            with self.lifecycle_lock:
                if self.restart_requested is not candidate or self.stop_event.is_set():
                    raise InterruptedError('启动请求已取消')
                self.restart_requested = None
                self._activate(candidate, fresh=False)
                self._connect_lobby(pids[0])
                self.recovery.waiting_until = time.monotonic() + 180
            self.session.status = self._resume_note()
            return
        self.failure_stage = '读取游戏安装目录'
        directory = self.login_cache.configured_directory()
        self.recovery.configure(directory, self.recovery.target_server_id)
        clients = self.recovery.starting_clients()
        main_clients = [p for p in clients if p.name().lower() != 'airalonechat.exe']
        if main_clients:
            self.failure_stage = '等待现有客户端进入游戏大厅'
            self.recovery.bind_starting_client(main_clients[0])
            with self.lifecycle_lock:
                if self.restart_requested is not candidate or self.stop_event.is_set():
                    raise InterruptedError('启动请求已取消')
                self.restart_requested = None
                self._activate(candidate, fresh=False)
                self.recovery.waiting_until = time.monotonic() + 180
            self.session.status = '检测到游戏客户端已在运行，等待进入游戏大厅后从当前进度继续（不会重启游戏）'
            return
        if self.room_only:
            self.restart_requested = None
            self._restart_game('未找到已运行的游戏大厅，重新执行工作流中的选服和冒险入口步骤')
            return
        if self.private_desktop and self.recovery.target_server_id != 1:
            raise RuntimeError('冒险战斗私有桌面仅支持 4399 双线一区，未启动大厅')
        with self.lifecycle_lock:
            if self.restart_requested is not candidate or self.stop_event.is_set():
                raise InterruptedError('启动请求已取消')
            self.restart_requested = None
            self.restarting = True
        try:
            self.failure_stage = '清理残留聊天组件、保护最新登录缓存并启动客户端'
            self._close_battle_session()
            launch_options = {'lobby_on_user_desktop': True} if self.private_desktop else {}
            self.recovery.launch(self.activity_stop, self.lifecycle_lock, before_launch=self.login_cache.prepare,
                                 **launch_options)
            self._activate(candidate, fresh=True)
            self.session.status = f'已启动客户端，自动选择{SERVERS[self.recovery.target_server_id]}；等待正常登录'
        finally:
            with self.lifecycle_lock:
                self.restarting = False

    def _attach_waiting_lobby(self, pid):
        import psutil
        expected = self.recovery.directory
        actual = Path(psutil.Process(pid).exe()).resolve().parent.parent
        if expected is None or actual != expected:
            raise RuntimeError('新大厅不属于本次启动的安装目录；未挂接，请只保留目标客户端后重新启动')
        self.recovery.bind(pid)
        if not self.recovery.platform_supported:
            raise RuntimeError('未确认 4399 平台，未挂接；请使用所配置的 4399 客户端')
        self._check_private_battle_server()
        launched = self.recovery.launched
        if self.prefer_current_server and launched is None and self.recovery.server_id is not None:
            self.recovery.target_server_id = self.recovery.server_id
        if launched is not None and (launched.poll() is not None or self.recovery.root.pid != launched.pid):
            raise RuntimeError('新大厅不属于本次启动的客户端进程；未挂接，请检查客户端实例后重新启动')
        if launched is not None and self._server_mismatch():
            raise RuntimeError('新大厅的平台或区服与所选目标不一致或尚未确认；未挂接，请检查选服结果后重新启动')
        if self.recovery.desktop is not None and not self.recovery.in_background(pid):
            raise RuntimeError('新大厅未运行在本次独立后台桌面，已停止挂接；后台桌面兼容性尚未确认')
        self._connect_lobby(pid)
        self.last_master_socket = self.last_rpg_socket = None
        self.session.status = self._resume_note()
        if launched is None and self._server_mismatch():
            self.session.status = (f'当前游戏在{SERVERS[self.recovery.server_id]}，与设置的'
                                   f'{SERVERS[self.recovery.target_server_id]}不同；按当前区服继续挂机，不会重启')

    @property
    def _can_restart_workflow(self):
        return self.room_only or self.workflow_owned

    def _connect_lobby(self, pid):
        self.bridge.connect(pid)
        self._lobby_attachment_confirmed = True
        if self.room_only and self.session.run_state is not None:
            self.session.run_state.pop('lobby_attach_replayed', None)

    def _restart_game(self, reason, candidate=None, *, private_workflow_replay=False):
        if (self._private_battle is not None and self._private_battle.attempt is not None
                and not (private_workflow_replay and self.room_only)):
            self._stop_private_battle(f'{reason}；本局私有战斗尚未清理，未重启大厅')
            return
        if self._can_restart_workflow:
            if not self.stop_event.is_set() and not self.closed.is_set():
                self.workflow_restart_reason = reason
                self.session.status = reason + '；清空当前步骤，从工作流第一行重新执行'
                self.battle_exit.cancel()
            return
        if self.prefer_current_server and self.recovery.launched is None:
            if self.recovery.server_id is None:
                self._stop_private_battle('无法确认当前大厅区服，已停止自动进房，未重启客户端')
                return
            self.recovery.target_server_id = self.recovery.server_id
        if self.private_desktop and self.recovery.target_server_id != 1:
            self._stop_private_battle('冒险战斗私有桌面仅支持 4399 双线一区，未重启大厅')
            return
        with self.lifecycle_lock:
            if self.stop_event.is_set() or self.closed.is_set():
                raise InterruptedError('已停止')
            if self.restarting:
                raise RuntimeError('正在重启游戏，不会重复执行')
            if candidate is not None:
                if self.restart_requested is not candidate:
                    raise InterruptedError('重启请求已取消或被替换')
                self.restart_requested = None
            elif self.restart_requested is not None:
                raise InterruptedError('已有手动重启请求，稍后执行')
            self.restarting = True
        try:
            if candidate is None:
                candidate = RoomSession(self.session.policy, run_state=self.session.run_state,
                                        chapter_minutes=self.session.chapter_minutes)
                candidate.start(self.session.chapters, stay_minutes=self.session.stay_seconds / 60,
                                min_peer_level=self.session.min_peer_level,
                                peer_level_enabled=self.session.peer_level_enabled,
                                peer_vip_enabled=self.session.peer_vip_enabled,
                                min_peer_vip=self.session.min_peer_vip,
                                difficulty_ids=self.session.difficulty_ids)
                candidate.power_baseline = self.session.power_baseline
                candidate.skipped_rooms = self.session.skipped_rooms
            candidate.notify = self._notify
            processes = self.recovery.process_summary()
            self.session.status = reason + f'，正在关闭并重新启动本次游戏（{processes}）'
            self.failure_stage = f'重启客户端（预检、退出、缓存保护、选服启动）；{processes}'
            if self.on_message is not None:
                try:
                    self.on_message(f'冒险重启预检：{reason}；{processes}')
                except Exception:
                    pass  # Logging must not change the restart decision.
            self.login_cache.preflight(self.recovery.directory)
            self._close_battle_session()
            self._close_private_battle()
            launch_options = {'lobby_on_user_desktop': True} if self.private_desktop else {}
            self.recovery.restart(self.activity_stop, self.lifecycle_lock, before_launch=self.login_cache.prepare,
                                  **launch_options)
            with self.lifecycle_lock:
                if self.stop_event.is_set() or self.closed.is_set():
                    candidate.stop()
                    self.recovery.waiting_until = None
                    raise InterruptedError('已停止，不会恢复自动进房')
                self._activate(candidate, fresh=True)
            self.entry_after_restart = True
            server = self.recovery.target_server_id
            server_name = SERVERS.get(server, f'区服 {server}')
            self.session.status = f'已启动{server_name}自动选服，等待正常登录和冒险连接恢复；F12 可取消'
        finally:
            with self.lifecycle_lock:
                self.restarting = False

    def _unconfirmed_request(self):
        with self.session.lock:
            pending = self.session.pending
            uncertain = self.session.phase == 'uncertain'
            operation = pending[0] if pending else None
            expired_join = uncertain and operation in JOIN_REQUESTS
            if self._can_restart_workflow:
                if self.stop_event.is_set() or self.session.running or self.bridge.battle_engine == 0:
                    return
                if expired_join:
                    reason = '服务器未确认冒险进房请求'
                elif uncertain and operation == 'leaveRpgTeam':
                    reason = '服务器未确认冒险退队请求'
                elif uncertain:
                    reason = '服务器未确认上一步操作，客户端可能卡在返回大厅的加载画面'
                else:
                    reason = self.session.status
                self._restart_game(reason)
                return
            if expired_join:
                self.stop_event.set()
        if expired_join:
            self.battle_exit.cancel()
            return
        # Standalone mode recovers its bound client; workflow mode yields above.
        stuck_return = (self.session.pending
                        and self.session.pending[0] in ('return_to_lobby', 'leaveRpgTeam'))
        if stuck_return and self.recovery.root is not None and not self.stop_event.is_set() and self.auto_restart:
            self._restart_game('服务器未确认上一步操作，客户端可能卡在返回大厅的加载画面')
            return
        self.stop_event.set()
        self.battle_exit.cancel()

    def _startup_wait_stage(self):
        return ('等待游戏大厅启动' if self.bridge.session is None else
                '等待正常登录' if self.bridge.after_restart and not self.bridge.natural_login_seen else
                '识别账号连接' if self.bridge.master_socket is None else
                '读取角色和战队资料' if self.session.player is None or self.session.guild is None else
                '进入冒险频道' if self.bridge.rpg_socket is None else
                '确认冒险登录和房间列表')

    def _observe_page(self, now):
        if self.recovery.lobby is not None and self.bridge.pid is not None and now - self.last_page_probe >= 1:
            self.last_page_probe = now
            preparing = self.session.pending and self.session.pending[0].startswith(('join', 'create', 'change'))
            battle_exists = self.battle_exit.find_battle(self.bridge.pid) is not None
            self.recovery.observe(phase='joining' if preparing else self.session.phase,
                                  battle_exists=battle_exists,
                                  battle_loaded=self.session.battle_loaded,
                                  master=self.bridge.master_socket is not None,
                                  rpg=self.bridge.rpg_socket is not None, now=now)
            if battle_exists and self.session.phase == 'idle' and self.recovery.waiting_until is not None:
                self.recovery.waiting_until = now + 180
        if (self.recovery.waiting_until is not None and now >= self.recovery.waiting_until
                and self._rpg_channel_grace is None):
            with self.bridge.lock:
                if self._idle_rpg_recovery is not None:
                    return True
                stage = self._startup_wait_stage()
                if self._can_restart_workflow and not self.stop_event.is_set():
                    # 由工作流线程接管重跑，重新执行关闭游戏、选服和进入冒险等前置步骤。
                    self.recovery.waiting_until = None
                    self.workflow_restart_reason = f'{stage}：180 秒内未收到所需确认'
                    self.session.status = self.workflow_restart_reason + '，等待重新执行工作流'
                    return True
            raise RuntimeError(f'{stage}：180 秒内未收到所需确认，原因未知；已停止自动进房。'
                               '请检查客户端提示和连接；若要求登录或验证码，请正常完成后再启动，缓存不能绕过服务端失效')

    def _recover_missing_adventure_channel(self, now):
        """Give a stalled adventure connection back to the workflow's first row."""
        if not self._can_restart_workflow:
            return False
        with self.bridge.lock:
            if self._idle_rpg_recovery is not None:
                return True
            if self.channel_waiting_since is None:
                self.channel_waiting_since = now
            remaining = self.stall_seconds - (now - self.channel_waiting_since)
            if remaining > 0:
                self.session.status = (f'正在同步冒险频道连接及房间列表；{int(remaining + .999)} 秒后仍无响应'
                                       '将从工作流第一行重新执行')
                return True
            self.channel_waiting_since = None
            self._restart_game(f'冒险频道 {self.stall_seconds} 秒未连接，游戏可能停在“正在加载资源”')
        return True

    def _recover_stalled_workflow_client(self, now):
        """Bound loading waits before requesting a fresh workflow run."""
        if not self._can_restart_workflow:
            return False
        if now - self.recovery.page_since < self.stall_seconds:
            self.session.status = (f'检测到客户端加载/未响应，等待恢复；{self.stall_seconds} 秒后'
                                   '仍无进展将从工作流第一行重新执行')
            return True
        self.channel_waiting_since = None
        self._restart_game('客户端持续停在加载或未响应状态')
        return True

    def _owns_private_return(self, launch, attempt):
        session = self.session
        return (attempt is not None and self._private_battle is launch and launch.attempt is attempt
                and session.joined_room is session.target is attempt.target
                and launch.same_connection(self.bridge, session, returning=True))

    def _battle_return_options(self):
        if self.private_desktop:
            launch = self._private_battle
            attempt = launch.attempt if launch is not None else None
            if self._owns_private_return(launch, attempt):
                process = launch.process
                if (process is not None and initialized_battle_launch(process, attempt.room)
                        and self._owns_private_return(launch, attempt) and launch.process == process):
                    return {'expected_process': process}
            raise BattleProcessPending('本局私有 Unity 房间归属未确认，未退出战斗')
        return {}

    def _restore_leave_guard(self):
        """Optionally revalidate backend ownership just before posting team leave."""
        launch, bridge, session = self._private_battle, self.bridge, self.session
        attempt = launch.attempt if launch is not None else None
        if attempt is not None:
            def check():
                return (self._private_battle is launch and launch.attempt is attempt
                        and self.session is session and self.bridge is bridge
                        and launch.same_connection(bridge, session, returning=True)
                        and (session.join_timeout_leave is attempt.target
                             and self._uncaptured_private_launch(launch, bridge, session)
                             or launch.find_battle(bridge.pid) is None)
                        and self._private_battle is launch and launch.attempt is attempt
                        and self.session is session and self.bridge is bridge
                        and launch.same_connection(bridge, session, returning=True))
            return check
        return None

    def _uncaptured_private_launch(self, launch, bridge, session):
        if launch.bound_process is not None or not launch.same_connection(bridge, session, returning=True):
            return False
        native = launch.background.status()
        if native['state'] != 'armed' or native.get('captured') is not False:
            return False
        launch._reject_foreign_unity(None)
        if (AdventureBattleExit.find_battle(bridge.pid) is not None
                or not launch.same_connection(bridge, session, returning=True)):
            return False
        native = launch.background.status()
        return native['state'] == 'armed' and native.get('captured') is False

    def _send(self, role, name, params):
        # Only the return and team leave may pass a pause, and both honor F12.
        leaving_team = (role, name) == ('rpg', 'leaveRpgTeam')
        cleanup = leaving_team or (role, name) == ('battle', 'return_to_lobby')
        stopped = self.stop_event if cleanup else self.activity_stop
        session = self.session
        leave_pending = session.pending if leaving_team else None
        dispatch_started = False
        try:
            if stopped.is_set() or self.closed.is_set() or not session.running:
                raise SendContextChanged('已停止，请求尚未发送')
            if role == 'battle':
                if name != 'return_to_lobby' or params:
                    raise ValueError('不支持的战斗端操作')
                if self.battle_exit.request(self.bridge.pid, stopped, **self._battle_return_options()) is None:
                    session.status = '等待战斗端就绪后正常返回大厅；不会提前进入下一房'
                return
            if name in JOIN_REQUESTS and self.bridge.pid is not None:
                if self.battle_exit.find_battle(self.bridge.pid) is not None:
                    raise SendContextChanged('当前大厅已有战斗端，本次进房请求尚未发送')
            if leaving_team:
                before_post = self._restore_leave_guard()
            else:
                before_post = self._join_guard(session, name, params) if role == 'rpg' and name in JOIN_REQUESTS else None
            dispatch_started = True
            if before_post is None:
                self.bridge.send(role, name, params, stopped)
            elif self.bridge.send(role, name, params, stopped, before_post=before_post) is False:
                if leaving_team:
                    with session.lock:
                        if self.session is session and session.pending is leave_pending and session.phase == 'leaving_team':
                            session.pending = None
                            session.status = '等待战斗端及冒险连接状态确认后退队'
                return
        except Exception as exc:
            if role == 'rpg' and (not dispatch_started or isinstance(exc, SendContextChanged)):
                with session.lock:
                    if self.session is session and session.pending and session.pending[0] == name:
                        session.pending = None  # A definite non-send cannot have a server acknowledgment.
                        if name in JOIN_REQUESTS and session.phase == 'joining':
                            session.phase = 'idle'
            if isinstance(exc, _PrivateLauncherArmFailure):
                if not exc.unarmed:
                    raise  # A refused new arm cannot attest an older fence is safe to reset.
                try:
                    self._close_private_battle()
                except Exception:
                    reason = f'{exc}；未确认旧启动保护已释放'
                    self._record_private_arm_failure(reason)
                    raise SendContextChanged(reason) from None
                raise _PrivateLauncherPreparationPending(f'{exc}；旧启动保护已释放，等待重新准备') from None
            if role == 'rpg' and name in JOIN_REQUESTS and isinstance(exc, SendContextChanged):
                self._reset_unsent_private_battle(session)
            raise
        if role != 'rpg' or name == 'leaveRpgTeam':
            return
        # The worker is the sole sender. A callback can clear this pending
        # operation during dispatch, and pause can extend its existing deadline.
        with self.pause_lock, session.lock:
            pending = session.pending
            if (self.session is session and session.running and not self.stop_event.is_set()
                    and pending is not None and pending[0] == name):
                sent_at = self.pause_started if self.pause_started is not None else session.clock()
                session.pending = (name, max(pending[1], sent_at + ROOM_ACK_SECONDS))

    def _join_guard(self, session, name, params):
        with session.lock:
            target = session.target
        return lambda: self._join_still_allowed(session, target, name, params)

    def _join_still_allowed(self, session, target, name, params):
        with session.lock:
            if (self.session is not session or target is None or session.target is not target
                    or session.pending is None or session.pending[0] != name
                    or params != [target['roomId'], '']):
                return False
            if not session.running or session.phase != 'joining':
                # A server event can advance the lobby before this join reaches the wire.
                session.pending = session.target = None
                return False
            room_id = target['roomId']
            mode = target['rpgGameDifficultyId'], target['multipleId']
            room = session.rooms.get(room_id)
            team = session.team
            if (session.rooms_ready and not session.join_sync_pending and session.guild is not None
                    and room is not None and room.get('roomId') == room_id
                    and (room.get('rpgGameDifficultyId'), room.get('multipleId')) == mode
                    and session.team_known and team is not None
                    and (team.get('rpgGameDifficultyId'), team.get('multipleId')) == mode
                    and (session.difficulty_ids is None or mode[0] in session.difficulty_ids)
                    and room_id not in session.rejected and session.room_key(target) not in session.skipped_rooms):
                limited = any(room.get(key) for key in ('bonus', 'rpgLevel', 'isTeamMember', 'isFriend', 'isBlackList'))
                method = 'joinRpgRestrictionRoom' if limited else 'joinRpgRoom'
                if name == method and session.policy.candidates([room], session.chapters, session.player, session.guild):
                    self._before_join_post(target)
                    return True
            session.pending = session.target = None
            session.phase = 'idle'
            session.status = '进房前条件已变化，正在重新匹配房间'
            return False

    def _before_join_post(self, target):
        """Allow subclasses to record the validated attempt before posting it."""
        if self.private_desktop:
            launch = self._private_battle
            reason = '未确认本局私有 Unity 启动保护，未发送进房请求'
            detail = ''
            try:
                if launch is not None and launch.arm(self.bridge, self.session, target):
                    return
            except (OSError, RuntimeError) as exc:
                detail = f'（{type(exc).__name__}）'
            if launch is not None and launch.attempt is None:
                raise _PrivateLauncherArmFailure(f'{reason}；本局启动保护未激活{detail}', unarmed=True)
            reason += f'；启动保护状态未确认{detail}'
            self._record_private_arm_failure(reason)
            raise _PrivateLauncherArmFailure(reason, unarmed=False)

    def _record_private_arm_failure(self, reason):
        self.workflow_terminal_failure = self.session.status = reason
        self.stop_event.set()
        self._cleanup_message(reason)

    def _note_tick_error(self, exc, generation=None):
        """Allow transient polling errors, but stop on a persistent or local runtime fault."""
        with self.pause_lock:
            paused = self.paused
            now = self.pause_started if paused else time.monotonic()
        name = type(exc).__name__
        detail_text = str(exc)
        missing_agent = (type(exc).__module__ == 'frida' and name == 'InvalidArgumentError'
                         and detail_text.startswith('unable to find DLL at ')
                         and detail_text.rstrip("\"'").lower().endswith(('\\frida-agent.dll', '/frida-agent.dll')))
        if self.tick_error_since is None:
            self.tick_error_since = now
        expired = not paused and now - self.tick_error_since >= self.stall_seconds
        terminal = missing_agent or expired
        if terminal:
            with self.lifecycle_lock, self.session.lock:
                if generation is not None and generation != self.generation:
                    return False
                if self._can_restart_workflow and isinstance(exc, BattleProcessPending):
                    reason = f'{self.failure_stage}持续异常：{detail_text}'
                    if self.room_only and self._private_battle is not None:
                        self._restart_game(reason, private_workflow_replay=True)
                    else:
                        self._restart_game(reason)
                    return False
                if missing_agent:
                    self.workflow_terminal_failure = ('Frida 无法读取 frida-agent.dll，已停止自动进房。'
                                                      '请重新启动 MacroFlow 后再运行。')
                else:
                    self.workflow_terminal_failure = (f'{self.failure_stage}持续异常：{name}：{detail_text}。'
                                                      '已停止自动进房。')
                self.stop_event.set()
                self.restart_requested = None
                self.restore_pending = False
                self.session.stop()
                self.battle_exit.cancel()
                self.session.status = self.workflow_terminal_failure
        else:
            self.session.status = (f'{name}：{detail_text}；已记录并继续等待客户端状态变化'
                                   f'（失败步骤：{self.failure_stage}）')
        frames = traceback.extract_tb(exc.__traceback__)
        location = f'{Path(frames[-1].filename).name}:{frames[-1].lineno}' if frames else ''
        if (name, location) == self.last_tick_error:
            return terminal
        self.last_tick_error = (name, location)
        detail = {'stage': self.failure_stage, 'exception': name, 'location': location,
                  'traceback': ''.join(traceback.format_exception(exc))[-4000:]}
        try:
            target = tick_error_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(detail, ensure_ascii=False), 'utf-8')
        except OSError:
            pass  # Diagnostics must never interrupt the retry loop.
        return terminal

    def _keep_game_minimized(self, now):
        """执行期间把游戏窗口收进任务栏，用户前台照常干活。"""
        if self.private_desktop or self.recovery.desktop is not None:
            return  # Private windows must keep rendering for background entry capture.
        battle_page = self.recovery.page in ('joining', 'battle_loading', 'battle')
        transition = self.session.phase in ('restoring_team', 'joining', 'occupied', 'exiting', 'leaving_team')
        workflow_ready = self.room_only and (transition or battle_page or self.bridge.rpg_socket is not None)
        if not self.hide_after_battle or not (battle_page or workflow_ready):
            return
        if self.recovery.directory is None:
            return
        if (not self.room_only or self.entry_after_restart) and not self.entry.ready \
                and self.recovery.page not in ('battle_loading', 'battle'):
            return  # 冒险入口还要在可见窗口上识别、点击
        interval = .25 if workflow_ready or self.recovery.page in ('joining', 'battle_loading') else 2
        if now - self.last_minimize < interval:
            return
        self.last_minimize = now
        minimize_game_windows(self.recovery.root, self.recovery.directory)

    def _battle_recovery_desktop(self):
        if self._private_battle is not None:
            return self._private_battle.background.desktop
        return self.recovery.desktop

    def _recover_stuck_battle_return(self, lobby_pid, now):
        if self.private_desktop:
            waiting = '本局私有 Unity 正常退出未获确认，继续等待本局战斗收尾'
            launch = self._private_battle
            attempt = launch.attempt if launch is not None else None
            if not self._owns_private_return(launch, attempt):
                return waiting
            process = launch.process
            closing = self.battle_exit.close_process
            deadline = self.battle_exit.close_deadline
            if process is None or (closing is not None and closing != process):
                return waiting
            if (closing is not None and deadline is not None and now < deadline) or now - self.last_exit_probe < 1:
                return None
            self.last_exit_probe = now
            failed = failed_battle_launch(process, attempt.room)
            if not self._owns_private_return(launch, attempt) or launch.process != process:
                return waiting
            if not failed:
                if closing is not None:
                    self.battle_exit.close_deadline = None  # Revoke force-close after failure evidence is lost.
                if self.battle_exit.return_requested:
                    return waiting
                try:
                    self._send('battle', 'return_to_lobby', [])
                except BattleProcessPending:
                    return waiting
                return None
            return self.battle_exit.recover_stuck_return(lobby_pid, self.stop_event, now,
                                                          self._battle_recovery_desktop(), expected_process=process)
        return self.battle_exit.recover_stuck_return(lobby_pid, self.stop_event, now,
                                                      self._battle_recovery_desktop(), **self._battle_return_options())

    def _private_battle_exited(self):
        launch = self._private_battle
        attempt = launch.attempt if launch is not None else None
        if not self._owns_private_return(launch, attempt):
            return False
        process = launch.bound_process
        return (process is not None and not process.is_running() and launch.background.status()['state'] == 'exited'
                and self._owns_private_return(launch, attempt) and launch.bound_process is process)

    def _finish_confirmed_battle_exit(self):
        if self.battle_exit.close() is False and self.private_desktop:
            self.session.status = '本局 Unity 已退出，等待旧战斗会话分离'
            return
        self.session.confirm_exit_process()
        if self.private_desktop:
            self._retire_private_battle()

    def _advance_exit(self, now):
        """退出战斗的导航不放进门禁：暂停时也要走完，否则恢复后卡在返回大厅页面。"""
        session = self.session
        pending = session.pending
        if (not self.private_desktop or not self.room_only or self.paused
                or session.phase != 'exiting' or pending is None or pending[0] != 'return_to_lobby'
                or now < pending[1] + self.stall_seconds):
            self._poll_exit(now)
            return

        bridge = self.bridge
        lobby_pid, native = bridge.pid, bridge.session
        launch = self._private_battle
        attempt = launch.attempt if launch is not None else None
        generation, pause_generation = self.generation, self.pause_generation
        self._poll_exit(now)
        self._sync_pause()
        with self.lifecycle_lock, self.pause_lock, session.lock:
            if (self.session is not session or self.bridge is not bridge or lobby_pid is None
                    or bridge.pid != lobby_pid or native is None or bridge.session is not native
                    or self._private_battle is not launch or (launch is not None and launch.attempt is not attempt)
                    or self.generation != generation or self.pause_generation != pause_generation
                    or self.paused or self.stop_event.is_set() or self.closed.is_set()
                    or self.restart_requested is not None or self.workflow_restart_reason is not None
                    or self._private_rpg_handoff is not None or not session.running
                    or session.phase != 'exiting' or session.pending is not pending
                    or now < pending[1] + self.stall_seconds):
                return
            close_deadline = self.battle_exit.close_deadline
            if close_deadline is not None and now < close_deadline:
                return  # Give an already requested close its normal grace period.
            self._restart_game('本局私有 Unity 退出超时，仍未确认已返回大厅', private_workflow_replay=True)

    def _poll_exit(self, now):
        import psutil

        lobby_pid = self.bridge.pid
        if lobby_pid is None:
            return
        native_failed = False
        closing = self.battle_exit.close_process
        try:
            ended = self._observed_battle_ended()
        except RuntimeError:
            ended, native_failed = False, True
        if self.private_desktop:
            if self._private_battle_exited():
                ended = True
            elif ended:
                self.session.status = '本局 Unity 战斗进程已退出，等待后台启动链收尾'
                return
        if ended:
            self._finish_confirmed_battle_exit()
            return
        try:
            battle_pid = self.battle_exit.find_battle(lobby_pid)
        except (BattleProcessPending, psutil.AccessDenied) as exc:
            self.session.status = str(exc)
            pending = self.session.pending
            if self.private_desktop and not self.paused and pending is not None and now >= pending[1]:
                status = self._recover_stuck_battle_return(lobby_pid, now)
                if status:
                    self.session.status = status
            return
        except psutil.NoSuchProcess:
            return  # The process list changed during the ownership check.
        if closing is None and self._battle_absence_confirmed(battle_pid):
            self._finish_confirmed_battle_exit()
            return
        pending = self.session.pending
        if not self.paused and (native_failed or (pending is not None and now >= pending[1])):
            status = self._recover_stuck_battle_return(lobby_pid, now)
            if status:
                self.session.status = status
            return
        if battle_pid is not None and self.battle_exit.process is None and closing is None:
            # Wait for Mono to load before arming the one-shot return hook.
            if now - self.last_exit_probe >= 1:
                self.last_exit_probe = now
                self._send('battle', 'return_to_lobby', [])

    def _battle_ready_to_return(self, session, battle_pid=None):
        return session.ended

    def _finish_battle_return(self, now):
        """Finish the current battle, even while paused."""
        session = self.session
        with session.lock:
            occupied = session.phase == 'occupied' and session.pending is None
            returning = session.phase == 'idle' and session.battle_return_pending
            observed_process = occupied and (session.battle_loaded or session.battle_process_seen)
            check_battle = returning or (occupied and (self._battle_ready_to_return(session) or session.join_ack_missing))
            phase = session.phase
        process = self.battle_exit.process
        if observed_process and (process is None or not process.is_running()):
            check_battle = True
        bridge = self.bridge
        lobby_pid = bridge.pid
        lobby_session = bridge.session
        if lobby_pid is not None and check_battle:
            battle_pid = self.battle_exit.find_battle(lobby_pid)
            request = None
            with self.pause_lock, session.lock:
                if (self.session is not session or self.bridge is not bridge or bridge.pid != lobby_pid
                        or bridge.session is not lobby_session or session.phase != phase):
                    return True  # A callback advanced the return while checking the process.
                absent = self._battle_absence_confirmed(battle_pid)
                if (battle_pid is not None and session.pending is None and not session.join_ack_missing
                        and (returning or self._battle_ready_to_return(session, battle_pid))):
                    self.last_exit_probe = now
                    request_time = self.pause_started if self.pause_started is not None else now
                    reason = ('本局已结算，返回冒险大厅' if returning or session.ended
                              else '已确认本局胜利和返厅，正在正常关闭战斗端')
                    request = session._begin_exit(request_time, reason)
                elif absent:
                    session.confirm_battle_process_end()
            if request is not None:
                self._send(*request)
                return True
            if absent:
                self.battle_exit.close()
                self.battle_disconnects = 0
                self.battle_tcp_identity, self.battle_tcp_seen = None, False
                # 战斗端刚退出：下一拍就去要最新房间列表，不等 15 秒轮询。
                self.last_rooms = -1000.0
        if session.phase == 'exiting':
            if (not self.paused and self.bridge.connection_lost is True
                    and self._rpg_channel_grace is None):
                self._recover_network('大厅或冒险连接已断开')
                return True
            if not self.paused and self.recovery.lobby is not None and not self.recovery.lobby.is_running():
                self._recover_network('本次游戏大厅进程已关闭')
                return True
            self._advance_exit(now)
            if session.phase == 'exiting' or not session.running:
                return True
        with self.pause_lock, session.lock:
            if (session.phase != 'leaving_team' or self.bridge.session is None
                    or self.bridge.rpg_socket is None or self.bridge.connection_lost is True
                    or (self.bridge.after_restart and not self.bridge.natural_login_seen)
                    or (self.paused and session.pending is not None)):
                return False
            request_time = self.pause_started if self.pause_started is not None else now
            request = session.next_request(request_time)
        if request is not None:
            self._send(*request)
            return True
        if not session.running:
            self._unconfirmed_request()
            return True
        return False

    def _battle_disconnected(self, now):
        import psutil
        process = self.battle_exit.process
        if process is None or not process.is_running():
            self.battle_disconnects = 0
            self.battle_tcp_identity, self.battle_tcp_seen = None, False
            return False
        try:
            identity = (process.pid, process.create_time())
        except psutil.Error:
            self.battle_disconnects = 0
            self.battle_tcp_identity, self.battle_tcp_seen = None, False
            return False
        if identity != self.battle_tcp_identity:
            self.battle_tcp_identity, self.battle_tcp_seen = identity, False
            self.battle_disconnects = 0
            self.last_network_probe = -1000.0
        if now - self.last_network_probe < 2:
            return False
        self.last_network_probe = now
        connected = self.battle_exit.connected()
        if connected is True:
            self.battle_tcp_seen = True
        self.battle_disconnects = (self.battle_disconnects + 1
                                  if connected is False and self.battle_tcp_seen else 0)
        if self.battle_disconnects < 3:
            return False
        # A settlement or process exit can arrive during the final TCP sample.
        # The battle return path handles both without restarting the workflow.
        alive = process.is_running()
        with self.session.lock:
            settled = self.session.battle_return_pending or (
                self.session.phase == 'occupied' and self.session.ended)
        if not alive or settled:
            self.battle_disconnects = 0
            return False
        if self._can_restart_workflow or self.auto_restart:
            self._restart_game('战斗端已建立的 TCP 连接连续三次消失')
        else:
            self.session.stop()
            self.session.status = '战斗端连接已断开，已停止等待本局结算'
        return True

    def _network_failure(self, now):
        if self.paused or self.stop_event.is_set() or self.closed.is_set():
            self.network_popup_since = None
            self.loading_shell_since = None
            return True
        watch = active_network_watch.get() if self._can_restart_workflow else None
        if (watch is not None and self.network_popup_since is not None
                and self._network_popup_ticket is not None
                and watch.lobby_popup_pending(self._network_popup_ticket)):
            return True
        if self.recovery.lobby is not None and not self.recovery.lobby.is_running():
            self._recover_network('本次游戏大厅进程已关闭')
            return True
        if self.bridge.connection_lost is True and self._idle_rpg_recovery is None:
            if self._rpg_channel_grace is not None:
                return False  # 保留状态继续观察战斗/返厅，不把频道短暂切换当成致命断线
            self._recover_network('大厅或冒险连接已断开')
            return True
        returned_at = self.session.battle_returned_at
        check_loading = (self.session.phase == 'idle' and not self.session.battle_return_pending
                         and not self.session.reusing_battle_team
                         and returned_at is not None
                         and (self.loading_shell_since is not None or now <= returned_at + self.stall_seconds))
        if not check_loading:
            self.loading_shell_since = None
        due = (self.network_popup_since is not None and now - self.network_popup_since >= NETWORK_ERROR_SECONDS
               or self.loading_shell_since is not None and now - self.loading_shell_since >= self.stall_seconds)
        first_return_frame = check_loading and self.last_popup_probe < returned_at
        if now - self.last_popup_probe < .5 and not due and not first_return_frame:
            return self.network_popup_since is not None or self.loading_shell_since is not None
        self.last_popup_probe = now
        pause_generation = self.pause_generation
        popup_ticket = watch.lobby_popup_ticket(self.recovery) if watch is not None else None
        frame = None
        loading = None
        try:
            frame = self.network_entry._capture(self.recovery, self.stop_event)
            visible = frame is not None and network_popup_visible(frame[0])
            if check_loading and frame is not None and not visible:
                loading = loading_shell_visible(frame[0])
        except Exception:
            self.network_popup_since = None
            if self.recovery.lobby is None or self.recovery.lobby.is_running():
                raise
            visible = False  # The bound lobby closed while its surface was read.
        self._sync_pause()
        with self.pause_lock:
            if (self.pause_generation != pause_generation or self.paused
                    or self.stop_event.is_set() or self.closed.is_set()):
                self.network_popup_since = None
                self.loading_shell_since = None
                return True
            if self.recovery.lobby is not None and not self.recovery.lobby.is_running():
                self._recover_network('本次游戏大厅进程已关闭')
                return True
            if popup_ticket != self._network_popup_ticket:
                self._network_popup_ticket = popup_ticket
                self.network_popup_since = None
            if not visible:
                self.network_popup_since = None
                if (not check_loading or self.session.phase != 'idle' or self.session.battle_return_pending
                        or self.session.battle_returned_at != returned_at or not loading):
                    self.loading_shell_since = None
                elif loading and self.loading_shell_since is None:
                    self.loading_shell_since = time.monotonic()
                if self.loading_shell_since is None:
                    return False
                if now - self.loading_shell_since >= self.stall_seconds:
                    self._recover_network(f'战斗结束后大厅加载画面 {self.stall_seconds} 秒未恢复')
                else:
                    self.session.status = '战斗结束后大厅仍在加载，等待恢复后继续找房'
                return True
            if watch is not None and popup_ticket is None:
                self.network_popup_since = now
                self.loading_shell_since = None
                self.session.status = '检测到网络连接不稳定提示，等待确认当前游戏会话'
                return True
            if self.network_popup_since is None:
                # Slow capture/OCR before this first positive sample is not
                # evidence that the popup has already persisted.
                self.network_popup_since = time.monotonic()
            if now - self.network_popup_since < NETWORK_ERROR_SECONDS:
                self.session.status = '检测到网络连接不稳定提示，连续确认 3 秒后重新执行工作流'
                return True
            if popup_ticket is None:
                self._recover_network('网络连接不稳定弹窗持续 3 秒')
            else:
                self.network_popup_since = now
                self.loading_shell_since = None
                watch.observe_lobby_popup(popup_ticket)
            return True

    def _recover_network(self, reason):
        self.network_popup_since = None
        self.loading_shell_since = None
        launch, lobby = self._private_battle, self.recovery.lobby
        handoff = self._private_rpg_handoff
        if (reason == '大厅或冒险连接已断开' and handoff is not None and launch is not None
                and self._same_private_rpg_lobby(launch, handoff.attempt, self.bridge, self.session)):
            return  # A regular tick can still be in flight when the RPG socket closes.
        if (self.room_only and launch is not None and launch.attempt is not None
                and (self.bridge.connection_lost is True or lobby is not None and not lobby.is_running())):
            self._restart_game(reason, private_workflow_replay=True)
        elif self._can_restart_workflow or self.auto_restart:
            self._restart_game(reason)
        else:
            self.session.stop()
            self.session.status = reason + '，已停止自动进房'
            self.stop_event.set()
            self.battle_exit.cancel()

    def _begin_idle_rpg_recovery(self, bridge, reason):
        # Runs under the bridge lock, before the old socket is removed. Native
        # process checks and I/O belong to the Adventure worker, not this callback.
        session, lobby, launch = self.session, self.recovery.lobby, self._private_battle
        if (not self.room_only or self.current_lobby_only or bridge is not self.bridge
                or bridge.receiver is not session or bridge.session is None
                or bridge.script is None or bridge.process_identity is None or lobby is None
                or bridge.pid != lobby.pid or self.stop_event.is_set() or self.closed.is_set()
                or self.restart_requested is not None or self.workflow_restart_reason is not None
                or self._postbattle_detach is not None or self._postbattle_resync_until is not None
                or launch is not None and launch.attempt is not None
                or self.battle_exit.process is not None or self.battle_exit.close_process is not None
                or self.recovery.page in ('joining', 'battle', 'battle_loading', 'returning')):
            return False
        master, channel = bridge._send_target(bridge.master_socket), bridge._send_target(bridge.rpg_socket)
        if master[2] is None or channel[2] is None:
            return False
        with session.lock:
            if (not session.running or session.phase != 'idle' or session.pending is not None
                    or session.entered_at is not None or session.joined_room is not None
                    or session.battle_return_pending or session.battle_returned_at is not None
                    or session.quota_wait_started is not None or session.join_ack_missing):
                return False
            recovery = self._idle_rpg_recovery
            if recovery is None:
                account = session._known_account()
                if account[0] is None and account[2] is None:
                    return False
                now = self.pause_started if self.pause_started is not None else time.monotonic()
                self._idle_rpg_recovery = _IdleRpgRecovery(
                    bridge, lobby, bridge.session, master, channel, bridge.rpg_generation,
                    account, self.stall_seconds, now + self.stall_seconds,
                )
            elif (recovery.bridge is not bridge or recovery.lobby is not lobby
                  or recovery.native is not bridge.session or recovery.master != master):
                return False
            session.invalidate(reason, preserve_account=True)
            session.join_sync_pending = True  # A room delta alone cannot replace the old snapshot.
            session.status = '冒险频道已断开，正在原大厅恢复频道与房间列表'
            self.last_master = self.last_rooms = -1000.0
            return True

    def _begin_rpg_channel_grace(self, bridge, now):
        """Give an in-room rpg channel replacement a bounded recovery window.

        Called under the bridge lock before the old socket identity is removed.
        Join/loading state, target and pending request stay untouched; the old
        channel is never reused and the unanswered request is never resent.
        """
        session = self.session
        if (not self.room_only or self.current_lobby_only or bridge is not self.bridge
                or bridge.receiver is not session or bridge.session is None
                or bridge.script is None or bridge.process_identity is None
                or self.stop_event.is_set() or self.closed.is_set()
                or self.restart_requested is not None or self.workflow_restart_reason is not None
                or self._postbattle_detach is not None or self._postbattle_resync_until is not None
                or self._postbattle_in_place is not None):
            return False
        master = bridge._send_target(bridge.master_socket)
        channel = bridge._send_target(bridge.rpg_socket)
        if master[1] is None or channel[1] is None or channel[2] is None:
            return False
        with session.lock:
            if not session.running:
                return False
            if session.phase == 'joining':
                eligible = session.pending is not None and session.pending[0] in JOIN_REQUESTS
            elif session.phase == 'occupied':
                eligible = (session.entered_at is not None and session.pending is None
                            and not session.join_ack_missing)
            elif session.phase == 'idle':
                eligible = session.battle_returned_at is not None and session.pending is None
            else:
                eligible = session.phase in ('leaving_team', 'exiting')
            if not eligible:
                return False
            grace = self._rpg_channel_grace
            if grace is not None:
                return (grace.bridge is bridge and grace.session is session and grace.master == master)
            self._rpg_channel_grace = _RpgChannelGrace(
                bridge, session, master, bridge.rpg_generation, session.phase,
                now + self.stall_seconds,
                '冒险频道正在重连，已保留当前进房与加载进度，等待频道恢复')
            session.status = self._rpg_channel_grace.status
            return True

    def _advance_rpg_channel_grace(self, now):
        grace = self._rpg_channel_grace
        if grace is None:
            return False
        bridge, session = self.bridge, self.session
        if (bridge is not grace.bridge or session is not grace.session
                or self.closed.is_set() or self.stop_event.is_set()
                or self.restart_requested is not None):
            self._rpg_channel_grace = None
            return False
        with bridge.lock:
            restored = (bridge.rpg_socket is not None and bridge.rpg_authenticated
                        and bridge.rpg_generation > grace.generation and not bridge.connection_lost)
            same_master = bridge._send_target(bridge.master_socket) == grace.master
            missing = bridge.rpg_socket is None
        if restored:
            self._rpg_channel_grace = None
            self.last_rooms = -1000.0
            self.disconnected_since = None
            with session.lock:
                if session.status == grace.status:
                    session.status = '冒险频道已恢复，继续当前冒险流程'
                if session.phase == 'idle' and session.battle_returned_at is not None:
                    # 从恢复时刻重新计算返厅同步预算，避免拿旧的返厅时间立刻超时。
                    session.battle_returned_at = now
                    if session.quota_wait_started is not None:
                        session.quota_wait_started = now
            return False
        expired = False
        phase = session.phase
        with session.lock:
            if not same_master or not missing or not session.running:
                self._rpg_channel_grace = None
                return False
            phase = session.phase
            if phase == 'occupied':
                active = True
            elif phase == 'joining':
                active = session.pending is not None and session.pending[0] in JOIN_REQUESTS
            elif phase in ('leaving_team', 'exiting'):
                active = True
            elif phase == 'idle':
                active = session.battle_returned_at is not None and session.pending is None
            else:
                active = False
            if not active:
                self._rpg_channel_grace = None
                return False
            previous_phase = grace.phase
            if phase != previous_phase:
                grace.phase = phase
                if previous_phase == 'occupied' and phase == 'idle' and session.battle_returned_at is not None:
                    grace.deadline = now + self.stall_seconds
            if phase in ('occupied', 'exiting'):
                try:
                    battle_running = self.battle_exit.find_battle(bridge.pid) is not None
                except BattleProcessPending:
                    battle_running = True
                except (psutil.Error, OSError):
                    battle_running = False
                if battle_running:
                    # 已进入战斗后频道晚恢复不应把正在进行的对局重启掉；战斗退出后重新计时。
                    grace.deadline = max(grace.deadline, now + self.stall_seconds)
            if now >= grace.deadline:
                self._rpg_channel_grace = None
                expired = True
        if expired:
            self._recover_network(f'冒险频道断开后 {self.stall_seconds} 秒未恢复')
            return True
        if phase == 'idle':
            with session.lock:
                if session.quota_wait_started is not None:
                    session.quota_wait_started = now
            if now - self._rpg_grace_probe_at >= 1:
                self._rpg_grace_probe_at = now
                def allowed(*, need_account=False):
                    with session.lock:
                        return (self._rpg_channel_grace is grace and self.bridge is bridge
                                and self.session is session and not self.paused
                                and not self.stop_event.is_set() and not self.closed.is_set()
                                and self.restart_requested is None and self.workflow_restart_reason is None
                                and session.running and session.phase == 'idle'
                                and session.battle_returned_at is not None and session.pending is None
                                and (not need_account or session.player is not None and session.guild is not None))
                try:
                    with bridge.lock, session.lock:
                        account_ready = session.player is not None and session.guild is not None
                        master_target = bridge._send_target(bridge.master_socket)
                    if not account_ready and master_target[1] is not None and allowed():
                        for name in ('getClientRpgUserInfo', 'getTeamInfo'):
                            bridge.send('master', name, [], self.activity_stop,
                                        expected_target=master_target, before_post=allowed)
                    bridge.probe_rpg(self.activity_stop, before_post=allowed)
                    with bridge.lock, session.lock:
                        can_enter = allowed(need_account=True) and bridge.rpg_socket is None
                    if can_enter and self.entry.step(self.recovery, self.activity_stop, now):
                        bridge.enter_adventure(self.activity_stop,
                                               before_post=lambda: allowed(need_account=True))
                except (SendContextChanged, InterruptedError, GameRuntimeFailure):
                    pass
        return False

    def _advance_idle_rpg_recovery(self, now):
        recovery = self._idle_rpg_recovery
        if self.paused or self.stop_event.is_set() or self.closed.is_set() or self.restart_requested is not None:
            return
        if max(now, time.monotonic()) >= recovery.deadline:
            self._recover_network(f'冒险频道断开后 {recovery.window_seconds} 秒未能在原大厅完成恢复')
            return
        bridge, lobby, session = self.bridge, self.recovery.lobby, self.session
        if (bridge is not recovery.bridge or lobby is not recovery.lobby
                or bridge.session is not recovery.native or not lobby.is_running()
                or bridge.process_identity != (lobby.pid, lobby.create_time())):
            self._recover_network('冒险频道恢复期间原游戏大厅已退出或发生变化')
            return
        with bridge.lock:
            same_master = (bridge.session is recovery.native
                           and bridge._send_target(bridge.master_socket) == recovery.master)
        if not same_master:
            self._recover_network('冒险频道恢复期间大厅账号连接已变化')
            return
        if self._network_failure(now) or self.stop_event.is_set() or self.closed.is_set() or self.paused:
            return
        if self.battle_exit.find_battle(lobby.pid) is not None:
            return  # Do not issue channel or room commands during an unexpected battle.

        def matched_account(account):
            return all(expected is None or actual == expected for expected, actual in zip(recovery.account, account))

        def allowed(*, need_account=False):
            # Bridge calls this under its lock again at the actual post boundary.
            with session.lock:
                return (self._idle_rpg_recovery is recovery and self.bridge is bridge and self.session is session
                        and self.recovery.lobby is lobby and bridge.session is recovery.native
                        and bridge._send_target(bridge.master_socket) == recovery.master
                        and not (self.paused or self.stop_event.is_set() or self.closed.is_set()
                                 or self.restart_requested is not None or self.workflow_restart_reason is not None)
                        and time.monotonic() < recovery.deadline
                        and session.running and session.phase == 'idle' and session.pending is None
                        and (not need_account or matched_account(session._known_account())))

        with bridge.lock, session.lock:
            account = session._known_account()
            if any(expected is not None and actual not in (None, expected)
                   for expected, actual in zip(recovery.account, account)):
                self.workflow_terminal_failure = '冒险频道恢复期间检测到账号变化，已停止接续'
                session.stop()
                return
            if not allowed():
                return
            account_ready = session.player is not None and session.guild is not None
            same_account = matched_account(account)
            rooms_ready = session.rooms_ready and not session.join_sync_pending
            socket = bridge.rpg_socket
            channel = bridge._send_target(socket)
            if (socket is not None and channel[2] is not None and channel != recovery.old_channel
                    and bridge.rpg_generation > recovery.generation and bridge.rpg_authenticated
                    and not bridge.connection_lost and account_ready and same_account and rooms_ready):
                self._idle_rpg_recovery = None
                self.disconnected_since = self.channel_waiting_since = None
                self.last_master_socket, self.last_rpg_socket = bridge.master_socket, socket
                self.recovery.waiting_until = None
                self.last_master = self.last_rooms = now
                session.status = '原大厅冒险频道已恢复，已重新同步账号与房间列表'
                return
        try:
            if not account_ready and now - self.last_master >= 1:
                self.last_master = now
                for name in ('getClientRpgUserInfo', 'getTeamInfo'):
                    bridge.send('master', name, [], self.activity_stop,
                                expected_target=recovery.master, before_post=allowed)
            if socket is None:
                with bridge.lock:
                    if not allowed():
                        return
                bridge.probe_rpg(self.activity_stop, before_post=allowed)
                with bridge.lock:
                    can_enter = account_ready and same_account and allowed(need_account=True)
                if can_enter and self.entry.step(self.recovery, self.activity_stop, now):
                    bridge.enter_adventure(self.activity_stop, before_post=lambda: allowed(need_account=True))
            elif channel[2] is not None and not rooms_ready and now - self.last_rooms >= self._refresh_interval(now):
                self.last_rooms = now
                bridge.send('rpg', 'getRpgRoomList', [], self.activity_stop,
                            expected_target=channel, before_post=allowed)
        except SendContextChanged:
            pass  # A definite non-send during replacement leaves the original deadline intact.

    def _refresh_postbattle_quota(self, now):
        """Request fresh account quotas before selecting another room."""
        session, bridge, generation = self.session, self.bridge, self.generation
        with session.lock:
            returned_at = session.quota_wait_started
            if session.phase != 'idle' or session.pending is not None or session.battle_return_pending:
                return
            account = session._returned_account or session._known_account()
            postbattle = session.battle_returned_at is not None and not session.postbattle_refresh_complete
        if postbattle and self._begin_postbattle_in_place(bridge, now):
            self._resync_postbattle(now)
            return True
        if returned_at is None or now - returned_at >= self.stall_seconds:
            return
        master = bridge.master_socket
        if (master is None or bridge.rpg_socket is None or bridge.session is None
                or bridge.connection_lost is True
                or (bridge.after_restart and not (bridge.natural_login_seen and bridge.rpg_authenticated))
                or (self.recovery.lobby is not None and not self.recovery.lobby.is_running())):
            return
        if master == self.last_master_socket and self.last_master >= returned_at and now - self.last_master < 1:
            return
        try:
            self._query_lobby_account()
        except NativeReadReceiptTimeout:
            elapsed = time.monotonic() - returned_at
            self._cleanup_message(f'返厅后大厅只读查询缺少本地发送回执（返厅后 {elapsed:.1f} 秒），发送结果未确认。')
            if self._reattach_postbattle_bridge(bridge, session, generation, account):
                return True
            raise
        self.last_master_socket = master
        self.last_master = max(now, returned_at)

    def _query_lobby_account(self, send=None):
        send = self._send if send is None else send
        send('master', 'getClientRpgUserInfo', [])
        send('master', 'getTeamInfo', [])

    def _begin_postbattle_in_place(self, bridge, now, *, channel_closed=False):
        session, lobby = self.session, self.recovery.lobby
        if not self.room_only or self.current_lobby_only or lobby is None:
            return False
        with bridge.lock, session.lock:
            if (self.bridge is not bridge or bridge.process_identity is None or bridge.pid != lobby.pid
                    or self.stop_event.is_set() or self.closed.is_set()
                    or self.workflow_restart_reason is not None or self.restart_requested is not None
                    or not session.running or session.phase != 'idle' or session.pending is not None
                    or session.battle_return_pending or session.battle_returned_at is None
                    or session.postbattle_refresh_complete and not channel_closed):
                return False
            master = bridge._normal_account()
            if bridge.script is None or None in master[:3]:
                return False
            recovery = self._postbattle_in_place
            if recovery is not None:
                if recovery.bridge is not bridge or recovery.lobby is not lobby or recovery.master != master:
                    return False
            elif (self._postbattle_resync_until is not None or not bridge.rpg_authenticated
                  or bridge.after_restart and not bridge.natural_login_seen):
                return False
            else:
                account = session._returned_account or session._known_account()
                if account[0] is None and account[2] is None:
                    return False
                started = now if session.postbattle_refresh_complete else session.battle_returned_at
                self._postbattle_in_place = _PostbattleInPlace(
                    bridge, lobby, master, bridge.rpg_generation, bridge._send_target(bridge.rpg_socket), account, now)
                self._postbattle_resync_started_at = started
                self._postbattle_resync_until = started + self.stall_seconds
                if session.postbattle_refresh_complete:
                    session.player = session.raw_player = None
                    session.account_reply_seen = False
                session.postbattle_refresh_complete = False
                session.guild = None
            session.rooms.clear()
            session.rooms_ready = False
            session.join_sync_pending = True
            if channel_closed:
                session.team = None
                session.team_known = False
            self.last_rooms = float('-inf')
            return True

    def _resync_postbattle_in_place(self, recovery, now):
        bridge, lobby, session = recovery.bridge, recovery.lobby, self.session
        deadline = self._postbattle_resync_until

        def allowed(*, check_deadline=True):
            return (self._postbattle_in_place is recovery and self.bridge is bridge and self.session is session
                    and bridge._normal_account() == recovery.master and not bridge.closed
                    and not self.paused and not self.stop_event.is_set() and not self.closed.is_set()
                    and self.restart_requested is None
                    and self.workflow_restart_reason is None
                    and (not check_deadline or time.monotonic() < self._postbattle_resync_until)
                    and session.running and session.phase == 'idle' and session.pending is None)

        with bridge.lock, session.lock:
            if (self.bridge is not bridge or bridge._normal_account() != recovery.master
                    or self.recovery.lobby is not lobby or not lobby.is_running()
                    or bridge.process_identity != (lobby.pid, lobby.create_time())):
                self._restart_game('返厅原地恢复失败：原大厅或账号主连接已变化', private_workflow_replay=True)
                return
            if not allowed(check_deadline=False):
                return
            battle_active = self.battle_exit.find_battle(lobby.pid) is not None
            if not allowed(check_deadline=False):
                return
            if any(expected is not None and actual not in (None, expected)
                   for expected, actual in zip(recovery.account, session._known_account())):
                session.stop()
                raise RuntimeError('返厅原地恢复检测到账号已变化，已停止接续')
            player_ready, guild_ready = session.player is not None, session.guild is not None
            rpg = bridge._send_target(bridge.rpg_socket)
            rooms_ready = session.rooms_ready and not session.join_sync_pending
            channel_ready = (rpg[2] is not None and bridge.rpg_authenticated and not bridge.connection_lost
                             and (bridge.rpg_generation == recovery.rpg_generation or rpg != recovery.rpg))
            if (not battle_active and bridge.transport_usable and player_ready and guild_ready and rooms_ready and channel_ready
                    and self._retire_postbattle_in_place(recovery, bridge, session)):
                self._postbattle_in_place = self._postbattle_resync_started_at = self._postbattle_resync_until = None
                session.postbattle_refresh_complete = True
                self.last_master_socket, self.last_rpg_socket = bridge.master_socket, bridge.rpg_socket
                self.last_master = self.last_rooms = now
                self.disconnected_since = self.channel_waiting_since = None
                session.status = '原大厅已刷新挑战次数、战队和房间列表，继续挂机'
                return
            expired = now >= deadline
            if expired:
                missing = []
                if not bridge.transport_usable:
                    missing.append('本地发送回执超时')
                if not player_ready:
                    missing.append('账号资料未回' if not session.account_reply_seen else '挑战次数资料无效')
                if not guild_ready:
                    missing.append('战队资料未回')
                if not rooms_ready:
                    missing.append('完整房间列表未回')
                if not channel_ready:
                    missing.append('冒险频道未就绪')
                if battle_active:
                    missing.append('战斗端尚未退出')
                reason = '、'.join(missing) or '旧战斗会话尚未释放'
            else:
                if battle_active or now < recovery.next_poll:
                    return
                recovery.next_poll = now + 1

        if expired:
            # Native detach/attach takes the lifecycle lock and must run outside
            # the decoder's bridge/session locks. A partial write stays fenced.
            self._sync_pause()
            with bridge.lock, session.lock:
                if not allowed(check_deadline=False):
                    return
                recoverable = bridge.transport_usable or bridge._deferred_read is not None
            if not bridge.transport_usable:
                if recoverable:
                    bridge.resume_read_receipt(self.stop_event)
                    if bridge.transport_usable:
                        self._resync_postbattle_in_place(recovery, now)
                        return
                else:
                    reason = '本地发送结果未知'
            self._sync_pause()
            with bridge.lock, session.lock:
                if not allowed(check_deadline=False):
                    return
            if recoverable and self._reattach_postbattle_bridge(
                    bridge, session, self.generation, recovery.account,
                    in_place=recovery, reason=f'返厅原地恢复超时：{reason}'):
                return
            self._sync_pause()
            with self.lifecycle_lock, bridge.lock, self.pause_lock, session.lock:
                if not allowed(check_deadline=False):
                    return
                self._restart_game(f'返厅原地恢复超时：{reason}', private_workflow_replay=True)
            return

        def read(role, name, target):
            self._sync_pause()
            def before_post():
                with session.lock:
                    socket = bridge.master_socket if role == 'master' else bridge.rpg_socket
                    return allowed() and bridge._send_target(socket) == target
            return bridge.send(role, name, [], self.stop_event, before_post=before_post, read_deadline=deadline)

        try:
            self._sync_pause()
            with bridge.lock, session.lock:
                if not allowed():
                    return
            if not bridge.resume_read_receipt(self.stop_event):
                session.status = '返厅本地发送回执超时，正在确认原请求的发送结果'
                return
            master = bridge._send_target(bridge.master_socket)
            if not player_ready:
                read('master', 'getClientRpgUserInfo', master)
            if not guild_ready:
                read('master', 'getTeamInfo', master)
            if rpg[1] is None:
                with bridge.lock, session.lock:
                    if not allowed() or bridge.rpg_socket is not None:
                        return
                def channel_allowed():
                    with session.lock:
                        return allowed() and bridge.rpg_socket is None
                self._sync_pause()
                bridge.probe_rpg(self.stop_event, before_post=channel_allowed, read_deadline=deadline)
                with bridge.lock:
                    if not channel_allowed():
                        return
                if self.entry.step(self.recovery, self.activity_stop, now):
                    self._sync_pause()
                    bridge.enter_adventure(self.stop_event, before_post=channel_allowed, deadline=deadline)
            elif not rooms_ready and now - self.last_rooms >= self._refresh_interval(now):
                if read('rpg', 'getRpgRoomList', rpg) is not False:
                    self.last_rooms = now
            session.status = '原大厅正在刷新挑战次数、战队和完整房间列表'
        except NativeReadReceiptTimeout:
            session.status = '返厅本地发送回执超时，正在确认原请求的发送结果'
            self._cleanup_message(session.status)
        except SendContextChanged:
            return

    def _retire_postbattle_in_place(self, recovery, bridge, session):
        launch = self._private_battle
        if launch is None or launch.attempt is None or bridge.rpg_generation == recovery.rpg_generation:
            return self._retire_private_battle()
        attempt = launch.attempt
        return (bridge.rpg_idle_generation == bridge.rpg_generation
                and self._same_private_rpg_lobby(launch, attempt, bridge, session)
                and launch.background.status()['state'] == 'exited'
                and self.battle_exit.close() is not False and launch.reset_terminal())

    def _reattach_postbattle_bridge(self, bridge, session, generation, account, *, in_place=None,
                                    reason='返厅后未收到大厅只读查询回执'):
        character, _, uid = account
        if not self.room_only or self.current_lobby_only or (character is None and uid is None):
            return False
        if self.activity_stop.is_set():
            return True
        with self.lifecycle_lock:
            if (self.stop_event.is_set() or self.closed.is_set() or self.generation != generation
                    or self.bridge is not bridge or self.session is not session):
                return True
            lobby, identity = self.recovery.lobby, bridge.process_identity
            if ((self._postbattle_resync_until is not None and in_place is None) or lobby is None
                    or identity is None or bridge.session is None or bridge.connection_lost):
                return False
            with bridge.lock, session.lock:
                if in_place is not None and (self._postbattle_in_place is not in_place
                                             or in_place.bridge is not bridge or in_place.lobby is not lobby
                                             or bridge._normal_account() != in_place.master
                                             or not bridge.transport_usable and bridge._deferred_read is None):
                    return False
                if (session.phase != 'idle' or session.pending is not None or session.battle_return_pending
                        or session.battle_returned_at is None or session.joined_room is not None):
                    return False
            try:
                if not lobby.is_running() or identity != (lobby.pid, lobby.create_time()):
                    return False
                if self._private_battle is not None and not self._retire_private_battle():
                    return False
                if self.battle_exit.find_battle(lobby.pid) is not None:
                    return False
            except (psutil.Error, OSError, BattleProcessPending):
                return False

            with bridge.lock, session.lock:
                if self.stop_event.is_set() or self.closed.is_set() or self.paused:
                    return True
                if in_place is not None:
                    if (self._postbattle_in_place is not in_place
                            or bridge._normal_account() != in_place.master
                            or not bridge.transport_usable and bridge._deferred_read is None):
                        return False
                    if any(expected is not None and actual not in (None, expected)
                           for expected, actual in zip(account, session._known_account())):
                        session.stop()
                        raise RuntimeError('返厅原地恢复检测到账号已变化，已停止接续')
                if (session.phase != 'idle' or session.pending is not None or session.battle_return_pending
                        or session.joined_room is not None):
                    return False
                now = time.monotonic()
                self._postbattle_detach = _PostbattleDetach(lobby, identity, account, now,
                                                           now + max(_POSTBATTLE_DETACH_SECONDS, self.stall_seconds),
                                                           reason=reason,
                                                           recover_read=in_place is not None)
                self._postbattle_in_place = None
                self._postbattle_resync_until = self._postbattle_resync_started_at = None
                session.status = f'{reason}，等待旧大厅会话分离'
            if in_place is not None:
                self._cleanup_message(session.status)
            self._advance_postbattle_detach()
        return True

    def _advance_postbattle_detach(self):
        with self.lifecycle_lock:
            recovery = self._postbattle_detach
            self._sync_pause()
            if (recovery is None or self.paused or self.restart_requested is not None
                    or self.stop_event.is_set() or self.closed.is_set()):
                return
            bridge, session, lobby = self.bridge, self.session, recovery.lobby
            reason = recovery.reason
            try:
                if not recovery.detached:
                    remaining = max(0.0, recovery.deadline - time.monotonic())
                    options = {'recover_read': True} if recovery.recover_read else {}
                    bridge.close(detach_timeout=remaining, **options)
                    recovery.detached = True
                    self._cleanup_message(f'返厅恢复：旧大厅会话已分离，耗时 {time.monotonic() - recovery.started_at:.1f} 秒。')
            except LobbyDetachPending as exc:
                self._sync_pause()
                if (self.paused or self.stop_event.is_set() or self.closed.is_set()
                        or time.monotonic() < recovery.deadline):
                    return
                elapsed = time.monotonic() - recovery.started_at
                raise GameRuntimeFailure(f'{reason}，旧大厅会话分离超时（等待 {elapsed:.1f} 秒）') from exc
            except Exception as exc:
                elapsed = time.monotonic() - recovery.started_at
                raise GameRuntimeFailure(f'{reason}，旧大厅通信未分离（耗时 {elapsed:.1f} 秒）：{exc}') from exc

            self._poll_display_events()
            self._sync_pause()
            if self.paused or self.stop_event.is_set() or self.closed.is_set():
                return
            try:
                same_lobby = (self.recovery.lobby is lobby and lobby.is_running()
                              and recovery.identity == (lobby.pid, lobby.create_time()))
            except (psutil.Error, OSError):
                same_lobby = False
            try:
                battle_active = same_lobby and self.battle_exit.find_battle(lobby.pid) is not None
            except (psutil.Error, OSError, BattleProcessPending):
                battle_active = True
            with self.pause_lock:
                if self.paused or self.stop_event.is_set() or self.closed.is_set():
                    return
                if not same_lobby or bridge.connection_lost:
                    raise GameRuntimeFailure(f'{reason}，原大厅连接已变化')
                replacement = self._make_bridge(session)
                if self.paused or self.stop_event.is_set() or self.closed.is_set():
                    return
                with session.lock:
                    if (battle_active or session.phase != 'idle' or session.pending is not None
                            or session.battle_return_pending or session.joined_room is not None):
                        raise RuntimeError('分离旧通信时发现战斗或队伍状态变化，已停止接续')
                    returned_at, report = session.battle_returned_at, session._returned_report
                    if returned_at is None:
                        raise GameRuntimeFailure(f'{reason}，原大厅连接已变化')
                    self._postbattle_expected_account = recovery.account
                    session.invalidate('旧大厅会话已分离，正在重新挂接原大厅')
                    session.battle_returned_at, session._returned_report = returned_at, report
                    session.join_sync_pending = True
                    session.running = True
                if self.stop_event.is_set() or self.closed.is_set():
                    return
                started = time.monotonic()
                def publish_replacement():
                    # Only local assignments belong under the receipt lock.
                    self.bridge = replacement
                    self._postbattle_detach = None
                    self._postbattle_resync_started_at = started
                    self._postbattle_resync_until = started + self.stall_seconds
                if recovery.recover_read:
                    bridge.check_read_recovery(publish_replacement)
                else:
                    publish_replacement()
            # The attachment is committed above. Native I/O must not hold
            # pause_lock; a later pause still prevents server resync and joining.
            try:
                if self.stop_event.is_set() or self.closed.is_set():
                    return
                replacement.connect(lobby.pid, expected_identity=recovery.identity)
            except Exception as exc:
                elapsed = time.monotonic() - started
                raise GameRuntimeFailure(f'{reason}，重新挂接原大厅失败（耗时 {elapsed:.1f} 秒）：{exc}') from exc
            with self.pause_lock:
                now = self.pause_started if self.paused else time.monotonic()
                self._postbattle_resync_until = now + self.stall_seconds
            self.last_master = self.last_rooms = -1000.0
            self.last_master_socket = self.last_rpg_socket = None

    def _resync_postbattle(self, now):
        if self._postbattle_in_place is not None:
            self._resync_postbattle_in_place(self._postbattle_in_place, now)
            return
        session, bridge = self.session, self.bridge
        started = self._postbattle_resync_started_at
        elapsed = f'（耗时 {now - started:.1f} 秒）' if started is not None else ''
        if bridge.connection_lost or bridge.session is None:
            raise GameRuntimeFailure(f'原大厅重新挂接后通信已断开，未能同步服务器状态{elapsed}')
        with session.lock:
            if not session.running or session.phase != 'idle' or session.pending is not None:
                raise RuntimeError('重新同步原大厅时发现账号或战斗状态变化，已停止接续')
            same_account = self._confirm_postbattle_account(session, bridge)
            shard_ready = not self.private_desktop or session.report_shard is not None
            account_ready = session.player is not None and session.guild is not None
            rooms_ready = session.rooms_ready and not session.join_sync_pending
            if not same_account:
                session.status = '已重新挂接原大厅，等待确认原账号'
            elif not shard_ready:
                session.status = '已重新挂接原大厅，等待确认当前角色的区服信息'
            else:
                session.status = '已重新挂接原大厅，等待新的挑战次数、战队和完整房间列表'
        if (bridge.master_socket is not None and bridge.rpg_socket is not None and bridge.rpg_authenticated
                and same_account and shard_ready and account_ready and rooms_ready):
            if self.battle_exit.find_battle(bridge.pid) is not None:
                raise RuntimeError('重新同步原大厅时发现已有战斗，已停止接续')
            with bridge.lock, session.lock:
                if self.paused or self.stop_event.is_set() or self.closed.is_set():
                    return
                if not session.running or session.phase != 'idle' or session.pending is not None:
                    raise RuntimeError('重新同步原大厅时发现账号或战斗状态变化，已停止接续')
                if (self._confirm_postbattle_account(session, bridge) and not bridge.connection_lost
                        and (not self.private_desktop or session.report_shard is not None)
                        and bridge.session is not None and bridge.master_socket is not None
                        and bridge.rpg_socket is not None and bridge.rpg_authenticated
                        and session.player is not None and session.guild is not None
                        and session.rooms_ready and not session.join_sync_pending):
                    self._postbattle_resync_until = None
                    self._postbattle_resync_started_at = None
                    self._postbattle_expected_account = None
                    session.postbattle_refresh_complete = True
                    self.disconnected_since = self.channel_waiting_since = None
                    session.status = '已重新同步原大厅的挑战次数、战队和房间列表，继续挂机'
                else:
                    return
            self._cleanup_message(f'返厅恢复：原大厅服务器状态已重新同步{elapsed}。')
            return
        if now >= self._postbattle_resync_until:
            if not same_account:
                reason = ('账号资料已回但缺少可核验的角色身份字段'
                          if session.account_reply_seen else '账号资料未回')
                session.stop()
                raise RuntimeError(f'重新同步原大厅时未能确认是原账号{elapsed}：{reason}，已停止接续')
            if not shard_ready:
                raise GameRuntimeFailure(f'原大厅重新挂接后未能确认当前角色的区服信息{elapsed}')
            raise GameRuntimeFailure(f'原大厅重新挂接后未能同步挑战次数、战队和房间列表{elapsed}')
        if bridge.master_socket is None:
            bridge.probe_master(self.activity_stop)
            return
        if not account_ready and now - self.last_master >= 1:
            self._query_lobby_account()
            self.last_master = now
        if ((not same_account or not shard_ready)
                and session.rift_identity_profile is not None and session.report_shard is None):
            bridge.recover_rift_identity(self.activity_stop)
        if bridge.rpg_socket is None:
            bridge.probe_rpg(self.activity_stop)
        elif not rooms_ready and now - self.last_rooms >= self._refresh_interval(now):
            self._send('rpg', 'getRpgRoomList', [])
            self.last_rooms = now

    def _confirm_postbattle_account(self, session, bridge):
        character, shard, uid = self._postbattle_expected_account or (None, None, None)
        fresh_uid = _account_number((session.raw_player or {}).get('uid'))
        _, profile_character = session._rift_identity_profile or (None, None)
        fresh_character = session.identity if session.identity is not None else profile_character
        fresh_shard = session.report_shard
        if ((character is not None and fresh_character not in (None, character))
                or (character is not None and profile_character not in (None, character))
                or uid is not None and fresh_uid not in (None, uid)
                or shard is not None and fresh_shard not in (None, shard)):
            session.stop()
            raise RuntimeError('重新同步原大厅时检测到账号已变化，已停止接续')
        if uid is not None and fresh_uid == uid:
            # getClientRpgUserInfo 在延迟重挂后可能不再带 kingScuffleBean/charId。
            # 服务器 uid 与返厅前一致、且没有矛盾的身份/区服字段时，即为同一账号；
            # 恢复返厅前的角色与区服，供后续战报匹配和入房校验继续使用。
            if character is not None and session.identity is None:
                session.identity = character
            # 原生桌面下恢复旧区服用于后续战报匹配；私有桌面必须用返厅后的新回包确认区服。
            if shard is not None and fresh_shard is None and not self.private_desktop:
                session.report_shard = shard
            return True
        if character is None:
            return False
        matched_character = fresh_character == character and (
            profile_character == character or bridge.natural_login_seen is True)
        return matched_character and (shard is None or fresh_shard == shard or uid is not None and fresh_uid == uid)

    def _reconcile_pending_join(self, now):
        session = self.session
        pending = session.pending
        bridge = self.bridge
        lobby_pid = bridge.pid
        if self.private_desktop or pending is None or pending[0] not in JOIN_REQUESTS or lobby_pid is None:
            return
        lobby_session = bridge.session
        if self.battle_exit.find_battle(lobby_pid) is None:
            return
        with self.pause_lock:
            if (self.session is session and self.bridge is bridge and bridge.session is lobby_session
                    and bridge.pid == lobby_pid and not self.paused
                    and not self.stop_event.is_set() and not self.closed.is_set()):
                session.confirm_join_from_battle(pending, now)

    def _recover_timed_out_join(self, now):
        """Keep an unanswered join on its original channel until it can be skipped."""
        session, bridge = self.session, self.bridge
        lobby = self.recovery.lobby
        if (self.current_lobby_only or not session.running or bridge.connection_lost is True
                or lobby is not None and not lobby.is_running()):
            return False
        with session.lock:
            pending, target = session.pending, session.target
            if session.join_timeout_leave is not None:
                if pending is not None:
                    if now >= pending[1]:
                        session.status = '退队回执尚未到达，继续等待后换房；F12 可停止'
                    return True
                if not session.join_sync_pending:
                    session.join_timeout_leave = None
                    return False
                refresh = True
            elif pending is None or pending[0] not in JOIN_REQUESTS or session.join_checks < JOIN_CHECKS:
                return False
            elif now < pending[1] and not self._join_recovery_expired(now):
                return True
            else:
                refresh = False
            if self._can_restart_workflow and self._join_recovery_since is None:
                self._join_recovery_since = now
        with bridge.lock:
            socket = bridge.rpg_socket
            connection = (bridge.session, bridge.pid, socket, bridge.rpg_generation, bridge.socket_tokens.get(socket))
            launch = self._private_battle

        if refresh:
            if (not self._join_recovery_expired(now) and socket is not None
                    and now - self.last_rooms >= self._refresh_interval(now)):
                self.last_rooms = now
                try:
                    self._send('rpg', 'getRpgRoomList', [])
                except SendContextChanged:
                    pass  # An absent list cannot confirm the next room.
            return True

        if target is None or None in connection or not bridge.rpg_authenticated:
            session.status = '进房未确认，正在等待原冒险频道恢复后换房；F12 可停止'
            return True

        @contextmanager
        def post_scope():
            # The bridge holds its own lock through this guard and the native post.
            with self.pause_lock, session.lock:
                try:
                    yield
                except SendContextChanged:
                    if session.join_timeout_leave is target:
                        session.join_timeout_leave = None
                        session.phase, session.pending = 'joining', pending
                    raise

        def can_leave():
            current_socket = bridge.rpg_socket
            if (self.bridge is not bridge or self.session is not session or self.recovery.lobby is not lobby
                    or self._private_battle is not launch or self.paused or self.stop_event.is_set()
                    or self.closed.is_set() or self.restart_requested is not None or not session.running
                    or not bridge.rpg_authenticated or bridge.connection_lost
                    or session.pending is not pending or session.target is not target
                    or connection != (bridge.session, bridge.pid, current_socket, bridge.rpg_generation,
                                      bridge.socket_tokens.get(current_socket))):
                return False
            if not self.private_desktop and self.battle_exit.find_battle(bridge.pid) is not None:
                session.confirm_join_from_battle(pending, now)
                return False
            if self._join_recovery_expired(now):
                return False
            if session.phase != 'joining' or session.battle_started or session.battle_start_target is not None:
                return False
            if self.private_desktop:
                if (bridge.battle_engine is not None or launch is None or launch.attempt is None
                        or launch.attempt.target is not target
                        or launch.bound_process is not None or not launch.same_connection(bridge, session)):
                    return False
                native = launch.background.status()
                if native['state'] != 'armed' or native.get('captured'):
                    return False
                if AdventureBattleExit.find_battle(bridge.pid) is not None:
                    return False
            session.join_timeout_leave = target
            session.pending = ('leaveRpgTeam', now + ROOM_ACK_SECONDS)
            session.phase = 'leaving_team'
            session.status = f'进房核查 {JOIN_CHECKS} 次未确认，正在正常退队后换房'
            return True

        try:
            if bridge.send('rpg', 'leaveRpgTeam', [], self.stop_event, before_post=can_leave,
                           post_scope=post_scope()) is not False:
                self.last_rooms = -1000.0
                return True
        except (BattleProcessPending, OSError, psutil.Error, SendContextChanged):
            pass  # Keep the original join pending when process or transport ownership is ambiguous.
        with session.lock:
            if session.running and session.pending is pending:
                session.pending = (pending[0], now + JOIN_CHECK_SECONDS)
                session.status = '进房未确认，等待战斗端或冒险频道状态明确后换房；F12 可停止'
        return True

    def _join_recovery_expired(self, now):
        since = self._join_recovery_since
        return since is not None and now - since >= self.stall_seconds

    def _replay_stalled_join(self, now):
        if self._join_recovery_since is None:
            return
        with self.pause_lock, self.session.lock:
            session, launch = self.session, self._private_battle
            if (not self._join_recovery_expired(now) or self.paused
                    or not session.running or self.restart_requested is not None):
                return
            pending = session.pending
            if session.join_timeout_leave is None:
                if pending is None or pending[0] not in JOIN_REQUESTS:
                    return
            elif (pending is None and not session.join_sync_pending
                  and (launch is None or launch.attempt is None)):
                return
            self._restart_game(f'冒险进房状态 {self.stall_seconds} 秒仍未确认', private_workflow_replay=True)

    def _advance_battle_navigation(self, now, battle_pid):
        """Let an attached room plugin run its battle action once the battle exists."""

    def _observe_battle(self, operation):
        if self.private_desktop:
            launch = self._private_battle
            if launch is None or launch.attempt is None:
                return None
            process = launch.process
            if process is not None and launch.same_connection(self.bridge, self.session, returning=True):
                return operation(self.bridge.pid, self.stop_event, expected_process=process)
            return None
        return operation(self.bridge.pid, self.stop_event)

    def _observed_battle_ended(self):
        watched = (self.battle_exit.process is not None
                   or self.session.phase == 'exiting' and self.battle_exit.close_process is not None)
        return watched and self.battle_exit.poll() is True

    def _battle_absence_confirmed(self, battle_pid):
        return battle_pid is None

    def _read_adventure_stay_clock(self, probe):
        from .memory_plugin import plugin as memory_plugin

        process = probe.process
        try:
            if not process.is_running():
                return
            with memory_plugin.SSJJReader() as reader:
                if reader.pid != process.pid:
                    return
                _, (remaining, _) = reader.read_rift_battle_state()
                sampled_at = probe.session.clock()
            if type(remaining) in (int, float) and 0 <= remaining <= 86400 and process.is_running():
                probe.sample = sampled_at, sampled_at + max(0, remaining - 60)
        except _BATTLE_READ_ERRORS:
            pass  # An optional or unverified clock cannot shorten the configured stay.

    def _read_adventure_wave(self, probe):
        from .memory_plugin import plugin as memory_plugin

        process = probe.process
        try:
            if not process.is_running():
                return
            with memory_plugin.SSJJReader() as reader:
                if reader.pid != process.pid:
                    return
                wave = read_adventure_wave(reader)
            if wave is not None and process.is_running():
                probe.wave = wave
        except _BATTLE_READ_ERRORS:
            pass  # The local reader or this battle may not expose wave progress.

    def _same_adventure_stay_visit(self, probe):
        session = self.session
        return (probe.session is session and probe.bridge is self.bridge and probe.lobby_pid == self.bridge.pid
                and probe.process is self.battle_exit.process and probe.room is session.joined_room
                and probe.visit == (self.generation, self.pause_generation, session.entered_at)
                and session.running and session.phase == 'occupied' and session.pending is None
                and session.battle_loaded and not session.join_ack_missing and not session.ended and not session.returned
                and self._private_rpg_handoff is None and self.restart_requested is None
                and not self.paused and not self.stop_event.is_set() and not self.closed.is_set())

    def _current_wave_sample(self, probe, now):
        return (0 <= now - probe.started_at <= _WAVE_SAMPLE_MAX_AGE and self._same_adventure_stay_visit(probe)
                and probe.room_visit == probe.session.room_visits.get(probe.room['roomId'], 0))

    def _can_probe_adventure_battle(self, session, bridge, process, room):
        return (not self.current_lobby_only and room is not None and process is not None and bridge.pid is not None
                and session.running and session.phase == 'occupied' and session.pending is None
                and session.entered_at is not None and not session.join_ack_missing and session.battle_loaded
                and not session.ended and not session.returned)

    def _sample_adventure_stay_deadline(self, now):
        """Poll one optional read without delaying the configured cap or stop."""
        session, bridge, process = self.session, self.bridge, self.battle_exit.process
        room = session.joined_room
        if not self._can_probe_adventure_battle(session, bridge, process, room):
            self._game_stay_sample = None
            return None

        probe = self._stay_clock_probe
        if probe is not None and not probe.thread.is_alive():
            self._stay_clock_probe = None
            if self._same_adventure_stay_visit(probe):
                self._game_stay_sample = (probe if probe.sample is not None
                                          and now - probe.started_at <= _STAY_CLOCK_MAX_AGE else None)
        sample = self._game_stay_sample
        if sample is not None and (not self._same_adventure_stay_visit(sample)
                                   or now - sample.sample[0] > _STAY_CLOCK_MAX_AGE):
            self._game_stay_sample = sample = None
        if self._stay_clock_probe is None and now - self._last_stay_clock_probe >= 1:
            self._last_stay_clock_probe = now
            visit = self.generation, self.pause_generation, session.entered_at
            probe = _AdventureStayClockProbe(session, bridge, bridge.pid, room, process, visit, now)
            probe.thread = threading.Thread(target=self._read_adventure_stay_clock, args=(probe,),
                                            name='MacroFlowAdventureStayClock', daemon=True)
            try:
                probe.thread.start()
            except RuntimeError:
                pass  # Preserve the configured limit if this process cannot start a worker.
            else:
                self._stay_clock_probe = probe
        return sample

    def _poll_adventure_wave(self, now):
        """Keep log-only reads independent of the room countdown."""
        probe = self._wave_probe
        if probe is not None:
            if probe.thread.is_alive():
                return
            self._wave_probe = None
            if probe.wave is not None and self._current_wave_sample(probe, probe.session.clock()):
                last = self._last_wave_sample
                self._last_wave_sample = probe
                if (last is None or last.session is not probe.session or last.room is not probe.room
                        or last.process is not probe.process or last.visit[0] != probe.visit[0]
                        or last.room_visit != probe.room_visit or last.wave != probe.wave):
                    self._cleanup_message(probe.wave_message)

        session, bridge, process = self.session, self.bridge, self.battle_exit.process
        room = session.joined_room
        if now - self._last_wave_probe < 1 or not self._can_probe_adventure_battle(session, bridge, process, room):
            return
        self._last_wave_probe = now
        visit = self.generation, self.pause_generation, session.entered_at
        room_visit = session.room_visits.get(room['roomId'], 0)
        probe = _AdventureWaveProbe(session, bridge, bridge.pid, room, process, visit, now, room_visit)
        probe.thread = threading.Thread(target=self._read_adventure_wave, args=(probe,),
                                        name='MacroFlowAdventureWave', daemon=True)
        try:
            probe.thread.start()
        except RuntimeError:
            return
        self._wave_probe = probe

    def _recover_battle_loading(self, now, battle_pid, *, timeout):
        return self.session.recover_loading(now, battle_exists=battle_pid is not None, timeout=timeout)

    def _can_select_room(self):
        return True

    def _check_private_battle_server(self):
        if self.private_desktop and self.recovery.server_id != 1:
            raise RuntimeError('冒险战斗私有桌面仅支持已确认的 4399 双线一区，尚未进房')

    def _stop_private_battle(self, reason):
        self.workflow_terminal_failure = reason
        self.stop()
        self.session.status = reason
        self._cleanup_message(reason)
        return reason

    def _private_battle_ready(self, session, now):
        """Allow team preparation and require launch protection before joining."""
        bridge, lobby = self.bridge, self.recovery.lobby
        if (lobby is None or bridge.pid != lobby.pid or bridge.session is None or not bridge.rpg_authenticated
                or bridge.connection_lost or not session.rooms_ready or session.player is None
                or session.guild is None or session.battle_return_pending):
            self._private_shard_wait = None
            return False
        self._check_private_battle_server()
        launch = self._private_battle
        if launch is not None and not self._retire_private_battle():
            return False
        if self.battle_exit.find_battle(lobby.pid) is not None:
            self._private_shard_wait = None
            session.status = '等待当前战斗结束，再启动本插件的私有桌面战斗'
            return False
        if session.report_shard is None:
            if session.team is None:
                # The create-team receipt can identify the local character. Let
                # it settle before posting the one-shot self-rank read.
                self._private_shard_wait = None
                return True
            if not self._wait_for_private_shard(bridge, session, now):
                return False
        self._private_shard_wait = None
        if launch is None:
            from .ssjj_rift_launch import AirLauncherConnectionPending
            from .ssjj_rift_room_launch import BorrowedBattleProtection, RiftRoomLaunch

            with self.lifecycle_lock:
                if self.stop_event.is_set() or self.closed.is_set() or self.bridge is not bridge:
                    return False
                launch = self._private_battle = RiftRoomLaunch(lobby)
                try:
                    launch.prepare()
                except AirLauncherConnectionPending as exc:
                    self._close_private_battle()
                    raise _PrivateLauncherPreparationPending('尚未确认唯一的 AIR 启动器双向连接') from exc
                self._private_battle_desktop = launch.background.desktop
                self.battle_exit.background = BorrowedBattleProtection(launch)
                self.battle_exit.find_battle = self._find_private_battle
        return True

    def _wait_for_private_shard(self, bridge, session, now):
        bridge.recover_rift_identity(self.activity_stop)
        with bridge.lock, self.pause_lock, session.lock:
            if (self.paused or self.stop_event.is_set() or self.closed.is_set() or not session.running
                    or bridge.connection_lost or not bridge.rpg_authenticated):
                return False
            if session.report_shard is not None:
                return True
            connection = bridge._normal_account(), bridge._send_target(bridge.rpg_socket)
            if self._private_shard_wait is None or self._private_shard_wait[0] != connection:
                self._private_shard_wait = connection, now
            remaining = self.stall_seconds - (now - self._private_shard_wait[1])
            if remaining > 0:
                after_timeout = '从工作流第一行重新执行' if self._can_restart_workflow else '停止自动进房'
                session.status = (f'等待当前角色的区服信息，确认后再进房；'
                                  f'{int(remaining + .999)} 秒后仍未确认将{after_timeout}')
                return False
            reason = f'{self.stall_seconds} 秒内未能确认当前角色的区服信息'
            if self._can_restart_workflow:
                self._restart_game(reason)
            else:
                self._stop_private_battle(reason + '，已停止自动进房')
            return False

    def _find_private_battle(self, lobby_pid):
        launch = self._private_battle
        if launch.attempt is not None and self.session.pending is not None and self.session.pending[0] in JOIN_REQUESTS:
            return None  # Unity cannot be launched before the owned join is acknowledged.
        return launch.find_battle(lobby_pid)

    def _reset_unsent_private_battle(self, session):
        launch = self._private_battle
        if (launch is not None and launch.attempt is not None and launch.attempt.session is session
                and session is self.session and session.pending is None and session.phase == 'idle'
                and launch.attempt.target is session.target):
            native = launch.background.status()
            if native['state'] == 'armed' and not native.get('captured'):
                launch.reset_terminal()

    def _retire_private_battle(self):
        launch = self._private_battle
        attempt = launch.attempt if launch is not None else None
        if attempt is None:
            return True
        session = self.session
        if (session is not attempt.session or session.phase != 'idle' or session.pending is not None
                or session.battle_return_pending or not launch.same_connection(self.bridge, session, returning=True)):
            return False
        native = launch.background.status()
        timed_out = attempt.target is session.join_timeout_leave
        uncaptured = native['state'] == 'armed' and not native.get('captured')
        refused = attempt.target is session.target and attempt.room in session.rejected and uncaptured
        if timed_out:
            try:
                clean = (AdventureBattleExit.find_battle(self.bridge.pid) is None if uncaptured else
                         native['state'] == 'captured' and launch.confirm_suppressed_without_child())
            except (BattleProcessPending, OSError, psutil.Error):
                return False
            return clean and launch.reset_terminal()
        returned = (session.battle_returned_at is not None and session.battle_returned_at != attempt.previous_return
                    and session.joined_room is None
                    and (native['state'] == 'exited' or launch.background.suppressed_without_child))
        return (refused or returned) and launch.reset_terminal()

    def _close_private_battle(self):
        launch = self._private_battle
        if launch is None:
            return
        with self.lifecycle_lock:
            if self.workflow_restart_reason is not None:
                launch.background.cancel_pending()
            desktop = launch.background.desktop
            if desktop is not None and desktop.visible:
                desktop.hide()
            self._retire_private_battle()
            if not launch.close():
                raise RuntimeError('本局私有战斗尚未确认清理，保留启动保护')
            self._private_battle = None
            self._private_battle_desktop = None
            self._private_battle_display_ready = False
            self.battle_exit.find_battle = AdventureBattleExit.find_battle
            self.battle_exit.background = AdventureBackgroundGuard()

    def _recover_startup_battle(self, now):
        """Hold the current workflow step while a pre-existing battle blocks startup."""
        lobby, bridge, session = self.recovery.lobby, self.bridge, self.session
        if (not self.room_only or self.current_lobby_only or not self.recovery.platform_supported
                or self.recovery.server_id != 1 or self._private_battle is not None
                or lobby is None or bridge.pid != lobby.pid or not lobby.is_running()
                or bridge.connection_lost is True or session.phase not in ('idle', 'occupied')
                or session.pending is not None or session.joined_room is not None):
            return False
        if now - self.last_battle_probe < 1:
            return self._startup_battles is not None
        self.last_battle_probe = now
        try:
            remaining = tuple(p for p in (self._startup_battles or ()) if p.is_running())
            battle_pid = self.battle_exit.find_battle(lobby.pid)
        except BattleProcessPending as exc:
            candidates = exc.candidates if isinstance(exc, BattleOwnershipPending) else ()
            self._startup_battles = tuple(dict.fromkeys((*remaining, *candidates)))
            session.status = f'等待原有战斗端状态明确，再启动私有桌面战斗：{exc}'
            if len(candidates) == len(self._startup_battles) == 1:
                self._close_failed_startup_battle(candidates[0], lobby, bridge, session, now)
            return True
        except (OSError, psutil.Error):
            return self._startup_battles is not None
        if battle_pid is not None:
            try:
                self._startup_battles = tuple(dict.fromkeys((*remaining, psutil.Process(battle_pid))))
            except (OSError, psutil.Error):
                self._startup_battles = remaining
            session.status = '等待原有战斗结束，再启动本插件的私有桌面战斗'
            return True
        if remaining:
            return True  # A temporary gap in enumeration is not process exit.
        if self._startup_battles is not None:
            closed = self._leftover_close
            self._startup_battles = None
            self._leftover_close = None
            self.disconnected_since = self.channel_waiting_since = self.startup_battle_since = None
            self.last_page_probe = self.last_master = self.last_rooms = -1000.0
            self.recovery.waiting_until = now + 180
            self.recovery.record_page('unknown', now)
            with session.lock:
                if closed is not None and not closed[0].unity.process.is_running():
                    session.confirm_battle_process_end()
                session.rooms_ready = False
            session.status = '正在重新同步原冒险大厅'
        return False

    def _close_failed_startup_battle(self, process, lobby, bridge, session, now):
        import pywintypes

        from .adventure_recovery import close_windows
        from .ssjj_private_desktop import open_private_unity_desktop
        from .ssjj_rift_room_launch import leftover_launch

        previous = self._leftover_close
        if previous is not None:
            proof, deadline = previous
            if proof.unity.process != process or deadline is None or now < deadline:
                return
        desktop = None
        try:
            desktop = open_private_unity_desktop(process)
            proof = leftover_launch(process, lobby, desktop) if desktop is not None else None
            if proof is None or (previous is not None and proof != previous[0]):
                if previous is not None:
                    self._leftover_close = previous[0], None
                return
            self._sync_pause()
            with self.lifecycle_lock, self.pause_lock, session.lock:
                if (self.paused or self.stop_event.is_set() or self.closed.is_set()
                        or self.restart_requested is not None or self.recovery.lobby is not lobby
                        or self.bridge is not bridge or self.session is not session or not session.running
                        or session.joined_room is not None or session.pending is not None):
                    return
                try:
                    self.battle_exit.find_battle(lobby.pid)
                except BattleOwnershipPending as exc:
                    unique = exc.candidates == (process,)
                except BattleProcessPending:
                    unique = False
                else:
                    unique = False
                if not unique or not proof.current(session, desktop) or not failed_battle_launch(process, str(proof.room)):
                    if previous is not None:
                        self._leftover_close = previous[0], None
                    return
                self._sync_pause()
                if self.paused or self.stop_event.is_set() or self.closed.is_set() or bridge.connection_lost is True:
                    return
                if previous is None:
                    self._leftover_close = proof, now + 3
                    close_windows({process.pid}, desktop)
                    session.status = '正在关闭上次启动失败的私有 Unity，保留当前大厅'
                else:
                    self._leftover_close = proof, None
                    process.terminate()
                    session.status = '已请求结束上次启动失败的私有 Unity，等待重新同步原大厅'
        except (psutil.Error, pywintypes.error, OSError, RuntimeError, ValueError):
            if previous is not None:
                self._leftover_close = previous[0], None
        finally:
            if desktop is not None:
                try:
                    desktop.close()
                except pywintypes.error:
                    pass

    def _recover_suppressed_private_launch(self, now):
        """Finish one safe leave before giving a stalled handoff back to the workflow."""
        if self.restart_requested is not None or self.stop_event.is_set() or self.closed.is_set():
            return True
        expired = now - self._private_load_recovery_since >= self.stall_seconds
        try:
            if self._retire_private_battle():
                self._private_load_recovery_since = None
                return False
            if not expired and self.session.phase == 'leaving_team' and self.session.pending is None:
                self._finish_battle_return(now)
        except (BattleProcessPending, GameRuntimeFailure, OSError, psutil.Error):
            pass  # An uncertain leave remains pending until a receipt or the recovery deadline.
        if expired:
            self._sync_pause()
            with self.pause_lock:
                if (not self.paused and self.restart_requested is None
                        and now - self._private_load_recovery_since >= self.stall_seconds):
                    self._restart_game('私有 Unity 未启动，退队或启动保护清理未确认', private_workflow_replay=True)
        return True

    def _same_private_rpg_lobby(self, launch, attempt, bridge, session):
        return (launch is self._private_battle and launch.attempt is attempt
                and launch.lobby is self.recovery.lobby and bridge is self.bridge is attempt.bridge
                and session is self.session is attempt.session and bridge.pid == launch.lobby.pid
                and bridge.session is attempt.native and bridge.master_socket == attempt.master
                and bridge.socket_tokens.get(attempt.master) == attempt.master_token
                and session.identity == attempt.account[0])

    def _keep_private_visit_on_rpg_close(self, bridge):
        """Called under the bridge lock, before removing the old RPG socket identity."""
        now = self.pause_started if self.pause_started is not None else time.monotonic()
        if self._begin_postbattle_in_place(bridge, now, channel_closed=True):
            return True
        if not self.private_desktop and self._begin_rpg_channel_grace(bridge, now):
            return True
        if (not self.room_only or self.current_lobby_only or not self.private_desktop
                or self.stop_event.is_set() or self.closed.is_set() or self.restart_requested is not None):
            return False
        launch, session = self._private_battle, self.session
        with session.lock:
            attempt = launch.attempt if launch is not None else None
            if attempt is None or not self._same_private_rpg_lobby(launch, attempt, bridge, session):
                return False
            handoff = self._private_rpg_handoff
            if handoff is not None:
                return handoff.attempt is attempt and session.running
            if (not session.running or session.phase != 'occupied' or session.pending is not None
                    or session.entered_at is None or session.join_ack_missing
                    or session.joined_room is not attempt.target or session.target is not attempt.target
                    or not launch.same_connection(bridge, session)):
                return False
            self._private_rpg_handoff = _PrivateRpgHandoff(attempt, session.entered_at, session.battle_loaded)
            session.status = '冒险频道已断开，保留本局私有 Unity，等待战斗及频道恢复'
            return True

    def _advance_private_rpg_handoff(self, now):
        handoff = self._private_rpg_handoff
        launch, bridge, session = self._private_battle, self.bridge, self.session
        attempt = handoff.attempt
        if launch is None or launch.attempt is not attempt or bridge is not attempt.bridge or session is not attempt.session:
            self._private_rpg_handoff = None
            return True  # The replaced session must make its own decision.
        if self.paused or self.stop_event.is_set() or self.closed.is_set() or self.restart_requested is not None:
            return True
        if not self._same_private_rpg_lobby(launch, attempt, bridge, session):
            self._restart_game('冒险频道切换期间，原大厅账号连接已变化', private_workflow_replay=True)
            return True
        if not session.running:
            self._restart_game('冒险频道切换期间无法继续确认本局状态', private_workflow_replay=True)
            return True

        generation, pause_generation = self.generation, self.pause_generation
        process = None
        tcp_probe_due = now - handoff.last_loading_tcp_probe >= 2
        loading_tcp_eof = None
        try:
            if not launch.lobby.is_running():
                self._restart_game('本次游戏大厅进程已关闭', private_workflow_replay=True)
                return True
            process = launch.process
            self._private_battle_display_ready = process is not None
            if process is not None and not handoff.battle_ready and now - self.last_roster_probe >= 1:
                self.last_roster_probe = now
                if initialized_battle_launch(process, attempt.room):
                    handoff.battle_ready = session.battle_loaded = True
            if process is None:
                if launch.background.status()['state'] == 'exited':
                    if handoff.exited_at is None:
                        handoff.exited_at = now
                    if self._finish_private_rpg_handoff(launch, attempt, bridge, session):
                        return True
                    if bridge.rpg_socket is None:
                        bridge.enter_adventure(self.activity_stop)
            elif tcp_probe_due:
                handoff.last_loading_tcp_probe = now
                eof = battle_loading_tcp_eof(process, attempt.room)
                if eof is not None and battle_process_connected(process) is False:
                    loading_tcp_eof = eof
        except (BattleProcessPending, GameRuntimeFailure, OSError, psutil.Error):
            pass  # Uncertain native or channel evidence cannot clear the old fence.

        self._sync_pause()
        with self.pause_lock, session.lock:
            if (self.paused or self.stop_event.is_set() or self.closed.is_set()
                    or self.restart_requested is not None or self._private_rpg_handoff is not handoff
                    or self.session is not session or self.bridge is not bridge
                    or self._private_battle is not launch or launch.attempt is not attempt
                    or self.generation != generation or self.pause_generation != pause_generation):
                return True
            if process is None or tcp_probe_due:
                if loading_tcp_eof is None or loading_tcp_eof != handoff.loading_tcp_eof:
                    handoff.loading_tcp_absences = 0
                    handoff.loading_tcp_eof = loading_tcp_eof
                if loading_tcp_eof is not None:
                    handoff.loading_tcp_absences += 1
                if (handoff.loading_tcp_absences >= 3 and handoff.exited_at is None
                        and self._same_private_rpg_lobby(launch, attempt, bridge, session)
                        and session.running and session.phase == 'occupied' and session.pending is None
                        and session.entered_at == handoff.entered_at and not session.join_ack_missing
                        and session.joined_room is session.target is attempt.target
                        and not (session.battle_return_pending or session.returned or session.ended)):
                    try:
                        same_process = launch.process == process
                    except (BattleProcessPending, OSError, psutil.Error):
                        same_process = False
                    if same_process:
                        self._restart_game('本局私有 Unity 加载期间战斗 TCP 已断开，连续三次确认未恢复',
                                           private_workflow_replay=True)
                        return True
                    handoff.loading_tcp_absences = 0
            if handoff.exited_at is not None:
                deadline = handoff.exited_at + self.stall_seconds
                status = '本局 Unity 已退出，等待冒险频道确认返回大厅'
            elif handoff.battle_ready:
                deadline = handoff.entered_at + session.room_stay_seconds(attempt.target)
                status = '本局 Unity 战斗已就绪，冒险频道切换期间等待本局自然结算'
            else:
                deadline = handoff.entered_at + min(max(90, self.stall_seconds), session.room_stay_seconds(attempt.target))
                status = '冒险频道切换，等待本局私有桌面 Unity 战斗端加载'
            if now >= deadline:
                self._restart_game(f'{status}超时', private_workflow_replay=True)
            else:
                session.status = status
        return True

    def _finish_private_rpg_handoff(self, launch, attempt, bridge, session):
        with bridge.lock, session.lock:
            socket = bridge.rpg_socket
            if (self.stop_event.is_set() or self.closed.is_set() or self.paused
                    or self.restart_requested is not None
                    or not self._same_private_rpg_lobby(launch, attempt, bridge, session)
                    or not session.running or not bridge.rpg_authenticated or socket is None
                    or bridge.rpg_idle_generation != bridge.rpg_generation
                    or bridge.socket_tokens.get(socket) is None
                    or (socket, bridge.socket_tokens[socket]) == (attempt.rpg, attempt.rpg_token)
                    or session.target is not None and session.target is not attempt.target
                    or session.joined_room is not None and session.joined_room is not attempt.target
                    or _account_number((session.raw_player or {}).get('uid')) not in (None, attempt.account[1])):
                return False
            if (AdventureBattleExit.find_battle(launch.lobby.pid) is not None
                    or self.battle_exit.close() is False or not launch.reset_terminal()):
                return False
            session._ready_for_next_room()
            session._accept_rpg_idle()
            session.rooms.clear()
            session.rooms_ready = False
            session.guild = None
            session.join_sync_pending = True
            session.status = '已确认原大厅冒险频道恢复，正在刷新房间和挑战次数'
            self.last_master = self.last_rooms = -1000.0
            self._private_rpg_handoff = None
            return True

    def _advance_private_battle(self, now):
        """Wait for the exact native launch without permitting foreground fallback."""
        launch, bridge, session = self._private_battle, self.bridge, self.session
        if self._private_load_recovery_since is not None:
            return self._recover_suppressed_private_launch(now)
        if not session.running:
            if launch is not None and launch.attempt is not None and bridge.battle_engine == 0:
                self._stop_private_battle(bridge.error or '当前冒险房间未请求 Unity，已停止私有桌面战斗')
                return True
            return False
        if self._recover_startup_battle(now):
            return True
        attempt = launch.attempt if launch is not None else None
        if attempt is None:
            if session.phase == 'occupied' and session.pending is None:
                if (bridge.pid is not None and self.battle_exit.find_battle(bridge.pid) is None
                        and (session.returned or session.ended)):
                    session.confirm_battle_process_end()
                else:
                    session.status = '等待启动前的战斗结束；本插件只隔离自己加入的战斗'
                return True
            return False
        # A rejected join or completed return must retire before the lobby
        # probe can mistake the old launch fence for a pending battle.
        if session.phase == 'idle':
            if self._retire_private_battle():
                return False
            if session.join_timeout_leave is attempt.target:
                lobby = self.recovery.lobby
                if bridge.connection_lost is True or (lobby is not None and not lobby.is_running()):
                    return False  # The normal network recovery owns confirmed disconnects.
                session.status = '已确认退队，等待私有战斗启动保护释放后换房；F12 可停止'
                return True
        generation = self.generation

        def current():
            return (self.generation == generation and self._private_battle is launch and launch.attempt is attempt
                    and self.bridge is bridge and self.session is session and self.restart_requested is None
                    and not self.paused and not self.stop_event.is_set() and not self.closed.is_set())

        def waiting_for_owned_launch():
            return (session.phase == 'occupied' and session.pending is None and launch.bound_process is None
                    and attempt.session is session and session.joined_room is session.target is attempt.target)

        try:
            launch.advance(bridge, session, allowed=current)
            self._private_battle_display_ready = launch.process is not None
        except (BattleProcessPending, OSError, psutil.Error):
            if not self.room_only or not waiting_for_owned_launch():
                raise
            self._private_battle_display_ready = False
        if (session.phase != 'occupied' or session.pending is not None or self._private_battle_display_ready
                or launch.bound_process is not None):
            return False
        timeout = max(90, self.stall_seconds)
        if session.battle_start_target is not attempt.target:
            stage = '等待服务器确认本房间开战'
        elif bridge.battle_engine != 1:
            stage = '等待客户端请求 Unity 引擎'
        else:
            stage = '等待本局私有战斗进程和窗口就绪'
        if session.loading_expired(now, timeout):
            try:
                uncaptured = self._uncaptured_private_launch(launch, bridge, session)
                suppressed = (not uncaptured and launch.same_connection(bridge, session)
                              and launch.confirm_suppressed_without_child())
            except (BattleProcessPending, OSError, psutil.Error):
                if not self.room_only:
                    raise
                suppressed = uncaptured = False
            self._sync_pause()
            with self.pause_lock, session.lock:
                if not current() or not waiting_for_owned_launch() or not session.loading_expired(now, timeout):
                    return True
                if (suppressed or uncaptured) and launch.same_connection(bridge, session):
                    if uncaptured:
                        session.join_timeout_leave = attempt.target
                    session.recover_loading(now, battle_exists=False, timeout=timeout)
                    if self.room_only:
                        self._private_load_recovery_since = now
                        return True
                    return False
                if self.room_only:
                    native = launch.background.status()
                    self._restart_game(f'本局私有 Unity 启动未获确认（{stage}；启动状态 {native["state"]}）',
                                       private_workflow_replay=True)
                    return True
                raise RuntimeError('本局私有 Unity 启动未获确认，未切换到普通桌面')
        session.status = f'等待本局私有桌面 Unity 战斗端加载（{stage}）'
        return True

    def _hold_settlement(self):
        return False

    def _advance_without_room_list(self):
        return False

    def _refresh_interval(self, now: float) -> float:
        return refresh_interval(self.session, now)

    def _next_room_request(self, now):
        session = self.session
        if self._idle_rpg_recovery is not None:
            return None
        if (self.private_desktop and session.pending is None and session.phase in ('idle', 'restoring_team')
                and not self._private_battle_ready(session, now)):
            return None
        with session.lock:
            if self._idle_rpg_recovery is not None:
                return None
            if session.pending is None and session.phase in ('idle', 'restoring_team') and not self._can_select_room():
                return None
            if self.private_desktop and (session.report_shard is None or self._private_battle is None):
                return session.next_request(now, allow_join=False)
            return session.next_request(now)

    def tick(self, now):
        if self.workflow_restart_reason is not None:
            return
        self._refresh_config()
        self._poll_display_events()
        self._sync_pause()
        if self._private_rpg_handoff is not None:
            self._advance_private_rpg_handoff(now)
            return
        if self._idle_rpg_recovery is not None:
            self._advance_idle_rpg_recovery(now)
            return
        if self._postbattle_detach is not None:
            self._advance_postbattle_detach()
            return
        if self._postbattle_resync_until is not None:
            if (not self.paused and self.restart_requested is None
                    and not self.stop_event.is_set() and not self.closed.is_set()):
                self._resync_postbattle(now)
            return
        if (self.private_desktop and not self.paused and not self.stop_event.is_set()
                and not self.closed.is_set() and self._advance_private_battle(now)):
            self._replay_stalled_join(now)
            return
        if self.current_lobby_only and self.session.phase == 'occupied':
            with self.session.lock:
                unowned = self.session.phase == 'occupied' and self.session.pending is None and self.session.joined_room is None
            if unowned:
                self.workflow_terminal_failure = '当前对局不是插件加入的房间。请返回大厅后再启动。'
                self.stop_without_return(abandon=True)
                self.session.status = self.workflow_terminal_failure
                return
        if self.battle_exit.manual_return_observed is True:
            self.session.observe_manual_return()
            self.battle_exit.manual_return_observed = False
        if self.paused:
            if (self.restart_requested is None and self.session.running
                    and not self.stop_event.is_set() and not self.closed.is_set()):
                self._finish_battle_return(now)
                if self.bridge.pid is not None and self.session.phase in ('occupied', 'exiting'):
                    self._observe_battle(self.battle_exit.protect)
            return
        if self.restart_requested is not None:
            return
        if self.stop_event.is_set():
            self.battle_exit.cancel()
            return
        if self._advance_rpg_channel_grace(now):
            return
        if self.room_only:
            # The launcher can show the battle updater before Unity or page classification is ready.
            self._keep_game_minimized(now)
        if self._rpg_channel_grace is None and self._recover_timed_out_join(now):
            self._replay_stalled_join(now)
            return
        self._join_recovery_since = None
        # A room deadline is independent of popup detection, network recovery and
        # roster availability. Request normal abandonment before those can wait.
        session = self.session
        stay_seconds = session.room_stay_seconds()
        cap_due = session.entered_at is not None and now - session.entered_at >= stay_seconds
        game_sample = None if cap_due else self._sample_adventure_stay_deadline(now)
        if self.paused or self.stop_event.is_set() or self._private_rpg_handoff is not None:
            return
        game_due = game_sample is not None and now >= game_sample.sample[1]
        if (session.running and session.phase == 'occupied' and not session.join_ack_missing
                and session.pending is None and session.entered_at is not None and (cap_due or game_due)):
            try:
                battle_pid = self.battle_exit.find_battle(self.bridge.pid) if self.bridge.pid is not None else None
            except BattleProcessPending:
                if game_due:
                    return  # A tentative countdown cannot authorize returning an ambiguous battle.
                raise
            if game_due:
                process = game_sample.process
                sampled_at, deadline = game_sample.sample
                self._sync_pause()
                with self.pause_lock, session.lock:
                    if (self._game_stay_sample is not game_sample or not self._same_adventure_stay_visit(game_sample)
                            or battle_pid != process.pid or not process.is_running()):
                        return
                    action_at = session.clock()
                    if not 0 <= action_at - sampled_at <= _STAY_CLOCK_MAX_AGE or action_at < deadline:
                        return
                    request = session._begin_exit(action_at, '本局剩余时长已到 1 分钟，达到停留时限')
                    self.last_exit_probe = action_at
                self._send(*request)
                return
            if self.bridge.pid is not None and battle_pid is None:
                if not self._battle_absence_confirmed(None):
                    return
                if self.session.battle_loaded:
                    self.session.confirm_battle_process_end()
                else:
                    self._recover_battle_loading(now, None, timeout=stay_seconds)
                if self._hold_settlement():
                    return
                request = self._next_room_request(now)
                if request is not None:
                    self._send(*request)
                return
            self.last_exit_probe = now
            self._send(*session._begin_exit(now, '已达到停留时限'))
            return
        # Battle-process exit is independent of the lobby surface.
        if self._finish_battle_return(now) or self._hold_settlement():
            return
        self._poll_adventure_wave(now)
        self._reconcile_pending_join(now)
        if self.session.join_ack_missing:
            if (self.current_lobby_only and self.session.entered_at is not None
                    and now - self.session.entered_at >= self.stall_seconds):
                if self._can_restart_workflow:
                    self._restart_game('已检测到战斗端，但未收到进房确认')
                else:
                    self.stop_without_return(abandon=True)
                    self.session.status = '已检测到战斗端，但未收到进房确认。请返回大厅后重试。'
            return
        if self.bridge.pid is not None and (self.session.phase in ('joining', 'occupied', 'exiting')
                                           or self.session.battle_return_pending
                                           or self.recovery.page in ('battle', 'battle_loading')):
            self._observe_battle(self.battle_exit.protect)
        if self.room_only and not self.current_lobby_only and self.session.wait_for_postbattle_team(now):
            return
        if self._network_failure(now) or self._idle_rpg_recovery is not None:
            return
        if self._refresh_postbattle_quota(now):
            return
        if self._advance_without_room_list():
            return
        if self.room_only and self._rpg_channel_grace is None:
            with self.bridge.lock:
                if self._idle_rpg_recovery is not None:
                    return
                disconnected = (self.bridge.session is None or self.bridge.master_socket is None
                                or self.bridge.rpg_socket is None or not self.session.running)
                if disconnected:
                    if self.disconnected_since is None:
                        self.disconnected_since = now
                    elif now - self.disconnected_since >= self.stall_seconds:
                        self.channel_waiting_since = None
                        self._restart_game('大厅或冒险连接持续异常，未能同步当前游戏状态')
                        return
                else:
                    self.disconnected_since = None
        if not self.session.running:
            self._unconfirmed_request()
            return
        with self.session.lock:
            quota_wait = self.session.quota_wait_started if self.session.phase == 'idle' else None
        if (quota_wait is not None and self._rpg_channel_grace is None
                and now - quota_wait >= self.stall_seconds):
            reason = f'返回大厅后 {self.stall_seconds} 秒未收到最新战力和挑战次数'
            if self._can_restart_workflow or (self.recovery.root is not None and self.auto_restart):
                self._restart_game(reason)
            else:
                self.session.stop()
                self.session.status = reason + '，已停止自动进房'
                self.stop_event.set()
                self.battle_exit.cancel()
            return
        if self._observe_page(now) or self._idle_rpg_recovery is not None:
            return  # A restart or channel recovery supersedes this page observation.
        if not self.room_only:
            self._keep_game_minimized(now)
        if (self.session.phase == 'idle' and self.recovery.page in ('battle', 'battle_loading')
                and self.bridge.pid is not None and self.battle_exit.find_battle(self.bridge.pid) is not None):
            if self.startup_battle_since is None:
                self.startup_battle_since = now
            if now - self.last_roster_probe >= 1:
                self.last_roster_probe = now
                self._observe_battle(self.battle_exit.watch)
            if self._battle_disconnected(now):
                return
            if (not self.private_desktop and self.battle_exit.process is None
                    and now - self.startup_battle_since >= self.stall_seconds
                    and (self._can_restart_workflow or self.auto_restart)):
                self._restart_game('启动前的战斗端持续未就绪')
                return
            self.session.status = '检测到启动前已在战斗中，等待当前战斗结束后接续冒险；F12 可停止'
            return
        self.startup_battle_since = None
        bridge = self.bridge
        guarded = self.room_only and not self.current_lobby_only and bridge.recover_idle_rpg_close is not None
        with bridge.lock if guarded else nullcontext():
            if self._idle_rpg_recovery is not None:
                return
            pending = self.session.pending
            awaiting_join = pending is not None and pending[0] in JOIN_REQUESTS
            reuse_during_loading = (self.recovery.page in ('client_loading', 'returning')
                                    and self.session.reusing_battle_team)
            if (not awaiting_join and not reuse_during_loading
                    and self._rpg_channel_grace is None):
                if (self.auto_restart or self._can_restart_workflow) and self.recovery.stalled(now, self.stall_seconds):
                    self._restart_game('客户端持续停在加载、返回大厅或未响应状态')
                    return
                if self.recovery.page in ('client_loading', 'client_unresponsive'):
                    if not self._recover_stalled_workflow_client(now):
                        self.session.status = (f'检测到客户端加载/未响应，等待恢复；卡住 {self.stall_seconds} 秒后自动重启'
                                               if self.auto_restart else '客户端加载/未响应，已暂停进房；F12 停止后可重新启动')
                    return
        if (self.session.phase == 'occupied' and (self.session.entered_at is not None or self.session.ended)
                and self.bridge.pid is not None):
            battle_pid = self.battle_exit.find_battle(self.bridge.pid)
            if self._battle_disconnected(now):
                return
            ended = (self._observed_battle_ended()
                     or self.session.battle_loaded and self._battle_absence_confirmed(battle_pid))
            if not ended and now - self.last_roster_probe >= 1:
                self.last_roster_probe = now
                self._observe_battle(self.battle_exit.watch)
            if ended or self._observed_battle_ended():
                self.session.confirm_battle_process_end()
                self.battle_exit.close()
                return  # Apply the post-battle refresh and readiness checks on the next tick.
            else:
                if self.current_lobby_only:
                    if battle_pid is not None:
                        self._advance_battle_navigation(now, battle_pid)
                else:
                    self.session.update_peer_levels(self.battle_exit.roster(), now,
                                                    activity=self.battle_exit.roster_activity,
                                                    vips=self.battle_exit.vip_roster())
                    self.session.update_leader(self.battle_exit.leader(), now)
                if self.session.loading_expired(now, self.stall_seconds):
                    request = self._recover_battle_loading(now, battle_pid, timeout=self.stall_seconds)
                    if request is not None:
                        self.last_exit_probe = now
                        self._send(*request)
        elif self.session.phase not in ('occupied', 'exiting') and self.battle_exit.process is not None:
            self.battle_exit.close()
        if self._rpg_channel_grace is not None:
            return  # 频道尚未恢复：继续观察战斗，但本轮不发送任何冒险频道请求
        def ordinary_poll_allowed():
            return (self.bridge is bridge and self._idle_rpg_recovery is None
                    and self.workflow_restart_reason is None)

        post_options = {'before_post': ordinary_poll_allowed} if guarded else {}

        def read_lobby(role, name, params):
            if not guarded:
                self._send(role, name, params)
                return
            with bridge.lock:
                socket = bridge.master_socket if role == 'master' else bridge.rpg_socket
                if socket is None or not ordinary_poll_allowed():
                    return
                target = bridge._send_target(socket)
            try:
                bridge.send(role, name, params, self.activity_stop, expected_target=target, **post_options)
            except SendContextChanged:
                if ordinary_poll_allowed():
                    raise

        if bridge.session is None or not ordinary_poll_allowed():
            return
        if self.bridge.after_restart and not self.bridge.natural_login_seen:
            self.session.status = '等待新客户端正常登录完成，暂不发送账号或频道请求'
            return
        if self.bridge.master_socket != self.last_master_socket:
            self.last_master_socket = self.bridge.master_socket
            self.last_master = -1000.0
        if self.bridge.rpg_socket != self.last_rpg_socket:
            self.last_rpg_socket = self.bridge.rpg_socket
            self.last_rooms = -1000.0
            self.channel_waiting_since = None
        if self.session.phase in ('occupied', 'exiting', 'leaving_team') or self.session.pending is not None:
            request = self._next_room_request(now)
            if request is not None:
                if request[0] == 'battle':
                    self.last_exit_probe = now
                self._send(*request)
            elif not self.session.running:
                self._unconfirmed_request()
            return
        if not self.current_lobby_only and (not self.room_only or self.entry_after_restart):
            self.failure_stage = '关闭登录资讯、活动和聊天遮挡并进入冒险板块'
            ready = self.entry.step(self.recovery, self.activity_stop, now)
            if not ordinary_poll_allowed():
                return
            if not ready:
                self.session.status = self.entry.status
                return
        if (self.bridge.rpg_socket is not None and now - self.last_rooms >= self._refresh_interval(now)
                and (not self.bridge.after_restart or self.bridge.rpg_authenticated)):
            read_lobby('rpg', 'getRpgRoomList', [])
            with bridge.lock if guarded else nullcontext():
                if not ordinary_poll_allowed():
                    return
                self.last_rooms = now
        if self.bridge.master_socket is None:
            bridge.probe_master(self.activity_stop, **post_options)
            if not ordinary_poll_allowed():
                return
            self.session.status = ('已收到冒险频道通信，正在等待账号连接的可识别消息'
                                   if self.bridge.rpg_socket is not None else
                                   '已挂接游戏大厅，正在等待账号和冒险频道通信')
            return
        # Login data is observed passively: requesting it again runs the game's
        # LOGIN_SUCCESS/LOGIN_FAIL flow, rather than just refreshing a snapshot.
        if now - self.last_master >= (1 if self.session.player is None else self._refresh_interval(now)):
            if guarded:
                self._query_lobby_account(read_lobby)
            else:
                self._query_lobby_account()
            with bridge.lock if guarded else nullcontext():
                if not ordinary_poll_allowed():
                    return
                self.last_master = now
        if self.bridge.rpg_socket is None:
            bridge.probe_rpg(self.activity_stop, **post_options)
            if not ordinary_poll_allowed():
                return
            # A raw channel request does not switch the client's local game mode.
            if (not self.current_lobby_only and self.session.player is not None and self.session.guild is not None
                    and self.entry.step(self.recovery, self.activity_stop, now)):
                bridge.enter_adventure(self.activity_stop, **post_options)
            if not ordinary_poll_allowed():
                return
            if not self._recover_missing_adventure_channel(now):
                if self.current_lobby_only:
                    self.session.status = '等待游戏自己的冒险频道及房间列表'
                elif self.room_only:
                    self.session.status = '正在同步冒险频道连接及房间列表'
                else:
                    self.session.status = '已进入本地冒险板块，等待游戏自己的频道连接及房间列表'
            return
        if self.bridge.after_restart and not self.bridge.rpg_authenticated:
            self.session.status = '等待新客户端冒险登录确认，暂不查询房间或进房'
            return
        with bridge.lock if guarded else nullcontext():
            if not ordinary_poll_allowed():
                return
            if self.recovery.waiting_until is not None:
                if ((self.room_only or self.current_lobby_only or reuse_during_loading
                     or self.recovery.page in ('adventure', 'minimized'))
                        and self.session.rooms_ready
                        and self.session.player is not None and self.session.guild is not None):
                    self.recovery.waiting_until = None
                else:
                    self.session.status = ('正在同步账号、战队和房间信息' if self.room_only or self.current_lobby_only else
                                           '等待新客户端完成登录和冒险连接恢复，暂不进房')
                    return
        request = self._next_room_request(now)
        if request is not None:
            if self.stop_event.is_set():
                return
            self._send(*request)

    def run(self):
        network_token = active_network_watch.set(None)
        try:
            while True:
                now = time.monotonic()
                with self.lifecycle_lock:
                    if self.stop_event.is_set():
                        if self.stop_without_return_requested:
                            with self.session.lock:
                                self._finish_stop_without_return()
                            if not self.restore_pending:
                                break
                        else:
                            with self.session.lock:
                                if self.session.running or self.restart_requested is not None:
                                    self._finish_stop()
                    generation = self.generation
                    candidate = self.restart_requested
                    # Snapshot the workflow scope together with its request.
                    active_network_watch.set(self.network_watch)
                if self.closed.is_set() and not self.restore_pending:
                    break
                backoff = 0.25
                try:
                    # The private desktop has its own key listener. Consume its
                    # pause/resume and emergency stop even while this worker waits.
                    self._poll_display_events()
                    if self.restore_pending:
                        self._restore_lobby(now)
                        self.closed.wait(backoff) if not self.closed.is_set() else time.sleep(backoff)
                        continue
                    self._sync_pause()
                    if self.workflow_restart_reason is not None:
                        break
                    if not self.paused and candidate is not None:
                        self._begin_start(candidate)
                        continue
                    if (not self.paused and self.session.running and self.bridge.session is None
                            and self._postbattle_detach is None and self._postbattle_resync_until is None
                            and now - self.last_attach >= 2):
                        self.last_attach = now
                        self.recovery.poll_startup_scaling_warning(self._startup_warning_interrupted)
                        pids = [process.pid for process in game_processes({'airlobbypreloader.exe'})]
                        if len(pids) == 1:
                            self.failure_stage = '挂接新游戏大厅'
                            self._attach_waiting_lobby(pids[0])
                        elif len(pids) > 1:
                            self.session.status = '检测到多个游戏大厅，请只保留要挂机的一个'
                        else:
                            self.session.status = '等待游戏大厅启动并登录'
                            root, directory = self.recovery.root, self.recovery.directory
                            if (self.room_only and root is not None and directory is not None
                                    and check_flash_crash(self.stop_event, game_directory=directory,
                                                          root=root) == 'crashed'):
                                self._sync_pause()
                                with self.lifecycle_lock:
                                    if (generation == self.generation and not self.paused
                                            and not any(game_processes({'airlobbypreloader.exe'}))):
                                        self._restart_game('已确认 FlashPlayer 崩溃，游戏大厅无法连接')
                                        continue
                    self.failure_stage = '同步大厅、冒险及房间状态'
                    self.tick(now)
                    self.tick_error_since = None
                except InterruptedError:
                    if generation == self.generation:
                        self.recovery.waiting_until = None
                        self.recovery.record_page('unknown', time.monotonic())
                except BattleProcessPending as exc:
                    if (self.private_desktop and not isinstance(exc, _PrivateLauncherPreparationPending)
                            and (self._private_battle is None or self._private_battle.attempt is None)):
                        self.session.status = f'等待原有战斗端状态明确，再启动私有桌面战斗：{exc}'
                        self.closed.wait(1.0)
                        continue
                    if generation == self.generation and self._note_tick_error(exc, generation):
                        break
                    backoff = 1.0
                except (RuntimeError, ValueError) as exc:
                    with self.lifecycle_lock:
                        if generation == self.generation:
                            detail = f'失败步骤：{self.failure_stage}；检测结果：{exc}'
                            run_state = self.session.run_state
                            startup_attach_failed = (self.room_only and not self._lobby_attachment_confirmed
                                                     and run_state is not None
                                                     and isinstance(exc, LobbyAttachTransportError))
                            if startup_attach_failed:
                                if self.stop_event.is_set() or self.closed.is_set():
                                    continue
                                self.workflow_lobby_attach_relaunch = bool(run_state.get('lobby_attach_replayed'))
                                run_state['lobby_attach_replayed'] = True
                            if self._can_restart_workflow and isinstance(exc, GameRuntimeFailure):
                                self._restart_game(detail)
                            else:
                                self.workflow_terminal_failure = (f'{detail}。影响：自动进房已停止；'
                                                                  '处理：检查上述步骤及客户端提示后重新启动。')
                                self.stop()
                                self.session.status = self.workflow_terminal_failure
                                self._cleanup_message(self.session.status)
                except Exception as exc:
                    # An unexpected error in one polling round must not end the farm:
                    # the client state keeps changing, so record it and keep waiting.
                    if generation == self.generation and self._note_tick_error(exc, generation):
                        break
                    backoff = 1.0
                self.closed.wait(backoff)
        finally:
            active_network_watch.reset(network_token)
            self._release_game_resources()
