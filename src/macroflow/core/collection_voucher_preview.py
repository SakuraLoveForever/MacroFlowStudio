"""User-supplied collection snapshots and read-only, provenance-labelled previews.

No bundled historical recipe is accepted as a current recipe automatically. An
import is a user statement, not a game verification or an executable operation.
"""
from __future__ import annotations

import copy
from datetime import datetime
import json
import math
from pathlib import Path
import time

from .collection_voucher_planner import next_action

FORMAT = 'macroflow.collection-vouchers.v1'


def _positive(value, label):
    if type(value) is not int or value < 1:
        raise ValueError(f'{label}须为正整数。')
    return value


def load_snapshot(data):
    """Validate one explicit export; never combine accounts or recipe snapshots."""
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise ValueError(f'导入文件格式须为 {FORMAT}。')
    for key in ('account', 'recipe_source', 'inventory_source'):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f'导入文件缺少 {key}。')
    captured = data.get('captured_at')
    if type(captured) not in (int, float) or not math.isfinite(captured) or captured < 0:
        raise ValueError('captured_at 须为有效的 Unix 时间戳。')
    try:
        datetime.fromtimestamp(captured)
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError('captured_at 超出本机支持的日期范围。') from error
    recipes = data.get('recipes')
    if not isinstance(recipes, list) or not recipes:
        raise ValueError('导入文件须包含实际配方 recipes。')
    identities = {key: set() for key in ('favorite_id', 'recipe_id', 'target_tid')}
    for row in recipes:
        if not isinstance(row, dict):
            raise ValueError('每个配方须为对象。')
        for key in ('favorite_id', 'recipe_id', 'target_tid', 'input_tid', 'input_amount',
                    'chapter_id', 'chapter_order', 'tier_id', 'tier_order', 'order', 'root_tid'):
            _positive(row.get(key), f'配方 {key}')
        for key in ('name', 'input_name', 'chapter', 'tier'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError(f'配方缺少 {key}。')
        for key in ('starts_at', 'ends_at'):
            if type(row.get(key)) not in (int, float) or not math.isfinite(row[key]):
                raise ValueError(f'配方 {key} 无效。')
        if row['starts_at'] > row['ends_at']:
            raise ValueError('配方生效时间晚于结束时间。')
        for key, seen in identities.items():
            if row[key] in seen:
                raise ValueError(f'配方 {key} 重复。')
            seen.add(row[key])
    by_target = {row['target_tid']: row for row in recipes}
    for row in recipes:
        current, seen = row, set()
        while current['input_tid'] in by_target and current['input_tid'] != current['target_tid']:
            if current['target_tid'] in seen:
                raise ValueError('配方材料链存在循环。')
            seen.add(current['target_tid'])
            current = by_target[current['input_tid']]
            if (current['chapter_id'], current['root_tid']) != (row['chapter_id'], row['root_tid']):
                raise ValueError('配方材料链跨越了章节或根材料。')
        if current['input_tid'] != row['root_tid']:
            raise ValueError('配方根材料与材料链不一致。')
    amounts = data.get('amounts')
    if not isinstance(amounts, dict):
        raise ValueError('导入文件须包含库存 amounts。')
    normalized = {}
    for key, value in amounts.items():
        if not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key or int(key) < 1:
            raise ValueError('库存物品 ID 须为正整数字符串。')
        if type(value) is not int or value < 0:
            raise ValueError('库存数量须为非负整数。')
        normalized[int(key)] = value
    active = data.get('active')
    if not isinstance(active, list) or any(type(value) is not int or value < 1 for value in active):
        raise ValueError('active 须为已激活藏品 ID 列表。')
    if len(set(active)) != len(active):
        raise ValueError('active 存在重复 ID。')
    if 'pending' not in data or data['pending'] is not None and not isinstance(data['pending'], dict):
        raise ValueError('pending 须明确填写 null 或未确认操作对象。')
    result = copy.deepcopy(data)
    result['amounts'], result['active'] = normalized, set(active)
    return result


class CollectionVoucherPreview:
    """Keep imports in memory only, and expose no execution method."""

    def __init__(self, *, clock=time.time):
        self.clock = clock
        self.data = None

    def import_data(self, data):
        self.data = load_snapshot(data)

    def import_file(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as error:
            raise ValueError(f'读取导入文件失败：{error}') from error
        self.import_data(data)

    def snapshot(self):
        if self.data is None:
            return dict(loaded=False, can_execute=False, rows=[], action=None,
                        status='未导入配方及库存；未接入实时核对与自动执行。',
                        provenance='历史配方不作为当前库存或当前配方。',
                        next_step='导入用户提供的配方、库存、已激活列表后查看顺序预览。')
        data, now = self.data, self.clock()
        action = next_action(data['recipes'], data['active'], data['amounts'],
                             now=now, pending=data['pending'])
        groups = {}
        for row in sorted(data['recipes'], key=lambda r: (r['chapter_order'], r['tier_order'], r['order'])):
            groups.setdefault((row['chapter'], row['tier']), []).append(row)
        rows = []
        for (chapter, tier), entries in groups.items():
            active = sum(row['favorite_id'] in data['active'] for row in entries)
            shared = len({row['root_tid'] for row in entries}) == 1 and len(entries) > 1
            current = action is not None and action['recipe'] in entries
            rows.append((f'{chapter} · {tier}', f'{active} / {len(entries)}',
                         '章节共享' if shared else '关卡独立',
                         ('激活' if action['kind'] == 'activate' else '合成') if current else '—',
                         '本层完成' if active == len(entries) else '下一步' if current else '等待材料或前阶激活'))
        if data['pending'] is not None:
            next_step = '存在未确认操作；先核对其结果，再重新导入完整快照。'
        elif action is None:
            next_step = '当前快照没有可执行的下一步：已完成、材料不足或配方未生效。'
        else:
            verb = '激活' if action['kind'] == 'activate' else '合成'
            next_step = f"预览：{verb} {action['recipe']['name']} × {action['count']}；并未发送操作。"
        captured = datetime.fromtimestamp(data['captured_at']).strftime('%Y-%m-%d %H:%M:%S')
        age = max(0, int(now - data['captured_at']))
        return dict(loaded=True, can_execute=False, account=data['account'], rows=rows,
                    action=copy.deepcopy(action), age_seconds=age,
                    status='仅导入快照预览；当前游戏配方、实时库存及执行接口未核实。',
                    provenance=f"账号：{data['account']} · 采集：{captured} · 距今 {age} 秒\n"
                               f"配方来源：{data['recipe_source']}\n库存来源：{data['inventory_source']}",
                    next_step=next_step)
