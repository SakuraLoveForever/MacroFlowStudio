from struct import pack
import unittest
from unittest.mock import Mock

from macroflow.execution.ssjj_battle_teammates import read_teammates


class TeammateHudTests(unittest.TestCase):
    def setUp(self):
        self.pointers = {1001: 1, (2, 'Current'): 3, (3, '_playerName'): 101}
        self.numbers = {}
        self.bytes = {}
        self.classes = {}
        self.names = {101: 'self'}
        self.reader = Mock(ui=4)
        self.reader.static.return_value = 1000
        self.reader.fields.return_value = {'MyPlayerEntity': 1}
        self.reader.field.side_effect = lambda obj, field: (obj, field)
        self.reader.ptr.side_effect = self.pointers.__getitem__
        self.reader.u32.side_effect = self.numbers.__getitem__
        self.reader.read.side_effect = lambda addr, _size: self.bytes[addr]
        self.reader.classof.side_effect = lambda obj: obj
        self.reader.classname.side_effect = self.classes.__getitem__
        self.verify = Mock()
        self.pve = Mock()
        self.pve.context_entities.return_value = ((6,), self.verify)
        self.pve.component_map.side_effect = lambda _reader, entity: ({'BasicInfoComponent': 2} if entity == 1
                                                                else {'PlayerInfoComponent': 7, 'MapInfoComponent': 8})

    def set_list(self, owner, name, address, entries):
        array = address + 1000
        self.pointers[owner, name] = address
        self.pointers[address, '_items'] = array
        self.numbers.update({(address, '_size'): len(entries), (address, '_version'): 1, array + 24: len(entries)})
        self.bytes[array + 32] = pack(f'<{len(entries)}Q', *entries)

    def set_names(self, component, address, start, names):
        entries = tuple(range(start, start + len(names)))
        for entry, name in zip(entries, names, strict=True):
            self.classes[entry] = 'OneKillInfoData'
            self.pointers[entry, '_playerName'] = entry + 10_000
            self.names[entry + 10_000] = name
        self.set_list(7, component, address, entries)

    def mark(self, entry, name, point, *, team=True, bot=False, scene=False, hidden=False):
        self.classes[entry] = 'SmallMapImageComponent'
        self.pointers[entry, '<Name>k__BackingField'] = entry + 2000
        self.names[entry + 2000] = name
        for flag, value in (('MyTeam', team), ('IsBot', bot), ('SceneObj', scene), ('IsHideNameAndHp', hidden)):
            self.bytes[entry, f'<{flag}>k__BackingField'] = bytes([value])
        self.bytes[entry, '<Position>k__BackingField'] = pack('<3f', *point)
        return entry

    def snapshot(self):
        return read_teammates(self.reader, self.pve, 12, lambda _reader, address: self.names[address])

    def test_only_published_allowed_markers_on_the_unique_own_side(self):
        self.set_names('Team1', 17, 20, ('self', 'mate', 'shared', 'no marker', 'bot', 'prop', 'hidden', 'not ally'))
        self.set_names('Team2', 18, 43, ('enemy', 'shared'))
        point = (10., 20., 30.)
        self.set_list(8, 'ImageList', 19, (
            self.mark(60, 'mate', point), self.mark(61, 'self', point), self.mark(62, 'enemy', point),
            self.mark(63, 'shared', point), self.mark(64, 'bot', point, bot=True),
            self.mark(65, 'prop', point, scene=True), self.mark(66, 'hidden', point, hidden=True),
            self.mark(67, 'not ally', point, team=False),
        ))
        self.assertEqual(self.snapshot(), (('mate', point), ('no marker', None), ('bot', None),
                                          ('prop', None), ('hidden', None), ('not ally', None)))
        self.verify.assert_called_once_with()

    def test_ambiguous_identity_and_conflicting_duplicate_markers(self):
        self.set_names('Team1', 17, 20, ('self', 'mate'))
        self.set_names('Team2', 18, 43, ('self',))
        first = self.mark(60, 'mate', (10., 20., 30.))
        second = self.mark(61, 'mate', (11., 21., 31.))
        self.set_list(8, 'ImageList', 19, (first, second))
        self.assertEqual(self.snapshot(), ())
        self.set_names('Team2', 18, 43, ())
        self.assertEqual(self.snapshot(), (('mate', None),))
        self.mark(61, 'mate', (10., 20., 30.))
        self.assertEqual(self.snapshot(), (('mate', (10., 20., 30.)),))

    def test_changed_native_list_version_rejects_snapshot(self):
        self.set_names('Team1', 17, 20, ('self', 'mate'))
        self.set_names('Team2', 18, 43, ())
        self.set_list(8, 'ImageList', 19, ())
        self.verify.side_effect = lambda: self.numbers.update({(17, '_version'): 2})
        with self.assertRaisesRegex(RuntimeError, '在采样期间变化'):
            self.snapshot()
