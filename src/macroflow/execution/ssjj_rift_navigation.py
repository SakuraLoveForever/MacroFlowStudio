"""Wait for the live exit, plan locally and drive the same SSJJ battle."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import time
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from queue import Empty, Queue
from threading import Thread

import psutil

from macroflow.core.storage import BASE_DIR

from .disconnect_monitor import TARGET_PROCESS
from .memory_plugin import plugin
from .ssjj_rift_battle_state import read_battle_state
from .ssjj_rift_catalog import DRAGON_MAP_IDS
from .ssjj_navigation import (
    _CORNER_RECOVERY_DISTANCE, Route, RouteActorDead, RouteBlocked, RouteContext, RouteTelemetryTimeout, TurnFeedbackTimeout,
    WalkStalled,
    _corner, _segment_projection, _valid, follow_route,
)


POLL_MS = 250
REPLAN_POLL_MS = 10
_REPLAN_YAW_TOLERANCE = .05
SETTLEMENT_SECONDS = 20
CORRIDOR_TOLERANCE = 65
RECOVERY_POLL_SECONDS = .2
RECOVERY_READ_SECONDS = 8
_STAR_WALKER_DEPARTURE_SECONDS = 300
_SAME_ROUTE_ATTEMPTS = 3
_SAME_START_DISTANCE = 5
_LOCAL_PLAN_TIMEOUT = 8
_SHORTCUT_TIMEOUT = .08
_BLOCKED_WALK_LIMIT = 8
_LOCAL_PLAN_REQUEST_LIMIT = 16384
_LOCAL_PLAN_REPLY_LIMIT = 2 * 1024 * 1024
_HANGAR_MAP = 126005
# Measured in a normal Hangar battle: walking into the central shaft dropped
# 2865 units at gravity 2032 and cost 170 HP. Allow for mesh height rounding.
_HANGAR_SHAFT = {'center': (-2185, -385, 843), 'radius': 115, 'maxDrop': 2875}
_HANGAR_SHAFT_MIN_HP = 1000
# Archived route nodes bound the search for ledges. The planner still chooses
# and verifies the actual takeoff, landing, and route to the live exit.
_DROP_ROUTE_HINTS = {
    _HANGAR_MAP: (
        ((-1851.59, -374.13, 3683.66), (-2184.42, -393.74, 843.13)),  # 31 → 0
    ),
    121103: (
        ((2239.59, 4948.69, 809.70), (1131.59, 4034.43, 407.84)),   # 42 → 57
        ((2239.59, 4948.69, 809.70), (847.38, 5448.88, 407.84)),    # 42 → 56
        ((-2806.16, 4092.75, 809.70), (-1439.73, 4316.94, 407.84)), # 48 → 53
        ((2268.19, 6115.58, 809.70), (774.96, 5787.53, 407.84)),    # 71 → 67
    ),
}


class RiftMapLoadTimeout(RuntimeError):
    """The expected battle map did not become readable before the deadline."""


class RiftBattleLost(RuntimeError):
    """The server reported a loss for the bound battle."""


@dataclass(frozen=True)
class RiftDepartureProof:
    reason: str
    observed_at: float
    pause_generation: int


class _DeliberateDeparture(Exception):
    """The bound room met a departure trigger but has no live exit."""

    def __init__(self, proof):
        super().__init__(proof.reason)
        self.proof = proof


class NoCompleteRoute(RouteBlocked):
    """The local planner could not connect this position to any live exit."""


class LocalPlanTimeout(RouteBlocked):
    """The local planner did not finish within its per-query time budget."""


class OffMeshStart(RouteBlocked):
    """The current position could not safely walk onto the navigation mesh."""


class DropCrossingFailed(RouteBlocked):
    """The crossing itself failed after the approach was completed."""


class GroundedCorridorDeviation(RouteBlocked):
    """A same-floor deviation can be replanned before waiting for rest."""


@dataclass(frozen=True)
class DropTransition:
    kind: str
    launch: tuple[float, float, float]
    crossing: tuple[float, float, float]
    landing: tuple[float, float, float]
    speed: float | None = None
    speed_tolerance: float | None = None
    acceleration: float | None = None
    verified_walk: bool = False
    drop_count: int = 1
    handoff: tuple[float, float] | None = None


@dataclass(frozen=True)
class _TurnRetryRoute:
    origin: tuple[float, float, float]
    exits: frozenset[tuple[float, float, float]]
    route: Route
    target: tuple[float, float, float]


@dataclass
class _RiftFailureContext:
    phase: str = '加载战斗'
    sample: object | None = None
    target: tuple | None = None
    waypoint: tuple | None = None
    plans: int = 0
    on_map_update: object | None = None

    def publish(self, **fields):
        if self.on_map_update is not None:
            fields.setdefault('phase', self.phase)
            self.on_map_update(**fields)

    def observe(self, sample, **fields):
        self.sample = sample
        self.publish(sample=sample, **fields)

    def message(self, map_id, pid, reader_retries, reason):
        fields = [f'地图 {map_id or "未知"}', f'战斗 PID {pid or "未知"}', f'阶段 {self.phase}']
        if self.sample is not None:
            state = self.sample
            position = tuple(round(value, 2) for value in state.position)
            grounded = '已落地' if state.on_ground else '未落地'
            fields.append(f'最后有效坐标 {position}，朝向 {state.yaw:.2f}°，{grounded}，游戏帧 {state.client_time}')
        if self.target is not None:
            fields.append(f'撤离点 {self.target}')
        if self.waypoint is not None:
            index, total, point = self.waypoint
            fields.append(f'路线点 {index}/{total} {tuple(round(value, 2) for value in point)}')
        if self.plans:
            fields.append(f'算路尝试 {self.plans} 次')
        fields.extend((f'状态重读 {reader_retries} 次', f'原因 {reason}'))
        return '跑图失败快照：' + '；'.join(fields)


class _Victory(Exception):
    """Unwind the movement controller as soon as the server confirms victory."""


class _NavmeshWorker:
    """One planner for the currently bound battle's map."""
    def __init__(self, node, query, mesh):
        self.command = [node, str(query), str(mesh), '--worker']
        self.process = None
        self._io = None
        self._request_id = 0

    def start(self):
        if self.process is None:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL,
                                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    @staticmethod
    def _exchange(process, message, response):
        try:
            process.stdin.write(message)
            process.stdin.flush()
            reply = process.stdout.readline(_LOCAL_PLAN_REPLY_LIMIT + 1)
        except (OSError, ValueError):
            reply = b''
        response.put(reply)

    def request(self, options, checkpoint, *, timeout=None):
        self._request_id += 1
        request_id = self._request_id
        message = json.dumps({'id': request_id, 'request': options}, allow_nan=False).encode('utf-8')
        if len(message) > _LOCAL_PLAN_REQUEST_LIMIT:
            raise RuntimeError('本地导航请求过长')
        deadline = time.monotonic() + (_LOCAL_PLAN_TIMEOUT if timeout is None else timeout)
        try:
            checkpoint()
            if self.process is not None and self.process.poll() is not None:
                self.close()
            self.start()
            response = Queue(maxsize=1)
            # Windows pipes can block on writes as well as reads. Keep both off the navigation thread.
            self._io = Thread(target=self._exchange, args=(self.process, message + b'\n', response), daemon=True)
            self._io.start()
            while True:
                try:
                    line = response.get(timeout=max(0, min(.1, deadline - time.monotonic())))
                    break
                except Empty as exc:
                    checkpoint()
                    if time.monotonic() >= deadline and response.empty():
                        raise LocalPlanTimeout('本地导航计算超时') from exc
            checkpoint()
            try:
                if len(line) > _LOCAL_PLAN_REPLY_LIMIT or not line.endswith(b'\n'):
                    raise ValueError('响应长度无效')
                reply = json.loads(line)
                if (not isinstance(reply, dict) or type(reply.get('id')) is not int or reply['id'] != request_id
                        or not (set(reply) == {'id', 'result'} and isinstance(reply['result'], dict)
                                or set(reply) == {'id', 'error'} and isinstance(reply['error'], str))):
                    raise ValueError('响应标识或格式无效')
            except ValueError as exc:
                raise RuntimeError('本地导航工作进程返回无效响应') from exc
        except BaseException:
            self.close()
            raise
        if 'error' in reply:
            _raise_plan_error(reply['error'])
        return reply['result']

    def close(self):
        process, io = self.process, self._io
        if process is None:
            return
        if io is not None and io.is_alive():
            if process.poll() is None:
                process.kill()
        else:
            with suppress(BrokenPipeError):
                process.stdin.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)
        if io is not None and io.ident is not None:
            io.join(timeout=1)
            if io.is_alive():
                raise RuntimeError('本地导航工作进程管道尚未释放')
        with suppress(BrokenPipeError):
            process.stdin.close()
        process.stdout.close()
        self.process = self._io = None


