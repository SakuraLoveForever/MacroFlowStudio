"""Taught routes in SSJJ raw coordinates (XY horizontal, Z height)."""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import threading
import time
from dataclasses import InitVar, dataclass, field
from pathlib import Path

from macroflow.core.action_parameters import (
    COORDINATE_DECIMALS, NAVIGATION_AIM_DISTANCE, NAVIGATION_AIM_TARGETS,
    NAVIGATION_ALGORITHMS, NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE,
)
from macroflow.core.storage import BASE_DIR
from .memory_plugin import MemoryPluginUnavailable, plugin
from .navigation_minimap import navigation_scope
from .motion_geometry import navigation_aim_point, navigation_arrived, require_navigation_algorithm, steering
from .ssjj_steering import ContinuousSteeringController




def valid_navigation_distance(value):
    return type(value) in (int, float) and 0 < value < math.inf


def navigation_enemy_near(position, enemy, engage_distance, *, include_boss=False):
    feet = enemy.feet
    return ((include_boss or not enemy.boss) and feet is not None and len(feet) == 3
            and math.dist(position, feet) < engage_distance)


def rounded_coordinate(value):
    return round(float(value), COORDINATE_DECIMALS)


def rounded_point(point):
    return tuple(rounded_coordinate(value) for value in point)


def nearest_waypoint_indices(points, position):
    """Order waypoint indices by XYZ distance, preserving the route order for ties."""
    return sorted(range(len(points)), key=lambda index: math.dist(position, points[index]))


class RouteBlocked(RuntimeError):
    """The character is no longer making progress toward the next waypoint."""


class RouteCombatInterrupted(RuntimeError):
    """Carry an outstanding route turn across the transition into combat."""

    pending_turn = None


class WalkStalled(RouteBlocked):
    """Fresh grounded frames confirm a blocked leg under working forward input."""

    def __init__(self, message, start, target, *, client_time=None):
        super().__init__(message)
        self.segment = (start, target)
        self.client_time = client_time


class TurnFeedbackTimeout(RouteBlocked):
    """Live telemetry could not confirm a completed turn."""


class RouteTelemetryTimeout(RuntimeError):
    """No fresh frame arrived while waiting for movement feedback."""


class RouteActorDead(RuntimeError):
    """A fresh route sample identifies the current actor as dead."""


class RouteActorAirborne(RuntimeError):
    """The actor left the ground before the route could start."""


class NavigationRouteDisplaced(RuntimeError):
    """A grounded frame places the actor away from the active navigation route."""

    def __init__(self, message, *, client_time):
        super().__init__(message)
        self.client_time = client_time


