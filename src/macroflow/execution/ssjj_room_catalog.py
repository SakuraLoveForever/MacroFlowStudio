"""Mode, map and difficulty choices known to the current SSJJ lobby."""

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path


ROOM_CHANNELS = (
    ('competitive', '竞技'),
    ('adventure', '冒险'),
    ('challenge', '挑战'),
    ('activity', '活动'),
)


@dataclass(frozen=True)
class RoomEntry:
    key: str
    label: str
    map_id: int | None
    option_label: str
    options: tuple[tuple[int, str], ...]
    accepts_password: bool
    group_id: int
    group_label: str
    choice_label: str
    category: str
    transport: str


@lru_cache(maxsize=1)
def _catalog_data():
    return json.loads(Path(__file__).with_name('ssjj_quick_room_catalog.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _catalog():
    data = _catalog_data()
    result = {}
    for category, _label in ROOM_CHANNELS:
        entries = result[category] = {}
        for key, label, map_id, option_label, options, group_id, group_label, choice_label in data[category]:
            transport = 'normal'
            if category in ('adventure', 'activity'):
                level_id = key.partition(':')[2] or key
                transport = data['level_rooms'][level_id]['transport']
            entries[key] = RoomEntry(key, label, map_id, option_label, tuple(map(tuple, options)),
                                     transport != 'festival', group_id, group_label, choice_label, category, transport)
    return result


def room_entries(category):
    return tuple(_catalog().get(category, {}).values())


def room_group_parent(category, group_id):
    """Return the real protocol parent of an available normal-room submode.

    Virtual XML parents are not sent as race types and are not selector levels.
    RPG chapter IDs belong to a different namespace, even when numbers overlap.
    """
    if category not in ('competitive', 'challenge') or type(group_id) is not int:
        return None
    mode = _catalog_data()['normal_modes'].get(str(group_id))
    if mode is None or not mode['sub_race_type']:
        return None
    if not any(entry.group_id == group_id for entry in room_entries(category)):
        return None
    return mode['race_type'], mode['race_type_label']


def room_entry(category, key):
    if not isinstance(category, str) or not isinstance(key, str):
        return None
    entry = _catalog().get(category, {}).get(key)
    if entry is None and category == 'activity':
        moved = _catalog()['adventure'].get(key)
        if moved is not None and moved.transport == 'festival':
            return moved
    return entry


def room_category(category, key):
    entry = room_entry(category, key)
    return entry.category if entry is not None else category


def adventure_multiplier_ids(difficulty_id: int) -> tuple[int, ...]:
    return tuple(_catalog_data()['adventure_multipliers'].get(str(difficulty_id), ()))


@lru_cache(maxsize=1)
def _adventure_data():
    return json.loads(Path(__file__).with_name('adventure_catalog.json').read_text(encoding='utf-8'))


def _adventure_difficulty_options(mode):
    entry = room_entry('adventure', mode)
    if entry is None or entry.transport != 'rpg':
        raise ValueError('请选择目录中的冒险关卡。')
    options = {}
    for difficulty_id, label in entry.options:
        multiples = _adventure_data()['difficulties'].get(str(difficulty_id), {}).get('multiples', ())
        if multiples:
            for multiple in multiples:
                options[multiple['display_name']] = (difficulty_id, multiple['id'])
        else:
            options[label] = (difficulty_id, 1)
    return options


def adventure_difficulty_choices(mode):
    """Property labels come from the extracted game difficulty and multiplier tables."""
    return {label: label for label in _adventure_difficulty_options(mode)}


def adventure_difficulty_selection(mode, difficulty, multiple_id=1):
    """Resolve a displayed tier, or validate an explicit protocol difficulty/multiplier pair."""
    options = _adventure_difficulty_options(mode)
    if isinstance(difficulty, str):
        if difficulty not in options:
            raise ValueError('请选择目录中的冒险难度。')
        return options[difficulty]
    entry = room_entry('adventure', mode)
    if type(difficulty) is not int or difficulty not in dict(entry.options):
        raise ValueError('请选择该关卡的冒险难度。')
    if type(multiple_id) is not int or (multiple_id != 1
            and multiple_id not in adventure_multiplier_ids(difficulty)):
        raise ValueError('请选择该难度的真实倍率档位。')
    return difficulty, multiple_id


def adventure_difficulty_label(mode, difficulty_id, multiple_id=1):
    """Return the game label for a real pair; base-only requests keep their base label."""
    pair = adventure_difficulty_selection(mode, difficulty_id, multiple_id)
    for label, selection in _adventure_difficulty_options(mode).items():
        if selection == pair:
            return label
    return dict(room_entry('adventure', mode).options)[difficulty_id]


def normal_room_settings(entry, option_id, password):
    from .ssjj_room_create import NormalRoomSettings

    if type(option_id) is not int or option_id not in dict(entry.options):
        raise ValueError('请选择目录中的房间规则或难度。')
    values = _catalog_data()['normal_modes'][str(entry.group_id)]
    return NormalRoomSettings(
        entry.group_label[:12], password, values['race_type'], entry.map_id, values['limit_number'],
        sub_race_type=values['sub_race_type'], rule_type=values['rule_type'],
        rule_value=values['rule_values'][str(option_id)], revive_time=values['revive_time'],
    )


def level_room_settings(entry):
    level_id = entry.key.partition(':')[2] or entry.key
    return _catalog_data()['level_rooms'][level_id]


def adventure_room_entry(difficulty_id):
    if type(difficulty_id) is not int:
        raise ValueError('请选择目录中的冒险难度。')
    entries = [entry for entry in room_entries('adventure')
               if entry.transport == 'rpg' and difficulty_id in dict(entry.options)]
    if len(entries) != 1:
        raise ValueError('冒险难度与地图未在目录中唯一匹配')
    return entries[0]