def _raise_plan_error(message):
    if message == '没有通往当前撤离点的完整路径':
        raise NoCompleteRoute(message)
    if message == '角色起点不在当前楼层的可走区域内':
        raise OffMeshStart(message)
    raise RuntimeError(f'本地导航计算失败：{message}')


def _query_path(node, query, mesh, start, exits, *, checkpoint, geometry_folder=None, drop=None,
                grounded_start=False, worker=None, blocked_walks=()):
    options = {'start': start, 'exits': exits}
    if grounded_start:
        options['groundedStart'] = True
    if geometry_folder is not None:
        options['geometryFolder'] = str(geometry_folder)
    if drop is not None:
        options['drop'] = drop
    if blocked_walks:
        options['blockedWalk'] = tuple(blocked_walks)
    if worker is not None:
        data = worker.request(options, checkpoint)
        try:
            return _path_result(data, exits)
        except RuntimeError:
            worker.close()
            raise
    request = json.dumps(options, allow_nan=False)
    deadline = time.monotonic() + _LOCAL_PLAN_TIMEOUT
    with subprocess.Popen([node, str(query), str(mesh)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8',
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(request, timeout=.1)
                    break
                except subprocess.TimeoutExpired as exc:
                    request = None  # communicate() retains its original input after a timeout.
                    checkpoint()
                    if time.monotonic() >= deadline and process.poll() is None:
                        raise LocalPlanTimeout('本地导航计算超时') from exc
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise
    if process.returncode:
        detail = stderr.strip().splitlines()
        message = detail[0].removeprefix('撤离寻路失败：') if detail else '未返回错误说明'
        _raise_plan_error(message)
    try:
        data = json.loads(stdout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError('本地导航返回无效路线') from exc
    return _path_result(data, exits)


def _path_result(data, exits):
    try:
        points, target = data['points'], tuple(data['target'])
        if target not in exits:
            raise ValueError('目标与本局结算圈不符')
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError('本地导航返回无效路线') from exc
    return data, points, target


def plan_path(node, query, mesh, start, exits, *, checkpoint, geometry_folder=None, grounded_start=False, worker=None,
              blocked_walks=()):
    _, points, target = _query_path(node, query, mesh, start, exits, checkpoint=checkpoint,
                                    geometry_folder=geometry_folder, grounded_start=grounded_start, worker=worker,
                                    blocked_walks=blocked_walks)
    return points, target


def _drop_transition(data):
    def position(name):
        point = data[name]
        if (not isinstance(point, list) or len(point) != 3 or any(
                type(v) not in (int, float) or not math.isfinite(v) or abs(v) >= 1e8 for v in point)):
            raise ValueError('跨层路线坐标无效')
        return tuple(point)

    kind = data['kind']
    launch, crossing, landing = (position(name) for name in ('launch', 'crossing', 'landing'))
    speed, tolerance, acceleration = (data.get(key) for key in ('speed', 'speedTolerance', 'acceleration'))
    verified_walk = data.get('verifiedWalk', False)
    drop_count = data.get('dropCount')
    handoff = data.get('handoff')
    if (kind not in ('drop', 'jump') or math.dist(launch[:2], crossing[:2]) < 10
            or launch[2] - landing[2] < 40 or any(value is not None and (
                type(value) not in (int, float) or not math.isfinite(value) or value <= 0)
                for value in (speed, tolerance, acceleration))
            or (kind == 'jump' and None in (speed, tolerance, acceleration))
            or type(verified_walk) is not bool or (verified_walk and kind != 'drop')
            or type(drop_count) is not int or drop_count < 1):
        raise ValueError('跨层路线动作无效')
    if handoff is not None and (not verified_walk or not isinstance(handoff, list) or len(handoff) != 2
                                or any(type(v) not in (int, float) or not math.isfinite(v) for v in handoff)
                                or not 0 < handoff[0] < handoff[1] < math.dist(launch[:2], crossing[:2])):
        raise ValueError('跨层接续区域无效')
    return DropTransition(kind, launch, crossing, landing, speed, tolerance, acceleration,
                          verified_walk, drop_count, tuple(handoff) if handoff is not None else None)


def _at_drop_handoff(sample, transition):
    if transition.handoff is None or not sample.on_ground:
        return False
    x, y, z = sample.position
    launch, crossing = transition.launch, transition.crossing
    dx, dy = crossing[0] - launch[0], crossing[1] - launch[1]
    length = math.hypot(dx, dy)
    along = ((x - launch[0]) * dx + (y - launch[1]) * dy) / length
    lateral = ((y - launch[1]) * dx - (x - launch[0]) * dy) / length
    start, end = transition.handoff
    # Leave lateral margin for the remaining heading tolerance.
    return start <= along <= end and abs(lateral) <= 5 and 8 <= z - launch[2] <= 20


def _check_result(reader, map_id, *, verify_map=False):
    try:
        won = reader.read_rift_outcome()
    except plugin.SnapshotChanged:
        return False
    if (verify_map or won is not None) and reader.map_id() != map_id:
        raise RuntimeError('地图已变化，停止裂隙导航')
    if won is True:
        raise _Victory
    if won is False:
        raise RiftBattleLost('服务器已判定本局失败')
    return True


def _sample(reader, map_id):
    _check_result(reader, map_id)
    sample = reader.snapshot_stable()
    if sample.map_id != map_id:
        raise RuntimeError('地图已变化，停止裂隙导航')
    _valid(sample, map_id)
    return sample


def _read_rift_telemetry(context, read, deadline, *, on_gap=None):
    """Retry transient reads in place while no movement is requested."""
    for attempt in range(3):
        try:
            return read()
        except RuntimeError as exc:
            remaining = deadline - time.monotonic()
            if attempt == 2 or remaining <= 0 or _transient_read_error(exc) is None:
                raise
            if on_gap is not None:
                on_gap(gap=True)
            context.wait(ms=min(POLL_MS, math.ceil(remaining * 1000)))
            context.checkpoint()


def _read_exit_snapshot(reader, map_id):
    read_markers = reader.read_dragon_rift_exits if map_id in DRAGON_MAP_IDS else reader.read_rift_exits
    try:
        snapshot = read_markers()
    except plugin.SnapshotChanged:
        return None
    if snapshot is None:
        return None
    exit_map, exits = snapshot
    if exit_map != map_id:
        raise RuntimeError('地图已变化，停止裂隙导航')
    return exits


def _wait_for_room_departure(context, reader, map_id, deadline, *, read_generation, authorized=False,
                             prefer_open_circle=False, on_map_update=None, combat=None):
    """Return proof to leave an empty exit scene, or None to navigate."""
    dragon = map_id in DRAGON_MAP_IDS
    read_circle_first = dragon or authorized or prefer_open_circle
    if authorized:
        context.log('撤离点暂未开放，正在复核本局撤离条件')
    elif prefer_open_circle:
        context.log('测试本章：等待结算圈开放')
    elif dragon:
        context.log('等待龙岭迷窟撤离点开放或战斗中只剩本人')
    else:
        context.log('等待星际漫游倒计时剩余 5 分钟或战斗中只剩本人')
    previous = None
    read_exits = partial(_read_exit_snapshot, reader, map_id)
    read_state = partial(read_battle_state, reader, map_id)

    def read_frame():
        if not _check_result(reader, map_id):
            return None
        sample = reader.snapshot_stable()
        if sample.map_id != map_id:
            raise RuntimeError('地图已变化，停止裂隙导航')
        if on_map_update is not None:
            on_map_update(sample=sample)
        return sample.client_time

    while True:
        context.checkpoint()
        if time.monotonic() >= deadline:
            raise RuntimeError('等待本局撤离条件超时')
        generation = read_generation()
        frame = (_read_rift_telemetry(context, read_frame, deadline, on_gap=on_map_update)
                 if generation is not None else None)
        exits = None
        reason = None
        remaining = None
        if frame is not None:
            if read_circle_first:
                exits = _read_rift_telemetry(context, read_exits, deadline)
            if exits == () or not read_circle_first:
                remaining, players = _read_rift_telemetry(context, read_state, deadline)
                if type(players) is int and players == 1:
                    reason = '本局战斗只剩本人'
                    remaining = None
                elif (not dragon and type(remaining) in (int, float)
                      and 0 <= remaining <= _STAR_WALKER_DEPARTURE_SECONDS):
                    reason = '本局倒计时不超过 5 分钟'
                if reason and not read_circle_first:
                    exits = _read_rift_telemetry(context, read_exits, deadline)
        if time.monotonic() >= deadline:
            raise RuntimeError('等待本局撤离条件超时')
        if on_map_update is not None and exits is not None:
            on_map_update(exit=exits[0] if len(exits) == 1 else None)
        if exits and generation == read_generation():
            return None
        if reason and exits == () and type(frame) is int:
            trigger = generation, reason
            if (previous is not None and trigger == previous[0] and frame > previous[1]
                    and (remaining is None or remaining <= previous[2])):
                # Read the scene again after confirming the departure trigger. A
                # newly available exit takes priority over leaving the room.
                exits = _read_rift_telemetry(context, read_exits, deadline)
                if exits and time.monotonic() < deadline and generation == read_generation():
                    return None
                if exits == () and _check_result(reader, map_id, verify_map=True):
                    observed_at = time.monotonic()
                    if observed_at < deadline and generation == read_generation():
                        return RiftDepartureProof(f'{reason}且撤离点未开放', observed_at, generation)
                previous = None
            else:
                previous = trigger, frame, remaining
        else:
            previous = None
        if combat is not None and combat(deadline):
            previous = None
            continue
        context.wait(ms=min(20 if combat is not None else POLL_MS, max(0, math.ceil((deadline - time.monotonic()) * 1000))))


def _wait_for_circle(context, reader, map_id, deadline, *, settle=False, settle_yaw=False,
                     verifying=False, diagnostic=None, await_departure=None, combat=None):
    previous = None
    rest_deadline = None
    yaw_anchor, quiet_since, quiet_ticks = None, None, 0
    started = time.monotonic()
    report_at = started + 2
    phase = '复核撤离点' if verifying else '读取撤离点'
    timeout = ('裂隙转向重试超时，未等到位置和朝向稳定' if settle_yaw
               else '等待结算圈超时，或角色尚未落地')
    read_exits = partial(_read_exit_snapshot, reader, map_id)
    on_gap = diagnostic.publish if diagnostic is not None else None

    def sample_current():
        sample = _sample(reader, map_id)
        if diagnostic is not None:
            diagnostic.observe(sample)
        return sample

    while True:
        context.checkpoint()
        sample = _read_rift_telemetry(context, sample_current, deadline, on_gap=on_gap)
        if time.monotonic() >= deadline:
            raise RuntimeError(timeout)
        exit_sample = _read_rift_telemetry(context, read_exits, deadline)
        if diagnostic is not None and exit_sample is not None:
            diagnostic.publish(exit=exit_sample[0] if len(exit_sample) == 1 else None)
        if exit_sample == () and await_departure is not None:
            proof = await_departure(context, reader, map_id, deadline, recheck=True)
            if proof is not None:
                raise _DeliberateDeparture(proof)
            previous = None
            context.wait(ms=POLL_MS)
            continue
        exits = exit_sample or ()
        if exits and sample.on_ground:
            sample = _read_rift_telemetry(context, sample_current, deadline, on_gap=on_gap)
            if sample.on_ground:
                now = time.monotonic()
                if now >= deadline:
                    raise RuntimeError(timeout)
                if not settle:
                    return sample, exits
                if previous is None:
                    rest_deadline = now + 5
                    yaw_anchor, quiet_since, quiet_ticks = sample.yaw, now, 0
                elif sample.client_time != previous[0]:
                    resting = math.dist(sample.position, previous[1]) <= 5
                    if settle_yaw:
                        # Require fresh quiet samples before issuing another turn.
                        yaw_delta = abs((sample.yaw - yaw_anchor + 180) % 360 - 180)
                        if resting and yaw_delta < _REPLAN_YAW_TOLERANCE:
                            quiet_ticks += 1
                            if quiet_ticks >= 2 and now - quiet_since >= .05 - 1e-8:
                                return sample, exits
                        else:
                            yaw_anchor, quiet_since, quiet_ticks = sample.yaw, now, 0
                        rest_deadline = now + 5
                    elif resting:
                        return sample, exits
                if now >= rest_deadline:
                    if settle_yaw:
                        raise RouteTelemetryTimeout('角色状态快照未更新，无法重试转向')
                    raise RouteTelemetryTimeout('角色位置持续变化或遥测停更，暂时无法重算路线')
                if previous is None or sample.client_time != previous[0]:
                    previous = sample.client_time, sample.position
            else:
                previous = None
        else:
            previous = None
        if sample.on_ground and combat is not None and combat(deadline):
            previous = None
            continue
        now = time.monotonic()
        if now >= report_at:
            if not sample.on_ground:
                reason = '等待角色落地'
            elif exit_sample is None:
                reason = '场景正在变化，等待一致的撤离点坐标'
            elif not exits:
                reason = '等待游戏开放撤离点'
            else:
                reason = '等待位置和朝向稳定' if settle_yaw else '等待位置稳定'
            context.log(f'{phase}：{reason}（已等 {now - started:.1f} 秒）')
            report_at = now + 5
        context.wait(ms=REPLAN_POLL_MS if settle and exits else 20 if combat is not None else POLL_MS)


def _corridor_waypoint(points, index, position, *, grounded=False):
    """Consume consecutive portal crossings, stopping at the first required turn."""
    next_index = None
    closest = math.inf
    closest_same_floor = False
    while True:
        start, end = points[index - 1], points[index]
        nearest, along = _segment_projection(position, start, end)
        distance = math.dist(position, nearest)
        same_floor = abs(position[2] - nearest[2]) <= 25
        if distance < closest:
            closest, closest_same_floor = distance, same_floor
        corner = _corner(points, index)
        if same_floor:
            if distance <= CORRIDOR_TOLERANCE:
                next_index = index
            elif corner and along >= 1 and distance <= _CORNER_RECOVERY_DISTANCE:
                # Keep this turn active when the character slides straight past it.
                extended = tuple(a + along * (b - a) for a, b in zip(start[:2], end[:2]))
                if math.dist(position[:2], extended) <= 25:
                    next_index = index
        if along < 1 or corner:
            break
        index += 1
    if next_index is None:
        coordinates = tuple(round(value, 2) for value in position)
        error_type = GroundedCorridorDeviation if grounded and closest_same_floor else RouteBlocked
        raise error_type(f'角色偏离导航通路（坐标 {coordinates}，偏差 {closest:.1f}）')
    return next_index


def navigate(context, reader, planner, follow, *, map_id, timeout_seconds, find_drop=None, cross=None,
             diagnostic=None, on_result_wait=None, await_departure=None, blocked_walks=None, checked_start=False,
             on_map_update=None, combat=None):
    deadline = time.monotonic() + timeout_seconds
    diagnostic = diagnostic if diagnostic is not None else _RiftFailureContext(on_map_update=on_map_update)
    context.log('等待本局撤离点开放，龙岭迷窟需先开启三个宝箱' if map_id in DRAGON_MAP_IDS
                else '等待本局结算圈出现')
    retry = turn_retry = False
    replan_exits = ()
    failed_start = failed_exits = None
    failed_attempts = 0
    failed_timeout = False
    tried_drops = []
    if blocked_walks is None:
        blocked_walks = []
    turn_route = None
    try:
        while True:
            diagnostic.phase = '等待位置稳定后重算' if retry else '读取角色位置和撤离点'
            exits, replan_exits = replan_exits, ()
            if exits:
                # Plan from a fresh pose and the last confirmed target. Check the
                # live target again before issuing any movement on the new route.
                context.checkpoint()
                sample = _read_rift_telemetry(context, partial(_sample, reader, map_id), deadline,
                                              on_gap=diagnostic.publish)
                diagnostic.observe(sample)
                if time.monotonic() >= deadline:
                    raise RuntimeError('本局导航重试超时')
                if not sample.on_ground:
                    exits = ()
            if not exits:
                sample, exits = _wait_for_circle(context, reader, map_id, deadline,
                                                 settle=retry, settle_yaw=turn_retry, diagnostic=diagnostic,
                                                 await_departure=await_departure, combat=combat)
            diagnostic.phase = '规划路线'
            diagnostic.target = exits[0] if len(exits) == 1 else None
            diagnostic.waypoint = None
            next_result_check = 0.0
            live_exits = ()
            reuse, turn_route = turn_route, None
            reusable = None

            def check_progress(state, index):
                nonlocal next_result_check, reusable
                if reusable is not None and state.position != reusable.origin:
                    reusable = None
                diagnostic.waypoint = (index + 1, len(route.points), route.points[index]) if index else None
                diagnostic.observe(state, waypoint=index + 1 if index else None)
                now = time.monotonic()
                if now >= next_result_check:
                    _check_result(reader, map_id)
                    next_result_check = now + POLL_MS / 1000
                if now >= deadline:
                    raise RuntimeError('本局导航超时，未收到服务器胜利确认')
                next_index = (_corridor_waypoint(route.points, index, state.position, grounded=state.on_ground)
                              if index else 0)
                return state, next_index

            try:
                transition = None
                if reuse is not None and sample.position == reuse.origin and frozenset(exits) == reuse.exits:
                    route, target = reuse.route, reuse.target
                    current, live_exits = sample, exits
                    context.log('已复核角色和撤离点，沿用原路线重试转向')
                else:
                    diagnostic.plans += 1
                    diagnostic.publish(plan=(), crossing=(), waypoint=None, replans=diagnostic.plans - 1)
                    origin = sample.position
                    plan_started = time.monotonic()
                    try:
                        try:
                            points, target = planner(origin, exits)
                        except NoCompleteRoute:
                            plan = find_drop(origin, exits, tuple(tried_drops)) if find_drop else None
                            if plan is None:
                                raise
                            points, target, transition = plan
                    finally:
                        elapsed = time.monotonic() - plan_started
                        if elapsed >= 1:
                            context.log(f'本地路线检查耗时 {elapsed:.1f} 秒')
                    failed_attempts = 0
                    route = Route(map_id, points)
                    diagnostic.target = target
                    diagnostic.phase = '复核角色位置和撤离点'
                    current, live_exits = _wait_for_circle(context, reader, map_id, deadline,
                                                           settle=turn_retry, settle_yaw=turn_retry,
                                                           verifying=True, diagnostic=diagnostic,
                                                           await_departure=await_departure, combat=combat)
                    if target not in live_exits:
                        raise RouteBlocked('算路期间结算圈位置发生变化')
                    if (math.dist(current.position, route.points[0]) > 35
                            or (checked_start and transition is None and math.dist(current.position, origin) > 5)):
                        raise RouteBlocked('算路期间角色位置发生变化')
                    exit_set = frozenset(exits)
                    # Drop plans also depend on the game's live movement settings.
                    if transition is None and current.position == origin and exit_set == frozenset(live_exits):
                        reusable = _TurnRetryRoute(origin, exit_set, route, target)
                diagnostic.target = target
                diagnostic.phase = '走向跨层入口' if transition is not None else '走向结算圈'
                crossing = (transition.launch, transition.crossing, transition.landing) if transition is not None else ()
                diagnostic.publish(plan=tuple(route.points), crossing=crossing, exit=target, waypoint=None)
                if transition is not None:
                    height = transition.launch[2] - transition.landing[2]
                    if transition.drop_count > 1:
                        context.log(f'已校验 {transition.drop_count} 段跨层路线，本段预计下降 {height:.0f} 个单位')
                    else:
                        context.log(f'已找到跨层路线，预计下降 {height:.0f} 个单位')
                    try:
                        cross(route, transition, check_progress)
                    except DropCrossingFailed:
                        tried_drops.append(transition)
                        raise
                    diagnostic.phase = '跨层后重新规划'
                    diagnostic.publish(plan=(), crossing=(), waypoint=None)
                    retry, turn_retry = True, False
                    continue
                context.log(f'已规划到结算圈 {target}，共 {len(route.points)} 个路径点')
                if math.dist(current.position, route.points[-1]) > 15:
                    follow(route, check_progress)
                diagnostic.phase = '等待服务器确认'
                diagnostic.publish(waypoint=len(route.points))
                context.log('已走到结算圈附近，等待服务器确认')
                result_deadline = min(deadline, time.monotonic() + SETTLEMENT_SECONDS)
                check_settlement = partial(_check_result, reader, map_id, verify_map=True)
                if on_result_wait is not None:
                    on_result_wait(True)
                try:
                    while True:
                        context.checkpoint()
                        _read_rift_telemetry(context, check_settlement, result_deadline)
                        if combat is not None and combat(result_deadline):
                            continue
                        remaining = result_deadline - time.monotonic()
                        if remaining <= 0:
                            raise RouteBlocked('已到达结算圈附近，未收到服务器胜利确认')
                        context.wait(ms=min(20 if combat is not None else POLL_MS, math.ceil(remaining * 1000)))
                finally:
                    if on_result_wait is not None:
                        on_result_wait(False)
            except TurnFeedbackTimeout as exc:
                context.release()
                diagnostic.publish(phase='等待位置和朝向稳定', reason=str(exc))
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'裂隙转向重试超时：{exc}') from exc
                turn_route = reusable
                context.log(f'{exc}，等位置和朝向稳定后复核撤离路线')
                retry = turn_retry = True
            except (NoCompleteRoute, OffMeshStart, LocalPlanTimeout) as exc:
                context.release()
                diagnostic.publish(phase='复核位置并重算', plan=(), crossing=(), waypoint=None, reason=str(exc))
                exit_set = frozenset(exits)
                timed_out = isinstance(exc, LocalPlanTimeout)
                if (not failed_attempts or timed_out != failed_timeout or exit_set != failed_exits
                        or math.dist(sample.position, failed_start) > _SAME_START_DISTANCE):
                    failed_start, failed_exits, failed_attempts = sample.position, exit_set, 0
                    failed_timeout = timed_out
                failed_attempts += 1
                if timed_out and failed_attempts >= _SAME_ROUTE_ATTEMPTS:
                    raise RuntimeError(f'地图 {map_id} 连续 {failed_attempts} 次本地导航计算超时') from exc
                if isinstance(exc, OffMeshStart):
                    position = tuple(round(value, 2) for value in sample.position)
                    message = f'坐标 {position} 附近没有经碰撞校验的同层接入路线'
                    if failed_attempts >= _SAME_ROUTE_ATTEMPTS:
                        raise OffMeshStart(f'地图 {map_id} 连续 {failed_attempts} 次检查：{message}') from exc
                else:
                    message = str(exc)
                if failed_attempts >= _SAME_ROUTE_ATTEMPTS:
                    nearest = min(exits, key=lambda point: math.dist(point, sample.position))
                    height = abs(sample.position[2] - nearest[2])
                    routes = '可验证的步行或跨层路线' if find_drop else '可步行到撤离点的路线'
                    raise NoCompleteRoute(f'地图 {map_id} 连续 {failed_attempts} 次未找到{routes}。'
                                          f'角色与最近撤离点的高度差约 {height:.0f} 个单位。') from exc
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'本局导航重试超时：{exc}') from exc
                context.log(f'{message}，正在重新读取角色和撤离点后重试（{failed_attempts}/{_SAME_ROUTE_ATTEMPTS}）')
                retry, turn_retry = True, False
            except RouteBlocked as exc:
                context.release()
                failed_attempts = 0
                diagnostic.publish(phase='复核位置并重算', plan=(), crossing=(), waypoint=None, reason=str(exc),
                                   **({'blocked': exc.segment[0]} if isinstance(exc, WalkStalled) else {}))
                if isinstance(exc, WalkStalled):
                    if len(blocked_walks) >= _BLOCKED_WALK_LIMIT:
                        raise NoCompleteRoute('本局多次遇到无法通过的步行路段') from exc
                    blocked_walks.append(exc.segment)
                    context.log('已记录本局卡住的方向，下一次规划将绕开该路段')
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'本局导航重试超时：{exc}') from exc
                retry, turn_retry = not isinstance(exc, GroundedCorridorDeviation), False
                if not retry:
                    replan_exits = live_exits
                recovery = '等位置稳定后重新算路' if retry else '立即读取当前位置并重新算路'
                context.log(f'{exc}，{recovery}')
    except _DeliberateDeparture as exc:
        return {'map_id': map_id, 'departure': exc.proof}
    except (_Victory, RouteActorDead) as exc:
        if isinstance(exc, RouteActorDead):
            context.release()
            diagnostic.publish(gap=True, reason=str(exc))
            try:
                _check_result(reader, map_id, verify_map=True)
            except _Victory:
                pass  # The victory frame can also remove the controlled actor.
            else:
                raise NoCompleteRoute(str(exc)) from exc
        context.log('服务器已确认本局胜利')
        return {'map_id': map_id, 'won': True}


