"""Real SSJJReader layout/nullable/component code with an in-memory RPM backend."""
import ctypes
from collections import Counter
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
plugin_root = str(ROOT / 'plugins')
if plugin_root not in sys.path:
    sys.path.insert(0, plugin_root)
from ssjj_memory_plugin.ssjj_state import SSJJReader


class Kernel:
    def __init__(self, memory):
        self.memory = memory
        self.calls = 0
        self.bytes = 0
        self.sizes = Counter()

    def ReadProcessMemory(self, handle, address, destination, size, received):
        self.calls += 1
        self.bytes += size
        self.sizes[size] += 1
        ctypes.memmove(destination, bytes(self.memory[address:address + size]), size)
        ctypes.cast(received, ctypes.POINTER(ctypes.c_size_t))[0] = size
        return True

    def CloseHandle(self, handle):
        return True


class Fixture(SSJJReader):
    """Only OpenProcess is replaced; read/field/components/map_id remain real."""
    def __init__(self, count=30, extra_components=17):
        self.memory = bytearray(8_000_000)
        self.kernel = Kernel(self.memory)
        self.handle = 1
        self.base = 0x10000
        self.next_address = 0x20000
        self._fields_cache = {}
        self.classes = {}
        self.vtables = {}
        layouts = {
            'Contexts': {'_sharedInstance': 0},
            'Shared': {'<player>k__BackingField': 16, '<battleRoom>k__BackingField': 24},
            'Context': {'_entities': 16},
            'Collection': {'_version': 16, '_lastIndex': 20, '_slots': 24},
            'Entity': {'_components': 16, '_isEnabled': 24},
            'BasicInfoComponent': {'Current': 16, 'CareerInfo': 24},
            'ThirdPersonUnityObjectsComponent': {'Animator': 16},
            'MoveComponent': {'DuckState': 16},
            'Current': {'_x': 16, '_y': 24, '_z': 32, '_scale': 40,
                        '_isBot': 48, '_clientTime': 52, '_isDead': 60,
                        '_hp': 64, '_id': 72, '_botQuality': 80},
            'Career': {'<NormalMin>k__BackingField': 16, '<NormalMax>k__BackingField': 24},
            'Vector': {'x': 16, 'y': 24, 'z': 32},
            'MapInfoComponent': {'MapInfo': 16},
            'MapInfo': {'_id': 16},
        }
        for index in range(extra_components):
            layouts['UnusedComponent' + str(index)] = {}
        for name, fields in layouts.items():
            klass = self.alloc(0x200)
            self.classes[name] = klass
            self._fields_cache[klass] = fields
            text = self.alloc(128)
            self.memory[text:text + len(name)] = name.encode('ascii')
            self.put(klass + 0x48, '<Q', text)
            vtable = self.alloc(0x80)
            self.put(vtable, '<Q', klass)
            self.vtables[name] = vtable

        self.contexts = self.classes['Contexts']
        runtime, root, static = self.alloc(32), self.alloc(256), self.alloc(32)
        self.put(self.base + 0x499c78, '<Q', root)
        self.put(root + 0xbc, '<I', 0)
        self.put(self.contexts + 0xd0, '<Q', runtime)
        self.put(runtime + 8, '<Q', self.vtables['Contexts'])
        self.put(self.contexts + 0x5c, '<I', 0)
        self.put(self.vtables['Contexts'] + 0x40, '<Q', static)
        shared = self.obj('Shared')
        self.put(static, '<Q', shared)

        low, high = self.obj('Vector'), self.obj('Vector')
        for obj, values in ((low, (-25.0, -25.0, 0.0)), (high, (25.0, 25.0, 120.0))):
            for name, value in zip(('x', 'y', 'z'), values):
                self.value(obj, name, '<d', value)
        career = self.obj('Career')
        self.value(career, '<NormalMin>k__BackingField', '<Q', low)
        self.value(career, '<NormalMax>k__BackingField', '<Q', high)
        enemies = []
        for index in range(count):
            current, basic = self.obj('Current'), self.obj('BasicInfoComponent')
            objects, move = self.obj('ThirdPersonUnityObjectsComponent'), self.obj('MoveComponent')
            self.value(basic, 'Current', '<Q', current)
            self.value(basic, 'CareerInfo', '<Q', career)
            self.value(objects, 'Animator', '<Q', 1)
            self.value(move, 'DuckState', '<i', 1)
            for name, fmt, value in (
                    ('_x', '<f', 1000.0 + index * 25), ('_y', '<f', 100.0),
                    ('_z', '<f', 519.79), ('_scale', '<f', 0.0),
                    ('_isBot', '<?', True), ('_isDead', '<?', False),
                    ('_hp', '<f', 100.0), ('_id', '<i', index + 1),
                    ('_botQuality', '<i', 3 if index == count - 1 else 0)):
                self.value(current, name, fmt, value, nullable=True)
            # _clientTime is legitimately unpublished on remote monsters.
            self.value(current, '_clientTime', '<i', 0, nullable=False)
            components = [basic, objects, move]
            components += [self.obj('UnusedComponent' + str(i)) for i in range(extra_components)]
            enemies.append(self.entity(components))
        self.value(shared, '<player>k__BackingField', '<Q', self.context(enemies))
        map_info, map_component = self.obj('MapInfo'), self.obj('MapInfoComponent')
        self.value(map_info, '_id', '<I', 100001)
        self.value(map_component, 'MapInfo', '<Q', map_info)
        self.value(shared, '<battleRoom>k__BackingField', '<Q', self.context([self.entity([map_component])]))

    def alloc(self, size):
        result = self.next_address
        self.next_address += (size + 15) // 16 * 16
        assert self.next_address < self.base + 0x499c78
        return result

    def put(self, address, fmt, value):
        struct.pack_into(fmt, self.memory, address, value)

    def obj(self, name):
        obj = self.alloc(128)
        self.put(obj, '<Q', self.vtables[name])
        return obj

    def value(self, obj, name, fmt, value, nullable=False):
        # Fixture construction is not part of the measured real reader calls.
        klass = struct.unpack_from('<Q', self.memory,
                                   struct.unpack_from('<Q', self.memory, obj)[0])[0]
        address = obj + self._fields_cache[klass][name]
        self.put(address, fmt, value)
        if nullable:
            self.put(address + struct.calcsize(fmt), '<?', True)

    def entity(self, components):
        array = self.alloc(32 + len(components) * 8)
        self.put(array + 24, '<Q', len(components))
        for i, value in enumerate(components):
            self.put(array + 32 + i * 8, '<Q', value)
        obj = self.obj('Entity')
        self.value(obj, '_components', '<Q', array)
        self.value(obj, '_isEnabled', '<?', True)
        return obj

    def context(self, entities):
        slots = self.alloc(32 + len(entities) * 16)
        self.put(slots + 24, '<Q', len(entities))
        for i, value in enumerate(entities):
            struct.pack_into('<iiQ', self.memory, slots + 32 + i * 16, i + 1, -1, value)
        collection, context = self.obj('Collection'), self.obj('Context')
        self.value(collection, '_version', '<I', 1)
        self.value(collection, '_lastIndex', '<I', len(entities))
        self.value(collection, '_slots', '<Q', slots)
        self.value(context, '_entities', '<Q', collection)
        return context

