"""Identify the serialized Unity InputManager that defines the mouse axes.

Installed SSJJ battle builds serialize identical input axes while their
unrelated asset metadata differs, so the mouse layout is identified by the
InputManager object bytes instead of the whole-file digest.
"""
import struct
from hashlib import sha256

UNITY_VERSION = b'2019.4.14f1'
PLATFORM_WINDOWS = 19
INPUT_CLASS_ID = 13
INPUT_TYPE_HASH = bytes.fromhex('1581501778a8f844e53040e6d04b2631')
INPUT_OBJECT_SHA256 = '644d5c9750f16145ba58ef19f06477e68abb4c7a80ca8b406ed21032cf6132fe'
TYPE_LIMIT = 4096
OBJECT_LIMIT = 16384


class UnsupportedLayout(ValueError):
    pass


class _Cursor:
    def __init__(self, data, start, end):
        self.data, self.cursor, self.end = data, start, end

    def read(self, fmt):
        size = struct.calcsize(fmt)
        if self.cursor + size > self.end:
            raise UnsupportedLayout(f'truncated {fmt} at {self.cursor}')
        values = struct.unpack_from(fmt, self.data, self.cursor)
        self.cursor += size
        return values

    def align(self):
        self.cursor = (self.cursor + 3) & ~3

    def string(self):
        try:
            terminator = self.data.index(b'\0', self.cursor, min(self.end, self.cursor + 64))
        except ValueError:
            raise UnsupportedLayout('unterminated version string') from None
        text = self.data[self.cursor:terminator]
        self.cursor = terminator + 1
        return text


def input_object(data):
    """Return the serialized InputManager payload of a Unity v21 resources file."""
    data = bytes(data)
    if len(data) < 20:
        raise UnsupportedLayout('truncated header')
    metadata_size, file_size, version, data_offset = struct.unpack_from('>IIII', data, 0)
    if version != 21 or file_size != len(data) or data[16:20] != bytes(4):
        raise UnsupportedLayout(f'unexpected header version {version}')
    if not 20 < metadata_size + 20 <= data_offset <= len(data):
        raise UnsupportedLayout('metadata size out of range')
    header = _Cursor(data, 20, metadata_size + 20)
    if header.string() != UNITY_VERSION:
        raise UnsupportedLayout('unexpected Unity version')
    platform, type_tree, type_count = header.read('<iBi')
    if platform != PLATFORM_WINDOWS or type_tree or not 0 < type_count <= TYPE_LIMIT:
        raise UnsupportedLayout('unexpected platform or type tree')
    types = []
    for _ in range(type_count):
        class_id, stripped, script_index = header.read('<iBh')
        if class_id == 114:
            header.read('<16s')
        (type_hash,) = header.read('<16s')
        types.append((class_id, stripped, script_index, type_hash))
    (count,) = header.read('<i')
    if not 0 <= count <= OBJECT_LIMIT:
        raise UnsupportedLayout(f'unexpected object count {count}')
    identities, inputs = set(), []
    for _ in range(count):
        header.align()
        identity, start, size, type_id = header.read('<qIIi')
        if identity in identities or not 0 <= type_id < len(types):
            raise UnsupportedLayout('unexpected object entry')
        identities.add(identity)
        if data_offset + start + size > len(data):
            raise UnsupportedLayout('object range out of file')
        if types[type_id][0] != INPUT_CLASS_ID:
            continue
        if types[type_id] != (INPUT_CLASS_ID, 0, -1, INPUT_TYPE_HASH):
            raise UnsupportedLayout('unexpected InputManager type')
        inputs.append(data[data_offset + start:data_offset + start + size])
    if len(inputs) != 1:
        raise UnsupportedLayout(f'{len(inputs)} InputManager objects')
    return inputs[0]


def input_object_digest(data):
    return sha256(input_object(data)).hexdigest()


def compatible_input(data):
    try:
        return input_object_digest(data) == INPUT_OBJECT_SHA256
    except (struct.error, ValueError):
        return False
