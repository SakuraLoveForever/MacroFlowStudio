"""Route snapshots shared between the navigation worker and the Qt minimap."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from threading import Lock


TRAIL_POINTS = 1024


@dataclass(frozen=True)
class NavigationGate:
    number: int
    position: tuple
    cleared: bool = False
    state: str = 'unknown'
    hp_ratio: float | None = None
    config: dict | None = None


@dataclass(frozen=True)
class NavigationEngagement:
    number: int
    position: tuple
    radius: float
    alive: int


@dataclass(frozen=True)
class NavigationFrame:
    map_id: int
    hwnd: int | None
    points: tuple
    position: tuple
    yaw: float | None
    next_index: int
    leg: tuple
    phase: str
    planned_points: tuple = ()
    trail: tuple = ()
    gates: tuple = ()
    engagements: tuple = ()


_current = ContextVar('navigation_minimap_scope', default=None)
_lock = Lock()
_visible = None


class _RouteOverlay:
    def __init__(self):
        self.frame = None
        self.points = ()
        self.map_id = None
        self.hwnd = None
        self.planned_points = ()
        self.gates = ()
        self.engagements = ()
        self.trail = ()
        self._new_segment = False
        self._entire_route = False

    def plan(self, route, hwnd, *, entire_route=False):
        if self.map_id is not None and self.map_id != route.map_id:
            self.frame = None
            self.gates = self.engagements = self.trail = ()
            self.planned_points = ()
            self._new_segment = self._entire_route = False
        self.map_id = route.map_id
        self.hwnd = hwnd
        self.points = tuple(tuple(point) for point in route.points)
        if entire_route or not self._entire_route:
            self.planned_points = self.points
        self._entire_route |= entire_route
        if entire_route:
            door_configs = getattr(route, 'door_configs', {}) or {}
            positions = dict.fromkeys(self.points[door] for door, _following in getattr(route, 'gate_segments', ()))
            if getattr(route, 'door_at_end', False):
                positions[self.points[-1]] = None
            previous = {gate.position: gate for gate in self.gates}
            ordered = list(self.gates)
            for position in positions:
                if position not in previous:
                    cfg = door_configs.get(position)
                    cfg_dict = cfg.to_dict() if hasattr(cfg, 'to_dict') else (dict(cfg) if isinstance(cfg, dict) else None)
                    gate = NavigationGate(len(ordered) + 1, position, config=cfg_dict)
                    ordered.append(gate)
                    previous[position] = gate
            self.gates = tuple(ordered)

    def _record_pose(self, position):
        position = tuple(position)
        if not self.trail or self._new_segment:
            self.trail += ((position,),)
            self._new_segment = False
        elif self.trail[-1][-1] != position:
            self.trail = (*self.trail[:-1], (*self.trail[-1], position))
        excess = sum(map(len, self.trail)) - TRAIL_POINTS
        while excess > 0:
            first = self.trail[0]
            if len(first) <= excess:
                self.trail = self.trail[1:]
                excess -= len(first)
            else:
                self.trail = (first[excess:], *self.trail[1:])
                break

    def discontinuity(self):
        """Do not join a death/respawn or displaced replan with invented movement."""
        self._new_segment = True

    def _frame(self, position, yaw, index, leg, phase):
        return NavigationFrame(self.map_id, self.hwnd, self.points, tuple(position), yaw,
                               index, leg, phase, self.planned_points, self.trail,
                               self.gates, self.engagements)

    def _publish(self, frame):
        global _visible
        with _lock:
            self.frame = frame
            _visible = self

    def track(self, sample, index, rejoin):
        position = tuple(sample.position)
        self._record_pose(position)
        if rejoin is None:
            leg = (position, self.points[index])
            phase = 'following'
        else:
            index, _, *connector = rejoin
            end = self.points[index]
            leg = (position, *connector)
            if leg[-1] != end:
                leg += (end,)
            phase = 'rejoining'
        self._publish(self._frame(position, sample.yaw, index, leg, phase))

    def engage(self, position, radius, alive):
        """Annotate the actual stop triggered by a fresh positive encounter."""
        self._record_pose(position)
        marker = NavigationEngagement(len(self.engagements) + 1, tuple(position), float(radius), alive)
        self.engagements += (marker,)
        self._publish(replace(self.frame, position=tuple(position), phase='combat', leg=(),
                              trail=self.trail, engagements=self.engagements))
        return marker

    def gate(self, position, sample, *, state='unknown', hp_ratio=None, config=None):
        if self.frame is None:
            return None
        position = tuple(position)
        gate = next((gate for gate in self.gates if gate.position == position), None)
        if gate is None:
            gate = NavigationGate(len(self.gates) + 1, position, state=state, hp_ratio=hp_ratio, config=config)
            self.gates += (gate,)
        elif state != 'unknown' or hp_ratio is not None or config is not None:
            updated = replace(
                gate,
                state=state if state != 'unknown' else gate.state,
                cleared=(state in ('broken', 'skipped')) or gate.cleared,
                hp_ratio=hp_ratio if hp_ratio is not None else gate.hp_ratio,
                config=config if config is not None else gate.config,
            )
            self.gates = tuple(updated if g.position == position else g for g in self.gates)
            gate = updated
        self._record_pose(sample.position)
        self._publish(replace(self.frame, position=tuple(sample.position), yaw=sample.yaw,
                              phase='gate', leg=(), gates=self.gates, trail=self.trail))
        return gate

    def gate_state(self, position, state: str, *, hp_ratio: float | None = None, config: dict | None = None):
        pos = tuple(position)
        cleared = state in ('broken', 'skipped')
        updated_gates = []
        found = False
        for gate in self.gates:
            if gate.position == pos:
                found = True
                updated_gates.append(replace(
                    gate,
                    state=state,
                    cleared=cleared,
                    hp_ratio=hp_ratio if hp_ratio is not None else (0.0 if state == 'broken' else gate.hp_ratio),
                    config=config if config is not None else gate.config,
                ))
            else:
                updated_gates.append(gate)
        if not found:
            updated_gates.append(NavigationGate(len(updated_gates) + 1, pos, cleared=cleared,
                                                state=state, hp_ratio=hp_ratio, config=config))
        self.gates = tuple(updated_gates)
        if self.frame is not None:
            self._publish(replace(self.frame, gates=self.gates))

    def gate_cleared(self, position):
        self.gate_state(position, 'broken', hp_ratio=0.0)

    def resume(self):
        if self.frame is not None:
            self._publish(replace(self.frame, phase='following', leg=()))

    def replanning(self, sample=None, index=None):
        frame = self.frame
        if frame is None:
            if sample is None:
                return
            self._record_pose(sample.position)
            frame = self._frame(sample.position, sample.yaw, index, (), 'replanning')
        elif sample is not None:
            frame = replace(frame, position=tuple(sample.position), yaw=sample.yaw,
                            next_index=frame.next_index if index is None else index)
        self._publish(replace(frame, phase='replanning', leg=()))

    def finish(self):
        global _visible
        with _lock:
            self.frame = None
            if _visible is self:
                _visible = None


@contextmanager
def navigation_scope():
    overlay = _current.get()
    if overlay is not None:
        yield overlay
        return
    overlay = _RouteOverlay()
    token = _current.set(overlay)
    try:
        yield overlay
    finally:
        overlay.finish()
        _current.reset(token)


def pause_navigation():
    overlay = _current.get()
    if overlay is not None and overlay.frame is not None and overlay.frame.phase not in ('combat', 'gate'):
        overlay._publish(replace(overlay.frame, phase='paused', leg=()))


def update_suspended_pose(position, yaw):
    overlay = _current.get()
    if overlay is not None and overlay.frame is not None and overlay.frame.phase in ('paused', 'replanning', 'combat', 'gate'):
        overlay._record_pose(position)
        overlay._publish(replace(overlay.frame, position=tuple(position), yaw=yaw, trail=overlay.trail))


def navigation_overlay():
    """Return the scope already owned by this route's IO thread, if any."""
    return _current.get()


def navigation_snapshot():
    with _lock:
        return _visible.frame if _visible is not None else None
