"""Definitions and validation shared by module editing, storage and playback."""
from __future__ import annotations

import copy
from collections.abc import Callable


COMMON_DEFAULTS = {'name': '', 'enabled': True}
RECOGNITION_DEFAULTS = {
    **COMMON_DEFAULTS, 'module_kind': 'recognition', 'category': 'recognition',
    'recognize': 'image', 'template': '', 'region': [], 'threshold': 0.85,
    'expected_text': '', 'match_mode': 'contains', 'process_name': '',
}
ACTION_DEFAULTS = {
    **COMMON_DEFAULTS, 'module_kind': 'action', 'category': 'switch',
    'recognition_enabled': True, 'recognition_key': '', 'start_delay_ms': 500,
    'match_interval_ms': 100,
    'interval_ms': 3000, 'expected_number': None,
    'hold_enabled': False, 'hold_ms': 3000,
    'on_success_actions': [], 'on_timeout_actions': [],
}


def new_recognition_module(**values) -> dict:
    return {**copy.deepcopy(RECOGNITION_DEFAULTS), **values}


def new_action_module(**values) -> dict:
    return {**copy.deepcopy(ACTION_DEFAULTS), **values}


def normalize_module(value, key: str = '') -> dict | None:
    if not isinstance(value, dict) or value.get('module_kind') not in ('recognition', 'action'):
        return None
    defaults = RECOGNITION_DEFAULTS if value['module_kind'] == 'recognition' else ACTION_DEFAULTS
    obj = {field: copy.deepcopy(value.get(field, default)) for field, default in defaults.items()}
    # This flag is accepted when constructing/editing an action, but persisted
    # strict modules always require a recognition binding (special modules are
    # the sole exception), so it is intentionally not part of the normalized
    # object contract.
    if obj['module_kind'] == 'action':
        obj.pop('recognition_enabled', None)
    if 'modified_at' in value:
        obj['modified_at'] = value['modified_at']
    obj['name'] = str(obj['name']).strip() or key
    obj['enabled'] = bool(obj['enabled'])
    if obj['module_kind'] == 'recognition':
        obj['category'] = 'recognition'
    elif obj['category'] not in ('switch', 'workflow_global', 'script_global', 'special'):
        obj['category'] = 'switch'
    return obj


def resolve_recognition(obj: dict, modules: dict[str, dict]) -> dict | None:
    if obj.get('module_kind') == 'recognition':
        return obj
    if obj.get('module_kind') != 'action':
        raise ValueError('模块类型无效，请使用识别模块或动作模块')
    if obj.get('category') == 'special':
        return None
    key = str(obj.get('recognition_key') or '').strip()
    recognition = modules.get(key)
    if not isinstance(recognition, dict) or recognition.get('module_kind') != 'recognition':
        raise ValueError(f'识别模块不存在或类型无效：{key or "未选择"}')
    if not recognition.get('enabled', True):
        raise ValueError(f'识别模块已禁用：{recognition.get("name") or key}')
    return recognition


def resolve_bound_module(obj: dict, modules: dict[str, dict]) -> dict:
    if obj.get('module_kind') != 'action':
        raise ValueError('绑定模块必须是动作模块')
    resolved = copy.deepcopy(obj)
    recognition = resolve_recognition(obj, modules)
    resolved['action_module'] = copy.deepcopy(obj)
    if recognition is None:
        resolved.update({
            'recognize': 'none', 'template': '', 'region': [],
            'threshold': 0.85, 'expected_text': '', 'match_mode': 'contains',
            'process_name': '',
        })
        return resolved
    for field in ('recognize', 'template', 'region', 'threshold',
                  'expected_text', 'match_mode', 'process_name'):
        resolved[field] = copy.deepcopy(recognition.get(field))
    resolved['recognition_module'] = copy.deepcopy(recognition)
    return resolved


def _integer(obj: dict, field: str, label: str, low: int, high: int) -> int:
    value = obj.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f'{label}必须在 {low} 到 {high} 之间')
    return value


def require_recognition_region(region) -> tuple[int, int, int, int]:
    if (not isinstance(region, (list, tuple)) or len(region) != 4
            or any(isinstance(part, bool) or not isinstance(part, int) for part in region)
            or region[2] <= 0 or region[3] <= 0):
        raise ValueError('识别区域需要 x,y,w,h 四个整数，宽高必须大于 0')
    left, top, width, height = region
    return left, top, width, height


