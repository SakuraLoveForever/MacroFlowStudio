"""Read and update the supported Studio preferences without starting Qt."""

from __future__ import annotations

import ctypes

from macroflow.core import storage
from macroflow.core.font_scale import FONT_SCALE_KEY, FONT_SCALES, normalize_font_scale
from macroflow.core.resolution import (
    RESOLUTION_STYLES_KEY, normalize_resolution_styles, resolution_styles_from_settings,
)
from macroflow.core.log_preferences import LOG_CLEANUP_DAYS, LOG_LINE_LIMITS, log_preferences


_BOOLEAN_DEFAULTS = {
    'sound_enabled': True,
    'mini_window_enabled': True,
    'execution_mini_enabled': True,
    'execution_main_window_topmost': True,
    'main_window_always_on_top': False,
    'execution_mini_edge_hide': False,
    'activate_target_enabled': True,
    'park_cursor_after_click': True,
    'partial_script_globals': True,
    'partial_workflow_globals': True,
    'focus_mode_enabled': False,
    'switch_english_input_enabled': False,
}
_LOG_FIELDS = {
    'log_display_limit': 'limit',
    'log_cleanup_days': 'cleanup_days',
    'log_auto_scroll': 'autoscroll',
}
_DIRECTORIES = {key: default for _, key, default in storage.SCRIPT_CATEGORY_DIRS}
_CHOICES = {
    'close_action': ('exit', 'tray'),
    'execution_mini_corner': ('bottom_right', 'bottom_left'),
    'record_mode': ('auto', 'absolute', 'relative'),
    FONT_SCALE_KEY: FONT_SCALES,
    'log_display_limit': LOG_LINE_LIMITS,
    'log_cleanup_days': LOG_CLEANUP_DAYS,
}
_INTEGER_CHOICES = {'log_display_limit', 'log_cleanup_days', FONT_SCALE_KEY}
PREFERENCE_KEYS = (
    *_BOOLEAN_DEFAULTS, *_CHOICES, 'log_auto_scroll', 'repeat', 'game_setup_note',
    *_DIRECTORIES, 'hotkey_scripts', RESOLUTION_STYLES_KEY,
)


def _effective_preference(settings: dict, key: str):
    value = settings.get(key)
    if key in _BOOLEAN_DEFAULTS:
        return bool(settings.get(key, _BOOLEAN_DEFAULTS[key]))
    if key in _LOG_FIELDS:
        return log_preferences(settings)[_LOG_FIELDS[key]]
    if key == FONT_SCALE_KEY:
        return normalize_font_scale(value)
    if key in _CHOICES:
        choices = _CHOICES[key]
        return value if value in choices else choices[0]
    if key == 'repeat':
        try:
            return min(999999, max(1, int(value or 1)))
        except (ValueError, TypeError, OverflowError):
            return 1
    if key == 'game_setup_note':
        return value if isinstance(value, str) and value else None
    if key in _DIRECTORIES:
        return value if isinstance(value, str) and value.strip() else _DIRECTORIES[key]
    if key == 'hotkey_scripts':
        from macroflow.input.hotkey_bindings import normalize_bindings

        return normalize_bindings(value)
    if key == RESOLUTION_STYLES_KEY:
        return resolution_styles_from_settings(settings)
    raise ValueError(f'未知应用设置：{key}')


def get_preference(key: str | None = None):
    """Read one effective value or all supported preferences from disk."""
    settings = storage.load_app_settings()
    if key is None:
        return {name: _effective_preference(settings, name) for name in PREFERENCE_KEYS}
    return _effective_preference(settings, key)


