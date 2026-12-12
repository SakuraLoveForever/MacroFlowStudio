"""Build the room selector catalog from the client's public configuration."""

import argparse
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from refresh_warehouse_catalog import read_resource


ADVENTURE_CATALOG = Path(__file__).resolve().parents[1] / 'src/macroflow/execution/adventure_catalog.json'
COMMON_DIFFICULTIES = {0: '默认', 1: '普通', 2: '困难', 3: '噩梦', 5: '剧情', 6: '专家'}


def ids(value):
    return tuple(int(part) for part in str(value or '').split('|') if part.isdecimal())


def configs_by_mode(table, channel_type):
    configs = defaultdict(list)
    for row in table.values():
        for group in row['datas']:
            if channel_type in ids(group['channelType']):
                for mode in ids(row['type']):
                    configs[mode].append(group)
    return configs


def normal_entries(data, modes, maps, channel_type):
    allowed = ids(data['channelRule'][str(channel_type)]['mode'])
    scenes = configs_by_mode(data['channel_map_sort'], channel_type)
    rules = configs_by_mode(data['channel_roomRule'], channel_type)
    entries = []
    for mode_id in allowed:
        mode = modes.get(mode_id)
        if mode is None:
            continue
        mode_name = mode.get('name')
        groups = [group for group in rules[mode_id] if group['dataType'] in (0, 1, 2)]
        groups.sort(key=lambda group: (group['dataType'] == 1, group['dataType']))
        options = [[int(key), rule['name']] for key, rule in groups[0]['rules'].items()] if groups else [[0, '默认']]
        option_label = '难度' if groups and groups[0]['dataType'] == 2 else '规则'
        for scene_id in dict.fromkeys(scene_id for group in scenes[mode_id] for scene_id in ids(group['map'])):
            map_name = maps.get(scene_id)
            if not map_name:
                continue
            key = 'zombie_siege' if (mode_id, scene_id) == (1001, 47) else f'{mode_id}:{scene_id}'
            label = mode_name if mode_name == map_name else f'{mode_name} · {map_name}'
            entries.append([key, label, scene_id, option_label, options, mode_id, mode_name, map_name])
    return entries


def normal_mode_settings(data, modes):
    """Export the client's room values, including the numeric rule targets."""
    result = {}
    for channel_type in (1, 2):
        rules = configs_by_mode(data['channel_roomRule'], channel_type)
        members = configs_by_mode(data['channel_roomMember'], channel_type)
        for mode_id in ids(data['channelRule'][str(channel_type)]['mode']):
            mode = modes.get(mode_id)
            if mode is None:
                continue
            parent = modes.get(int(mode.get('parentId', 0)))
            sub_mode = parent is not None and parent.get('parentId') != '0' and parent.get('virtual') != 'true'
            choices = [group for group in rules[mode_id] if group['dataType'] in (0, 1, 2)]
            choices.sort(key=lambda group: (group['dataType'] == 1, group['dataType']))
            rule = choices[0] if choices else None
            respawn = next((group for group in rules[mode_id] if group['dataType'] == 4), None)
            if not members[mode_id]:
                raise ValueError(f'Missing room capacity for mode {mode_id}')
            settings = {
                'race_type': int(parent.get('id')) if sub_mode else mode_id,
                'race_type_label': parent.get('name') if sub_mode else mode.get('name'),
                'sub_race_type': mode_id if sub_mode else 0,
                'limit_number': members[mode_id][0]['base'],
                'rule_type': rule['ruleType'] if rule else 0,
                'rule_values': {str(key): value['number'] for key, value in rule['rules'].items()} if rule else {'0': 0},
                'revive_time': next(iter(respawn['rules'].values()))['number'] if respawn else 0,
            }
            previous = result.setdefault(str(mode_id), settings)
            if previous != settings:
                raise ValueError(f'Ambiguous room values for mode {mode_id}')
    return result


