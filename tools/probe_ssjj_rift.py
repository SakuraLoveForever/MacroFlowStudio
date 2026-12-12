"""Read Rift prerequisites and exit markers from an existing battle process."""
import argparse
import json
import math
import shutil
import struct
import sys
import time

import psutil

from macroflow.core.storage import BASE_DIR
from macroflow.execution.memory_plugin import plugin
from macroflow.execution.ssjj_rift_catalog import DRAGON_MAP_IDS, STAGE_PRIORITY
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute, OffMeshStart, plan_path

_STAR_PROGRESS = ('numInfectCurrent', 'numInfectTotal', 'numInfectExit',
                  'numTargetCurrent', 'numTargetTotal', 'topTipsId', 'topTipsTime')
_DRAGON_TIPS = {-141011: 'chests', -141013: 'collector_hp', -141014: 'charge',
                -141015: 'hold_progress', -141016: 'escape_ready', -141018: 'collector_broken'}
_DRAGON_OBJECTIVES = {f'GUOFENG_BAOXIANG_LV{level}' for level in range(1, 5)}
_STAR_OBJECTIVES = {f'STAR_WALKER_{level}' for level in ('GREEN', 'BLUE', 'GOLD')}


def _star_progress(reader, component_map, entities):
    for entity in entities:
        component = component_map(reader, entity).get('RpgStarWalkerComponent')
        if component:
            fields = [reader.field(component, name) for name in _STAR_PROGRESS]

            def read():
                return [struct.unpack('<i', reader.read(address, 4))[0] for address in fields]

            values = read()
            if values != read():
                raise plugin.SnapshotChanged('星际漫游进度在读取时变化')
            return dict(zip(_STAR_PROGRESS, values))
    return None


def _dragon_progress(reader, component_map, entities):
    progress = {}
    for entity in entities:
        component = component_map(reader, entity).get('GameTipsShowComponent')
        if not component:
            continue
        tip_slot = reader.field(component, 'TipsEvent')
        tips = reader.ptr(tip_slot)
        if not tips:
            continue
        version_slot = reader.field(tips, '_version')
        version = reader.u32(version_slot)
        size = reader.u32(reader.field(tips, '_size'))
        if not size:
            continue
        items = reader.ptr(reader.field(tips, '_items'))
        if not items or size > min(1024, reader.ptr(items + 24)):
            raise plugin.SnapshotChanged('龙岭迷窟进度事件队列在读取时变化')
        for (item,) in struct.iter_unpack('<Q', reader.read(items + 32, size * 8)):
            if not item:
                continue
            code = struct.unpack('<i', reader.read(reader.field(item, '_typeId'), 4))[0]
            if code in _DRAGON_TIPS:
                progress[_DRAGON_TIPS[code]] = {
                    'show': reader.nullable(item, '_show', '<?', required=False),
                    **{f'time{i}': reader.nullable(item, f'_time{i}', '<i', required=False)
                       for i in range(1, 5)},
                }
        if reader.ptr(tip_slot) != tips or reader.u32(version_slot) != version:
            raise plugin.SnapshotChanged('龙岭迷窟进度事件队列在读取时变化')
    return progress or None  # An empty transient queue is not zero progress.


def _scene_objectives(reader, shared, dragon, component_map, context_entities):
    names = _DRAGON_OBJECTIVES if dragon else _STAR_OBJECTIVES
    encoded = {name.encode('utf-16-le'): name for name in names}
    lengths = {len(name) for name in names}
    entities, check = context_entities(reader, shared, 'sceneObject')
    markers, matched = set(), set()

    def position(data):
        return tuple(reader.nullable(data, axis, '<f', required=False) for axis in ('_x', '_y', '_z'))

    for entity in entities:
        enabled = reader.field(entity, '_isEnabled')
        if reader.read(enabled, 1) != b'\x01':
            continue
        components = component_map(reader, entity)
        move = components.get('MoveObjectComponent')
        if move is None or 'DestroyComponent' in components:
            continue
        current = reader.field(move, 'Current')
        data = reader.ptr(current)
        if not data:
            continue
        name_slot = reader.field(data, '_name')
        name = reader.ptr(name_slot)
        size = reader.u32(name + 16) if name else 0
        if size not in lengths or (label := encoded.get(reader.read(name + 20, size * 2))) is None:
            continue
        coords = position(data)
        if any(value is None or not math.isfinite(value) or abs(value) >= 1e8 for value in coords):
            continue
        components = component_map(reader, entity)
        if (position(data) != coords or reader.ptr(current) != data or reader.ptr(name_slot) != name
                or reader.read(enabled, 1) != b'\x01' or 'DestroyComponent' in components
                or components.get('MoveObjectComponent') != move):
            raise plugin.SnapshotChanged('任务标记在读取时变化')
        markers.add((label, coords))
        matched.add(entity)
    check(matched)
    return sorted(markers)


