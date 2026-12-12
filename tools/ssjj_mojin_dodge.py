"""Recognize the observed 39/41 ground warnings and validate local evasion."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest
import math
import shutil

from macroflow.execution.mojin_route import MOJIN_GEOMETRY_PATH, MOJIN_MAP_ID
from macroflow.execution.ssjj_rift_navigation import (
    LocalPlanTimeout, NoCompleteRoute, OffMeshStart, _NavmeshWorker,
)
from macroflow.input.wininput import send_key


EVENT_IDS = {39, 41}
RING_MARGIN = 64
COAST_DISTANCE = 210
MAX_ESCAPE_DISTANCE = 1400
CHECKED_LOOKAHEAD = 360
PULSE_SECONDS = 0.12
MESH_HASH = 'bce3082fcce84facb12c4a171e9dcb659da93a5a7ce93b754890725b1d2b30c3'
GEOMETRY_HASH = '440e2754aac10cd30385f9f4038a4a46b133c71fadf2e26fc68dd90bc7d9866c'
Point = tuple[float, float, float]


@dataclass(frozen=True)
class Hazard:
    event_id: int
    center: Point
    radius: int


@dataclass(frozen=True)
class Escape:
    keys: tuple[int, ...]
    end: Point
    distance: float


def read_hazards(reader, pve, shared):
    entities, check = pve.context_entities(reader, shared, 'sceneObject')
    warnings = set()
    for entity in entities:
        enabled_slot = reader.field(entity, '_isEnabled')
        if reader.read(enabled_slot, 1) != b'\x01':
            continue
        components = pve.component_map(reader, entity)
        effect = components.get('LocalEntityEffectComponent')
        if effect is None or 'DestroyComponent' in components:
            continue
        event_slot = reader.field(effect, 'EventData')
        event = reader.ptr(event_slot)
        if not event or reader.classname(reader.classof(event)) != 'TowerEventEntityData':
            continue
        base_slot = reader.field(event, '_baseEventEntity')
        base = reader.ptr(base_slot)
        if not base:
            raise pve.SnapshotChanged('预警事件尚未就绪')
        event_id = reader.nullable(base, '_eventId', '<i', required=False)
        if event_id not in EVENT_IDS:
            continue
        center = tuple(reader.nullable(base, axis, '<f', required=False) for axis in ('_x', '_y', '_z'))
        radius = reader.nullable(event, '_range', '<i', required=False)
        duration = reader.nullable(event, '_time', '<i', required=False)
        if (not all(value is not None and math.isfinite(value) and abs(value) < 1e8 for value in center)
                or radius is None or not 0 < radius <= 2000
                or duration is None or not 0 < duration <= 10000
                or reader.ptr(event_slot) != event or reader.ptr(base_slot) != base
                or reader.read(enabled_slot, 1) != b'\x01'
                or 'DestroyComponent' in pve.component_map(reader, entity)):
            raise pve.SnapshotChanged('预警数据无效或正在变化')
        warnings.add(Hazard(event_id, center, radius))
    check()
    return tuple(sorted(warnings, key=lambda warning: (warning.event_id, warning.center, warning.radius)))


def in_danger(position, warnings):
    # No vertical range has been verified for these warnings. Treat each as a cylinder.
    return any(math.dist(position[:2], warning.center[:2]) <= warning.radius + RING_MARGIN
               for warning in warnings)


def escape_candidates(position, yaw, warnings):
    x, y, z = position
    offsets = [(x - warning.center[0], y - warning.center[1], warning.radius + RING_MARGIN)
               for warning in warnings]
    if not any(math.hypot(dx, dy) <= radius for dx, dy, radius in offsets):
        return ()
    candidates = []
    for rotation, keys in ((0, 'W'), (-45, 'WD'), (-90, 'D'), (-135, 'SD'),
                           (180, 'S'), (135, 'SA'), (90, 'A'), (45, 'WA')):
        angle = math.radians(yaw + rotation)
        ux, uy = math.cos(angle), math.sin(angle)
        distance = 0.0
        for dx, dy, radius in offsets:
            delta = math.hypot(dx, dy)
            if delta <= radius:
                dot = dx * ux + dy * uy
                distance = max(distance, -dot + math.sqrt(max(0, dot ** 2 + radius ** 2 - delta ** 2)))
        # Check a coast allowance after leaving the rings, and avoid entering a
        # ring we are currently outside even if the endpoint is clear.
        distance += COAST_DISTANCE
        if distance > MAX_ESCAPE_DISTANCE:
            continue
        for dx, dy, radius in offsets:
            if math.hypot(dx, dy) <= radius:
                continue
            closest = min(distance, max(0, -(dx * ux + dy * uy)))
            if math.hypot(dx + closest * ux, dy + closest * uy) <= radius:
                break
        else:
            candidates.append(Escape(tuple(map(ord, keys)), (x + ux * distance, y + uy * distance, z), distance))
    return tuple(sorted(candidates, key=lambda item: round(item.distance, 4)))


def straight_route(points, start, end):
    if (not isinstance(points, list) or len(points) < 2
            or any(not isinstance(point, list) or len(point) != 3
                   or any(type(value) not in (int, float) or not math.isfinite(value) for value in point)
                   for point in points)):
        return False
    if math.dist(points[0][:2], start[:2]) > 4 or math.dist(points[-1][:2], end[:2]) > 4:
        return False
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if not length:
        return False
    previous = -4
    for x, y, z in points:
        vx, vy = x - start[0], y - start[1]
        along = (vx * dx + vy * dy) / length
        lateral = abs(vx * dy - vy * dx) / length
        if along < previous or along > length + 4 or lateral > 4 or abs(z - start[2]) > 8:
            return False
        previous = along
    return True


def still_on_escape(start, current, escape):
    dx, dy = ((end - origin) / escape.distance for origin, end in zip(start[:2], escape.end[:2]))
    x, y = (value - origin for value, origin in zip(current[:2], start[:2]))
    # The player may coast during planning. Do not reuse the path when their
    # displacement strays outside the corridor we actually checked.
    return (-3 <= x * dx + y * dy <= 40 and abs(x * dy - y * dx) <= 6
            and abs(current[2] - start[2]) <= 5)


def pulse(keys, allowed, wait, seconds=PULSE_SECONDS, *, key_input=None):
    send = send_key if key_input is None else key_input
    pressed = []
    try:
        for key in keys:
            if not allowed():
                return
            pressed.append(key)
            send(key, True)
        wait(seconds)
    finally:
        for key in reversed(pressed):
            send(key, False)


class DodgePlanner:
    def __init__(self, worker, geometry):
        self.worker = worker
        self.geometry = str(geometry)

    @classmethod
    def open(cls, root):
        node = shutil.which('node')
        query = root / 'tools/ssjj_navmesh/query.mjs'
        mesh = root / '.deps/ssjj-navmesh' / f'{MOJIN_MAP_ID}.navmesh'
        geometry = root / MOJIN_GEOMETRY_PATH
        if not node or not query.is_file() or not mesh.is_file() or not (geometry / 'geometry.json').is_file():
            return None
        for path, expected in ((mesh, MESH_HASH), (geometry / 'geometry.json', GEOMETRY_HASH)):
            with path.open('rb') as source:
                if file_digest(source, 'sha256').hexdigest() != expected:
                    return None
        return cls(_NavmeshWorker(node, query, mesh), geometry)

    def warm(self, position, checkpoint):
        # A no-op shortcut loads the map collision data into the worker cache.
        self.worker.request({'shortcut': (position, position), 'geometryFolder': self.geometry},
                            checkpoint, timeout=2.0)

    def choose(self, position, yaw, warnings, checkpoint):
        for candidate in escape_candidates(position, yaw, warnings):
            try:
                reply = self.worker.request({'start': position, 'exits': (candidate.end,),
                                             'groundedStart': True, 'geometryFolder': self.geometry},
                                            checkpoint, timeout=0.15)
            except LocalPlanTimeout:
                return None
            except (NoCompleteRoute, OffMeshStart):
                continue
            if reply.get('target') != list(candidate.end):
                continue
            points = reply.get('points')
            if not straight_route(points, position, candidate.end):
                continue
            try:
                if self._checked_prefix(points, checkpoint):
                    return candidate
            except LocalPlanTimeout:
                return None
        return None

    def _checked_prefix(self, points, checkpoint):
        remaining = CHECKED_LOOKAHEAD
        for first, last in zip(points, points[1:]):
            length = math.dist(first[:2], last[:2])
            if length == 0:
                continue
            for offset in range(0, math.ceil(min(length, remaining)), 120):
                end = min(length, remaining, offset + 120)
                segment = tuple(tuple(a + (b - a) * distance / length for a, b in zip(first, last))
                                for distance in (offset, end))
                result = self.worker.request({'shortcut': segment, 'geometryFolder': self.geometry},
                                             checkpoint, timeout=0.15)
                if result.get('clear') is not True:
                    return False
            remaining -= length
            if remaining <= 0:
                break
        return True

    def close(self):
        self.worker.close()
