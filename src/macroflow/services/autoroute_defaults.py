"""Central defaults for newly authored native autoroutes and navigation actions."""
from __future__ import annotations

from copy import deepcopy
import re

from macroflow.core import storage
from macroflow.core.models import new_action_id
from macroflow.execution.ssjj_navigation import (
    NAVIGATION_CORRIDOR_TOLERANCE, NAVIGATION_ENGAGE_DISTANCE,
)
from macroflow.execution.ssjj_navigation_slots import ROUTE_SLOT_1
from macroflow.execution.ssjj_room_catalog import adventure_difficulty_selection, room_entry


SETTINGS_KEY = 'autoroute_defaults'
SCRIPT_DEFAULTS = {
    'ROOM_PASSWORD': '132', 'ROOM_CAMP': 1, 'ROOM_DIFFICULTY': '普通', 'BACKPACK': 3,
    'BOOST_KEYS': '3e', 'BOOST_KEY_INTERVAL_MS': 200, 'BOOST_LOOP_INTERVAL_SECONDS': 20,
    'BOOST_COOLDOWN_DRIVEN': True,
    'RED_DOOR_NO_MOB_DELAY_SECONDS': 3,
    'USE_CUSTOM_NAVIGATION': True,
}
_SCRIPT_PROPERTIES = {
    'ROOM_PASSWORD': {'label': '房间密码'},
    'ROOM_DIFFICULTY': {'label': '难度'},
    'ROOM_CAMP': {'label': '阵营', 'choices': {'风暴': 1, '雷霆': 2}},
    'BACKPACK': {'label': '背包', 'choices': {str(number): number for number in range(1, 6)}},
    'BOOST_KEYS': {'label': '加成连招（空串禁用）'},
    'BOOST_KEY_INTERVAL_MS': {'label': '相邻按键间隔（毫秒）'},
    'BOOST_LOOP_INTERVAL_SECONDS': {'label': '整套循环间隔（秒）'},
    'BOOST_COOLDOWN_DRIVEN': {'label': '根据后台武器冷却触发拉加成'},
    'RED_DOOR_NO_MOB_DELAY_SECONDS': {'label': '无怪后打红门延迟（秒）'},
    'USE_CUSTOM_NAVIGATION': {'label': '使用小地图寻路节点'},
    'NAVIGATION': {'label': '小地图寻路节点与红门', 'editor': 'navigation'},
}
_MAP_FIELDS = ('waypoints', 'custom_route', 'route')


def _navigation_defaults():
    from .actions import ACTION_SPECS

    return {
        **ACTION_SPECS['ssjj_mojin_navigate'].factory(),
        'node_target': None, 'route_slot': ROUTE_SLOT_1, 'network_nodes': [], 'network_edges': [],
        'red_doors': [],
        'red_door_no_mob_delay_seconds': 3.0,
        'attack_on_route': True, 'attack_at_goal': True, 'use_weapon_skill': False,
        'engage_distance': NAVIGATION_ENGAGE_DISTANCE,
        'corridor_tolerance': NAVIGATION_CORRIDOR_TOLERANCE, 'target_point': 'feet',
    }


def get_defaults(settings):
    """Return independent values; factory defaults never read authored scripts."""
    saved = settings.get(SETTINGS_KEY, {})
    navigation = {**_navigation_defaults(), **saved.get('navigation', {})}
    navigation.pop('aim_distance', None)
    return deepcopy({
        'script': {**SCRIPT_DEFAULTS, **saved.get('script', {})},
        'navigation': navigation,
    })


def _validate_script(values):
    for name, default in SCRIPT_DEFAULTS.items():
        if type(values[name]) is not type(default):
            raise ValueError(f'{name} 须为 {type(default).__name__} 类型。')
    if values['ROOM_CAMP'] not in (1, 2) or values['BACKPACK'] not in range(1, 6):
        raise ValueError('请选择风暴或雷霆，以及1至5号背包。')
    if not re.fullmatch(r'[a-z0-9 ]{0,6}', values['ROOM_PASSWORD']) or values['ROOM_PASSWORD'].strip() != values['ROOM_PASSWORD']:
        raise ValueError('房间密码须为空或不超过6位的小写字母、数字和中间空格。')
    if values['BOOST_KEY_INTERVAL_MS'] < 0 or values['BOOST_LOOP_INTERVAL_SECONDS'] < 0:
        raise ValueError('加成间隔须为不小于0的整数。')
    if values['RED_DOOR_NO_MOB_DELAY_SECONDS'] < 0 or values['RED_DOOR_NO_MOB_DELAY_SECONDS'] > 120:
        raise ValueError('无怪后打红门延迟须为0到120之间的整数。')


