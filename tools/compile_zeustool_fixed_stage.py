"""Compile a bounded, map-checked ZeusTool fixed-fire stage into native Studio rows."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import re
import shutil

from macroflow.core.models import MacroScript
from macroflow.core.storage import BASE_DIR
from macroflow.execution.ssjj_navigation_resources import navigation_resources
from macroflow.execution.ssjj_rift_navigation import _NavmeshWorker
from macroflow.execution.zeustool_routes import _DECIMAL, _point_segments, _script_lines, _source_text
from macroflow.script_code import action, wait
from macroflow.script_render import render_action_plan
from macroflow.services.actions import validate_action


_GUARD = 'scripts/python/_zeustool_require_pve_battle.py'
_TRIPLE = rf'\(\s*({_DECIMAL})\s*,\s*({_DECIMAL})\s*,\s*({_DECIMAL})\s*\)\s*;?'
_GOTO = re.compile(r'mi_goto\s*' + _TRIPLE, re.ASCII)
_SHOT = re.compile(r'mi_attackTo\s*' + _TRIPLE, re.ASCII)
_SLEEP = re.compile(r'sleep\s*\(\s*([0-9]{1,8})\s*\)\s*;?', re.ASCII)
_STOP = re.compile(r'mi_stopAttack\s*\(\s*\)\s*;?', re.ASCII)
_DIST = re.compile(rf'localdist=math\.sqrt\(\(x-({_DECIMAL})\)\^2\+\(y-({_DECIMAL})\)\^2\)', re.ASCII)
_DISTANCE_BREAK = re.compile(r'ifdist<([0-9]{1,2})thenbreakend', re.ASCII)


def _point(match):
    result = tuple(float(value) for value in match.groups())
    if any(abs(axis) >= 1e8 or not math.isfinite(axis) for axis in result):
        raise ValueError('源攻击或站位坐标超出范围。')
    return result


def _optional_delay(row, *, bound=120_000):
    if row is None or (match := _SLEEP.fullmatch(row)) is None:
        return None
    delay = int(match[1])
    if delay > bound:
        raise ValueError('源等待超出独立分段的支持范围。')
    return delay


def _confirm_waited_destination(context, origin):
    # Recognize the observed literal XY arrival loop, not arbitrary Lua conditionals.
    flat = [re.sub(r'\s+', '', row) for row in context]
    if len(flat) != 6 or flat[:2] != ['whilemi_isRunning()do', 'localx,y,z=mi_getPos()'] or flat[-1] != 'end':
        return False
    dist = _DIST.fullmatch(flat[2])
    border = _DISTANCE_BREAK.fullmatch(flat[3])
    poll = _optional_delay(context[4])
    return (dist is not None and tuple(map(float, dist.groups())) == tuple(origin[:2])
            and border is not None and 0 < int(border[1]) <= 60 and poll is not None and 0 < poll <= 1000)


def inspect_fixed_stage(path: Path, attack_line: int):
    """Read a literal target plus a supported immediate standby and stop sequence."""
    lines, _ = _script_lines(_source_text(path))
    numbered = [(i, line) for i, line in enumerate(lines, 1) if line]
    slots = {line: index for index, (line, _) in enumerate(numbered)}
    idx = slots.get(attack_line)
    if idx is None or (shot := _SHOT.fullmatch(numbered[idx][1])) is None:
        raise ValueError('指定行不是三个字面量坐标的定点攻击。')
    if idx + 2 >= len(numbered) or _STOP.fullmatch(numbered[idx + 2][1]) is None:
        raise ValueError('定点攻击之后没有紧邻的定时与停止动作。')
    duration = _optional_delay(numbered[idx + 1][1], bound=60_000)
    if duration is None or duration < 50:
        raise ValueError('原攻击没有可等价迁移的 50–60000 ms 时长。')
    after = _optional_delay(numbered[idx + 3][1] if idx + 3 < len(numbered) else None) or 0
    before = _optional_delay(numbered[idx - 1][1] if idx else None)
    anchor = idx - (2 if before is not None else 1)
    if anchor >= 0 and (goto := _GOTO.fullmatch(numbered[anchor][1])) is not None:
        origin = _point(goto)
        origin_line = numbered[anchor][0]
    else:
        origin = None
        for segment in reversed(_point_segments(lines)):
            start_line = segment['start_line']
            if start_line >= attack_line:
                continue
            point = segment['points'][-1]
            context = [row for _, row in numbered[slots[start_line] + 1:anchor + 1]]
            if point['flag'] == 0 and _confirm_waited_destination(context, point['position']):
                origin = tuple(point['position'])
                origin_line = point['line']
            break
        if origin is None:
            raise ValueError('没有紧邻的字面量到点动作或明确的到站等待分支，未转换。')
    return {'origin': origin, 'origin_line': origin_line, 'target': _point(shot),
            'attack_line': attack_line, 'pre_wait_ms': before or 0,
            'duration_ms': duration, 'post_wait_ms': after}


def _validate_stand(map_id, origin):
    resources = navigation_resources(map_id)
    node = shutil.which('node')
    if not node:
        raise RuntimeError('本地路线校验需要 Node.js。')
    x, y, z = origin
    request = {'routePoint': (x, y), 'heightRange': [z - 12, z + 12],
               'geometryFolder': str(resources['folder'])}
    query = BASE_DIR / 'tools/ssjj_navmesh/query.mjs'
    with closing(_NavmeshWorker(node, query, resources['mesh'])) as worker:
        reply = worker.request(request, lambda: None, timeout=5)
    valid = [point for point in reply.get('candidates', []) if math.dist(point[:2], (x, y)) < 2
             and abs(point[2] - z) <= 12]
    if len(valid) != 1:
        raise ValueError(f'地图 {map_id} 没有唯一同层站位，未生成脚本。')
    return [round(value, 2) for value in valid[0]], resources['spec']['map_version']


def compile_fixed_stage(source: Path, output: Path, *, attack_line: int, map_id: int, category: str):
    if type(map_id) is not int or map_id <= 0 or category not in ('challenge', 'mainline'):
        raise ValueError('请提供已核对的地图编号和主线/挑战类别。')
    if output.suffix.casefold() != '.py':
        raise ValueError('输出必须是新的 .py 脚本。')
    stage = inspect_fixed_stage(source, attack_line)
    origin, version = _validate_stand(map_id, stage['origin'])
    actions = [action('python_script', path=_GUARD)]
    if stage['pre_wait_ms']:
        actions.append(wait(stage['pre_wait_ms']))
    actions.append(action('ssjj_aim', fire_mode='hold', hold_until_settle=False,
                          map_id=map_id, required_origin=origin, fixed_target=list(stage['target']),
                          fixed_duration_ms=stage['duration_ms']))
    if stage['post_wait_ms']:
        actions.append(wait(stage['post_wait_ms']))
    if errors := [error for row in actions for error in validate_action(row)]:
        raise ValueError('；'.join(errors))
    plan = MacroScript(name=output.stem, actions=actions, settings={'category': category},
                       description='ZeusTool 独立定点攻击段；先到已校验站位，未移植前后关卡流程。')
    rendered = render_action_plan(plan, output)
    with output.open('xb') as stream:
        stream.write(rendered)
    return {**stage, 'map_id': map_id, 'map_version': version, 'stand': origin,
            'actions': len(actions), 'output': str(output)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--line', type=int, required=True, help='源 mi_attackTo 的行号')
    parser.add_argument('--map-id', type=int, required=True, help='已从关卡或队列核实的地图号')
    parser.add_argument('--category', choices=('mainline', 'challenge'), required=True)
    args = parser.parse_args(argv)
    try:
        report = compile_fixed_stage(args.source, args.output, attack_line=args.line,
                                     map_id=args.map_id, category=args.category)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(2, f'定点攻击转换失败：{exc}\n')
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
