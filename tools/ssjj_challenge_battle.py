"""Local navigation and aiming bound to one verified SSJJ battle."""

from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
from importlib import import_module
import math
import shutil
from pathlib import Path
import struct
from threading import Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace

from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
from macroflow.execution.memory_plugin import import_plugin
from macroflow.execution.motion_geometry import AIM_PARTIAL_WAIT_SECONDS, AIM_RESPONSE_SECONDS, TargetLock
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.navigation_minimap import (
    navigation_overlay, navigation_scope, pause_navigation, update_suspended_pose,
)
from macroflow.execution.ssjj_battle_map import battle_map, battle_route_identity
from macroflow.execution.ssjj_navigation_maps import ZOMBIE_GEOMETRY_PATH, ZOMBIE_MAP_ID
from macroflow.execution.ssjj_navigation_planner import (
    GraphPath, compact_walk_leg, navigation_graph_bound, navigation_query, plan_dijkstra_rejoin, plan_graph_path, plan_navigation_path,
    query_walk_leg,
    require_navigation_algorithm,
)
from macroflow.execution.ssjj_rift_navigation import LocalPlanTimeout, NoCompleteRoute, OffMeshStart, plan_path
from macroflow.execution.ssjj_navigation import (
    NAVIGATION_AIM_DISTANCE, NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE, NavigationRouteDisplaced, Route, RouteActorDead,
    RouteContext, TurnFeedbackTimeout,
    WalkStalled, RouteBlocked, RouteCombatInterrupted,
    follow_navigation_route, navigation_aim_point, navigation_arrived, navigation_enemy_near,
    nearest_waypoint_indices, rounded_point,
)
from macroflow.input.wininput import activate_window, input_dispatcher, send_button, send_key, send_move_relative
from tools.ssjj_mojin_attack import (
    AIM_TOLERANCE, _AimTurn, _battle_status, _check_player_stop, _component, _player_checkpoint, _route_calibration,
    _resume_turn, _await_turn, _turn_tracks_point, aim_error, angle_delta, verify_input_files,
)


MAP_ID = ZOMBIE_MAP_ID
RACE_TYPE = 1001
POLL = 0.02
AIM_LEASE = 0.18
VK_E = 0x45
SKILL_KEY_HOLD = .05
SKILL_KEY_INTERVAL = 1.0
AIM_TURN_TIMEOUT = 0.4
AIM_PARTIAL_SETTLE = .06
AIM_PARTIAL_GRACE = .10
AIM_PARTIAL_JITTER = .05
AIM_MAX_CORRECTIONS = 3
ARRIVE = 30
GROUND_TOLERANCE = 12
RESPAWN_TIMEOUT = 20
TURN_RETRY_WAIT_SECONDS = 2
MEMORY_READ_ATTEMPTS = 5
MEMORY_RETRY_PAUSE = .1
ROOT = Path(__file__).resolve().parents[1]
NAVMESH = ROOT / ".deps/ssjj-navmesh/47.navmesh"
GEOMETRY = ROOT / ZOMBIE_GEOMETRY_PATH
QUERY = ROOT / "tools/ssjj_navmesh/query.mjs"


class ChallengeStopped(RuntimeError):
    """Input is no longer tied to the confirmed playable battle."""


class ChallengeBattleSettled(ChallengeStopped):
    """The verified current challenge round has reached settlement."""


class _CursorUnlocked(ChallengeStopped):
    """The current round is still active, but inputs must wait."""


@dataclass(frozen=True)
class CombatObservation:
    frame: tuple
    sampled_at: float

    @property
    def tick(self):
        return self.frame[0]


class _NearbyCombat(RouteCombatInterrupted):
    """Yield the movement context before aiming at a nearby monster."""

    def __init__(self, observation):
        super().__init__('附近出现怪物')
        self.observation = observation
        self.tick = observation.tick


class _MapTargetChanged(Exception):
    """Leave the current walk before validating a newly selected destination."""


class _GoalReached(Exception):
    def __init__(self, sample):
        self.sample = sample


class _StationDisplaced(Exception):
    def __init__(self, sample):
        self.sample = sample


class _MemoryReadFailed(ChallengeStopped):
    """A transient memory read did not recover within the retry budget."""


def _retry_memory_read(label, operation, errors, *, attempts=MEMORY_READ_ATTEMPTS,
                       pause=MEMORY_RETRY_PAUSE, propagate=()):
    """Retry transient memory reads without hiding deliberate stop conditions.

    Lobby/round transitions briefly invalidate entity and component pointers.
    Challenge navigation reads those pointers directly (through `active` and
    `input_guard`), unlike route telemetry which already goes through
    `snapshot_stable`. One invalid frame used to end the whole script with a
    bare "无效的游戏内存范围"; retry the read, then report it with context.
    """
    errors = tuple(error for error in errors if isinstance(error, type))
    if not errors:
        return operation()
    last = None
    for attempt in range(max(1, attempts)):
        try:
            return operation()
        except propagate:
            raise
        except errors as error:
            last = error
            if attempt + 1 < attempts:
                sleep(pause)
    raise _MemoryReadFailed(
        f'{label}失败（已重试 {attempts} 次）：{last}'
    ) from last


def _focus_window(hwnd: int) -> bool:
    """Put keyboard focus on a battle child window, not just its host window."""
    if not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetFocus.argtypes = [wintypes.HWND]
        user32.SetFocus.restype = wintypes.HWND
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindowAsync.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        switch_to = getattr(user32, 'SwitchToThisWindow', None)
        if switch_to is not None:
            switch_to.argtypes = [wintypes.HWND, wintypes.BOOL]
            switch_to.restype = None
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        root = user32.GetAncestor(wintypes.HWND(hwnd), 2) or hwnd
        process_id = wintypes.DWORD()
        target_thread = user32.GetWindowThreadProcessId(wintypes.HWND(root), ctypes.byref(process_id))
        if not target_thread:
            return False
        foreground = int(user32.GetForegroundWindow() or 0)
        foreground_thread = 0
        if foreground and foreground != int(root):
            foreground_thread = user32.GetWindowThreadProcessId(
                wintypes.HWND(foreground), ctypes.byref(process_id))
        current_thread = kernel32.GetCurrentThreadId()
        attached = []
        for thread in (target_thread, foreground_thread):
            if thread and thread != current_thread and thread not in attached:
                if user32.AttachThreadInput(current_thread, thread, True):
                    attached.append(thread)
        try:
            if user32.IsIconic(wintypes.HWND(root)):
                user32.ShowWindowAsync(wintypes.HWND(root), 9)  # SW_RESTORE
            user32.BringWindowToTop(wintypes.HWND(root))
            user32.SetWindowPos(wintypes.HWND(root), wintypes.HWND(0), 0, 0, 0, 0, 0x43)
            user32.SetForegroundWindow(wintypes.HWND(root))
            user32.SetFocus(wintypes.HWND(hwnd))
            if switch_to is not None and int(user32.GetForegroundWindow() or 0) != int(root):
                switch_to(wintypes.HWND(root), True)
        finally:
            for thread in attached:
                user32.AttachThreadInput(current_thread, thread, False)
        sleep(.08)
        return int(user32.GetForegroundWindow() or 0) == int(root)
    except Exception:
        return False
    return True


def _battle_focus_target(session, top: int) -> int:
    """Prefer the largest visible battle child; fall back to the top window."""
    try:
        children = list(session.reader._battle_children(top))
    except Exception:
        return top
    if not children:
        return top

    def area(hwnd):
        rect = wintypes.RECT()
        try:
            if session.reader.user.GetWindowRect(int(hwnd), ctypes.byref(rect)):
                return max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        except Exception:
            pass
        return 0

    return max(children, key=area)


class _ChallengeActorDead(ChallengeStopped, RouteActorDead):
    """The current round remains active but the actor is dead."""


class _RouteConnectionRejected(ChallengeStopped):
    """The planned route does not connect the requested positions."""


def bind_route_session(reader, map_id, workspace):
    """Pin the existing reader to its current battle room for process input."""
    memory = import_plugin()
    pve = import_module(f'{memory.__name__}.ssjj_pve')
    session = _BattleSession(reader, pve, expected_process=workspace.process, map_id=map_id)
    session.active()
    session.combat_room = session.map_room

    def same_battle():
        session.active()
        return workspace.verify()

    return same_battle


def _private_input(session):
    channel = vars(session).get('process_input')
    if channel is None and vars(session).get('background_only') is True:
        raise ChallengeStopped('后台战斗进程输入通道已断开')
    return channel


def _session_target_lock(battle):
    owner = battle.playback_player if battle.playback_player is not None else battle.reader
    scope = battle.map_room
    stored = vars(owner).get('_ssjj_target_lock')
    if stored is None or stored[0] != scope:
        if stored is not None:
            stored[1].clear()
        owner._ssjj_target_lock = scope, TargetLock()
    return owner._ssjj_target_lock[1]

def _unconfirmed_route_turn(session, pending):
    channel = _private_input(session)
    return pending if channel is None or channel.turn_cancelled is not True else None


def _session_checkpoint(session, *, release=None):
    if _private_input(session) is None:
        return _player_checkpoint(session.playback_player, release=release)
    player = session.playback_player
    if player is None:
        return False
    if player.paused:
        session.process_input.release()
        if release is not None:
            release()
    _check_player_stop(player)
    paused = player.wait_while_paused()
    _check_player_stop(player)
    return bool(paused)


@contextmanager
def _route_input(session):
    private = _private_input(session)
    if private is None:
        with closing(_ChallengeRouteContext(session)) as context:
            yield context
    else:
        try:
            yield private
        finally:
            private.release()


def bind_route_combat(reader, context, map_id, *, player=None, deadline=math.inf):
    """Borrow an existing reader/input owner; do not open or dispose either one."""
    from macroflow.execution.ssjj_rift_input import _ProcessRoute

    memory = import_plugin()
    pve = import_module(f'{memory.__name__}.ssjj_pve')
    session = _BattleSession(reader, pve, player=player, map_id=map_id,
                             transient_errors=(memory.GameUnavailable, memory.SnapshotChanged))
    if isinstance(context, _ProcessRoute):
        session.process_input = context
    session.deadline = deadline
    session.active()
    session.combat_room = session.map_room
    return session


def _travel_fire(inputs, observation, radius, target_point):
    """Navigation owns movement and view; never wait for a turn or a clear room."""
    combat = vars(inputs.battle).get('native_combat')
    if observation is not None and (combat is None or combat.auto_fire):
        until = observation.sampled_at + AIM_LEASE
        if monotonic() < until:
            _, camera, angles, _, enemies, actor = observation.frame
            for enemy in enemies:
                if getattr(enemy, 'dead', False) or not navigation_enemy_near(actor, enemy, radius, include_boss=True):
                    continue
                point = navigation_aim_point(enemy, 'body' if target_point == 'center' else target_point)
                if point and math.dist(camera, point) > 1 and max(map(abs, aim_error(camera, angles, point))) <= AIM_TOLERANCE:
                    inputs.hold_fire(fresh_until=until)
                    return
    inputs.release_fire('赶路时没有对准有效目标')