def validate_module(obj: dict, modules: dict[str, dict], *,
                    validate_action: Callable[[dict], list[str]]) -> None:
    if not str(obj.get('name') or '').strip():
        raise ValueError('请填写模块名称')
    kind = obj.get('module_kind')
    if kind is None and 'recognize' in obj:
        mode = obj.get('recognize')
        if mode not in ('image', 'text', 'number', 'process'):
            raise ValueError('识别方式必须为图像、文字、数字或进程')
        if mode == 'process':
            name = str(obj.get('process_name') or '').strip()
            if not name or any(char in name for char in '/\\:'):
                raise ValueError('进程名不能包含路径')
            return
        region = obj.get('region')
        if mode == 'image' and not str(obj.get('template') or '').strip():
            raise ValueError('图像识别必须选择模板图片')
        if (not isinstance(region, (list, tuple)) or len(region) != 4
                or any(isinstance(part, bool) or not isinstance(part, int) for part in region)
                or region[2] <= 0 or region[3] <= 0):
            raise ValueError('识别区域需要 x,y,w,h 四个整数')
        if obj.get('category') not in (None, 'switch', 'recognition') and mode == 'number':
            raise ValueError('数字识别只允许切换模块')
        if obj.get('after_action') == 'second_match' and not str(obj.get('second_match_template') or '').strip():
            raise ValueError('二次识别必须选择模板')
        if obj.get('run_code_after_action') and not obj.get('on_success_actions'):
            raise ValueError('启用代码段后必须添加动作')
        return
    if kind == 'recognition':
        mode = obj.get('recognize')
        if mode not in ('image', 'text', 'number', 'process'):
            raise ValueError('识别方式必须为图像、文字、数字或进程')
        if mode == 'process':
            name = str(obj.get('process_name') or '').strip()
            if not name or any(char in name for char in '/\\:'):
                raise ValueError('请填写有效进程名，不能包含路径')
            return
        require_recognition_region(obj.get('region'))
        if mode == 'image':
            if not str(obj.get('template') or '').strip():
                raise ValueError('图像识别必须选择模板图片')
            try:
                threshold = float(obj.get('threshold', 0.85))
            except (TypeError, ValueError):
                threshold = 0
            if not 0.1 <= threshold <= 1:
                raise ValueError('相似度必须在 0.1 到 1.0 之间')
        if mode == 'text' and obj.get('match_mode') not in ('contains', 'equals'):
            raise ValueError('文字匹配方式无效')
        return
    if kind != 'action':
        raise ValueError('模块类型无效，请使用识别模块或动作模块')
    if obj.get('category') == 'special':
        if not obj.get('on_success_actions'):
            raise ValueError('特殊模块需要配置动作')
        return
    _integer(obj, 'start_delay_ms', '开始前等待', 0, 86400000)
    _integer(obj, 'match_interval_ms', '多位置点击间隔', 0, 86400000)
    recognition = resolve_recognition(obj, modules)
    if recognition is not None:
        validate_module(recognition, modules, validate_action=validate_action)
        _integer(obj, 'interval_ms', '检测间隔', 100 if recognition['recognize'] == 'image' else 1000, 10000)
        if obj.get('hold_enabled'):
            hold = _integer(obj, 'hold_ms', '持续时间', 1000, 86400000)
            if hold % 1000:
                raise ValueError('持续时间必须为整数秒')
        if recognition['recognize'] == 'number':
            _integer(obj, 'expected_number', '比较数字', -2147483648, 2147483647)
    for field in ('on_success_actions', 'on_timeout_actions'):
        actions = obj.get(field)
        if not isinstance(actions, list) or any(not isinstance(item, dict) or not item.get('type') for item in actions):
            raise ValueError('动作列表格式无效')
        for action in actions:
            if action.get('type') == 'match_click' and field == 'on_timeout_actions' and action.get('target') != 'region':
                raise ValueError('超时动作不能点击识别位置')
            if action.get('type') == 'match_click' and (
                    recognition is None or recognition['recognize'] == 'process'):
                raise ValueError('点击识别位置需要启用图像、文字或数字识别')
            action_for_validation = dict(action)
            if action_for_validation.get('type') == 'close_process' and recognition is not None \
                    and recognition.get('recognize') == 'process':
                action_for_validation['bound_recognition'] = True
            errors = validate_action(action_for_validation)
            if errors:
                raise ValueError(errors[0])
            if action.get('type') == 'match_click':
                _integer({**{'count': 1, 'hold_ms': 30, 'offset_x': 0, 'offset_y': 0}, **action}, 'count', '点击次数', 1, 9999)
