"""Extract the dimensional-fissure dispatch catalog from one verified GameData.

Reads local resources only; never starts the game or requests account data.
"""
import argparse
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from refresh_warehouse_catalog import read_resource


TABLES = ('gun_spirit_expedition_task', 'gun_spirit_expedition_task_conditions',
          'shop_gun_spirit_property', 'upgrade_line', 'upgrade_system',
          'monthly_card_info', 'rpg_map_level_client',
          'rpg_map_level_difficulty_client', 'rootAvatar')


def normalize(value):
    """AMF dense arrays may arrive as lists or dictionaries indexed from zero."""
    if isinstance(value, Mapping):
        rows = {str(key): normalize(row) for key, row in value.items()}
        if rows and set(rows) == {str(index) for index in range(len(rows))}:
            return [rows[str(index)] for index in range(len(rows))]
        return rows
    if isinstance(value, (list, tuple)):
        return [normalize(row) for row in value]
    return value


def extract(tables):
    for name in TABLES:
        if not isinstance(tables.get(name), Mapping):
            raise ValueError(f'Missing GameData table: {name}')
    tasks = list(tables['gun_spirit_expedition_task'].values())
    if not tasks or len({row['id'] for row in tasks}) != len(tasks):
        raise ValueError('Dispatch task ids must be nonempty and unique')
    difficulty_ids = {str(row['diffId']) for row in tasks}
    levels, owners = {}, {}
    for key, row in tables['rpg_map_level_client'].items():
        ids = str(row.get('difficulties', '')).split('|')
        if difficulty_ids.isdisjoint(ids):
            continue
        quotas = str(row['challengeNumType']).split('|')
        maxima = str(row['challengeMaxNum']).split('|')
        if not len(ids) == len(quotas) == len(maxima):
            raise ValueError(f'Difficulty/quota configuration does not align: {key}')
        levels[str(key)] = row
        for diff_id, quota, maximum in zip(ids, quotas, maxima):
            if diff_id in difficulty_ids:
                if diff_id in owners:
                    raise ValueError(f'Dispatch difficulty has multiple owning levels: {diff_id}')
                owners[diff_id] = (row, int(quota), int(maximum))
    resolved = []
    for row in sorted(tasks, key=lambda task: task['id']):
        diff_id = str(row['diffId'])
        if diff_id not in owners or diff_id not in tables['rpg_map_level_difficulty_client']:
            raise ValueError(f'Dispatch difficulty has no complete configuration: {diff_id}')
        if row['maxContinueCount'] <= 0:
            raise ValueError(f'Invalid maximum dispatch count: {row["id"]}')
        level, quota, maximum = owners[diff_id]
        resolved.append(dict(row, levelId=level['id'], elite=level['mode'] == 2,
                             cardId=level.get('cardId', 0), cardNum=1,
                             actionPoint=level['actionPoint'],
                             challengeNumType=quota, challengeMaxNum=maximum))
    system = next(row for row in tables['upgrade_system'].values()
                  if row['systemName'] == 'gunSpiritExpedition')
    lines = {int(value) for value in str(system['expLines']).split('|')}
    upgrades = {str(key): row for key, row in tables['upgrade_line'].items()
                if row['expLine'] in lines}
    if not upgrades:
        raise ValueError('Dispatch upgrade levels are missing')
    properties = tables['shop_gun_spirit_property']
    if any(str(row['id']) not in tables['rootAvatar'] for row in properties.values()):
        raise ValueError('Gun-spirit avatar configuration is missing')
    return normalize({
        'tasks': resolved,
        'conditions': tables['gun_spirit_expedition_task_conditions'],
        'upgrades': upgrades, 'upgradeSystem': system,
        'monthlyCardInfo': tables['monthly_card_info'],
        'gunSpiritProperties': properties,
        'gunSpiritAvatars': {str(row['id']): tables['rootAvatar'][str(row['id'])]
                             for row in properties.values()},
        'levels': levels,
        'difficulties': {key: tables['rpg_map_level_difficulty_client'][key]
                         for key in sorted(difficulty_ids, key=int)},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_data', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--sha256', required=True, help='Expected SHA-256 of the source resource')
    args = parser.parse_args()
    expected = args.sha256.lower()
    raw = args.game_data.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    if len(expected) != 64 or checksum != expected:
        raise ValueError('GameData SHA-256 mismatch')
    tables, decoded_checksum = read_resource(args.game_data)  # Also verifies the filename MD5.
    if checksum != decoded_checksum:
        raise ValueError('GameData changed while being read')
    catalog = extract(tables)
    catalog['source'] = {'file': args.game_data.name, 'sha256': checksum,
                         'md5': hashlib.md5(raw).hexdigest(),
                         'tables': list(TABLES)}
    args.output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Extracted {len(catalog['tasks'])} dispatch tasks, {len(catalog['conditions'])} conditions, "
          f"{len(catalog['upgrades'])} upgrade levels and {len(catalog['gunSpiritProperties'])} gun spirits.")


if __name__ == '__main__':
    main()
