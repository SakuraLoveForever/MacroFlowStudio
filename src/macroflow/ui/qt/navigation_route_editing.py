"""Topology-preserving edits for the navigation minimap's explicit route graphs."""
from math import dist


def _pair(edge):
    return (edge['a'], edge['b']) if isinstance(edge, dict) else tuple(edge)


def _edge_metadata(edge):
    flags = edge.get('source_point_flags', (0, 0))
    roles = (edge['source_point_roles'] if 'source_point_roles' in edge else
             tuple({5: 'finish', 6: 'gate'}.get(flag, 'walk') for flag in flags))
    return flags, roles


def _metadata(edges, index):
    for edge in edges:
        if isinstance(edge, dict) and index in _pair(edge) and 'source_point_flags' in edge:
            side = _pair(edge).index(index)
            flags, roles = _edge_metadata(edge)
            return flags[side], roles[side]
    return 0, 'walk'


def _link(edges, a, b):
    if not any(isinstance(edge, dict) for edge in edges):
        return (a, b)
    flag_a, role_a = _metadata(edges, a)
    flag_b, role_b = _metadata(edges, b)
    return dict(a=a, b=b, cost=-1, act=flag_a | flag_b, dir=1,
                source_point_flags=[flag_a, flag_b], source_point_roles=[role_a, role_b])


def _remap(edge, indexes):
    a, b = _pair(edge)
    return dict(edge, a=indexes[a], b=indexes[b]) if isinstance(edge, dict) else (indexes[a], indexes[b])


def _directions(edges):
    for edge in edges:
        a, b = _pair(edge)
        yield a, b
        if isinstance(edge, dict) and not edge['dir']:
            yield b, a


def _attachment(nodes, edges, point):
    """Find the local segment, or a route endpoint when extending beyond it."""
    nearest = None
    for edge in edges:
        a, b = _pair(edge)
        delta = tuple(v - u for u, v in zip(nodes[a], nodes[b]))
        length = sum(value * value for value in delta)
        if not length:
            continue
        t = max(0., min(1., sum((p - u) * d for p, u, d in zip(point, nodes[a], delta)) / length))
        distance = sum((p - (u + t * d)) ** 2 for p, u, d in zip(point, nodes[a], delta))
        if nearest is None or distance < nearest[0]:
            nearest = distance, a, b, t
    if nearest is None:
        return None, min(range(len(nodes)), key=lambda i: dist(nodes[i], point))
    _, a, b, t = nearest
    endpoint = a if t == 0 else b if t == 1 else None
    if endpoint is not None:
        neighbours = {v if u == endpoint else u for u, v in map(_pair, edges)
                      if endpoint in (u, v)}
        if len(neighbours) == 1:
            return None, endpoint
    return (nodes[a], nodes[b]), None


def insert_route_node(nodes, edges, point, segment=None):
    """Split local route neighbours, or extend a nearby endpoint in its allowed directions."""
    nodes, edges = tuple(nodes), tuple(edges)
    endpoint = None
    if segment is None and nodes:
        segment, endpoint = _attachment(nodes, edges, point)
    if segment is None:
        index = len(nodes)
        if endpoint is not None:
            directions = tuple(_directions(edges))
            incoming = any(b == endpoint for a, b in directions)
            outgoing = any(a == endpoint for a, b in directions)
            neighbours = {v if u == endpoint else u for u, v in map(_pair, edges)
                          if endpoint in (u, v)}
            # Saved tuple routes visit points in storage order. Insert a start extension
            # before its endpoint, not at the tail where the planner would revisit it.
            before = (outgoing and not incoming or
                      incoming and outgoing and endpoint < min(neighbours))
            index = endpoint if before else endpoint + 1
            if incoming or not outgoing:
                edges = (*edges, _link(edges, endpoint, len(nodes)))
            if outgoing:
                edges = (*edges, _link(edges, len(nodes), endpoint))
        indexes = {old: old + (old >= index) for old in range(len(nodes))}
        indexes[len(nodes)] = index
        return (*nodes[:index], point, *nodes[index:]), tuple(_remap(edge, indexes) for edge in edges)
    a, b = (nodes.index(endpoint) for endpoint in segment)
    index = min(a, b) + 1
    result = (*nodes[:index], point, *nodes[index:])
    indexes = {old: old + (old >= index) for old in range(len(nodes))}
    links = []
    for edge in edges:
        u, v = _pair(edge)
        if {u, v} != {a, b}:
            links.append(_remap(edge, indexes))
            continue
        if not isinstance(edge, dict):
            links.extend(((indexes[u], index), (index, indexes[v])))
            continue
        if 'source_point_flags' not in edge:
            # Opaque edge actions stay on one leg rather than becoming two node actions.
            first = dict(edge, a=indexes[u], b=index)
            second = dict(edge, a=index, b=indexes[v], act=0)
        else:
            flags, roles = _edge_metadata(edge)
            first = dict(edge, a=indexes[u], b=index, act=flags[0],
                         source_point_flags=[flags[0], 0], source_point_roles=[roles[0], 'walk'])
            second = dict(edge, a=index, b=indexes[v], act=flags[1],
                          source_point_flags=[0, flags[1]], source_point_roles=['walk', roles[1]])
        if edge['cost'] > 0:
            lengths = dist(nodes[u], point), dist(point, nodes[v])
            first['cost'] = edge['cost'] * lengths[0] / sum(lengths)
            second['cost'] = edge['cost'] - first['cost']
        links.extend((first, second))
    return result, tuple(links)


def delete_route_node(nodes, edges, point):
    """Remove any selected node and bridge its directed neighbours, retaining their roles."""
    nodes, edges = tuple(nodes), tuple(edges)
    removed = nodes.index(point)
    incoming, outgoing = [], []
    kept = []
    for edge in edges:
        a, b = _pair(edge)
        if removed not in (a, b):
            kept.append(edge)
            continue
        if b == removed:
            incoming.append(a)
        if a == removed:
            outgoing.append(b)
        if isinstance(edge, dict) and not edge['dir']:
            if a == removed:
                incoming.append(b)
            else:
                outgoing.append(a)
    pairs = {_pair(edge) for edge in kept}
    for a in incoming:
        for b in outgoing:
            if a != b and (a, b) not in pairs:
                kept.append(_link(edges, a, b))
                pairs.add((a, b))
    indexes = {old: old - (old > removed) for old in range(len(nodes)) if old != removed}
    return tuple(node for node in nodes if node != point), tuple(_remap(edge, indexes) for edge in kept)
