"""Presentation-only history of already validated Rift navigation observations."""

from collections import deque
from itertools import groupby
import math
import time
from uuid import uuid4


_TRACE_LIMIT = 2048
_TRACE_INTERVAL = .2
_TRACE_DISTANCE = 5
_REPLAY_LIMIT = 2048
_GAP_SECONDS = 2
_JUMP_DISTANCE = 1000


class RiftMapTrace:
    """The plugin's navigation lock serializes this history and its snapshots."""

    def __init__(self, map_id):
        self._fields = dict(map_id=map_id, battle_id=uuid4().hex, active=True,
                            position=None, yaw=None, sampled_at=None, stale=False,
                            plan=(), crossing=(), exit=None, waypoint=None, replans=0,
                            blocked=None, reason='', phase='等待本局撤离条件', result=None)
        self._frame = None
        self._trail = deque(maxlen=_TRACE_LIMIT)
        self._last_trail_at = 0.0
        self._replay = []
        self._replay_started_at = None
        self._replay_latest = None
        self._replay_interval = _TRACE_INTERVAL

    def update(self, *, sample=None, gap=False, **fields):
        self._fields.update(fields)
        if gap:
            self._fields['stale'] = True
        if not self._fields['active'] or sample is None or sample.map_id != self._fields['map_id'] or sample.dead:
            return
        frame = sample.client_time
        if type(frame) is not int or (self._frame is not None and frame <= self._frame):
            return
        position = sample.position
        if (not isinstance(position, (tuple, list)) or len(position) != 3
                or not all(type(v) in (int, float) and math.isfinite(v) for v in (*position, sample.yaw))):
            return
        position = tuple(position)

        now = time.monotonic()
        previous = self._fields['position']
        last_sampled = self._fields['sampled_at']
        discontinuity = self._fields['stale'] or (previous is not None and (
            now - last_sampled > _GAP_SECONDS or frame - self._frame > _GAP_SECONDS * 1000
            or math.dist(position, previous) > _JUMP_DISTANCE))
        if discontinuity and self._trail:
            self._trail.append(None)
        if (not self._trail or discontinuity or (now - self._last_trail_at >= _TRACE_INTERVAL
                                                 and math.dist(self._trail[-1], position) >= _TRACE_DISTANCE)):
            self._trail.append(position)
            self._last_trail_at = now
        self._frame = frame
        self._fields.update(position=position, yaw=sample.yaw, sampled_at=now, stale=False)
        self._record_replay(now, position, sample.yaw, discontinuity)

    def _record_replay(self, now, position, yaw, discontinuity):
        if self._replay_started_at is None:
            self._replay_started_at = now
        elapsed = now - self._replay_started_at
        gap = bool(discontinuity and self._replay_latest is not None)
        sample = (elapsed, position, yaw, gap)
        if gap and self._replay_latest != self._replay[-1]:
            self._append_replay(self._replay_latest)
        if not self._replay or gap or elapsed - self._replay[-1][0] >= self._replay_interval:
            self._append_replay(sample)
        self._replay_latest = sample

    def _append_replay(self, sample):
        # Leave one slot for the latest pose, which may be newer than the sampled timeline.
        if len(self._replay) >= _REPLAY_LIMIT - 1:
            previous = self._replay
            self._replay = [previous[0]]
            # Keep the start and the newer sample in every pair. Carry a break forward
            # when its marked point is discarded so replay still cannot cross the gap.
            for index in range(2, len(previous), 2):
                elapsed, position, yaw, gap = previous[index]
                self._replay.append((elapsed, position, yaw, gap or previous[index - 1][3]))
            if len(previous) % 2 == 0:
                self._replay.append(previous[-1])
            self._replay_interval = max(_TRACE_INTERVAL, 2 * sample[0] / (_REPLAY_LIMIT - 1))
        self._replay.append(sample)

    @property
    def position(self):
        return self._fields['position']

    def snapshot(self):
        fields = self._fields.copy()
        fields['trail'] = tuple(tuple(segment) for is_gap, segment in groupby(self._trail, lambda p: p is None)
                                if not is_gap)
        # Each sample contains elapsed seconds, XYZ, yaw and whether a gap precedes it.
        fields['replay'] = tuple(self._replay)
        if self._replay_latest is not None and self._replay_latest != self._replay[-1]:
            fields['replay'] += (self._replay_latest,)
        return fields
