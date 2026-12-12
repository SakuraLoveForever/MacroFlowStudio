"""Inspect ZeusTool coordinate segments and import selected route-graph points offline."""
from __future__ import annotations

import base64
import binascii
from bisect import bisect_right
from collections import Counter
from contextlib import closing, contextmanager
from itertools import pairwise
from heapq import heappop, heappush
import json
import math
import re
from pathlib import Path

from macroflow.core import storage

from .mojin_route import (
    MAX_ROUTE_POINTS, MOJIN_MAP_ID, MOJIN_MAP_VERSION, _HEIGHT_RANGE, _route_points, save_mojin_route,
)
from .ssjj_battle_replay import load_battle_replay
from .ssjj_navigation import Route
from .ssjj_rift_navigation import NoCompleteRoute, OffMeshStart


_SOURCE_BYTES_LIMIT = 1024 * 1024
_GRAPH_MASK = b"MiniInject2026"
_HEIGHT_TOLERANCE = 12
_COMPACT_TOLERANCE = 2
_COMPACT_MAX_LEG = 1000
# Count even ambiguous references. Lua allows a comment between an identifier
# and its argument list.
_LUA_TOKEN = re.compile(r"""--|\[(=*)\[|["']|\bmi_(?:loadGraphStr|setGraphGoalNode|addPoint)\b""")
_LONG_BRACKET = re.compile(r"\[(=*)\[")
_QUOTED = {
    quote: re.compile(quote + r"(?:\\[\s\S]|[^" + quote + r"\\\r\n])*" + quote)
    for quote in ('"', "'")
}
_GRAPH_CALL = re.compile(r"""mi_loadGraphStr\s*\(\s*(["'])([A-Za-z0-9+/]+={0,2})\1\s*\)\s*;?""")
_GOAL_CALL = re.compile(r"mi_setGraphGoalNode\s*\(\s*([0-9]+)\s*\)\s*;?")
_CLEAR_PATH_CALL = re.compile(r"mi_clearPath\s*\(\s*\)\s*;?", re.ASCII)
_START_PATH_CALL = re.compile(r"mi_startPath\s*\(\s*\)\s*;?", re.ASCII)
_DECIMAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_POINT_CALL = re.compile(
    rf"mi_addPoint\s*\(\s*({_DECIMAL})\s*,\s*({_DECIMAL})\s*,\s*({_DECIMAL})\s*,\s*([0-9]{{1,10}})\s*\)\s*;?",
    re.ASCII,
)