def _hotkey_preferences(value):
    from macroflow.input.hotkey_bindings import (
        HOTKEY_DISALLOWED_NAMES, RESERVED_HOTKEY_VKS, VK_F7, key_to_vk, vk_to_key_name,
    )

    if not isinstance(value, list):
        raise ValueError('快捷键设置必须为 JSON 数组。')
    bindings = []
    used = set()
    for row, item in enumerate(value, 1):
        prefix = f'快捷键第 {row} 项'
        if not isinstance(item, dict) or item.keys() - {'key', 'vk', 'script', 'enabled'}:
            raise ValueError(f'{prefix}字段无效。')
        key = item.get('key')
        script = item.get('script')
        enabled = item.get('enabled', True)
        if not isinstance(key, str) or not isinstance(script, str) or type(enabled) is not bool:
            raise ValueError(f'{prefix}需要按键、脚本路径和布尔启用状态。')
        vk, _ = key_to_vk(key)
        if 'vk' in item and (type(item['vk']) is not int or item['vk'] != vk):
            raise ValueError(f'{prefix}的 key 与 vk 不一致。')
        # MAPVK_VK_TO_VSC_EX returns zero for codes with no physical key.
        if not 1 <= vk <= 254 or not ctypes.windll.user32.MapVirtualKeyW(vk, 4):
            raise ValueError(f'{prefix}的按键无效：{key}')
        name = vk_to_key_name(vk).upper()
        if vk in RESERVED_HOTKEY_VKS or vk == VK_F7 or vk in range(0xA0, 0xA6) or name in HOTKEY_DISALLOWED_NAMES:
            raise ValueError(f'{prefix}的按键不可用：{name}')
        if vk in used:
            raise ValueError(f'{prefix}与其他按键重复：{name}')
        path = storage.resolve_path(script)
        if not path.is_file():
            raise ValueError(f'{prefix}需要已保存的脚本：{script}')
        try:
            storage.load_script(path, strict=True)
        except (OSError, TypeError, ValueError, SyntaxError, OverflowError) as exc:
            raise ValueError(f'{prefix}的脚本格式无效：{script}（{exc}）') from exc
        bindings.append({'key': name, 'vk': vk, 'script': storage.display_path(path), 'enabled': enabled})
        used.add(vk)
    return bindings


def _resolution_preferences(value):
    if not isinstance(value, list):
        raise ValueError('分辨率样式必须为 JSON 数组。')
    for style in value:
        if (not isinstance(style, dict) or not isinstance(style.get('name'), str)
                or not {'name', 'width', 'height'} <= style.keys()
                or style.keys() - {'name', 'width', 'height', 'refresh_rate', 'scale_percent'}
                or any(type(item) is not int for name, item in style.items() if name != 'name')
                or style.get('scale_percent') == 0):
            raise ValueError('分辨率样式需要名称和整数尺寸，缩放不能为零。')
    styles = normalize_resolution_styles(value)
    if len(styles) != len(value):
        raise ValueError('分辨率样式无效或存在同名项。')
    return styles


def set_preference(key: str, value):
    """Validate and persist one preference, then return its effective value."""
    if key in _BOOLEAN_DEFAULTS or key == 'log_auto_scroll':
        if type(value) is not bool:
            label = '日志自动滚动设置' if key == 'log_auto_scroll' else key
            raise ValueError(f'{label}必须为 JSON 布尔值。')
    elif key in _CHOICES:
        choices = _CHOICES[key]
        if value not in choices or (key in _INTEGER_CHOICES and type(value) is not int):
            label = '日志设置' if key in _LOG_FIELDS else key
            raise ValueError(f'{label}可用值：{tuple(choices)}')
    elif key == 'repeat':
        if type(value) is not int or not 1 <= value <= 999999:
            raise ValueError('默认执行次数必须是 1 到 999999 的整数。')
    elif key == 'game_setup_note':
        if value is not None and not isinstance(value, str):
            raise ValueError('游戏设置说明必须为字符串或 null。')
        value = (value or '').strip() or None
    elif key in _DIRECTORIES:
        if not isinstance(value, str) or not value.strip().strip('"').strip():
            raise ValueError('脚本目录必须为非空路径字符串。')
        value = value.strip()
        storage.resolve_path(value).mkdir(parents=True, exist_ok=True)
    elif key == 'hotkey_scripts':
        value = _hotkey_preferences(value)
    elif key == RESOLUTION_STYLES_KEY:
        value = _resolution_preferences(value)
    else:
        raise ValueError(f'未知应用设置：{key}')
    storage.patch_app_settings({key: value})
    if key == RESOLUTION_STYLES_KEY:
        return resolution_styles_from_settings({key: value})
    return value
