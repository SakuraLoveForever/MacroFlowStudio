"""Plan automatic routes on map-bound ZeusTool graphs or a NavMesh."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path
from shutil import which
from typing import NamedTuple

from macroflow.core import storage

from .motion_geometry import navigation_arrived
from .ssjj_navigation import Route, nearest_waypoint_indices, require_navigation_algorithm
from .ssjj_navigation_resources import RESOURCE_INDEX, geometry_relative_path, map_resource_spec, navigation_resources
from .ssjj_rift_navigation import NoCompleteRoute, OffMeshStart, _NavmeshWorker
from .zeustool_routes import (
    _NoGraphWalk, _expand_graph_route, _read_graph, _script_lines, _source_text, _validate_graph,
)


RECORDED_NODE_HEIGHT_TOLERANCE = 40
_USE_SOURCE_GRAPH = ContextVar('ssjj_use_source_graph', default=True)
_HANDPICKED_ROUTE = ContextVar('ssjj_handpicked_route', default=None)


@contextmanager
def navigation_source_graph(enabled, *, handpicked=None):
    """Choose the graph policy for this action, including any replanning."""
    token = _USE_SOURCE_GRAPH.set(enabled)
    route_token = _HANDPICKED_ROUTE.set(handpicked)
    try:
        yield
    finally:
        _HANDPICKED_ROUTE.reset(route_token)
        _USE_SOURCE_GRAPH.reset(token)


class RecordedGraphSections(NamedTuple):
    """A graph assembled from recorded walk sections with limited coverage."""

    nodes: dict[int, tuple[float, float, float]]
    edges: list[dict]


def geometry_path(map_id, *, root=None):
    return geometry_relative_path(map_id, root=root)


def _map_version(map_id, root):
    return map_resource_spec(map_id, root=root)['map_version']


def _resource_hashes(root, map_id):
    spec = map_resource_spec(map_id, root=root)
    mesh = Path(spec.get('mesh_file', f'.deps/ssjj-navmesh/{map_id}.navmesh'))
    if mesh.is_absolute() or '..' in mesh.parts or mesh.parts[:2] != ('.deps', 'ssjj-navmesh'):
        raise ValueError(f'地图 {map_id} 的导航网格路径无效。')
    paths = (root / mesh,
             root / geometry_path(map_id, root=root) / 'geometry.json')
    try:
        hashes = []
        for path in paths:
            with path.open('rb') as source:
                hashes.append(file_digest(source, 'sha256').hexdigest())
        return hashes
    except OSError as exc:
        raise ValueError(f'Dijkstra 地图 {map_id} 的导航校验资源不可用。') from exc


def prepare_navigation_graph(source: Path, *, map_id: int, map_version: str, root=None):
    """Bind a literal source graph explicitly, without executing its Lua code."""
    root = storage.BASE_DIR if root is None else Path(root)
    if map_version != _map_version(map_id, root):
        raise ValueError('源路线图绑定的地图版本与当前地图不匹配。')
    lines, calls = _script_lines(_source_text(source))
    nodes, edges, counts, declared = _read_graph(lines, calls['mi_loadGraphStr'])
    if declared not in (None, map_id):
        raise ValueError('源路线图声明的地图与指定绑定地图不匹配。')
    if any(edge['dir'] not in (0, 1) for edge in edges):
        raise ValueError('源路线图包含不支持的边方向。')
    graph = {'version': 2, 'upAxis': 'z', 'map': map_id, 'zones': [],
             'nodes': [dict(id=node, **dict(zip('xyz', point))) for node, point in nodes.items()],
             'edges': edges}
    data = {'map_id': map_id, 'map_version': map_version, 'resource_hashes': _resource_hashes(root, map_id),
            'source': str(source.resolve()), 'source_sha256': sha256(source.read_bytes()).hexdigest(),
            'graph': graph}
    index_path = root / RESOURCE_INDEX
    index_text = index_path.read_text(encoding='utf-8') if index_path.is_file() else None
    identity = sha256(json.dumps([data['source_sha256'], data['resource_hashes']]).encode()).hexdigest()
    output = (root / '.deps/ssjj-navgraphs/maps' / str(map_id) / map_version / identity / f'{map_id}.json'
              if index_text is not None else root / '.deps/ssjj-navgraphs' / f'{map_id}.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    storage._write_json(output, data)
    if index_text is not None:
        if index_path.read_text(encoding='utf-8') != index_text:
            raise ValueError('导航资源索引已更新，请重新导入源路线图。')
        index = json.loads(index_text)
        spec = index['maps'][str(map_id)]
        spec['graph_file'] = output.relative_to(root).as_posix()
        spec.pop('graph_error', None)
        storage._write_json(index_path, index)
    return {'path': str(output), 'map_id': map_id, 'map_version': map_version, **counts}


def load_navigation_graph(map_id, *, root=None):
    root = storage.BASE_DIR if root is None else Path(root)
    spec = map_resource_spec(map_id, root=root)
    if spec.get('graph_error'):
        raise ValueError(f'Dijkstra 地图 {map_id} 的源路线图不可用：{spec["graph_error"]}')
    graph_file = spec.get('graph_file')
    relative = Path(graph_file or f'.deps/ssjj-navgraphs/{map_id}.json')
    if relative.is_absolute() or '..' in relative.parts or relative.parts[:2] != ('.deps', 'ssjj-navgraphs'):
        raise ValueError(f'地图 {map_id} 的源路线图路径无效。')
    path = root / relative
    if not path.is_file():
        if graph_file:
            raise ValueError(f'Dijkstra 地图 {map_id} 绑定的源路线图资源缺失，请重新准备。')
        return None
    version = _map_version(map_id, root)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Dijkstra 地图 {map_id} 的源图资源缺失或损坏，请准备对应地图路线图。') from exc
    if (not isinstance(data, dict) or type(data.get('map_id')) is not int
            or data['map_id'] != map_id or data.get('map_version') != version):
        raise ValueError(f'Dijkstra 源图与地图 {map_id} 或当前地图版本不匹配。')
    if data.get('resource_hashes') != _resource_hashes(root, map_id):
        raise ValueError(f'Dijkstra 源图与地图 {map_id} 的导航校验资源版本不匹配。')
    partial = data.get('partial', False)
    if type(partial) is not bool:
        raise ValueError(f'Dijkstra 地图 {map_id} 的路线覆盖标记无效。')
    nodes, edges, _, declared = _validate_graph(data.get('graph'))
    if declared != map_id or any(edge['dir'] not in (0, 1) for edge in edges):
        raise ValueError('Dijkstra 源图的地图绑定或边方向无效。')
    if partial:
        return RecordedGraphSections(nodes, edges)
    return nodes, edges


@contextmanager
def navigation_query(map_id, checkpoint, *, root=None):
    root = storage.BASE_DIR if root is None else Path(root)
    resources = navigation_resources(map_id, root=root)
    geometry, mesh = resources['folder'], resources['mesh']
    query = root / 'tools/ssjj_navmesh/query.mjs'
    if not (node := which('node')) or not mesh.is_file() or not (geometry / 'geometry.json').is_file():
        raise RuntimeError(f'地图 {map_id} 的导航资源不可用。')
    with closing(_NavmeshWorker(node, query, mesh)) as worker:
        yield lambda options: worker.request({**options, 'geometryFolder': str(geometry)}, checkpoint,
                                              timeout=5.0)


def compact_walk_leg(points):
    """Remove portal samples along a straight grounded leg, preserving real bends."""
    compact = [points[0]]
    start = 0
    for end in range(2, len(points)):
        origin = points[start]
        vector = tuple(b - a for a, b in zip(origin, points[end]))
        length_sq = sum(axis * axis for axis in vector)
        # Keep the Route limit for verified segments and the navmesh's shape
        # to within the rounding error of its two-decimal coordinates.
        straight = 0 < length_sq <= 1000 ** 2
        previous = 0.0
        for point in points[start + 1:end] if straight else ():
            along = sum((p - a) * d for p, a, d in zip(point, origin, vector)) / length_sq
            if not previous <= along <= 1 or math.dist(
                point, tuple(a + along * d for a, d in zip(origin, vector)),
            ) > .02:
                straight = False
                break
            previous = along
        if not straight:
            start = end - 1
            compact.append(points[start])
    return [*compact, points[-1]]


def query_walk_leg(query, start, end, *, algorithm='astar', blocked_walks=()):
    options = {'start': start, 'exits': (end,), 'groundedStart': True}
    if algorithm != 'astar' or blocked_walks:
        options['algorithm'] = algorithm
    if blocked_walks:
        options['blockedWalk'] = blocked_walks
    return query(options)


def _checked_leg(query, map_id, start, end, *, algorithm='astar', blocked_walks=()):
    if start == end:
        return [start]
    reply = query_walk_leg(query, start, end, algorithm=algorithm, blocked_walks=blocked_walks)
    points = Route(map_id, reply.get('points')).points
    if (reply.get('target') != list(end) or math.dist(points[0][:2], start[:2]) > 2
            or abs(points[0][2] - start[2]) > 15 or math.dist(points[-1][:2], end[:2]) > 8
            or abs(points[-1][2] - end[2]) > 12):
        raise NoCompleteRoute('Dijkstra 路段没有完整连接指定坐标和楼层。')
    # The NavMesh validates the requested seam before returning its snapped sample.
    points[0] = start
    return points


def plan_dijkstra_rejoin(query, map_id, start, end, *, blocked_walks=()):
    """Find a collision-checked connector when a straight route rejoin hits a wall."""
    return _checked_leg(query, map_id, start, end, algorithm='dijkstra', blocked_walks=blocked_walks)


class GraphPath(list):
    """Raw route graph waypoints preceded by the live starting position."""


def _near_recorded_node(position, node):
    return (navigation_arrived(position, node, algorithm='dijkstra')
            and abs(position[2] - node[2]) <= RECORDED_NODE_HEIGHT_TOLERANCE)


def _plan_source_path(graph, start, target):
    nodes, edges = graph
    if not any(edge['act'] == 0 and nodes[edge['a']] != nodes[edge['b']] for edge in edges):
        return None
    entry = min(nodes, key=lambda node: math.dist(start, nodes[node]))
    exit_node = min(nodes, key=lambda node: math.dist(target, nodes[node]))
    partial = isinstance(graph, RecordedGraphSections)
    if partial and (entry == exit_node or not _near_recorded_node(start, nodes[entry])
                    or not _near_recorded_node(target, nodes[exit_node])):
        return None
    try:
        selected = _expand_graph_route(nodes, edges, (entry, exit_node), (), (), max_points=None)
    except _NoGraphWalk as exc:
        if partial:
            return None
        raise NoCompleteRoute(str(exc)) from exc
    points = GraphPath(nodes[node] for node in selected)
    if points[0] != start:
        points.insert(0, start)
    return points


def plan_graph_path(map_id, start, target, query, *, root=None, blocked_walks=()):
    if (handpicked := _HANDPICKED_ROUTE.get()) is not None:
        return handpicked(map_id, start, target, query, blocked_walks=blocked_walks)
    # Only the mesh can exclude a confirmed obstructed span in world coordinates.
    graph = load_navigation_graph(map_id, root=root) if not blocked_walks and _USE_SOURCE_GRAPH.get() else None
    if graph is not None and (points := _plan_source_path(graph, start, target)) is not None:
        return points
    return _checked_leg(query, map_id, start, target, algorithm='dijkstra', blocked_walks=blocked_walks)


def navigation_graph_bound():
    """An explicit graph overrides native NavMesh planning for either algorithm."""
    return _HANDPICKED_ROUTE.get() is not None


def _plan_navigation_leg(map_id, start, target, query, algorithm, root):
    if algorithm == 'dijkstra' or navigation_graph_bound():
        return plan_graph_path(map_id, start, target, query, root=root)
    return _checked_leg(query, map_id, start, target)


def plan_navigation_path(map_id, start, target, checkpoint, *, algorithm='dijkstra', root=None, query=None):
    require_navigation_algorithm(algorithm)
    if query is not None:
        return _plan_navigation_leg(map_id, start, target, query, algorithm, root)
    with navigation_query(map_id, checkpoint, root=root) as query:
        return _plan_navigation_leg(map_id, start, target, query, algorithm, root)


def preview_navigation_route(map_id, start, targets, checkpoint, *, algorithm):
    """Plan from a sampled pose, using the same leg solvers as playback."""
    require_navigation_algorithm(algorithm)
    with navigation_query(map_id, checkpoint) as query:
        # Older actions may still carry waypoints on the default source slot.
        for first in nearest_waypoint_indices(targets, start):
            points = [start]
            try:
                for target in targets[first:]:
                    checkpoint()
                    leg = _plan_navigation_leg(map_id, points[-1], target, query, algorithm, None)
                    points.extend(leg[1:])
            except (NoCompleteRoute, OffMeshStart):
                continue
            return points
    return ()
