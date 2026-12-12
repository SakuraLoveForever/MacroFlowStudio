"""Local handpicked network presets, isolated by map and slot."""
import json
from pathlib import Path

from macroflow.core import storage
from macroflow.core.action_parameters import ROUTE_SLOT_1, ROUTE_SLOT_2, ROUTE_SLOT_LABELS, ROUTE_SLOTS

from .ssjj_handpicked_network import normalize_network_nodes
from .ssjj_red_door import normalize_red_doors


_SLOT_DIR = Path('scripts/python/ssjj_navigation_slots')


def _slot_path(map_id, slot):
    if type(map_id) is not int or map_id < 1:
        raise ValueError('请选择有效的导航地图编号。')
    if type(slot) is not int or slot not in ROUTE_SLOTS:
        raise ValueError('请选择路线1或路线2。')
    return storage.BASE_DIR / _SLOT_DIR / f'{map_id}-{slot}-network.json'


def load_route_slot(map_id, slot, *, with_edges=False, with_red_doors=False):
    try:
        with _slot_path(map_id, slot).open(encoding='utf-8') as source:
            data = json.load(source)
            points = normalize_network_nodes(data['nodes'] if isinstance(data, dict) else data)
            edges = data.get('edges') if isinstance(data, dict) else None
            red_doors = (
                list(normalize_red_doors(data.get('red_doors', ()), nodes=points))
                if isinstance(data, dict) and data.get('red_doors') else []
            )
            if with_red_doors:
                return points, edges, red_doors
            return (points, edges) if with_edges else points
    except FileNotFoundError:
        if with_red_doors:
            return (), None, []
        return ((), None) if with_edges else ()


def save_route_slot(map_id, slot, points, edges=None, *, red_doors=None):
    path = _slot_path(map_id, slot)
    points = normalize_network_nodes(points)
    payload = {'nodes': points, 'edges': edges}
    if red_doors is not None:
        normalized = list(normalize_red_doors(red_doors, nodes=points))
        if normalized:
            payload['red_doors'] = normalized
    elif path.is_file():
        try:
            existing = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(existing, dict) and existing.get('red_doors'):
                payload['red_doors'] = list(normalize_red_doors(existing['red_doors'], nodes=points))
        except (OSError, ValueError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._write_json(path, payload)
