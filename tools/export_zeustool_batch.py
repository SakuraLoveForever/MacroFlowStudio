"""Export ZeusTool Lua route data as an offline, non-executable migration catalog."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re

from macroflow.execution.zeustool_routes import (
    _POINT_CALL, _decode_graph, _node_id, _number, _point_segments, _selected_nodes,
    _script_lines, _source_text, _validate_graph,
)


_SUFFIXES = {'.lua', '.txt'}
_STRING = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.VERBOSE)
_CALL = re.compile(r'(?<![\w.])(?:mi_[A-Za-z][A-Za-z_0-9]*|sleep|require)\s*(?=\()')
_CHILD = re.compile(r'''^mi_run\s*\(\s*(["'])([^"'\\/:]+)\1\s*\)\s*;?$''')
_LITERAL = re.compile(
    r'(?<![\w.])(sleep|mi_setEnemyDist|mi_setEnemyClearWait|mi_keyDown|mi_keyUp)\s*\(\s*'
    r'([0-9]{1,8}(?:\.[0-9]{1,6})?)\s*\)', re.ASCII,
)


def _graph_data(lines, counted):
    graph = _decode_graph(lines, counted['mi_loadGraphStr'])
    nodes, edges, counts, map_id = _validate_graph(graph)
    try:
        selected, = _selected_nodes(lines, counted['mi_setGraphGoalNode'], ())
    except ValueError:
        selected = None
    return {
        'map_id': map_id, 'goal_node': selected if selected in nodes else None,
        'nodes': [{'id': key, 'position': point} for key, point in nodes.items()],
        'edges': [{key: edge[key] for key in ('a', 'b', 'dir', 'act', 'cost')} for edge in edges],
        'zones': [{'id': zone['id'], 'type': zone['type'], 'node': zone['node'],
                   'rect': {key: zone['rect'][key] for key in ('x', 'y', 'w', 'h')}}
                  for zone in graph['zones']],
        'counts': counts,
    }


def _child_refs(lines, source, relative_files, by_name):
    refs = []
    for number, line in enumerate(lines, 1):
        match = _CHILD.fullmatch(line)
        if match is None:
            continue
        name = match[2]
        if PureWindowsPath(name).suffix.casefold() not in _SUFFIXES or name in ('.', '..'):
            continue
        same_dir = (source.parent / name).as_posix().casefold()
        root_name = name.casefold()
        if same_dir in relative_files:
            candidates = [relative_files[same_dir]]
        elif root_name in relative_files:
            candidates = [relative_files[root_name]]
        else:
            candidates = by_name.get(root_name, [])
        refs.append({'line': number, 'name': name, 'candidates': candidates,
                     'status': 'candidate' if len(candidates) == 1 else 'ambiguous' if candidates else 'missing'})
    return refs


def _script_record(path, source, relative_files, by_name):
    record = {'source': source.as_posix(), 'executable': False}
    try:
        text = _source_text(path)
        record['text_sha256_utf8'] = sha256(text.encode('utf-8')).hexdigest()
        lines, counted = _script_lines(text)
    except (OSError, ValueError) as exc:
        return {**record, 'status': 'parse_error', 'error': str(exc)}
    counts = Counter()
    literal_sites = []
    segments = _point_segments(lines)
    point_count = sum(len(segment['points']) for segment in segments)
    confirmed_lines = {point['line'] for segment in segments for point in segment['points']}
    loose_points = []
    for number, line in enumerate(lines, 1):
        # Mask quoted values before searching. Never copy arbitrary argument text.
        masked = _STRING.sub(lambda m: ' ' * len(m[0]), line)
        counts.update(match[0].strip() for match in _CALL.finditer(masked))
        for match in _LITERAL.finditer(masked):
            value = float(match[2]) if '.' in match[2] else int(match[2])
            literal_sites.append({'line': number, 'column': match.start() + 1,
                                  'name': match[1], 'value': value})
        if number not in confirmed_lines:
            for point in _POINT_CALL.finditer(masked):
                if point.start() and (masked[point.start() - 1].isalnum() or masked[point.start() - 1] in '_.'):
                    continue
                position = tuple(float(value) for value in point.groups()[:3])
                flag = int(point[4])
                if all(_number(value) for value in position) and _node_id(flag):
                    loose_points.append({'line': number, 'column': point.start() + 1,
                                         'position': position, 'flag': flag})
    graph = None
    error = None
    if counted['mi_loadGraphStr']:
        try:
            graph = _graph_data(lines, counted)
        except ValueError as exc:
            error = str(exc)
    unmatched = counted['mi_addPoint'] - point_count
    reasons = ['control_flow_not_translated']
    if segments or graph:
        reasons.append('geometry_not_validated')
        if graph is None or graph['map_id'] is None:
            reasons.append('map_not_bound')
    if unmatched:
        reasons.append('unmatched_coordinate_sites')
    if any(p['flag'] for segment in segments for p in segment['points']) or (
            graph and any(edge['act'] for edge in graph['edges'])):
        reasons.append('route_actions_require_mapping')
    refs = _child_refs(lines, source, relative_files, by_name)
    if counts['mi_run']:
        reasons.append('child_scripts_not_translated')
    return {**record, 'status': 'route_data' if segments or graph else 'source_reference',
            'segments': segments, 'coordinate_points': point_count,
            'unmatched_point_references': unmatched, 'loose_literal_points': loose_points,
            'unresolved_point_references': max(0, unmatched - len(loose_points)),
            'graph': graph, 'graph_error': error,
            'call_names': dict(sorted(counts.items())), 'literal_sites': literal_sites,
            'dependency_candidates': refs, 'pending': reasons}


def build_catalog(directory: Path):
    root = directory.resolve(strict=True)
    if not root.is_dir():
        raise ValueError('输入应为 ZeusTool 跑图脚本目录。')
    paths = sorted((p for p in root.rglob('*') if p.suffix.casefold() in _SUFFIXES
                    and p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root)),
                   key=lambda p: (p.relative_to(root).as_posix().casefold(), p.as_posix()))
    relative_files = {}
    by_name = {}
    for path in paths:
        name = path.relative_to(root).as_posix()
        if name.casefold() in relative_files:
            raise ValueError(f'源目录有大小写重名：{name}')
        relative_files[name.casefold()] = name
        by_name.setdefault(path.name.casefold(), []).append(name)
    records = [_script_record(path, path.relative_to(root), relative_files, by_name) for path in paths]
    return {'format': 'macroflow-zeustool-migration-catalog-v1', 'executable': False,
            'summary': {'source_files': len(records), 'status': dict(Counter(r['status'] for r in records)),
                        'coordinate_segments': sum(len(r.get('segments', [])) for r in records),
                        'coordinate_points': sum(r.get('coordinate_points', 0) for r in records),
                        'unmatched_point_references': sum(r.get('unmatched_point_references', 0) for r in records),
                        'loose_literal_points': sum(len(r.get('loose_literal_points', [])) for r in records),
                        'unresolved_point_references': sum(r.get('unresolved_point_references', 0) for r in records),
                        'graphs': sum(r.get('graph') is not None for r in records), 'runnable': 0},
            'scripts': records}


def export_catalog(source: Path, output: Path):
    # Write only to a new destination outside the input tree. Never overwrite a source.
    source = source.resolve(strict=True)
    output = output.absolute()
    if output.resolve().is_relative_to(source):
        raise ValueError('迁移目录必须在源脚本目录之外。')
    catalog = build_catalog(source)
    with output.open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(catalog, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    return catalog['summary']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='ZeusTool 自动跑图目录')
    parser.add_argument('output', type=Path, help='源目录之外的新 JSON 文件')
    args = parser.parse_args(argv)
    try:
        summary = export_catalog(args.source, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(2, f'ZeusTool 迁移导出失败：{exc}\n')
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
