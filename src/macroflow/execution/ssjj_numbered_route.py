"""Numbered minimap annotations; the navigation mesh still computes the actual path."""
from dataclasses import dataclass
import json
from pathlib import Path

from macroflow.core import storage

from .ssjj_navigation_slots import ROUTE_SLOT_1, _slot_path, load_route_slot


_ROUTE_DIRECTORY = Path('scripts/python/ssjj_numbered_routes')
_MAX_POINTS = 128


def _point(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(type(axis) in (int, float) and abs(axis) < 1e8 for axis in value)):
        raise ValueError('路线点需要三个有效的地图坐标。')
    return tuple(round(axis, 2) for axis in value)


@dataclass(frozen=True)
class NumberedRoute:
    map_id: int
    points: dict
    required: frozenset
    targets: dict

    def point(self, number):
        if type(number) is not int or number not in self.points:
            raise ValueError(f'路线中没有编号 #{number}。')
        return self.points[number]

    def leg(self, start, end, extra=()):
        target = self.point(end)
        if start is None:
            start = 0
        if end < start:
            raise ValueError(f'编号路线按顺序前进：#{end} 位于 #{start} 之前。')
        if not isinstance(extra, (list, tuple)):
            raise ValueError('必经点须为编号列表。')
        for number in extra:
            self.point(number)
            if not start < number < end:
                raise ValueError(f'必经点 #{number} 须位于起点之后、目标 #{end} 之前。')
        ids = sorted(number for number in self.required.union(extra) if start < number < end)
        return target, [self.point(number) for number in ids], [*ids, end]

    def target(self, name):
        if name not in self.targets:
            raise ValueError(f'路线中没有名为「{name}」的射击目标。')
        return self.targets[name]


def load_numbered_route(name, *, map_id=None):
    if (type(name) is not str or not name or Path(name).name != name
            or Path(name).suffix.casefold() != '.json'):
        raise ValueError('路线文件须是 scripts/python/ssjj_numbered_routes 里的 JSON 文件名。')
    root = (storage.BASE_DIR / _ROUTE_DIRECTORY).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError('路线文件须位于 scripts/python/ssjj_numbered_routes 内。')
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ValueError(f'读取编号路线失败：{name}。') from error
    return numbered_route_from_data(data, map_id=map_id)


def numbered_route_from_data(data, *, map_id=None, ordered_numbers=True, max_points=_MAX_POINTS):
    if (not isinstance(data, dict) or type(data.get('map_id')) is not int or data['map_id'] < 1
            or map_id is not None and data['map_id'] != map_id):
        raise ValueError('编号路线和脚本地图不一致。')
    raw, raw_targets = data.get('points'), data.get('targets', {})
    if (not isinstance(raw, list) or not raw or not isinstance(raw_targets, dict)
            or max_points is not None and len(raw) > max_points):
        raise ValueError('编号路线缺少有效的路点或射击目标。')
    points, required = {}, set()
    last = 0
    for row in raw:
        if (not isinstance(row, dict) or type(row.get('number')) is not int or row['number'] <= 0
                or row['number'] in points or ordered_numbers and row['number'] <= last
                or type(row.get('required', False)) is not bool):
            raise ValueError('路线点编号必须是有效且不重复的正整数；必经标记须为布尔值。')
        last = row['number']
        points[last] = _point(row.get('position'))
        if row.get('required'):
            required.add(last)
    return NumberedRoute(data['map_id'], points, frozenset(required),
                         {name: _point(value) for name, value in raw_targets.items()})


def numbered_route_slot(map_id, slot):
    """Use the same points already saved by the existing minimap route editor."""
    points, _ = route_slot_points(map_id, slot)
    if not points:
        raise ValueError('路线槽没有编号点，请先在小地图选点并保存路线。')
    return NumberedRoute(map_id, dict(enumerate(points, 1)), frozenset(), {})


def route_slot_points(map_id, slot):
    """Return authoring ordinals in the editor's order, with optional source IDs."""
    points = load_route_slot(map_id, slot)
    if points or slot != ROUTE_SLOT_1:
        return points, ()
    path = _slot_path(map_id, slot)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return (), ()
        if not isinstance(data, dict) or data.get('edges') is not None:
            return (), ()
    from .ssjj_navigation_planner import load_navigation_graph

    graph = load_navigation_graph(map_id)
    if graph is None:
        raise ValueError('当前地图没有可用的默认路网。')
    nodes, _ = graph
    return tuple(_point(point) for point in nodes.values()), tuple(nodes)
