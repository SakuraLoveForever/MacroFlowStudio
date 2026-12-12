"""Read-only continuous point recording for one verified challenge room."""

from dataclasses import dataclass
import math

from .ssjj_battle_map import _read_battle, _valid_pose, battle_route_identity
from .ssjj_challenge_progress import ChallengeProgress


@dataclass(frozen=True)
class RecordedMarker:
    kind: str
    source: str


@dataclass(frozen=True)
class RecordedPoint:
    position: tuple[float, float, float]
    client_time: int
    on_ground: bool
    wave: int | None
    markers: tuple[RecordedMarker, ...]


def simplify_recording(points, min_distance=50):
    """Remove nearby flat samples, retaining turns, height changes and markers."""
    if not math.isfinite(min_distance) or min_distance <= 0:
        raise ValueError('录制点最小距离须为正数')
    if len(points) < 3:
        return tuple(points)
    kept = [points[0]]
    for index, current in enumerate(points[1:-1], 1):
        before, after = points[index - 1], points[index + 1]
        incoming = tuple(b - a for a, b in zip(before.position[:2], current.position[:2]))
        outgoing = tuple(b - a for a, b in zip(current.position[:2], after.position[:2]))
        length = math.hypot(*incoming) * math.hypot(*outgoing)
        corner = length > 0 and sum(a * b for a, b in zip(incoming, outgoing)) < length * .95
        transition = (before.position[2] != current.position[2] or current.position[2] != after.position[2]
                      or before.on_ground != current.on_ground or current.on_ground != after.on_ground)
        if (current.markers or transition or corner
                or math.dist(current.position, kept[-1].position) >= min_distance):
            kept.append(current)
    kept.append(points[-1])
    return tuple(kept)


class ChallengeRecorder:
    """The host owns the reader and calls sample roughly every 100 ms.

    Recorded event positions are the player's pose when a message is observed.
    They do not identify a door entity or its location. No game input is sent.
    """

    interval_ms = 100

    def __init__(self, reader, pve, map_id, *, min_distance=50):
        if not math.isfinite(min_distance) or min_distance <= 0:
            raise ValueError('录制点最小距离须为正数')
        self.reader, self.pve, self.map_id = reader, pve, map_id
        self.min_distance = min_distance
        self.active = False
        self.wave = None
        self.door_state = 'unknown'
        self._points = []
        self._latest = self._room = self._process = self._progress = None

    @property
    def points(self):
        return tuple(self._points)

    def start(self):
        if self.active:
            raise RuntimeError('录制已经开始')
        room, _pose = _read_battle(self.reader, self.pve)
        if room is None or room[0] != self.map_id:
            raise RuntimeError('当前对局与录制地图不一致')
        process = battle_route_identity(self.reader.pid, room)
        if process is None:
            raise RuntimeError('录制对局进程身份尚未确认')
        self._room, self._process = room, process
        self._progress = ChallengeProgress(self.reader, self.map_id, room)
        self._points.clear()
        self._latest = None
        self.wave, self.door_state = None, 'unknown'
        self.active = True
        return self.sample()

    def _check_room(self):
        room, _pose = _read_battle(self.reader, self.pve)
        if room != self._room or battle_route_identity(self.reader.pid, room) != self._process:
            raise RuntimeError('录制对局或进程已变化，已停止录制')

    def sample(self, mark=None):
        if not self.active:
            raise RuntimeError('请先开始录制')
        try:
            self._check_room()
            state = self.reader.snapshot_stable()
            if state.map_id != self.map_id:
                raise RuntimeError('录制地图已变化，已停止录制')
            if not _valid_pose(state) or type(state.client_time) is not int or state.client_time < 0:
                raise RuntimeError('人物状态无效或已死亡，已停止录制')
            if self._latest is not None and state.client_time < self._latest.client_time:
                raise RuntimeError('游戏时钟已回退，已停止录制')
            observation = self._progress.sample(self._room)
            self._check_room()
            self.wave = observation.wave
            markers = []
            if observation.event is not None:
                markers.append(RecordedMarker(observation.event, 'PveMessageData'))
                door = {'door_inactive': 'inactive', 'door_active': 'active', 'door_break': 'broken'}
                if observation.event in door:
                    self.door_state = door[observation.event]
            if mark:
                markers.append(RecordedMarker(str(mark), 'manual'))
            recorded = RecordedPoint(tuple(state.position), state.client_time, state.on_ground,
                                     self.wave, tuple(markers))
            fresh = self._latest is None or state.client_time > self._latest.client_time
            if not fresh and not markers:
                return None
            self._latest = recorded
            if self._points and state.client_time == self._points[-1].client_time:
                previous = self._points[-1]
                recorded = RecordedPoint(recorded.position, recorded.client_time, recorded.on_ground,
                                         recorded.wave, (*previous.markers, *recorded.markers))
                self._points[-1] = self._latest = recorded
            elif (not self._points or markers
                  or recorded.on_ground != self._points[-1].on_ground
                  or recorded.position[2] != self._points[-1].position[2]
                  or state.client_time - self._points[-1].client_time >= self.interval_ms):
                self._points.append(recorded)
            else:
                return None
            return recorded
        except Exception:
            self.active = False
            raise

    def stop(self):
        self.active = False
        if self._latest is not None and (not self._points or self._points[-1] != self._latest):
            self._points.append(self._latest)
        return simplify_recording(self._points, self.min_distance)
