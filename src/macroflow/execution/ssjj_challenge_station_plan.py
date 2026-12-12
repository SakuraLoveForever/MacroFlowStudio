"""Save an editable numbered route and resolve its stations for the challenge runner."""
from copy import deepcopy
import json
import math
from pathlib import Path

from macroflow.core import storage

from .ssjj_numbered_route import numbered_route_from_data


def _course(name):
    from .ssjj_challenge_course import load_course

    return load_course(name)


def _path(name, map_id):
    return storage.BASE_DIR / 'scripts' / 'python' / 'ssjj_numbered_routes' / f'challenge-{map_id}-{name}.json'


def seed_station_document(course):
    """Expose the stops of the installed map route as editable numbered stations."""
    plan = _course(course)
    document = {'map_id': plan['map_id'], 'points': [], 'targets': {}, 'stations': []}
    for number, phase in enumerate(plan['phases'], 1):
        end = phase['points'][-1]
        x, y, z = end['position']
        document['points'].append({'number': number, 'position': [x, y, end.get('standing_z', z)]})
        tasks = []
        if phase.get('wait_ms'):
            tasks.append({'type': 'clear', 'no_mobs_seconds': 3})
        if fire := phase.get('fire'):
            target = f'#{number} 射击目标'
            document['targets'][target] = fire['position']
            tasks.append({'type': 'red_door', 'target': target})
        document['stations'].append({'number': number, 'phase_index': number - 1, 'tasks': tasks})
    document['stations'][-1]['tasks'].append({'type': 'boss'})
    return document


def _seconds(task, name, default, upper=math.inf):
    value = task.get(name, default)
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= upper:
        raise ValueError('到点任务时长超出范围。')
    return value


def _compile_task(task, route):
    if not isinstance(task, dict):
        raise ValueError('到点任务格式无效。')
    kind = task.get('type')
    if kind not in ('red_door', 'clear', 'boss'):
        raise ValueError('未知到点任务。')
    compiled = {'type': kind, 'timeout_seconds': _seconds(task, 'timeout_seconds', 300, 3600)}
    if kind == 'red_door':
        target = task.get('target')
        if not isinstance(target, str):
            raise ValueError('请在小地图选择红门射击目标。')
        compiled['target'] = route.target(target)
    elif kind == 'clear':
        compiled['no_mobs_seconds'] = _seconds(task, 'no_mobs_seconds', 3)
        if 'timeout_seconds' not in task:
            compiled['timeout_seconds'] += compiled['no_mobs_seconds']
        if 'wave' in task:
            wave = task['wave']
            if type(wave) is not int or wave <= 0:
                raise ValueError('波次须为正整数。')
            compiled['wave'] = wave
    else:
        enabled = task.get('boost_enabled', False)
        if type(enabled) is not bool:
            raise ValueError('拉加成开关格式无效。')
        if enabled:
            script = task.get('before_script')
            if not isinstance(script, str) or not script.strip() or Path(script).suffix.casefold() != '.py':
                raise ValueError('勾选拉加成后请选择加成脚本。')
            compiled['before_script'] = script
    return compiled


def compile_station_document(course, document):
    base = _course(course)
    route = numbered_route_from_data(document, map_id=base['map_id'], ordered_numbers=False, max_points=None)
    rows = document.get('stations')
    if not isinstance(rows, list) or not rows:
        raise ValueError('至少添加一个编号站点。')
    order = tuple(route.points)
    placements = {number: index for index, number in enumerate(order)}
    stations, previous, previous_phase = [], -1, None
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('tasks', []), list):
            raise ValueError('编号站点或到点任务格式无效。')
        number = row.get('number')
        point = route.point(number)
        index_in_route = placements[number]
        if index_in_route <= previous:
            raise ValueError('编号站点须按点位排列顺序且每个站点只出现一次。')
        required = [route.points[item] for item in order[previous + 1:index_in_route] if item in route.required]
        tasks = [_compile_task(task, route) for task in row.get('tasks', [])]
        kinds = [task['type'] for task in tasks]
        if kinds.count('red_door') > 1:
            raise ValueError('每个编号站点只能绑定一道红门。')
        if 'boss' in kinds and (len(stations) != len(rows) - 1 or kinds.count('boss') != 1 or kinds[-1] != 'boss'):
            raise ValueError('Boss 战须放在最后一个站点的最后一个任务。')
        mode = 'walk'
        phase = {'mode': mode, 'points': [{'position': list(x)} for x in (*required, point)]}
        source_phase = None
        if 'phase_index' in row:
            index = row['phase_index']
            if type(index) is not int or not 0 <= index < len(base['phases']):
                raise ValueError('原始路线段编号无效。')
            original = base['phases'][index]
            end = original['points'][-1]
            x, y, z = end['position']
            if point == (round(x, 2), round(y, 2), round(end.get('standing_z', z), 2)):
                source_phase = index
                adjacent = previous_phase == index - 1 or index == 0 and not stations
                if adjacent and not required:
                    phase = deepcopy({key: value for key, value in original.items() if key not in ('wait_ms', 'fire')})
                    mode = phase['mode']
        stations.append({'number': number, 'position': point, 'mode': mode, 'phase': phase, 'tasks': tasks})
        previous = index_in_route
        previous_phase = source_phase
    return {'map_id': route.map_id, 'stations': stations}


def preview_station_legs(course, document):
    """Resolve each adjacent stop with the same planning geometry used at execution."""
    from .ssjj_navigation_planner import _checked_leg, navigation_query

    plan = compile_station_document(course, document)
    legs = []
    map_id = plan['map_id']
    with navigation_query(map_id, lambda: None) as query:
        for start, end in zip(plan['stations'], plan['stations'][1:]):
            phase = end['phase']
            points = [start['position']]
            error = ''
            try:
                for record in phase['points']:
                    x, y, z = record['position']
                    target = x, y, record.get('standing_z', z)
                    if phase['mode'] == 'authored' and record.get('transition') != 'planned_drop':
                        if entry := record.get('transition_entry'):
                            points.append(tuple(entry))
                        points.append(target)
                    else:
                        points.extend(_checked_leg(query, map_id, points[-1], target, algorithm='astar')[1:])
            except RuntimeError as exc:
                error = str(exc)
                points.clear()
            legs.append({'start': start['number'], 'end': end['number'], 'points': points, 'error': error})
    return legs


def load_station_document(course, *, map_id):
    if _course(course)['map_id'] != map_id:
        raise ValueError('编号路线与挑战地图不一致。')
    try:
        data = json.loads(_path(course, map_id).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    compile_station_document(course, data)
    return data


def save_station_document(course, document, *, map_id):
    if _course(course)['map_id'] != map_id:
        raise ValueError('编号路线与挑战地图不一致。')
    compile_station_document(course, document)
    path = _path(course, map_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    storage._write_json(path, document)
