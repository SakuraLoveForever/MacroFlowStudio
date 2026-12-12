"""Build sparse directed walking links between user-picked map nodes."""
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import islice, pairwise
from math import dist, hypot

from .ssjj_navigation import Route, nearest_waypoint_indices, rounded_point
from .ssjj_navigation_planner import _checked_leg, navigation_query
from .ssjj_rift_navigation import NoCompleteRoute, OffMeshStart


MAX_NETWORK_NODES = 256
_NEIGHBOR_COUNT = 6
# Loose enough for mesh snapping, but not for two separate floors or corridors.
_XY_TOLERANCE = 16
_Z_TOLERANCE = 12


@dataclass(frozen=True, slots=True)
class WalkingLink:
    source: int
    target: int
    points: tuple[tuple[float, float, float], ...]
    length: float


def normalize_network_nodes(points):
    if not isinstance(points, (list, tuple)):
        raise ValueError('寻路网节点需要坐标列表。')
    nodes = {}
    for point in points:
        if (not isinstance(point, (tuple, list)) or len(point) != 3
                or not all(type(axis) in (int, float) and -1e8 < axis < 1e8 for axis in point)):
            raise ValueError('寻路网节点需要三个有限坐标。')
        nodes[rounded_point(point)] = None
        if len(nodes) > MAX_NETWORK_NODES:
            raise ValueError(f'寻路网最多可选 {MAX_NETWORK_NODES} 个节点。')
    return tuple(nodes)


def _near_path(point, path):
    for a, b in pairwise(path):
        delta = tuple(y - x for x, y in zip(a, b))
        length_sq = sum(axis * axis for axis in delta)
        if not length_sq:
            continue
        offset = tuple(x - y for x, y in zip(point, a))
        along = max(0, min(1, sum(x * y for x, y in zip(offset, delta)) / length_sq))
        dx, dy, dz = (x - along * y for x, y in zip(offset, delta))
        if hypot(dx, dy) <= _XY_TOLERANCE and abs(dz) <= _Z_TOLERANCE:
            return True
    return False


def _same_walk(a, b):
    # A short alternative along another corridor is still useful. Only remove
    # a link if its sampled geometry is represented by the two retained links.
    def covers(path, other):
        for start, end in pairwise(path):
            steps = max(1, int(dist(start, end) / 12) + 1)
            for step in range(steps):
                point = tuple(a + (b - a) * step / steps for a, b in zip(start, end))
                if not _near_path(point, other):
                    return False
        return _near_path(path[-1], other)

    return covers(a, b) and covers(b, a)


def checked_walking_link(query, map_id, start, end, *, preview=False):
    """Check the node-to-node segment; a detour is not a link."""
    points = query({'walkingLink': (start, end), 'linkPreview': preview})['points']
    return () if points is None else tuple(Route(map_id, points).points)


def build_handpicked_network(map_id, points, checkpoint):
    """Return sorted XYZ nodes and straight links with independently verified directions.

    A missing direction or isolated node is retained as such. Validation and
    worker errors other than a definite missing path propagate to the caller.
    """
    nodes = tuple(sorted(normalize_network_nodes(points)))
    if len(nodes) < 2:
        return nodes, ()
    pairs = set()
    for a, start in enumerate(nodes):
        neighbors = sorted((dist(start, end), b) for b, end in enumerate(nodes) if b != a)
        pairs.update(tuple(sorted((a, b))) for _, b in neighbors[:_NEIGHBOR_COUNT])

    candidates = []
    with navigation_query(map_id, checkpoint) as query:
        for a, b in sorted(pairs):
            for source, target in ((a, b), (b, a)):
                checkpoint()
                if path := checked_walking_link(query, map_id, nodes[source], nodes[target]):
                    length = sum(dist(x, y) for x, y in pairwise(path))
                    candidates.append(WalkingLink(source, target, path, length))

    outgoing = [dict() for _ in nodes]
    for link in sorted(candidates, key=lambda edge: (edge.length, edge.source, edge.target)):
        checkpoint()
        for middle, first in outgoing[link.source].items():
            second = outgoing[middle].get(link.target)
            if (second is not None and first.length + second.length <= link.length + _XY_TOLERANCE
                    and _near_path(nodes[middle], link.points)
                    and _same_walk(link.points, (*first.points, *second.points))):
                break
        else:
            outgoing[link.source][link.target] = link
    return nodes, tuple(link for neighbors in outgoing for link in neighbors.values())


def plan_handpicked_route(network, map_id, start, end, query, *, blocked_walks=()):
    """Join the checked node network, traverse it, and walk from it to the goal."""
    if start == end:
        return [start]
    nodes, links = network
    if not links:
        raise NoCompleteRoute('所选寻路网没有可走连线。')
    if blocked_walks:
        # A confirmed obstruction invalidates a saved corridor; don't skip the network.
        raise NoCompleteRoute('寻路网路段受阻，无法继续使用已校验的连线。')
    outgoing = [[] for _ in nodes]
    for link in links:
        outgoing[link.source].append(link)
    connected = {index for link in links for index in (link.source, link.target)}

    def connector(position, *, entering):
        near = (i for i in nearest_waypoint_indices(nodes, position) if i in connected)
        for i in islice(near, _NEIGHBOR_COUNT):
            a, b = (position, nodes[i]) if entering else (nodes[i], position)
            try:
                return i, _checked_leg(query, map_id, a, b)
            except (NoCompleteRoute, OffMeshStart):
                continue
        raise NoCompleteRoute('当前位置或目标无法接入所选寻路网。')

    entry, prefix = connector(start, entering=True)
    exit_node, tail = connector(end, entering=False)
    costs, previous = {entry: 0.0}, {}
    queue = [(0.0, entry)]
    while queue:
        cost, node = heappop(queue)
        if cost != costs[node]:
            continue
        if node == exit_node:
            break
        for link in outgoing[node]:
            total = cost + link.length
            if total < costs.get(link.target, float('inf')):
                costs[link.target], previous[link.target] = total, link
                heappush(queue, (total, link.target))
    else:
        # Don't replace a disconnected/one-way network with a long mesh connector.
        raise NoCompleteRoute('当前位置和目标之间没有可接入的寻路网路线。')

    chain = []
    while node != entry:
        link = previous[node]
        chain.append(link.points)
        node = link.source
    points = []
    for leg in (prefix, *reversed(chain), tail):
        for point in leg:
            if not points or points[-1] != point:
                points.append(point)
    return points
