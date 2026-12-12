"""Module references shared by editing and execution."""
from contextlib import contextmanager
from contextvars import ContextVar

from macroflow.core.module_schema import resolve_bound_module, resolve_recognition
from macroflow.core.storage import load_module_objects


_diagnostic_module_key = ContextVar('module_diagnostic_key', default=None)


@contextmanager
def module_diagnostic_scope(key: str):
    """Allow this counted diagnostic's selected action without changing its registry."""
    token = _diagnostic_module_key.set(key)
    try:
        yield
    finally:
        _diagnostic_module_key.reset(token)


def is_module_diagnostic(key: str) -> bool:
    return _diagnostic_module_key.get() == key


_ACTION_CATEGORY_NAMES = {
    'switch': '切换模块',
    'workflow_global': '工作流全局',
    'script_global': '脚本全局',
    'special': '特殊动作',
}


def _qualified_action_name(obj: dict) -> str:
    category = _ACTION_CATEGORY_NAMES.get(obj.get('category') or 'switch')
    return f'{obj["name"]}（{category}）' if category else ''


def action_module_key_for_name(name: str, modules: dict[str, dict]) -> str:
    """Resolve the exact display name, using category only when explicitly supplied."""
    keys, qualified = [], []
    qualified_selector = not name or name.endswith('）')
    for key, obj in modules.items():
        if obj.get('module_kind') != 'action' or not obj.get('name'):
            continue
        if obj['name'] == name:
            keys.append(key)
        if qualified_selector and _qualified_action_name(obj) == name:
            qualified.append(key)
    keys.extend(qualified)
    if not keys:
        raise ValueError(f'找不到动作模块「{name}」。请检查模块库中的名称。')
    if len(keys) > 1:
        choices = [_qualified_action_name(modules[key]) for key in keys]
        if not qualified and all(choices) and len(set(choices)) == len(keys):
            raise ValueError(f'动作模块「{name}」重名，请使用：{"、".join(choices)}。')
        raise ValueError(f'动作模块「{name}」重名，请在模块库中改成不同名称。')
    return keys[0]


def action_module_name_for_key(key: str, modules: dict[str, dict]) -> str:
    """Find a human-readable selector that resolves to this saved action key."""
    obj = modules.get(key)
    if not obj or obj.get('module_kind') != 'action' or not obj.get('name'):
        raise ValueError(f'找不到已保存的动作模块：{key or "未选择"}。')
    name = obj['name']
    if sum(item.get('module_kind') == 'action' and item.get('name') == name
           for item in modules.values()) > 1:
        name = _qualified_action_name(obj) or name
    if action_module_key_for_name(name, modules) != key:
        raise ValueError(f'动作模块「{name}」重名，请在模块库中改成不同名称。')
    return name


def action_module_key(key: str, modules: dict[str, dict]) -> str:
    if key not in modules:
        matches = [candidate for candidate, obj in modules.items()
                   if obj.get('module_kind') == 'action' and obj.get('name') == key]
        if len(matches) != 1:
            raise ValueError(f'动作模块名称不存在或不唯一：{key}，请使用模块 ID')
        key = matches[0]
    if modules[key].get('module_kind') != 'action':
        raise ValueError(f'只能执行动作模块：{key}')
    return key


def _enabled_module(key: str, obj: dict | None) -> dict:
    if not isinstance(obj, dict):
        raise ValueError(f'模块不存在：{key or "未选择"}')
    if obj.get('module_kind') not in ('action', 'recognition'):
        raise ValueError(f'模块类型无效：{key}')
    if not obj.get('enabled', True) and not (
            obj['module_kind'] == 'action' and is_module_diagnostic(key)):
        raise ValueError(f'模块已禁用：{obj.get("name") or key}')
    return obj


def recognition_module_for_key(key: str, modules: dict[str, dict]) -> dict:
    obj = _enabled_module(key, modules.get(key))
    recognition = resolve_recognition(obj, modules)
    if recognition is None:
        raise ValueError(f'模块没有识别条件：{obj.get("name") or key}')
    return recognition


def image_module_for_key(key: str) -> dict:
    modules = load_module_objects(key=key)
    recognition = recognition_module_for_key(key, modules)
    if recognition.get('recognize') != 'image':
        obj = modules[key]
        raise ValueError(f'图片条件需要图像识别模块：{obj.get("name") or key}')
    return {**recognition, 'name': modules[key].get('name') or recognition.get('name')}


def module_reference_binding(key: str, obj: dict | None = None,
                             modules: dict[str, dict] | None = None) -> dict:
    modules = modules if modules is not None else load_module_objects()
    obj = _enabled_module(key, obj if obj is not None else modules.get(key))
    bound = resolve_bound_module(obj, modules) if obj['module_kind'] == 'action' else obj
    raw_region = bound.get("region", [])
    region = []
    if isinstance(raw_region, (list, tuple)) and len(raw_region) == 4:
        try:
            parts = [int(part) for part in raw_region]
            if parts[2] > 0 and parts[3] > 0:
                region = parts
        except (TypeError, ValueError):
            pass
    return {'template': str(bound.get('template') or ''), 'module_key': key,
            'module_ref': True, 'module_category': str(obj.get('category') or 'switch'),
            'region_mode': 'template', 'region': region}


def action_with_live_module_binding(action: dict | None) -> dict:
    updated = dict(action or {})
    if updated.get('module_ref'):
        key = str(updated.get('module_key') or '').strip()
        updated.update(module_reference_binding(key))
    return updated


def validate_executable_module_references(value, modules: dict[str, dict] | None = None) -> None:
    """Validate executable rows, including nested segments, before storing them.

    Recognition references in conditions are data, not executable module rows.
    """
    def visit(item):
        nonlocal modules
        if isinstance(item, dict):
            if item.get('type') in ('image_match', 'global_detect') and item.get('module_ref'):
                if modules is None:
                    modules = load_module_objects()
                key = str(item.get('module_key') or '').strip()
                module_action_for_key(key, 'switch', modules=modules)
            for child in item.values():
                visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)

    visit(value)


def module_action_for_key(key: str, category: str, obj: dict | None = None,
                          modules: dict[str, dict] | None = None) -> dict:
    modules = modules if modules is not None else load_module_objects()
    obj = _enabled_module(key, obj if obj is not None else modules.get(key))
    if obj['module_kind'] != 'action':
        raise ValueError(f'只能执行动作模块：{key}')
    binding = module_reference_binding(key, obj, modules)
    if category in ('workflow_global', 'script_global'):
        return {'type': 'global_detect', **binding, 'delay_ms': 0}
    action = {'type': 'image_match', **binding, 'delay_ms': 0,
            'on_found': 'continue', 'on_timeout': 'continue'}
    recognition = resolve_recognition(obj, modules)
    if recognition is not None and recognition.get('recognize') == 'number':
        action['on_found'] = 'jump'
    return action