@navigation_scope()
def follow_combat_route(context, route, *, session, on_progress=None, checkpoint=None,
                        can_fight=None, engage_distance=NAVIGATION_ENGAGE_DISTANCE,
                        aim_distance=NAVIGATION_AIM_DISTANCE, target_point='feet', follow=None,
                        moving_combat=False, **options):
    """Resume the same unfinished path after combat, with its authored indices intact."""
    from macroflow.execution.ssjj_navigation import follow_route
    if follow is None:
        follow = follow_route
    overlay = navigation_overlay()
    hwnd = getattr(session.reader, 'game_window', lambda: None)()
    overlay.plan(route, hwnd if type(hwnd) is int else None)

    index = options.pop('start_index', 0)
    travel_inputs = None
    travel_tick = None

    def progress(sample, next_index):
        nonlocal index, travel_tick
        if on_progress is not None:
            sample, next_index = on_progress(sample, next_index)
        index = min(next_index, len(route.points) - 1)
        if checkpoint is not None:
            checkpoint()
        if engage_distance is not None and (can_fight is None or can_fight(sample, next_index)):
            observation = session.nearby_frame(sample.position, engage_distance, target_point)
            if not moving_combat and observation is not None:
                raise _NearbyCombat(observation)
            if travel_inputs is not None:
                if observation is None or observation.frame[0] != travel_tick:
                    if observation is not None:
                        travel_tick = observation.frame[0]
                    radius = engage_distance if aim_distance is None else min(engage_distance, aim_distance)
                    _travel_fire(travel_inputs, observation, radius, target_point)
        elif travel_inputs is not None:
            travel_inputs.release_fire()
        return sample, next_index

    while True:
        try:
            if session.playback_player is not None:
                _session_checkpoint(session, release=context.release)
            session.input_guard()
            sample = session.player()
            overlay.track(sample, index, None)
            if moving_combat and engage_distance is not None and _private_input(session) is not None:
                travel_inputs = _AimInputs(session)
            try:
                progress(sample, index)
                return follow(context, route, reader=session.reader, start_index=index,
                              on_progress=progress, full_turns=True, overlay=overlay, **options)
            finally:
                if travel_inputs is not None:
                    travel_inputs.close()
                    if vars(session).get('native_aim_inputs') is travel_inputs:
                        del session.native_aim_inputs
        except _NearbyCombat as encounter:
            context.release()
            frame = encounter.observation.frame
            fresh = monotonic() - encounter.observation.sampled_at < AIM_LEASE
            marker = None

            def record_encounter(position, enemies):
                nonlocal marker
                if marker is not None:
                    return
                alive = sum(not getattr(enemy, 'dead', False)
                            and navigation_enemy_near(position, enemy, engage_distance,
                                include_boss=True)
                            for enemy in enemies)
                marker = overlay.engage(position, engage_distance, alive)
                if session.playback_player is not None:
                    xyz = ', '.join(f'{value:.2f}' for value in position)
                    coordinate = '触发坐标' if fresh else '确认坐标'
                    session.playback_player._log_event(
                        f'接战 {marker.number}：途中停步，原因：接战范围内发现活怪；'
                        f'{coordinate} ({xyz})，路点 {index + 1}/{len(route.points)}，'
                        f'接战距离 {engage_distance:g}，圈内活怪 {alive}。')

            if fresh:
                record_encounter(frame[5], frame[4])
            elif session.playback_player is not None:
                xyz = ', '.join(f'{value:.2f}' for value in overlay.frame.position)
                session.playback_player._log_event(
                    f'导航停步：怪物采样已超过攻击新鲜度，最后导航坐标 ({xyz})，'
                    f'路点 {index + 1}/{len(route.points)}，接战距离 {engage_distance:g}；'
                    '等待新鲜快照后再确认攻击。')
            pending = _unconfirmed_route_turn(session, encounter.pending_turn)
            previous_turn = {'navigation_turn': pending} if pending is not None else {}
            result = _aim(session, target_point=target_point, engage_distance=engage_distance, aim_distance=aim_distance,
                 initial_frame=encounter.observation.frame,
                 initial_sampled_at=encounter.observation.sampled_at, checkpoint=checkpoint,
                 on_route_encounter=record_encounter, **previous_turn)
            if result['navigation_handoff']:
                raise RouteBlocked('导航条件已变化，重新读取路线')
            if marker is not None and session.playback_player is not None:
                session.playback_player._log_event(
                    f'接战 {marker.number} 结束：范围内无怪，恢复原路段 '
                    f'{index + 1}/{len(route.points)}。')
            overlay.resume()
        except _CursorUnlocked:
            # A menu releases the old command; read a new pose before continuing.
            while True:
                if session.playback_player is not None:
                    _session_checkpoint(session, release=context.release)
                if checkpoint is not None:
                    checkpoint()
                try:
                    session.input_guard()
                    session.player()
                except _CursorUnlocked:
                    sleep(POLL)
                else:
                    break