def level_room_settings(data, catalog):
    levels = data['rpg_map_level_client']
    result = {}
    for category in ('adventure', 'activity'):
        for entry in catalog[category]:
            key = entry[0].partition(':')[2] or entry[0]
            level = levels[key]
            result[str(level['id'])] = {
                'scene_ids': list(ids(level['sceneId'])), 'race_type': level['raceType'],
                'transport': level['channel'],
            }
    return result


def classify_festival_entries(data, entries):
    result = {'adventure': [], 'activity': []}
    for entry in entries:
        view = str(data['rpg_festival_main'][str(entry[5])]['InterfaceType'])
        category = {'1': 'adventure', '2': 'activity'}.get(view)
        if category is None:
            raise ValueError(f'Unknown festival view for {entry[5]}')
        result[category].append(entry)
    return result


def difficulty_options(level, difficulties, *, resolved_names=None, selection=None):
    options = []
    for option_id in ids(level['difficulties']):
        row = difficulties.get(str(option_id))
        if not row or (selection is not None and option_id not in selection):
            continue
        comment = str(row.get('comment') or '').strip()
        name = resolved_names.get(str(option_id)) if resolved_names is not None else comment
        name = name or COMMON_DIFFICULTIES.get(row['difficultyType']) or comment or f'难度 {option_id}'
        options.append([option_id, name])
    return options


def adventure_entries(data, resolved_names):
    levels = data['rpg_map_level_client']
    difficulties = data['rpg_map_level_difficulty_client']
    entries = {}
    chapters = {}
    for chapter in data['rpg_map_client'].values():
        title = chapter.get('name')
        # Native chapters may span several pages with separate row IDs.
        group_id = chapters.setdefault((chapter['type'], chapter['mapId'], title), chapter['id'])
        for level_id in ids(chapter['levels']):
            level = levels.get(str(level_id))
            if level is None or level.get('channel') != 'rpg' or level_id in entries:
                continue
            options = difficulty_options(level, difficulties, resolved_names=resolved_names)
            scenes = ids(level['sceneId'])
            if options and level.get('name'):
                name = level['name']
                label = f'{title} · {name}' if title and title != name else name
                entries[level_id] = [str(level_id), label, scenes[0] if len(scenes) == 1 else None,
                                     '难度', options, group_id, title, name]
    return list(entries.values())


def adventure_multipliers(data, entries):
    difficulties = data['rpg_map_level_difficulty_client']
    multipliers = data['rpg_map_level_difficulty_multiple']
    difficulty_ids = sorted({difficulty_id for entry in entries for difficulty_id, _ in entry[4]})
    bindings = {}
    for difficulty_id in difficulty_ids:
        key = str(difficulty_id)
        value = difficulties[key].get('multipleDifficulty')
        if value is None or value == '':
            continue
        if not isinstance(value, str):
            raise ValueError(f'Invalid multiplier bindings for adventure difficulty {key}')
        tokens = value.split('|')
        if (len(tokens) != len(set(tokens))
                or not all(re.fullmatch(r'[1-9][0-9]*', token) and token in multipliers for token in tokens)):
            raise ValueError(f'Invalid multiplier bindings for adventure difficulty {key}')
        bindings[key] = [int(token) for token in tokens]
    return bindings


def activity_entries(data, as_of):
    levels = data['rpg_map_level_client']
    difficulties = data['rpg_map_level_difficulty_client']
    by_difficulty = {
        option_id: level for level in levels.values() if level.get('channel') == 'festival'
        for option_id in ids(level.get('difficulties'))
    }
    entries = []
    for event in data['rpg_festival_main'].values():
        end = event.get('endTime', '')
        if not event.get('sceneName') or not end or end[:10] < as_of.isoformat():
            continue
        option_ids = {row['difficultyId'] for row in event.get('difficultyConfigs', ())}
        matches = {by_difficulty[key]['id']: by_difficulty[key] for key in sorted(option_ids) if key in by_difficulty}
        for level_id, level in matches.items():
            options = difficulty_options(level, difficulties, selection=option_ids)
            if not options:
                continue
            scenes = ids(level['sceneId'])
            title = event['name']
            name = level['name']
            label = f'{title} · {name}' if len(matches) > 1 and title != name else title
            entries.append([f"{event['id']}:{level_id}", label, scenes[0] if len(scenes) == 1 else None,
                            '难度', options, event['id'], title, name])
    return entries


