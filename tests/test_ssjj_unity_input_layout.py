import struct
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

from tools import ssjj_unity_input_layout as layout

INSTALLED_BATTLE = Path('E:/SSJJ-4399/battle')
INPUT_MANAGER_PATH = 'SSJJ_BattleClient_Unity_Data/globalgamemanagers'
INPUT_PAYLOAD = b'InputManager axes: Mouse X, Mouse Y'
INPUT_TYPE = (13, 0, -1, layout.INPUT_TYPE_HASH)
OTHER_TYPE = (129, 0, -1, bytes(16))


def resources_file(objects, *, version=21, platform=19, unity=b'2019.4.14f1', type_tree=0,
                   types=(INPUT_TYPE, OTHER_TYPE), data_offset=None):
    """Assemble a Unity v21 resources file from (identity, payload, type index) objects."""
    metadata = bytearray(unity + b'\0')
    metadata += struct.pack('<iBi', platform, type_tree, len(types))
    for class_id, stripped, script_index, type_hash in types:
        metadata += struct.pack('<iBh', class_id, stripped, script_index) + type_hash
    metadata += struct.pack('<i', len(objects))
    rows, payloads, start = bytearray(), bytearray(), 0
    for identity, payload, type_index in objects:
        rows += bytes(-(20 + len(metadata) + len(rows)) % 4)
        rows += struct.pack('<qIIi', identity, start, len(payload), type_index)
        payloads += payload
        start += len(payload)
    metadata_size = len(metadata) + len(rows)
    if data_offset is None:
        data_offset = 20 + metadata_size + 16
    body = struct.pack('>IIII', metadata_size, data_offset + len(payloads), version,
                       data_offset) + bytes(4) + metadata + rows
    return body + bytes(data_offset - len(body)) + payloads


class UnityInputLayoutTests(unittest.TestCase):
    def test_locates_the_single_input_manager_object(self):
        data = resources_file([(1, INPUT_PAYLOAD, 0), (2, b'other', 1)])
        self.assertEqual(layout.input_object(data), INPUT_PAYLOAD)
        self.assertEqual(layout.input_object_digest(data), sha256(INPUT_PAYLOAD).hexdigest())

    def test_ignores_objects_serialized_before_the_input_manager(self):
        data = resources_file([(1, b'first', 1), (2, b'second', 1), (3, INPUT_PAYLOAD, 0)])
        self.assertEqual(layout.input_object(data), INPUT_PAYLOAD)

    def test_rejects_files_without_exactly_one_input_manager(self):
        for objects in ([], [(1, b'a', 1)], [(1, b'a', 0), (2, b'b', 0)]):
            with self.subTest(objects=len(objects)):
                data = resources_file(objects)
                with self.assertRaisesRegex(layout.UnsupportedLayout, 'InputManager'):
                    layout.input_object(data)
                self.assertFalse(layout.compatible_input(data))

    def test_rejects_unexpected_engine_identity(self):
        rejected = {
            'version': resources_file([(1, INPUT_PAYLOAD, 0)], version=22),
            'platform': resources_file([(1, INPUT_PAYLOAD, 0)], platform=13),
            'type_tree': resources_file([(1, INPUT_PAYLOAD, 0)], type_tree=1),
            'unity': resources_file([(1, INPUT_PAYLOAD, 0)], unity=b'2021.3.1f1'),
            'type_hash': resources_file([(1, INPUT_PAYLOAD, 0)], types=((13, 0, -1, bytes(16)),)),
        }
        for name, data in rejected.items():
            with self.subTest(name):
                self.assertFalse(layout.compatible_input(data))

    def test_rejects_ranges_outside_the_file(self):
        data = bytearray(resources_file([(1, INPUT_PAYLOAD, 0)]))
        struct.pack_into('<I', data, data.index(struct.pack('<qIIi', 1, 0, len(INPUT_PAYLOAD), 0)) + 12,
                         4096)
        with self.assertRaisesRegex(layout.UnsupportedLayout, 'range'):
            layout.input_object(bytes(data))

    def test_rejects_a_different_input_manager_payload(self):
        data = resources_file([(1, INPUT_PAYLOAD + b'EVIL', 0), (2, b'other', 1)])
        self.assertEqual(layout.input_object(data), INPUT_PAYLOAD + b'EVIL')
        self.assertFalse(layout.compatible_input(data))

    def test_accepts_a_payload_matching_the_verified_digest(self):
        data = resources_file([(1, INPUT_PAYLOAD, 0)])
        digest = sha256(INPUT_PAYLOAD).hexdigest()
        with mock.patch.object(layout, 'INPUT_OBJECT_SHA256', digest):
            self.assertTrue(layout.compatible_input(data))
        self.assertFalse(layout.compatible_input(data))

    def test_parses_every_installed_client_build(self):
        builds = sorted(INSTALLED_BATTLE.glob(f'*/{INPUT_MANAGER_PATH}'))
        if not builds:
            self.skipTest(f'{INSTALLED_BATTLE} is not installed')
        for path in builds:
            with self.subTest(path.parent.parent.name):
                self.assertTrue(layout.compatible_input(path.read_bytes()))

    def test_verified_digests_match_the_installed_client(self):
        self.assertEqual(layout.INPUT_OBJECT_SHA256,
                         '644d5c9750f16145ba58ef19f06477e68abb4c7a80ca8b406ed21032cf6132fe')
        self.assertEqual(layout.INPUT_TYPE_HASH.hex(), '1581501778a8f844e53040e6d04b2631')


if __name__ == '__main__':
    unittest.main()
