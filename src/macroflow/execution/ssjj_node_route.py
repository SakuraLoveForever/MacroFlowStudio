"""Route from a checked entry to an explicitly selected node of a saved graph."""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import islice, pairwise
from math import dist, hypot, isfinite

from .ssjj_handpicked_network import MAX_NETWORK_NODES, checked_walking_link, normalize_network_nodes
from .motion_geometry import navigation_arrived
from .ssjj_navigation import require_navigation_algorithm, rounded_point
from .ssjj_navigation_planner import GraphPath, _checked_leg, load_navigation_graph
from .ssjj_red_door import RedDoorConfig, match_red_door_config, normalize_red_doors, validate_red_door
from .ssjj_rift_navigation import NoCompleteRoute, OffMeshStart


_ENTRY_CANDIDATES = 8
_REJOIN_HORIZONTAL = 120
_REJOIN_HEIGHT = 15


def validate_node_edges(points, edges):
    nodes = normalize_network_nodes(points)
    if len(nodes) != len(points) or not 1 <= len(nodes) <= MAX_NETWORK_NODES:
        raise ValueError('寻路网需要不同的节点坐标。')
    if not isinstance(edges, (list, tuple)) or (len(nodes) > 1 and not edges):
        raise ValueError('寻路网没有可走连线。')
    pairs, records = {}, []
    for edge in edges:
        pair = (edge.get('a'), edge.get('b')) if isinstance(edge, dict) else edge
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or any(type(i) is not int or not 0 <= i < len(nodes) for i in pair) or pair[0] == pair[1]):
            raise ValueError('寻路网连线引用了无效节点。')
        if isinstance(edge, dict):
            if (type(edge.get('act')) is not int or type(edge.get('dir')) is not int or edge['dir'] not in (0, 1)
                    or type(edge.get('cost')) not in (int, float) or not isfinite(edge['cost'])):
                raise ValueError('源路网连线的动作、方向或成本无效。')
        if isinstance(edge, dict):
            records.append(dict(edge))
        elif tuple(pair) not in pairs:
            pairs[tuple(pair)] = None
            records.append(tuple(edge))
    return nodes, tuple(records)


def directed_node_edges(edges):
    for edge in edges:
        if isinstance(edge, dict):
            yield edge['a'], edge['b']
            if not edge['dir']:
                yield edge['b'], edge['a']
        else:
            yield tuple(edge)


