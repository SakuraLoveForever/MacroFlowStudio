"""Read-only ABC 46.16 metadata/bytecode inventory, not an ActionScript evaluator."""
import hashlib
import json
import struct
import sys
from pathlib import Path

class Reader:
    def __init__(self, data):
        self.data, self.pos = data, 0
    def take(self, size):
        if size < 0 or self.pos + size > len(self.data):
            raise ValueError('Truncated ABC')
        value = self.data[self.pos:self.pos+size]
        self.pos += size
        return value
    def byte(self):
        return self.take(1)[0]
    def u30(self):
        value = 0
        for shift in range(0, 35, 7):
            byte = self.byte()
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError('Invalid variable integer')

def parse(data):
    r = Reader(data)
    if r.take(4) != b'\x10\x00\x2e\x00':
        raise ValueError('Only observed ABC 46.16 is supported')
    for _ in range(2):
        for _ in range(max(0, r.u30()-1)):
            r.u30()
    r.take(max(0, r.u30()-1) * 8)
    strings = [''] + [r.take(r.u30()).decode('utf-8') for _ in range(max(0, r.u30()-1))]
    namespaces = [None] + [(r.byte(), r.u30()) for _ in range(max(0, r.u30()-1))]
    nssets = [None] + [[r.u30() for _ in range(r.u30())] for _ in range(max(0, r.u30()-1))]
    multinames = [None]
    for _ in range(max(0, r.u30()-1)):
        kind = r.byte()
        if kind in (7, 13, 9, 14):
            value = (r.u30(), r.u30())
        elif kind in (15, 16, 27, 28):
            value = (r.u30(),)
        elif kind in (17, 18):
            value = ()
        elif kind == 29:
            value = (r.u30(), [r.u30() for _ in range(r.u30())])
        else:
            raise ValueError(f'Unknown multiname {kind:x}')
        multinames.append((kind, value))
    def name(index):
        if not index:
            return '*'
        kind, values = multinames[index]
        if kind in (7, 13):
            ns, text = values
            uri = strings[namespaces[ns][1]] if ns else ''
            return (uri + ':' if uri else '') + strings[text]
        if kind in (9, 14, 15, 16):
            return strings[values[0]]
        if kind == 29:
            return name(values[0]) + '.<' + ','.join(name(v) for v in values[1]) + '>'
        return '<runtime-set>'
    names = [name(index) for index in range(len(multinames))]
    methods = []
    for _ in range(r.u30()):
        count, result = r.u30(), r.u30()
        args = [names[r.u30()] for _ in range(count)]
        method_name, flags = strings[r.u30()], r.byte()
        if flags & 8:
            for _ in range(r.u30()):
                r.u30(); r.byte()
        if flags & 128:
            for _ in range(count):
                r.u30()
        methods.append({'name': method_name, 'args': args, 'result': names[result], 'owners': [], 'flags': flags})
    for _ in range(r.u30()):
        r.u30()
        count = r.u30()
        for _ in range(count * 2):
            r.u30()
    def traits(owner):
        position = r.pos
        rows = []
        for _ in range(r.u30()):
            qname, tag = r.u30(), r.byte()
            kind, attrs = tag & 15, tag >> 4
            row = {'name': names[qname], 'kind': kind}
            if kind in (0, 6):
                row.update(slot_id=r.u30(), type_name=names[r.u30()])
                row['value_index'] = r.u30()
                if row['value_index']:
                    row['value_kind'] = r.byte()
                    if row['value_kind'] == 1:
                        row['constant'] = strings[row['value_index']]
            elif kind in (1, 2, 3):
                row.update(dispatch_id=r.u30(), method=r.u30())
                methods[row['method']]['owners'].append(owner + '.' + row['name'])
            elif kind in (4, 5):
                row.update(slot_id=r.u30(), index=r.u30())
            else:
                raise ValueError(f'Unknown trait kind {kind}')
            if attrs & 4:
                for _ in range(r.u30()):
                    r.u30()
            rows.append(row)
        return position, rows
    classes = []
    for _ in range(r.u30()):
        instance_position = r.pos
        qname, parent, flags = r.u30(), r.u30(), r.byte()
        if flags & 8:
            r.u30()
        interfaces = [names[r.u30()] for _ in range(r.u30())]
        init = r.u30()
        methods[init]['owners'].append(names[qname] + '.<init>')
        pos, rows = traits(names[qname])
        classes.append({'name': names[qname], 'parent': names[parent], 'flags': flags,
                        'interfaces': interfaces, 'instance_position': instance_position,
                        'traits_position': pos, 'traits': rows})
    for cls in classes:
        cls['static_class_position'] = r.pos
        init = r.u30()
        methods[init]['owners'].append(cls['name'] + '.<class-init>')
        cls['static_position'], cls['static_traits'] = traits(cls['name'] + '$')
    for _ in range(r.u30()):
        init = r.u30()
        traits('<script>')
    for _ in range(r.u30()):
        index = r.u30()
        for _ in range(4):
            r.u30()
        length = r.u30()
        methods[index]['code_offset'] = r.pos
        methods[index]['code_hex'] = r.take(length).hex()
        for _ in range(r.u30()):
            for _ in range(5):
                r.u30()
        traits('<activation>')
    if r.pos != len(data):
        raise ValueError(f'ABC trailing bytes {len(data)-r.pos}')
    return {'strings': strings, 'names': names, 'classes': classes, 'methods': methods}

if __name__ == '__main__':
    source = Path(sys.argv[1])
    data = source.read_bytes()
    block = parse(data)
    output = source.with_suffix('.metadata.json')
    output.write_text(json.dumps([block], ensure_ascii=False), encoding='utf-8')
    print(json.dumps({'source_sha256': hashlib.sha256(data).hexdigest(), 'output': str(output),
                      'classes': len(block['classes']), 'methods': len(block['methods'])}))