@contextmanager
def _bound_battle_reader(player, expected_pid, expected_map_id, load_timeout_seconds, *,
                         process, battle_window, require_fresh=False):
    from .player.control import PlaybackStopped

    if player.stop_event.is_set():
        raise PlaybackStopped()
    try:
        process_name = process.name()
    except psutil.NoSuchProcess as exc:
        raise RuntimeError(f'本次房间的战斗进程（PID {expected_pid}）已退出或不存在') from exc
    if process_name.casefold() != TARGET_PROCESS.casefold():
        raise RuntimeError(f'本次房间的战斗进程已变化（PID {expected_pid}）')

    deadline = time.monotonic() + load_timeout_seconds
    reader = None
    last = None
    previous_tick = None
    fresh = False
    next_window_check = 0.0
    window_ready = not require_fresh or battle_window is None
    with ExitStack() as stack:
        while True:
            if player.paused:
                next_window_check = 0.0
                window_ready = not require_fresh or battle_window is None
            deadline += player.wait_while_paused()
            if player.stop_event.is_set():
                raise PlaybackStopped()
            if not process.is_running():
                raise RuntimeError(f'本次房间的战斗进程（PID {expected_pid}）已退出')
            now = time.monotonic()
            if now >= deadline:
                if require_fresh:
                    if previous_tick is not None:
                        if not window_ready:
                            raise plugin.GameNotForeground('游戏不在前台：本局战斗窗口未恢复焦点')
                        if not fresh:
                            raise RouteTelemetryTimeout('本局角色快照未更新，重新读取超时') from last
                    raise RiftMapLoadTimeout(f'本局地图 {expected_map_id} 状态重读超时') from last
                raise RiftMapLoadTimeout(f'等待地图 {expected_map_id} 加载超时') from last
            if require_fresh and battle_window is not None and now >= next_window_check:
                next_window_check = now + .5
                window_ready = battle_window.is_foreground()

            try:
                if reader is None:
                    reader = stack.enter_context(plugin.SSJJReader())
                    if reader.pid != expected_pid:
                        raise RuntimeError(f'战斗进程不符，预期 PID {expected_pid}，实际 PID {reader.pid}')
                sample = reader.snapshot()
            except (plugin.GameUnavailable, plugin.SnapshotChanged, psutil.NoSuchProcess) as exc:
                last = exc
            except KeyError as exc:
                if reader is not None or exc.args not in (('Assembly-CSharp',), ('SSJJEntitas_Library',)):
                    raise
                last = exc
            except RuntimeError as exc:
                if not str(exc).startswith(('尚未加载游戏类：', '未找到已加载的 Mono 模块',
                                            '无效的 Mono 类缓存', '本人角色状态尚未就绪',
                                            '角色字段尚无有效值：')):
                    raise
                last = exc
            else:
                if sample.map_id:
                    if sample.map_id != expected_map_id:
                        raise RuntimeError(f'战斗地图不符，预期 {expected_map_id}，实际 {sample.map_id}')
                    fresh = True
                    if require_fresh:
                        # Let Rift check the bound battle result before acting on death.
                        if not sample.dead:
                            _valid(sample, expected_map_id)
                        fresh = previous_tick is not None and sample.client_time != previous_tick
                        previous_tick = sample.client_time
                    if player.stop_event.is_set():
                        raise PlaybackStopped()
                    if not process.is_running():
                        raise RuntimeError(f'本次房间的战斗进程（PID {expected_pid}）已退出')
                    if fresh and window_ready and time.monotonic() < deadline:
                        yield reader
                        return

            if player.stop_event.wait(max(0, min(.1, deadline - time.monotonic()))):
                raise PlaybackStopped()


