"""Build page-field metadata from an explicitly supplied, already decoded lobby ABC.

Does not download code, attach to a process, or include game bytecode in output.
"""
from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ssjj_abc_metadata import parse


def _u30(data, position):
    result = 0
    for shift in range(0, 35, 7):
        value = data[position]
        position += 1
        result |= (value & 127) << shift
        if value < 128:
            return result, position
    raise ValueError('Invalid ABC operand')


def _encoded(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def scene_registry(block):
    """Recognize complete RpgUICfg construction+registration instruction sequences."""
    names, strings = block['names'], block['strings']
    cfg = names.index('FilePrivateNS:RpgView:RpgUICfg')
    register = names.index('lobby.view.rpg:RpgView:registerUI')
    method_id, method = next((i, row) for i, row in enumerate(block['methods'])
                             if 'lobby.view.rpg:RpgView.<init>' in row['owners'])
    data = bytes.fromhex(method['code_hex'])
    prefix, rows, position = b'\x5d' + _encoded(cfg) + b'\x2c', [], 0
    while (offset := data.find(prefix, position)) >= 0:
        position = offset + len(prefix)
        ui, cursor = _u30(data, position)
        if data[cursor] != 0x60:
            raise ValueError('Unexpected RpgUICfg class operand')
        cls, cursor = _u30(data, cursor + 1)
        resource = None
        if data[cursor] == 0x2c:
            resource_id, cursor = _u30(data, cursor + 1)
            resource = strings[resource_id]
        suffix = b'\x4a' + _encoded(cfg) + _encoded(3 if resource is not None else 2)
        suffix += b'\x4f' + _encoded(register) + b'\x01'
        if data[cursor:cursor + len(suffix)] != suffix or not strings[ui].startswith('UI_'):
            raise ValueError('Incomplete page registration sequence')
        rows.append({'id': strings[ui], 'class': names[cls], 'resource': resource,
                     'method': method_id, 'offset': offset})
        position = cursor + len(suffix)
    if not rows or len({row['id'] for row in rows}) != len(rows):
        raise ValueError('Missing or duplicate RPG scene registry')
    return rows


def root_registry(block):
    """Actual root-type checks in MainMediator, not a guessed menu-name list."""
    method_id, method = next((i, row) for i, row in enumerate(block['methods'])
                             if 'lobby.view.main:MainMediator.addChildSceneView' in row['owners'])
    data, rows, seen, position = bytes.fromhex(method['code_hex']), [], set(), 0
    while (offset := data.find(b'\xd1\x60', position)) >= 0:
        index, cursor = _u30(data, offset + 2)
        position = cursor
        if cursor < len(data) and data[cursor] == 0xb3:  # istypelate, not astypelate
            name = block['names'][index]
            if name not in seen:
                seen.add(name)
                rows.append({'class': name, 'method': method_id, 'offset': offset})
    if not rows:
        raise ValueError('Missing root-view type checks')
    return rows


def build_profile(abc, air):
    block = parse(abc)
    classes = {}
    for row in block['classes']:
        for position, traits, suffix in ((row['instance_position'], row['traits'], ''),
                                          (row['static_class_position'], row['static_traits'], '$')):
            slots = []
            for trait in traits:
                if trait['kind'] in (0, 6):
                    kind = trait['type_name']
                elif trait['kind'] in (4, 5):
                    kind = 'Class' if trait['kind'] == 4 else 'Function'
                else:
                    continue
                if trait['slot_id']:
                    # Such classes require actual slot IDs, not a guessed dense layout.
                    slots = None
                    break
                slots.append([trait['name'].rsplit(':', 1)[-1], kind])
            if slots is not None:
                classes[str(position)] = {'name': row['name'] + suffix,
                                           'native_name': row['name'].rsplit(':', 1)[-1] + suffix,
                                           'slots': slots}
    main_index = next(i for i, row in enumerate(block['classes']) if row['name'] == 'lobby.view.main:MainMediator')
    popup_index = next(i for i, row in enumerate(block['classes']) if row['name'] == 'lobby.manager:PopupManager')
    return {'schema': 1, 'architecture': 'ia32', 'air_sha256': sha256(air).hexdigest(),
            'abc_sha256': sha256(abc).hexdigest(), 'abc_length': len(abc),
            'class_count': len(block['classes']), 'main_position': block['classes'][main_index]['instance_position'],
            'main_index': main_index, 'popup_index': popup_index,
            'scenes': scene_registry(block), 'roots': root_registry(block), 'classes': classes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('abc', type=Path)
    parser.add_argument('--air', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    profile = build_profile(args.abc.read_bytes(), args.air.read_bytes())
    raw = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(gzip.compress(raw, mtime=0))
    print(json.dumps({key: value for key, value in profile.items() if key not in {'classes','scenes','roots'}}))
    print(f'Page registrations={len(profile["scenes"])}, field layouts={len(profile["classes"])}, compressed bytes={args.out.stat().st_size}')


if __name__ == '__main__':
    main()