class ChallengeBattle:
    """Bind the current map and race for local development. F12 stops actions."""

    def __init__(self, *, wait_focus=20, dry_run=False, expected_process=None, player=None,
                 map_id=MAP_ID, race_type=None, background_only=False):
        if type(wait_focus) not in (int, float) or not 0 <= wait_focus <= 60:
            raise ValueError('等待战斗窗口焦点的时间须为 0 至 60 秒')
        if type(dry_run) is not bool:
            raise ValueError('dry_run 须为布尔值')
        if map_id is not None and (type(map_id) is not int or map_id <= 0):
            raise ValueError('导航地图编号须为正整数')
        if race_type is not None and (type(race_type) is not int or race_type < 0):
            raise ValueError('战斗模式编号无效')
        self.map_id = map_id
        self.race_type = race_type
        self.wait_focus = wait_focus
        self.dry_run = dry_run
        self.expected_process = expected_process
        self.player = player
        self.background_only = background_only
        self._session = None

    def __enter__(self):
        if self._session is not None:
            raise ChallengeStopped('战斗会话已打开')
        plugin = import_plugin()
        pve = import_module(f'{plugin.__name__}.ssjj_pve')
        transient = (plugin.GameUnavailable, plugin.SnapshotChanged)
        reader = _retry_memory_read('打开战斗内存', plugin.SSJJReader, transient)
        try:
            expected = self.expected_process
            if expected is not None and (reader.pid != expected.pid or not expected.is_running()):
                raise ChallengeStopped('战斗进程与已确认的房间不匹配')
            if self.map_id is None:
                self.map_id = reader.map_id()
                if type(self.map_id) is not int or self.map_id <= 0:
                    raise ChallengeStopped('未读取到当前战斗地图')
            self._session = _BattleSession(
                reader, pve, expected_process=expected, player=self.player, map_id=self.map_id, race_type=self.race_type,
                transient_errors=transient,
                focus_handler=lambda: self._acquire_focus(self._session),
            )
            self._session.active()
            if not self.dry_run:
                from macroflow.execution.ssjj_workspace_input import workspace_battle
                from macroflow.execution.background_policy import (
                    background_binding, player_no_focus,
                )
                battle_player = self.player or SimpleNamespace(paused=False, stop_event=Event(),
                    wait_while_paused=lambda: None, _trace=lambda *a, **k: None, _log_event=lambda *a: None)
                with background_binding(self.player, '挑战战斗'):
                    workspace = workspace_battle(reader.pid)
                if workspace is not None:
                    from macroflow.execution.ssjj_rift_input import open_workspace_input
                    room = self._session.map_room
                    def isolated():
                        self._session.active()
                        return self._session.map_room == room and workspace.verify()
                    with background_binding(self.player, '挑战战斗'):
                        self._session.process_input = open_workspace_input(
                            battle_player, reader, self.map_id, process=workspace.process,
                            background_check=isolated)
                elif self.background_only or player_no_focus(self.player):
                    # Normal-desktop battle: Mono in-process input needs no focus.
                    from macroflow.execution.ssjj_rift_input import open_desktop_input
                    with background_binding(self.player, '挑战战斗'):
                        self._session.process_input = open_desktop_input(
                            battle_player, reader, self.map_id)
                if self.background_only and _private_input(self._session) is None:
                    raise ChallengeStopped('后台战斗尚未绑定进程输入通道')
                self._session.background_only = self.background_only
                # Both the developer entry and a script action need real input
                # focus: challenge navigation checks foreground before every
                # move. Force the battle window forward even when Windows still
                # reports its launcher as foreground; the launcher can host the
                # Unity window without owning keyboard focus.
                if _private_input(self._session) is None:
                    self._acquire_focus(self._session, force=True)
                self._wait_for_telemetry(self._session)
        except BaseException:
            session, self._session = self._session, None
            try:
                if session is not None and _private_input(session) is not None:
                    session.process_input.close()
            finally:
                reader.close()
            raise
        return self

    def __exit__(self, *exc):
        session, self._session = self._session, None
        if session is not None:
            try:
                if _private_input(session) is not None:
                    session.process_input.close()
            finally:
                session.reader.close()

    def _active_session(self):
        if self._session is None:
            raise ChallengeStopped('请在 with ChallengeBattle() 代码块中调用')
        return self._session

    def verify_playable(self):
        """Require a live local player in this battle without sending input."""
        self._active_session().player()

    def _acquire_focus(self, session, *, force=False):
        if _private_input(session) is not None:
            session.process_input.require_foreground()
            return
        if desktop_key_down(VK_F12):
            raise ChallengeStopped('已指定停止')
        if session.has_focus() and not force:
            return
        focus_deadline = monotonic() + self.wait_focus
        hwnd = session.reader.game_window()
        if not session.owns_window(hwnd):
            raise ChallengeStopped('找不到当前对局的战斗端窗口')
        session.active()
        if desktop_key_down(VK_F12):
            raise ChallengeStopped('已指定停止')
        target = _battle_focus_target(session, hwnd)
        activate_window(hwnd)
        _focus_window(target)
        next_attempt = monotonic() + .5
        while not session.has_focus():
            if desktop_key_down(VK_F12):
                raise ChallengeStopped('已指定停止')
            now = monotonic()
            if now >= focus_deadline:
                foreground = int(session.reader.user.GetForegroundWindow() or 0)
                raise ChallengeStopped(
                    f'无法自动将战斗端切到前台（当前前台 HWND={foreground}，'
                    f'目标 HWND={hwnd}），停止输入'
                )
            if now >= next_attempt:
                # SetForegroundWindow can be refused while another app owns the
                # foreground lock; retry until the configured wait expires.
                target = _battle_focus_target(session, hwnd)
                activate_window(hwnd)
                _focus_window(target)
                next_attempt = now + .5
            sleep(.05)
        player = getattr(session, 'playback_player', None)
        log = getattr(player, '_log_event', None)
        if callable(log):
            log('已将战斗端切到前台。')

    def _wait_for_telemetry(self, session, timeout=10):
        """Wait until the game publishes fresh telemetry after entering.

        The battle window can be reported foreground while its Unity loop is
        still resuming after activation. Starting the route on a frozen
        client_time raises "角色状态快照未更新" one second later, so wait for
        two advancing snapshots and reassert focus if the tick stalls.
        """
        deadline = monotonic() + timeout
        previous = None
        next_focus = monotonic() + 1
        while monotonic() < deadline:
            if desktop_key_down(VK_F12):
                raise ChallengeStopped('已指定停止')
            player = getattr(session, 'playback_player', None)
            stop_event = getattr(player, 'stop_event', None)
            if isinstance(stop_event, Event) and stop_event.is_set():
                raise ChallengeStopped('已停止')
            try:
                sample = session.player()
            except _ChallengeActorDead:
                raise
            except ChallengeStopped:
                # The round can still be settling right after the focus
                # switch; wait for a fresh snapshot instead of ending.
                sleep(.1)
                continue
            except Exception:
                sleep(.1)
                continue
            if previous is not None and sample.client_time != previous:
                return
            previous = sample.client_time
            if monotonic() >= next_focus:
                if self.background_only:
                    _private_input(session).require_foreground()
                else:
                    self._acquire_focus(session, force=True)
                next_focus = monotonic() + 2
            sleep(.1)
        raise ChallengeStopped('进入对局后角色状态一直未更新，请确认游戏没有暂停或最小化')

    def _prepare(self, session, seconds):
        session.deadline = monotonic() + seconds
        session.input_guard()

    def navigation_pose(self):
        """Read the current character pose in this bound battle."""
        return self._active_session().player()

    def navigate(self, x, y, z, *, algorithm="dijkstra"):
        """Plan and walk to a world position in this battle."""
        require_navigation_algorithm(algorithm)
        target = _validate_target((x, y, z))
        if algorithm == 'dijkstra':
            segment, = self.navigate_route([target], algorithm=algorithm)
            return {key: segment[key] for key in ('target', 'points', 'arrived', 'position')}
        result, _, _ = self._navigate_segment(self._active_session(), target, algorithm=algorithm)
        return result

    def navigate_route(self, points, *, allow_skip_first=False, allow_map_target=False, start_from_nearest=False,
                       replan_on_displacement=False, corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE,
                       engage_distance=NAVIGATION_ENGAGE_DISTANCE, aim_distance=NAVIGATION_AIM_DISTANCE,
                       target_point='feet', algorithm='dijkstra'):
        """Visit the route in order from the configured entry point."""
        require_navigation_algorithm(algorithm)
        targets = _validate_route_targets(points)
        session = self._active_session()
        choose_entry = bool(allow_skip_first) and len(targets) >= 3
        resume_nearest = start_from_nearest
        origin = None
        if not self.dry_run:
            session.combat_room = session.map_room
        try:
            while True:
                try:
                    return self._run_route(session, targets, choose_entry, origin,
                                           allow_map_target=allow_map_target and not self.dry_run,
                                           engage_distance=engage_distance, aim_distance=aim_distance,
                                           target_point=target_point,
                                           algorithm=algorithm, resume_nearest=resume_nearest,
                                           replan_on_displacement=replan_on_displacement,
                                           corridor_tolerance=corridor_tolerance)
                except _CursorUnlocked:
                    origin, respawned = self._wait_for_navigation_pose(session)
                    resume_nearest |= respawned
                except RouteActorDead as error:
                    if self.dry_run:
                        raise ChallengeStopped(str(error)) from error
                    origin = self._wait_for_respawn(session)
                    resume_nearest = True
        finally:
            session.combat_room = None
            session.deadline = None

    def navigate_and_fight(self, points, *, allow_map_target=True, start_from_nearest=False,
                           replan_on_displacement=False, corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE,
                           engage_distance=NAVIGATION_ENGAGE_DISTANCE, aim_distance=NAVIGATION_AIM_DISTANCE,
                           target_point='feet', algorithm='dijkstra', use_weapon_skill=False):
        """Reach the goal and return there to aim after a respawn or displacement."""
        require_navigation_algorithm(algorithm)
        targets = respawn_targets = _validate_route_targets(points)
        if self.dry_run:
            raise ChallengeStopped('仅规划模式不能发送导航和自瞄输入')
        session = self._active_session()
        session.combat_room = session.map_room
        origin = None
        resume_nearest = start_from_nearest
        try:
            map_scope = nullcontext()
            if allow_map_target:
                origin, respawned = self._wait_for_navigation_pose(session)
                resume_nearest |= respawned
                map_scope = self._route_map_scope(session, origin)
            with map_scope as map_route:
                while True:
                    try:
                        segments = self._run_route(session, targets, False, origin, map_route=map_route,
                                                   stop_at_goal=True, engage_distance=engage_distance,
                                                   aim_distance=aim_distance,
                                                   target_point=target_point, algorithm=algorithm,
                                                   resume_nearest=resume_nearest, respawn_targets=respawn_targets,
                                                   replan_on_displacement=replan_on_displacement,
                                                   corridor_tolerance=corridor_tolerance)
                        goal = segments[-1]['target']
                        targets = respawn_targets = [goal]
                        resume_nearest = False
                        self._prepare(session, math.inf)
                        points = segments[-1]['points']
                        station = points[-1] if isinstance(points, GraphPath) or len(points) > 1 else goal
                        _aim(session, target_point=target_point, use_weapon_skill=use_weapon_skill,
                             aim_distance=aim_distance, station=station, map_route=map_route,
                             station_algorithm=algorithm)
                    except RouteActorDead:
                        origin = self._wait_for_respawn(session)
                        targets, resume_nearest = respawn_targets, True
                    except (_MapTargetChanged, _StationDisplaced, _CursorUnlocked):
                        origin, respawned = self._wait_for_navigation_pose(session)
                        if respawned:
                            targets, resume_nearest = respawn_targets, True
        finally:
            session.combat_room = None
            session.deadline = None

    def _wait_for_navigation_pose(self, session):
        try:
            return self._wait_for_route_ready(session), False
        except RouteActorDead:
            return self._wait_for_respawn(session), True

    def _wait_for_route_ready(self, session, *, after_tick=None):
        if session.deadline is None:
            session.deadline = math.inf
        checkpoint = session.navigation_checkpoint if self.player is not None else session.input_guard
        while True:
            try:
                checkpoint()
                sample = session.player()
                if sample.on_ground and (after_tick is None or sample.client_time > after_tick):
                    return sample
            except _CursorUnlocked:
                pass
            sleep(POLL)

    @contextmanager
    def _route_map_scope(self, session, origin):
        room = session.map_room
        identity = battle_route_identity(session.reader.pid, room)
        session.map_route_room = room
        try:
            with battle_map.route(self.map_id, origin, identity=identity) as map_route:
                yield map_route
        finally:
            session.map_route_room = None

    def _run_route(self, session, targets, choose_entry, origin, *, engage_distance, aim_distance, target_point,
                   allow_map_target=False, stop_at_goal=False, map_route=None, algorithm='dijkstra',
                   resume_nearest=False, respawn_targets=None, replan_on_displacement=False,
                   corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE):
        replan_on_displacement |= algorithm == 'dijkstra'
        if len(targets) == 1 and not (allow_map_target or stop_at_goal or replan_on_displacement):
            try:
                segment, start, end = self._navigate_segment(session, targets[0], engage_distance=engage_distance,
                                                              aim_distance=aim_distance,
                                                              target_point=target_point, algorithm=algorithm)
            except RouteActorDead as error:
                raise _ChallengeActorDead(f'第 1 段：{error}') from error
            except (ChallengeBattleSettled, _CursorUnlocked):
                raise
            except (RuntimeError, ValueError, OSError) as error:
                raise ChallengeStopped(f'第 1 段：{error}') from error
            return [{**segment, 'start': start, 'end': end.position}]

        def preview_checkpoint():
            if desktop_key_down(VK_F12):
                raise ChallengeStopped('已指定停止')
            session.active()

        checkpoint = session.navigation_checkpoint if self.player is not None else session.input_guard
        if self.dry_run:
            checkpoint = preview_checkpoint if choose_entry else session.active
        try:
            if not self.dry_run:
                self._prepare(session, math.inf if stop_at_goal else 45 * len(targets))
            checkpoint()
            origin = origin if origin is not None else session.player()
            if stop_at_goal and not origin.on_ground:
                origin = self._wait_for_route_ready(session)
            planned = None
            if (algorithm == 'astar' and len(targets) == 1 and origin.on_ground
                    and navigation_arrived(origin.position, targets[-1])):
                arrived = {'target': targets[-1], 'points': [origin.position], 'arrived': True,
                           'position': origin.position, 'start': origin.position, 'end': origin.position}
                if map_route is None or not map_route.pending():
                    if map_route is not None:
                        map_route.observe(origin, plan=arrived['points'], target=arrived['target'])
                    return [arrived]
                planned = [{**arrived, 'segment': len(targets)}]
            if (stop_at_goal and planned is None
                    and not navigation_arrived(origin.position, targets[-1], algorithm=algorithm)):
                origin = self._clear_nearby_before_plan(session, origin, engage_distance, aim_distance,
                                                        target_point, algorithm)
            with (self._route_map_scope(session, origin) if allow_map_target else nullcontext(map_route)) as map_route:
                if planned is None:
                    planned = self._plan_route(targets, origin, checkpoint,
                                               allow_skip_first=choose_entry and len(targets) >= 3,
                                               algorithm=algorithm, resume_nearest=resume_nearest)
                segments = planned if self.dry_run else self._walk_route(
                    session, origin, planned, checkpoint, map_route=map_route, stop_at_goal=stop_at_goal,
                    engage_distance=engage_distance, aim_distance=aim_distance, target_point=target_point,
                    algorithm=algorithm,
                    respawn_targets=targets if respawn_targets is None else respawn_targets,
                    replan_on_displacement=replan_on_displacement, corridor_tolerance=corridor_tolerance)
            if not choose_entry:
                for segment in segments:
                    del segment['segment']
            return segments
        finally:
            session.deadline = None

    def _plan_bound_leg(self, start, target, checkpoint, *, algorithm, blocked_walks=(), query=None):
        options = {'algorithm': algorithm}
        if self.map_id != MAP_ID:
            options['map_id'] = self.map_id
        if blocked_walks:
            options['blocked_walks'] = blocked_walks
        if query is not None:
            options['query'] = query
        return _plan_leg(start, target, checkpoint, **options)

    def _plan_route(self, targets, origin, checkpoint, *, first=1, allow_skip_first=False, algorithm="dijkstra",
                    resume_nearest=False, blocked_walks=()):
        if not origin.on_ground:
            raise ChallengeStopped('请在存活且落地后开始导航')
        share_query = len(targets) > 1 and not (self.map_id == MAP_ID and algorithm == 'astar')
        scope = navigation_query(self.map_id, checkpoint, root=ROOT) if share_query else nullcontext(None)
        with scope as query:
            failures = []
            entries = nearest_waypoint_indices(targets, origin.position) if resume_nearest else range(1 + allow_skip_first)
            for skip in entries:
                position = origin.position
                segments = []
                for number, target in enumerate(targets[skip:], start=first + skip):
                    try:
                        checkpoint()
                        options = {'blocked_walks': blocked_walks} if blocked_walks else {}
                        if query is not None:
                            options['query'] = query
                        points = self._plan_bound_leg(position, target, checkpoint, algorithm=algorithm, **options)
                    except (NoCompleteRoute, OffMeshStart, _RouteConnectionRejected) as error:
                        if not (allow_skip_first or resume_nearest):
                            raise ChallengeStopped(f'第 {number} 段：{error}') from error
                        failures.append(f'接入点 {first + skip} 第 {number} 段：{error}')
                        break
                    except (RouteActorDead, ChallengeStopped):
                        raise
                    except (RuntimeError, ValueError, OSError) as error:
                        raise ChallengeStopped(f'第 {number} 段：{error}') from error
                    # The planner checks the first edge from the requested start.
                    # Keep that exact seam when the query snaps its first sample.
                    points[0] = position
                    segments.append({'segment': number, 'target': target, 'points': points, 'start': position,
                                     'end': points[-1], 'position': position, 'arrived': len(points) == 1})
                    position = points[-1]
                else:
                    checkpoint()
                    return segments
            checkpoint()
            raise ChallengeStopped('没有可接入且能走到终点的路线：' + '；'.join(failures))

    @navigation_scope()
    def _walk_route(self, session, origin, planned, checkpoint, *, engage_distance, aim_distance, target_point,
                    respawn_targets, map_route=None, stop_at_goal=False, algorithm="dijkstra",
                    replan_on_displacement=False, corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE):
        completed = []
        turn_retried = False
        blocked_walks = []
        while True:
            points = [origin.position]
            end_indices = []
            for segment in planned:
                points.extend(segment['points'][1:])
                end_indices.append(len(points) - 1)
            next_segment = 0
            if map_route is not None:
                map_route.observe(origin, plan=points, target=planned[-1]['target'])

            def record_passages(sample, index):
                nonlocal next_segment
                while next_segment < len(planned) and end_indices[next_segment] < index:
                    segment = planned[next_segment]
                    if not navigation_arrived(sample.position, segment['points'][-1], algorithm=algorithm):
                        raise ChallengeStopped('未确认角色通过指定路点')
                    completed.append({**segment, 'end': sample.position, 'position': sample.position, 'arrived': True})
                    next_segment += 1
                return sample, index

            def retarget(sample, target, path):
                nonlocal planned, end_indices, next_segment
                number = planned[-1]['segment']
                points[:] = path
                planned = [{'segment': number, 'target': target, 'points': path,
                            'start': sample.position, 'end': path[-1], 'position': sample.position,
                            'arrived': len(path) == 1}]
                end_indices, next_segment = [len(path) - 1], 0
                respawn_targets[:] = [target]

            try:
                already_arrived = (len(planned) == 1 and len(points) <= 2
                                   and navigation_arrived(origin.position, points[-1], algorithm=algorithm))
                if not already_arrived and len(points) > 1:
                    options = {'blocked_walks': tuple(blocked_walks)} if blocked_walks else {}
                    if map_route is not None and len(planned) == 1 and replan_on_displacement:
                        options['on_retarget'] = retarget
                    end = self._follow_segment(session, origin, Route(self.map_id, points, allow_long_segments=True),
                                               points[-1], require_stable=turn_retried, on_progress=record_passages,
                                               required_indices=frozenset(end_indices[:-1]), map_route=map_route,
                                               stop_at_goal=stop_at_goal and len(planned) == 1,
                                               engage_distance=engage_distance, target_point=target_point, algorithm=algorithm,
                                               replan_on_displacement=replan_on_displacement,
                                               corridor_tolerance=corridor_tolerance, **options)
                else:
                    end = session.player() if map_route is not None else origin
                checkpoint()
                if end_indices[next_segment] != len(points) - 1:
                    raise ChallengeStopped('未取得经过指定路点的角色快照')
                if map_route is not None:
                    map_route.observe(end)
                    if map_route.pending():
                        observation = (session.nearby_frame(end.position, engage_distance, target_point)
                                       if engage_distance is not None else None)
                        if observation is not None:
                            raise _NearbyCombat(observation)
                        raise _MapTargetChanged
                record_passages(end, len(points))
                return completed
            except _GoalReached as arrived:
                position = arrived.sample.position
                return [*completed, {**planned[-1], 'end': position, 'position': position, 'arrived': True}]
            except ChallengeBattleSettled:
                raise
            except RouteActorDead as error:
                number = planned[next_segment]['segment']
                raise _ChallengeActorDead(f'第 {number} 段：{error}') from error
            except (_NearbyCombat, TurnFeedbackTimeout, _MapTargetChanged, _CursorUnlocked,
                    NavigationRouteDisplaced, WalkStalled) as error:
                stalled = isinstance(error, WalkStalled)
                if stalled:
                    if not replan_on_displacement or error.segment in blocked_walks or len(blocked_walks) >= 8:
                        raise ChallengeStopped(str(error)) from error
                    blocked_walks.append(error.segment)
                replan_final = stalled or isinstance(error, NavigationRouteDisplaced)
                resume_at = len(planned) - 1 if replan_final else next_segment
                number = planned[resume_at]['segment']
                if isinstance(error, TurnFeedbackTimeout):
                    if turn_retried and not stop_at_goal:
                        raise ChallengeStopped(f'第 {number} 段：{error}') from error
                    turn_retried = True
                try:
                    if isinstance(error, _NearbyCombat):
                        self._fight_nearby(session, error.observation, engage_distance, aim_distance, target_point, algorithm,
                                           pending_turn=error.pending_turn)
                    if replan_final:
                        if self.player is not None:
                            label = '角色卡住' if stalled else '角色已偏离路线'
                            self.player._log_event(f'{label}，重新规划到指定坐标。')
                        origin = self._wait_for_route_ready(session, after_tick=error.client_time)
                        origin = self._clear_nearby_before_plan(session, origin, engage_distance, aim_distance,
                                                                target_point, algorithm)
                        if self.player is not None:
                            self.player._trace(f'导航重规划：{error}，算法 {algorithm}，第 {number} 段，'
                                               f'当前位置 {tuple(round(v, 2) for v in origin.position)}，'
                                               f'目标 {planned[resume_at]["target"]}，走廊 {corridor_tolerance:g}。',
                                               module_detail=True)
                        update_suspended_pose(origin.position, getattr(origin, 'yaw', None))
                        turn_retried = False
                    elif isinstance(error, _CursorUnlocked):
                        origin = self._wait_for_route_ready(session)
                    else:
                        try:
                            origin = self._wait_for_stable_pose(session, renew_on_fresh=stop_at_goal)
                        except _CursorUnlocked:
                            origin = self._wait_for_route_ready(session)
                except RouteActorDead as retry_error:
                    raise _ChallengeActorDead(f'第 {number} 段：{retry_error}') from retry_error
                except (ChallengeBattleSettled, _CursorUnlocked):
                    raise
                except (RuntimeError, ValueError, OSError) as retry_error:
                    raise ChallengeStopped(f'第 {number} 段：{retry_error}') from retry_error
                remaining = [segment['target'] for segment in planned[resume_at:]]
                options = {'blocked_walks': tuple(blocked_walks)} if blocked_walks else {}
                if map_route is not None and (target := map_route.take_target()) is not None:
                    try:
                        path = self._plan_bound_leg(origin.position, target, checkpoint, algorithm=algorithm, **options)
                    except (NoCompleteRoute, OffMeshStart, _RouteConnectionRejected):
                        map_route.report('选定落点无法到达，继续原路线')
                    else:
                        path[0] = origin.position
                        planned = [{'segment': number, 'target': target, 'points': path,
                                    'start': origin.position, 'end': path[-1], 'position': origin.position,
                                    'arrived': len(path) == 1}]
                        respawn_targets[:] = [target]
                        map_route.observe(origin, plan=path, target=target)
                        map_route.report('终点已更新')
                        turn_retried = False
                        continue
                if (stop_at_goal and len(remaining) == 1
                        and navigation_arrived(origin.position, planned[-1]['points'][-1], algorithm=algorithm)):
                    position = origin.position
                    return [*completed, {**planned[-1], 'end': position, 'position': position, 'arrived': True}]
                planned = self._plan_route(remaining, origin, checkpoint, first=number, algorithm=algorithm, **options)
            except (RuntimeError, ValueError, OSError) as error:
                number = planned[next_segment]['segment']
                raise ChallengeStopped(f'第 {number} 段：{error}') from error

    def _fight_nearby(self, session, observation, engage_distance, aim_distance, target_point, algorithm, *, pending_turn=None):
        if self.player is not None:
            self.player._trace(f'导航暂停：途中接战，算法 {algorithm}，接战距离 {engage_distance:g}，'
                               f'角色快照 {observation.tick}。', module_detail=True)
        pending = _unconfirmed_route_turn(session, pending_turn)
        previous_turn = {'navigation_turn': pending} if pending is not None else {}
        _aim(session, target_point=target_point, engage_distance=engage_distance, aim_distance=aim_distance,
             initial_frame=observation.frame, initial_sampled_at=observation.sampled_at, **previous_turn)

    def _clear_nearby_before_plan(self, session, origin, engage_distance, aim_distance, target_point, algorithm):
        observation = (session.nearby_frame(origin.position, engage_distance, target_point)
                       if engage_distance is not None else None)
        if observation is not None:
            self._fight_nearby(session, observation, engage_distance, aim_distance, target_point, algorithm)
            return self._wait_for_route_ready(session, after_tick=origin.client_time)
        return origin

    def _wait_for_respawn(self, session):
        session.deadline = monotonic() + RESPAWN_TIMEOUT
        try:
            while monotonic() < session.deadline:
                session.check_input_window()
                try:
                    sample = session.player()
                except RouteActorDead:
                    pass
                else:
                    if sample.on_ground:
                        session.check_input_window()
                        return sample
                sleep(.05)
            raise ChallengeStopped('等待本局复活落地超时')
        finally:
            session.deadline = None

    def _wait_for_stable_pose(self, session, *, renew_on_fresh=False):
        deadline = min(session.deadline, monotonic() + TURN_RETRY_WAIT_SECONDS)
        anchor = last_tick = None
        stable_ticks = 0
        while monotonic() < deadline:
            session.input_guard()
            sample = session.player()
            now = monotonic()
            if now >= deadline:
                break
            if last_tick is not None and sample.client_time < last_tick:
                raise ChallengeStopped('角色状态快照时间倒退，无法重试转向')
            if not sample.on_ground:
                anchor = None
            elif sample.client_time != last_tick:
                if vars(session).get('native_single_owner') is True and last_tick is not None:
                    session.input_guard()
                    return sample
                if renew_on_fresh:
                    deadline = min(session.deadline, now + TURN_RETRY_WAIT_SECONDS)
                if anchor is None or not _same_pose(anchor, sample):
                    anchor, stable_since, stable_ticks = sample, now, 0
                else:
                    stable_ticks += 1
                    if stable_ticks >= 2 and now - stable_since >= .05:
                        session.input_guard()
                        return sample
            last_tick = sample.client_time
            sleep(min(POLL, deadline - now))
        session.input_guard()
        raise TurnFeedbackTimeout('等待位置和视角稳定超时，无法重试转向')

    def _follow_segment(self, session, start, route, target, *, require_stable=False, on_progress=None,
                        required_indices=(), map_route=None, stop_at_goal=False,
                        engage_distance=NAVIGATION_ENGAGE_DISTANCE, replan_on_displacement=False, blocked_walks=(),
                        corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE,
                        algorithm='astar', on_retarget=None, target_point='feet'):
        ready = session.player()
        while ready.client_time == start.client_time:
            session.input_guard()
            sleep(POLL)
            ready = session.player()
        session.input_guard()

        def check_nearby(sample):
            observation = (session.nearby_frame(sample.position, engage_distance, target_point)
                           if engage_distance is not None else None)
            if observation is not None:
                raise _NearbyCombat(observation)

        def check_goal(sample):
            if stop_at_goal and navigation_arrived(sample.position, target, algorithm=algorithm):
                if map_route is None or not map_route.pending():
                    raise _GoalReached(sample)

        check_goal(ready)
        check_nearby(ready)
        if map_route is not None:
            map_route.observe(ready)
            if map_route.pending():
                raise _MapTargetChanged
        _check_start(start, ready, allow_rejoin=replan_on_displacement)
        if require_stable and not _same_pose(start, ready):
            raise TurnFeedbackTimeout('重新规划期间位置或视角发生变化，无法重试转向')
        def check_progress(sample, index):
            check_goal(sample)
            if on_progress is not None:
                sample, index = on_progress(sample, index)
            pending_target = map_route is not None and map_route.pending()
            if map_route is not None:
                session.active()
                map_route.observe(sample)
            check_nearby(sample)
            if pending_target and on_retarget is None:
                raise _MapTargetChanged
            return sample, index

        with _route_input(session) as context, ExitStack() as resources:
            options = {}
            if replan_on_displacement:
                query = resources.enter_context(navigation_query(self.map_id, context.checkpoint, root=ROOT))

                def check_rejoin(start, end):
                    try:
                        return query({'shortcut': (start, end), 'blockedWalk': blocked_walks}).get('clear') is True
                    except LocalPlanTimeout:
                        return False

                # Load the map and collision data before the first movement lease.
                check_rejoin(ready.position, ready.position)
                identity = (battle_route_identity(session.reader.pid, session.map_room)
                            if self.player is not None else None)
                owner = session if identity is None else self.player
                resources.enter_context(_route_calibration(context, owner, identity or session.map_room))
                options['check_rejoin'] = check_rejoin
                if algorithm == 'dijkstra':
                    def plan_rejoin(start, end):
                        try:
                            return plan_dijkstra_rejoin(query, self.map_id, start, end, blocked_walks=blocked_walks)
                        except (NoCompleteRoute, OffMeshStart, LocalPlanTimeout):
                            return None

                    options['plan_rejoin'] = plan_rejoin
                if on_retarget is not None:
                    def update_route(sample):
                        nonlocal target
                        if not map_route.pending() or not sample.on_ground:
                            return None
                        session.active()
                        check_nearby(sample)
                        candidate = map_route.take_target()
                        if candidate is None:
                            return None
                        try:
                            path = _plan_leg(sample.position, candidate, context.checkpoint,
                                             map_id=self.map_id, algorithm=algorithm,
                                             blocked_walks=blocked_walks, query=query)
                        except (NoCompleteRoute, OffMeshStart, _RouteConnectionRejected):
                            map_route.report('选定落点无法到达，继续原路线')
                            return None
                        if map_route.pending():
                            return None
                        target = candidate
                        on_retarget(sample, target, path)
                        map_route.observe(sample, plan=path, target=target)
                        map_route.report('终点已更新')
                        if len(path) == 1:
                            raise _GoalReached(sample)
                        return Route(self.map_id, path, allow_long_segments=True)

                    options['update_route'] = update_route
            return follow_navigation_route(context, route, reader=session.reader, planar_arrival=True,
                                    full_turns=True, continuous_walk=True, pace_steep_descents=False,
                                    follow_corners_in_motion=True, advance_past_corners=True,
                                    on_progress=check_progress, required_indices=required_indices,
                                    planar_arrival_algorithm=algorithm,
                                    replan_on_displacement=replan_on_displacement,
                                    corridor_tolerance=corridor_tolerance, **options)

    @navigation_scope()
    def _navigate_segment(self, session, target, *, engage_distance=NAVIGATION_ENGAGE_DISTANCE, aim_distance=NAVIGATION_AIM_DISTANCE,
                          target_point='feet', algorithm='dijkstra'):
        checkpoint = session.navigation_checkpoint if self.player is not None else session.input_guard
        if self.dry_run:
            checkpoint = session.active
        try:
            if not self.dry_run:
                self._prepare(session, 45)
            start = session.player()
            if not start.on_ground:
                raise ChallengeStopped('请在存活且落地后开始导航')
            origin = start
            turn_retried = False
            while True:
                points = self._plan_bound_leg(origin.position, target, checkpoint, algorithm=algorithm)
                if len(points) == 1 or (not self.dry_run and len(points) == 2
                                        and navigation_arrived(origin.position, points[-1], algorithm=algorithm)):
                    return ({'target': target, 'points': points, 'arrived': True, 'position': origin.position},
                            start.position, origin)
                route = Route(self.map_id, points, allow_long_segments=True)
                if self.dry_run:
                    session.active()
                    return ({'target': target, 'points': route.points, 'arrived': False, 'position': start.position},
                            start.position, SimpleNamespace(position=route.points[-1], on_ground=True))
                try:
                    end = self._follow_segment(session, origin, route, route.points[-1], require_stable=turn_retried,
                                               engage_distance=engage_distance, target_point=target_point, algorithm=algorithm)
                except _NearbyCombat as error:
                    self._fight_nearby(session, error.observation, engage_distance, aim_distance, target_point, algorithm,
                                       pending_turn=error.pending_turn)
                except TurnFeedbackTimeout:
                    if turn_retried:
                        raise
                    turn_retried = True
                else:
                    points = route.points
                    break
                origin = self._wait_for_stable_pose(session)
            if not navigation_arrived(end.position, points[-1], algorithm=algorithm):
                raise ChallengeStopped('未确认角色到达指定路线终点')
            return ({'target': target, 'points': points, 'arrived': True, 'position': end.position},
                    start.position, end)
        finally:
            session.deadline = None

    def aim(self, *, seconds=8, target_point='feet', use_weapon_skill=False):
        """Hold fire while live targets remain. Zero runs until stopped."""
        if type(seconds) not in (int, float) or not 0 <= seconds <= 30:
            raise ValueError('自瞄时间须为 0 至 30 秒（0 表示持续运行）')
        if target_point not in ('head', 'feet', 'center'):
            raise ValueError('自瞄部位必须是怪物头部、身体或脚部')
        if type(use_weapon_skill) is not bool:
            raise ValueError('武器 E 技能设置必须是布尔值')
        if self.dry_run:
            raise ChallengeStopped('仅规划模式不能发送自瞄输入')
        session = self._active_session()
        session.combat_room = session.map_room
        try:
            session.deadline = monotonic() + (seconds or math.inf)
            return _aim(session, target_point, use_weapon_skill=use_weapon_skill)
        finally:
            session.combat_room = None
            session.deadline = None