def distinguish_labels(entries):
    names = Counter(entry[1] for entry in entries)
    for entry in entries:
        options = entry[4]
        if names[entry[1]] > 1 and len(options) == 1 and options[0][1] != '默认':
            entry[1] += f' · {options[0][1]}'
        option_names = Counter(label for _, label in options)
        for option in options:
            if option_names[option[1]] > 1:
                option[1] += f'（{option[0]}）'
    names = Counter(entry[1] for entry in entries)
    for entry in entries:
        if names[entry[1]] > 1:
            entry[1] += f'（{entry[0]}）'

    group_names = Counter({entry[5]: entry[6] for entry in entries}.values())
    choices = Counter((entry[5], entry[7]) for entry in entries)
    for entry in entries:
        if group_names[entry[6]] > 1:
            entry[6] += f'（{entry[5]}）'
        if choices[entry[5], entry[7]] > 1:
            entry[7] += f'（{entry[0]}）'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_data', type=Path)
    parser.add_argument('modes_xml', type=Path, help='exported gameModeXML')
    parser.add_argument('maps_xml', type=Path, help='exported mapConfigXML')
    parser.add_argument('output', type=Path)
    parser.add_argument('--as-of', required=True, type=date.fromisoformat)
    parser.add_argument('--manifest', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'res_config_[0-9a-f]{32}\.xml', args.manifest):
        parser.error('expected the manifest filename from the client')
    data, digest = read_resource(args.game_data)
    modes = {int(mode.get('id')): mode for mode in ET.parse(args.modes_xml).getroot()}
    maps = {int(row.findtext('id')): row.findtext('name') for row in ET.parse(args.maps_xml).getroot()}
    adventure_catalog = ADVENTURE_CATALOG.read_bytes()
    resolved_names = {key: row['difficulty_name']
                      for key, row in json.loads(adventure_catalog)['difficulties'].items()}
    catalog = {
        'source': {
            'manifest': args.manifest, 'game_data': args.game_data.name, 'as_of': args.as_of.isoformat(),
            'game_data_sha256': digest,
            'modes_xml_sha256': hashlib.sha256(args.modes_xml.read_bytes()).hexdigest(),
            'maps_xml_sha256': hashlib.sha256(args.maps_xml.read_bytes()).hexdigest(),
            'adventure_catalog_sha256': hashlib.sha256(adventure_catalog).hexdigest(),
        },
        'competitive': normal_entries(data, modes, maps, 1),
        'adventure': adventure_entries(data, resolved_names),
        'challenge': normal_entries(data, modes, maps, 2),
        'activity': activity_entries(data, args.as_of),
    }
    festival = classify_festival_entries(data, catalog['activity'])
    catalog['adventure'].extend(festival['adventure'])
    catalog['activity'] = festival['activity']
    for category, entries in list(catalog.items())[1:]:
        distinguish_labels(entries)
        if not entries or len(entries) != len({entry[0] for entry in entries}):
            raise ValueError(f'Invalid {category} catalog')
        groups = set()
        for _, _, _, _, _, group_id, group_label, choice_label in entries:
            if (type(group_id) is not int or not isinstance(group_label, str) or not group_label.strip()
                    or not isinstance(choice_label, str) or not choice_label.strip()):
                raise ValueError(f'Invalid {category} room group metadata for {group_id}')
            groups.add((group_id, group_label))
        if (len(groups) != len({group_id for group_id, _ in groups})
                or len(groups) != len({group_label for _, group_label in groups})
                or len(entries) != len({(entry[5], entry[7]) for entry in entries})):
            raise ValueError(f'Ambiguous {category} room groups or choices')
        print(category, len(entries))
    catalog['adventure_multipliers'] = adventure_multipliers(data, catalog['adventure'])
    catalog['normal_modes'] = normal_mode_settings(data, modes)
    catalog['level_rooms'] = level_room_settings(data, catalog)
    args.output.write_text(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
