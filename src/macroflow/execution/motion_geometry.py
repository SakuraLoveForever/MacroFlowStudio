"""Geometry shared by live in-game decisions and local replay."""

import math
from dataclasses import dataclass


AIM_TOLERANCE = .75
AIM_RESPONSE_SECONDS = 1.0
AIM_PARTIAL_SETTLE_SECONDS = .06
AIM_PARTIAL_WAIT_SECONDS = .15
AIM_SAMPLE_LIMIT = .20


@dataclass
class AimTurnFeedback:
    angles: tuple[float, float]
    expires: float
    initial: tuple[float, float] | None = None
    stable_angles: tuple[float, float] | None = None
    stable_since: float = 0.0
    last_sample_at: float = 0.0
    target_id: int = 0
    observed_progress: bool = False

    def confirmed(self, angles):
        return all(abs(angle_delta(expected, actual)) <= AIM_TOLERANCE
                   for expected, actual in zip(self.angles, angles))

    def awaiting(self, angles, now, *, retry_on_timeout=False):
        if self.confirmed(angles):
            return False
        if self.initial is not None:
            # A late second axis must finish before correcting a partial turn.
            if (self.stable_angles is None or now - self.last_sample_at > AIM_SAMPLE_LIMIT
                    or any(abs(angle_delta(actual, stable)) > .05
                           for actual, stable in zip(angles, self.stable_angles))):
                self.stable_angles, self.stable_since = angles, now
            self.last_sample_at = now
            requested = tuple(angle_delta(expected, initial) for expected, initial in zip(self.angles, self.initial))
            self.observed_progress |= any(abs(delta) > AIM_TOLERANCE
                                          and abs(angle_delta(actual, initial)) > .05
                                          for delta, actual, initial in zip(requested, angles, self.initial))
            progressed = all(abs(delta) <= AIM_TOLERANCE
                             or abs(angle_delta(actual, initial)) > .05
                             for delta, actual, initial in zip(requested, angles, self.initial))
            initial_error = max(map(abs, requested))
            residual = max(abs(angle_delta(expected, actual)) for expected, actual in zip(self.angles, angles))
            if (progressed and residual < initial_error - .05
                    and now >= self.expires - AIM_RESPONSE_SECONDS + AIM_PARTIAL_WAIT_SECONDS
                    and now - self.stable_since >= AIM_PARTIAL_SETTLE_SECONDS):
                return False
        if now >= self.expires:
            if retry_on_timeout:
                return False
            expected_yaw, expected_pitch = self.angles
            actual_yaw, actual_pitch = angles
            raise RuntimeError(f'战斗端未确认鼠标转向到位，目标角度 ({expected_yaw:.2f}°, {expected_pitch:.2f}°)，'
                               f'实测角度 ({actual_yaw:.2f}°, {actual_pitch:.2f}°)')
        return True


def require_navigation_algorithm(algorithm):
    if algorithm not in ('dijkstra', 'astar'):
        raise ValueError('寻路算法请选择 Dijkstra 或 A*。')
    return algorithm


def navigation_aim_point(enemy, target_point):
    if target_point == 'feet':
        return enemy.feet
    center = getattr(enemy, 'center', None)
    if target_point == 'body':
        return center
    if target_point != 'head' or center is None or enemy.feet is None:
        return None
    # The snapshot exposes pose-adjusted body bounds but no head bone. Estimate
    # a point inside the upper part of the same bounds.
    return (*center[:2], center[2] + (center[2] - enemy.feet[2]) * .8)


def aim_target_point(target, preferred_point):
    point = navigation_aim_point(target, 'body' if preferred_point == 'center' else preferred_point)
    return target.feet if point is None else point


def steering(sample, target):
    dx, dy = target[0] - sample.position[0], target[1] - sample.position[1]
    heading = math.degrees(math.atan2(dy, dx))
    return math.dist(sample.position, target), (heading - sample.yaw + 180) % 360 - 180


def navigation_arrived(position, target, *, algorithm='astar'):
    radius = 35 if algorithm == 'dijkstra' else 50
    return math.dist(position[:2], target[:2]) < radius


def angle_delta(target, current):
    return (target - current + 180) % 360 - 180


def aim_error(camera, angles, point):
    x, y, z = point[0] - camera[0], point[1] - camera[1], point[2] - camera[2]
    # A vertical direction has no yaw; do not turn toward the atan2(0, 0) artifact.
    yaw = angles[0] if x == 0 and y == 0 and z != 0 else math.degrees(math.atan2(y, x))
    pitch = math.degrees(math.atan2(z, math.hypot(x, y)))
    return angle_delta(yaw, angles[0]), angle_delta(pitch, angles[1])


def _target_position(enemy):
    feet = getattr(enemy, 'feet', None)
    return feet if feet is not None else getattr(enemy, 'center', None)


def _nearest_target(enemies, position):
    return min(enemies, key=lambda enemy: (
        math.dist(position, point) if (point := _target_position(enemy)) is not None else math.inf,
        enemy.identity), default=None)


def select_target(enemies, actor_position):
    """Choose the nearest living boss, then the nearest living minor enemy."""
    enemies = tuple(enemies)
    candidates = [enemy for enemy in enemies if not getattr(enemy, 'dead', False)
                  and (point := _target_position(enemy)) is not None
                  and math.dist(actor_position, point) > 1]
    return TargetLock().select(enemies, actor_position, candidates=candidates)


class TargetLock:
    """Keep one identity until explicit death; a living boss preempts a minor."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.identity = None
        self.boss = False
        self._known_bosses = set()

    @property
    def has_known_bosses(self):
        return bool(self._known_bosses)

    def select(self, all_enemies, actor_position, *, candidates=None):
        enemies = tuple(all_enemies)
        for enemy in enemies:
            if getattr(enemy, 'dead', False):
                self._known_bosses.discard(enemy.identity)
                if enemy.identity == self.identity:
                    self.identity, self.boss = None, False
            elif enemy.boss:
                self._known_bosses.add(enemy.identity)
        alive = [enemy for enemy in enemies if not getattr(enemy, 'dead', False)]
        aimable = tuple(enemy for enemy in (alive if candidates is None else candidates)
                        if _target_position(enemy) is not None)
        bosses = [enemy for enemy in alive if enemy.boss and _target_position(enemy) is not None]
        if self.identity is None or (self.has_known_bosses and not self.boss):
            if self.has_known_bosses:
                self.identity, self.boss = None, True
                group = bosses
            else:
                group = [enemy for enemy in aimable if not getattr(enemy, 'dead', False)]
            target = _nearest_target(group, actor_position)
            if target is not None:
                self.identity, self.boss = target.identity, bool(target.boss)
        return next((enemy for enemy in aimable if enemy.identity == self.identity
                     and not getattr(enemy, 'dead', False)
                     and _target_position(enemy) is not None), None)
