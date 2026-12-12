"""Store the latest local player's map replay as one bounded JSON document."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

from macroflow.core import storage

from .ssjj_rift_map_trace import _REPLAY_LIMIT


LAST_BATTLE_REPLAY_PATH = storage.BASE_DIR / 'logs' / 'last_battle_replay.json'
_MAX_BYTES = 1024**2
_MAX_SLIDER_VALUE = 2**31 - 1
_BATTLE_ID = re.compile(r'[0-9a-f]{32}')
_REPLAY_FIELDS = ('map_id', 'battle_id', 'replay')


def replay_fields(snapshot):
    return {key: snapshot.get(key) for key in _REPLAY_FIELDS}


def mojin_replay_path(battle_path: Path) -> Path:
    return battle_path.with_name('last_mojin_replay.json')


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('回放文件含有重复字段')
    return fields


def _coordinate(value):
    return type(value) in (int, float) and -1e8 < value < 1e8


def _checked_replay(record):
    if (not isinstance(record, dict) or record.keys() != {'version', *_REPLAY_FIELDS}
            or type(record['version']) is not int or record['version'] != 1):
        raise ValueError('回放文件格式无效')
    map_id, battle_id, samples = (record[key] for key in _REPLAY_FIELDS)
    if (type(map_id) is not int or not 0 < map_id < 2**32
            or not isinstance(battle_id, str) or not _BATTLE_ID.fullmatch(battle_id)
            or not isinstance(samples, (list, tuple)) or not 1 <= len(samples) <= _REPLAY_LIMIT):
        raise ValueError('回放地图、场次或采样数量无效')

    timeline = []
    previous_elapsed = 0
    for sample in samples:
        if not isinstance(sample, (list, tuple)) or len(sample) != 4:
            raise ValueError('回放采样格式无效')
        elapsed, position, yaw, gap = sample
        if (type(elapsed) not in (int, float) or not previous_elapsed <= elapsed <= _MAX_SLIDER_VALUE / 1000
                or (not timeline and elapsed != 0) or math.ceil(elapsed * 1000) > _MAX_SLIDER_VALUE
                or not isinstance(position, (list, tuple)) or len(position) != 3
                or not all(map(_coordinate, (*position, yaw))) or type(gap) is not bool):
            raise ValueError('回放采样值无效')
        timeline.append((elapsed, tuple(position), yaw, gap))
        previous_elapsed = elapsed
    return dict(map_id=map_id, battle_id=battle_id, replay=tuple(timeline))


def load_battle_replay(path: Path) -> dict:
    """Read playback fields only. Missing or invalid files have no replay."""
    try:
        with path.open('rb') as source:
            raw = source.read(_MAX_BYTES + 1)
        if len(raw) <= _MAX_BYTES:
            return _checked_replay(json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_fields))
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def save_battle_replay(path: Path, snapshot: dict) -> None:
    replay = _checked_replay(dict(version=1, **replay_fields(snapshot)))
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._write_json(path, dict(version=1, **replay))


def summarize_replay(record: dict, *, min_stop: float, radius: float) -> dict:
    """Measure the validated samples without interpolating positions or crossing gaps."""
    timeline = record['replay']
    gaps, stops = [], []
    path_length = 0.0
    start = 0

    def interval(first, last):
        return dict(start_seconds=first, end_seconds=last, duration_seconds=last - first)

    def finish_stop(end):
        first, position, _, _ = timeline[start]
        last = timeline[end][0]
        if last - first >= min_stop:
            stops.append({**interval(first, last), 'sample_count': end - start + 1,
                          'position': position})

    for index in range(1, len(timeline)):
        elapsed, position, _, gap = timeline[index]
        previous_elapsed, previous_position, _, _ = timeline[index - 1]
        if gap:
            gaps.append(interval(previous_elapsed, elapsed))
        else:
            path_length += math.dist(previous_position, position)
        if gap or math.dist(timeline[start][1], position) > radius:
            finish_stop(index - 1)
            start = index
    finish_stop(len(timeline) - 1)

    return dict(map_id=record['map_id'], sample_count=len(timeline), duration_seconds=timeline[-1][0],
                path_length_3d=path_length, gaps=gaps, stops=stops)
