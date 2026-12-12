"""Read ZeusTool screen presets as calibrated MacroFlow click actions."""

import json
from pathlib import Path

from macroflow.core.models import MacroScript, ensure_action_ids
from macroflow.core.storage import _write_json
from macroflow.core.action_catalog import action_defaults
from macroflow.core.action_parameters import SCREEN_SEQUENCES

from .zeustool_queue import _invalid_constant, _read_bytes, _unique_fields, _valid_label


_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1


def _int32(value) -> bool:
    return type(value) is int and _INT32_MIN <= value <= _INT32_MAX


def _position(record):
    x, y = record.get('x'), record.get('y')
    if not (_int32(x) and _int32(y)):
        raise ValueError('ZeusTool 预设的 x 和 y 必须是有符号 32 位整数。')
    return {'x': x, 'y': y}


def _read_presets(source: Path) -> dict:
    if source.suffix.lower() != '.json':
        raise ValueError('请选择 .json 屏幕预设文件。')
    raw = _read_bytes(source)
    try:
        try:
            decoded = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            decoded = raw.decode('gb18030')
        data = json.loads(decoded, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError('ZeusTool 屏幕预设不是有效的 JSON。') from exc
    if not isinstance(data, dict):
        raise ValueError('ZeusTool 屏幕预设必须是名称到预设的对象。')

    presets = {}
    for name, record in data.items():
        if not _valid_label(name) or not isinstance(record, dict):
            raise ValueError('ZeusTool 屏幕预设的名称或结构无效。')
        primary = _position(record)
        sequences = {}
        for sequence, steps in record.items():
            if sequence not in SCREEN_SEQUENCES:
                continue
            if not isinstance(steps, list):
                raise ValueError('ZeusTool 预设序列必须是坐标步骤列表。')
            points = []
            for step in steps:
                if not isinstance(step, dict) or step.keys() != {'x', 'y', 'd'}:
                    raise ValueError('ZeusTool 预设的坐标步骤必须包含 x、y 和 d。')
                value = step['d']
                if not _int32(value) or value < 0:
                    raise ValueError('ZeusTool 预设的 d 必须是非负 32 位整数。')
                points.append({**_position(step), 'source_d': value})
            sequences[sequence] = points
        presets[name] = (primary, sequences)
    return presets


def _project(points, frame):
    if len(frame) != 4 or not all(_int32(value) for value in frame):
        raise ValueError('--client-frame 需要四个有符号 32 位整数。')
    left, top, width, height = frame
    if width <= 0 or height <= 0:
        raise ValueError('客户区宽度和高度必须大于 0。')
    projected = []
    for number, point in enumerate(points, start=1):
        x, y = point['x'] - left, point['y'] - top
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f'序列第 {number} 个点超出指定的客户区。')
        projected.append({'x': x, 'y': y})
    return projected


def _click_actions(client_points, wait_ms):
    actions = []
    for index, point in enumerate(client_points):
        action = action_defaults('click')
        action.update(point, coordinate_space='client', delay_ms=wait_ms if index else 0)
        actions.append(action)
    return actions


def _export_script(source, output, name, client_points, wait_ms):
    if output.suffix.lower() != '.json':
        raise ValueError('导出的 MacroFlow 脚本必须使用 .json 后缀。')
    if output.resolve() == source.resolve() or (output.exists() and output.samefile(source)):
        raise ValueError('输出路径不能指向源文件。')
    if not client_points:
        raise ValueError('不能从空序列导出点击脚本。')

    actions = _click_actions(client_points, wait_ms)
    ensure_action_ids(actions)
    output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(output, MacroScript(name=name, actions=actions).to_dict())


def import_zeustool_screen(source: Path, *, preset: str | None = None, sequence: str | None = None,
                           client_frame: tuple[int, int, int, int] | None = None,
                           wait_ms: int | None = None, output: Path | None = None) -> dict:
    """Return selected preset data and optionally save explicitly calibrated client clicks."""
    if sequence is not None and preset is None:
        raise ValueError('--sequence 需要同时指定 --preset。')
    if client_frame is not None and sequence is None:
        raise ValueError('--client-frame 需要同时指定 --sequence。')
    if wait_ms is not None and output is None:
        raise ValueError('--wait-ms 只能与 --output 一起使用。')
    if output is not None:
        if client_frame is None:
            raise ValueError('导出前必须指定预设、序列和 --client-frame。')
        if not _int32(wait_ms) or wait_ms < 0:
            raise ValueError('导出前必须指定非负 32 位整数 --wait-ms。')

    presets = _read_presets(source)
    if preset is None:
        return {'preset_count': len(presets), 'presets': [
            {'name': name, 'primary': primary, 'sequences': {key: len(points) for key, points in groups.items()}}
            for name, (primary, groups) in presets.items()
        ]}
    if preset not in presets:
        raise ValueError('没有找到与 --preset 完全匹配的名称。')
    primary, groups = presets[preset]
    report = {'preset': preset, 'primary': primary, 'sequences': {key: len(points) for key, points in groups.items()}}
    if sequence is None:
        return report
    if sequence not in groups:
        raise ValueError('所选预设不包含该序列。')
    points = groups[sequence]
    report.update(sequence=sequence, points=points)
    if client_frame is not None:
        client_points = _project(points, client_frame)
        report['client_points'] = client_points
        if output is not None:
            _export_script(source, output, f'{preset} · {sequence}', client_points, wait_ms)
    return report


def zeustool_screen_actions(source: Path, *, preset: str, sequence: str,
                            client_frame: tuple[int, int, int, int], wait_ms: int) -> list[dict]:
    """Read and validate the entire sequence before returning client-coordinate clicks."""
    if preset is None or sequence is None or client_frame is None:
        raise ValueError('运行前必须指定预设、序列和 client_frame。')
    if not _int32(wait_ms) or wait_ms < 0:
        raise ValueError('wait_ms 必须是非负 32 位整数。')
    report = import_zeustool_screen(source, preset=preset, sequence=sequence, client_frame=client_frame)
    if not report['client_points']:
        raise ValueError('不能运行空序列。')
    return _click_actions(report['client_points'], wait_ms)
