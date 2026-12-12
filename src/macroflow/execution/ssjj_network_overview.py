"""Sample NavMesh landmarks and show only verified straight links between them."""
from heapq import heapify, heappop, heappush
from itertools import pairwise
from math import ceil, dist

from .ssjj_handpicked_network import MAX_NETWORK_NODES, checked_walking_link
from .ssjj_navigation_planner import navigation_query


def path_inside_map(path, visible):
    """Check the projected polyline against the actual minimap face, not its bounds."""
    if not path or not visible(*path[0]):
        return False
    for a, b in pairwise(path):
        steps = max(1, ceil(dist(a, b) * 2))
        if any(not visible(*(x + (y - x) * i / steps for x, y in zip(a, b))) for i in range(1, steps + 1)):
            return False
    return True


def _regions(adjacency, anchors):
    owner = {node: node for node in anchors}
    costs = dict.fromkeys(anchors, 0.0)
    queue = [(0.0, node) for node in anchors]
    heapify(queue)
    while queue:
        cost, node = heappop(queue)
        if cost != costs[node]:
            continue
        for other, length in adjacency[node]:
            if (steps := cost + length) < costs.get(other, float('inf')):
                costs[other], owner[other] = steps, owner[node]
                heappush(queue, (steps, other))
    return costs, owner


def _sample_landmarks(data, chart, visible, checkpoint):
    nodes = [tuple(point) for point in data['nodes']]
    pixels = [chart.project(point) for point in nodes]
    adjacency = [[] for _ in nodes]
    edge_set = {tuple(edge) for edge in data['links']}
    visible_edges = []
    for a, b in sorted(edge_set):
        checkpoint()
        # The overview only depicts links checked in both graph directions.
        if a >= b or (b, a) not in edge_set or not path_inside_map((pixels[a], pixels[b]), visible):
            continue
        length = dist(pixels[a], pixels[b])
        adjacency[a].append((b, length))
        adjacency[b].append((a, length))
        visible_edges.append((a, b))

    components, visited = [], set()
    for first, links in enumerate(adjacency):
        if not links or first in visited:
            continue
        checkpoint()
        component, pending = {first}, [first]
        while pending:
            for neighbor, _ in adjacency[pending.pop()]:
                if neighbor not in component:
                    component.add(neighbor)
                    pending.append(neighbor)
        visited.update(component)
        if len(component) >= 4:
            components.append(component)

    landmarks, paths, placed = [], [], []
    spacing = max(chart.size) / 15
    separation = spacing * .65  # Keep different floors from piling up visually.
    for component in sorted(components, key=lambda group: (-len(group), min(group))):
        checkpoint()
        remaining = MAX_NETWORK_NODES - 1 - len(landmarks)
        if remaining < 2:
            break
        candidates = {node for node in component if all(dist(pixels[node], pixel) >= separation for pixel in placed)}
        if len(candidates) < 2:
            continue
        center = tuple(sum(pixels[node][axis] for node in component) / len(component) for axis in (0, 1))
        anchors = []
        anchor = min(candidates, key=lambda node: (dist(pixels[node], center), node))
        while True:
            checkpoint()
            anchors.append(anchor)
            candidates = {node for node in candidates if dist(pixels[node], pixels[anchor]) >= separation}
            costs, owner = _regions(adjacency, anchors)
            anchor = max(candidates, key=lambda node: (costs[node], -node), default=None)
            if len(anchors) == remaining or anchor is None or costs[anchor] < spacing:
                break
        if len(anchors) < 2:
            continue
        placed.extend(pixels[node] for node in anchors)
        adjacent = {tuple(sorted((owner[a], owner[b]))) for a, b in visible_edges
                    if a in component and owner[a] != owner[b]}
        landmarks.extend(nodes[node] for node in anchors)
        paths.extend((nodes[a], nodes[b]) for a, b in sorted(adjacent)
                     if path_inside_map((pixels[a], pixels[b]), visible))
    if not landmarks:  # A very small but valid mesh still has a visible representative.
        landmarks = [node for node, pixel in zip(nodes, pixels) if visible(*pixel)][:1]
    return tuple(landmarks), tuple(paths)


def build_mesh_overview(map_id, chart, visible, checkpoint):
    """Sample editable XYZ landmarks; default execution still uses the full NavMesh."""
    with navigation_query(map_id, checkpoint) as query:
        landmarks, candidates = _sample_landmarks(query({'walkingNetwork': True}), chart, visible, checkpoint)
        links = []
        for a, b in candidates:
            checkpoint()
            if checked_walking_link(query, map_id, a, b, preview=True):
                links.append((a, b))
    return landmarks, tuple(links)
