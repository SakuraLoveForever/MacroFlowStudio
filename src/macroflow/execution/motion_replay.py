"""Evaluate recorded game positions and aim decisions without live input."""

import json
from pathlib import Path
from types import SimpleNamespace

from macroflow.core.run_diagnostics import run_step

from .motion_geometry import (
    aim_error,
    aim_target_point,
    navigation_arrived,
    require_navigation_algorithm,
    select_target,
    steering,
)
from .ssjj_battle_replay import load_battle_replay


def _vector(values, size, label):
    if (not isinstance(values, (list, tuple)) or len(values) != size
            or not all(type(value) in (int, float) and -1e8 < value < 1e8 for value in values)):
        raise ValueError(f'{label}需要 {size} 个有效数值')
    return tuple(values)


def _read_navigation(path):
    record = load_battle_replay(Path(path))
    if not record:
        raise ValueError(f'战斗回放不可读取或格式无效：{path}')
    return record


def _navigation_report(record, target, algorithm):
    target = _vector(target, 3, '导航目标')
    require_navigation_algorithm(algorithm)
    samples = []
    for elapsed, position, yaw, gap in record['replay']:
        distance, yaw_error = steering(SimpleNamespace(position=position, yaw=yaw), target)
        samples.append({'elapsed_seconds': elapsed, 'position': position, 'yaw': yaw, 'gap': gap,
                        'distance': distance, 'yaw_error': yaw_error,
                        'arrived': navigation_arrived(position, target, algorithm=algorithm)})
    return {'map_id': record['map_id'], 'target': target, 'algorithm': algorithm, 'samples': samples}


def replay_navigation(record_path, target, *, algorithm='astar', on_step=None):
    """Evaluate each recorded sample against a fixed XYZ target in file order."""
    record = run_step(on_step, 'input', _read_navigation, record_path)
    return run_step(on_step, 'navigation', _navigation_report, record, target, algorithm)


def _read_aim(path):
    with Path(path).open(encoding='utf-8-sig') as source:
        record = json.load(source)
    if not isinstance(record, dict) or not isinstance(record.get('frames'), list):
        raise ValueError('瞄准回放需要 frames 数组')
    target_point = record.get('target_point', 'feet')
    if target_point not in ('feet', 'center', 'head'):
        raise ValueError('瞄准位置无效')
    return record['frames'], target_point


def _candidate(value, label):
    if (not isinstance(value, dict) or type(value.get('identity')) is not int
            or type(value.get('boss')) is not bool):
        raise ValueError(f'{label}候选目标需要整数 identity 和布尔 boss')
    feet = value.get('feet')
    center = value.get('center')
    return SimpleNamespace(identity=value['identity'], boss=value['boss'],
                           feet=_vector(feet, 3, f'{label}候选目标脚部') if feet is not None else None,
                           center=_vector(center, 3, f'{label}候选目标身体') if center is not None else None)


def _aim_report(frames, target_point):
    rows = []
    for index, frame in enumerate(frames, 1):
        label = f'第 {index} 帧'
        if not isinstance(frame, dict) or not isinstance(frame.get('candidates'), list):
            raise ValueError(f'{label}需要 candidates 数组')
        camera = _vector(frame.get('camera'), 3, f'{label}相机坐标')
        angles = _vector(frame.get('angles'), 2, f'{label}相机角度')
        target = select_target([_candidate(value, label) for value in frame['candidates']], camera)
        point = aim_target_point(target, target_point) if target else None
        rows.append({'identity': target.identity if target else None,
                     'angular_error': aim_error(camera, angles, point) if point is not None else None})
    return {'target_point': target_point, 'frames': rows}


def replay_aim(record_path, *, on_step=None):
    """Replay selection and angular error over caller-provided game snapshots."""
    frames, target_point = run_step(on_step, 'input', _read_aim, record_path)
    return run_step(on_step, 'aim', _aim_report, frames, target_point)
