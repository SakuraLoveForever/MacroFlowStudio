"""Extract classic trial, forbidden and expert mainline sweep configuration."""
import argparse
import json
from pathlib import Path

from refresh_warehouse_catalog import read_resource


def extract_mainline(tables):
    expert_ticket = 8999
    levels = {}
    monthly_raids = {rule['difficultyId'] for row in tables['monthly_card_info'].values()
                     for rule in row['raidRules']}
    for chapter in tables['rpg_map_client'].values():
        if chapter['type'] != 1:
            continue
        for key in str(chapter['levels']).split('|'):
            row = tables['rpg_map_level_client'].get(key)
            if row is None:
                continue
            for diff_id in str(row['difficulties']).split('|'):
                diff = tables['rpg_map_level_difficulty_client'][diff_id]
                if diff['difficultyType'] != 6 or not diff.get('raidSystem'):
                    continue
                if diff['raidTicket'] != expert_ticket or diff['id'] in monthly_raids:
                    raise ValueError(f'Classic expert ticket or monthly raid rule changed for {diff_id}')
                # RpgLevelMoppingData.refreshData chooses the configured raid reward multiplier.
                multiples = [int(mid) for mid in str(diff['multipleDifficulty']).split('|')
                             if tables['rpg_map_level_difficulty_multiple'][mid].get('multipleRaidExtraPack')]
                action_cost = diff.get('actionPoint', row['actionPoint'])
                elite = 11000 <= row['raceType'] < 12000
                entry_tid = row['cardId'] if elite else 0
                if (len(multiples) != 1 or not 0 < diff['raidNum'] <= 100
                        or min(action_cost, diff['raidItem']) <= 0 or (elite and entry_tid <= 0)):
                    raise ValueError(f'Unsupported classic expert sweep configuration for {diff_id}')
                option = {'id': diff['id'], 'kind': 6, 'raid_type': diff['raidType'], 'raid_max': diff['raidNum'],
                          'limit_lv': diff['limitLv'], 'multiplier': multiples[0], 'ticket_tid': expert_ticket,
                          'ticket_cost': diff['raidItem'], 'action_cost': action_cost, 'entry_tid': entry_tid}
                levels[row['id']] = {'id': row['id'], 'group': 'mainline', 'name': row['name'], 'options': [option]}
    return [levels[key] for key in sorted(levels)]


def extract(tables):
    card = tables['shop_item']['6467']
    if card.get('script') != 'useRpgVipCard' or card.get('num') != 1:
        raise ValueError('One-day adventure membership configuration changed')
    levels = {}
    for chapter in tables['rpg_map_client'].values():
        if chapter['type'] not in (2, 3):
            continue
        group = 'trial' if chapter['type'] == 2 else 'forbidden'
        for key in str(chapter['levels']).split('|'):
            row = tables['rpg_map_level_client'][key]
            ids = str(row['difficulties']).split('|')
            types = str(row['challengeNumType']).split('|')
            limits = str(row['challengeMaxNum']).split('|')
            if not len(ids) == len(types) == len(limits):
                raise ValueError('Difficulty/quota configuration does not align')
            options = []
            for diff_id, quota, maximum in zip(ids, types, limits):
                diff = tables['rpg_map_level_difficulty_client'][diff_id]
                if not diff.get('raidSystem') or diff['difficultyType'] not in (1, 2, 3):
                    continue
                options.append({'id': int(diff_id), 'kind': diff['difficultyType'],
                    'raid_type': diff['raidType'], 'raid_max': diff['raidNum'],
                    'quota_type': int(quota), 'quota_max': int(maximum),
                    'limit_lv': diff.get('limitLv', 0),
                    'pre': [int(k) for k in str(diff.get('preDifficultyId', '')).split('|') if k]})
            if options:
                levels[row['id']] = {'id': row['id'], 'group': group, 'name': row['name'],
                    'sandglass_tid': row.get('sandglassId', 0),
                    'options': sorted(options, key=lambda d: -d['kind'])}
    return {'membership_tid': card['id'], 'membership_name': card['name'],
            'levels': [levels[key] for key in sorted(levels)], 'mainline': extract_mainline(tables)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_data', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    tables, checksum = read_resource(args.game_data)
    catalog = extract(tables)
    catalog['source'] = {'file': args.game_data.name, 'sha256': checksum}
    args.output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Extracted {len(catalog['levels'])} trial/forbidden and {len(catalog['mainline'])} mainline levels")