def _validate_target(target):
    if not isinstance(target, (tuple, list)) or len(target) != 3 or any(
        type(value) not in (int, float) or not -1e8 < value < 1e8 for value in target
    ):
        raise ValueError('目标坐标须为三个有限数值')
    return rounded_point(target)


def _validate_route_targets(points):
    targets = []
    for number, point in enumerate(points, start=1):
        try:
            targets.append(_validate_target(point))
        except ValueError as error:
            raise ValueError(f'第 {number} 段：{error}') from error
    if not targets:
        raise ValueError('路线至少需要一个目标坐标')
    return targets


def _check_start(start, current, *, allow_rejoin=False):
    if current.client_time >= start.client_time and current.on_ground:
        if ((allow_rejoin and current.client_time > start.client_time)
                or math.dist(current.position, start.position) <= 12):
            return
    raise ChallengeStopped('人物位置已偏离原起点或未落地，请重新调用导航')


def _same_pose(first, second):
    return (math.dist(first.position, second.position) <= 1
            and abs(math.remainder(first.yaw - second.yaw, 360)) < .05
            and abs(math.remainder(first.pitch - second.pitch, 360)) < .05)


def _at_target(position, target, *, horizontal=ARRIVE):
    return math.dist(position[:2], target[:2]) <= horizontal and abs(position[2] - target[2]) <= GROUND_TOLERANCE


