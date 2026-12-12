"""Pure-Pursuit + cross-track damped continuous path steering controller.

Adapted from the geometric Pure Pursuit & Stanley cross-track damping formulations
(e.g. PythonRobotics, MIT) into a lightweight, zero-dependency controller tailored
for discrete-frame keyboard/mouse navigation.
"""
from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True, slots=True)
class SteeringConfig:
    """Tuning parameters for non-stop, non-oscillating cruise steering."""

    min_lookahead: float = 120.0
    max_lookahead: float = 340.0
    speed_lookahead_gain: float = 0.26
    straight_corridor_blend_dist: float = 280.0
    lateral_deadband: float = 4.0
    heading_enter_deg: float = 1.0
    heading_exit_deg: float = 0.7
    derivative_damping: float = 0.28
    reversal_window_seconds: float = 0.30
    reversal_small_lateral: float = 18.0
    reversal_micro_deg: float = 1.25
    max_cruise_turn_deg: float = 45.0


@dataclass(frozen=True, slots=True)
class SteeringOutput:
    """Computed aim target and damped yaw correction for one control tick."""

    aim_point: tuple[float, float, float]
    raw_error: float
    damped_error: float
    lateral_error: float
    should_turn: bool


def _angle_delta(target_deg: float, current_deg: float) -> float:
    return (target_deg - current_deg + 180.0) % 360.0 - 180.0


def _segment_projection_2d(
    position: tuple[float, float, float],
    start: tuple[float, float, float],
    end: tuple[float, float, float],
) -> tuple[tuple[float, float, float], float, float, float]:
    """Return (clamped_point, along, signed_lateral_left, length_xy)."""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-6:
        return start, 0.0, 0.0, 0.0
    ux, uy = dx / length, dy / length
    rx, ry = position[0] - start[0], position[1] - start[1]
    along = (rx * ux + ry * uy) / length
    clamped = min(1.0, max(0.0, along))
    proj = tuple(a + clamped * (b - a) for a, b in zip(start, end))
    # Signed lateral offset (positive to the left of the start->end unit vector)
    lateral = rx * (-uy) + ry * ux
    return proj, along, lateral, length


def _is_sharp_corner(
    points: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    index: int,
    threshold_deg: float = 25.0,
) -> bool:
    if index <= 0 or index >= len(points) - 1:
        return False
    p0, p1, p2 = points[index - 1], points[index], points[index + 1]
    dx1, dy1 = p1[0] - p0[0], p1[1] - p0[1]
    dx2, dy2 = p2[0] - p1[0], p2[1] - p1[1]
    if math.hypot(dx1, dy1) <= 1e-6 or math.hypot(dx2, dy2) <= 1e-6:
        return False
    turn = _angle_delta(math.degrees(math.atan2(dy2, dx2)), math.degrees(math.atan2(dy1, dx1)))
    return abs(turn) >= threshold_deg


def polyline_lookahead(
    position: tuple[float, float, float],
    points: list[tuple[float, float, float]] | tuple[tuple[float, float, float], ...],
    index: int,
    lookahead_dist: float,
    *,
    stop_indices: set[int] | frozenset[int] | tuple[int, ...] = (),
) -> tuple[float, float, float]:
    """Advance along route segments from the current projection by lookahead_dist.

    Stops cleanly at the active segment's end when that index is in stop_indices
    or at the end of the route, preventing corner cutting into stationary gates/stops.
    """
    if index <= 0 or index >= len(points):
        return tuple(points[min(max(index, 0), len(points) - 1)])
    start = points[index - 1]
    end = points[index]
    proj, along, _, length = _segment_projection_2d(position, start, end)
    remaining_on_leg = max(0.0, (1.0 - max(0.0, along)) * length)
    if lookahead_dist <= remaining_on_leg and length > 1e-6:
        fraction = max(0.0, along) + lookahead_dist / length
        fraction = min(1.0, max(0.0, fraction))
        return tuple(a + fraction * (b - a) for a, b in zip(start, end))
    if index in stop_indices or index >= len(points) - 1:
        return tuple(end)
    budget = max(0.0, lookahead_dist - remaining_on_leg)
    for leg in range(index + 1, len(points)):
        seg_start = points[leg - 1]
        seg_end = points[leg]
        seg_len = math.dist(seg_start[:2], seg_end[:2])
        if seg_len <= 1e-6:
            if leg in stop_indices:
                return tuple(seg_end)
            continue
        if budget <= seg_len:
            t = budget / seg_len
            return tuple(a + t * (b - a) for a, b in zip(seg_start, seg_end))
        if leg in stop_indices or leg >= len(points) - 1 or _is_sharp_corner(points, leg):
            return tuple(seg_end)
        budget -= seg_len
    return tuple(points[-1])