def _transient_read_error(error):
    while error is not None:
        if isinstance(error, RouteTelemetryTimeout):
            return str(error).removesuffix('，停止跑图')
        if isinstance(error, (RiftMapLoadTimeout, plugin.SnapshotChanged)):
            return str(error)
        if isinstance(error, plugin.GameUnavailable):
            if str(error).startswith(('无效的游戏内存范围', '游戏状态读取失败',
                                      '尚未进入对局', '当前未进入地图')):
                return '战斗状态暂时不可读'
            if str(error).startswith('游戏不在前台'):
                return str(error)
        if isinstance(error, RuntimeError) and str(error).startswith((
                '本人角色状态尚未就绪', '角色字段尚无有效值：')):
            return '角色状态暂未就绪'
        error = error.__cause__
    return None


def _can_walk_hangar_shaft(reader):
    state = reader.snapshot_stable(include_details=True)
    _valid(state, _HANGAR_MAP)
    hp = state.details.hp if state.details else None
    return hp is not None and math.isfinite(hp) and hp >= _HANGAR_SHAFT_MIN_HP


def _traverse_drop(context, reader, map_id, transition, check):
    launch, crossing = transition.launch, transition.crossing
    distance = math.dist(launch[:2], crossing[:2])
    direction = ((crossing[0] - launch[0]) / distance, (crossing[1] - launch[1]) / distance)
    heading = math.degrees(math.atan2(direction[1], direction[0]))
    destination = sum((b - a) * axis for a, b, axis in zip(launch[:2], transition.landing[:2], direction))
    deadline = time.monotonic() + 8
    previous = None
    speed = 0.0
    airborne = jumped = False
    try:
        if transition.verified_walk and not _can_walk_hangar_shaft(reader):
            raise RouteBlocked('当前血量不足以通过机库竖井')
        while time.monotonic() < deadline:
            context.checkpoint()
            state = reader.snapshot_stable()
            _valid(state, map_id)
            check(state, 0)
            x, y, z = state.position
            along = (x - launch[0]) * direction[0] + (y - launch[1]) * direction[1]
            lateral = (y - launch[1]) * direction[0] - (x - launch[0]) * direction[1]
            if previous is not None:
                elapsed = (state.client_time - previous[0]) / 1000
                if elapsed <= 0:
                    context.wait(ms=10)
                    continue
                speed = (along - previous[1]) / elapsed
            previous = state.client_time, along
            if state.on_ground and z < launch[2] - 40:
                if transition.verified_walk and abs(z - transition.landing[2]) > 35:
                    break
                context.log('跨层后已落地，按实际落点重新算路')
                return
            if state.on_ground and (airborne or along > distance + 35):
                break
            airborne = airborne or not state.on_ground
            if abs(lateral) > 15 or abs((state.yaw - heading + 180) % 360 - 180) > 3:
                if not airborne:
                    break
                context.release()
            elif (transition.kind == 'jump' and not jumped and state.on_ground
                  and along + max(0, speed) * .01 >= -7):
                if along + max(0, speed) * .01 > 7 or abs(z - launch[2]) > 20:
                    break
                if (transition.speed is not None
                        and abs(speed - transition.speed) > transition.speed_tolerance):
                    if along >= 12 or speed > transition.speed + transition.speed_tolerance:
                        break
                    context.move(forward=True)
                    context.wait(ms=10)
                    continue
                context.move(forward=True, jump=True)
                context.wait(ms=45)
                jumped = True
                continue
            elif jumped and state.on_ground and along > 25:
                break
            elif not airborne or (not transition.verified_walk and along < distance - 10):
                context.move(forward=True)
            else:
                drift = (speed * abs(speed) / (2 * transition.acceleration)
                         if transition.acceleration else speed * .16)
                if transition.verified_walk:
                    drift += speed * .02  # Same input delay allowance as the planner.
                remaining = destination - along - drift
                context.move(forward=remaining > 6, backward=remaining < -6)
            context.wait(ms=10)
        raise DropCrossingFailed('跨层动作未到达下层，正在更换通行位置')
    finally:
        context.release()