def _plan(start, target, checkpoint):
    node = shutil.which('node')
    if not node or not NAVMESH.is_file() or not (GEOMETRY / 'geometry.json').is_file():
        raise ChallengeStopped('缺少 Node.js、地图 47 的导航网格或地图碰撞导出')
    points, selected = plan_path(node, QUERY, NAVMESH, start, (target,), checkpoint=checkpoint,
                                 geometry_folder=GEOMETRY, grounded_start=True)
    if selected != target:
        raise ChallengeStopped('路线返回了不同的地图坐标')
    return points


def _plan_leg(start, target, checkpoint, *, algorithm="dijkstra", map_id=MAP_ID, blocked_walks=(), query=None):
    require_navigation_algorithm(algorithm)
    if algorithm == 'dijkstra' or navigation_graph_bound():
        if query is not None:
            return plan_graph_path(map_id, start, target, query, root=ROOT, blocked_walks=blocked_walks)
        with navigation_query(map_id, checkpoint, root=ROOT) as query:
            return plan_graph_path(map_id, start, target, query, root=ROOT, blocked_walks=blocked_walks)
    if start == target:
        return [start]
    if query is not None:
        reply = query_walk_leg(query, start, target, algorithm=algorithm, blocked_walks=blocked_walks)
        if reply.get('target') != list(target):
            raise _RouteConnectionRejected('路线返回了不同的地图坐标')
        points = Route(map_id, reply.get('points')).points
    elif blocked_walks:
        with navigation_query(map_id, checkpoint, root=ROOT) as query:
            reply = query_walk_leg(query, start, target, algorithm=algorithm, blocked_walks=blocked_walks)
        if reply.get('target') != list(target):
            raise _RouteConnectionRejected('路线返回了不同的地图坐标')
        points = Route(map_id, reply.get('points')).points
    else:
        if start == target:
            return [start]
        points = (_plan(start, target, checkpoint) if map_id == MAP_ID else
                  plan_navigation_path(map_id, start, target, checkpoint, algorithm='astar', root=ROOT))
    if len(points) == 1:
        return points
    points = Route(map_id, points).points
    first, last = points[0], points[-1]
    if math.dist(first[:2], start[:2]) > 2 or abs(first[2] - start[2]) > 15:
        raise _RouteConnectionRejected('路线没有连接当前落地点')
    if not _at_target(last, target, horizontal=8):
        raise _RouteConnectionRejected('路线没有连接指定坐标或楼层')
    # Compact from the exact start the caller will use for this leg.
    points[0] = start
    return compact_walk_leg(points)


def _int(reader, obj, field):
    return struct.unpack('<i', reader.read(reader.field(obj, field), 4))[0]


