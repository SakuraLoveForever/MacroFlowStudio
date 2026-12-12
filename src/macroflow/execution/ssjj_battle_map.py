"""Read-only local battle history and a mailbox owned by the running route."""
from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module
import logging
from pathlib import Path
from struct import error as StructError
from threading import Lock
import time
from uuid import uuid4

import psutil

from .disconnect_monitor import TARGET_PROCESS
from .memory_plugin import import_plugin
from .process_close import named_processes
from .ssjj_battle_replay import (
    LAST_BATTLE_REPLAY_PATH, load_battle_replay, mojin_replay_path, replay_fields, save_battle_replay,
)
from .ssjj_battle_teammates import read_teammates
from .ssjj_rift_map_trace import RiftMapTrace


_BATTLE_PROCESS = {TARGET_PROCESS.casefold()}
_STALE_SECONDS = 2
_READ_ERRORS = (RuntimeError, OSError, psutil.Error, LookupError, AttributeError, ImportError, ValueError)
_logger = logging.getLogger(__name__)


def _coordinate(value):
    return type(value) in (int, float) and -1e8 < value < 1e8


def _point(value):
    if isinstance(value, (tuple, list)) and len(value) == 3 and all(map(_coordinate, value)):
        return tuple(value)
    return None


def _valid_pose(sample):
    return not sample.dead and _point(sample.position) is not None and _coordinate(sample.yaw)


def _room_scope(identity):
    return (type(identity) is tuple and len(identity) == 5
            and all(type(value) is int and value > 0 for value in identity))


def _confirmed_process_exit(scope, observed_scope=None):
    if scope is None:
        return False
    pid, created_at = scope
    if observed_scope is not None and observed_scope[0] == pid and observed_scope[1] != created_at:
        return True
    try:
        # Enumeration can skip an inaccessible process. A changed creation time
        # or an explicit NoSuchProcess is the evidence needed to close its replay.
        return psutil.Process(pid).create_time() != created_at
    except psutil.NoSuchProcess:
        return True
    except (OSError, psutil.Error):
        return False


def battle_route_identity(pid, room_identity):
    """Bind an already checked route room to the identity of its Unity process."""
    if not _room_scope(room_identity):
        return None
    try:
        processes = list(named_processes(_BATTLE_PROCESS))
        if len(processes) == 1 and processes[0].pid == pid and processes[0].is_running():
            return (pid, processes[0].create_time(), *room_identity)
    except psutil.Error:
        pass
    return None


def _read_battle(reader, pve):
    """Read the same own-player and room state used by the existing navigation."""
    map_id = reader.map_id()
    shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
    shared = reader.ptr(shared_slot)
    room_slot = reader.field(shared, '<battleRoom>k__BackingField')
    room = reader.ptr(room_slot)
    entities, check_entities = pve.context_entities(reader, shared, 'battleRoom')
    required = {'GameStateComponent', 'GameOverComponent', 'RoomDataComponent'}
    components = {}
    for entity in entities:
        for name, component in pve.component_map(reader, entity).items():
            if name in required:
                if name in components:
                    raise RuntimeError('当前战斗房间组件不唯一')
                components[name] = component
    game = components['GameStateComponent']
    result = components['GameOverComponent']
    room_data = components['RoomDataComponent']
    data_slot = reader.field(room_data, 'Data')
    data = reader.ptr(data_slot)
    identity = (map_id, shared, room, game, data)

    def room_state():
        state = reader.u32(reader.field(game, 'State'))
        loading = reader.read(reader.field(game, 'LoadingFinish'), 1)
        over = reader.read(reader.field(result, 'IsGameOver'), 1)
        observer = reader.read(reader.field(room_data, 'IsObserver'), 1)
        if any(flag not in (b'\x00', b'\x01') for flag in (loading, over, observer)):
            raise RuntimeError('当前战斗状态标志无效')
        return state, loading, over, observer

    state = room_state()
    active = state == (4, b'\x01', b'\x00', b'\x00')
    if active and not _room_scope(identity):
        raise RuntimeError('当前战斗房间标识尚未就绪')
    sample = reader.snapshot() if active else None
    check_entities()
    if (reader.map_id() != map_id or reader.ptr(shared_slot) != shared
            or reader.ptr(room_slot) != room or reader.ptr(data_slot) != data
            or room_state() != state or (sample is not None and sample.map_id != map_id)):
        raise RuntimeError('当前战斗房间在采样期间变化')
    return (identity, sample) if active else (None, None)


