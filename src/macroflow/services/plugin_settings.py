"""One authoritative configuration for each built-in workflow plugin."""
import json

from macroflow.core import storage
from macroflow.core.workflow_plugins import (
    BACKGROUND_GAME_PLUGINS, PLUGIN_WAIT_DEFAULT_SECONDS, PROCESS_ABSENCE_RESTART,
    plugin_wait_options, process_absence_config,
)

PLUGIN_SETTINGS_PATH = storage.BASE_DIR / 'plugin_settings.json'
PLUGIN_KEYS = ('game_server', *BACKGROUND_GAME_PLUGINS, PROCESS_ABSENCE_RESTART, 'adventure_rooms', 'ssjj_rift')


def _read():
    try:
        data = json.loads(PLUGIN_SETTINGS_PATH.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError('插件配置文件必须是对象。')
    return data


def _normalized(plugin, config):
    if plugin not in PLUGIN_KEYS:
        raise ValueError('未知工作流插件。')
    if not isinstance(config, dict):
        raise ValueError('插件参数必须是对象。')
    result = {}
    if plugin in BACKGROUND_GAME_PLUGINS:
        result.update(plugin_wait_options(config))
        result.update(wait_timeout_seconds=PLUGIN_WAIT_DEFAULT_SECONDS, block_until_success=True)
    if plugin == 'game_server':
        from macroflow.execution.adventure_recovery import server_id_value
        result['server_id'] = server_id_value(config.get('server_id', 1))
    elif plugin == PROCESS_ABSENCE_RESTART:
        name = config.get('process_name', '')
        duration = config.get('duration_ms', 60000)
        if not isinstance(name, str):
            raise ValueError('请从进程名库选择进程；可先在库中从运行列表选取或使用鼠标抓取。')
        if type(duration) is not int or not 1 <= duration <= 86400000:
            raise ValueError('连续未检测到的时长请输入大于 0、最多 1440 分钟的时间。')
        name = name.strip()
        if name:
            process_absence_config(name, duration)
        result.update(process_name=name, duration_ms=((duration + 59999) // 60000) * 60000)
    return result


def get_plugin_settings(plugin):
    return _normalized(plugin, _read().get(plugin, {}))


def validate_plugin_settings(plugin, config):
    result = _normalized(plugin, config)
    if plugin == PROCESS_ABSENCE_RESTART:
        process_absence_config(result['process_name'], result['duration_ms'])
    return result


def save_plugin_settings(plugin, config):
    result = validate_plugin_settings(plugin, config)
    data = _read()
    data[plugin] = result
    storage._write_json(PLUGIN_SETTINGS_PATH, data)
    return result