class _RiftCombat:
    """Fight through the already bound Rift reader and input channel."""

    def __init__(self, context, reader, map_id, player, deadline):
        from tools.ssjj_challenge_battle import ChallengeStopped, bind_route_combat

        self.context, self.reader, self.map_id = context, reader, map_id
        self.deadline = deadline
        _check_result(reader, map_id, verify_map=True)
        try:
            self.session = bind_route_combat(reader, context, map_id, player=player, deadline=deadline)
        except ChallengeStopped:
            _check_result(reader, map_id, verify_map=True)
            raise
        self.exits = None

    def _departure_due(self, exits):
        if exits != ():
            return False
        remaining, players = read_battle_state(self.reader, self.map_id)
        return players == 1 or (self.map_id not in DRAGON_MAP_IDS and remaining is not None
                               and 0 <= remaining <= _STAR_WALKER_DEPARTURE_SECONDS)

    def checkpoint(self):
        self.context.checkpoint()
        _check_result(self.reader, self.map_id, verify_map=True)
        if time.monotonic() >= self.session.deadline:
            raise RuntimeError('本局导航超时，未收到服务器胜利确认')
        exits = _read_exit_snapshot(self.reader, self.map_id)
        return exits is not None and (exits != self.exits or self._departure_due(exits))

    def _settled(self):
        _check_result(self.reader, self.map_id, verify_map=True)
        raise RuntimeError('接战已结束，但未收到裂隙服务器胜利确认')

    def fight(self, deadline):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled, _aim

        self.session.deadline = min(deadline, self.deadline)
        self.context.checkpoint()
        _check_result(self.reader, self.map_id, verify_map=True)
        self.exits = _read_exit_snapshot(self.reader, self.map_id)
        if self._departure_due(self.exits):
            return False
        try:
            state = self.session.player()
            if not state.on_ground:
                return False
            observation = self.session.nearby_frame(state.position)
            if observation is None:
                return False
            self.context.release()
            _aim(self.session, engage_distance=300, aim_distance=8000, initial_frame=observation.frame,
                 initial_sampled_at=observation.sampled_at, checkpoint=self.checkpoint)
            return True
        except ChallengeBattleSettled:
            self._settled()
        except RouteActorDead:
            # The departure wait can outlive the actor. Its original loop owns the result/deadline.
            _check_result(self.reader, self.map_id, verify_map=True)
            return False

    def follow(self, route, check, **options):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled, follow_combat_route

        self.session.deadline = self.deadline
        self.exits = _read_exit_snapshot(self.reader, self.map_id)
        try:
            return follow_combat_route(self.context, route, session=self.session, on_progress=check,
                                       checkpoint=self.checkpoint, can_fight=lambda sample, _index: sample.on_ground,
                                       follow=follow_route, **options)
        except ChallengeBattleSettled:
            self._settled()


