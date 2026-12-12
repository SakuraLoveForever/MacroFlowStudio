"""Extract verified gathering points and labels from local static resources."""
import argparse
import gzip
import json
from pathlib import Path


def extract_catalog(tables):
    points = sorted(tables['forever_land_pick_item'].values(), key=lambda row: row['id'])
    categories = {}
    for row in points:
        group, label = row['groupType'], row['groupName']
        if type(group) is not int or group <= 0 or not isinstance(label, str) or not label.strip():
            raise ValueError(f"Invalid gathering group for point {row['id']}")
        kind, item_id = row['pickItemType'], row['pickItemTid']
        category = {'key': f'{kind}:{item_id}', 'label': label, 'item_type': kind, 'item_id': item_id}
        if categories.setdefault(group, category) != category:
            raise ValueError(f'Inconsistent gathering group {group}')
    if len({category['key'] for category in categories.values()}) != len(categories):
        raise ValueError('A gathering item belongs to multiple groups')
    return {'categories': [categories[group] for group in sorted(categories)],
            'levels': {key: row.get('pickGrade', 0) for key, row in tables['forever_land_level'].items()},
            'points': [{key: row[key] for key in ('id', 'pickItemType', 'pickItemTid', 'pickGrade',
                                                'pickSpeed', 'pickTotal', 'pickItemNum')}
                       for row in points]}


def main():
    from refresh_warehouse_catalog import read_resource
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_data', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    tables, checksum = read_resource(args.game_data)
    catalog = extract_catalog(tables)
    catalog['source'] = {'files_sha256': {args.game_data.name: checksum},
                         'tables': ['forever_land_pick_item', 'forever_land_level']}
    args.output.write_bytes(gzip.compress(json.dumps(catalog, ensure_ascii=False,
                                        separators=(',', ':')).encode('utf-8'), mtime=0))
    print(f"Extracted {len(catalog['categories'])} categories, {len(catalog['points'])} points.")


if __name__ == '__main__':
    main()