def _segment_projection(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return 0.0, a
    t = ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length_squared
    t = min(1.0, max(0.0, t))
    return t, tuple(u + (v - u) * t for u, v in zip(a, b))


def _horizontal_projection(start, a, b):
    return _segment_projection(start, a, b)[1]


def _attach_free_red_doors(points, gates, door_at_end, red_doors, *, lateral_limit=90.0, height_limit=60.0):
    free_doors = [door for door in red_doors if door.node_index is None]
    if not free_doors or not points:
        return points, gates, door_at_end, {}
    free_configs = {}
    if len(points) == 1:
        for door in free_doors:
            if dist(door.position[:2], points[0][:2]) <= lateral_limit and abs(door.position[2] - points[0][2]) <= height_limit:
                free_configs[tuple(points[0])] = door
                door_at_end = door_at_end or door.mode != 'skip'
        return points, gates, door_at_end, free_configs

    interior_by_seg = defaultdict(list)
    vertex_doors = {}
    for door in free_doors:
        if door.mode == 'skip':
            for gate_idx, _following in gates:
                gate_pt = points[gate_idx]
                if dist(door.position[:2], gate_pt[:2]) <= lateral_limit and abs(door.position[2] - gate_pt[2]) <= height_limit:
                    free_configs[tuple(gate_pt)] = door
            continue
        best = None
        for idx in range(len(points) - 1):
            a, b = points[idx], points[idx + 1]
            t, proj = _segment_projection(door.position, a, b)
            lateral = dist(door.position[:2], proj[:2])
            if lateral <= lateral_limit and abs(door.position[2] - proj[2]) <= height_limit:
                key = (lateral, idx)
                if best is None or key < best[0]:
                    best = (key, idx, t, proj)
        if best is None:
            continue
        _, idx, t, proj = best
        stop_pos = rounded_point(proj)
        a, b = points[idx], points[idx + 1]
        if stop_pos == a or dist(stop_pos[:2], a[:2]) <= 12.0:
            vertex_doors.setdefault(idx, door)
        elif stop_pos == b or dist(stop_pos[:2], b[:2]) <= 12.0:
            vertex_doors.setdefault(idx + 1, door)
        else:
            interior_by_seg[idx].append((t, stop_pos, door))

    new_points = []
    old_to_new = {}
    inserted = []
    for idx, pt in enumerate(points):
        old_to_new[idx] = len(new_points)
        new_points.append(pt)
        for _t, stop_pos, door in sorted(interior_by_seg.get(idx, ()), key=lambda item: item[0]):
            if stop_pos != new_points[-1] and stop_pos != points[idx + 1]:
                gate_idx = len(new_points)
                new_points.append(stop_pos)
                inserted.append((gate_idx, door))

    updated_gates = [(old_to_new[d], old_to_new[f]) for d, f in gates]
    for v_idx, door in vertex_doors.items():
        mapped = old_to_new[v_idx]
        free_configs[tuple(new_points[mapped])] = door
        if v_idx < len(points) - 1:
            updated_gates.append((mapped, mapped + 1))
        else:
            door_at_end = True
    for gate_idx, door in inserted:
        free_configs[tuple(new_points[gate_idx])] = door
        updated_gates.append((gate_idx, gate_idx + 1))

    dedup_gates = list(dict.fromkeys(sorted(updated_gates, key=lambda pair: pair[0])))
    return new_points, dedup_gates, door_at_end, free_configs


def _can_join_edge(start, anchor):
    return dist(start[:2], anchor[:2]) <= _REJOIN_HORIZONTAL and abs(start[2] - anchor[2]) <= _REJOIN_HEIGHT


class NodeRoute:
    def __init__(self, nodes, edges, goal, *, authored=False, algorithm='dijkstra', red_doors=()):
        require_navigation_algorithm(algorithm)
        if goal is not None and goal not in nodes:
            raise ValueError('请选择当前路网中的终点节点。')
        self.nodes, self.goal, self.authored = nodes, goal, authored
        self.algorithm = algorithm
        self.sequence_entry = None
        self.point_flags = {}
        self.point_roles = {}
        self.confirmed_entry = None
        self._planned_target = None
        self.red_doors = tuple(
            entry if isinstance(entry, RedDoorConfig) else validate_red_door(entry)
            for entry in (red_doors or ())
        )
        self.edges = tuple(edges)
        self.incoming, self.outgoing = defaultdict(list), defaultdict(list)
        scale = float('inf')
        for a, b, cost in self.edges:
            self.incoming[b].append(a)
            self.outgoing[a].append((b, cost))
            if algorithm == 'astar' and (length := dist(nodes[a], nodes[b])):
                scale = min(scale, cost / length)
        # Imported weights need not match Euclidean distance. Scaling by the
        # cheapest cost per unit keeps the A* heuristic admissible.
        self.heuristic_scale = 0.0 if scale == float('inf') else scale

    @classmethod
    def source(cls, graph, goal, *, algorithm='dijkstra'):
        if graph is None:
            raise ValueError('当前地图没有可用的 ZeusTool 路网。')
        raw, edges = graph
        nodes = {node: rounded_point(point) for node, point in raw.items()}
        links = []
        point_flags = {}
        point_roles = {}
        for edge in edges:
            flags = edge.get('source_point_flags')
            if flags is not None:
                if (not isinstance(flags, (list, tuple)) or len(flags) != 2
                        or any(type(flag) is not int or flag not in (0, 5, 6) for flag in flags)
                        or edge['act'] != flags[0] | flags[1]):
                    raise ValueError(f'录制节点含有尚未支持或不一致的动作：{flags}。')
                for node, flag in zip((edge['a'], edge['b']), flags):
                    if node in point_flags and point_flags[node] != flag:
                        raise ValueError('录制节点动作与相邻连线记录不一致。')
                    point_flags[node] = flag
            roles = edge.get('source_point_roles')
            if roles is not None:
                if (flags is None or not isinstance(roles, (list, tuple)) or len(roles) != 2
                        or any(role not in ('walk', 'gate', 'finish') for role in roles)):
                    raise ValueError('录制节点角色无效。')
                for node, role in zip((edge['a'], edge['b']), roles):
                    if node in point_roles and point_roles[node] != role:
                        raise ValueError('录制节点角色与相邻连线记录不一致。')
                    point_roles[node] = role
            if not edge['act'] or flags is not None:
                a, b = edge['a'], edge['b']
                cost = edge['cost']
                if cost <= 0:
                    cost = hypot(*(x - y for x, y in zip(nodes[a][:2], nodes[b][:2])))
                links.append((a, b, cost))
                if not edge['dir']:
                    links.append((b, a, cost))
        route = cls(nodes, links, goal, authored=True, algorithm=algorithm)
        route.source_edges = edges
        route.point_flags = point_flags
        route.point_roles = point_roles
        return route

    @classmethod
    def saved(cls, points, edges, goal, *, algorithm='dijkstra', red_doors=()):
        points, edges = validate_node_edges(points, edges)
        if any(isinstance(edge, dict) for edge in edges):
            if not all(isinstance(edge, dict) for edge in edges):
                raise ValueError('源路网连线格式需要一致。')
            route = cls.source((dict(enumerate(points)), edges), goal, algorithm=algorithm)
            route.red_doors = tuple(
                validate_red_door(entry, node_count=len(points), nodes=points)
                for entry in (red_doors or ())
            )
            return route
        return cls(
            dict(enumerate(points)),
            ((a, b, dist(points[a], points[b])) for a, b in edges),
            goal,
            algorithm=algorithm,
            red_doors=normalize_red_doors(red_doors, nodes=points),
        )

    @classmethod
    def from_action(cls, action, *, use_source):
        goal = action.get('node_target')
        options = {'algorithm': action.get('algorithm', 'dijkstra')}
        edges = action.get('network_edges', ())
        red_doors = action.get('red_doors', ())
        if not use_source and any(isinstance(edge, dict) and edge.get('act')
                                  and ('source_point_flags' not in edge or 'source_point_roles' not in edge)
                                  for edge in edges):
            # Current saved node snapshots predate preservation of the recording's
            # point flags. Bind only identical directed source edges, retaining
            # the action's coordinates, costs and all its other edge metadata.
            source = load_navigation_graph(action['map_id'])
            if source is not None:
                source_nodes, source_edges = source
                metadata_by_edge = {(rounded_point(source_nodes[edge['a']]), rounded_point(source_nodes[edge['b']]),
                                     edge['act'], edge['dir']):
                                    {key: edge[key] for key in ('source_point_flags', 'source_point_roles') if key in edge}
                                    for edge in source_edges if 'source_point_flags' in edge}
                points = action.get('network_nodes', ())
                edges = [dict(edge) if isinstance(edge, dict) else edge for edge in edges]
                for edge in edges:
                    if (isinstance(edge, dict)
                            and all(type(edge.get(key)) is int and 0 <= edge[key] < len(points) for key in ('a', 'b'))):
                        identity = (rounded_point(points[edge['a']]), rounded_point(points[edge['b']]),
                                    edge['act'], edge['dir'])
                        for key, value in metadata_by_edge.get(identity, {}).items():
                            edge.setdefault(key, list(value))
        if use_source:
            route = cls.source(load_navigation_graph(action['map_id']), goal, **options)
            if red_doors:
                route.red_doors = tuple(validate_red_door(entry) for entry in red_doors)
        else:
            route = cls.saved(action.get('network_nodes', ()), edges, goal, red_doors=red_doors, **options)
        if goal is not None and route.nodes[goal] != rounded_point(action['target']):
            raise ValueError('终点节点坐标已变化，请重新选择终点。')
        return route

    def ordered_points(self, start=None, *, map_id=None, query=None):
        """Every saved point is mandatory when the action has no selected endpoint."""
        if not self.authored:
            return tuple(self.nodes.values())
        entries = sorted(self.nodes, key=lambda key: dist(start, self.nodes[key])) if start is not None else list(self.nodes)
        for node in entries[:_ENTRY_CANDIDATES]:
            if query is None or start == self.nodes[node]:
                break
            try:
                if _checked_leg(query, map_id, start, self.nodes[node]):
                    break
            except (NoCompleteRoute, OffMeshStart):
                continue
        else:
            raise NoCompleteRoute('当前位置没有可进入的源路网节点。')
        order = [node]
        while True:
            following = list(dict.fromkeys(end for end, _ in self.outgoing[node] if end not in order))
            if not following:
                unsupported = [edge['act'] for edge in self.source_edges if edge['act'] and
                               (edge['a'] == node and edge['b'] not in order or
                                not edge['dir'] and edge['b'] == node and edge['a'] not in order)]
                if unsupported:
                    raise ValueError(f'当前节点后继需要尚未支持的连线动作：{unsupported[0]}。')
                return tuple(self.nodes[index] for index in order)
            node = following[0]
            order.append(node)

    def _reachable_to_goal(self, rejected):
        reached, pending = {self.goal}, [self.goal]
        while pending:
            node = pending.pop()
            for source in self.incoming[node]:
                if source not in reached and (source, node) not in rejected:
                    reached.add(source)
                    pending.append(source)
        return reached

    def _path_from(self, entry, rejected):
        def estimate(node):
            return self.heuristic_scale * dist(self.nodes[node], self.nodes[self.goal]) if self.heuristic_scale else 0

        best, previous = {entry: 0.0}, {}
        pending = [(estimate(entry), entry, 0.0)]
        while pending:
            _, node, cost = heappop(pending)
            if cost != best[node]:
                continue
            if node == self.goal:
                path = [node]
                while path[-1] != entry:
                    path.append(previous[path[-1]])
                return path[::-1]
            for end, length in self.outgoing[node]:
                total = cost + length
                if (node, end) not in rejected and total < best.get(end, float('inf')):
                    best[end], previous[end] = total, node
                    heappush(pending, (total + estimate(end), end, total))
        return ()

    def _checked_edge(self, map_id, query, a, b, walked):
        pair = a, b
        if pair not in walked:
            walked[pair] = checked_walking_link(query, map_id, self.nodes[a], self.nodes[b])
        return walked[pair]

    def _edge_rejoin(self, map_id, start, query, reachable, rejected, walked):
        candidates = []
        for a, outgoing in self.outgoing.items():
            for b, _ in outgoing:
                if b not in reachable or (a, b) in rejected:
                    continue
                projected = _horizontal_projection(start, self.nodes[a], self.nodes[b])
                lateral = dist(start[:2], projected[:2])
                if lateral <= _REJOIN_HORIZONTAL:
                    candidates.append((lateral, a, b))
        # Probe only edges close enough to the actual pose. Refuse an immediate
        # reversal: the other direction, if allowed, is its own candidate.
        for _, a, b in sorted(candidates)[:_ENTRY_CANDIDATES]:
            tail = self._path_from(b, rejected | {(b, a)})
            if not tail:
                continue
            edge = self._checked_edge(map_id, query, a, b, walked)
            seams = []
            for index, (u, v) in enumerate(pairwise(edge), 1):
                anchor = rounded_point(_horizontal_projection(start, u, v))
                if _can_join_edge(start, anchor):
                    seams.append((dist(start, anchor), index, anchor))
            for _, index, anchor in sorted(seams):
                if query({'walkingRejoin': (start, anchor)}).get('clear') is True:
                    prefix = [start]
                    for point in (anchor, *edge[index:]):
                        if point != prefix[-1]:
                            prefix.append(point)
                    return prefix, tail
        return None

    def _no_complete_route(self, message):
        unsupported = sorted({edge['act'] for edge in getattr(self, 'source_edges', ())
                              if edge['act'] and 'source_point_flags' not in edge})
        if unsupported:
            message += f' 源图含有尚未支持的连线动作：{unsupported}。'
        raise NoCompleteRoute(message)

    def _planned(self, target, points):
        self._planned_target = target
        return points

    def _door_config(self, node):
        if not self.red_doors or node not in self.nodes:
            return None
        return match_red_door_config(self.nodes[node], self.red_doors, node_index=node)

    def _door_configs_map(self, points, gates, door_at_end):
        if not self.red_doors:
            return {}
        configs = {}
        indices = [door for door, _following in gates]
        if door_at_end and points:
            indices.append(len(points) - 1)
        for index in indices:
            pos = tuple(points[index])
            config = match_red_door_config(pos, self.red_doors)
            if config is not None:
                configs[pos] = config
        return configs

    def point_role(self, node):
        door = self._door_config(node)
        if door is not None:
            return 'walk' if door.mode == 'skip' else 'gate'
        return self.point_roles.get(node, {5: 'finish', 6: 'gate'}.get(self.point_flags.get(node), 'walk'))

    def confirm_arrival(self, target, position, *, arrival_radius=None):
        """Record only the current successfully planned node after the driver verifies arrival."""
        matches = ([self.goal] if self.goal is not None and self.nodes[self.goal] == target else
                   [node for node, point in self.nodes.items() if point == target])
        if (target != self._planned_target or len(matches) != 1
                or not (navigation_arrived(position, target, algorithm=self.algorithm) if arrival_radius is None
                        else dist(position[:2], target[:2]) < arrival_radius)
                or abs(position[2] - target[2]) > _REJOIN_HEIGHT):
            raise ValueError('尚未确认到达本次规划的同层节点，未记录路网入口。')
        self.confirmed_entry = matches[0]
        self._planned_target = None

    def plan(self, map_id, start, target, query, *, blocked_walks=()):
        self._planned_target = None
        if blocked_walks:
            raise NoCompleteRoute('所选路网路段受阻，不能绕过路网改走其它路径。')
        if self.goal is None:
            matches = [node for node, point in self.nodes.items() if point == target]
            if len(matches) != 1:
                raise NoCompleteRoute('顺序节点坐标不唯一。')
            if self.sequence_entry is None:
                self.sequence_entry = matches[0]
            if matches[0] == self.sequence_entry and start not in self.nodes.values():
                return self._planned(target, _checked_leg(query, map_id, start, target))
            leg = NodeRoute(self.nodes, self.edges, matches[0], authored=self.authored,
                            algorithm=self.algorithm, red_doors=self.red_doors)
            leg.point_flags = self.point_flags
            leg.point_roles = self.point_roles
            leg.confirmed_entry = self.confirmed_entry
            if self.authored:
                leg.source_edges = self.source_edges
            return self._planned(target, leg.plan(map_id, start, target, query, blocked_walks=blocked_walks))
        if target != self.nodes[self.goal]:
            raise NoCompleteRoute('所选路网终点与动作坐标不同。')
        confirmed_here = (self.authored and self.confirmed_entry is not None
                          and navigation_arrived(start, self.nodes[self.confirmed_entry], algorithm=self.algorithm)
                          and abs(start[2] - self.nodes[self.confirmed_entry][2]) <= _REJOIN_HEIGHT)
        wrap_graph_path = self.authored or bool(self.red_doors)
        if start == target or confirmed_here and self.confirmed_entry == self.goal:
            if wrap_graph_path:
                door_at_end = self.point_role(self.goal) == 'gate'
                pts, _gates, door_at_end, free_configs = _attach_free_red_doors(
                    [start], (), door_at_end, self.red_doors
                )
                points = GraphPath(pts)
                points.gate_segments = ()
                points.terminal = self.authored and self.point_role(self.goal) == 'finish'
                points.door_at_end = door_at_end
                configs = self._door_configs_map(points, (), points.door_at_end)
                configs.update(free_configs)
                points.door_configs = configs
            else:
                points = [start]
            return self._planned(target, points)
        if len(self.nodes) == 1:
            return self._planned(target, _checked_leg(query, map_id, start, target))
        rejected, walked, prefixes = set(), {}, {}
        if not self.incoming[self.goal]:
            self._no_complete_route('终点节点没有可进入的连线。')
        at_nodes = [node for node, point in self.nodes.items() if point == start]
        if confirmed_here:
            at_nodes = [self.confirmed_entry]
        while True:
            reachable = self._reachable_to_goal(rejected)
            entries = sorted((i for i in at_nodes or reachable if i in reachable and i != self.goal),
                             key=lambda i: (dist(start, self.nodes[i]), i))
            if not at_nodes and entries and dist(start, target) < min(45, dist(start, self.nodes[entries[0]])):
                entries.insert(0, self.goal)
            for entry in islice(entries, _ENTRY_CANDIDATES):
                if entry not in prefixes:
                    try:
                        prefixes[entry] = [start] if entry in at_nodes else _checked_leg(query, map_id, start, self.nodes[entry])
                    except (NoCompleteRoute, OffMeshStart):
                        prefixes[entry] = ()
                if prefixes[entry]:
                    points = list(prefixes[entry])
                    if points[-1] != self.nodes[entry]:
                        points.append(self.nodes[entry])
                    path = self._path_from(entry, rejected)
                    break
            else:
                rejoin = (self._edge_rejoin(map_id, start, query, reachable, rejected, walked)
                          if not self.authored and not at_nodes else None)
                if rejoin is None:
                    self._no_complete_route('起点无法沿已有连线到达所选终点。')
                points, path = rejoin
            gates = []
            for a, b in pairwise(path):
                if self.authored:
                    if self.point_role(a) == 'gate':
                        gates.append((len(points) - 1, len(points)))
                    points.append(self.nodes[b])
                else:
                    door_at = len(points) - 1 if self.point_role(a) == 'gate' else None
                    edge = self._checked_edge(map_id, query, a, b, walked)
                    if not edge:
                        rejected.add((a, b))
                        break  # Recompute using another verified path.
                    points.extend(edge[1:])
                    if door_at is not None:
                        gates.append((door_at, len(points) - 1))
            else:
                if wrap_graph_path:
                    door_at_end = self.point_role(self.goal) == 'gate'
                    points, gates, door_at_end, free_configs = _attach_free_red_doors(
                        points, gates, door_at_end, self.red_doors
                    )
                    points = GraphPath(points)
                    points.gate_segments = tuple(gates)
                    points.terminal = self.authored and self.point_role(self.goal) == 'finish'
                    points.door_at_end = door_at_end
                    configs = self._door_configs_map(points, gates, points.door_at_end)
                    configs.update(free_configs)
                    points.door_configs = configs
                return self._planned(target, points)