class _OwnedRoute:
    def __init__(self, state, identity):
        self._state = state
        self._identity = identity
        self._token = uuid4().hex
        self._tick = None
        self._first_live_tick = None
        self._last_seen = None
        self._has_plan = False
        self._waiting_plan = None

    def observe(self, sample, *, plan=None, target=None):
        self._state._observe_route(self, sample, plan, target)

    def pending(self):
        return self._state._route_request(self, take=False) is not None

    def take_target(self):
        return self._state._route_request(self, take=True)

    def report(self, message):
        with self._state._lock:
            if self._state._route_owner is self and self._state._target_request is None:
                self._state._route_status = message


class BattleMapState:
    """Poll on one telemetry thread. Navigation and Qt share only copied snapshots."""

    def __init__(self, *, replay_path: Path | None = None):
        self._lock = Lock()
        self._replay_path = replay_path
        self._pending_replay = None
        self._replay_queued_for = None
        self._trace = self._identity = self._battle_id = None
        self._active = self._stale = False
        self._dead = False
        self._last_tick = self._monitor_tick = self._last_pose_at = None
        self._scope_version = 0
        self._route_owner = self._target_request = None
        self._waiting_route = None
        self._route_status = ''
        self._status = '等待进入游戏对局'
        self._reader = self._pve = self._reader_process = None
        self._teammates, self._teammates_at = (), 0.0
        self._teammate_names = ()

    def _discard_request(self):
        if self._target_request is not None:
            self._target_request = None
            self._route_status = '采样中断，未应用终点'

    def _gap(self, status):
        self._status = status
        if not self._active:
            return
        if not self._stale and self._route_owner is not None:
            self._route_owner._token = uuid4().hex
        self._stale = True
        self._teammates = ()
        self._discard_request()
        self._trace.update(gap=True)

    def _end(self, status, *, waiting_scope=None, archive=False):
        self._status = status
        if self._active:
            self._trace.update(active=False, stale=False, phase='本局已结束', plan=(), exit=None)
            self._scope_version += 1
        if (archive and self._replay_path is not None and self._trace is not None
                and self._battle_id != self._replay_queued_for):
            # The monitor can confirm the end after a failed read has already frozen the trace.
            view = replay_fields(self._trace.snapshot())
            if view['replay']:
                self._pending_replay = view
                self._replay_queued_for = self._battle_id
        self._active = self._stale = False
        self._dead = False
        self._teammates = ()
        self._teammate_names = ()
        self._route_owner = self._target_request = None
        if self._waiting_route is not None and self._waiting_route._identity[:2] != waiting_scope:
            self._waiting_route = None
        self._route_status = ''

    def _expire(self, now):
        if self._active and not self._stale and now - self._last_pose_at >= _STALE_SECONDS:
            self._gap('等待新的战斗坐标')

    def _accept_pose(self, identity, sample, *, monitor=False, archive_previous=False):
        if sample.map_id != identity[2] or type(sample.client_time) is not int:
            return False
        tick = sample.client_time
        replaced = self._identity != identity or (
            monitor and self._monitor_tick is not None and tick < self._monitor_tick)
        if not self._active or replaced:
            valid = _valid_pose(sample)
            self._end('等待本局坐标', waiting_scope=identity[:2] if monitor else None,
                      archive=archive_previous and replaced and valid)
            if not valid:
                return False
            self._trace = RiftMapTrace(sample.map_id)
            self._trace.update(phase='战斗中')
            self._battle_id = self._trace.snapshot()['battle_id']
            self._identity = identity
            self._active = True
            self._scope_version += 1
            self._last_tick = self._monitor_tick = self._last_pose_at = None
        if monitor:
            self._monitor_tick = tick
        if self._last_tick is not None and tick < self._last_tick:
            return False
        if not _valid_pose(sample):
            self._last_tick = tick
            self._dead = sample.dead
            self._gap('角色死亡，等待恢复' if sample.dead else '等待有效的战斗坐标')
            return False
        if tick == self._last_tick:
            return not self._stale
        now = time.monotonic()
        if self._last_pose_at is not None:
            self._expire(now)
        self._last_tick, self._last_pose_at = tick, now
        self._dead = False
        self._stale = False
        self._status = '实时采样中'
        self._trace.update(sample=sample)
        return True

    def poll(self):
        """Capture one verified frame, returning whether the worker should poll fast."""
        try:
            return self._poll()
        finally:
            self._flush_replay()

    def _flush_replay(self):
        if self._replay_path is None:
            return
        with self._lock:
            pending, self._pending_replay = self._pending_replay, None
        if pending is None:
            return
        from .mojin_route import MOJIN_MAP_ID

        paths = [self._replay_path]
        if pending['map_id'] == MOJIN_MAP_ID:
            paths.append(mojin_replay_path(self._replay_path))
        for path in paths:
            try:
                save_battle_replay(path, pending)
            except (OSError, ValueError):
                _logger.warning('无法保存本局回放：%s', path, exc_info=True)

    def _poll(self):
        with self._lock:
            version = self._scope_version
            started = time.monotonic()
            replay_scope = (self._identity[:2] if self._replay_path is not None and self._identity is not None
                            and self._battle_id != self._replay_queued_for else None)
        scope = None
        teammates = ()
        try:
            processes = list(named_processes(_BATTLE_PROCESS))
            if len(processes) != 1:
                self.close_reader()
                self._poll_unavailable(version, '战斗端不唯一' if processes else '等待进入游戏对局',
                                       end=True, archive=not processes and _confirmed_process_exit(replay_scope))
                return False
            process = processes[0]
            scope = process.pid, process.create_time()
            if self._reader_process != scope:
                self.close_reader()
                plugin = import_plugin()
                pve = import_module('.ssjj_pve', plugin.__name__)
                reader = plugin.SSJJReader()
                if reader.pid != process.pid or not process.is_running():
                    reader.close()
                    raise RuntimeError('战斗端在连接时发生变化')
                self._reader, self._pve, self._reader_process = reader, pve, scope
            identity, sample = _read_battle(self._reader, self._pve)
            if identity is not None and _valid_pose(sample):
                teammates = self._read_teammates(identity, sample)
            if not process.is_running():
                self.close_reader()
                self._poll_unavailable(version, '战斗端已退出', end=True,
                                       archive=_confirmed_process_exit(replay_scope, scope))
                return False
        except _READ_ERRORS:
            self._poll_unavailable(version, '等待战斗状态就绪' if self._reader else '战斗状态读取暂不可用',
                                   scope=scope)
            return self._reader is not None
        archive_previous = scope == replay_scope or _confirmed_process_exit(replay_scope, scope)
        with self._lock:
            if self._scope_version == version:
                if identity is None:
                    self._teammates = ()
                    if not self._fresh_owner(scope, after=started):
                        self._end('等待进入游戏对局', waiting_scope=scope, archive=archive_previous)
                else:
                    identity = (*scope, *identity)
                    self._accept_pose(identity, sample, monitor=True, archive_previous=archive_previous)
                    if self._active and not self._stale and self._identity == identity:
                        self._teammates, self._teammates_at = teammates, started
                        if teammates:
                            self._teammate_names = tuple(name for name, _point in teammates)
        return True

    def _read_teammates(self, identity, sample):
        try:
            package = self._pve.__package__
            read_string = import_module('.ssjj_ui_state', package)._managed_string
            teammates = read_teammates(self._reader, self._pve, identity[1], read_string)
            if teammates:
                after, local = _read_battle(self._reader, self._pve)
                if after != identity or not _valid_pose(local) or local.client_time < sample.client_time:
                    return ()
            return teammates
        except (*_READ_ERRORS, TypeError, StructError):
            return ()

    def _fresh_owner(self, scope, *, after=None):
        owner = self._route_owner
        return (self._active and self._identity[:2] == scope and owner is not None
                and owner._last_seen is not None and time.monotonic() - owner._last_seen < _STALE_SECONDS
                and (after is None or owner._last_seen > after))

    def _poll_unavailable(self, version, status, *, end=False, scope=None, archive=False):
        with self._lock:
            if self._scope_version != version:
                return
            self._teammates = ()
            if end or (self._active and ((scope is not None and self._identity[:2] != scope)
                                         or time.monotonic() - self._last_pose_at >= _STALE_SECONDS)):
                self._end(status, archive=archive)
            elif not self._fresh_owner(scope):
                self._gap(status)

    def close_reader(self):
        """Release the telemetry thread's reader after it stops polling."""
        reader = self._reader
        self._reader = self._pve = self._reader_process = None
        if reader is not None:
            reader.close()

    def _attach_route(self, owner):
        self._route_owner = owner
        self._waiting_route = None
        self._route_status = ''

    @contextmanager
    def route(self, map_id, initial_sample, *, identity=None):
        owner = _OwnedRoute(self, identity)
        with self._lock:
            if (type(identity) is tuple and len(identity) == 7 and _room_scope(identity[2:])
                    and identity[2] == map_id == initial_sample.map_id and self._route_owner is None
                    and type(initial_sample.client_time) is int and _valid_pose(initial_sample)):
                owner._tick = initial_sample.client_time
                if self._active and self._identity != identity:
                    # Only the monitor can replace an already tracked room.
                    if self._waiting_route is None:
                        self._waiting_route = owner
                else:
                    if self._accept_pose(identity, initial_sample):
                        owner._last_seen = time.monotonic()
                        self._scope_version += 1
                    else:
                        # Keep the monitor's newer pose while the route catches up.
                        owner._first_live_tick = self._last_tick + int(self._stale)
                    self._attach_route(owner)
        try:
            yield owner
        finally:
            with self._lock:
                if self._waiting_route is owner:
                    self._waiting_route = None
                if self._route_owner is owner:
                    self._discard_request()
                    self._route_owner = None
                    self._trace.update(plan=(), exit=None)

    def _observe_route(self, owner, sample, plan, target):
        with self._lock:
            waiting = self._waiting_route is owner
            if not waiting and self._route_owner is not owner:
                return
            if (sample.map_id != owner._identity[2] or type(sample.client_time) is not int
                    or sample.client_time < owner._tick):
                if waiting:
                    self._waiting_route = None
                    return
                self._gap('自动寻路已失去本局坐标')
                self._route_owner = None
                self._trace.update(plan=(), exit=None)
                return
            fresh = sample.client_time > owner._tick
            owner._tick = sample.client_time
            valid_pose = _valid_pose(sample)
            if waiting:
                if valid_pose and plan is not None and (point := _point(target)) is not None:
                    owner._waiting_plan = tuple(map(tuple, plan)), point
                if not (fresh and valid_pose and self._active and self._identity == owner._identity):
                    return
                owner._first_live_tick = self._last_tick + int(self._stale)
                if owner._waiting_plan is not None:
                    plan, target = owner._waiting_plan
                    owner._waiting_plan = None
                self._attach_route(owner)
            self._accept_pose(self._identity, sample)
            if not valid_pose:
                return
            if fresh and (owner._first_live_tick is None or sample.client_time >= owner._first_live_tick):
                owner._first_live_tick = None
                owner._last_seen = time.monotonic()
            if plan is not None and (point := _point(target)) is not None:
                points = tuple(map(tuple, plan))
                self._trace.update(plan=points, exit=point)
                owner._has_plan = bool(points)

    def _target_ready(self, owner):
        return (self._active and not self._stale and owner is self._route_owner
                and owner._last_seen is not None and owner._has_plan)

    def _route_request(self, owner, *, take):
        with self._lock:
            self._expire(time.monotonic())
            if not self._target_ready(owner):
                return None
            result = self._target_request
            if take and result is not None:
                self._target_request = None
                self._route_status = '正在校验新的终点'
            return result

    def request_target(self, battle_id, route_token, point):
        point = _point(point)
        with self._lock:
            self._expire(time.monotonic())
            owner = self._route_owner
            if (owner is None or point is None or not self._target_ready(owner)
                    or route_token != owner._token or battle_id != self._battle_id):
                return False
            self._target_request = point
            self._route_status = '等待自动寻路接收新终点'
            return True

    def current_position(self, map_id):
        """Return the current battle identity and pose, never a replay or stale sample."""
        with self._lock:
            self._expire(time.monotonic())
            if self._active and not self._stale and self._identity[2] == map_id:
                return self._battle_id, self._trace.position
        return None

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            view = self._trace.snapshot() if self._trace is not None else {}
            if self._stale:
                view.update(plan=(), exit=None)
            owner = self._route_owner
            token = owner._token if owner is not None and self._target_ready(owner) else None
            teammates = self._teammates if now - self._teammates_at < _STALE_SECONDS else ()
            names = (self._teammate_names if self._active and self._dead else
                     tuple(name for name, _point in teammates))
            return dict(view, status=self._status, route_token=token, route_status=self._route_status,
                        teammates=teammates, teammate_names=names, dead=self._dead)

    def replay_snapshot(self):
        """Prefer the latest in-memory replay, then load the saved round for review."""
        with self._lock:
            if self._trace is not None:
                view = replay_fields(self._trace.snapshot())
                if view['replay']:
                    return view
        return load_battle_replay(self._replay_path) if self._replay_path is not None else {}


battle_map = BattleMapState(replay_path=LAST_BATTLE_REPLAY_PATH)