def _drive_rift(player, reader, map_id, timeout_seconds, mark_ready, battle_window, diagnostic, *,
                context_factory=None, retry_deadline=None, on_result_wait=None, await_departure=None, blocked_walks=None):
    marker_reader = 'read_dragon_rift_exits' if map_id in DRAGON_MAP_IDS else 'read_rift_exits'
    if not all(callable(getattr(reader, method, None)) for method in (marker_reader, 'read_rift_outcome')):
        raise RuntimeError('本机 SSJJ 内存插件需要支持裂隙结算圈和胜负状态读取')
    node = shutil.which('node')
    query = BASE_DIR / 'tools' / 'ssjj_navmesh' / 'query.mjs'
    mesh = BASE_DIR / '.deps' / 'ssjj-navmesh' / f'{map_id}.navmesh'
    if not mesh.is_file():
        raise RuntimeError(f'地图 {map_id} 尚未生成导航网格，见 docs/ssjj-rift-navigation.md')
    if not node or not query.is_file():
        raise RuntimeError('本地导航需要 Node.js 和源码目录中的寻路工具')
    if context_factory is None:
        from .background_policy import player_no_focus

        if player_no_focus(player) and battle_window is not None and not battle_window.is_foreground():
            hwnd = reader.game_window()
            if not hwnd:
                raise RuntimeError('找不到本局战斗窗口，未开始裂隙导航。')
            player._prepare_foreground_input(hwnd, '裂隙导航')
        context = RouteContext(player, reader, map_id, activate_while_walking=False, battle_window=battle_window)
    else:
        from .background_policy import background_binding
        with background_binding(player, '裂隙导航'):
            context = context_factory(player, reader, map_id)
    from .ssjj_rift_input import _ProcessRoute
    try:
        if isinstance(context, _ProcessRoute):
            context.enable_combat()
    except BaseException:
        context.close()
        raise
    worker = _NavmeshWorker(node, query, mesh)
    if blocked_walks is None:
        blocked_walks = []

    def check_shortcut(start, end):
        try:
            reply = worker.request({'shortcut': (start, end), 'geometryFolder': str(geometry_folder),
                                    'blockedWalk': tuple(blocked_walks)}, context.checkpoint, timeout=_SHORTCUT_TIMEOUT)
        except LocalPlanTimeout:
            return False
        return reply.get('clear') is True

    def walk(route, check, *, final_yaw=None, finish_near=None):
        try:
            return combat.follow(route, check, strict_path=True,
                                start_index=1, final_yaw=final_yaw,
                                terminal_tolerance=12 if final_yaw is not None else 20, finish_near=finish_near,
                                check_shortcut=check_shortcut if geometry_folder and final_yaw is None else None,
                                continuous_walk=True)
        except plugin.GameUnavailable:
            context.release()
            context.wait(ms=0)
            try:
                _check_result(reader, map_id)
            except (OSError, plugin.GameUnavailable):
                pass  # A closed process cannot confirm an outcome.
            raise

    geometry_root = BASE_DIR / '研究' / 'SSJJ-map-analysis' / 'output' / 'maps' / f'maps_map{map_id}'
    geometry_folders = [path.parent for path in geometry_root.glob('*/geometry.json')]
    geometry_folder = geometry_folders[0] if len(geometry_folders) == 1 else None
    read_movement = getattr(reader, 'read_rift_movement', None)

    def find_drop(start, exits, tried):
        if geometry_folder is None or not callable(read_movement):
            context.log('跨层寻路所需的地图碰撞导出或本地读取器未就绪')
            return None
        try:
            movement_map, physics = read_movement()
        except (plugin.SnapshotChanged, plugin.GameUnavailable):
            context.log('本局跨层运动参数暂不可读')
            return None
        if movement_map != map_id:
            raise RuntimeError('地图已变化，停止裂隙导航')
        gravity = physics['gravity'] * physics.get('gravityFactor', 1)
        velocity = physics['jumpVelocity']
        ground_speed, air_acceleration = physics.get('groundSpeed'), physics.get('airAcceleration')
        if (gravity <= 0 or velocity <= 0 or physics['weightless'] or not ground_speed
                or not air_acceleration):
            context.log('本局移动速度或重力参数尚无法用于跨层寻路')
            return None
        # A jump adds vertical energy. Apply the same landing speed limit to
        # both kinds of move without charging jump energy to a walk-off.
        max_drop = max_jump_drop = 20000
        if physics['fallDamage']:
            max_drop = 1400 ** 2 / (2 * gravity)
            max_jump_drop = max(0, (1400 ** 2 - velocity ** 2) / (2 * gravity))
        options = {'physics': {'gravity': gravity, 'jumpVelocity': velocity, 'maxDrop': max_drop,
                               'maxJumpDrop': max_jump_drop,
                               'groundSpeed': ground_speed, 'airAcceleration': air_acceleration},
                   'avoid': [[step.launch, step.landing] for step in tried[-32:]]}
        if route_hints := _DROP_ROUTE_HINTS.get(map_id):
            options['routeHints'] = route_hints
        if (map_id == _HANGAR_MAP and max_drop < _HANGAR_SHAFT['maxDrop'] and gravity <= 2032
                and _can_walk_hangar_shaft(reader)):
            options['verifiedWalk'] = _HANGAR_SHAFT
        data, points, target = _query_path(node, query, mesh, start, exits, checkpoint=context.checkpoint,
                                          geometry_folder=geometry_folder, drop=options, grounded_start=True,
                                          worker=worker, blocked_walks=blocked_walks)
        try:
            transition = _drop_transition(data['transition'])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError('本地导航返回无效的跨层路线') from exc
        return points, target, transition

    def cross(route, transition, check):
        launch, crossing = transition.launch, transition.crossing
        heading = math.degrees(math.atan2(crossing[1] - launch[1], crossing[0] - launch[0]))
        handed_off = False

        def finish_near(sample):
            nonlocal handed_off
            handed_off = _at_drop_handoff(sample, transition)
            return handed_off

        start = walk(route, check, final_yaw=heading, finish_near=finish_near if transition.handoff else None)
        if handed_off and not _at_drop_handoff(start, transition):
            raise RouteBlocked('对准竖井期间角色已滑出接续区域')
        diagnostic.phase = '跨层移动'
        _traverse_drop(context, reader, map_id, transition, check)

    try:
        ready_deadline = mark_ready()
        combat = _RiftCombat(context, reader, map_id, player, ready_deadline)
        if await_departure is not None:
            departure = await_departure

            def await_departure(context, reader, map_id, deadline, *, recheck=False):
                return departure(context, reader, map_id, deadline, recheck=recheck, combat=combat.fight)
        with suppress(OSError):
            worker.start()  # Load the mesh while the battle waits for extraction to open.
        if await_departure is not None:
            retry_deadline = ready_deadline
            diagnostic.phase = '等待本局撤离条件'
            try:
                proof = await_departure(context, reader, map_id, retry_deadline)
            except _Victory:
                context.log('服务器已确认本局胜利')
                return {'map_id': map_id, 'won': True}
            if proof is not None:
                return {'map_id': map_id, 'departure': proof}
        if retry_deadline is not None:
            timeout_seconds = retry_deadline - time.monotonic()
            if timeout_seconds <= 0:
                raise RuntimeError('本局导航重试超时：重新准备导航时已到本局截止时间')
        return navigate(context, reader, partial(plan_path, node, query, mesh,
                                                checkpoint=context.checkpoint, geometry_folder=geometry_folder,
                                                grounded_start=True, worker=worker, blocked_walks=blocked_walks), walk,
                        map_id=map_id, timeout_seconds=timeout_seconds, find_drop=find_drop, cross=cross,
                        diagnostic=diagnostic, on_result_wait=on_result_wait, await_departure=await_departure,
                        combat=combat.fight,
                        blocked_walks=blocked_walks, checked_start=geometry_folder is not None)
    except _Victory:
        context.log('服务器已确认本局胜利')
        return {'map_id': map_id, 'won': True}
    finally:
        try:
            context.close()
        finally:
            worker.close()