class _BattleSession:
    def __init__(self, reader, pve, *, expected_process=None, player=None, transient_errors=(),
                 focus_handler=None, map_id=MAP_ID, race_type=None):
        self.map_id = map_id
        self.race_type = race_type
        self.reader = reader
        self.pve = pve
        self.expected_process = expected_process
        self.playback_player = player
        self.transient_errors = tuple(transient_errors)
        self.focus_handler = focus_handler
        self.deadline = None
        self.map_route_room = None
        self.combat_room = None
        self._nearby_read_failures = 0
        self._bind()

    @property
    def map_room(self):
        return self.map_id, self.shared, self.room, self.game, self.data

    def _bind(self):
        self._retry_read('绑定挑战对局状态', self._bind_once)

    def _bind_once(self):
        reader, pve = self.reader, self.pve
        if reader.map_id() != self.map_id:
            raise ChallengeStopped('当前战斗地图不匹配')
        verify_input_files(reader.pid)
        self.shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
        self.shared = reader.ptr(self.shared_slot)
        self.room_slot = reader.field(self.shared, '<battleRoom>k__BackingField')
        self.room = reader.ptr(self.room_slot)
        entities, self.check_room = pve.context_entities(reader, self.shared, 'battleRoom')
        components = {k: v for entity in entities for k, v in pve.component_map(reader, entity).items()}
        self.game = components['GameStateComponent']
        self.result = components['GameOverComponent']
        self.room_data = components['RoomDataComponent']
        self.data_slot = reader.field(self.room_data, 'Data')
        self.data = reader.ptr(self.data_slot)
        race = _int(reader, self.data, '_raceType')
        if self.race_type is not None and race != self.race_type:
            raise ChallengeStopped('当前战斗模式与已绑定模式不匹配')
        self.race_type = race
        self.control, self.check_control = _component(reader, pve, self.shared, 'userCommand', 'InputComponent')
        self.camera, self.check_camera = _component(reader, pve, self.shared, 'worldCamera',
                                                     'CameraTransformComponent')
        settings_class = reader.find_class(reader.assembly, 'GameSetting', 'Assets.Sources.Config')
        self.config_slot = reader.static(settings_class) + reader.fields(settings_class)['_config']
        self.player_slot = reader.static(reader.ui) + reader.fields(reader.ui)['MyPlayerEntity']

    def _retry_read(self, label, operation, *, errors=None, propagate=()):
        return _retry_memory_read(
            label, operation,
            getattr(self, 'transient_errors', ()) if errors is None else errors,
            propagate=propagate,
        )

    def _with_rebind(self, label, operation, *, errors=None, propagate=()):
        """Retry, then rebind stale component pointers before giving up.

        A round transition can replace GameState/Input/RoomData components while
        the shared battle room stays the same. Repeating the read against the old
        component address never recovers, so refresh the bound pointers once.
        """
        for attempt in range(2):
            try:
                return self._retry_read(label, operation, errors=errors, propagate=propagate)
            except _MemoryReadFailed:
                if attempt:
                    raise
                self._bind()

    def active(self):
        self._with_rebind('读取挑战对局状态', self._active_once)

    def _active_once(self):
        r = self.reader
        combat_room = getattr(self, 'combat_room', None)
        if ((self.map_route_room is not None and self.map_route_room != self.map_room)
                or (combat_room is not None and combat_room != self.map_room)
                or (self.expected_process is not None and not self.expected_process.is_running())
                or r.map_id() != self.map_id or r.ptr(self.shared_slot) != self.shared
                or r.ptr(self.room_slot) != self.room or r.ptr(self.data_slot) != self.data
                or _int(r, self.data, '_raceType') != self.race_type
                or r.read(r.field(self.room_data, 'IsObserver'), 1) != b'\x00'):
            raise ChallengeStopped('当前挑战参战状态已结束或发生变化')
        self.check_room()
        playing, settled = _battle_status(r, self.game, self.result)
        if settled and combat_room is not None:
            raise ChallengeBattleSettled('当前挑战已确认结算')
        if not playing or settled:
            raise ChallengeStopped('当前挑战参战状态已结束或发生变化')
        self.check_control()
        self.check_camera()

    def owns_window(self, hwnd):
        r = self.reader
        return bool(hwnd and (r._window_pid(hwnd) == r.pid or r._battle_children(hwnd)))

    def has_focus(self):
        return self.owns_window(self.reader.user.GetForegroundWindow())

    def check_input_window(self):
        if self.playback_player is not None:
            _check_player_stop(self.playback_player)
            if input_dispatcher() is not None:
                raise ChallengeStopped('请关闭强制专注模式后运行自动寻路')
        if desktop_key_down(VK_F12) and self.playback_player is not None:
            from macroflow.execution.player.control import PlaybackStopped
            raise PlaybackStopped()
        if self.deadline is None or monotonic() >= self.deadline or desktop_key_down(VK_F12):
            raise ChallengeStopped('已到时限或指定停止')
        self.active()
        if _private_input(self) is not None:
            self.process_input.require_foreground()
            return
        if not self.has_focus():
            handler = getattr(self, 'focus_handler', None)
            if handler is not None:
                handler()
            if not self.has_focus():
                raise ChallengeStopped('战斗端当前未获得前台，停止输入')

    def input_guard(self):
        self._with_rebind('检查输入状态', self._input_guard_once)

    def _input_guard_once(self):
        self.check_input_window()
        if _int(self.reader, self.control, 'CursorState') != 0:
            self.player()  # The death screen can unlock the cursor before the next walking sample.
            raise _CursorUnlocked('当前准星未锁定')

    def navigation_checkpoint(self):
        _session_checkpoint(self)
        self.input_guard()

    def _player_snapshot(self, *, propagate=()):
        snapshot = self._with_rebind(
            '读取角色状态', self.reader.snapshot,
            errors=tuple(getattr(self, 'transient_errors', ())) + (RuntimeError,),
            propagate=propagate,
        )
        if snapshot.map_id != self.map_id:
            raise ChallengeStopped('人物已离开当前地图')
        return snapshot

    def player(self):
        self.active()
        snapshot = self._player_snapshot()
        self.active()
        if snapshot.dead:
            raise _ChallengeActorDead('人物已死亡')
        return snapshot

    def nearby_frame(self, position, engage_distance=NAVIGATION_ENGAGE_DISTANCE, target_point='feet'):
        started = monotonic()
        try:
            frame = self.aim_frame(target_point, include_actor_position=True)
        except _CursorUnlocked:
            # Equipment/menu transitions yield this probe; the next IO tick retries.
            channel = _private_input(self)
            if channel is not None:
                channel.release()
            return None
        except self.pve.SnapshotChanged:
            return None
        except self.transient_errors as error:
            # Defer to the next probe so the current walk keeps checking its own pose and input.
            self._nearby_read_failures += 1
            if self._nearby_read_failures >= MEMORY_READ_ATTEMPTS:
                raise _MemoryReadFailed(
                    f'读取附近怪物失败（已遇到 {self._nearby_read_failures} 次读取错误）：{error}'
                ) from error
            return None
        self._nearby_read_failures = 0
        close_enemy = any(not getattr(enemy, 'dead', False)
                          and navigation_enemy_near(frame[5], enemy, engage_distance,
                                                   include_boss=True)
                          for enemy in frame[4])
        if monotonic() - started >= AIM_LEASE:
            # A coherent positive native observation can revoke walking, but
            # its original timestamp still prevents _aim from firing on it.
            # Do not publish stale target evidence or use it to resume movement.
            if vars(self).get('native_single_owner') is True and close_enemy:
                return CombatObservation(frame, started)
            return None
        _session_target_lock(self).select(frame[4], frame[5], candidates=())
        observed = vars(self).get('native_observe_frame')
        if observed is not None:
            observed(frame)
        if close_enemy:
            return CombatObservation(frame, started)
        return None

    def aim_frame(self, target_point, *, include_actor_position=False, include_actor_state=False):
        def read():
            return self._aim_frame_once(target_point, include_actor_position=include_actor_position,
                                        include_actor_state=include_actor_state)
        return self._with_rebind('读取自瞄状态', read, propagate=(self.pve.SnapshotChanged,))

    def _aim_frame_once(self, target_point, *, include_actor_position=False, include_actor_state=False):
        r = self.reader
        # The aim loop guards entry; the final input_guard checks the complete
        # frame again. A torn player sample needs a new frame, not a 100 ms retry.
        state = self._player_snapshot(propagate=(self.pve.SnapshotChanged,))
        if state.dead:
            self.active()
            raise _ChallengeActorDead('人物已死亡')
        config = r.ptr(self.config_slot)
        player = r.ptr(self.player_slot)
        fov_component = self.pve.component_map(r, player)['FovComponent']

        def read_settings():
            return (r.ptr(self.config_slot), r.ptr(self.player_slot), _int(r, fov_component, 'Fov'),
                    *(_int(r, config, f) for f in ('MouseSensitivity', 'RawInput', 'MouseReversal')))

        settings = read_settings()
        cfg, actor, fov, sensitivity, raw, reversal = settings
        if (cfg != config or actor != player
                or not (0 < fov < 180 and 0 <= sensitivity <= 100 and raw in (0, 1) and reversal in (0, 1))):
            raise ChallengeStopped('当前鼠标设置或相机参数无效')
        map_id, targets = self.pve.read_enemies(
            r, include_centers=target_point != 'feet', include_feet=target_point != 'center',
            include_dead=True, death_scope=self.map_room)
        # Pair the current rendered pose, including punch/shake, with the sampled targets.
        pos = struct.unpack('<3f', r.read(r.field(self.camera, 'position'), 12))
        angles = tuple(struct.unpack('<f', r.read(r.field(self.camera, field), 4))[0]
                       for field in ('Yaw', 'Pitch'))
        if not all(math.isfinite(v) for v in (*pos, *angles)):
            raise ChallengeStopped('当前鼠标设置或相机参数无效')
        if map_id != self.map_id or read_settings() != settings:
            raise self.pve.SnapshotChanged('瞄准采样期间会话变化')
        self.input_guard()
        # Injected Windows counts use the calibrated scale in both input modes.
        gain = (0.01 + 0.001 * sensitivity) * fov / 90
        frame = (state.client_time, pos, angles, (-gain, gain if reversal else -gain), targets)
        if include_actor_state:
            return (*frame, state)
        return (*frame, state.position) if include_actor_position else frame


class _ChallengeRouteContext(RouteContext):
    single_frame_turns = True

    def __init__(self, battle):
        self.battle = battle
        player = battle.playback_player
        if player is None:
            player = SimpleNamespace(paused=False, stop_event=Event(), _held_keys=set(), _trace=lambda *a, **k: None,
                                     _log_event=lambda *a: None, wait_while_paused=lambda: None,
                                     _poll_guards=lambda **k: None, _settle_after_guard=lambda: None)
        super().__init__(player, battle.reader, battle.map_id, activate_while_walking=False)

    def require_foreground(self, *, activate=False):
        self.battle.input_guard()

    def checkpoint(self):
        super().checkpoint()
        self.battle.input_guard()


def _target(position, enemies, target_point='feet'):
    candidates = []
    for enemy in enemies:
        point = navigation_aim_point(enemy, 'body' if target_point == 'center' else target_point)
        if not point or len(point) != 3 or not all(math.isfinite(value) for value in point):
            continue
        distance = math.dist(position, point)
        if math.isfinite(distance) and distance > 1:
            candidates.append((enemy, distance))
    return min(candidates,
               key=lambda pair: (not pair[0].boss, pair[1], pair[0].identity), default=(None, 0))[0]


def _aim_paused(battle):
    player = battle.playback_player
    return player is not None and player.paused


def _check_aim_control(battle):
    if battle.playback_player is not None:
        _check_player_stop(battle.playback_player)
    if _private_input(battle) is not None:
        battle.input_guard()
        return
    if desktop_key_down(VK_F12) or not battle.has_focus():
        raise ChallengeStopped('焦点已经变化或指定停止')


class _AimInputs:
    def __init__(self, battle):
        self.battle = battle
        self.lock = Lock()
        self.done = Event()
        self.held = False
        self.expiry = 0
        self.fire_release_reason = None
        self.skill_release_at = None
        self.next_skill = 0
        self.error = None
        self.worker = None
        if vars(battle).get('native_single_owner') is True:
            battle.native_aim_inputs = self
        else:
            self.worker = Thread(target=self._watch, name='challenge-aim-input-release', daemon=True)
            self.worker.start()

    def _expire_locked(self):
        if _aim_paused(self.battle):
            self._release_all_locked('播放暂停')
        else:
            now = monotonic()
            if now >= self.expiry:
                self._release_fire_locked('租约到期')
            if self.skill_release_at is not None and now >= self.skill_release_at:
                self._release_skill_locked()

    def _watch(self):
        while not self.done.wait(.01):
            try:
                with self.lock:
                    if not self.held and self.skill_release_at is None:
                        continue
                    self._expire_locked()
                    if not self.held and self.skill_release_at is None:
                        continue
                # Background verification may retry slow memory reads. It
                # must not hold the lock needed by pause or release.
                _check_aim_control(self.battle)
                with self.lock:
                    self._expire_locked()
            except Exception as error:
                with self.lock:
                    self.error = error
                    self._release_all_locked('输入守卫异常')
                return

    def _release_fire_locked(self, reason='应请求释放'):
        if self.held:
            if _private_input(self.battle) is not None:
                self.battle.process_input.release_combat()
            else:
                send_button('left', False)
            self.held = False
            self.fire_release_reason = reason

    def _release_skill_locked(self):
        if self.skill_release_at is not None:
            # The collector consumes the skill key once, with a bounded lease.
            if _private_input(self.battle) is None:
                send_key(VK_E, False)
            self.skill_release_at = None

    def _block_native_skill_locked(self):
        combat = vars(self.battle).get('native_combat')
        if combat is None or not combat.actions_blocked:
            return False
        if self.skill_release_at is not None:
            self._release_skill_locked()
            if _private_input(self.battle) is not None:
                # 加成接管按键时清掉旧E租约；自动开火继续使用同一通道。
                self.battle.process_input.combat(fire=self.held, skill=False, lease_ms=round(AIM_LEASE * 1000))
        return True

    def _release_all_locked(self, reason='应请求释放'):
        try:
            self._release_fire_locked(reason)
        finally:
            self._release_skill_locked()

    def release_fire(self, reason='应请求释放'):
        with self.lock:
            self._release_fire_locked(reason)

    def release(self, reason='应请求释放'):
        with self.lock:
            self._release_all_locked(reason)

    def hold_fire(self, *, fresh_until):
        _check_aim_control(self.battle)
        with self.lock:
            if self.error is not None:
                raise self.error
            self._expire_locked()
            self._block_native_skill_locked()
            now = monotonic()
            if _aim_paused(self.battle) or now >= self.battle.deadline:
                self._release_all_locked()
                return False
            if now >= fresh_until:
                return False
            self.expiry = min(self.battle.deadline, now + AIM_LEASE)
            if _private_input(self.battle) is not None:
                was_held = self.held
                self.held = self.battle.process_input.combat(
                    fire=True, skill=self.skill_release_at is not None, lease_ms=round(AIM_LEASE * 1000))
                if not self.held:
                    self.fire_release_reason = '后台未保持攻击输入'
                return self.held and not was_held
            if self.held:
                return False
            if desktop_key_down(1):
                raise ChallengeStopped('物理左键正在按下')
            self.held = True
            send_button('left', True)
            return True

    def pulse_skill(self, *, fresh_until):
        if monotonic() < self.next_skill:
            return False
        _check_aim_control(self.battle)
        with self.lock:
            if self.error is not None:
                raise self.error
            self._expire_locked()
            if self._block_native_skill_locked():
                return False
            now = monotonic()
            if (now >= min(self.battle.deadline, fresh_until) or _aim_paused(self.battle)
                    or (_private_input(self.battle) is None and desktop_key_down(VK_E))):
                return False
            self.skill_release_at = min(self.battle.deadline, now + SKILL_KEY_HOLD)
            self.next_skill = now + SKILL_KEY_INTERVAL
            if _private_input(self.battle) is not None:
                if not self.battle.process_input.combat(fire=self.held, skill=True, lease_ms=round(AIM_LEASE * 1000)):
                    self.skill_release_at = None
                    self.held = False
                    self.fire_release_reason = '后台未保持攻击输入'
                    return False
            else:
                send_key(VK_E, True)
            return True

    def close(self):
        self.done.set()
        try:
            self.release()
        finally:
            if self.worker is not None:
                self.worker.join()