@dataclass
class Route:
    map_id: int
    points: list[tuple[float, float, float]]
    allow_long_segments: InitVar[bool] = field(default=False, kw_only=True)

    def __post_init__(self, allow_long_segments):
        if type(self.map_id) is not int or self.map_id <= 0:
            raise ValueError('路线需要有效的地图 ID')
        if not isinstance(self.points, list) or not 2 <= len(self.points) <= 100000:
            raise ValueError('路线需要 2 到 100000 个坐标点')
        for point in self.points:
            if not isinstance(point, (list, tuple)) or len(point) != 3 or not all(
                type(v) in (int, float) and math.isfinite(v) and abs(v) < 1e8 for v in point
            ):
                raise ValueError('路线坐标必须是三个有限数值')
        self.points = [rounded_point(point) for point in self.points]
        # The distance limit detects gaps in recorded samples. Hand-picked
        # waypoints describe complete straight segments and may be farther apart.
        if not allow_long_segments and any(math.dist(a, b) > 1000 for a, b in zip(self.points, self.points[1:])):
            raise ValueError('相邻路线点超过 1000，可能发生传送或采样中断')

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Replace only after serialization succeeds; an interrupted write keeps the old route.
        temporary = path.with_suffix(path.suffix + '.tmp')
        temporary.write_text(json.dumps({'map_id': self.map_id, 'points': self.points},
            ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(data, dict) or set(data) != {'map_id', 'points'}:
            raise ValueError('无效的路线文件')
        return cls(data['map_id'], data['points'])


# 松开 W 后角色不一定立刻停下：2026-10-14 的录制轨迹（满速 871）显示松键后仍会滑行
# 约 210 单位。滑行时间常数由代码在停稳后实测，这里只给出点按微调的时长范围。
PULSE_MAX = .12
PULSE_MIN = .02
_CONTINUOUS_FORWARD_LEASE = .24
_CONTINUOUS_TURN_CORRECTIONS = 2
_CORNER_RECOVERY_DISTANCE = 200
_NAVIGATION_WAYPOINT_LINE_TOLERANCE = 65
_NAVIGATION_INCLINE_HEIGHT_TOLERANCE = 65
_NAVIGATION_HEIGHT_TOLERANCE = 25
_NAVIGATION_REJOIN_REACH = 140
_DIJKSTRA_WAYPOINT_RADIUS = 50
_NAVIGATION_SHARP_TURN = 75
_NAVIGATION_REJOIN_TURN = 20
_LATERAL_TOLERANCE = 5
_MOVING_CORNER_RADIUS = 24
_COURSE_LOOKAHEAD = 100
_PRECISE_POLL_MS = 5
_RIFT_PRECISE_PULSE_DISTANCE = 60
_TARGET_SLOW_WALK_DISTANCE = 120
_SLOW_WALK_KEY = 0x14  # Caps Lock
_RIFT_PRECISE_SETTLED_SPEED = 25
_RIFT_DESCENT_GRADE = .45
_RIFT_DESCENT_PREVIEW = 200
_RIFT_DESCENT_ALIGNED_PULSE = .03
_STOP_COAST_SECONDS = .24  # About 210 SSJJ units after release at the measured 871 u/s.
_TURN_RETRY_MAX = 256
_CALIBRATION_STEP = 16
_RIFT_TURN_RESIDUAL = 3
_EXTERNAL_TURN_RETRIES = 4
_RIFT_SHORTCUT_TOLERANCE = 35


def _valid(sample, map_id):
    if sample.map_id != map_id:
        # 换图/换场景了：这一局的路线已经无效，调用方可以跳过而不是整场失败。
        raise plugin.GameUnavailable('地图已变化，停止跑图')
    if sample.dead:
        raise RouteActorDead('角色已死亡，停止跑图')
    if not all(math.isfinite(v) for v in (*sample.position, sample.yaw, sample.pitch)):
        raise RuntimeError('角色坐标无效，停止跑图')


def _at_heading(sample, yaw=None, pitch=None):
    return all(
        target is None or abs((target - actual + 180) % 360 - 180) <= 1
        for target, actual in ((yaw, sample.yaw), (pitch, sample.pitch)))


class _TurnFeedback:
    """Wait for a mouse response, then two fresh samples with a stable angle."""
    def __init__(self, sample, axis, now, expected=None, *, tolerance=1):
        self.axis = axis
        self.expected = expected
        self.tolerance = tolerance
        self.angle = getattr(sample, axis)
        self.stable_angle = self.angle
        self.tick = sample.client_time
        self.started = self.changed_at = now
        self.responded = False
        self.stable_ticks = 0

    def update(self, sample, now, *, one_shot=False, accept_partial=False):
        fresh = sample.client_time != self.tick
        partial_settled = accept_partial and sample.client_time > self.tick and now - self.changed_at >= .08
        if fresh:
            angle = getattr(sample, self.axis)
            # Keep the reference fixed within the tolerance so slow changes accumulate.
            if abs((angle - self.stable_angle + 180) % 360 - 180) >= .05:
                self.responded = True
                self.stable_angle = angle
                self.changed_at = now
                self.stable_ticks = 0
            elif self.responded:
                self.stable_ticks += 1
            self.angle, self.tick = angle, sample.client_time
        if one_shot and fresh and self.responded and self.expected is not None:
            if abs((self.angle - self.expected + 180) % 360 - 180) <= self.tolerance:
                return True
        return (self.responded and self.stable_ticks >= 2 and
                now - self.changed_at >= .05 - 1e-8 and
                (self.expected is None or abs((self.angle - self.expected + 180) % 360 - 180) <= self.tolerance or
                 partial_settled or now - self.started >= 1 - 1e-8))


class RouteContext:
    """Parent-owned continuous input, released before pauses and guard handlers."""
    def __init__(self, player, reader, map_id, *, activate_while_walking=True, battle_window=None):
        self.player, self.reader, self.map_id = player, reader, map_id
        self._activate_while_walking = activate_while_walking
        self._battle_window = battle_window
        self._walk_key = None
        self._forward_lease = None
        self._slow_walk = False
        self._braking = False
        self._jumping = False
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._deadline = 0.0
        self._error = None
        self._input_trace = []
        self._watchdog = threading.Thread(target=self._watch, name='ssjj-input-watchdog', daemon=True)
        self._watchdog.start()

    @property
    def forward(self):
        return self._walk_key == 87

    @property
    def forward_lease(self):
        """Identity of an uninterrupted W press, including any deadline renewals."""
        return self._forward_lease

    @property
    def backward(self):
        return self._walk_key == 83

    def require_foreground(self, *, activate=True):
        if self._battle_window is not None:
            if not self._battle_window.is_foreground():
                raise plugin.GameNotForeground('游戏不在前台：本局战斗窗口未获得前台焦点')
        elif activate:
            self.reader.require_foreground()
        else:
            self.reader.require_foreground(activate=False)

    def release(self):
        with self._lock:
            try:
                self._release_walk()
            finally:
                try:
                    self._release_slow_walk()
                finally:
                    try:
                        self._release_shift()
                    finally:
                        self._release_jump()

    def _release_walk(self):
        from macroflow.input.wininput import send_key
        key = self._walk_key
        if key is not None:
            self._forward_lease = None
            send_key(key, False)
            self._walk_key = None
            self.player._held_keys.discard(key)
            self._input_trace.append(f'导航输入：{chr(key)} 松开（VK={key}）')

    def _release_slow_walk(self):
        from macroflow.input.wininput import send_key
        if self._slow_walk:
            send_key(_SLOW_WALK_KEY, False)
            self._slow_walk = False
            self.player._held_keys.discard(_SLOW_WALK_KEY)
            self._input_trace.append('导航输入：Caps Lock 松开（VK=20）')

    def _release_shift(self):
        from macroflow.input.wininput import send_key
        if self._braking:
            send_key(16, False)
            self._braking = False
            self.player._held_keys.discard(16)
            self._input_trace.append('导航输入：Shift 松开（VK=16）')

    def _release_jump(self):
        from macroflow.input.wininput import send_key
        if self._jumping:
            send_key(32, False)
            self._jumping = False
            self.player._held_keys.discard(32)
            self._input_trace.append('导航输入：空格松开（VK=32）')

    def brake(self):
        """Normal route stops tap Shift; interruption cleanup only releases inputs."""
        from macroflow.input.wininput import send_key
        self.release()
        try:
            with self._lock:
                if (self._closed.is_set() or self._error is not None or self.player.paused or
                        self.player.stop_event.is_set() or
                        self.player._held_keys.intersection({16, 160, 161})):
                    return
                self.require_foreground(activate=False)
                if self.player.paused or self.player.stop_event.is_set():
                    return
                self._deadline = time.monotonic() + .12
                self._braking = True
                self.player._held_keys.add(16)
                send_key(16, True)
                self._input_trace.append('导航刹停：Shift 短按 40 ms（VK=16）')
            self.wait(ms=40)
        finally:
            self.release()
            self._flush_input_trace()

    def _flush_input_trace(self):
        # The watchdog only queues messages: a slow logger must not block release.
        with self._lock:
            messages, self._input_trace = self._input_trace, []
        for message in messages:
            self.player._trace(message, module_detail=True)

    def _watch(self):
        # A stalled guard/reader must not keep the movement keys down.
        while not self._closed.wait(.01):
            try:
                with self._lock:
                    if self._walk_key is None and not self._slow_walk and not self._braking and not self._jumping:
                        continue
                    if (self.player.paused or self.player.stop_event.is_set() or
                            time.monotonic() >= self._deadline):
                        self.release()
                    elif self._braking or self.backward or not self._activate_while_walking:
                        self.require_foreground(activate=False)
                    else:
                        self.require_foreground()
            except Exception as exc:
                self._error = exc
                try:
                    self.release()
                finally:
                    return

    def close(self):
        self._closed.set()
        self._watchdog.join()
        self.release()
        self._flush_input_trace()

    def move(self, *, forward=False, backward=False, jump=False, slow_walk=False, dx=0, dy=0,
             lease_seconds=PULSE_MAX):
        from macroflow.input.wininput import send_key, send_move_relative
        from .player.control import PlaybackStopped
        lease_limit = _CONTINUOUS_FORWARD_LEASE if forward is True and jump is False else PULSE_MAX
        if (any(type(flag) is not bool for flag in (forward, backward, jump, slow_walk)) or
                (forward and backward) or (jump and not forward) or (slow_walk and (not forward or jump)) or
                type(lease_seconds) not in (int, float) or not 0 < lease_seconds <= lease_limit or
                any(type(v) is not int or not -32767 <= v <= 32767 for v in (dx, dy))):
            raise ValueError('无效的路线输入')
        key = 87 if forward else 83 if backward else None
        if key is None:
            self.release()
        if key is None and not (dx or dy):
            self._flush_input_trace()
            return  # Release must work even when telemetry or focus is unavailable.
        try:
            if self._error is not None:
                raise self._error
            _valid(self.reader.snapshot_stable(), self.map_id)
            focus_options = {'activate': False} if backward or (
                self._walk_key is not None and not self._activate_while_walking) else {}
            self.require_foreground(**focus_options)
            if self.player.stop_event.is_set():
                raise PlaybackStopped()
            if self.player.paused:
                self.release()
                return
            with self._lock:
                if self._error is not None:
                    raise self._error
                self.require_foreground(**focus_options)
                if self.player.paused or self.player.stop_event.is_set():
                    self.release()
                    return
                if not jump:
                    self._release_jump()
                if not slow_walk:
                    self._release_slow_walk()
                if slow_walk and not self._slow_walk:
                    if _SLOW_WALK_KEY in self.player._held_keys:
                        raise RouteBlocked('其他动作持有静步按键，无法切换到静步')
                    self._slow_walk = True
                    self.player._held_keys.add(_SLOW_WALK_KEY)
                    send_key(_SLOW_WALK_KEY, True)
                    self._input_trace.append('导航输入：Caps Lock 按下已提交（VK=20）')
                if key is not None:
                    if key != self._walk_key:
                        self._release_walk()
                        if backward and self.player._held_keys.intersection({83, 87}):
                            raise RouteBlocked('其他动作持有移动按键，无法反向纠偏')
                    self._deadline = time.monotonic() + lease_seconds
                    if self._walk_key is None:
                        self.player._held_keys.add(key)
                        self._walk_key = key
                        send_key(key, True)
                        if forward:
                            self._forward_lease = object()
                        self._input_trace.append(f'导航输入：{chr(key)} 按下已提交（VK={key}）')
                if jump and not self._jumping:
                    if 32 in self.player._held_keys:
                        raise RouteBlocked('其他动作持有跳跃按键，无法执行跨层路线')
                    self._jumping = True
                    self.player._held_keys.add(32)
                    send_key(32, True)
                    self._input_trace.append('导航输入：空格按下已提交（VK=32）')
                if dx or dy:
                    send_move_relative(dx, dy)
                if self.player.paused or self.player.stop_event.is_set():
                    self.release()
        except BaseException:
            self.release()
            raise
        finally:
            self._flush_input_trace()

    def checkpoint(self):
        from .player.control import PlaybackStopped
        if self._error is not None:
            raise self._error
        if self.player.paused or self.player.stop_event.is_set():
            self._suspend_input()
        self._flush_input_trace()
        if self._battle_window is not None and self.player.paused:
            self.log('次元裂隙已暂停，恢复后继续导航')
        self.player.wait_while_paused()
        if self.player.stop_event.is_set():
            raise PlaybackStopped()
        self.player._poll_guards(before_handle=self._suspend_input)
        self.player._settle_after_guard()

    def _suspend_input(self):
        self.release()

    def wait(self, ms=0):
        from .player.control import PlaybackStopped
        if self.player.stop_event.wait(ms / 1000):
            self.release()
            raise PlaybackStopped()

    def log(self, message, *, detail=False):
        if detail:
            self.player._trace(message, module_detail=True)
        else:
            self.player._log_event(message)


def _corner(points, index):
    if index == 0 or index == len(points) - 1:
        return True
    return _bend_angle(points, index) > 25


def _bend_angle(points, index, *, exit_index=None):
    before, point = points[index - 1:index + 1]
    exit_index = index if exit_index is None else exit_index
    exit_start, after = points[exit_index:exit_index + 2]
    incoming = math.atan2(point[1] - before[1], point[0] - before[0])
    outgoing = math.atan2(after[1] - exit_start[1], after[0] - exit_start[0])
    angle = (outgoing - incoming + math.pi) % (2 * math.pi) - math.pi
    return abs(math.degrees(angle))


def _passed(position, before, target, *, height_tolerance=25):
    """Only pass the current segment, never pick a nearby later leg of a route."""
    dx, dy = target[0] - before[0], target[1] - before[1]
    length = math.hypot(dx, dy)
    if length == 0 or abs(position[2] - target[2]) > height_tolerance:
        return False
    x, y = position[0] - target[0], position[1] - target[1]
    return x * dx + y * dy >= 0


def _segment_projection(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return start, 0.0
    along = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length_squared
    fraction = min(1, max(0, along))
    nearest = tuple(a + fraction * (b - a) for a, b in zip(start, end))
    return nearest, along


def _near_navigation_line(position, projected, corridor_tolerance):
    return (abs(position[2] - projected[2]) <= _NAVIGATION_HEIGHT_TOLERANCE
            and math.dist(position[:2], projected[:2]) <= corridor_tolerance)


def _passed_on_outgoing_segment(position, points, index, protected):
    if _corner(points, index):
        return False
    before, waypoint, after = points[index - 1:index + 2]
    _, incoming = _segment_projection(position, before, waypoint)
    if incoming < 1:
        return False
    dx, dy = (b - a for a, b in zip(waypoint[:2], after[:2]))
    length = math.hypot(dx, dy)
    if not length:
        return False
    for leg in range(index + 1, len(points)):
        end = points[leg]
        x, y = end[0] - waypoint[0], end[1] - waypoint[1]
        if abs(dx * y - dy * x) > length:
            break
        projected, outgoing = _segment_projection(position, points[leg - 1], end)
        if outgoing <= 1:
            return (0 < outgoing and abs(position[2] - projected[2]) <= _NAVIGATION_HEIGHT_TOLERANCE
                    and math.dist(position, projected) <= _NAVIGATION_WAYPOINT_LINE_TOLERANCE)
        # Check additional samples on a straight slope. A new direction or a
        # required node ends the stretch that can be cleared by this frame.
        if leg in protected or _corner(points, leg):
            break
    return False


def _inside_corner_coast(position, start, end, along, corridor_tolerance):
    if along < 1 or math.dist(position, end) > _CORNER_RECOVERY_DISTANCE:
        return False
    extended = tuple(a + along * (b - a) for a, b in zip(start[:2], end[:2])) + (end[2],)
    return _near_navigation_line(position, extended, corridor_tolerance)


def _inside_navigation_corridor(position, points, index, corridor_tolerance):
    for leg in range(index, len(points)):
        start, end = points[leg - 1], points[leg]
        nearest, along = _segment_projection(position, start, end)
        if _near_navigation_line(position, nearest, corridor_tolerance):
            return True
        if _corner(points, leg):
            if _inside_corner_coast(position, start, end, along, corridor_tolerance):
                return True
            # A late frame can reach the immediately adjoining leg during the handoff.
            if leg + 1 < len(points) and math.dist(position, end) <= _CORNER_RECOVERY_DISTANCE:
                nearest, _ = _segment_projection(position, end, points[leg + 1])
                return _near_navigation_line(position, nearest, corridor_tolerance)
            return False
        if along < 1:
            return False
    return False


def _following_inclined_leg(position, previous, start, end, *, corridor_tolerance):
    """Accept grounded progress over uneven height on the current inclined leg."""
    low, high = sorted((start[2], end[2]))
    if high - low <= _NAVIGATION_HEIGHT_TOLERANCE or not low <= position[2] <= high:
        return False
    projected, along = _segment_projection(position, start, end)
    before, previous_along = _segment_projection(previous, start, end)
    stride = math.dist(position[:2], previous[:2])
    return (0 <= previous_along <= along <= 1
            and math.dist(previous[:2], before[:2]) <= corridor_tolerance
            and math.dist(position[:2], projected[:2]) <= corridor_tolerance
            and abs(position[2] - projected[2]) <= _NAVIGATION_INCLINE_HEIGHT_TOLERANCE
            and stride <= _CORNER_RECOVERY_DISTANCE
            and abs(position[2] - previous[2]) <= max(_NAVIGATION_HEIGHT_TOLERANCE, stride))

def _corner_handoff_offset(position, points, index, turning, previous_offset, corridor_tolerance):
    start, end = points[index - 1:index + 1]
    projected, along = _segment_projection(position, start, end)
    if abs(position[2] - projected[2]) > _NAVIGATION_HEIGHT_TOLERANCE:
        return None
    offset = tuple(a - b for a, b in zip(position[:2], projected[:2]))
    if turning and index > 1 and _corner(points, index - 1):
        before = points[index - 2]
        _, incoming = _segment_projection(position, before, start)
        if _inside_corner_coast(position, before, start, incoming, corridor_tolerance):
            return offset
    # Once the old heading has carried the actor past the corner, allow it to
    # close that observed offset on this leg. A new or growing offset replans.
    if (previous_offset is not None and 0 <= along <= 1
            and math.hypot(*offset) <= math.hypot(*previous_offset)
            and sum(a * b for a, b in zip(offset, previous_offset)) > 0):
        return offset
    return None


@dataclass(frozen=True)
class _RouteRejoin:
    index: int
    points: tuple[tuple[float, float, float], ...]


def _rejoin_legs(points, index, required):
    last = index if index in required else min(index + 1, len(points) - 1)
    return range(index, last + 1)


def _forward_rejoin(position, points, index, required, check_rejoin, *, projected=False, plan_rejoin=None):
    candidates = []
    for leg in _rejoin_legs(points, index, required):
        start, end = points[leg - 1:leg + 1]
        nearest, along = _segment_projection(position, start, end)
        length = math.dist(start[:2], end[:2])
        if not length or (along > 1 and leg not in required and leg < len(points) - 1):
            continue
        leads = (_NAVIGATION_REJOIN_REACH, _DIJKSTRA_WAYPOINT_RADIUS, 0) if projected else (_NAVIGATION_REJOIN_REACH,)
        course_distance = math.dist(position, nearest)
        seen = set()
        for lead in leads:
            ahead = min(1, max(0, along) + lead / length)
            if ahead in seen:
                continue
            seen.add(ahead)
            target = tuple(a + ahead * (b - a) for a, b in zip(start, end))
            distance = math.dist(position, target)
            if distance <= _CORNER_RECOVERY_DISTANCE and abs(position[2] - target[2]) <= _NAVIGATION_HEIGHT_TOLERANCE:
                candidates.append((course_distance if projected else distance, leg, -lead, target))
    candidates.sort()
    for _, leg, _, target in candidates:
        if check_rejoin(position, target):
            return _RouteRejoin(leg, (position, target))
    if projected and plan_rejoin is not None:
        for _, leg, _, target in candidates:
            detour = plan_rejoin(position, target)
            if (detour and len(detour) >= 2
                    and all(abs(point[2] - position[2]) <= _NAVIGATION_HEIGHT_TOLERANCE for point in detour)
                    and sum(math.dist(a, b) for a, b in zip(detour, detour[1:])) <= _CORNER_RECOVERY_DISTANCE):
                return _RouteRejoin(leg, tuple(detour))
    return None


def _course_target(position, points, index, *, pass_target=True, lookahead=_COURSE_LOOKAHEAD):
    start, end = points[index - 1], points[index]
    nearest, along = _segment_projection(position, start, end)
    if along >= 1 or math.dist(position[:2], nearest[:2]) <= _LATERAL_TOLERANCE:
        return end
    length = math.dist(start[:2], end[:2])
    if length == 0:
        return end
    ux = (end[0] - start[0]) / length
    uy = (end[1] - start[1]) / length
    wanted = max(0, along) * length + lookahead
    reach = length
    for next_index in range(index + 1, len(points) if pass_target else index + 1):
        if reach >= wanted:
            break
        x = points[next_index][0] - start[0]
        y = points[next_index][1] - start[1]
        projected = x * ux + y * uy
        # Height samples on a straight ramp can be close together. Continue
        # looking forward on that line without cutting a real bend.
        if projected <= reach or abs(y * ux - x * uy) > 1:
            break
        reach = projected
    aim_distance = min(wanted, reach)
    if aim_distance == length:
        return end
    return (start[0] + aim_distance * ux, start[1] + aim_distance * uy, end[2])


def _background_input_ready(player):
    """True when this run started with the settings toggle「不抢焦点」enabled."""
    from .background_policy import player_no_focus
    return player_no_focus(player)


def _validate_final_heading(yaw, pitch):
    if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in (yaw, pitch)):
        raise ValueError('终点朝向必须是有限数值')


def follow_navigation_route(ctx, route, *, reader, slow_walk_at_goal=True, **options):
    """Follow a planned navigation route with a slow approach to its final destination."""
    with navigation_scope() as overlay:
        hwnd = getattr(reader, 'game_window', lambda: None)()
        overlay.plan(route, hwnd if type(hwnd) is int else None)
        try:
            result = follow_route(ctx, route, reader=reader, strict_path=True, start_index=1,
                                  slow_walk_at_goal=slow_walk_at_goal, overlay=overlay, **options)
        except (NavigationRouteDisplaced, WalkStalled):
            overlay.replanning()
            raise
        overlay.finish()
        return result


def follow_route(ctx, route, *, reader=None, progress_timeout=3.0, final_yaw=None,
                 final_pitch=None, on_ready=None, on_progress=None, strict_path=False, stop_indices=(),
                 start_index=0, terminal_tolerance=20, resume_nearby=False, full_turns=False, finish_near=None,
                 check_shortcut=None, continuous_walk=False, pace_steep_descents=True,
                 follow_corners_in_motion=False, advance_past_corners=False, required_indices=(),
                 slow_walk_at_goal=False, planar_arrival=False, observe_foreground_stalls=False,
                 replan_on_displacement=False, check_rejoin=None, planar_arrival_algorithm='astar', overlay=None,
                 corridor_tolerance=NAVIGATION_CORRIDOR_TOLERANCE, plan_rejoin=None, align_initial_pitch=True,
                 update_route=None, terminal_arrival_radius=None):
    """Track fresh state continuously, optionally carrying movement through corridor bends."""
    if not math.isfinite(progress_timeout) or progress_timeout <= 0:
        raise ValueError('进展超时必须大于零')
    if terminal_arrival_radius is not None and not valid_navigation_distance(terminal_arrival_radius):
        raise ValueError('末点到达范围必须大于零')
    if type(start_index) is not int or not 0 <= start_index < len(route.points):
        raise ValueError('无效的路线起始点索引')
    _validate_final_heading(final_yaw, final_pitch)
    if type(resume_nearby) is not bool:
        raise ValueError('附近接入设置必须是布尔值')
    if resume_nearby and (strict_path or start_index or stop_indices or on_ready is not None or on_progress is not None):
        raise ValueError('附近接入只用于不含必经动作的普通坐标路线')
    if reader is None:
        action = {'type': 'ssjj_route', 'map_id': route.map_id, 'points': route.points}
        if resume_nearby:
            action['resume_nearby'] = True
        if final_yaw is not None:
            action['final_yaw'] = final_yaw
        if final_pitch is not None:
            action['final_pitch'] = final_pitch
        return ctx.action(action)
    if resume_nearby:
        route = _join_nearby_route(ctx, reader, route)
    require_foreground = ctx.require_foreground if isinstance(ctx, RouteContext) else reader.require_foreground
    single_frame_turns = continuous_walk and getattr(ctx, 'single_frame_turns', False)
    continuous_turns = getattr(ctx, 'continuous_turns', False) is True
    through_corners = strict_path and continuous_walk and follow_corners_in_motion and advance_past_corners
    forward_course = through_corners and planar_arrival
    projected_course = forward_course and planar_arrival_algorithm == 'dijkstra'
    steering_controller = ContinuousSteeringController() if through_corners else None
    waypoint_height_tolerance = getattr(ctx, 'waypoint_height_tolerance', 25)
    suspended = 0.0
    index = start_index
    turn_pending = None
    last_displacement_tick = None
    previous_ground_position = None
    coast_leg, coast_offset = None, None
    rejoin = None
    steer_after_corner = False
    def route_turns():
        turns = set()
        if check_rejoin is not None:
            turns = {leg for leg in range(1, len(route.points) - 1)
                     if _bend_angle(route.points, leg) >= _NAVIGATION_SHARP_TURN}
            for leg in range(1, len(route.points) - 2):
                # The navmesh can split one sharp corner into two bends connected by a short bevel.
                if (math.dist(route.points[leg][:2], route.points[leg + 1][:2]) <= _TARGET_SLOW_WALK_DISTANCE
                        and _corner(route.points, leg) and _corner(route.points, leg + 1)
                        and _bend_angle(route.points, leg, exit_index=leg + 1) >= _NAVIGATION_SHARP_TURN):
                    turns.update((leg, leg + 1))
        return turns

    sharp_turns = route_turns()
    protected_indices = set(required_indices) | set(stop_indices)

    def route_distances():
        stops = [0.0] * len(route.points)
        descents = [math.inf] * len(route.points)
        steep = set()
        if strict_path:
            for leg in range(len(route.points) - 2, -1, -1):
                if leg not in stop_indices and (continuous_walk or not _corner(route.points, leg)):
                    stops[leg] = math.dist(route.points[leg], route.points[leg + 1]) + stops[leg + 1]
            if full_turns and pace_steep_descents:
                approach = math.inf
                for leg in range(len(route.points) - 1, 0, -1):
                    start, end = route.points[leg - 1:leg + 1]
                    run = math.dist(start[:2], end[:2])
                    if run and start[2] - end[2] >= max(25, run * _RIFT_DESCENT_GRADE):
                        steep.add(leg)
                        approach = 0
                    else:
                        descents[leg] = approach
                        approach += run
        return stops, descents, steep

    def planar_reached(value, point_index):
        if not planar_arrival or point_index in stop_indices:
            return False
        target = route.points[point_index]
        if terminal_arrival_radius is not None and point_index == len(route.points) - 1:
            return (value.on_ground and abs(value.position[2] - target[2]) <= waypoint_height_tolerance
                    and math.dist(value.position[:2], target[:2]) < terminal_arrival_radius)
        if projected_course and point_index < len(route.points) - 1 and point_index not in required_indices:
            return (value.on_ground and abs(value.position[2] - target[2]) <= waypoint_height_tolerance
                    and math.dist(value.position[:2], target[:2]) < _DIJKSTRA_WAYPOINT_RADIUS)
        return navigation_arrived(value.position, target, algorithm=planar_arrival_algorithm)

    def clock():
        return time.monotonic() - suspended

    def track(value):
        if overlay is not None and index < len(route.points):
            connector = (rejoin.index, *rejoin.points) if rejoin is not None else None
            overlay.track(value, index, connector)
        return value

    def walkable_course(position, leg):
        nonlocal suspended
        ahead = _course_target(position, route.points, leg, pass_target=leg not in protected_indices)
        if abs(position[2] - ahead[2]) > _NAVIGATION_HEIGHT_TOLERANCE:
            return False
        before = time.monotonic()
        clear = check_rejoin(position, ahead)
        suspended += max(0, time.monotonic() - before)
        return clear

    def recover_route(value, leg, *, previous=None):
        nonlocal suspended, index, rejoin, steer_after_corner, turn_pending
        connector = None
        if check_rejoin is not None:
            if forward_course:
                for candidate in _rejoin_legs(route.points, leg, protected_indices):
                    nearest, along = _segment_projection(value.position, *route.points[candidate - 1:candidate + 1])
                    if (0 <= along <= 1
                            and _near_navigation_line(value.position, nearest, _CORNER_RECOVERY_DISTANCE)
                            and walkable_course(value.position, candidate)):
                        if index != candidate:
                            turn_pending = None
                        index = candidate
                        rejoin = None
                        steer_after_corner = False
                        return
            before_rejoin = time.monotonic()
            connector = _forward_rejoin(value.position, route.points, leg, protected_indices,
                                        check_rejoin, projected=projected_course, plan_rejoin=plan_rejoin)
            suspended += max(0, time.monotonic() - before_rejoin)
        if connector is None or connector == previous:
            if overlay is not None:
                overlay.replanning(value, index)
            ctx.log(f'导航停止前进：无法验证前方路线的接入点，路点 {leg + 1}/{len(route.points)}，'
                    f'坐标 {tuple(round(v, 2) for v in value.position)}，目标 {route.points[leg]}。', detail=True)
            raise NavigationRouteDisplaced('角色偏离导航路线', client_time=value.client_time)
        rejoin = connector

    def sample():
        nonlocal suspended, last_displacement_tick, previous_ground_position, coast_leg, coast_offset, rejoin
        start = time.monotonic()
        ctx.checkpoint()
        suspended += max(0, time.monotonic() - start)
        if strict_path and (ctx.forward or ctx.backward):
            require_foreground(activate=False)
        else:
            require_foreground()
        value = reader.snapshot_stable()
        _valid(value, route.map_id)
        if replan_on_displacement and (last_displacement_tick is None or value.client_time > last_displacement_tick):
            first_sample = last_displacement_tick is None
            last_displacement_tick = value.client_time
            previous_ground = previous_ground_position
            previous_ground_position = value.position if value.on_ground else None
            if not value.on_ground or not 0 < index < len(route.points):
                coast_leg, coast_offset = None, None
                return track(value)
            if rejoin is not None:
                start, goal = rejoin.points[:2]
                nearest, _ = _segment_projection(value.position, start, goal)
                if _near_navigation_line(value.position, nearest, corridor_tolerance):
                    return track(value)
                rejoin = None
            start_offset = False
            if check_rejoin is not None and first_sample:
                nearest, _ = _segment_projection(value.position, route.points[index - 1], route.points[index])
                start_offset = math.dist(value.position, nearest) > 12
            inside = _inside_navigation_corridor(value.position, route.points, index, corridor_tolerance)
            if not inside and through_corners and ctx.forward and previous_ground is not None:
                inside = _following_inclined_leg(
                    value.position, previous_ground, *route.points[index - 1:index + 1],
                    corridor_tolerance=corridor_tolerance)
            if not start_offset and inside:
                coast_leg, coast_offset = None, None
            else:
                previous_offset = coast_offset if coast_leg == index else None
                coast_offset = _corner_handoff_offset(
                    value.position, route.points, index, turn_pending is not None, previous_offset, corridor_tolerance)
                if coast_offset is None:
                    recover_route(value, index)
                    if rejoin is not None:
                        ctx.log('已找到同层路线接入点，继续沿原路线前进。')
                    elif coast_leg != index:
                        ctx.log('已确认前方可通行，直接接回原路线。')
                coast_leg = index
        return track(value)

    def fresh(previous):
        deadline = clock() + 1
        while True:
            value = sample()
            if value.client_time != previous.client_time:
                return value
            if clock() >= deadline:
                raise RouteTelemetryTimeout('角色状态快照未更新，停止跑图')
            ctx.wait(ms=10)

    def settled(previous, *axes, calibration=False, expected=None, tolerance=1):
        started = clock()
        feedback = [_TurnFeedback(previous, axis, started, expected, tolerance=tolerance) for axis in axes]
        while True:
            value = sample()
            now = clock()
            # A quiet gap can separate fragments. Unknown calibration gain
            # requires the complete bounded observation window, not the first gap.
            expired = now - started >= 1 - 1e-8
            if strict_path and expired and value.client_time == feedback[0].tick != previous.client_time:
                value = fresh(value)
                now = clock()
            ready = [turn.update(value, now) for turn in feedback]
            if continuous_turns and expected is not None and value.client_time > previous.client_time:
                ctx.cancel_turn()
                return fresh(value)
            if all(ready) and (not calibration or expired):
                return value
            if expired:
                if value.client_time == previous.client_time:
                    raise RouteTelemetryTimeout('角色状态快照未更新，停止跑图')
                if any(turn.responded and not stable for turn, stable in zip(feedback, ready)):
                    if strict_path:
                        raise TurnFeedbackTimeout('鼠标转向响应持续变化，1 秒内未稳定')
                    raise RuntimeError('鼠标转向响应持续变化，1 秒内未稳定，已停止跑图')
                return value
            ctx.wait(ms=10)

    def align_heading(current, axis, target, gain, started, *, first_pitch_gain=None):
        if target is None:
            return current
        error_type = TurnFeedbackTimeout if strict_path else RuntimeError
        if axis == 'pitch' and gain is None and (first_pitch_gain is not None or not _at_heading(current, pitch=target)):
            # Vertical input has its own inversion. Use both directions so a
            # probe clipped by the view limit cannot underestimate sensitivity.
            for probe in (_CALIBRATION_STEP, -_CALIBRATION_STEP):
                if probe == _CALIBRATION_STEP and first_pitch_gain is not None:
                    measured = first_pitch_gain
                else:
                    previous = current
                    ctx.move(dy=probe)
                    current = settled(previous, 'pitch', calibration=True)
                    measured = ((current.pitch - previous.pitch + 180) % 360 - 180) / probe
                if abs(measured) >= .01:
                    if abs(measured) > 5:
                        raise RuntimeError('俯仰角校准失败：灵敏度超出有效范围')
                    if gain is None or abs(measured) > abs(gain):
                        gain = measured
            if gain is None:
                raise error_type('俯仰角校准失败：未读到视角变化，已停止')
            ctx._route_pitch_sensitivity = gain
        # The shaft's lateral clearance needs a tighter final heading than walking.
        can_trim = full_turns and axis == 'yaw'
        while True:
            error = (target - getattr(current, axis) + 180) % 360 - 180
            if abs(error) <= 1:
                return current
            delta = round(error / gain)
            if delta == 0:
                return current
            if not continuous_turns and clock() - started > 30:
                raise error_type('目标朝向对齐超时，已停止')
            previous = current
            ctx.move(**{'dx' if axis == 'yaw' else 'dy': delta})
            current = settled(previous, axis, expected=getattr(previous, axis) + delta * gain,
                              tolerance=_RIFT_TURN_RESIDUAL if can_trim else 1)
            if not continuous_turns and abs((getattr(current, axis) - getattr(previous, axis) + 180) % 360 - 180) < .001:
                raise error_type('目标朝向未响应，已停止')
            residual = abs((target - getattr(current, axis) + 180) % 360 - 180)
            if full_turns and residual > 1:
                if continuous_turns:
                    continue
                if not can_trim or residual > _RIFT_TURN_RESIDUAL:
                    retries = getattr(ctx, '_heading_corrections', 0)
                    if retries < _EXTERNAL_TURN_RETRIES:
                        ctx._heading_corrections = retries + 1
                        ctx.log('检测到视角外部变化，正在重新对齐朝向。')
                        continue
                    setattr(ctx, '_route_sensitivity' if axis == 'yaw' else '_route_pitch_sensitivity', None)
                    raise error_type('完整转向后未到达目标角度，需要重新校准')
                can_trim = False

    fresh_mark = None

    def stopped(previous, *, timeout=1.5, require_stable=False):
        """Wait until the character really stops moving.

        松开 W 之后角色还会滑行一段时间；这段时间里的读数不能用来判断“到点”或
        “继续走”，否则控制器会追着自己滑行的轨迹反复折返。遥测停更时按原规则报错。
        """
        nonlocal fresh_mark
        stable = 0
        value = previous
        fresh_mark = None
        started = clock()
        deadline = started + timeout
        while True:
            value = sample()
            if value.client_time != previous.client_time:
                if fresh_mark is None:
                    fresh_mark = value
                started = clock()
                if math.dist(value.position, previous.position) <= 1:
                    stable += 1
                    if stable >= 2:
                        return value
                else:
                    stable = 0
                previous = value
            elif clock() - started >= 1:
                raise RouteTelemetryTimeout('角色状态快照未更新，停止跑图')
            if clock() >= deadline:
                if require_stable:
                    raise RouteBlocked('显式路线停点未确认停稳，停止跑图')
                return value
            ctx.wait(ms=10)

    moving = False
    try:
        current = sample()
        if not current.on_ground:
            raise RouteActorAirborne('请落地后开始跑图')
        # A replay releases its recorded keys before correction, but momentum
        # survives the release. Never accept a waypoint from that moving state.
        ctx.move()
        while rejoin is None and planar_reached(current, index):
            if on_progress is not None:
                current, next_index = on_progress(current, index)
                _valid(current, route.map_id)
                if next_index > index:
                    index = next_index - 1
                elif not planar_reached(current, index):
                    break
            ctx.log(f'到达路线点 {index + 1}/{len(route.points)}')
            index += 1
            if index >= len(route.points):
                ctx.log('SSJJ 路线完成')
                return current
        if (index == len(route.points) - 1 and index in stop_indices
                and math.dist(current.position[:2], route.points[index][:2]) <= terminal_tolerance
                and abs(current.position[2] - route.points[index][2]) <= 25):
            # A newly entered stop can carry momentum from the previous span.
            # Observe that slide before the controller initializes velocity to zero.
            current = stopped(current, require_stable=True)
        # A recording reuses this context across legs. Calibrate once, before any
        # recorded jump/fire can run, and keep the aligned heading between legs.
        sensitivity = getattr(ctx, '_route_sensitivity', None)
        pitch_gain = getattr(ctx, '_route_pitch_sensitivity', None)
        first_pitch_gain = None
        if sensitivity is not None and not strict_path:
            ctx.brake()
            current = stopped(current)
        if sensitivity is None:
            probe = getattr(ctx, '_route_calibration_probe', _CALIBRATION_STEP) if strict_path else _CALIBRATION_STEP
            if align_initial_pitch and strict_path and full_turns and pitch_gain is None and not _at_heading(current, pitch=0):
                # Both axes see the same frames and each must settle independently.
                ctx.move(dx=probe, dy=_CALIBRATION_STEP)
                measured = settled(current, 'yaw', 'pitch', calibration=True)
                first_pitch_gain = ((measured.pitch - current.pitch + 180) % 360 - 180) / _CALIBRATION_STEP
            else:
                ctx.move(dx=probe)
                measured = settled(current, 'yaw', calibration=True)
            sensitivity = ((measured.yaw - current.yaw + 180) % 360 - 180) / probe
            if abs(sensitivity) < .01:
                if strict_path:
                    ctx._route_calibration_probe = -probe
                    raise TurnFeedbackTimeout('鼠标朝向校准未读到朝向变化')
                raise RuntimeError('鼠标朝向校准失败：1 秒内未读到朝向变化，请确认游戏内可正常转动视角')
            if abs(sensitivity) > 5:
                raise RuntimeError(f'鼠标朝向校准失败：测得灵敏度 {sensitivity:.3f} 度/单位，超出有效范围')
            ctx._route_sensitivity = sensitivity
            current = measured
            ctx.log(f'水平转向校准完成：{sensitivity:.5f} 度/单位（已等待响应稳定）')
        if align_initial_pitch and strict_path and (first_pitch_gain is not None or not _at_heading(current, pitch=0)):
            current = align_heading(current, 'pitch', 0, pitch_gain, clock(), first_pitch_gain=first_pitch_gain)
            if not _at_heading(current, pitch=0):
                raise TurnFeedbackTimeout('初始俯仰角未能对齐到水平')
            ctx.log(f'初始视角已校正：俯仰 {current.pitch:.2f}°')
        # Reserve braking distance along preceding portal legs for actual stops.
        distance_to_stop, distance_to_descent, steep_legs = route_distances()
        updated = clock()
        frame_seconds = .10
        response_seconds = frame_seconds
        velocity = (0.0, 0.0)
        speed = 600.0
        best = best_angle = math.inf
        progressed = started = updated
        move_deadline = updated
        turn_delta = 0
        partial_turns = 0
        turn_step = getattr(ctx, '_route_turn_step', None) if strict_path and not full_turns else None
        diagnostics_at = updated
        last_motion = None
        wrong_way = 0.0
        wrong_way_ticks = 0
        settled_now = True
        goal_stop = False
        pulse_length = 0.0
        pulse_state = None
        release_state = None
        coast_tau = getattr(ctx, '_route_coast_tau', 0.0)
        precise_pulse_until = None
        precise_release_at = None
        precise_pulse_step = next_frame_retry = None
        frame_retry_active = False
        slow_walking = False
        goal_slow_walk_started = False
        slow_coast_seconds = 0.0
        pulse_once = getattr(ctx, 'pulse_once', None)
        forward_received = getattr(ctx, 'forward_received', None) if strict_path and full_turns and final_yaw is None else None
        observe_forward = (check_rejoin is None and observe_foreground_stalls and strict_path and full_turns
                           and final_yaw is None and forward_received is None)
        forward_progress_lease = None
        sampled_forward_lease = None
        still_forward_frames = 0
        shortcut_index = None
        precision_corner = None
        corner_handoff_tick = None
        last_rejoin = None
        rejoin_slow = False
        last_index = index

        def cancel_frame_retry():
            nonlocal frame_retry_active, moving, precise_pulse_until, precise_release_at
            if frame_retry_active:
                ctx.move()
                frame_retry_active = moving = False
                precise_pulse_until, precise_release_at = None, clock()

        def stop_and_settle(value):
            """Wait for the slide to end, then learn from the stop and from the pulse.

            松开 W 之后角色可能继续滑行；停稳前的读数不能用来判定到点或继续走。
            停稳后：用这次滑行实测出滑行时间常数，用这次点按的实际位移校准下一次时长。
            """
            nonlocal pulse_length, pulse_state, release_state, coast_tau
            value = stopped(value)
            if release_state is not None:
                _, released_at_speed = release_state
                # 只统计松键后“观测到”的位移：松键瞬间的采样可能已经落后一个节拍，
                # 那段位移属于采样延迟，不是滑行。
                mark = fresh_mark if fresh_mark is not None else value
                coast = math.dist(value.position, mark.position)
                if coast > 1 and released_at_speed > 1:
                    coast_tau = min(1.5, max(coast_tau, coast / released_at_speed))
                    ctx._route_coast_tau = coast_tau
                release_state = None
            if pulse_state is not None:
                origin, seconds = pulse_state
                remaining = math.dist(value.position, target)
                traveled = math.dist(value.position, origin)
                if traveled > 1 and seconds > 0:
                    # 按“本次点按走了多远”重新瞄准下一次点按，冲过头就自动变短。
                    want = max(remaining - tolerance / 2, 0.0)
                    pulse_length = min(PULSE_MAX, max(
                        PULSE_MIN, seconds * want / traveled))
                pulse_state = None
            return value
        ctx.log(f'SSJJ 路线：地图 {route.map_id}，{len(route.points)} 个点')
        while index < len(route.points):
            retry_step, next_frame_retry = next_frame_retry, None
            now = clock()
            if update_route is not None and turn_pending is None:
                before_update = time.monotonic()
                replacement = update_route(current)
                suspended += max(0, time.monotonic() - before_update)
                now = clock()
                if replacement is not None:
                    if replacement.map_id != route.map_id:
                        raise ValueError('更新路线的地图与当前对局不一致')
                    route = replacement
                    sharp_turns = route_turns()
                    index = 1
                    rejoin = last_rejoin = None
                    steer_after_corner = False
                    precision_corner = shortcut_index = corner_handoff_tick = None
                    if steering_controller is not None:
                        steering_controller.reset()
                    goal_stop = goal_slow_walk_started = slow_walking = False
                    precise_pulse_until = precise_release_at = None
                    precise_pulse_step = next_frame_retry = None
                    frame_retry_active = False
                    pulse_state = release_state = None
                    best = best_angle = math.inf
                    progressed = started = clock()
                    distance_to_stop, distance_to_descent, steep_legs = route_distances()
                    if overlay is not None:
                        hwnd = getattr(reader, 'game_window', lambda: None)()
                        overlay.plan(route, hwnd if type(hwnd) is int else None)
            if on_progress is not None:
                before_progress = time.monotonic()
                current, next_index = on_progress(current, index)
                suspended += max(0, time.monotonic() - before_progress)
                _valid(current, route.map_id)
                if next_index > index:
                    # A completed dwell consumes its waypoint even when a push
                    # changed the position while the recorded actions ran.
                    cancel_frame_retry()
                    index = next_index
                    rejoin = None
                    if not strict_path:
                        moving = ctx.forward
                    best = best_angle = math.inf
                    progressed = started = clock()
                    forward_progress_lease = None
                    still_forward_frames = 0
                    continue
            if frame_retry_active and not current.on_ground:
                cancel_frame_retry()
            if not current.on_ground and turn_pending is not None:
                # The game does not apply mouse yaw while the actor is falling.
                # Waiting for the landing avoids a false turn-feedback timeout
                # and the subsequent off-mesh replan.
                turn_pending = None
                turn_delta = 0
            joining = rejoin is not None
            if rejoin is not last_rejoin or index != last_index:
                best = best_angle = math.inf
                progressed = started = now
                last_rejoin = rejoin
                last_index = index
                rejoin_slow = False
            local_bend = joining and len(rejoin.points) > 2
            target = rejoin.points[1] if joining else route.points[index]
            if forward_course and joining and current.on_ground:
                horizontal = math.dist(current.position[:2], target[:2])
                reached = (abs(current.position[2] - target[2]) <= waypoint_height_tolerance
                           and horizontal <= (_LATERAL_TOLERANCE if local_bend else 20))
                if not reached and not local_bend:
                    leg = rejoin.index
                    segment = route.points[leg - 1:leg + 1]
                    nearest, along = _segment_projection(current.position, *segment)
                    if 0 <= along <= 1 and _near_navigation_line(current.position, nearest, corridor_tolerance):
                        # Resume original steering once its lookahead is walkable.
                        reached = walkable_course(current.position, leg)
                    _, target_along = _segment_projection(target, *segment)
                    real_stop = target == segment[-1] and (leg in protected_indices or leg == len(route.points) - 1)
                    if not reached and along > target_along and not real_stop:
                        # A missed connector target is behind us. Revalidate
                        # farther ahead or let the caller replan from this pose.
                        recover_route(current, leg, previous=rejoin)
                        last_rejoin = rejoin
                        best = math.inf
                        continue
                if (projected_course and not reached and local_bend
                        and abs(current.position[2] - target[2]) <= _NAVIGATION_HEIGHT_TOLERANCE):
                    outgoing = rejoin.points[2]
                    nearest, along = _segment_projection(current.position, target, outgoing)
                    # A navigation mesh portal is only part of a connector. A
                    # fresh pose can miss its small circle while reaching the
                    # outgoing leg. Certify that leg before steering ahead.
                    if (horizontal <= _MOVING_CORNER_RADIUS
                            or 0 < along <= 1 and _near_navigation_line(
                                current.position, nearest, _LATERAL_TOLERANCE)):
                        before_rejoin = time.monotonic()
                        reached = check_rejoin(current.position, outgoing)
                        suspended += max(0, time.monotonic() - before_rejoin)
                if reached:
                    if local_bend:
                        rejoin = _RouteRejoin(rejoin.index, (current.position, *rejoin.points[2:]))
                    else:
                        index = rejoin.index
                        rejoin = None
                        steer_after_corner = False
                    continue
            terminal = not joining and index == len(route.points) - 1
            planar_point = not joining and planar_arrival and index not in stop_indices
            if planar_point and (planar_reached(current, index) or (
                    through_corners and current.on_ground and index not in required_indices
                    and _passed_on_outgoing_segment(current.position, route.points, index, protected_indices))):
                if frame_retry_active:
                    cancel_frame_retry()
                ctx.log(f'到达路线点 {index + 1}/{len(route.points)}')
                if through_corners and _corner(route.points, index):
                    steer_after_corner = True
                turn_pending = None
                index += 1
                best = best_angle = math.inf
                progressed = started = clock()
                forward_progress_lease = None
                still_forward_frames = 0
                continue
            if (forward_course and replan_on_displacement and check_rejoin is not None
                    and planar_point and not terminal and current.on_ground
                    and index > 0 and index not in protected_indices
                    and _passed(current.position, route.points[index - 1], target,
                                height_tolerance=waypoint_height_tolerance)):
                # The next segment can require a real turn. Check its approach
                # from this pose instead of steering at the passed waypoint.
                index += 1
                recover_route(current, index)
                ctx.log('已找到同层路线接入点，继续沿原路线前进。' if rejoin
                        else '已确认前方可通行，直接接回原路线。')
                cancel_frame_retry()
                turn_pending = None
                forward_progress_lease = None
                still_forward_frames = 0
                continue
            if turn_pending is not None:
                # Revocation also releases W. During continuous cruise the
                # existing bounded feedback waiter can settle a partial turn
                # without interrupting the independent movement lease.
                if (continuous_turns and not (through_corners and ctx.forward)
                        and current.client_time > turn_pending.tick
                        and abs((current.yaw - turn_pending.expected + 180) % 360 - 180) > turn_pending.tolerance):
                    # Discard the old command before reading the pose used by its
                    # replacement. Physical input may change every single frame.
                    ctx.cancel_turn()
                    current = fresh(current)
                    turn_pending = None
                    turn_delta = partial_turns = 0
                    progressed = now
                    continue
                expired = now - turn_pending.started >= 1
                if strict_path and expired and current.client_time == turn_pending.tick:
                    if ctx.forward or ctx.backward:
                        ctx.log(f'导航停止前进：等转向期间没有新快照，路点 {index + 1}/{len(route.points)}。',
                                detail=True)
                    ctx.move()
                    moving = False
                    current = fresh(current)
                    continue
                residual = abs((current.yaw - turn_pending.expected + 180) % 360 - 180)
                accept_partial = (
                    through_corners and full_turns and ctx.forward and index not in stop_indices
                    and (not terminal or math.dist(current.position[:2], target[:2]) > _RIFT_PRECISE_PULSE_DISTANCE)
                    and partial_turns < _CONTINUOUS_TURN_CORRECTIONS
                    and residual + 1 <= abs(turn_delta * sensitivity)
                )
                if turn_pending.update(current, now, one_shot=single_frame_turns and ctx.forward,
                                       accept_partial=accept_partial):
                    if full_turns and residual > _RIFT_TURN_RESIDUAL:
                        if not accept_partial:
                            retries = getattr(ctx, '_turn_corrections', 0)
                            if retries < _EXTERNAL_TURN_RETRIES:
                                ctx._turn_corrections = retries + 1
                                ctx.log('检测到视角外部变化，重新校正转向。')
                                turn_pending = None
                                turn_delta = 0
                                partial_turns = 0
                                progressed = now
                                continue
                            message = '完整转向后未到达目标角度'
                            if check_rejoin is None:
                                ctx._route_sensitivity = None
                                message += '，需要重新校准'
                            raise TurnFeedbackTimeout(message)
                        partial_turns += 1
                    else:
                        ctx._turn_corrections = 0
                        partial_turns = 0
                    turn_pending = None
                    if not moving:
                        progressed = now
                elif expired:
                    if strict_path:
                        if not turn_pending.responded:
                            if abs(turn_delta) <= _CALIBRATION_STEP:
                                if check_rejoin is None:
                                    ctx._route_sensitivity = None
                            elif not full_turns:
                                ctx._route_turn_step = min(_TURN_RETRY_MAX,
                                                           max(_CALIBRATION_STEP, abs(turn_delta) // 2))
                        reason = ('鼠标转向响应持续变化，1 秒内未稳定' if turn_pending.responded
                                  else '鼠标转向未读到朝向变化')
                        raise TurnFeedbackTimeout(reason)
                    raise RuntimeError('鼠标转向未响应或未稳定，已停止跑图')
            if (terminal and turn_pending is None and finish_near is not None
                    and not (ctx.forward or ctx.backward) and math.hypot(*velocity) <= _RIFT_PRECISE_SETTLED_SPEED
                    and finish_near(current)):
                ctx.log('已进入可接续的跨层通道，直接对准井口')
                break
            corner = not joining and (index in stop_indices or _corner(route.points, index))
            recover_corner = not joining and index == precision_corner
            precise_stop = (not (terminal and terminal_arrival_radius is not None)
                            and (terminal or (strict_path and corner and (
                                not continuous_walk or index in stop_indices or recover_corner))))
            tolerance = terminal_tolerance if terminal else (20 if joining else 12 if strict_path else 25 if corner else 80)
            if local_bend:
                tolerance = _LATERAL_TOLERANCE
            distance, error = steering(current, target)
            horizontal = math.dist(current.position[:2], target[:2])
            height_tolerance = 25 if terminal else waypoint_height_tolerance
            overshot = not joining and index > 0 and _passed(current.position, route.points[index - 1], target,
                                            height_tolerance=height_tolerance)
            passed = not planar_point and not terminal and not corner and overshot
            reached = (not planar_point and (horizontal if strict_path else distance) <= tolerance
                       and abs(current.position[2] - target[2]) <= height_tolerance)
            corner_handoff = current.client_time == corner_handoff_tick
            pass_in_motion = (not joining and not planar_point and advance_past_corners and strict_path and continuous_walk
                              and follow_corners_in_motion
                              and index > 0 and not precise_stop and index not in required_indices)
            if pass_in_motion:
                # One late frame can be beyond several waypoints; proximity alone needs a new frame at a bend.
                reached = reached and current.on_ground and not corner_handoff
                passed = overshot and current.on_ground
            # Strict routes steer from each new frame. Recorded routes still settle at their endpoint.
            coast = speed * coast_tau
            correcting = False
            travel = horizontal
            backward = False
            speed_xy = math.hypot(*velocity)
            approaching_bend = (not joining and current.on_ground and not through_corners and (
                (index in sharp_turns and horizontal <= max(_TARGET_SLOW_WALK_DISTANCE,
                                                            speed_xy * (_STOP_COAST_SECONDS + frame_seconds)))
                or (check_rejoin is not None and forward_course and corner and index not in sharp_turns
                    and not precise_stop and speed_xy > 0
                    and horizontal <= _DIJKSTRA_WAYPOINT_RADIUS + speed_xy * frame_seconds)))
            slow_approach = (slow_walk_at_goal and terminal and current.on_ground
                             and (goal_slow_walk_started or horizontal <= max(
                                 _TARGET_SLOW_WALK_DISTANCE, speed_xy * frame_seconds + tolerance))
                             and abs(current.position[2] - target[2]) <= height_tolerance)
            paced_descent = bool(not joining and steep_legs and index > 0 and (
                index in steep_legs or horizontal + distance_to_descent[index] <= max(
                    _RIFT_DESCENT_PREVIEW, speed_xy * (_STOP_COAST_SECONDS + frame_seconds))))
            slow_approach = slow_approach and not paced_descent
            # A slide outside the entry radius must keep the final correction slow.
            goal_slow_walk_started = goal_slow_walk_started or slow_approach
            near_precise = (strict_path and full_turns and precise_stop and not slow_approach
                            and horizontal <= _RIFT_PRECISE_PULSE_DISTANCE)
            heading_tolerance = _RIFT_TURN_RESIDUAL if full_turns else 1
            corner_would_overrun = False
            if strict_path:
                moving = ctx.forward or ctx.backward
                entering_terminal_turn = (
                    follow_corners_in_motion and terminal and ctx.forward and current.on_ground and not overshot
                    and index >= 2 and _corner(route.points, index - 1)
                    and (steer_after_corner or (
                        math.dist(current.position[:2], route.points[index - 1][:2]) <= _MOVING_CORNER_RADIUS
                        and abs(current.position[2] - route.points[index - 1][2]) <= 12
                    ))
                    and abs(error) > heading_tolerance and not reached
                )
                if entering_terminal_turn:
                    near_precise = False
                if precise_pulse_until is not None and not moving:
                    precise_pulse_until, precise_release_at = None, now
                    precise_pulse_step = None
                    frame_retry_active = False
                if (near_precise or paced_descent) and moving and precise_pulse_until is None:
                    ctx.move()
                    moving = False
                    precise_release_at = now
                if (paced_descent and not moving and precise_release_at is None
                        and (not current.on_ground or speed_xy > _RIFT_PRECISE_SETTLED_SPEED)):
                    precise_release_at = now
                if (near_precise and terminal and finish_near is not None and overshot and not moving
                        and precise_release_at is None and math.hypot(*velocity) > _RIFT_PRECISE_SETTLED_SPEED):
                    # The movement lease can expire before a late frame arrives.
                    # A grounded slide may still carry the actor into the shaft entry.
                    precise_release_at = now
                if (precise_release_at is not None and now - precise_release_at >= max(.05, frame_seconds)
                        and speed_xy <= _RIFT_PRECISE_SETTLED_SPEED and (not paced_descent or current.on_ground)):
                    precise_release_at = None
                projected_handoff = projected_course and not terminal and index - 1 not in protected_indices
                if not joining and index > 0 and (not steer_after_corner or projected_handoff):
                    leg_start = route.points[index - 1]
                    nearest, along = _segment_projection(current.position, leg_start, target)
                    steady_course = (forward_course and continuous_turns and planar_arrival_algorithm == 'astar'
                                     and current.on_ground and not near_precise and not paced_descent
                                     and 0 <= along < 1 and abs(leg_start[2] - target[2]) <= 5
                                     and abs(current.position[2] - target[2]) <= height_tolerance
                                     and math.dist(current.position[:2], nearest[:2]) <= corridor_tolerance)
                    if steady_course:
                        # The authored endpoint is a stable heading inside a flat
                        # corridor; a short centreline carrot can cross it every frame.
                        aim = target
                        if not precise_stop:
                            heading_tolerance = min(heading_tolerance, 1)
                        error = steering(current, aim)[1]
                    elif steering_controller is not None and not near_precise and not paced_descent:
                        steer_out = steering_controller.compute_turn_error(
                            current.position,
                            current.yaw,
                            velocity,
                            route.points,
                            index,
                            now,
                            stop_indices=stop_indices,
                            required_indices=required_indices,
                            precise_stop=precise_stop,
                            through_corners=through_corners,
                            response_seconds=response_seconds,
                        )
                        error = steer_out.damped_error if steer_out.should_turn else 0.0
                    else:
                        aim = _course_target(current.position, route.points, index,
                                             pass_target=not (forward_course and index in protected_indices),
                                             # Cover command delivery and its next telemetry response.
                                             lookahead=max(_COURSE_LOOKAHEAD, 2 * speed_xy * frame_seconds))
                        error = steering(current, aim)[1]
                if (projected_course and not joining and not through_corners and index - 1 in sharp_turns and current.on_ground
                        and abs(error) > _NAVIGATION_REJOIN_TURN
                        and math.dist(current.position[:2], route.points[index - 1][:2]) <= _TARGET_SLOW_WALK_DISTANCE):
                    approaching_bend = True
                offset = tuple(b - a for a, b in zip(current.position[:2], target[:2]))
                if (not planar_point and continuous_walk and corner and not precise_stop
                        and not reached and current.on_ground
                        and not pass_in_motion):
                    # Test the next measured stride along the approach, rather
                    # than slowing for all corners or for sideways correction.
                    toward = sum(a * b for a, b in zip(offset, velocity))
                    corner_would_overrun = overshot or (moving and toward * frame_seconds >
                                                        horizontal * (horizontal + tolerance))
                    if follow_corners_in_motion and ctx.forward and horizontal <= 2 * _MOVING_CORNER_RADIUS:
                        # A fresh sample just past the corner can still certify passage
                        # if the actor stayed on the incoming line and on the same floor.
                        before = route.points[index - 1]
                        _, along = _segment_projection(current.position, before, target)
                        on_line = tuple(a + along * (b - a) for a, b in zip(before[:2], target[:2]))
                        if abs(current.position[2] - target[2]) <= 12 and math.dist(
                            current.position[:2], on_line,
                        ) <= _LATERAL_TOLERANCE:
                            if overshot and horizontal <= _MOVING_CORNER_RADIUS:
                                passed = True
                            elif not overshot and speed_xy * frame_seconds - horizontal <= _MOVING_CORNER_RADIUS:
                                # Wait for the next live sample instead of braking on a small predicted overrun.
                                corner_would_overrun = False
                coast_seconds = slow_coast_seconds if slow_approach else _STOP_COAST_SECONDS
                predicted_slide = tuple(value * coast_seconds for value in velocity)
                if slow_approach and slow_walking and ctx.forward and turn_pending is None:
                    stop_error = math.dist(offset, predicted_slide)
                    next_slide = tuple(v * frame_seconds + slide for v, slide in zip(velocity, predicted_slide))
                    if (reached or abs(error) > 35
                            or (stop_error <= tolerance and stop_error <= math.dist(offset, next_slide))):
                        # Stop at the best projected arrival frame. Read the coast before restarting W.
                        ctx.move()
                        moving = slow_walking = False
                        precise_release_at = now
                distance_to_corner = (math.inf if joining else
                                      horizontal if recover_corner else horizontal + distance_to_stop[index])
                correcting = distance_to_corner <= min(400, max(
                    _CORNER_RECOVERY_DISTANCE, math.hypot(*velocity) * (_STOP_COAST_SECONDS + frame_seconds)))
                if correcting and horizontal:
                    # A direction change can carry speed into the next pulse. Reserve
                    # room for that slide so successive reversals cannot build speed.
                    coast_toward = sum(a * b for a, b in zip(offset, predicted_slide)) / horizontal
                    travel = distance_to_corner - abs(coast_toward) - tolerance / 2
                    if terminal:
                        # Skip tiny turns during final corrections when the
                        # projected side error stays inside half the arrival tolerance.
                        heading_tolerance = min(5, math.degrees(math.atan2(tolerance / 2, horizontal)))
                if precise_stop and reached:
                    reached = (current.on_ground and math.dist(offset, predicted_slide) <= tolerance
                               and precise_pulse_until is None and precise_release_at is None)
                backward = (correcting and precise_stop and not slow_approach and abs(error) > 90
                            and not (full_turns and (overshot or near_precise))
                            and not (steer_after_corner and entering_terminal_turn))
                if backward:
                    error = error % 360 - 180
            elif precise_stop:
                crossed = moving and distance > best + 2
                if moving and (reached or crossed or distance <= coast + tolerance):
                    release_state = (current.position, speed)
                    ctx.brake()
                    moving = False
                    settled_now = False
                    updated = clock()
                    continue
                if not moving and not settled_now:
                    current = stop_and_settle(current)
                    settled_now = True
                    updated = clock()
                    best = best_angle = math.inf
                    progressed = updated
                    goal_stop = True
                    continue
            if turn_step is not None and turn_pending is None and (abs(error) <= heading_tolerance or reached or passed):
                turn_step = ctx._route_turn_step = None
            if (not joining and not planar_point and check_shortcut is not None and strict_path and full_turns and not precise_stop
                    and not reached and not passed and not paced_descent and turn_pending is None
                    and precise_pulse_until is None and precise_release_at is None and current.on_ground
                    and shortcut_index != index and tolerance < horizontal
                    and (horizontal <= _RIFT_SHORTCUT_TOLERANCE or (corner_would_overrun and not overshot))
                    and abs(current.position[2] - target[2]) <= 5
                    and math.dist(current.position[:2], route.points[index + 1][:2]) + distance_to_stop[index + 1] >
                    max(speed, speed_xy) * (_STOP_COAST_SECONDS + frame_seconds) + _RIFT_PRECISE_PULSE_DISTANCE):
                shortcut_index = index
                checked_position = current.position
                if check_shortcut(checked_position, route.points[index + 1]):
                    live = sample()
                    if live.on_ground and math.dist(live.position, checked_position) <= _LATERAL_TOLERANCE:
                        current, passed = live, True
            if corner_would_overrun and not passed:
                # The next sample would skip the corner, or already did, and
                # there is no verified bypass. Use the existing precision walk.
                precision_corner = index
                best = best_angle = math.inf
                progressed = clock()
                continue
            if joining and reached and current.on_ground:
                if local_bend:
                    rejoin = _RouteRejoin(rejoin.index, rejoin.points[1:])
                else:
                    index = rejoin.index
                    rejoin = None
                continue
            if (reached or passed) and (turn_pending is None or pass_in_motion):
                if frame_retry_active:
                    cancel_frame_retry()
                elif strict_path and precise_stop:
                    ctx.move()
                    moving = False
                ctx.log(f'到达路线点 {index + 1}/{len(route.points)}')
                if pass_in_motion and corner:
                    corner_handoff_tick = current.client_time
                    # The old mouse input can still be in flight when the target advances.
                    steer_after_corner = True
                index += 1
                best = best_angle = math.inf
                progressed = started = clock()
                forward_progress_lease = None
                still_forward_frames = 0
                continue
            remaining = horizontal if strict_path else distance
            if remaining < best - 2:
                best, progressed = remaining, now
            if not moving and abs(error) < best_angle - 1:
                best_angle, progressed = abs(error), now
            stalled = turn_pending is None and now - progressed > progress_timeout
            failure = '超时' if now - started > 30 else '无进展，可能卡住' if stalled else None
            if failure:
                message = (f'路线点 {index + 1} {failure}，已停止；'
                           f'实际坐标 {tuple(round(v, 2) for v in current.position)}，'
                           f'目标坐标 {tuple(round(v, 2) for v in target)}，'
                           f'剩余距离 {distance:.1f}，高度差 {target[2] - current.position[2]:.1f}，'
                           f'水平朝向差 {error:.1f}°')
                if (stalled and still_forward_frames >= 2 and current.on_ground
                        and abs(steering(current, target)[1]) <= _RIFT_TURN_RESIDUAL
                        and (check_rejoin is not None
                             or (observe_forward and forward_progress_lease is not None
                              and ctx.forward_lease is forward_progress_lease)
                             or (forward_received is not None and forward_received()))):
                    raise WalkStalled(message, current.position, target, client_time=current.client_time)
                error_type = RouteBlocked if strict_path or now - started <= 30 else RuntimeError
                raise error_type(message)
            # Precision steps retain their heading and coast limits. A continuous
            # cruise can send a large correction on the same movement lease.
            walk_angle = 35 if moving and not correcting else heading_tolerance
            walk = abs(error) <= walk_angle and horizontal > (tolerance if local_bend else 10)
            walk = walk and (moving or turn_pending is None) and not reached
            creep = precise_stop and goal_stop and walk and not moving
            if strict_path:
                if correcting:
                    walk = walk and turn_pending is None and travel > 0 and horizontal > tolerance
                    budget = min(frame_seconds, max(PULSE_MIN, travel / speed))
                else:
                    budget = PULSE_MAX
                if continuous_walk and moving and not (paced_descent or recover_corner) and (
                    not correcting or follow_corners_in_motion and not precise_stop and ctx.forward
                    or entering_terminal_turn
                ):
                    # Change heading on a renewed movement lease. The active
                    # corner remains the target until reached or cleared.
                    walk = True
                    budget = PULSE_MAX
                    if entering_terminal_turn:
                        backward = False
                if slow_approach:
                    walk = abs(error) <= walk_angle and horizontal > tolerance and not reached and (
                        moving or turn_pending is None)
                    budget = PULSE_MAX
                if near_precise:
                    budget = min(PULSE_MIN, max(.005, travel / speed))
                    if (index > 0 and current.on_ground and not overshot
                            and final_yaw is None and final_pitch is None and finish_near is None
                            and abs(error) <= heading_tolerance):
                        leg_start = route.points[index - 1]
                        nearest, along = _segment_projection(current.position, leg_start, target)
                        if ((terminal or 0 <= along < 1)
                                and abs(leg_start[2] - target[2]) <= 5 and abs(current.position[2] - target[2]) <= 5
                                and math.dist(current.position[:2], nearest[:2]) <= _LATERAL_TOLERANCE):
                            # Keep the full arrival margin and the existing coast allowance.
                            # Round the measured 871 units/s up when the live estimate is lower.
                            safe_lease = (travel - tolerance / 2) / max(speed, 900)
                            budget = max(budget, min(2 * PULSE_MIN, safe_lease))
                if paced_descent:
                    walk = walk and current.on_ground and turn_pending is None and abs(error) <= heading_tolerance
                    limit = PULSE_MIN
                    if (walk and index in steep_legs and not correcting and not corner
                            and horizontal > _RIFT_PRECISE_PULSE_DISTANCE):
                        nearest, along = _segment_projection(current.position, route.points[index - 1], target)
                        if (0 <= along < 1 and abs(current.position[2] - nearest[2]) <= 25
                                and math.dist(current.position[:2], nearest[:2]) <= _LATERAL_TOLERANCE):
                            # The actor is already following the slope. Keep one-shot
                            # braking, but let an aligned interior step cover more ground.
                            limit = _RIFT_DESCENT_ALIGNED_PULSE
                    budget = min(budget, limit)
                if through_corners and walk and not backward and budget == PULSE_MAX and not (
                    near_precise or paced_descent or recover_corner or (precise_stop and correcting)
                ):
                    # Allow an occasional slow frame without pulsing W during cruise.
                    # No fresh frame means no lease renewal, and the watchdog still bounds release.
                    budget = _CONTINUOUS_FORWARD_LEASE
            elif creep:
                budget = pulse_length or min(PULSE_MAX, max(
                    PULSE_MIN, (distance - tolerance / 2) / max(speed, 1.0)))
            else:
                # A short renewable movement lease stops on missing updates. Near the
                # goal or a corner, measured speed limits travel before the next tick;
                # the endpoint also yields the slide measured after the last release.
                budget = min(.12, max(.005, (
                    distance - tolerance / 2 - (coast if precise_stop else 0)) / speed)) if (
                    terminal or corner) else .12
            sharp_turn = (check_rejoin is not None and not joining and abs(error) >= _NAVIGATION_SHARP_TURN
                            and not backward)
            # Carry W through a corner handoff without interrupting forward motion.
            moving_turn = (sharp_turn and through_corners and current.on_ground and walk
                           and (not precise_stop or entering_terminal_turn))
            if precise_release_at is not None or (sharp_turn and not moving_turn):
                walk = False
                budget = min(budget, PULSE_MAX)
            # Let frame-confirmed yaw catch up to a steep connector without releasing W.
            rejoin_slow = joining and (rejoin_slow or local_bend or abs(error) > _NAVIGATION_REJOIN_TURN)
            align = (not reached and precise_pulse_until is None and precise_release_at is None
                     and not (strict_path and precise_stop and horizontal <= tolerance))
            sharp_join = projected_course and joining and abs(error) >= _NAVIGATION_SHARP_TURN
            max_cruise_turn = (steering_controller.config.max_cruise_turn_deg
                               if steering_controller is not None else _NAVIGATION_REJOIN_TURN)
            turn_error = (math.copysign(min(abs(error), max_cruise_turn), error)
                          if check_rejoin is not None and ctx.forward and not (sharp_turn or sharp_join) else error)
            dx = (round(turn_error / sensitivity) if align and abs(error) > heading_tolerance
                  and turn_pending is None and current.on_ground else 0)
            if align and turn_pending is None:
                steer_after_corner = False
            if turn_step is not None:
                dx = max(-turn_step, min(turn_step, dx))
            if dx:
                turn_delta = dx
                turn_pending = _TurnFeedback(current, 'yaw', now, current.yaw + dx * sensitivity,
                                             tolerance=_RIFT_TURN_RESIDUAL if full_turns else 1)
            if strict_path:
                if precise_pulse_until is None:
                    precise = near_precise or paced_descent
                    eligible_retry = (callable(pulse_once) and precise and walk and current.on_ground
                                      and not dx and budget >= PULSE_MIN)
                    retry_frame = eligible_retry and retry_step == (index, backward)
                    if retry_frame:
                        pulse_window = pulse_once(backward=backward)
                    else:
                        slow_walk = ({'slow_walk': True}
                                     if walk and (slow_approach or approaching_bend or rejoin_slow or (moving_turn and precise_stop)) else {})
                        if slow_walk:
                            budget = _CONTINUOUS_FORWARD_LEASE
                            if (slow_approach and not moving and not dx and speed_xy <= _RIFT_PRECISE_SETTLED_SPEED
                                    and horizontal <= _RIFT_PRECISE_PULSE_DISTANCE):
                                # A full late frame from rest can carry through a narrow target.
                                # Bound the first W+Caps step, then read the coast before any correction.
                                slow_start_lease = max(PULSE_MIN, (horizontal - tolerance) / max(speed, 900))
                                if slow_start_lease < frame_seconds:
                                    budget = slow_start_lease
                                    precise = True
                        ctx.move(forward=walk and not backward, backward=walk and backward, dx=dx,
                                 lease_seconds=budget, **slow_walk)
                        pulse_window = budget
                    moving = ctx.forward or ctx.backward
                    slow_walking = slow_approach and ctx.forward
                    if moving and precise:
                        precise_pulse_until = time.monotonic() + pulse_window
                        precise_pulse_step = (index, backward) if eligible_retry and not retry_frame else None
                        frame_retry_active = retry_frame
                    elif retry_frame:
                        precise_release_at = clock()
            elif creep:
                ctx.move(forward=True, dx=dx)
                if ctx.forward:
                    settled_now = False
                    ctx.wait(ms=max(1, int(round(budget * 1000))))
                    ctx.move()
                    pulse_state = current.position, budget
                moving = ctx.forward
            else:
                ctx.move(forward=walk, dx=dx)
                moving = ctx.forward
                if moving:
                    pulse_state = None
            if moving and on_ready is not None:
                # The local action clock starts after turning and pressing W.
                on_ready()
                on_ready = None
            motion = 'S=按住' if strict_path and ctx.backward else f'W={"按住" if moving else "松开"}'
            if now >= diagnostics_at or (motion != last_motion and now >= diagnostics_at - .4):
                reason = ('空中' if not current.on_ground else '减速过弯' if moving and approaching_bend
                          else '终点减速' if moving and slow_approach else '正常前进' if moving
                          else '等待滑行结束' if precise_release_at is not None
                          else '等待转向反馈' if turn_pending is not None else '终点定位' if terminal
                          else '修正路线')
                ctx.log(f'导航反馈：路线点 {index + 1}/{len(route.points)}，'
                        f'{motion}，转向输入 {dx}，'
                        f'yaw {current.yaw:.2f}°，方向差 {error:.2f}°，距离 {distance:.1f}，'
                        f'坐标 {tuple(round(v, 2) for v in current.position)}，'
                        f'目标 {target}，速度 {speed_xy:.1f}，状态 {reason}，'
                        f'{"等待转向反馈" if turn_pending is not None else "转向已稳定"}', detail=True)
                last_motion = motion
                diagnostics_at = now + .5
            move_deadline = clock() + budget
            previous = current
            previous_forward_lease = sampled_forward_lease
            travel_time = 0.0
            missed_pulse = False
            missed_step = None
            while True:
                before_wait = clock()
                was_moving = moving
                lease = ctx.forward_lease if observe_forward else None
                was_forward = (lease is not None or (forward_received is not None or check_rejoin is not None)
                               and ctx.forward)
                ctx.wait(ms=_PRECISE_POLL_MS if correcting else 10)
                current = sample()
                now = clock()
                if was_moving:
                    travel_time += now - before_wait
                if precise_pulse_until is not None and time.monotonic() >= precise_pulse_until:
                    # Release even on a fresh tick. A correction pulse is never renewed.
                    missed_pulse = (ctx.move() is True and math.hypot(*velocity) <= _RIFT_PRECISE_SETTLED_SPEED)
                    missed_step, precise_pulse_step = precise_pulse_step, None
                    frame_retry_active = moving = False
                    precise_pulse_until, precise_release_at = None, now
                same_forward_lease = lease is not None and ctx.forward_lease is lease
                if observe_forward and (not same_forward_lease or turn_pending is not None):
                    forward_progress_lease = None
                    still_forward_frames = 0
                if current.client_time != previous.client_time:
                    displacement = math.dist(current.position, previous.position)
                    aligned_forward = (was_forward and turn_pending is None and previous.on_ground
                                       and current.on_ground
                                       and current.client_time > previous.client_time
                                       and abs(steering(previous, target)[1]) <= _RIFT_TURN_RESIDUAL)
                    if observe_forward:
                        sampled_forward_lease = lease if same_forward_lease else None
                        aligned_forward = (aligned_forward and same_forward_lease and previous_forward_lease is lease
                                           and current.client_time > previous.client_time
                                           and abs(steering(current, target)[1]) <= _RIFT_TURN_RESIDUAL)
                        if not aligned_forward:
                            forward_progress_lease = None
                        elif math.dist(previous.position[:2], target[:2]) - math.dist(current.position[:2], target[:2]) > 2:
                            # Prove travel on this lease before trusting later stationary frames.
                            forward_progress_lease = lease
                        aligned_forward = aligned_forward and lease is forward_progress_lease
                    if aligned_forward and displacement <= 2:
                        still_forward_frames += 1
                    else:
                        still_forward_frames = 0
                    if strict_path:
                        sample_seconds = max(.01, now - updated)
                        response_seconds = sample_seconds
                        frame_seconds = min(PULSE_MAX, sample_seconds)
                        previous_velocity = velocity
                        velocity = tuple((b - a) / sample_seconds
                                         for a, b in zip(previous.position[:2], current.position[:2]))
                        if slow_walk_at_goal and terminal and not travel_time and current.on_ground:
                            previous_speed = math.hypot(*previous_velocity)
                            current_speed = math.hypot(*velocity)
                            if previous_speed > _RIFT_PRECISE_SETTLED_SPEED and current_speed < previous_speed:
                                # Infer coast from two observed speeds with no forward input between frames.
                                slow_coast_seconds = (0.0 if current_speed < 1 else
                                    min(_STOP_COAST_SECONDS, sample_seconds / math.log(previous_speed / current_speed)))
                        if (missed_pulse and current.on_ground and displacement <= 1
                                and math.hypot(*velocity) <= _RIFT_PRECISE_SETTLED_SPEED):
                            precise_release_at = None
                            next_frame_retry = missed_step
                    if continuous_walk and turn_pending is not None:
                        wrong_way = 0.0
                        wrong_way_ticks = 0
                    elif travel_time > 0 and displacement > 1 and not correcting:
                        toward = tuple(b - a for a, b in zip(previous.position[:2], target[:2]))
                        delta = tuple(b - a for a, b in zip(previous.position[:2], current.position[:2]))
                        dot = sum(a * b for a, b in zip(toward, delta))
                        away = dot < -.5 * math.hypot(*toward) * math.hypot(*delta)
                        wrong_way = wrong_way + math.hypot(*delta) if away else 0.0
                        wrong_way_ticks = wrong_way_ticks + 1 if away else 0
                        if not strict_path and math.dist(current.position, target) > math.dist(previous.position, target) + 2:
                            # A knockback changes the origin, not the target. Restart
                            # distance progress so a large offset can be walked back.
                            best, progressed = math.dist(current.position, target), now
                        if wrong_way_ticks >= 3 and wrong_way >= 40:
                            raise RuntimeError('实际移动方向与目标相反，已停止；请核对游戏朝向和输入响应')
                    if travel_time > 0 and displacement > 1 and not correcting:
                        speed = max(100., displacement / travel_time)
                    updated = now
                    break
                if moving and precise_pulse_until is None and now >= move_deadline:
                    if strict_path:
                        ctx.move()
                    else:
                        if precise_stop:
                            release_state = (current.position, speed)
                            settled_now = False
                        ctx.brake()
                    moving = False
                if now - updated >= 1:
                    raise RouteTelemetryTimeout('角色状态快照未更新，停止跑图')
        if on_ready is not None:
            # Repeated-position marks have no walking phase but still own actions.
            on_ready()
        if final_yaw is not None or final_pitch is not None:
            # Re-read after stopping, even when the endpoint required no movement.
            ctx.move()
            current = fresh(current)
            heading_started = clock()
            current = align_heading(current, 'yaw', final_yaw, sensitivity, heading_started)
            # Calibrate pitch after yaw alignment in case the first turn changed it.
            current = align_heading(current, 'pitch', final_pitch,
                                    getattr(ctx, '_route_pitch_sensitivity', None), heading_started)
            # A displacement during turning becomes the next leg's starting position.
            if not _at_heading(current, final_yaw, final_pitch):
                raise RuntimeError('目标朝向精度不足，已停止；请降低鼠标灵敏度')
        ctx.log('SSJJ 路线完成')
        return current
    except RouteCombatInterrupted as encounter:
        encounter.pending_turn = turn_pending
        if turn_pending is not None:
            # The route clock excludes paused callbacks; the combat clock is monotonic.
            turn_pending.started += time.monotonic() - clock()
        raise
    finally:
        ctx.move()


def record_route(reader, seconds, *, spacing=100):
    """Read only: the user moves the player; no keyboard/mouse actions are sent."""
    if not math.isfinite(seconds) or not 1 <= seconds <= 3600:
        raise ValueError('录制时长需要在 1 到 3600 秒之间')
    initial = reader.snapshot_stable()
    _valid(initial, initial.map_id)
    points = [initial.position]
    end = time.monotonic() + seconds
    previous = initial
    latest = initial
    while time.monotonic() < end:
        time.sleep(0.1)
        latest = reader.snapshot_stable()
        _valid(latest, initial.map_id)
        if math.dist(previous.position, latest.position) > 1000:
            raise RuntimeError('录制中发生传送或坐标跳变，请重录')
        previous = latest
        if math.dist(points[-1], latest.position) >= spacing:
            points.append(latest.position)
    if math.dist(points[-1], latest.position) > 1:
        points.append(latest.position)
    return Route(initial.map_id, points)


def _join_nearby_route(context, reader, route, *, combat_session=None):
    context.checkpoint()
    current = reader.snapshot_stable()
    _valid(current, route.map_id)
    if not current.on_ground:
        raise RouteBlocked('请落地后再接入附近路线')

    start = current.position
    candidates = []
    for index, (a, b) in enumerate(zip(route.points, route.points[1:]), 1):
        if a[:2] == b[:2]:
            continue
        point, _ = _segment_projection(start, a, b)
        if abs(start[2] - point[2]) <= 15 and math.dist(start[:2], point[:2]) <= 75:
            candidates.append((math.dist(start, point), index, point))
    candidates = sorted(candidates)[:64]
    unavailable = '当前位置附近没有经过碰撞校验的同层接入路线'
    if not candidates:
        raise RouteBlocked(unavailable)

    exports = BASE_DIR / '研究' / 'SSJJ-map-analysis' / 'output' / 'maps' / f'maps_map{route.map_id}'
    geometry = list(exports.glob('*/geometry.json'))
    cli = BASE_DIR / 'tools' / 'ssjj_navmesh' / 'walk-join.mjs'
    node = shutil.which('node')
    if len(geometry) != 1 or node is None or not cli.is_file():
        raise RouteBlocked('附近接入需要本机 Node.js 和当前地图唯一的 SCE106 碰撞导出')
    payload = json.dumps({'start': start, 'candidates': [point for _, _, point in candidates]})
    try:
        result = subprocess.run([node, str(cli), str(geometry[0].parent)], input=payload,
                                capture_output=True, encoding='utf-8', timeout=4,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RouteBlocked('附近路线碰撞校验未完成') from exc
    if result.returncode:
        raise RouteBlocked(f'附近路线碰撞校验失败：{result.stderr.strip() or "没有有效的地图碰撞数据"}')
    try:
        selected = int(result.stdout.strip())
    except ValueError as exc:
        raise RouteBlocked('附近路线碰撞校验未返回有效结果') from exc
    if not 0 <= selected < len(candidates):
        raise RouteBlocked(unavailable)
    _, index, point = candidates[selected]

    context.checkpoint()
    current = reader.snapshot_stable()
    _valid(current, route.map_id)
    if not current.on_ground or math.dist(current.position, start) > 1:
        raise RouteBlocked('校验附近路线期间角色位置发生变化，请停稳后再试')
    context.log(f'附近路线接入：第 {index} 段，同层接入距离 {math.dist(start, point):.1f}')
    if math.dist(start, point) > 1:
        def check_connector(sample, waypoint):
            expected, _ = _segment_projection(sample.position, start, point)
            if not sample.on_ground or math.dist(sample.position, expected) > 12:
                raise RouteBlocked('角色偏离已校验的附近接入路段')
            return sample, waypoint

        connector = Route(route.map_id, [start, point])
        options = dict(strict_path=True, start_index=1, terminal_tolerance=12, on_progress=check_connector)
        if combat_session is None:
            follow_route(context, connector, reader=reader, **options)
        else:
            from tools.ssjj_challenge_battle import follow_combat_route
            follow_combat_route(context, connector, session=combat_session, **options)
    return Route(route.map_id, [point, *route.points[index:]])


def run_route_action(player, action):
    """Execute an embedded route through the normal script player.

    人不在这一局游戏里（没开、没进对局、不在前台、换图）时跳过这条路线并记一条
    日志：不把输入发给别的窗口，脚本继续往下执行，而不是整场异常收尾。
    """
    route = Route(action['map_id'], action['points'])
    resume_nearby = action.get('resume_nearby', False)
    if type(resume_nearby) is not bool:
        raise ValueError('附近接入设置必须是布尔值')
    final_yaw, final_pitch = action.get('final_yaw'), action.get('final_pitch')
    _validate_final_heading(final_yaw, final_pitch)
    from .background_policy import background_binding

    try:
        with background_binding(player, '坐标跑图'):
            reader = plugin.SSJJReader()
    except (MemoryPluginUnavailable, plugin.GameUnavailable) as exc:
        player._log_event(f'跳过坐标跑图：{exc}')
        return None
    with reader as active:
        from .ssjj_workspace_input import workspace_battle

        context = None
        with background_binding(player, '坐标跑图'):
            workspace = workspace_battle(active.pid)
            if workspace is not None:
                from .ssjj_rift_input import open_workspace_input
                from tools.ssjj_challenge_battle import bind_route_session
                same_battle = bind_route_session(active, route.map_id, workspace)
                context = open_workspace_input(player, active, route.map_id, process=workspace.process,
                                               background_check=same_battle)
            elif _background_input_ready(player):
                from .ssjj_rift_input import open_desktop_input
                context = open_desktop_input(player, active, route.map_id)
        if context is None:
            try:
                active.require_foreground()
            except plugin.GameUnavailable as exc:
                player._log_event(f'跳过坐标跑图：{exc}')
                return None
            context = RouteContext(player, active, route.map_id)
        try:
            from tools.ssjj_challenge_battle import bind_route_combat, follow_combat_route
            session = bind_route_combat(active, context, route.map_id, player=player)
            if resume_nearby:
                route = _join_nearby_route(context, active, route, combat_session=session)
            follow_combat_route(context, route, session=session, final_yaw=final_yaw, final_pitch=final_pitch)
        except plugin.GameUnavailable as exc:
            player._log_event(f'坐标跑图中断：{exc}；跳过剩余路径，脚本继续执行')
            return None
        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser(description='SSJJ 只读路线录制；手动走路线')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=float, default=30)
    parser.add_argument('--delay', type=float, default=5)
    args = parser.parse_args()
    if not math.isfinite(args.delay) or not 0 <= args.delay <= 60:
        parser.error('delay 必须在 0 到 60 秒之间')
    print(f'{args.delay:g} 秒后开始录制，请切回游戏，手动走一段平地路线。', flush=True)
    time.sleep(args.delay)
    with plugin.SSJJReader() as reader:
        route = record_route(reader, args.seconds)
    route.save(args.output)
    print(f'已保存地图 {route.map_id} 的 {len(route.points)} 个点：{args.output}', flush=True)


if __name__ == '__main__':
    main()