class ContinuousSteeringController:
    """Damped Pure-Pursuit controller with hysteresis and anti-reversal guard."""

    def __init__(self, config: SteeringConfig | None = None):
        self.config = config or SteeringConfig()
        self._last_turn_sign = 0
        self._last_turn_at = -math.inf
        self._previous_lateral: float | None = None
        self._previous_time: float | None = None
        self._previous_index: int | None = None
        self._correcting = False

    def reset(self) -> None:
        self._last_turn_sign = 0
        self._last_turn_at = -math.inf
        self._previous_lateral = None
        self._previous_time = None
        self._previous_index = None
        self._correcting = False

    def compute_turn_error(
        self,
        position: tuple[float, float, float],
        yaw: float,
        velocity: tuple[float, float],
        points,
        index: int,
        now: float,
        *,
        stop_indices=(),
        required_indices=(),
        precise_stop: bool = False,
        through_corners: bool = True,
        response_seconds: float = 0.0,
    ) -> SteeringOutput:
        if index <= 0 or index >= len(points):
            target = tuple(points[min(max(index, 0), len(points) - 1)])
            return SteeringOutput(target, 0.0, 0.0, 0.0, False)

        cfg = self.config
        start, end = points[index - 1], points[index]
        _, along, signed_lateral, seg_len = _segment_projection_2d(position, start, end)
        lateral_abs = abs(signed_lateral)
        speed_xy = math.hypot(*velocity)
        dist_to_end = math.dist(position[:2], end[:2])

        if self._previous_index != index:
            self._previous_lateral = signed_lateral
            self._previous_time = now
            self._previous_index = index
            lateral_rate = 0.0
        else:
            dt = max(1e-3, now - (self._previous_time if self._previous_time is not None else now))
            lateral_rate = (
                (signed_lateral - self._previous_lateral) / dt
                if self._previous_lateral is not None and now > (self._previous_time or -math.inf)
                else 0.0
            )
            self._previous_lateral = signed_lateral
            self._previous_time = now

        stops = set(stop_indices) | set(required_indices)
        terminal = index == len(points) - 1
        if precise_stop or terminal or index in stops:
            stops.add(index)
        elif _is_sharp_corner(points, index) and dist_to_end > 45.0:
            # Keep aim aligned down the incoming corridor until close to sharp vertices
            # so continuous cornering doesn't clip inside corridor walls.
            stops.add(index)

        # Adaptive lookahead shrinks cleanly on final approach to an explicit stop.
        base_ld = max(cfg.min_lookahead, min(cfg.max_lookahead, cfg.min_lookahead + cfg.speed_lookahead_gain * speed_xy))
        # Look beyond command delivery and its next telemetry response. A fixed
        # short carrot chases an already passed point when snapshots arrive late.
        base_ld = max(base_ld, 4 * speed_xy * response_seconds)
        if (precise_stop or terminal or index in stops) and dist_to_end <= max(base_ld, cfg.straight_corridor_blend_dist):
            aim_point = tuple(end)
        elif not through_corners:
            aim_point = tuple(end)
        elif lateral_abs <= cfg.lateral_deadband and along < 1.0 and abs(start[2] - end[2]) <= 10.0 and index in stops:
            # Already seated inside a flat corridor heading directly to a stopped endpoint.
            aim_point = tuple(end)
        else:
            ld = base_ld if (not stops or index not in stops or dist_to_end > base_ld) else max(40.0, dist_to_end)
            aim_point = polyline_lookahead(position, points, index, ld, stop_indices=stops)

        dx = aim_point[0] - position[0]
        dy = aim_point[1] - position[1]
        desired_yaw = yaw if abs(dx) < 1e-6 and abs(dy) < 1e-6 else math.degrees(math.atan2(dy, dx))
        raw_error = _angle_delta(desired_yaw, yaw)

        damped_error = raw_error
        # Cross-track derivative damping: if already moving back toward the centerline,
        # temper the corrective steering angle so the actor settles smoothly without overshoot.
        if (
            not precise_stop
            and lateral_abs > 1.0
            and abs(raw_error) < 35.0
            and speed_xy > 80.0
            and signed_lateral * lateral_rate < 0.0
        ):
            converging_deg = math.degrees(math.atan2(abs(lateral_rate), max(150.0, speed_xy)))
            reduction = min(abs(raw_error) * 0.45, cfg.derivative_damping * converging_deg)
            damped_error = math.copysign(max(0.0, abs(raw_error) - reduction), raw_error)

        # Hysteresis + anti-reversal guard against tiny ping-pong oscillations.
        sign = 1 if damped_error > 0 else (-1 if damped_error < 0 else 0)
        if (
            self._last_turn_sign != 0
            and sign == -self._last_turn_sign
            and (now - self._last_turn_at) <= cfg.reversal_window_seconds
            and lateral_abs <= cfg.reversal_small_lateral
            and abs(damped_error) <= cfg.reversal_micro_deg
        ):
            self._correcting = False
            return SteeringOutput(aim_point, raw_error, 0.0, lateral_abs, False)

        threshold = cfg.heading_exit_deg if self._correcting else cfg.heading_enter_deg
        should_turn = abs(damped_error) > threshold
        if not should_turn:
            self._correcting = False
            return SteeringOutput(aim_point, raw_error, damped_error, lateral_abs, False)

        self._correcting = True
        if abs(raw_error) <= 45.0:
            damped_error = math.copysign(min(abs(damped_error), cfg.max_cruise_turn_deg), damped_error)
        self._last_turn_sign = 1 if damped_error > 0 else -1
        self._last_turn_at = now
        return SteeringOutput(aim_point, raw_error, damped_error, lateral_abs, True)