def _validate_navigation(action, *, template=False):
    from .actions import validate_action

    if action['type'] != 'ssjj_mojin_navigate':
        raise ValueError('寻路默认值须使用自动寻路动作。')
    errors = validate_action(action)
    if (template and not action['target'] and not action['network_nodes'] and not action['network_edges']
            and action['node_target'] is None and not action.get('waypoints') and not action.get('custom_route')):
        missing_geometry = {'寻路网需要不同的节点坐标。'}
        if action['map_id'] is None:
            missing_geometry.add('请选择有效的导航地图编号。')
        errors = [error for error in errors if error not in missing_geometry]
    if errors:
        raise ValueError('\n'.join(errors))


def save_defaults(settings, group, values):
    """Atomically update only the central key using the application's authoritative settings."""
    current = get_defaults(settings)
    if group not in current:
        raise ValueError('默认设置分组须为 script 或 navigation。')
    current[group].update(deepcopy(values))
    if group == 'script':
        _validate_script(current[group])
    else:
        current[group].pop('aim_distance', None)
        _validate_navigation(current[group], template=True)
    storage.update_app_settings(settings, {SETTINGS_KEY: current})


def new_navigation_action(settings):
    action = get_defaults(settings)['navigation']
    action['action_id'] = new_action_id()
    return action


def _source_navigation(action, map_id):
    action = {key: value for key, value in action.items()
              if key not in _MAP_FIELDS and not key.startswith('numbered_')}
    action.update(map_id=map_id, target=[], node_target=None, network_nodes=[], network_edges=[],
                  red_doors=[], route_slot=ROUTE_SLOT_1)
    return action


def render_autoroute_source(mode, script_defaults, navigation):
    """Render a standalone concise native script bound to the selected game's map and difficulty."""
    entry = room_entry('adventure', mode)
    if entry is None or entry.transport != 'rpg':
        raise ValueError('请选择游戏目录中的冒险关卡。')
    values = {**SCRIPT_DEFAULTS, **deepcopy(script_defaults)}
    _validate_script(values)
    adventure_difficulty_selection(mode, values['ROOM_DIFFICULTY'])
    action = {**_navigation_defaults(), **deepcopy(navigation)}
    action.pop('aim_distance', None)
    if not values['USE_CUSTOM_NAVIGATION'] or action['map_id'] != entry.map_id:
        action = _source_navigation(action, entry.map_id)
    action['action_id'] = new_action_id()
    _validate_navigation(action)
    properties = deepcopy(_SCRIPT_PROPERTIES)
    properties['ROOM_DIFFICULTY'].update(choices_from='adventure_difficulties', mode=mode)
    metadata = {
        'format': 'macroflow-native-autoroute-v1', 'chapter': entry.group_label, 'stage': entry.choice_label,
        'map_ids': [entry.map_id], 'runtime_calls': [
            'sleep', 'checkpoint', 'position', 'select_backpack', 'key_seq_cooldown', 'boss_key_seq_cooldown',
            'key_seq_clear', 'boss_key_seq_clear', 'set_auto_attack', 'set_auto_fire', 'show_aim', 'start',
            'key_seq_add', 'key_seq_mouse', 'set_enemy_dist', 'set_enemy_clear_wait', 'configure_boost',
            'boost_ready', 'key_down', 'key_up', 'mouse_down', 'mouse_up', 'navigate', 'shutdown',
        ],
    }
    constants = '\n'.join(f'{name} = {value!r}' for name, value in values.items())
    return f'''"""{entry.label}：自动建房并运行原生导航。"""

{constants}
NAVIGATION = {action!r}
SCRIPT_PROPERTIES = {properties!r}
AUTOROUTE = {metadata!r}


def program(runtime):
    from macroflow.execution.autoroute_actions import run_autoroute

    return run_autoroute(
        runtime,
        backpack=BACKPACK,
        boost_keys=BOOST_KEYS,
        boost_key_interval_ms=BOOST_KEY_INTERVAL_MS,
        boost_loop_interval_seconds=BOOST_LOOP_INTERVAL_SECONDS,
        boost_cooldown_driven=BOOST_COOLDOWN_DRIVEN,
        red_door_no_mob_delay_seconds=RED_DOOR_NO_MOB_DELAY_SECONDS,
        navigation=NAVIGATION,
        use_custom_navigation=USE_CUSTOM_NAVIGATION,
        map_id={entry.map_id!r},
    )


def main(ctx):
    from macroflow.execution.autoroute_actions import create_room_and_run

    return create_room_and_run(
        ctx, __file__, channel='adventure', mode={mode!r}, difficulty=ROOM_DIFFICULTY,
        password=ROOM_PASSWORD, camp=ROOM_CAMP,
    )
'''