def _walk_plan(reader, process, map_id, exits, read_markers, read_objectives):
    kind = 'exit' if exits else 'objective'
    result = {'kind': kind}
    if not process.is_running():
        return dict(result, status='stale', reason='原战斗进程已退出')
    pose = reader.snapshot_stable()
    if pose.map_id != map_id:
        return dict(result, status='stale', reason='地图已变化')
    if pose.dead or not pose.on_ground:
        return dict(result, status='waiting', reason='角色尚未存活并落地')
    objectives = read_objectives() if kind == 'objective' else []
    targets = tuple(sorted({point for _, point in objectives})) if objectives else exits
    if not targets:
        return dict(result, status='waiting', reason='尚未读取到当前章节的任务标记')
    if len(targets) > 64:
        return dict(result, status='unavailable', reason='本局目标超过单次寻路上限')

    node = shutil.which('node')
    query = BASE_DIR / 'tools/ssjj_navmesh/query.mjs'
    mesh = BASE_DIR / '.deps/ssjj-navmesh' / f'{map_id}.navmesh'
    if not node or not query.is_file() or not mesh.is_file():
        return dict(result, status='unavailable', reason='缺少 Node.js 或本地导航数据')
    geometry_root = BASE_DIR / '研究/SSJJ-map-analysis/output/maps' / f'maps_map{map_id}'
    geometry = [path.parent for path in geometry_root.glob('*/geometry.json')]
    started = time.perf_counter()
    try:
        points, target = plan_path(node, query, mesh, pose.position, targets,
                                   checkpoint=lambda: None, grounded_start=True,
                                   geometry_folder=geometry[0] if len(geometry) == 1 else None)
    except OffMeshStart:
        return dict(result, status='unreachable', reason='当前位置没有经校验的同层网格接入路线')
    except NoCompleteRoute:
        return dict(result, status='unreachable', reason='没有经校验的完整步行路线')
    except (RuntimeError, OSError, ValueError) as exc:
        return dict(result, status='unavailable', reason=str(exc))
    result['elapsed_ms'] = round((time.perf_counter() - started) * 1000, 1)

    if not process.is_running():
        return dict(result, status='stale', reason='原战斗进程已退出')
    current_map, current_exits = read_markers()
    if current_map != map_id:
        return dict(result, status='stale', reason='地图已变化')
    marker = None
    if kind == 'objective':
        selected = {objective for objective in objectives if objective[1] == target}
        present = sorted(selected.intersection(read_objectives())) if not current_exits else []
        if not present:
            return dict(result, status='stale', reason='任务标记或撤离状态已变化')
        marker = present[0][0]
    elif target not in current_exits:
        return dict(result, status='stale', reason='撤离点已变化')
    current = reader.snapshot_stable()
    if (current.map_id != map_id or current.dead or not current.on_ground
            or math.dist(current.position, pose.position) > 35 or not process.is_running()):
        return dict(result, status='stale', reason='算路期间战斗进程、地图或角色状态已变化')
    return dict(result, status='planned', marker=marker, target=target, route_end=points[-1], waypoints=len(points),
                distance=round(sum(math.dist(a, b) for a, b in zip(points, points[1:])), 1))


def snapshot(reader, *, process=None):
    from ssjj_memory_plugin.ssjj_pve import component_map, context_entities

    map_id = reader.map_id()
    if map_id not in STAGE_PRIORITY:
        raise RuntimeError(f'当前对局地图 {map_id} 不属于这两个次元裂隙章节')
    dragon = map_id in DRAGON_MAP_IDS
    read_markers = reader.read_dragon_rift_exits if dragon else reader.read_rift_exits
    marker_map, exits = read_markers()
    shared_slot = reader.static(reader.contexts) + reader.fields(reader.contexts)['_sharedInstance']
    shared = reader.ptr(shared_slot)
    entities, check = context_entities(reader, shared, 'message' if dragon else 'gameRule')
    read_progress = _dragon_progress if dragon else _star_progress
    progress = read_progress(reader, component_map, entities)
    check()
    if marker_map != map_id or reader.map_id() != map_id or reader.ptr(shared_slot) != shared:
        raise plugin.SnapshotChanged('地图在读取时变化')
    result = {'map_id': map_id, 'chapter': '龙岭迷窟' if dragon else '星际漫游',
              'exit_open': bool(exits), 'exits': exits, 'progress': progress}
    if process is not None:
        result['walk_plan'] = _walk_plan(reader, process, map_id, exits, read_markers,
            lambda: _scene_objectives(reader, shared, dragon, component_map, context_entities))
        if reader.ptr(shared_slot) != shared:
            raise plugin.SnapshotChanged('战斗上下文在算路时变化')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--plan', action='store_true', help='只读规划通往已发布任务标记或撤离点的步行路线')
    args = parser.parse_args()
    if not 1 <= args.samples <= 60:
        parser.error('--samples 必须在 1..60 之间')
    valid = 0
    try:
        with plugin.SSJJReader() as reader:
            process = psutil.Process(reader.pid) if args.plan else None
            for i in range(args.samples):
                try:
                    print(json.dumps(snapshot(reader, process=process), ensure_ascii=False, allow_nan=False), flush=True)
                    valid += 1
                except (RuntimeError, OSError, KeyError) as exc:
                    print(json.dumps({'error': str(exc)}, ensure_ascii=False), flush=True)
                if i + 1 < args.samples:
                    time.sleep(.25)
    except (RuntimeError, OSError, KeyError, psutil.Error) as exc:
        parser.exit(1, f'无法读取现有战斗进程：{exc}\n')
    return 0 if valid else 1


if __name__ == '__main__':
    sys.exit(main())