class _ChallengeAimFeedback:
    def __init__(self, expected, initial, now, target_id, *, previous=None, retried=False):
        self.turn = _AimTurn(expected, now + AIM_TURN_TIMEOUT)
        self.initial = initial
        self.initial_residual = self._residual(initial)
        self.target_id = target_id
        self.corrections = previous.corrections + 1 if previous is not None else 0
        self.retried = retried or (previous is not None and previous.retried)
        self.stable_angles = None
        self.stable_since = self.last_sample_at = now
        self.cancel_requested = False

    def _residual(self, angles):
        return max(abs(angle_delta(expected, actual)) for expected, actual in zip(self.turn.angles, angles))

    def update(self, angles, now, *, target_id):
        residual = self._residual(angles)
        if residual <= AIM_TOLERANCE:
            return 'confirmed'
        requested = tuple(angle_delta(expected, initial) for expected, initial in zip(self.turn.angles, self.initial))
        moved = [abs(angle_delta(actual, initial)) > AIM_PARTIAL_JITTER
                 for delta, actual, initial in zip(requested, angles, self.initial) if abs(delta) > AIM_TOLERANCE]
        if any(moved) and not all(moved):
            # One collector axis arrived first. Its partner still belongs to the same command.
            if now >= self.turn.expires - AIM_TURN_TIMEOUT + AIM_RESPONSE_SECONDS:
                self.turn.awaiting(angles, now)
            return 'waiting'
        if (self.stable_angles is None or now - self.last_sample_at > AIM_LEASE
                or any(abs(angle_delta(actual, stable)) > AIM_PARTIAL_JITTER
                       for actual, stable in zip(angles, self.stable_angles))):
            self.stable_angles = angles
            self.stable_since = now
        self.last_sample_at = now
        # A settled vertical response can be corrected as soon as both axes
        # arrived. Reuse the shared minimum feedback window; do not speed up a
        # missing/late axis or a command that has shown no progress.
        pitch_progress = (abs(requested[1]) > AIM_TOLERANCE and all(moved)
                          and residual < self.initial_residual - AIM_PARTIAL_JITTER)
        correction_at = (self.turn.expires - AIM_TURN_TIMEOUT + AIM_PARTIAL_WAIT_SECONDS
                         if pitch_progress else self.turn.expires)
        if (target_id is not None and self.corrections < AIM_MAX_CORRECTIONS
                and correction_at <= now < self.turn.expires + AIM_PARTIAL_GRACE):
            if residual < self.initial_residual - AIM_PARTIAL_JITTER:
                return 'correct' if now - self.stable_since >= AIM_PARTIAL_SETTLE else 'waiting'
            # Retry the complete remaining error after a correction received no feedback.
            if (self.corrections and not self.retried and target_id == self.target_id
                    and all(abs(angle_delta(actual, initial)) <= AIM_PARTIAL_JITTER
                            for actual, initial in zip(angles, self.initial))):
                return 'retry' if now - self.stable_since >= AIM_PARTIAL_SETTLE else 'waiting'
        if (target_id is not None and now >= self.turn.expires + AIM_PARTIAL_GRACE
                and now - self.stable_since >= AIM_PARTIAL_SETTLE):
            return 'renew'
        return 'waiting'


