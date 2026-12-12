"""Extract all workbench recipes from two explicit, checksum-verified cache files.

Uses the existing Py3AMF resource reader. No game process, account data,
manufacturing, reward claims, or network requests are involved.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def _name(row, field='name'):
    name = row[field]
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f'Missing static catalog label: {field}')
    return name


def extract_catalog(tables):
    packs = dict(tables['shop_pack'])
    packs.update(tables.get('shop_pack_v2', {}))

    def item(row):
        table = {0: 'rpg_money', 3: 'shop_item', 4: 'shop_pack'}[row['type']]
        names = packs if table == 'shop_pack' else tables[table]
        return {**row, 'name': _name(names[str(row['tid'])], 'packName' if table == 'shop_pack' else 'name')}

    recipes = []
    for formula in sorted(tables['homeland_formula'].values(), key=lambda row: row['id']):
        cooldown = tables['game_cool_down_info'][str(formula['coolDownId'])]
        duration = cooldown['cooldown']
        if type(duration) is not int or duration <= 0:
            raise ValueError(f"Invalid cooldown for recipe {formula['id']}")
        pack = packs[str(formula['packId'])]
        recipes.append({
            'id': formula['id'], 'name': _name(pack, 'packName'),
            'unlock_description': _name(formula, 'dec'),
            'pack_id': formula['packId'], 'cooldown_id': formula['coolDownId'],
            'cooldown_group': cooldown['group'], 'duration_ms': duration,
            'materials': [item(row) for row in formula['inputItems']],
            'rewards': [item(row) for row in pack['items']],
        })
    return recipes


def main():
    from refresh_warehouse_catalog import read_resource

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_data', type=Path)
    parser.add_argument('game_data_other', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    tables, hashes = {}, {}
    for path in (args.game_data, args.game_data_other):
        data, checksum = read_resource(path)
        tables.update(data)
        hashes[path.name] = checksum
    recipes = extract_catalog(tables)
    result = {'source': {'files_sha256': hashes, 'tables': [
        'homeland_formula', 'game_cool_down_info', 'shop_pack', 'shop_pack_v2', 'shop_item', 'rpg_money']},
        'recipes': recipes}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Extracted {len(recipes)} workbench recipes; no game state changed.')


if __name__ == '__main__':
    main()
