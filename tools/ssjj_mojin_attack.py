"""单局摸金战场 PvE 攻击工具，默认只读。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import file_digest
from importlib import import_module
import math
from pathlib import Path
import struct
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import psutil

from macroflow.execution.adventure_desktop import VK_F12, desktop_key_down
from macroflow.execution.background_policy import background_binding, player_no_focus
from macroflow.execution.memory_plugin import import_plugin, plugin as memory_plugin
from macroflow.execution.mojin_combat import MojinCombat
from macroflow.execution.mojin_route import require_mojin_route
from macroflow.execution.motion_geometry import (
    AIM_RESPONSE_SECONDS, AIM_TOLERANCE, TargetLock, aim_error, angle_delta,
    AimTurnFeedback as _AimTurn,
)
from macroflow.execution.navigation_minimap import navigation_scope, pause_navigation, update_suspended_pose
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.ssjj_battle_map import battle_route_identity
from macroflow.execution.ssjj_navigation_planner import (
    GraphPath, compact_walk_leg, navigation_graph_bound, plan_graph_path, query_walk_leg, require_navigation_algorithm,
)
from macroflow.execution.ssjj_navigation import (
    NAVIGATION_AIM_DISTANCE, NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE, NavigationRouteDisplaced, Route, RouteActorDead,
    RouteBlocked, RouteContext, RouteCombatInterrupted,
    TurnFeedbackTimeout, WalkStalled,
    follow_navigation_route, navigation_aim_point, navigation_arrived, navigation_enemy_near,
    nearest_waypoint_indices, rounded_point,
)
from macroflow.execution.ssjj_rift_navigation import LocalPlanTimeout, NoCompleteRoute, OffMeshStart
from macroflow.input.wininput import input_dispatcher, send_button, send_key, send_move_relative
from tools.ssjj_mojin_dodge import DodgePlanner, Hazard, in_danger, pulse, read_hazards, still_on_escape
from tools.ssjj_mojin_growth import read_growth, try_upgrade
from tools.ssjj_unity_input_layout import compatible_input


MAP_ID = 109000
POLL_SECONDS = 0.04
AIM_POLL_SECONDS = 0.008
SAMPLE_LIMIT = 0.20
DEFAULT_SECONDS = 60
MATCH_TIMEOUT_SECONDS = 1800
GROWTH_CHECK_SECONDS = 1.5
PLATFORM_RADIUS = 20
COMBAT_STATION_RADIUS = 70
PLATFORM_WALK_TOLERANCE = 12
PLATFORM_HEIGHT_TOLERANCE = 12
PLATFORM_STALL_RETRIES = 2
MEMORY_READ_ATTEMPTS = 5
UNITY_PLAYER_SHA256 = '99023e248f50b35ca5ce254d9567317603d32b85bd3df8dd916a68caf083a43f'
INPUT_MANAGER = 'SSJJ_BattleClient_Unity_Data/globalgamemanagers'
_reconnect_check = ContextVar('mojin_reconnect_check', default=None)


@dataclass(frozen=True)
class BattleFrame:
    session: tuple[int, ...]
    playing: bool
    alive: bool
    tick: int
    cursor_locked: bool
    camera: tuple[float, float, float]
    angles: tuple[float, float]
    gains: tuple[float, float]
    enemies: tuple
    position: tuple[float, float, float] = (0, 0, 0)
    grounded: bool = False
    hazards: tuple[Hazard, ...] = ()
    movement_reversed: bool = False
    settled: bool = False


def _map_sample(frame):
    return SimpleNamespace(map_id=frame.session[0], position=frame.position, yaw=frame.angles[0],
                           client_time=frame.tick, dead=not frame.alive)


def _battle_target_lock(reader, session, player=None):
    owner = reader if player is None else player
    saved = vars(owner).get('_ssjj_target_lock')
    if saved is None or saved[0] != session:
        if saved is not None:
            saved[1].clear()
        saved = session, TargetLock()
        owner._ssjj_target_lock = saved
    return saved[1]


def verify_input_files(pid):
    root = Path(psutil.Process(pid).exe()).parent
    with (root / 'UnityPlayer.dll').open('rb') as source:
        if file_digest(source, 'sha256').hexdigest() != UNITY_PLAYER_SHA256:
            raise RuntimeError('未核验当前客户端的鼠标布局：UnityPlayer.dll')
    if not compatible_input((root / INPUT_MANAGER).read_bytes()):
        raise RuntimeError(f'未核验当前客户端的鼠标布局：{INPUT_MANAGER}')


def _component(reader, pve, shared, context, name):
    entities, check = pve.context_entities(reader, shared, context)
    components = [value for entity in entities
                  if (value := pve.component_map(reader, entity).get(name))]
    if len(components) != 1:
        raise RuntimeError(f'未读取到唯一的游戏组件：{name}')
    check()
    return components[0], check


def _battle_status(reader, game, result):
    state = reader.u32(reader.field(game, 'State'))
    loading_finished = reader.read(reader.field(game, 'LoadingFinish'), 1)
    game_over = reader.read(reader.field(result, 'IsGameOver'), 1)
    return (state == 4 and loading_finished == b'\x01' and game_over == b'\x00',
            game_over == b'\x01')


def read_frame(reader, pve, *, include_enemies=True, target_point='feet'):
    map_id = reader.map_id()
    if map_id != MAP_ID:
        raise _BattleEnded(f'当前地图 {map_id}，仅支持摸金战场地图 {MAP_ID}')

    def integer(obj, name):
        return struct.unpack('<i', reader.read(reader.field(obj, name), 4))[0]

    shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
    shared = reader.ptr(shared_slot)
    room_slot = reader.field(shared, '<battleRoom>k__BackingField')
    room = reader.ptr(room_slot)
    room_entities, check_room = pve.context_entities(reader, shared, 'battleRoom')
    room_components = {}
    for entity in room_entities:
        room_components.update(pve.component_map(reader, entity))
    game = room_components['GameStateComponent']
    result = room_components['GameOverComponent']
    room_data = room_components['RoomDataComponent']
    data_slot = reader.field(room_data, 'Data')
    data = reader.ptr(data_slot)
    session = map_id, shared, room, game, data
    playing, settled = _battle_status(reader, game, result)

    def check_session():
        check_room()
        if (reader.map_id() != map_id or _battle_status(reader, game, result) != (playing, settled)
                or reader.ptr(shared_slot) != shared or reader.ptr(room_slot) != room
                or reader.ptr(data_slot) != data):
            raise pve.SnapshotChanged('采样期间战斗状态变化')

    if not playing:
        check_session()
        return BattleFrame(session, False, False, 0, False, (0, 0, 0), (0, 0), (0, 0), (),
                           settled=settled)
    state = reader.snapshot()
    if state.map_id != map_id:
        raise pve.SnapshotChanged('采样期间战斗地图变化')
    if state.dead:
        check_session()
        return BattleFrame(session, True, False, state.client_time, False,
                           (0, 0, 0), (0, 0), (0, 0), (), state.position, state.on_ground)
    if not data:
        raise RuntimeError('战斗会话尚未就绪')

    control, check_control = _component(reader, pve, shared, 'userCommand', 'InputComponent')
    locked = integer(control, 'CursorState') == 0
    if not locked:
        # The P panel can take the cursor. Keep position and warning telemetry
        # available to its keyboard guard without sampling the aim or enemies.
        hazards = read_hazards(reader, pve, shared) if not include_enemies else ()
        check_session()
        check_control()
        if integer(control, 'CursorState') == 0:
            raise pve.SnapshotChanged('采样期间准星输入状态变化')
        return BattleFrame(session, True, True, state.client_time, False,
                           (0, 0, 0), (0, 0), (0, 0), (), state.position, state.on_ground, hazards)
    camera, check_camera = _component(reader, pve, shared, 'worldCamera', 'CameraTransformComponent')

    config_slot = getattr(reader, '_mojin_mouse_config_slot', None)
    if config_slot is None:
        settings_class = reader.find_class(reader.assembly, 'GameSetting', 'Assets.Sources.Config')
        config_slot = reader.static(settings_class) + reader.fields(settings_class)['_config']
        reader._mojin_mouse_config_slot = config_slot
    config = reader.ptr(config_slot)
    names = ('MouseSensitivity', 'RawInput', 'MouseReversal')
    settings = tuple(integer(config, name) for name in names)
    sensitivity, raw, reversal = settings
    player_slot = reader.static(reader.ui) + reader.fields(reader.ui)['MyPlayerEntity']
    player = reader.ptr(player_slot)
    player_components = pve.component_map(reader, player)
    fov_component = player_components.get('FovComponent')
    if fov_component is None:
        raise RuntimeError('开镜倍率尚未就绪')
    fov = integer(fov_component, 'Fov')
    if not (0 <= sensitivity <= 100 and raw in (0, 1) and reversal in (0, 1) and 0 < fov < 180):
        raise RuntimeError('游戏鼠标设置无效')
    gain = (0.01 + 0.001 * sensitivity) * fov / 90
    hazards = read_hazards(reader, pve, shared)
    movement_reversed = False
    if hazards:
        skill = player_components.get('SkillComponent')
        info = reader.ptr(reader.field(skill, 'Info')) if skill else 0
        movement_reversed = not info or any(reader.nullable(info, name, '<?', required=False)
                                            for name in ('_inChaos', '_inChaos2'))
    if not include_enemies:
        enemy_map, enemies = MAP_ID, ()
    elif target_point == 'feet':
        enemy_map, enemies = pve.read_enemy_feet(reader, include_dead=True, death_scope=session)
    else:
        enemy_map, enemies = pve.read_enemies(reader, include_centers=True, include_feet=True, include_dead=True, death_scope=session)
    # Use the rendered camera after the enemy scan, not pre-recoil input angles.
    position = struct.unpack('<3f', reader.read(reader.field(camera, 'position'), 12))
    angles = tuple(struct.unpack('<f', reader.read(reader.field(camera, name), 4))[0]
                   for name in ('Yaw', 'Pitch'))
    if not all(math.isfinite(value) for value in (*position, *angles)):
        raise RuntimeError('游戏相机数据无效')
    check_session()
    check_control()
    check_camera()
    if (enemy_map != MAP_ID or integer(control, 'CursorState') != 0 or reader.ptr(config_slot) != config
            or reader.ptr(player_slot) != player or integer(fov_component, 'Fov') != fov
            or tuple(integer(config, name) for name in names) != settings):
        raise pve.SnapshotChanged('采样期间战斗或输入状态变化')
    return BattleFrame(session, True, True, state.client_time, True,
                       position, angles, (-gain, gain if reversal else -gain), tuple(enemies),
                       state.position, state.on_ground, hazards, movement_reversed)


def _transient_memory_error(error):
    return (isinstance(error, memory_plugin.GameUnavailable)
            and str(error).startswith(('无效的游戏内存范围', '游戏状态读取失败',
                                       '尚未进入对局', '当前未进入地图')))


class _BattleFrameReader:
    """Release input before resampling unpublished battle memory."""

    def __init__(self, reader, pve, snapshot_changed, release):
        self.reader, self.pve = reader, pve
        self.snapshot_changed, self.release = snapshot_changed, release
        self.failures = 0

    def __call__(self, **options):
        try:
            frame = read_frame(self.reader, self.pve, **options)
        except RuntimeError as error:
            if not _transient_memory_error(error):
                raise
            self.release()
            self.failures += 1
            if self.failures >= MEMORY_READ_ATTEMPTS:
                raise RuntimeError(f'读取摸金战斗状态失败（连续 {self.failures} 次）：{error}') from error
            raise self.snapshot_changed('摸金战斗状态暂时不可读，请重新采样') from error
        self.failures = 0
        return frame


def _bind_workspace(resources, player, reader):
    from macroflow.execution.ssjj_workspace_input import workspace_battle
    from macroflow.execution.ssjj_rift_input import open_workspace_input

    with background_binding(player, '摸金战斗'):
        workspace = workspace_battle(reader.pid)
        # Store the result once. A lost private identity must never select OS input.
        reader._mojin_workspace = workspace
        reader._mojin_input = None
        if workspace is not None:
            if player is None:
                raise RuntimeError('私有桌面摸金输入需要脚本执行上下文')
            route = open_workspace_input(player, reader, MAP_ID, process=workspace.process,
                                         background_check=workspace.verify)
        elif player_no_focus(player):
            from macroflow.execution.ssjj_rift_input import open_desktop_input
            route = open_desktop_input(player, reader, MAP_ID)
        else:
            return
        reader._mojin_input = route
        resources.callback(route.close)


def _input_route(reader):
    # Read only explicitly bound state. Test/plugin proxies may synthesize attributes.
    return vars(reader).get('_mojin_input')


def _input_ready(reader):
    route = _input_route(reader)
    workspace = vars(reader).get('_mojin_workspace')
    if workspace is not None:
        if workspace.verify() is not True:
            raise RuntimeError('摸金战斗私有桌面归属已变化')
        return True
    if route is not None:
        process = getattr(route, 'process', None)
        try:
            return bool(process is not None and process.is_running())
        except Exception:
            return False
    return reader.is_foreground()


def _require_input(reader):
    route = _input_route(reader)
    if route is not None:
        route.require_foreground()
    elif vars(reader).get('_mojin_workspace') is not None:
        _input_ready(reader)
    else:
        reader.require_foreground(activate=False)


def _key_options(reader):
    route = _input_route(reader)
    return {} if route is None else {'key_input': route.key}


def _turn_to_feet(frame, error, route=None):
    steps = tuple(round(angle / gain) for angle, gain in zip(error, frame.gains))
    angles = tuple(angle + delta for angle, delta in zip(frame.angles, error))
    if route is None:
        send_move_relative(*steps)
    else:
        if route.turn(*steps) is False:
            return None
    return _AimTurn(angles, monotonic() + AIM_RESPONSE_SECONDS, initial=frame.angles)


class _LeftButtonLease:
    def __init__(self, allowed, physically_held, route=None, *, combat=None):
        self.route = route
        self.combat = combat if route is None else None
        self.allowed = allowed
        self.physically_held = physically_held
        self.lock = Lock()
        self.done = Event()
        self.held = False
        self.expiry = 0.0
        self.error = None
        self.worker = Thread(target=self._watch, name='mojin-left-release', daemon=True)
        self.worker.start()

    def _release_locked(self):
        if self.held:
            self.held = False
            if self.route is None:
                send_button('left', False)
            else:
                self.route.release_combat()

    def release(self):
        with self.lock:
            self._release_locked()

    def _watch(self):
        while not self.done.wait(.01):
            with self.lock:
                if not self.held and not (self.combat is not None and self.combat.actions_active):
                    continue
                try:
                    if not self.allowed():
                        if self.combat is not None:
                            self.combat.cancel_actions()
                        self._release_locked()
                    elif self.held and monotonic() >= self.expiry:
                        self._release_locked()
                except Exception as error:
                    self.error = error
                    if self.combat is not None:
                        with suppress(Exception):
                            self.combat.cancel_actions()
                    self._release_locked()
                    return

    def hold(self, *, renew_only=False):
        with self.lock:
            if self.error is not None:
                raise self.error
            now = monotonic()
            if self.held and now >= self.expiry:
                self._release_locked()
            if renew_only and not self.held:
                return
            if not self.allowed():
                self._release_locked()
                return
            self.expiry = now + SAMPLE_LIMIT
            if self.route is not None:
                self.held = self.route.combat(fire=True, skill=False, lease_ms=150) is not False
            elif not self.held and not self.physically_held():
                self.held = True
                send_button('left', True)

    def close(self):
        self.done.set()
        try:
            self.release()
        finally:
            self.worker.join()


class _StopInput(Exception):
    """Stop requested while waiting for an evasion path."""


class _BattleEnded(RuntimeError):
    def __init__(self, message, *, settled=False):
        super().__init__(message)
        self.settled = settled


class _RouteHazard(Exception):
    def __init__(self, frame):
        self.frame = frame


class _RouteCombat(RouteCombatInterrupted):
    """Hand off a fresh close-enemy observation after releasing route inputs."""

    def __init__(self, frame):
        self.frame = frame


class _RouteResample(Exception):
    """Release route input before sampling again or validating a new target."""


class _RouteCursorUnlocked(Exception):
    """Suspend the combat route until the crosshair is usable again."""


class _PlatformRouteRejected(RuntimeError):
    """The planner cannot connect the requested position and floor."""


def _check_player_stop(player):
    if player.stop_event.is_set() or desktop_key_down(VK_F12):
        raise PlaybackStopped()


def _resume_turn(pending, route, suspended=0):
    """Keep sent input until angle feedback or an exact unconsumed-cancel receipt."""
    if pending is None or (route is not None and route.turn_cancelled is True):
        return None
    pending.expires += suspended
    pending.stable_angles = None
    return pending



def _turn_tracks_point(pending, camera, angles, point):
    error = aim_error(camera, angles, point)
    return (max(map(abs, error)) > AIM_TOLERANCE
            and all(abs(angle_delta(expected, angle + delta)) <= AIM_TOLERANCE
                    for expected, angle, delta in zip(pending.angles, angles, error)))


def _await_turn(pending, angles, now, route, *, allow_partial=False):
    """A retry deadline is not feedback for an already sent relative command."""
    feedback = pending if allow_partial else _AimTurn(pending.angles, pending.expires)
    try:
        return feedback.awaiting(angles, now)
    except RuntimeError:
        if route is not None:
            route.release()
            if route.turn_cancelled is True:
                return False
        raise


def _check_reconnect():
    # Only the playback thread may unwind combat. Input watchdogs just release input.
    check = _reconnect_check.get()
    if check is not None:
        check()


def _player_checkpoint(player, *, release=None, reader=None):
    if reader is not None and _input_route(reader) is not None:
        route = _input_route(reader)
        try:
            _check_player_stop(player)
            _input_ready(reader)
            paused = player.paused
            if paused:
                route.release()
                if release is not None:
                    release()
            player.wait_while_paused()
            _check_player_stop(player)
            _input_ready(reader)
            return paused
        except BaseException:
            route.release()
            raise

    ran_interval_plugin = False

    def before_interval_plugin():
        nonlocal ran_interval_plugin
        release()
        ran_interval_plugin = True

    _check_player_stop(player)
    _check_reconnect()
    if release is not None and player.paused:
        release()
    paused = player.wait_while_paused()
    handled = player._poll_guards(before_handle=release)
    player._settle_after_guard()
    player._between_actions(before_handle=before_interval_plugin if release is not None else None)
    _check_player_stop(player)
    if input_dispatcher() is not None:
        raise RuntimeError('摸金战场需要手动切回战斗窗口，请关闭强制专注模式后运行')
    return bool(paused or handled or ran_interval_plugin)


def _on_platform(position, target, *, radius=PLATFORM_RADIUS):
    return (math.dist(position[:2], target[:2]) <= radius
            and abs(position[2] - target[2]) <= PLATFORM_HEIGHT_TOLERANCE)


def _nearby_route_enemies(frame, engage_distance):
    return tuple(enemy for enemy in frame.enemies if not getattr(enemy, 'dead', False)
                 and navigation_enemy_near(frame.position, enemy, engage_distance, include_boss=True))


def _wait_while_allowed(duration, allowed):
    until = monotonic() + duration
    while allowed() and (remaining := until - monotonic()) > 0:
        sleep(min(.015, remaining))


def _run_combat_actions(combat, enemy, reader, left, allowed):
    if not allowed():
        combat.cancel_actions()
        return False
    route = _input_route(reader)
    now = monotonic()
    if combat.actions_active or (enemy is not None and combat.actions_ready(enemy, now)):
        left.release()
    return combat.tick_actions(enemy, now, send_key if route is None else route.key,
                               timed_release=route is None)


def _try_evade(read, frame, dodge, started, allowed, snapshot_changed, route=None, *, target_lock=None):
    if dodge is None or not frame.grounded or frame.movement_reversed:
        return

    def checkpoint():
        if not allowed():
            raise _StopInput

    def wait(duration):
        until = monotonic() + duration
        while allowed() and (left := until - monotonic()) > 0:
            sleep(min(.015, left))

    try:
        escape = dodge.choose(frame.position, frame.angles[0], frame.hazards, checkpoint)
        if escape is None or monotonic() - started >= SAMPLE_LIMIT:
            return
        current = read()
        if (target_lock is not None and current.session == frame.session and current.playing
                and current.alive and current.cursor_locked and current.tick >= frame.tick
                and monotonic() - started < SAMPLE_LIMIT):
            target_lock.select(current.enemies, current.position, candidates=())
        if (current.session == frame.session and current.playing and current.alive
                and current.cursor_locked and current.grounded and not current.movement_reversed
                and current.tick >= frame.tick and current.hazards == frame.hazards
                and still_on_escape(frame.position, current.position, escape)
                and abs(angle_delta(current.angles[0], frame.angles[0])) <= 2
                and monotonic() - started < SAMPLE_LIMIT):
            pulse(escape.keys, allowed, wait, **({} if route is None else {'key_input': route.key}))
    except snapshot_changed:
        pass


class _PlatformRouteContext(RouteContext):
    single_frame_turns = True
    waypoint_height_tolerance = PLATFORM_HEIGHT_TOLERANCE

    def __init__(self, player, reader, check_input, check_battle):
        self._check_input = check_input
        self._check_battle = check_battle
        self._process_route = _input_route(reader)
        if self._process_route is None:
            super().__init__(player, reader, MAP_ID, activate_while_walking=False)
        else:
            self.player, self.reader, self.map_id = player, reader, MAP_ID

    @property
    def forward(self):
        return self._process_route.forward if self._process_route is not None else super().forward

    @property
    def backward(self):
        return self._process_route.backward if self._process_route is not None else super().backward

    def __getattr__(self, name):
        route = vars(self).get('_process_route')
        if route is not None:
            return getattr(route, name)
        raise AttributeError(name)

    def release(self):
        if self._process_route is not None:
            return self._process_route.release()
        return super().release()

    def close(self):
        if self._process_route is not None:
            return self.release()  # The action scope owns hook lifetime.
        return super().close()

    def brake(self):
        if self._process_route is not None:
            self.require_foreground()
            return self._process_route.brake()
        return super().brake()

    def require_foreground(self, *, activate=False):
        self._check_input()
        _require_input(self.reader)

    def checkpoint(self):
        _check_player_stop(self.player)
        _check_reconnect()
        if self._process_route is not None:
            _player_checkpoint(self.player, reader=self.reader)
        else:
            super().checkpoint()
        self.require_foreground()

    def move(self, **kwargs):
        if any(kwargs.get(key) for key in ('forward', 'backward', 'dx', 'dy')):
            self.require_foreground()
            self._check_battle()
        if self._process_route is not None:
            return self._process_route.move(**kwargs)
        return super().move(**kwargs)


@contextmanager
def _route_calibration(context, owner, identity):
    """Keep the measured turn gains across input leases of a verified battle."""
    if identity is None:
        yield
        return
    fields = ('_route_sensitivity', '_route_pitch_sensitivity', '_route_calibration_probe')
    saved_identity, values = vars(owner).get('_ssjj_route_calibration', (None, {}))
    if saved_identity == identity:
        for field, value in values.items():
            setattr(context, field, value)
    try:
        yield
    finally:
        state = vars(context)
        owner._ssjj_route_calibration = identity, {field: state[field] for field in fields if field in state}


@navigation_scope()
def _reach_platform(reader, pve, initial, target, dodge, snapshot_changed, player, deadline, *,
                    destination='二楼台子', arrival_radius=PLATFORM_RADIUS, waypoints=(), map_route=None,
                    resume_after_death=False, battle_route=False,
                    engage_distance=NAVIGATION_ENGAGE_DISTANCE, aim_distance=NAVIGATION_AIM_DISTANCE,
                    target_point='feet', algorithm='dijkstra',
                    planar_arrival=False, respawn_waypoints=None, start_from_nearest=False,
                    replan_on_displacement=False, corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE, combat=None):
    require_navigation_algorithm(algorithm)
    completed = 0
    rejoin_pending = start_from_nearest
    phase = '读取战斗状态'
    target_lock = _battle_target_lock(reader, initial.session, player)
    last_frame = initial if initial.playing and initial.alive and initial.cursor_locked else None
    route_step = None
    blocked_walks = []
    stall_retries = 0
    smooth_retarget = False

    def check_input():
        _check_player_stop(player)
        if input_dispatcher() is not None:
            raise RuntimeError('摸金战场需要关闭强制专注模式')
        if monotonic() >= deadline:
            raise RuntimeError(f'前往{destination}超时')

    def checkpoint(release=None, on_input_reset=None):
        check_input()
        started = monotonic()
        if release is None:
            reset = _player_checkpoint(player, reader=reader)
        else:
            reset = _player_checkpoint(player, release=release, reader=reader)
            if reset:
                if on_input_reset is not None:
                    on_input_reset(monotonic() - started)
                else:
                    release()
        check_input()
        _require_input(reader)
        return reset

    def read_battle(*, include_enemies=False, require_input=True):
        nonlocal last_frame, tick
        aim_options = {'target_point': target_point} if include_enemies and target_point != 'feet' else {}
        frame = sample_frame(include_enemies=include_enemies, **aim_options)
        if frame.session != initial.session or not frame.playing:
            target_lock.clear()
            raise _BattleEnded(f'本局战斗状态已变化，停止前往{destination}',
                               settled=frame.session == initial.session and frame.settled)
        if frame.alive and frame.cursor_locked and (last_frame is None or frame.tick >= last_frame.tick):
            last_frame = frame
        if not require_input:
            return frame
        if not frame.alive:
            tick = max(tick, frame.tick)
            raise RouteActorDead(f'角色已死亡，停止前往{destination}')
        if not frame.cursor_locked:
            if battle_route:
                tick = max(tick, frame.tick)
                raise _RouteCursorUnlocked
            raise RuntimeError(f'本局战斗状态已变化，停止前往{destination}')
        if frame is last_frame:
            update_suspended_pose(frame.position, frame.angles[0])
        if map_route is not None:
            map_route.observe(_map_sample(frame))
        if include_enemies and frame.tick > tick and combat is not None and combat.show_aim:
            nearby = nearby_enemies(frame)
            observed = nearby_target(frame, nearby) or nearby_target(frame, nearby, actionable=False)
            combat.report_target(observed[0] if observed else None, frame.position, travelling=True)
        return frame

    def wait_for_ready_pose(*, respawning):
        nonlocal phase, tick, retry_turn, rejoin_pending, waypoints
        phase = '等待复活' if respawning else '等待准星恢复'
        if respawning:
            player._log_event('角色已死亡，等待本局复活。')
        while True:
            check_input()
            _check_reconnect()
            player.wait_while_paused()
            check_input()
            if not respawning:
                _require_input(reader)
            started = monotonic()
            try:
                frame = read_battle(require_input=False)
            except snapshot_changed:
                pass
            else:
                if frame.tick > tick and monotonic() - started <= SAMPLE_LIMIT:
                    tick = frame.tick
                    if not frame.alive and not respawning:
                        if not resume_after_death:
                            raise RouteActorDead(f'角色已死亡，停止前往{destination}')
                        respawning = True
                        phase = '等待复活'
                        player._log_event('角色已死亡，等待本局复活。')
                    if frame.alive and frame.grounded and frame.cursor_locked:
                        break
            sleep(POLL_SECONDS)
        retry_turn = False
        if respawning:
            blocked_walks.clear()
            if respawn_waypoints is not None:
                waypoints = respawn_waypoints
                rejoin_pending = True
            player._log_event(f'已确认角色复活落地，继续前往{destination}。')

    def fresh_after(tick, *, include_enemies=False, optional_enemies=False, release=None, on_duplicate=None,
                    on_input_reset=None):
        until = min(deadline, monotonic() + 1)
        while monotonic() < until:
            if checkpoint(release, on_input_reset) is True:
                until = min(deadline, monotonic() + 1)
            started = monotonic()
            try:
                try:
                    frame = read_battle(include_enemies=include_enemies or optional_enemies)
                except snapshot_changed as error:
                    if not optional_enemies or _transient_memory_error(error.__cause__):
                        raise
                    frame = read_battle()
            except snapshot_changed as error:
                revoked = _input_route(reader) is not None and _transient_memory_error(error.__cause__)
                if revoked and on_input_reset is not None:
                    on_input_reset()
                elif release is not None and (combat is not None or _transient_memory_error(error.__cause__)):
                    release()
            else:
                check_input()
                if monotonic() - started <= SAMPLE_LIMIT:
                    if frame.tick > tick:
                        target_lock.select(frame.enemies, frame.position, candidates=())
                        return frame
                    if frame.tick == tick and on_duplicate is not None:
                        on_duplicate(frame)
            sleep(AIM_POLL_SECONDS if include_enemies else POLL_SECONDS)
        raise RuntimeError(f'未取得前往{destination}所需的最新战斗状态')

    def same_pose(a, b):
        return (math.dist(a.position, b.position) <= 1
                and all(abs(angle_delta(x, y)) < .05 for x, y in zip(a.angles, b.angles)))

    def at_target(frame):
        final_approach = route_step is None or route_step[0] == route_step[1]
        radius = (max(arrival_radius, COMBAT_STATION_RADIUS)
                  if battle_route and not planar_arrival and completed == len(waypoints) and final_approach
                  else arrival_radius)
        return frame.grounded and _on_platform(frame.position, target, radius=radius)

    def can_finish_at_target(frame):
        return (completed == len(waypoints) or (battle_route and not blocked_walks)) and at_target(frame)

    def stable_after(tick):
        stable_pose_timeout = 2
        until = min(deadline, monotonic() + stable_pose_timeout)
        anchor = None
        stable_since = stable_frames = 0
        while monotonic() < until:
            checkpoint()
            started = monotonic()
            try:
                frame = read_battle()
            except snapshot_changed:
                anchor = None
            else:
                check_input()
                now = monotonic()
                if now >= until:
                    break
                if frame.tick < tick:
                    raise TurnFeedbackTimeout('战斗状态时间倒退，无法重试转向')
                if frame.tick > tick:
                    tick = frame.tick
                    if (now - started > SAMPLE_LIMIT or not frame.grounded or frame.movement_reversed
                            or in_danger(frame.position, frame.hazards)):
                        anchor = None
                    elif anchor is None or not same_pose(anchor, frame):
                        anchor, stable_since, stable_frames = frame, now, 1
                        # A continuous route can wait for settling as long as
                        # new, usable poses keep arriving.
                        if deadline == math.inf:
                            until = now + stable_pose_timeout
                    else:
                        stable_frames += 1
                        if stable_frames >= 3 and now - stable_since >= .05:
                            return frame
            remaining = until - monotonic()
            if remaining > 0:
                sleep(min(POLL_SECONDS, remaining))
        raise TurnFeedbackTimeout('等待位置和视角稳定超时，无法重试转向')

    def nearby_enemies(frame):
        if combat is None:
            return _nearby_route_enemies(frame, engage_distance)
        return combat.enemies(frame, travelling=True)

    def nearby_target(frame, nearby, *, actionable=True):
        now = monotonic()
        targets = []
        for enemy in nearby:
            if not navigation_enemy_near(frame.position, enemy, aim_distance, include_boss=True):
                continue
            point = navigation_aim_point(enemy, target_point)
            if point is None or not math.dist(frame.camera, point) > 1:
                continue
            if combat is not None and actionable:
                aligned = max(map(abs, aim_error(frame.camera, frame.angles, point))) <= AIM_TOLERANCE
                if not combat.can_interrupt(enemy, aligned=aligned, now=now):
                    continue
            targets.append((enemy, point))
        chosen = target_lock.select(frame.enemies, frame.position,
                                    candidates=(enemy for enemy, point in targets))
        return next((item for item in targets if item[0] is chosen), None)

    def should_fight(frame):
        nearby = nearby_enemies(frame)
        if combat is None:
            return bool(nearby)
        now = monotonic()
        for enemy in nearby:
            point = navigation_aim_point(enemy, target_point)
            aligned = (point is not None and math.dist(frame.camera, point) > 1
                       and max(map(abs, aim_error(frame.camera, frame.angles, point))) <= AIM_TOLERANCE)
            if combat.can_interrupt(enemy, aligned=aligned, now=now):
                return True
        return False

    def check_movement():
        nonlocal tick
        started = monotonic()
        pending_target = map_route is not None and map_route.pending()
        try:
            frame = read_battle(include_enemies=True)
        except snapshot_changed as error:
            raise _RouteResample from error
        fresh = frame.tick > tick and monotonic() - started <= SAMPLE_LIMIT
        tick = max(tick, frame.tick)
        if fresh:
            target_lock.select(frame.enemies, frame.position, candidates=())
        if in_danger(frame.position, frame.hazards) or frame.movement_reversed:
            raise _RouteHazard(frame)
        if fresh and battle_route and not planar_arrival and not pending_target and can_finish_at_target(frame):
            raise _RouteResample
        if fresh and should_fight(frame):
            raise _RouteCombat(frame)
        if fresh and pending_target and not smooth_retarget:
            raise _RouteResample

    def allowed():
        check_input()
        return not player.paused and _input_ready(reader)

    def clear_nearby(current, navigation_turn=None):
        nonlocal phase
        phase = '清理附近敌人'
        tick = current.tick
        pause_navigation()
        left = _LeftButtonLease(allowed, lambda: desktop_key_down(1), _input_route(reader), combat=combat)
        pending = target_id = clear_since = None
        channel = _input_route(reader)
        if navigation_turn is not None and (channel is None or channel.turn_cancelled is not True):
            expected = list(current.angles)
            expected[0 if navigation_turn.axis == 'yaw' else 1] = navigation_turn.expected
            pending = _AimTurn(tuple(expected), navigation_turn.started + AIM_RESPONSE_SECONDS)

        def release():
            nonlocal clear_since
            left.release()
            if combat is not None:
                combat.cancel_actions()
            clear_since = None

        def reset_input(suspended=0):
            nonlocal pending, target_id
            release()
            pending = _resume_turn(pending, _input_route(reader), suspended)
            if pending is None:
                target_id = None

        def release_empty_duplicate(frame):
            if not nearby_enemies(frame):
                left.release()
                if combat is not None:
                    combat.cancel_actions()

        try:
            while True:
                frame = current
                current = None
                if frame is None:
                    suspended_at = monotonic()
                    try:
                        frame = fresh_after(tick, include_enemies=True, release=release,
                                            on_duplicate=release_empty_duplicate, on_input_reset=reset_input)
                    except _RouteCursorUnlocked:
                        release()
                        context.release()
                        reset_input()
                        wait_for_ready_pose(respawning=False)
                        reset_input(monotonic() - suspended_at)
                        frame = last_frame
                tick = frame.tick
                target_lock.select(frame.enemies, frame.position, candidates=())
                nearby = nearby_enemies(frame)
                if not nearby:
                    left.release()
                    if combat is not None:
                        combat.cancel_actions()
                    now = monotonic()
                    if clear_since is None:
                        clear_since = now
                    if pending is not None:
                        if pending.confirmed(frame.angles):
                            pending = None
                        else:
                            if not _await_turn(pending, frame.angles, now, _input_route(reader)):
                                pending = None
                            sleep(AIM_POLL_SECONDS)
                            continue
                    remaining = (combat.clear_wait if combat is not None else 0) - (now - clear_since)
                    if remaining <= 0:
                        return tick
                    sleep(min(AIM_POLL_SECONDS, remaining))
                    continue
                clear_since = None
                targets = frame.enemies
                if in_danger(frame.position, frame.hazards) or frame.movement_reversed:
                    release()
                    try:
                        _try_evade(read_battle, frame, dodge, monotonic(), allowed, snapshot_changed, _input_route(reader), target_lock=target_lock)
                    except _StopInput:
                        pass  # The next fresh-frame checkpoint handles a pause or focus loss.
                    continue
                chosen = nearby_target(frame, targets, actionable=pending is None)
                locked = (chosen if pending is not None and chosen is not None
                          and chosen[0].identity == target_id else None)
                active_actions = (combat is not None and _run_combat_actions(
                    combat, chosen[0] if chosen else None, reader, left, allowed))
                can_fire = (combat is None or combat.auto_fire) and not active_actions
                if pending is not None:
                    if locked is not None:
                        if _await_turn(pending, frame.angles, monotonic(), _input_route(reader),
                                       allow_partial=_turn_tracks_point(pending, frame.camera, frame.angles, locked[1])):
                            if left.held and can_fire:
                                left.hold(renew_only=True)
                            continue
                        if (pending.confirmed(frame.angles) and can_fire
                                and max(map(abs, aim_error(frame.camera, frame.angles, locked[1]))) <= AIM_TOLERANCE):
                            pending = None
                            left.hold()
                            continue
                    else:
                        if left.held and can_fire and nearby:
                            left.hold(renew_only=True)
                        else:
                            left.release()
                        if _await_turn(pending, frame.angles, monotonic(), _input_route(reader)):
                            continue
                    if chosen is not None or pending.confirmed(frame.angles):
                        pending = None
                if not allowed():
                    release()
                    continue
                if chosen is None:
                    if left.held and can_fire and nearby:
                        left.hold(renew_only=True)
                    else:
                        release()
                    continue
                enemy, point = chosen
                target_id = enemy.identity
                error = aim_error(frame.camera, frame.angles, point)
                aligned = max(map(abs, error)) <= AIM_TOLERANCE
                if aligned and can_fire:
                    left.hold()
                else:
                    if not left.held or not can_fire:
                        left.release()
                    else:
                        left.hold(renew_only=True)
                    if not aligned and (combat is None or combat.auto_attack) and allowed():
                        pending = _turn_to_feet(frame, error, _input_route(reader))
        finally:
            try:
                if combat is not None:
                    combat.cancel_actions()
            finally:
                left.close()

    def query(options):
        return dodge.worker.request({**options, 'geometryFolder': dodge.geometry}, checkpoint)

    def check_rejoin(start, end):
        try:
            return query({'shortcut': (start, end), 'blockedWalk': tuple(blocked_walks)}).get('clear') is True
        except LocalPlanTimeout:
            return False

    def plan_leg(origin, point, *, blocked=None):
        nonlocal phase
        phase = '规划路线'
        if blocked is None:
            blocked = blocked_walks

        try:
            if planar_arrival and (algorithm == 'dijkstra' or navigation_graph_bound()):
                points = plan_graph_path(MAP_ID, origin, point, query, blocked_walks=tuple(blocked))
                if isinstance(points, GraphPath) or len(points) == 1:
                    return points
                plan = {'points': points, 'target': list(point)}
            else:
                if origin == point:
                    return [origin]
                plan = query_walk_leg(query, origin, point, algorithm=algorithm, blocked_walks=tuple(blocked))
        except (NoCompleteRoute, OffMeshStart) as exc:
            if not blocked:
                raise
            raise _PlatformRouteRejected(f'卡住后无法按顺序接回通往{destination}的路线') from exc
        try:
            route = Route(MAP_ID, plan.get('points'))
        except ValueError as exc:
            raise _PlatformRouteRejected(f'未取得通往{destination}的完整导航路线') from exc
        start, end = route.points[0], route.points[-1]
        if (plan.get('target') != list(point) or math.dist(start[:2], origin[:2]) > 2
                or abs(start[2] - origin[2]) > 15
                or not _on_platform(end, point, radius=arrival_radius - PLATFORM_WALK_TOLERANCE)):
            raise _PlatformRouteRejected(f'导航路线未连接当前位置与{destination}')
        return compact_walk_leg(route.points)

    def walk(current, *, require_stable=False, new_path=None):
        nonlocal completed, phase, route_step, tick, target, waypoints, respawn_waypoints, smooth_retarget
        route_step = None
        first = completed
        points = [current.position]
        markers = []
        skipped = set()
        skipped_tail = len(waypoints)

        def append_leg(leg):
            for point in leg[1:]:
                if points[-1] != point:
                    points.append(point)

        if new_path is not None:
            points.extend(new_path[1:])
        else:
            for number, point in enumerate(waypoints[first:], start=first):
                if planar_arrival or points[-1] != point:
                    try:
                        append_leg(plan_leg(points[-1], point))
                    except NoCompleteRoute:
                        skipped.add(number)
                markers.append(len(points) - 1)

            # Keep the longest validated prefix that can still reach the destination.
            rejected = {}
            for keep in range(len(markers), -1, -1):
                cut = markers[keep - 1] if keep else 0
                origin = points[cut]
                if origin in rejected:
                    continue
                try:
                    leg = () if origin == target and not planar_arrival else plan_leg(origin, target)
                except NoCompleteRoute as exc:
                    rejected[origin] = exc
                    continue
                del points[cut + 1:]
                append_leg(leg)
                skipped_tail = first + keep
                markers[keep:] = [cut] * (len(markers) - keep)
                break
            else:
                raise rejected[points[0]]

        def mark_passed(index):
            nonlocal completed
            while completed < len(waypoints) and markers[completed - first] < index:
                if completed >= skipped_tail:
                    context.log(f'跳过无法接上终点的摸金途经点 {completed + 1}。')
                elif completed in skipped:
                    context.log(f'跳过不可达的摸金途经点 {completed + 1}。')
                completed += 1

        def progress(sample, index):
            nonlocal route_step
            route_step = (index + 1, len(route.points), route.points[index])
            mark_passed(index)
            return sample, index

        phase = '确认起点'
        ready = fresh_after(current.tick, optional_enemies=battle_route)
        tick = ready.tick
        if battle_route and not planar_arrival and can_finish_at_target(ready):
            return ready.tick, target
        drifted = math.dist(ready.position, current.position) > 20
        if require_stable and (not ready.grounded or not same_pose(current, ready)):
            raise TurnFeedbackTimeout('重新规划期间位置或视角发生变化，无法重试转向')
        if not ready.grounded or (drifted and not replan_on_displacement):
            return None
        if battle_route and should_fight(ready):
            raise _RouteCombat(ready)
        if map_route is not None:
            map_route.observe(_map_sample(ready), plan=points, target=target)
        recovery = bool(blocked_walks)
        follow_planar = planar_arrival and (algorithm == 'dijkstra' or not recovery)
        if len(points) == 1:
            if follow_planar and algorithm == 'dijkstra':
                arrived = navigation_arrived(ready.position, points[-1], algorithm=algorithm)
            else:
                arrived = at_target(ready) or (follow_planar and (
                    not replan_on_displacement or navigation_arrived(ready.position, points[-1])))
            if arrived:
                mark_passed(1)
                return ready.tick, points[-1] if follow_planar else target
            if replan_on_displacement and drifted:
                raise NavigationRouteDisplaced('角色已偏离路线起点', client_time=ready.tick)
            raise RuntimeError(f'未确认角色已在{destination}落地')

        phase = '跟随路线'
        try:
            route = Route(MAP_ID, points, allow_long_segments=follow_planar)
            route_step = (2, len(route.points), route.points[1])
            required = {index for index in markers if index > 0} if recovery or replan_on_displacement else ()
            rejoin_options = ({'check_rejoin': check_rejoin} if replan_on_displacement else {})
            smooth_retarget = bool(map_route is not None and follow_planar and not markers and not recovery)
            if smooth_retarget:
                def update_route(sample):
                    nonlocal route, target, waypoints, respawn_waypoints, completed, tick
                    if not map_route.pending() or not sample.on_ground:
                        return None
                    latest = fresh_after(sample.client_time, include_enemies=True)
                    tick = latest.tick
                    if in_danger(latest.position, latest.hazards) or latest.movement_reversed:
                        raise _RouteHazard(latest)
                    if should_fight(latest):
                        raise _RouteCombat(latest)
                    if not latest.grounded:
                        return None
                    candidate = map_route.take_target()
                    if candidate is None:
                        return None
                    try:
                        path = plan_leg(latest.position, candidate, blocked=())
                    except (NoCompleteRoute, OffMeshStart, _PlatformRouteRejected):
                        map_route.report('选定落点无法到达，继续原路线')
                        return None
                    if map_route.pending():
                        return None
                    target, waypoints, completed = candidate, (), 0
                    if respawn_waypoints is not None:
                        respawn_waypoints = ()
                    blocked_walks.clear()
                    points[:] = path
                    route = Route(MAP_ID, path, allow_long_segments=follow_planar)
                    map_route.observe(_map_sample(latest), plan=path, target=target)
                    map_route.report('终点已更新')
                    if len(path) == 1:
                        raise _RouteResample
                    return route

                rejoin_options['update_route'] = update_route
            result = follow_navigation_route(
                context, route, reader=reader, terminal_tolerance=PLATFORM_WALK_TOLERANCE, full_turns=True,
                continuous_walk=True, pace_steep_descents=False, follow_corners_in_motion=True,
                advance_past_corners=True, on_progress=progress, planar_arrival=follow_planar,
                planar_arrival_algorithm=algorithm,
                stop_indices=required if recovery else (), required_indices=required,
                observe_foreground_stalls=_input_route(reader) is None,
                replan_on_displacement=replan_on_displacement, corridor_tolerance=corridor_tolerance, **rejoin_options)
        finally:
            smooth_retarget = False
            context.release()
        if follow_planar:
            mark_passed(len(points))
            return result.client_time, points[-1]
        phase = '确认目标落地'
        arrived = fresh_after(max(ready.tick, result.client_time))
        mark_passed(len(points))
        if not at_target(arrived):
            raise RuntimeError(f'未确认角色已在{destination}落地')
        return arrived.tick, target

    def navigate():
        nonlocal completed, phase, retry_turn, stall_retries, target, tick, waypoints, respawn_waypoints, rejoin_pending
        while True:
            phase = '等待转向稳定' if retry_turn else '读取战斗状态'
            started = monotonic()
            pending_target = map_route is not None and map_route.pending()
            current = (stable_after(tick) if retry_turn else fresh_after(
                tick, include_enemies=pending_target, optional_enemies=battle_route and not pending_target,
            ))
            if pending_target and retry_turn:
                current = fresh_after(current.tick, include_enemies=True)
            tick = current.tick
            if in_danger(current.position, current.hazards) or current.movement_reversed:
                phase = '躲避危险'
                pause_navigation()
                update_suspended_pose(current.position, current.angles[0])
                try:
                    _try_evade(read_battle, current, dodge, started, allowed, snapshot_changed, _input_route(reader), target_lock=target_lock)
                except _StopInput:
                    pass
                continue
            if not current.grounded:
                continue
            new_path = None
            if pending_target:
                if should_fight(current):
                    tick = clear_nearby(current)
                    continue
                if (candidate := map_route.take_target()) is not None:
                    try:
                        new_path = ([current.position] if current.position == candidate and not planar_arrival
                                    else plan_leg(current.position, candidate, blocked=() if candidate != target else None))
                    except (NoCompleteRoute, OffMeshStart, _PlatformRouteRejected):
                        pass
                    if map_route.pending():
                        continue
                    if new_path is None:
                        map_route.report('选定落点无法到达，继续原路线')
                    else:
                        if candidate != target:
                            blocked_walks.clear()
                        target, waypoints, completed = candidate, (), 0
                        if respawn_waypoints is not None:
                            respawn_waypoints = ()
                        rejoin_pending = False
                        new_path[0] = current.position
                        map_route.observe(_map_sample(current), plan=new_path, target=target)
                        map_route.report('终点已更新')
                        retry_turn = False
            if not planar_arrival and can_finish_at_target(current):
                if map_route is not None and map_route.pending():
                    continue
                return target
            if battle_route and should_fight(current):
                tick = clear_nearby(current)
                continue
            try:
                if rejoin_pending:
                    points = (*waypoints, target)
                    for index in nearest_waypoint_indices(points, current.position):
                        try:
                            plan_leg(current.position, points[index])
                        except (NoCompleteRoute, OffMeshStart, _PlatformRouteRejected):
                            continue
                        completed = index
                        rejoin_pending = False
                        player._log_event(f'从第 {index + 1} 个途经点继续前往{destination}。')
                        break
                    else:
                        raise NoCompleteRoute(f'无法接上前往{destination}的路线。')
                arrived = walk(current, require_stable=retry_turn, new_path=new_path)
            except _RouteCombat as exc:
                tick = clear_nearby(exc.frame, exc.pending_turn)
                continue
            except _RouteHazard as exc:
                pause_navigation()
                update_suspended_pose(exc.frame.position, exc.frame.angles[0])
                tick = exc.frame.tick
                continue
            except _RouteResample:
                continue
            except NavigationRouteDisplaced as exc:
                waypoints, completed, retry_turn = (), 0, False
                tick = exc.client_time
                player._log_event(f'角色已偏离路线，重新规划到{destination}。')
                continue
            except WalkStalled as exc:
                if not replan_on_displacement and _input_route(reader) is not None:
                    raise
                checkpoint()
                if exc.segment in blocked_walks:
                    raise RouteBlocked(f'同一方向再次卡住，停止前往{destination}') from exc
                if stall_retries >= PLATFORM_STALL_RETRIES:
                    raise RouteBlocked(f'已达到 {PLATFORM_STALL_RETRIES} 次卡路接回上限，停止前往{destination}') from exc
                blocked_walks.append(exc.segment)
                stall_retries += 1
                if replan_on_displacement:
                    waypoints, completed = (), 0
                if exc.client_time is not None:
                    tick = max(tick, exc.client_time)
                retry_turn = False
                recovery = f'重新规划到{destination}' if replan_on_displacement else '接回路线'
                player._log_event(f'摸金卡路，排除走不通的方向 {exc.segment[0]} → {exc.segment[1]}，'
                                  f'准备从最新落地点{recovery}（{stall_retries}/{PLATFORM_STALL_RETRIES}）。')
                continue
            except TurnFeedbackTimeout:
                # Continuous coordinate actions recheck the same battle and a
                # fresh stable pose before every retry.
                if retry_turn and deadline != math.inf:
                    raise
                if not replan_on_displacement:
                    context._route_sensitivity = None
                retry_turn = True
                continue
            if arrived is None:
                continue
            tick, station = arrived
            if map_route is not None and map_route.pending():
                continue
            return (target, station) if planar_arrival else target


    tick = initial.tick
    retry_turn = False
    identity = battle_route_identity(reader.pid, initial.session) if replan_on_displacement else None
    try:
        with (closing(_PlatformRouteContext(player, reader, check_input, check_movement)) as context,
              _route_calibration(context, player, identity)):
            sample_frame = _BattleFrameReader(reader, pve, snapshot_changed, context.release)
            first_pass = True
            while True:
                try:
                    if first_pass:
                        first_pass = False
                        if resume_after_death and not initial.alive:
                            wait_for_ready_pose(respawning=True)
                        elif (battle_route and initial.playing and initial.alive and initial.cursor_locked
                              and initial.grounded and not initial.movement_reversed
                              and not in_danger(initial.position, initial.hazards) and should_fight(initial)):
                            if checkpoint() is not True:
                                tick = clear_nearby(initial)
                        if replan_on_displacement:
                            with suppress(LocalPlanTimeout):
                                dodge.warm(initial.position, checkpoint)
                    return navigate()
                except _RouteCursorUnlocked:
                    context.release()
                    wait_for_ready_pose(respawning=False)
                except RouteActorDead:
                    if not resume_after_death:
                        raise
                    context.release()
                    wait_for_ready_pose(respawning=True)
    except PlaybackStopped:
        target_lock.clear()
        raise
    except (_BattleEnded, RouteActorDead):
        raise
    except (LookupError, OSError, RuntimeError, ValueError, psutil.Error) as exc:
        # Logging runs after input cleanup and must not replace the navigation error.
        with suppress(Exception):
            details = [f'地图 {initial.session[0]}', f'战斗 PID {reader.pid}', f'阶段 {phase}']
            if last_frame is not None:
                position = tuple(round(value, 2) for value in last_frame.position)
                grounded = '已落地' if last_frame.grounded else '未落地'
                details.append(f'最后有效坐标 {position}，朝向 {last_frame.angles[0]:.2f}°，'
                               f'{grounded}，游戏帧 {last_frame.tick}')
            details.extend((f'终点 {target}', f'已过途经点 {completed}/{len(waypoints)}'))
            if route_step is not None:
                index, total, point = route_step
                details.append(f'路线点 {index}/{total} {point}')
            details.append(f'原因 {exc}')
            player._log_event('摸金跑图失败快照：' + '；'.join(details))
        raise


def run_attack(reader, pve, session, seconds, snapshot_changed, dodge=None, *, player=None, platform=None,
               waypoints=(), panel_upgrades=True, destination='二楼台子', arrival_radius=PLATFORM_RADIUS,
               map_route=None, resume_after_death=True, engage_distance=NAVIGATION_ENGAGE_DISTANCE,
               aim_distance=NAVIGATION_AIM_DISTANCE,
               target_point='feet', algorithm='dijkstra', planar_arrival=False, respawn_waypoints=None,
               start_from_nearest=False, replan_on_displacement=False,
               corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE, combat=None):
    require_navigation_algorithm(algorithm)
    station = None
    deadline = monotonic() + seconds
    poll = AIM_POLL_SECONDS
    previous_tick = input_barrier_tick = None
    pending = target_id = None
    target_lock = _battle_target_lock(reader, session, player)
    unlocked_since = None
    waiting_for_respawn = False
    rejoin_pending = start_from_nearest
    on_platform = False
    remaining_waypoints = tuple(waypoints)
    next_growth_check = monotonic() + GROWTH_CHECK_SECONDS
    growth_misses = 0

    def allowed():
        if player is not None:
            _check_player_stop(player)
            if player.paused or input_dispatcher() is not None:
                return False
        elif desktop_key_down(VK_F12):
            return False
        return monotonic() < deadline and _input_ready(reader)

    def wait_while_allowed(duration):
        _wait_while_allowed(duration, allowed)

    def end_message(settled):
        target_lock.clear()
        if player is not None:
            player._log_event('已检测到本局结算。' if settled else '本局战斗状态已变化。')
        return settled

    def upgrade_allowed(owned_panel):
        if not allowed():
            return False
        started = monotonic()
        try:
            current = sample_frame(include_enemies=False)
        except (_BattleEnded, snapshot_changed):
            return False
        return (current.session == session and current.playing and current.alive and current.grounded
                and (owned_panel or current.cursor_locked) and not current.movement_reversed
                and _on_platform(current.position, platform, radius=max(arrival_radius, COMBAT_STATION_RADIUS))
                and not in_danger(current.position, current.hazards)
                and monotonic() - started <= SAMPLE_LIMIT and allowed())

    def sample_growth():
        nonlocal growth_misses
        try:
            state = read_growth(reader, pve)
        except (OSError, RuntimeError, KeyError) as exc:
            growth_misses += 1
            if growth_misses == 3:
                player._log_event(f'暂时无法读取成长面板，继续打怪：{exc}')
            return None
        growth_misses = 0
        return state

    left = _LeftButtonLease(allowed, lambda: desktop_key_down(1), _input_route(reader), combat=combat)

    def release():
        left.release()
        if combat is not None:
            combat.cancel_actions()

    sample_frame = _BattleFrameReader(reader, pve, snapshot_changed, release)
    try:
        while monotonic() < deadline:
            checked_at = monotonic()
            if player is not None and _player_checkpoint(player, release=release, reader=reader):
                suspended = monotonic() - checked_at
                pending = _resume_turn(pending, _input_route(reader), suspended)
                if unlocked_since is not None:
                    unlocked_since += suspended
                if previous_tick is not None:
                    input_barrier_tick = max(previous_tick, input_barrier_tick or previous_tick)
            started = monotonic()
            if player is None and desktop_key_down(VK_F12):
                target_lock.clear()
                return
            if started >= deadline or not _input_ready(reader):
                return
            try:
                frame = sample_frame(**({'target_point': target_point} if target_point != 'feet' else {}))
            except _BattleEnded as exc:
                release()
                return end_message(exc.settled)
            except snapshot_changed:
                release()
                sleep(poll)
                continue
            if frame.session != session or not frame.playing:
                left.release()
                return end_message(frame.session == session and frame.settled)
            fresh = ((previous_tick is None or frame.tick > previous_tick)
                     and (input_barrier_tick is None or frame.tick > input_barrier_tick))
            now = monotonic()
            if player is not None and player.paused:
                release()
                continue
            if not allowed():
                return
            if not frame.alive:
                release()
                if not resume_after_death:
                    raise RouteActorDead(f'角色已死亡，停止前往{destination}')
                pending = None
                on_platform = False
                if platform is not None and not waiting_for_respawn:
                    player._log_event('角色已死亡，等待本局复活。')
                    waiting_for_respawn = True
                sleep(POLL_SECONDS)
                continue
            if not frame.cursor_locked:
                release()
                route = _input_route(reader)
                if pending is not None and route is not None:
                    route.release()
                pending = _resume_turn(pending, route)
                if unlocked_since is None:
                    unlocked_since = started
                input_barrier_tick = (frame.tick if input_barrier_tick is None else
                                      max(input_barrier_tick, frame.tick))
                sleep(poll)
                continue
            if unlocked_since is not None:
                pending = _resume_turn(pending, None, now - unlocked_since)
                unlocked_since = None
            if (now - started > SAMPLE_LIMIT or (previous_tick is not None and frame.tick < previous_tick)):
                release()
                sleep(poll)
                continue
            previous_tick = frame.tick
            if not fresh:
                enemies = frame.enemies if combat is None else combat.enemies(frame, travelling=False)
                visible = {enemy.identity for enemy in enemies
                           if not getattr(enemy, 'dead', False) and enemy.feet is not None}
                was_pending = pending is not None
                if target_id not in visible:
                    release()
                    target_id = None
                if (was_pending or target_id is not None or not visible
                        or (input_barrier_tick is not None and frame.tick <= input_barrier_tick)):
                    sleep(poll)
                    continue
            enemies = frame.enemies if combat is None else combat.enemies(frame, travelling=False)
            aimable = tuple(enemy for enemy in enemies
                            if not getattr(enemy, 'dead', False)
                            and (point := navigation_aim_point(enemy, target_point)) is not None
                            and math.dist(frame.camera, point) > 1
                            and (platform is None or navigation_enemy_near(
                                frame.position, enemy, aim_distance, include_boss=True)))
            target = target_lock.select(frame.enemies, frame.position, candidates=aimable)
            if waiting_for_respawn:
                if not frame.grounded:
                    sleep(poll)
                    continue
                player._log_event(f'已复活，重新确认{destination}站位。')
                waiting_for_respawn = False
                if respawn_waypoints is not None:
                    remaining_waypoints = respawn_waypoints
                    rejoin_pending = True
                    station = None
            if map_route is not None:
                map_route.observe(_map_sample(frame))
            pending_target = map_route is not None and map_route.pending()
            if in_danger(frame.position, frame.hazards):
                release()
                try:
                    _try_evade(sample_frame, frame, dodge, started, allowed, snapshot_changed, _input_route(reader), target_lock=target_lock)
                except _StopInput:
                    if player is not None and player.paused:
                        continue
                    return
                except _BattleEnded as exc:
                    return end_message(exc.settled)
                pending = _resume_turn(pending, _input_route(reader))
                sleep(POLL_SECONDS)
                continue
            arrived = (station is not None and navigation_arrived(frame.position, station, algorithm=algorithm)
                       if planar_arrival else platform is not None and frame.grounded
                       and _on_platform(frame.position, platform, radius=(
                           arrival_radius if remaining_waypoints else max(arrival_radius, COMBAT_STATION_RADIUS))))
            if platform is not None and (pending_target or not arrived):
                release()
                if pending is not None and _await_turn(pending, frame.angles, now, _input_route(reader)):
                    sleep(poll)
                    continue
                pending = None
                on_platform = False
                hazard_target = station if planar_arrival else platform
                if frame.grounded and (pending_target or hazard_target is None
                                       or not in_danger(hazard_target, frame.hazards)):
                    player._log_event(f'正在前往{destination}。')
                    try:
                        arrival_options = {'planar_arrival': True} if planar_arrival else {}
                        if respawn_waypoints is not None or rejoin_pending:
                            arrival_options.update(respawn_waypoints=respawn_waypoints,
                                                   start_from_nearest=rejoin_pending)
                        if replan_on_displacement:
                            arrival_options['replan_on_displacement'] = True
                        if combat is not None:
                            arrival_options['combat'] = combat
                        accepted_target = _reach_platform(
                            reader, pve, frame, platform, dodge, snapshot_changed, player, deadline,
                            waypoints=remaining_waypoints, destination=destination, battle_route=True,
                            arrival_radius=arrival_radius, map_route=map_route,
                            resume_after_death=map_route is not None and resume_after_death,
                            engage_distance=engage_distance, aim_distance=aim_distance,
                            target_point=target_point, algorithm=algorithm,
                            corridor_tolerance=corridor_tolerance, **arrival_options,
                        )
                        if planar_arrival:
                            target, station = accepted_target
                            if target != platform and respawn_waypoints is not None:
                                respawn_waypoints = ()
                            platform = target
                        elif map_route is not None:
                            platform = accepted_target
                        remaining_waypoints = ()
                        rejoin_pending = False
                    except RouteActorDead:
                        if not resume_after_death:
                            raise
                        player._log_event('角色已死亡，等待本局复活。')
                        waiting_for_respawn = True
                    except _BattleEnded as exc:
                        return end_message(exc.settled)
                    previous_tick = None
                sleep(poll)
                continue
            if platform is not None and not on_platform:
                remaining_waypoints = ()
                if map_route is not None:
                    map_route.observe(_map_sample(frame), plan=(station if planar_arrival else platform,),
                                      target=platform)
                if combat is None:
                    player._log_event(f'已到达{destination}，开始瞄准怪物脚部。')
                else:
                    player._log_event(f'已到达{destination}，进入驻点阶段。')
                on_platform = True
                next_growth_check = now + GROWTH_CHECK_SECONDS
            if not aimable:
                release()
            locked = (target if pending is not None and target is not None
                      and target.identity == target_id else None)
            if target is None:
                release()
            active_actions = (combat is not None and _run_combat_actions(
                combat, target, reader, left, allowed))
            can_fire = (combat is None or combat.auto_fire) and not active_actions
            if pending is not None:
                if locked is not None:
                    if _await_turn(pending, frame.angles, now, _input_route(reader),
                                   allow_partial=_turn_tracks_point(pending, frame.camera, frame.angles,
                                                                   navigation_aim_point(locked, target_point))):
                        if left.held and can_fire:
                            left.hold(renew_only=True)
                        sleep(poll)
                        continue
                    if (pending.confirmed(frame.angles) and can_fire
                            and max(map(abs, aim_error(frame.camera, frame.angles,
                                                      navigation_aim_point(locked, target_point)))) <= AIM_TOLERANCE):
                        pending = None
                        left.hold()
                        sleep(poll)
                        continue
                else:
                    if left.held and can_fire and aimable:
                        left.hold(renew_only=True)
                    else:
                        left.release()
                    if _await_turn(pending, frame.angles, now, _input_route(reader)):
                        sleep(poll)
                        continue
                if target is not None or pending.confirmed(frame.angles):
                    pending = None
            if panel_upgrades and platform is not None and monotonic() >= next_growth_check:
                release()
                result = try_upgrade(sample_growth, upgrade_allowed, wait_while_allowed, **_key_options(reader))
                next_growth_check = monotonic() + GROWTH_CHECK_SECONDS
                if result is not None:
                    skill, level = result
                    player._log_event(f'成长面板技能 {skill} 已升至 {level} 级。')
                continue
            if combat is not None:
                combat.report_target(target, frame.position, travelling=False)
            target_id = None if target is None else target.identity
            error = (None if target is None else
                     aim_error(frame.camera, frame.angles, navigation_aim_point(target, target_point)))
            aligned = error is not None and max(map(abs, error)) <= AIM_TOLERANCE
            if aligned and can_fire:
                left.hold()
            else:
                if target is None or not left.held or not can_fire:
                    left.release()
                else:
                    left.hold(renew_only=True)
                if error is not None and not aligned and (combat is None or combat.auto_attack) and allowed():
                    pending = _turn_to_feet(frame, error, _input_route(reader))
                    if pending is not None:
                        input_barrier_tick = frame.tick
                    target_id = target.identity
            sleep(poll)
    except PlaybackStopped:
        target_lock.clear()
        raise
    finally:
        try:
            if combat is not None:
                combat.cancel_actions()
        finally:
            left.close()
    if player is not None:
        player._log_event('本局监测达到时限。')


def _run_session(*, attack, seconds, log, player=None, target=None, waypoints=(), expected_pid=None,
                 panel_upgrades=True, destination='二楼台子', combat=None):
    if player is not None:
        _check_player_stop(player)
    if input_dispatcher() is not None:
        raise RuntimeError('摸金战场需要关闭强制专注模式')
    plugin = import_plugin()
    pve = import_module('.ssjj_pve', plugin.__name__)
    if not callable(getattr(pve, 'read_enemy_feet', None)):
        raise RuntimeError('本机 SSJJ 内存插件不支持读取怪物脚部，请更新插件')
    if attack and expected_pid is None:
        log('3 秒后开始。请切回本局战斗，按 F12 随时停止。')
        for _ in range(75):
            if player is not None:
                _check_player_stop(player)
            elif desktop_key_down(VK_F12):
                return
            sleep(POLL_SECONDS)
    if player is not None:
        _check_player_stop(player)
    with ExitStack() as resources:
        reader = resources.enter_context(plugin.SSJJReader())
        if attack:
            _bind_workspace(resources, player, reader)
        if player is not None:
            _player_checkpoint(player, reader=reader)
        if expected_pid is not None and reader.pid != expected_pid:
            raise RuntimeError('摸金战斗进程已变化')
        if attack and expected_pid is not None and not _input_ready(reader):
            if player is not None:
                _player_checkpoint(player, reader=reader)
            elif desktop_key_down(VK_F12):
                return
            reader.activate()

        def startup_allowed():
            if player is not None:
                _check_player_stop(player)
                _check_reconnect()
            elif attack and desktop_key_down(VK_F12):
                return False
            if attack and not _input_ready(reader):
                raise RuntimeError('摸金战斗窗口未在前台')
            return True

        if not startup_allowed():
            return
        verify_input_files(reader.pid)
        sample_deadline = monotonic() + 1
        while True:
            try:
                frame = read_frame(reader, pve)
            except (plugin.SnapshotChanged, plugin.GameUnavailable):
                remaining = sample_deadline - monotonic()
                if remaining <= 0:
                    raise
                sleep(min(POLL_SECONDS, remaining))
                if player is not None:
                    _player_checkpoint(player, reader=reader)
                if not startup_allowed():
                    return
                if monotonic() >= sample_deadline:
                    raise
            else:
                break
        if not startup_allowed():
            return
        log(f'摸金战场地图 {frame.session[0]}，对局中 {frame.playing}，存活 {frame.alive}，'
            f'准星输入已锁定 {frame.cursor_locked}，可采样怪物 {len(frame.enemies)}，'
            f'范围预警 {len(frame.hazards)}')
        if not attack:
            return
        if not frame.playing or (player is None and (not frame.alive or not frame.cursor_locked)):
            raise RuntimeError('需要在进行中的摸金战斗内启动')
        _battle_target_lock(reader, frame.session, player).select(frame.enemies, frame.position, candidates=())
        dodge = None
        try:
            try:
                dodge = DodgePlanner.open(Path(__file__).resolve().parents[1])
                if dodge is not None:
                    dodge.warm(frame.position, lambda: None if player is None else _check_player_stop(player))
            except (OSError, RuntimeError) as exc:
                log(f'无法准备躲避导航：{exc}')
                if dodge is not None:
                    dodge.close()
                    dodge = None
            if player is not None:
                if dodge is None:
                    raise RuntimeError(f'{destination}的导航数据不可用')
            elif dodge is None:
                log('导航数据不可用，进入已识别预警范围时停火。')
            combat_kwargs = {'combat': combat} if combat is not None else {}
            settled = run_attack(reader, pve, frame.session, seconds, plugin.SnapshotChanged, dodge, player=player,
                                 platform=target if player is not None else None, waypoints=waypoints,
                                 panel_upgrades=panel_upgrades, destination=destination, **combat_kwargs)
        finally:
            if dodge is not None:
                dodge.close()
        if player is not None:
            _check_player_stop(player)
        log('攻击已停止。')
        return settled is True


def run_mojin_plugin(player, *, target=None, waypoints=(), expected_pid=None, reconnect_check=None,
                     panel_upgrades=True, destination='二楼台子', combat_options=None):
    combat_kwargs = ({'combat': MojinCombat(log=player._log_event, **combat_options)}
                     if combat_options is not None else {})
    if target is None:
        points = require_mojin_route()
        target, waypoints = points[-1], points[:-1]
        destination = '路线终点'
    target = rounded_point(target)
    waypoints = tuple(rounded_point(point) for point in waypoints)
    token = _reconnect_check.set(reconnect_check)
    try:
        return _run_session(attack=True, seconds=MATCH_TIMEOUT_SECONDS, log=player._log_event, player=player,
                            target=target, waypoints=waypoints,
                            expected_pid=expected_pid, panel_upgrades=panel_upgrades, destination=destination,
                            **combat_kwargs) is True
    finally:
        _reconnect_check.reset(token)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attack', action='store_true', help='开始索敌和左键攻击；F12 停止')
    parser.add_argument('--seconds', type=int, choices=range(1, 901), default=DEFAULT_SECONDS,
                        metavar='1–900', help='最长攻击秒数，默认 60')
    args = parser.parse_args(argv)
    try:
        _run_session(attack=args.attack, seconds=args.seconds, log=lambda message: print(message, flush=True))
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, OSError, KeyError, ImportError, psutil.Error) as exc:
        print(f'摸金攻击：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