def _aim(battle, target_point='feet', *, use_weapon_skill=False, engage_distance=None, aim_distance=None, after_tick=None,
         station=None, map_route=None, station_algorithm='astar', initial_frame=None, initial_sampled_at=None,
         checkpoint=None, navigation_turn=None, combat=None, fixed_target=None, on_route_encounter=None):
    combat = vars(battle).get('native_combat') if combat is None and fixed_target is None else combat
    deadline = battle.deadline
    previous_tick = after_tick
    pending = None
    input_barrier = navigation_turn.tick if navigation_turn is not None else None
    cached = initial_frame
    cached_at = monotonic() if initial_sampled_at is None else initial_sampled_at
    nearby_clear = False
    navigation_handoff = False
    turns = confirmed_turns = left_presses = correction_turns = retry_turns = 0
    skill_presses = 0
    inputs = _AimInputs(battle)
    target_lock = _session_target_lock(battle)
    next_trace = 0
    unlocked_since = None
    clear_since = None
    previous_target_id = None

    def discard_cached():
        nonlocal cached, input_barrier
        barriers = (input_barrier, previous_tick, cached[0] if cached is not None else None)
        input_barrier = max((tick for tick in barriers if tick is not None), default=None)
        cached = None

    def resume_feedback(suspended=0):
        nonlocal pending, navigation_turn
        channel = _private_input(battle)
        if pending is not None:
            if _resume_turn(pending.turn, channel, suspended) is None:
                pending = None
            else:
                pending.stable_angles = None
        if navigation_turn is not None:
            if channel is not None and channel.turn_cancelled is True:
                navigation_turn = None
            else:
                navigation_turn.started += suspended

    def trace_status(reason, *, now, tick=None, age=None, enemies=None, target=None, distance=None, force=False):
        nonlocal next_trace
        if battle.playback_player is None or (not force and now < next_trace):
            return
        next_trace = now + .5
        details = [f'自瞄状态：{reason}', f'部位 {target_point}', f'左键 {"保持" if inputs.held else "松开"}']
        if tick is not None:
            details.append(f'角色快照 {tick}')
        if age is not None:
            details.append(f'采样耗时 {age * 1000:.0f} ms')
        if enemies is not None:
            details.append(f'怪物 {enemies} 个')
        if target is not None:
            details.append(f'目标 {target.identity}，距相机 {distance:.1f}')
        if inputs.fire_release_reason:
            details.append(f'最近松键 {inputs.fire_release_reason}')
        battle.playback_player._trace('，'.join(details) + '。', module_detail=True)

    route_combat = engage_distance is not None
    continuous_fire = fixed_target is None and (route_combat or station is not None)
    if route_combat:
        aim_distance = engage_distance if aim_distance is None else min(aim_distance, engage_distance)

    if route_combat:
        pause_navigation()

    try:
        while monotonic() < deadline:
            checked_at = monotonic()
            if battle.playback_player is not None and _session_checkpoint(battle, release=inputs.release):
                suspended = monotonic() - checked_at
                deadline += suspended
                battle.deadline = deadline
                resume_feedback(suspended)
                if unlocked_since is not None:
                    unlocked_since += suspended
                discard_cached()
            if checkpoint is not None:
                navigation_handoff |= checkpoint() is True
            if combat is not None and combat.actions_blocked:
                with inputs.lock:
                    inputs._block_native_skill_locked()
            if navigation_handoff:
                inputs.release('导航条件已变化')
                if pending is None and navigation_turn is None:
                    nearby_clear = True
                    break
            if monotonic() >= deadline:
                break
            started = monotonic()
            try:
                battle.input_guard()
                if cached is not None:
                    tick, position, angles, gains, enemies, actor_position = cached
                    started, cached = cached_at, None
                elif station is not None:
                    started = monotonic()
                    tick, position, angles, gains, enemies, actor = battle.aim_frame(
                        target_point, include_actor_state=True)
                    actor_position = actor.position
                else:
                    started = monotonic()
                    tick, position, angles, gains, enemies, actor_position = battle.aim_frame(
                        target_point, include_actor_position=True)
            except (_CursorUnlocked, RouteActorDead) as error:
                dead = isinstance(error, RouteActorDead)
                reason = '角色死亡' if dead else '鼠标未锁定'
                inputs.release(reason)
                channel = _private_input(battle)
                if channel is not None:
                    channel.release()
                discard_cached()
                if dead and (station is not None or route_combat):
                    trace_status('角色死亡，开始等待复活', now=monotonic(), force=True)
                    raise
                resume_feedback()
                if unlocked_since is None:
                    unlocked_since = started
                trace_status(reason, now=monotonic())
                sleep(POLL)
                continue
            except battle.pve.SnapshotChanged as error:
                # A torn sample says nothing about whether the last target is gone.
                # The left-button watchdog still expires if no fresh sample follows.
                if pending is not None:
                    pending.stable_angles = None
                now = monotonic()
                trace_status(f'快照采样期间变化：{error}', now=now, age=now - started)
                sleep(POLL)
                continue
            now = monotonic()
            if unlocked_since is not None:
                resume_feedback(now - unlocked_since)
                unlocked_since = None
            age = now - started
            live_enemies = [enemy for enemy in enemies if not getattr(enemy, 'dead', False)]
            if previous_tick is not None and tick < previous_tick:
                inputs.release('快照时间回退')
                trace_status('快照时间回退', now=now, tick=tick, age=age, enemies=len(live_enemies))
                sleep(POLL)
                continue
            if tick == previous_tick or age >= AIM_LEASE or (input_barrier is not None and tick <= input_barrier):
                if not live_enemies:
                    if use_weapon_skill:
                        inputs.release('当前快照没有怪物')
                    else:
                        inputs.release_fire('当前快照没有怪物')
                trace_status('等待快照更新' if tick == previous_tick else '快照读取超过攻击租约',
                             now=now, tick=tick, age=age, enemies=len(live_enemies))
                sleep(POLL)
                continue
            previous_tick = tick
            # Record fresh same-room enemy/death evidence before any control handoff.
            targets = live_enemies if aim_distance is None else [
                enemy for enemy in enemies
                if not getattr(enemy, 'dead', False)
                and navigation_enemy_near(actor_position, enemy, aim_distance, include_boss=True)
            ]
            if fixed_target is not None:
                targets = [SimpleNamespace(identity=-1, feet=fixed_target, center=fixed_target, boss=False)]
            candidates = [enemy for enemy in targets
                          if not getattr(enemy, 'dead', False)
                          and (point := navigation_aim_point(
                              enemy, 'body' if target_point == 'center' else target_point)) is not None
                          and len(point) == 3 and all(math.isfinite(value) for value in point)
                          and 1 < math.dist(position, point) < math.inf]
            if fixed_target is not None:
                target_lock.select(enemies, actor_position, candidates=())
                target = candidates[0] if candidates else None
            else:
                target = target_lock.select(enemies, actor_position, candidates=candidates)
            point = (navigation_aim_point(target, 'body' if target_point == 'center' else target_point)
                     if target is not None else None)
            observed = vars(battle).get('native_observe_frame')
            if observed is not None:
                observed((tick, position, angles, gains, live_enemies, actor_position))
            if navigation_turn is not None:
                if vars(battle).get('native_single_owner') is True:
                    battle.process_input.cancel_turn()
                    navigation_turn = None
                    input_barrier = tick
                    continue
                sample = SimpleNamespace(client_time=tick, yaw=angles[0], pitch=angles[1])
                confirmed = navigation_turn.update(sample, now, one_shot=True)
                residual = abs(angle_delta(navigation_turn.expected, getattr(sample, navigation_turn.axis)))
                if not confirmed or residual > navigation_turn.tolerance:
                    inputs.release('等待已发导航转向确认')
                    if now - navigation_turn.started >= 1:
                        raise TurnFeedbackTimeout('接战前未确认已发导航转向到位')
                    sleep(POLL)
                    continue
                navigation_turn = None
            if route_combat:
                update_suspended_pose(actor_position, angles[0])
            if station is not None:
                if map_route is not None:
                    map_route.observe(actor)
                changed_target = map_route is not None and map_route.pending()
                displaced = not navigation_arrived(actor.position, station, algorithm=station_algorithm)
                if changed_target or displaced:
                    inputs.release('离开终点范围')
                    if pending is not None and _await_turn(pending.turn, angles, now, _private_input(battle)):
                        sleep(POLL)
                        continue
                    pending = None
                    if changed_target:
                        raise _MapTargetChanged
                    trace_status(f'离开终点范围，距终点 {math.dist(actor.position[:2], station[:2]):.1f}',
                                 now=now, tick=tick, age=age, enemies=len(live_enemies), force=True)
                    raise _StationDisplaced(actor)
            close_enemy = route_combat and any(not getattr(enemy, 'dead', False)
                                               and navigation_enemy_near(actor_position, enemy, engage_distance,
                                                                    include_boss=True)
                                               for enemy in enemies)
            if close_enemy and not navigation_handoff and on_route_encounter is not None:
                on_route_encounter(actor_position, live_enemies)
            if route_combat and not close_enemy and pending is None:
                if clear_since is None:
                    clear_since = now
                if combat is None or now - clear_since >= combat.clear_wait:
                    nearby_clear = True
                    trace_status('途中接战结束，范围内无怪物',
                                 now=now, tick=tick, age=age, enemies=len(live_enemies), force=True)
                    break
            else:
                clear_since = None
            auto_fire = combat is None or combat.auto_fire
            keep_fire = (continuous_fire and inputs.held is True and bool(targets) and auto_fire
                         and not navigation_handoff)
            if continuous_fire and not auto_fire:
                inputs.release_fire('脚本关闭自动开火')
            elif continuous_fire and not targets and inputs.held is True:
                inputs.release_fire('自瞄攻击范围内无怪物' if live_enemies else '当前快照没有怪物')
            target_id = target.identity if target is not None else None
            if (not keep_fire and target is not None and previous_target_id is not None and target_id != previous_target_id
                    and max(map(abs, aim_error(position, angles, point))) > AIM_TOLERANCE):
                inputs.release_fire('锁定目标变化，等待重新对准')
            previous_target_id = target_id
            correction = None
            retry = False
            confirmed_lock = False
            native_fire = inputs.hold_fire(fresh_until=started + AIM_LEASE) if keep_fire else None
            if vars(battle).get('native_single_owner') is True:
                # Keep an established same-target fire lease while tracking.
                # New locks wait for alignment; old-target turns keep their receipt fence.
                # Native route combat also renews across locks and missing aim points.
                if (not keep_fire and not navigation_handoff and target is not None
                        and (pending is None or target.identity == pending.target_id)
                        and (combat is None or combat.auto_fire)
                        and (inputs.held or max(map(abs, aim_error(position, angles, point))) <= AIM_TOLERANCE)):
                    native_fire = inputs.hold_fire(fresh_until=started + AIM_LEASE)
                elif not keep_fire and (target is None or pending is not None and target.identity != pending.target_id):
                    inputs.release_fire('当前快照没有怪物')
                if pending is not None and (
                        target is None or target.identity != pending.target_id
                        or (continuous_fire and pending.cancel_requested)):
                    if not keep_fire:
                        inputs.release_fire('等待旧目标转向结束')
                    if not pending.cancel_requested:
                        battle.process_input.cancel_turn()
                        pending.cancel_requested = True
                    if (battle.process_input.turn_cancelled is True
                            or (continuous_fire and not _await_turn(pending.turn, angles, now, battle.process_input))):
                        pending = None
                        input_barrier = tick
                        sleep(POLL)
                        continue
                    if continuous_fire:
                        sleep(POLL)
                        continue
            if pending is not None:
                if target is None:
                    if not keep_fire:
                        inputs.release('等待已发转向确认')
                    channel = _private_input(battle)
                    if channel is not None and not pending.cancel_requested and not keep_fire:
                        channel.release()
                        pending.cancel_requested = True
                    if channel is not None and channel.turn_cancelled is True:
                        pending = None
                        input_barrier = tick
                        sleep(POLL)
                        continue
                feedback = pending.update(angles, now, target_id=(target.identity if target is not None else pending.target_id))
                if feedback == 'waiting' or (navigation_handoff and feedback != 'confirmed'
                                              and now < pending.turn.expires):
                    if target is None and not keep_fire:
                        inputs.release('等待已发转向确认')
                    elif inputs.held and native_fire is None:
                        inputs.hold_fire(fresh_until=started + AIM_LEASE)
                    sleep(POLL)
                    continue
                if feedback == 'confirmed':
                    confirmed_turns += 1
                    confirmed_lock = (target is not None and target.identity == pending.target_id
                                      and max(map(abs, aim_error(position, angles, point))) <= AIM_TOLERANCE)
                else:
                    if target is None and not navigation_handoff:
                        sleep(POLL)
                        continue
                    can_correct = (feedback in ('correct', 'renew') and not navigation_handoff
                                   and pending._residual(angles) < pending.initial_residual - AIM_PARTIAL_JITTER
                                   and target is not None and target.identity == pending.target_id
                                   and _turn_tracks_point(pending.turn, position, angles, point))
                    if can_correct:
                        correction = pending
                    else:
                        if _await_turn(pending.turn, angles, now, _private_input(battle)):
                            sleep(POLL)
                            continue
                        # Only an exact unconsumed-cancellation receipt can reach here
                        # without the complete angle feedback above.
                        pending = None
                        input_barrier = tick
                        sleep(POLL)
                        continue
                pending = None
            if navigation_handoff:
                nearby_clear = True
                break
            if route_combat and not close_enemy and (combat is None or
                                                    clear_since is not None and now - clear_since >= combat.clear_wait):
                nearby_clear = True
                break
            if target is None:
                if combat is not None:
                    combat.tick_actions(None, now, battle.native_send_action, timed_release=False, allow_mouse=False)
                reason = ('有怪物但没有有效瞄准点' if targets else
                          '自瞄攻击范围内无怪物' if live_enemies else '当前快照没有怪物')
                if not keep_fire:
                    if use_weapon_skill:
                        inputs.release(reason)
                    else:
                        inputs.release_fire(reason)
                trace_status(reason, now=now, tick=tick, age=age, enemies=len(live_enemies))
                sleep(POLL)
                continue
            fresh_until = started + AIM_LEASE
            error = aim_error(position, angles, point)
            aligned = max(map(abs, error)) <= AIM_TOLERANCE
            auto_fire = combat is None or combat.auto_fire
            auto_attack = combat is None or combat.auto_attack
            if combat is not None:
                combat.report_target(target, actor_position, travelling=route_combat)
                combat.tick_actions(target, now, battle.native_send_action, timed_release=False,
                                    allow_mouse=aligned or confirmed_lock or inputs.held)
            new_fire = (native_fire if native_fire is not None else
                        inputs.hold_fire(fresh_until=fresh_until) if auto_fire and (aligned or confirmed_lock) else False)
            if not auto_fire:
                inputs.release_fire('脚本关闭自动开火')
            if not aligned and not confirmed_lock and not inputs.held:
                inputs.release_fire('等待完整转向到位')
            if new_fire:
                left_presses += 1
            if (aligned and use_weapon_skill and (combat is None or not combat.actions_blocked)
                    and monotonic() < fresh_until and inputs.pulse_skill(fresh_until=fresh_until)):
                skill_presses += 1
            now = monotonic()
            if now >= fresh_until:
                trace_status('攻击前检查期间快照已过期', now=now, tick=tick, age=now - started, enemies=len(live_enemies))
                sleep(POLL)
                continue
            trace_status(('按下左键' if new_fire else '续期') if inputs.held else '攻击输入未生效',
                         now=now, tick=tick, age=age, enemies=len(live_enemies), target=target,
                         distance=math.dist(position, point))
            tolerance = AIM_TOLERANCE if correction is not None else 1
            if auto_attack and max(map(abs, error)) > tolerance:
                movement = tuple(round(value / gain) for value, gain in zip(error, gains))
                if movement != (0, 0):
                    _check_aim_control(battle)
                    if _aim_paused(battle) or monotonic() >= min(deadline, fresh_until):
                        continue
                    if _private_input(battle) is not None:
                        if battle.process_input.turn(*movement) is False:
                            continue
                    else:
                        send_move_relative(*movement)
                    turns += 1
                    correction_turns += correction is not None
                    retry_turns += retry
                    expected = tuple(angle + delta for angle, delta in zip(angles, error))
                    pending = _ChallengeAimFeedback(expected, angles, monotonic(), target.identity,
                                                    previous=correction, retried=retry)
                    input_barrier = tick
            sleep(POLL)
    except (ChallengeBattleSettled, PlaybackStopped):
        target_lock.clear()
        raise
    finally:
        if ((battle.playback_player is not None and battle.playback_player.stop_event.is_set())
                or desktop_key_down(VK_F12)):
            target_lock.clear()
        inputs.close()
        if vars(battle).get('native_aim_inputs') is inputs:
            del battle.native_aim_inputs
        if combat is not None:
            combat.cancel_actions()
        if battle.playback_player is not None:
            battle.playback_player._trace(
                f'自瞄攻击：发送转向 {turns} 次，确认到位 {confirmed_turns} 次，按住左键 {left_presses} 段。'
                + (f'补偿转向 {correction_turns} 次。' if correction_turns else '')
                + (f'其中重试 {retry_turns} 次。' if retry_turns else '')
                + (f'提交 E 键 {skill_presses} 次。' if use_weapon_skill else ''),
                module_detail=True,
            )
    if route_combat and not nearby_clear:
        raise ChallengeStopped('寻路时限内未确认附近怪物已清除')
    return {'turn_requests': turns, 'turns_observed': confirmed_turns, 'left_press_intervals': left_presses,
            'navigation_handoff': navigation_handoff}
