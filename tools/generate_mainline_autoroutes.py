"""Generate native mainline scripts only after offline source-route planning succeeds.

Run with the same .deps/src PYTHONPATH as run.bat. No game or UI is started.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from macroflow.core import storage
from macroflow.execution.adventure_rooms import load_catalog
from macroflow.execution.ssjj_navigation_planner import (
    RecordedGraphSections, load_navigation_graph, navigation_query,
)
from macroflow.execution.ssjj_node_route import NodeRoute
from macroflow.execution.ssjj_room_catalog import (
    adventure_difficulty_choices, adventure_difficulty_selection, room_entry,
)
from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source


@dataclass(frozen=True)
class PlannedScript:
    """Source stays in memory until the caller chooses an installation directory."""

    path: Path
    source: str
    mode: str
    map_id: int
    difficulty: str


def _difficulty(mode, preferred):
    choices = adventure_difficulty_choices(mode)
    for candidate in (preferred, '专家', '普通'):
        if candidate in choices:
            adventure_difficulty_selection(mode, candidate)
            return candidate
    raise ValueError('该主线关卡没有可用的默认、专家或普通难度。')


def plan_mainline_autoroutes(settings):
    """Return eligible in-memory scripts and a secret-free per-stage report.

    Partial recordings, unsupported actions and failed native walking plans are
    excluded, not converted to straight lines or silently truncated.
    """
    defaults = get_defaults(settings)
    planned, report = [], []
    for chapter in load_catalog()['chapters']:
        if chapter['map_type'] not in (1, 27):
            continue
        for level_id in dict.fromkeys(chapter['level_ids']):
            mode = str(level_id)
            entry = room_entry('adventure', mode)
            row = {'mode': mode, 'chapter': chapter['name'], 'map_id': None,
                   'stage': entry.choice_label if entry else mode}
            report.append(row)
            if entry is None or entry.transport != 'rpg':
                row.update(status='missing_stage', reason='冒险目录没有对应的主线关卡。')
                continue
            row['map_id'] = entry.map_id
            try:
                graph = load_navigation_graph(entry.map_id)
            except (OSError, ValueError) as exc:
                row.update(status='invalid_graph', reason=str(exc))
                continue
            if graph is None:
                row.update(status='no_graph', reason='没有可用的源路网。')
                continue
            if isinstance(graph, RecordedGraphSections):
                row.update(status='partial_graph', reason='源路网仅包含局部录制片段。')
                continue
            try:
                route = NodeRoute.source(graph, None, algorithm=defaults['navigation']['algorithm'])
                points = route.ordered_points()
            except ValueError as exc:
                row.update(status='unsupported_route', reason=str(exc))
                continue
            try:
                start = points[0]
                with navigation_query(entry.map_id, lambda: None) as query:
                    for goal in points:
                        leg = route.plan(entry.map_id, start, goal, query)
                        start = leg[-1]
                        if getattr(leg, 'terminal', False):
                            break
            except (OSError, RuntimeError, ValueError) as exc:
                row.update(status='planning_failed', reason=str(exc))
                continue
            script = deepcopy(defaults['script'])
            script['USE_CUSTOM_NAVIGATION'] = False
            script['ROOM_DIFFICULTY'] = _difficulty(mode, script['ROOM_DIFFICULTY'])
            navigation = deepcopy(defaults['navigation'])
            for key in ('route_drafts', 'custom_route'):
                navigation.pop(key, None)
            navigation['attack_on_route'] = True
            navigation['attack_at_goal'] = True
            source = render_autoroute_source(mode, script, navigation)
            prefix = '新纪主线 ' if chapter['map_type'] == 27 else ''
            label = entry.choice_label
            if not label.startswith(chapter['name']):
                label = f'{chapter["name"]} {label}'
            path = Path(chapter['name']) / f'{prefix}{label} 自动跑图.py'
            compile(source, str(path), 'exec')
            planned.append(PlannedScript(path, source, mode, entry.map_id, script['ROOM_DIFFICULTY']))
            row.update(status='ready', path=path.as_posix(), difficulty=script['ROOM_DIFFICULTY'],
                       ordered_points=len(points))
    return planned, report


def install_scripts(output, planned):
    """Write only new files; an existing script is never overwritten."""
    output = Path(output)
    results = []
    for item in planned:
        path = output / item.path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open('x', encoding='utf-8', newline='\n') as stream:
                stream.write(item.source)
        except FileExistsError:
            results.append({'path': path.as_posix(), 'status': 'existing'})
            continue
        data = path.read_bytes()
        results.append({'path': path.as_posix(), 'status': 'generated', 'bytes': len(data),
                        'sha256': hashlib.sha256(data).hexdigest(),
                        'first_line': data.splitlines()[0].decode('utf-8')})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True,
                        help='Destination root; use a staging directory for review first.')
    parser.add_argument('--report', type=Path, required=True,
                        help='New JSON report; never includes script constants or credentials.')
    args = parser.parse_args()
    # Reserve the report before installing any files, without overwriting evidence.
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open('x', encoding='utf-8', newline='\n') as stream:
        planned, stages = plan_mainline_autoroutes(storage.load_app_settings())
        result = {'stages': stages, 'files': install_scripts(args.output, planned)}
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    data = args.report.read_bytes()
    print(f'{len(planned)} eligible stages; report {args.report} '
          f'({len(data)} bytes, SHA-256 {hashlib.sha256(data).hexdigest()})')


if __name__ == '__main__':
    main()