def run_rift_navigation(player, *, timeout_seconds, expected_map_id=None, expected_pid=None,
                        expected_process=None, load_timeout_seconds=30, on_ready=None, context_factory=None,
                        on_result_wait=None, room_departure=None, prefer_open_circle=False, on_map_update=None):
    from .player.control import PlaybackStopped
    from .ssjj_rift_window import BattleWindowGuard

    if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 3600):
        raise ValueError('结算圈等待时间必须大于 0 秒且不超过 3600 秒')
    if expected_map_id is not None or expected_pid is not None:
        if any(type(value) is not int or value <= 0 for value in (expected_map_id, expected_pid)):
            raise ValueError('房间导航需要指定有效的地图和战斗进程')
    if expected_process is not None and expected_process.pid != expected_pid:
        raise ValueError('已确认的战斗进程与预期 PID 不符')
    if room_departure is not None and (expected_pid is None or not callable(room_departure)):
        raise ValueError('房间撤离策略需要绑定战斗进程和地图')
    if context_factory is not None and (expected_process is None or not callable(context_factory)):
        raise ValueError('后台导航需要已确认的战斗进程和输入上下文工厂')
    if (type(load_timeout_seconds) not in (int, float) or not math.isfinite(load_timeout_seconds)
            or not 0 < load_timeout_seconds <= 120):
        raise ValueError('关卡加载等待时间必须大于 0 秒且不超过 120 秒')
    process = expected_process
    deadline = None
    reason = None
    retries = 0
    focus_pending = False
    departure_started = False
    diagnostic = _RiftFailureContext(on_map_update=on_map_update)
    wait_for_departure = _wait_for_room_departure
    if on_map_update is not None:
        wait_for_departure = partial(wait_for_departure, on_map_update=diagnostic.publish)

    def await_departure(context, reader, map_id, deadline, *, recheck=False, combat=None):
        nonlocal departure_started
        if departure_started and not recheck:
            return None
        proof = wait_for_departure(context, reader, map_id, deadline, read_generation=room_departure,
                                   authorized=departure_started, prefer_open_circle=prefer_open_circle, combat=combat)
        departure_started = departure_started or proof is None
        return proof

    def mark_ready():
        nonlocal deadline
        if deadline is None:
            deadline = time.monotonic() + timeout_seconds
            if on_ready is not None:
                on_ready()
        return deadline

    battle_window = None
    blocked_walks = []
    try:
        while True:
            if player.stop_event.is_set():
                raise PlaybackStopped()
            remaining = timeout_seconds if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f'本局导航重试超时：{reason}')
            if focus_pending:
                if not process.is_running():
                    raise RuntimeError('原战斗进程已退出，无法继续导航')
                if player.paused:
                    player.wait_while_paused()
                    continue
                if not battle_window.is_foreground():
                    if player.stop_event.wait(min(RECOVERY_POLL_SECONDS, max(0, deadline - time.monotonic()))):
                        raise PlaybackStopped()
                    continue
                focus_pending = False
                player._log_event('本局战斗窗口已回到前台，正在重新读取本局状态')
            try:
                if expected_pid is not None:
                    if process is None:
                        process = psutil.Process(expected_pid)
                    if battle_window is None and context_factory is None:
                        battle_window = BattleWindowGuard(process)
                    reader_context = _bound_battle_reader(
                        player, expected_pid, expected_map_id,
                        min(RECOVERY_READ_SECONDS, remaining) if deadline is not None else load_timeout_seconds,
                        process=process, battle_window=battle_window, require_fresh=deadline is not None)
                else:
                    reader_context = plugin.SSJJReader()
                with reader_context as reader:
                    if expected_pid is None:
                        expected_map_id = reader.snapshot_stable().map_id
                        expected_pid = reader.pid
                        process = psutil.Process(expected_pid)
                        battle_window = BattleWindowGuard(process)
                    remaining = timeout_seconds if deadline is None else deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError(f'本局导航重试超时：{reason}')
                    return _drive_rift(player, reader, expected_map_id, remaining, mark_ready, battle_window,
                                       diagnostic, context_factory=context_factory, retry_deadline=deadline,
                                       on_result_wait=on_result_wait,
                                       await_departure=await_departure if room_departure is not None else None,
                                       blocked_walks=blocked_walks)
            except psutil.NoSuchProcess as exc:
                raise RuntimeError('原战斗进程已退出，无法继续导航') from exc
            except RuntimeError as exc:
                if deadline is None:
                    if expected_pid is None and str(exc).startswith('尚未加载游戏类：'):
                        raise RuntimeError('暂时读不到关卡状态。请进入关卡并等待加载完成后重试。') from exc
                    raise
                reason = _transient_read_error(exc)
                if reason is None:
                    raise
                if reason.startswith('游戏不在前台') and battle_window is not None:
                    focus_pending = True
                    reason = '战斗窗口失焦，等待本局战斗窗口恢复前台'
                retries += 1
                diagnostic.publish(phase='重新读取本局状态', gap=True, plan=(), crossing=(), waypoint=None, reason=reason)
                player._log_event(reason if focus_pending else f'{reason}，正在重新读取本局状态（第 {retries} 次）')
                if player.stop_event.wait(min(RECOVERY_POLL_SECONDS, max(0, deadline - time.monotonic()))):
                    raise PlaybackStopped()
    except PlaybackStopped:
        raise
    except Exception as exc:
        if not player.stop_event.is_set():
            player._log_event(diagnostic.message(expected_map_id, expected_pid, retries, str(exc)))
        raise