def _source_text(path: Path) -> str:
    with path.open("rb") as source:
        data = source.read(_SOURCE_BYTES_LIMIT + 1)
    if len(data) > _SOURCE_BYTES_LIMIT:
        raise ValueError("ZeusTool 路线脚本超过 1 MiB。")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def _script_lines(source: str):
    """Skip comments and multiline literals before recognizing standalone calls."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    parts = []
    calls = Counter()
    offset = 0
    while token := _LUA_TOKEN.search(source, offset):
        parts.append(source[offset:token.start()])
        marker = token.group()
        if marker.startswith("mi_"):
            calls[marker] += 1
            parts.append(marker)
            offset = token.end()
            continue
        if marker in _QUOTED:
            quoted = _QUOTED[marker].match(source, token.start())
            if quoted is None:
                raise ValueError("ZeusTool 路线脚本存在未闭合的字符串。")
            value = quoted.group()
            parts.append(value if "\n" not in value else "?" + "\n?" * value.count("\n"))
            offset = quoted.end()
            continue
        comment = marker == "--"
        bracket = _LONG_BRACKET.match(source, token.end()) if comment else token
        if bracket is None:
            end = source.find("\n", token.end())
            offset = len(source) if end < 0 else end
            parts.append(" ")
            continue
        closer = "]" + bracket[1] + "]"
        end = source.find(closer, bracket.end())
        if end < 0:
            raise ValueError("ZeusTool 路线脚本存在未闭合的长注释或字符串。")
        offset = end + len(closer)
        fill = " " if comment else "?"
        parts.append(fill + ("\n" + fill) * source.count("\n", token.start(), offset))
    parts.append(source[offset:])
    return [line.strip() for line in "".join(parts).split("\n")], calls


def _unique_fields(items: list[tuple[str, object]]) -> dict:
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("ZeusTool 路线图包含重复 JSON 字段。")
    return fields


def _number(value: object) -> bool:
    return type(value) in (int, float) and abs(value) < 1e8


def _node_id(value: object) -> bool:
    return type(value) is int and 0 <= value < 2**31


def _point_segments(lines):
    segments = []
    clear_line = None
    points = []
    for number, line in enumerate(lines, 1):
        if not line:
            continue
        if _CLEAR_PATH_CALL.fullmatch(line):
            clear_line, points = number, []
            continue
        if clear_line is None:
            continue
        if point := _POINT_CALL.fullmatch(line):
            position = tuple(float(value) for value in point.groups()[:3])
            flag = int(point[4])
            if all(_number(value) for value in position) and _node_id(flag):
                points.append({"line": number, "position": position, "flag": flag})
                continue
        if points and _START_PATH_CALL.fullmatch(line):
            segments.append({"clear_line": clear_line, "start_line": number, "points": points})
        clear_line = None
    return segments


def _declared_map_id(value):
    if value == "":
        return None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        digits = value.lstrip("0")
        if 0 < len(digits) <= 10:
            value = int(digits)
    if not _node_id(value) or value == 0:
        raise ValueError("ZeusTool 路线图声明的地图编号无效。")
    return value


def _decode_graph(lines, call_count):
    calls = [line for line in lines if re.match(r"mi_loadGraphStr\b", line)]
    match = _GRAPH_CALL.fullmatch(calls[0]) if len(calls) == call_count == 1 else None
    if match is None:
        raise ValueError("脚本必须包含一条字面量 mi_loadGraphStr 路线图调用。")
    try:
        data = base64.b64decode(match[2], validate=True)
        decoded = bytes(value ^ _GRAPH_MASK[index % len(_GRAPH_MASK)] for index, value in enumerate(data))
        graph = json.loads(decoded, object_pairs_hook=_unique_fields)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("ZeusTool 路线图数据无法解析。") from exc
    return graph


def _read_graph(lines, call_count, *, mojin=False):
    return _validate_graph(_decode_graph(lines, call_count), mojin=mojin)


def _validate_graph(graph, *, mojin=False):
    if (not isinstance(graph, dict) or type(graph.get("version")) is not int or graph["version"] != 2
            or graph.get("upAxis") != "z"):
        raise ValueError("只支持 Z 轴向上的 ZeusTool 第 2 版路线图。")
    map_id = graph.get("map")
    if mojin and not (map_id in ("", str(MOJIN_MAP_ID)) or type(map_id) is int and map_id == MOJIN_MAP_ID):
        raise ValueError("ZeusTool 路线图声明的地图与摸金地图 109000 不一致。")
    declared_map_id = _declared_map_id(map_id)

    nodes = {}
    rows = graph.get("nodes")
    if not isinstance(rows, list) or not rows:
        raise ValueError("ZeusTool 路线图没有有效节点。")
    for row in rows:
        if not isinstance(row, dict) or not _node_id(row.get("id")):
            raise ValueError("ZeusTool 路线图含有无效节点编号。")
        node = row["id"]
        if node in nodes:
            raise ValueError(f"ZeusTool 路线图的节点 {node} 重复。")
        point = tuple(row.get(axis) for axis in "xyz")
        if not all(_number(value) for value in point):
            raise ValueError(f"ZeusTool 节点 {node} 的坐标无效。")
        nodes[node] = point

    edges, zones = graph.get("edges"), graph.get("zones")
    if not isinstance(edges, list) or not isinstance(zones, list):
        raise ValueError("ZeusTool 路线图的边或区域格式无效。")
    for row in edges:
        if (not isinstance(row, dict) or not all(
            _node_id(row.get(key)) and row[key] in nodes for key in ("a", "b")
        ) or row["a"] == row["b"] or not _node_id(row.get("dir"))
                or not _node_id(row.get("act")) or not _number(row.get("cost"))):
            raise ValueError("ZeusTool 路线图含有无效的边。")
    zone_ids = set()
    for row in zones:
        if (not isinstance(row, dict) or not _node_id(row.get("id")) or row["id"] in zone_ids
                or not _node_id(row.get("type")) or not _node_id(row.get("node")) or row["node"] not in nodes
                or not isinstance(row.get("rect"), dict)):
            raise ValueError("ZeusTool 路线图含有无效的区域。")
        rect = row["rect"]
        if not all(_number(rect.get(key)) for key in ("x", "y", "w", "h")) or min(rect["w"], rect["h"]) <= 0:
            raise ValueError("ZeusTool 路线图含有无效的区域尺寸。")
        zone_ids.add(row["id"])
    return nodes, edges, {"nodes": len(nodes), "edges": len(edges), "zones": len(zones)}, declared_map_id


def _selected_nodes(lines, call_count, node_ids):
    if node_ids:
        if len(node_ids) > MAX_ROUTE_POINTS or not all(_node_id(node) for node in node_ids):
            raise ValueError(f"请填写有效的节点编号，最多选择 {MAX_ROUTE_POINTS} 个。")
        return tuple(node_ids)
    goals = set()
    calls = [line for line in lines if re.match(r"mi_setGraphGoalNode\b", line)]
    if len(calls) == call_count:
        for line in calls:
            match = _GOAL_CALL.fullmatch(line)
            if match is None or len(match[1]) > 10 or not _node_id(int(match[1])):
                break
            goals.add(int(match[1]))
        else:
            if len(goals) == 1:
                return (goals.pop(),)
    raise ValueError("脚本没有唯一的字面量目标节点，请用 --node 指定。")


def _graph_profile(lines, calls):
    try:
        nodes, _, counts, declared_map_id = _read_graph(lines, calls["mi_loadGraphStr"])
    except ValueError:
        return {"status": "invalid"}
    try:
        goal_node, = _selected_nodes(lines, calls["mi_setGraphGoalNode"], ())
    except ValueError:
        goal_node = None
    return {"status": "valid", "declared_map_id": declared_map_id, **counts,
            "goal_node": goal_node if goal_node in nodes else None}


def profile_zeustool_route(source: Path) -> dict:
    """Summarize source route data without executing scripts or querying geometry."""
    try:
        lines, calls = _script_lines(_source_text(source))
    except OSError:
        return {"status": "unreadable"}
    except ValueError:
        return {"status": "invalid_source"}
    segments = _point_segments(lines)
    points = sum(len(segment["points"]) for segment in segments)
    graph_calls, point_calls = calls["mi_loadGraphStr"], calls["mi_addPoint"]
    if graph_calls:
        kind = "mixed" if point_calls else "graph"
    else:
        kind = "coordinates" if point_calls else "other"
    profile = {"status": "read", "kind": kind, "coordinate_segments": len(segments),
               "coordinate_points": points, "unmatched_point_references": point_calls - points}
    if graph_calls:
        profile["graph"] = _graph_profile(lines, calls)
    return profile


class _NoUniqueLanding(ValueError):
    def __init__(self, node, endpoint="输入起点"):
        label = endpoint if node is None else f"ZeusTool 节点 {node} "
        super().__init__(f"{label}在摸金地图上没有唯一的同层落点。")
        self.node = node


class _NoWalkableLeg(ValueError):
    """The local geometry found no path in this direction."""

    def __init__(self, first, last, message):
        super().__init__(message)
        self.leg = (first, last)


@contextmanager
def _map_query():
    from tools.ssjj_mojin_dodge import DodgePlanner

    planner = DodgePlanner.open(storage.BASE_DIR)
    if planner is None:
        raise RuntimeError("摸金导航资源不可用。")

    def query(options):
        return planner.worker.request(
            {**options, "geometryFolder": planner.geometry}, lambda: None, timeout=5.0,
        )

    with closing(planner):
        yield query


def _snap_map_point(query, node, point, *, endpoint="输入起点"):
    x, y, z = point
    lower, upper = _HEIGHT_RANGE
    reply = query({
        "routePoint": (x, y),
        "heightRange": [max(lower, z - _HEIGHT_TOLERANCE), min(upper, z + _HEIGHT_TOLERANCE)],
    })
    candidates = [point for point in _route_points(reply.get("candidates"))
                  if point[:2] == (x, y) and abs(point[2] - z) <= _HEIGHT_TOLERANCE]
    if len(candidates) != 1:
        raise _NoUniqueLanding(node, endpoint)
    return candidates[0]


def _check_map_leg(query, first, start, last, end):
    if start == end:
        return (start,)
    if first is None:
        label = f"摸金输入起点到节点 {last}"
    elif last is None:
        label = f"摸金节点 {first} 到输入终点"
    else:
        label = f"摸金节点 {first} 到 {last}"
    try:
        reply = query({"start": start, "exits": (end,), "groundedStart": True})
        route = Route(MOJIN_MAP_ID, reply.get("points"))
    except (RuntimeError, ValueError) as exc:
        message = f"{label} 的步行路线校验失败：{exc}"
        if isinstance(exc, (NoCompleteRoute, OffMeshStart)):
            raise _NoWalkableLeg(first, last, message) from exc
        raise ValueError(message) from exc
    if (reply.get("target") != list(end)
            or math.dist(route.points[0][:2], start[:2]) > 2
            or abs(route.points[0][2] - start[2]) > 15
            or math.dist(route.points[-1][:2], end[:2]) > 8
            or abs(route.points[-1][2] - end[2]) > _HEIGHT_TOLERANCE):
        raise ValueError(f"{label} 没有完整的步行路线。")
    return route.points


def _check_map_path(query, node_ids, points, *, origin=None):
    snapped = [_snap_map_point(query, node, point) for node, point in zip(node_ids, points)]
    if origin is not None:
        _check_map_leg(query, None, origin, node_ids[0], snapped[0])
    for (first, start), (last, end) in pairwise(zip(node_ids, snapped)):
        _check_map_leg(query, first, start, last, end)
    return snapped


def _check_map_points(node_ids, points):
    points = _route_points(points)
    with _map_query() as query:
        return _check_map_path(query, node_ids, points)


def _check_coordinate_segment(segment, points):
    result = {"segment": segment, "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION}
    flags = sorted({point["flag"] for point in points if point["flag"]})
    if flags:
        return {**result, "status": "requires_actions", "flags": flags}
    try:
        snapped = _check_map_points(tuple(point["line"] for point in points),
                                    [point["position"] for point in points])
    except ValueError as exc:
        return {**result, "status": "rejected", "reason": str(exc)}
    return {**result, "status": "walkable", "points": snapped}


def _check_coordinate_map(segments, map_id):
    from .ssjj_navigation_planner import _checked_leg, navigation_query

    checked = []
    with navigation_query(map_id, lambda: None) as query:
        for number, segment in enumerate(segments, 1):
            points = segment["points"]
            legs = []
            for first, (start, end) in enumerate(pairwise(points), 1):
                leg = {"from": first, "to": first + 1}
                try:
                    path = _checked_leg(query, map_id, start["position"], end["position"])
                except (NoCompleteRoute, OffMeshStart, ValueError) as exc:
                    leg.update(status="blocked", reason=str(exc))
                else:
                    leg.update(status="reachable", path_point_count=len(path))
                legs.append(leg)
            checked.append({
                "segment": number, "point_count": len(points),
                "door_markers": [index for index, point in enumerate(points, 1) if point["flag"] == 6],
                "terminal_markers": [index for index, point in enumerate(points, 1) if point["flag"] == 5],
                "legs": legs,
            })
    return {"map_id": map_id, "scope": "static_geometry", "segments": checked}


def inspect_zeustool_route(source: Path, *, check_mojin: int | None = None,
                          check_map: int | None = None) -> dict:
    """Read coordinate segments and optionally inspect their local map geometry."""
    if check_mojin is not None and check_map is not None:
        raise ValueError("摸金段校验与指定地图校验只能选择一项。")
    if check_map is not None and (not _node_id(check_map) or check_map == 0):
        raise ValueError("请填写有效的地图编号。")
    lines, calls = _script_lines(_source_text(source))
    segments = _point_segments(lines)
    recognized = sum(len(segment["points"]) for segment in segments)
    result = {"segments": segments, "unmatched_point_references": calls["mi_addPoint"] - recognized}
    if check_mojin is not None:
        if type(check_mojin) is not int or not 1 <= check_mojin <= len(segments):
            raise ValueError(f"检测到 {len(segments)} 段坐标路线，请指定有效的段号。")
        result["mojin_check"] = _check_coordinate_segment(check_mojin, segments[check_mojin - 1]["points"])
    if check_map is not None:
        result["map_check"] = _check_coordinate_map(segments, check_map)
    return result


class _NoGraphWalk(ValueError):
    def __init__(self, start, end):
        super().__init__(f"ZeusTool 路线图中没有从节点 {start} 到 {end} 的步行路线。")
        self.leg = (start, end)


def _shortest_walk(adjacency, start, end):
    pending = dict.fromkeys(adjacency, math.inf)
    pending[start] = 0
    previous = {}
    # Source order remains the tie-breaker, including after a shorter relaxation.
    order = {node: index for index, node in enumerate(pending)}
    queue = [(0, order[start], start)]
    while queue:
        cost, _order, node = heappop(queue)
        if node not in pending or cost != pending[node]:
            continue
        del pending[node]
        if node == end:
            path = [end]
            while path[-1] != start:
                path.append(previous[path[-1]])
            return path[::-1]
        for step, weight in adjacency[node]:
            total = cost + weight
            if step in pending and total < pending[step]:
                pending[step] = total
                previous[step] = node
                heappush(queue, (total, order[step], step))
    raise _NoGraphWalk(start, end)


def _expand_graph_route(nodes, edges, checkpoints, excluded, blocked_legs, *, max_points=MAX_ROUTE_POINTS):
    adjacency = {node: [] for node in nodes}
    for edge in edges:
        start, end, weight = edge["a"], edge["b"], edge["cost"]
        if edge["act"] or start in excluded or end in excluded:
            continue
        if weight < 0:
            weight = math.dist(nodes[start][:2], nodes[end][:2])
        if (start, end) not in blocked_legs:
            adjacency[start].append((end, weight))
        if edge["dir"] == 0 and (end, start) not in blocked_legs:
            adjacency[end].append((start, weight))

    expanded = [checkpoints[0]]
    for start, end in pairwise(checkpoints):
        expanded.extend(_shortest_walk(adjacency, start, end)[1:])
        if max_points is not None and len(expanded) > max_points:
            raise ValueError(f"摸金路线最多可保存 {MAX_ROUTE_POINTS} 个点，请缩短选定的路线。")
    return tuple(expanded)


def _check_graph_route(nodes, edges, checkpoints, check_points=None):
    if check_points is None:
        check_points = _check_map_points
    excluded = set()
    blocked_legs = set()
    while True:
        selected = _expand_graph_route(nodes, edges, checkpoints, excluded, blocked_legs)
        try:
            return selected, check_points(selected, [nodes[node] for node in selected])
        except _NoUniqueLanding as exc:
            if exc.node in checkpoints:
                raise
            excluded.add(exc.node)
        except _NoWalkableLeg as exc:
            if exc.leg[0] is None:
                raise
            blocked_legs.add(exc.leg)


class _NoGraphEntry(ValueError):
    """No graph entry can reach the requested checkpoints from the input coordinate."""


def _check_graph_on_map(query, nodes, edges, checkpoints, *, origin=None):
    def check_points(node_ids, points):
        validated = []
        for node, point in zip(node_ids, points):
            try:
                checked, = _route_points([point])
            except ValueError as exc:
                raise _NoUniqueLanding(node) from exc
            validated.append(checked)
        return _check_map_path(query, node_ids, validated, origin=origin)

    return _check_graph_route(nodes, edges, checkpoints, check_points)


def _graph_from_position(query, nodes, edges, checkpoints, position, origin):
    for entry in sorted(nodes, key=lambda node: math.dist(position, nodes[node])):
        try:
            return _check_graph_on_map(query, nodes, edges, (entry, *checkpoints), origin=origin)
        except _NoGraphWalk as exc:
            if exc.leg != (entry, checkpoints[0]):
                raise
        except _NoUniqueLanding as exc:
            if exc.node != entry or entry in checkpoints:
                raise
        except _NoWalkableLeg as exc:
            if exc.leg[0] is not None:
                raise
    raise _NoGraphEntry("输入起点没有可接入且通往所选目标的摸金步行路线。")


def _graph_to_position(nodes, edges, checkpoints, position, start_position):
    with _map_query() as query:
        target = _snap_map_point(query, None, position, endpoint="输入终点")
        origin = None
        # Validate the fixed part once; a different exit cannot fix an invalid mandatory leg.
        if start_position is None:
            prefix, prefix_points = _check_graph_on_map(query, nodes, edges, checkpoints)
        else:
            origin = _snap_map_point(query, None, start_position)
            if checkpoints:
                prefix, prefix_points = _graph_from_position(query, nodes, edges, checkpoints, start_position, origin)
            else:
                prefix, prefix_points = (), []

        for exit_node in sorted(nodes, key=lambda node: math.dist(position, nodes[node])):
            try:
                if prefix:
                    tail, tail_points = _check_graph_on_map(query, nodes, edges, (prefix[-1], exit_node))
                    selected, points = (*prefix, *tail[1:]), [*prefix_points, *tail_points[1:]]
                else:
                    selected, points = _graph_from_position(query, nodes, edges, (exit_node,), start_position, origin)
            except (_NoGraphWalk, _NoGraphEntry):
                continue
            except _NoUniqueLanding as exc:
                if exc.node != exit_node or exit_node in prefix:
                    raise
                continue
            try:
                _check_map_leg(query, exit_node, points[-1], None, target)
            except _NoWalkableLeg:
                continue
            return selected, points, origin, target
    raise ValueError("输入终点没有可从图路线接出的摸金步行路线。")


def _follows_forward_corridor(start, end, points, *, height_tolerance, allow_endpoint_slack=False):
    dx, dy, dz = (b - a for a, b in zip(start, end))
    length_squared = dx * dx + dy * dy
    if not length_squared:
        return False
    previous = -math.inf
    for index, (x, y, z) in enumerate(points):
        along = ((x - start[0]) * dx + (y - start[1]) * dy) / length_squared
        clamped = min(1, max(0, along))
        endpoint = allow_endpoint_slack and index in (0, len(points) - 1)
        if along < previous or (along != clamped and not endpoint):
            return False
        if (math.dist((x, y), (start[0] + clamped * dx, start[1] + clamped * dy)) > _COMPACT_TOLERANCE
                or abs(z - (start[2] + clamped * dz)) > height_tolerance):
            return False
        previous = along
    return True


def _compact_graph_route(node_ids, points, required):
    # Check the unabridged span every time so successive removals cannot drift.
    anchors = [index for index, node in enumerate(node_ids[1:], 1)
               if node in required or index == len(node_ids) - 1]
    if len(anchors) == len(points) - 1:
        return node_ids, points

    kept = [0]
    with _map_query() as query:
        for anchor in anchors:
            while kept[-1] < anchor:
                first = kept[-1]
                start = points[first]
                next_index = first + 1
                for last in range(anchor, next_index, -1):
                    end = points[last]
                    if math.dist(start, end) > _COMPACT_MAX_LEG or not _follows_forward_corridor(
                        start, end, points[first + 1:last], height_tolerance=_COMPACT_TOLERANCE,
                    ):
                        continue
                    try:
                        path = _check_map_leg(query, node_ids[first], start, node_ids[last], end)
                    except _NoWalkableLeg:
                        continue
                    if _follows_forward_corridor(start, end, path, height_tolerance=_HEIGHT_TOLERANCE,
                                                 allow_endpoint_slack=True):
                        next_index = last
                        break
                kept.append(next_index)
    return tuple(node_ids[index] for index in kept), [points[index] for index in kept]


def _replay_origin(path: Path, elapsed: float | None):
    archive = load_battle_replay(path)
    if not archive:
        raise ValueError("无法读取有效的战斗回放文件。")
    if archive["map_id"] != MOJIN_MAP_ID:
        raise ValueError(f"起点回放必须来自摸金地图 {MOJIN_MAP_ID}。")
    timeline = archive["replay"]
    if elapsed is None:
        return timeline[-1][:2]
    if type(elapsed) not in (int, float) or not 0 <= elapsed <= timeline[-1][0]:
        raise ValueError("--replay-time 必须是回放时间范围内的秒数。")
    index = bisect_right(timeline, elapsed, key=lambda sample: sample[0]) - 1
    return timeline[index][:2]


def import_zeustool_route(source: Path, *, node_ids=(), output: Path | None = None,
                          row: int | None = None, start_node: int | None = None, start_position=None,
                          compact: bool = False, target_position=None, replay_path: Path | None = None,
                          replay_time: float | None = None) -> dict:
    """Preview selected nodes or a planned graph route, optionally writing the validated JSON."""
    inputs = (source,)
    provenance = {}
    if replay_path is not None:
        if start_node is not None or start_position is not None:
            raise ValueError("起点回放、起点节点和起点坐标只能选择一种。")
        provenance["replay_sample_time"], start_position = _replay_origin(replay_path, replay_time)
        inputs += (replay_path,)
    elif replay_time is not None:
        raise ValueError("--replay-time 需要 --from-replay。")
    if compact and start_node is None and start_position is None:
        raise ValueError("--compact 需要 --from-node、--from-position 或 --from-replay。")
    if start_position is not None:
        if start_node is not None:
            raise ValueError("起点节点和起点坐标只能选择一种。")
        start_position, = _route_points([start_position])
    if target_position is not None:
        if start_node is None and start_position is None:
            raise ValueError("--to-position 需要 --from-node、--from-position 或 --from-replay。")
        target_position, = _route_points([target_position])
    if source.suffix.casefold() == ".ls2":
        from .zeustool_queue import mojin_route_from_queue

        queue = source
        source, relative_path = mojin_route_from_queue(queue, row)
        inputs += (queue.with_name("mission.dat"), source)
        provenance.update(queue_row=row, source_route=relative_path)
    elif row is not None:
        raise ValueError("--row 只用于 .ls2 队列文件。")
    if output is not None:
        if output.suffix.lower() != ".json":
            raise ValueError("摸金路线输出文件必须使用 .json 后缀。")
        resolved_output = output.resolve()
        for input_path in inputs:
            if resolved_output == input_path.resolve() or (output.exists() and output.samefile(input_path)):
                if input_path == replay_path:
                    raise ValueError("输出路线不能覆盖输入回放文件。")
                raise ValueError("输出路线不能覆盖队列的输入文件。" if "queue_row" in provenance
                                 else "输出路线不能覆盖源脚本。")
    lines, calls = _script_lines(_source_text(source))
    nodes, edges, summary, _ = _read_graph(lines, calls["mi_loadGraphStr"], mojin=True)
    selected = _selected_nodes(lines, calls["mi_setGraphGoalNode"], node_ids) if node_ids or target_position is None else ()
    if start_node is not None:
        if not _node_id(start_node):
            raise ValueError("请填写有效的起点节点编号。")
        selected = (start_node, *selected)
    for node in selected:
        if node not in nodes:
            raise ValueError(f"ZeusTool 路线图没有节点 {node}。")
    required = set(selected) if compact else None
    if target_position is not None:
        selected, points, origin, target = _graph_to_position(nodes, edges, selected, target_position, start_position)
        provenance["target_position"] = target
        if origin is not None:
            provenance["start_position"] = origin
    elif start_position is not None:
        with _map_query() as query:
            origin = _snap_map_point(query, None, start_position)
            selected, points = _graph_from_position(query, nodes, edges, selected, start_position, origin)
        provenance["start_position"] = origin
    elif start_node is None:
        points = _check_map_points(selected, [nodes[node] for node in selected])
    else:
        selected, points = _check_graph_route(nodes, edges, selected)
    if required is not None:
        provenance["source_node_ids"] = selected
        selected, points = _compact_graph_route(selected, points, required)
    if target_position is not None:
        if points[-1] != target:
            selected, points = (*selected, None), [*points, target]
        _route_points(points)
    if output is not None:
        save_mojin_route(points, output)
    return {
        "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION, "graph": summary,
        "node_ids": selected, "points": points, **provenance,
    }
