"""Classify captured Unity startup frames for offline diagnostics.

Message IDs 3 and 12 come from historical Unity captures. Current-build
dispatch must be verified before this diagnostic is used as a release gate.
"""

from dataclasses import dataclass, field
import re


_ARCHIVED_GAME_INIT_ID = 3
_ARCHIVED_ROOM_DATA_ID = 12
_MAX_FRAME_BYTES = 1024 * 1024


@dataclass(frozen=True)
class BattleStream:
    """Externally established launch and exact TCP incarnation, with opaque IDs."""

    pid: int
    process_created_ns: int
    launch_id: str = field(repr=False)
    room_id: int
    stream_id: str = field(repr=False)
    scene_id: int

    def _valid(self):
        return (all(type(value) is int and value > 0 for value in
                    (self.pid, self.process_created_ns, self.room_id, self.scene_id))
                and self.scene_id < 2**31
                and all(type(value) is str and value.strip() for value in
                        (self.launch_id, self.stream_id)))


@dataclass(frozen=True)
class GameInitEvidence:
    """The frame explicitly names a combat participant and team in this scene."""

    scene_id: int
    team: int


def _varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        part = data[pos]
        pos += 1
        value |= (part & 127) << shift
        if part < 128 and value < 2**64:
            return value, pos
    raise ValueError('invalid protobuf varint')


def _fields(data):
    pos = 0
    while pos < len(data):
        key, pos = _varint(data, pos)
        tag, wire = divmod(key, 8)
        if not 0 < tag < 2**29:
            raise ValueError('invalid protobuf tag')
        if wire == 0:
            value, pos = _varint(data, pos)
        else:
            if wire == 2:
                width, pos = _varint(data, pos)
            elif wire in (1, 5):
                width = 8 if wire == 1 else 4
            else:
                raise ValueError('unsupported protobuf wire type')
            end = pos + width
            if end > len(data):
                raise ValueError('truncated protobuf field')
            value, pos = data[pos:end], end
        yield tag, wire, value


def _apc_envelope(frame):
    if type(frame) is not bytes or not 4 < len(frame) <= _MAX_FRAME_BYTES:
        raise ValueError('invalid APC frame size')
    if int.from_bytes(frame[:4], 'big') != len(frame) - 4:
        raise ValueError('invalid APC length prefix')
    envelope = {}
    for tag, wire, value in _fields(memoryview(frame)[4:]):
        if tag in envelope or (tag, wire) not in ((1, 0), (2, 2)):
            raise ValueError('invalid APC field')
        envelope[tag] = value
    if len(envelope) != 2:
        raise ValueError('incomplete APC envelope')
    return envelope[1], envelope[2]


def _parse_game_init_body(body):
    scalars = {}
    text_tags = set()
    for tag, wire, value in _fields(body):
        if tag in (1, 10, 11):  # sceneId, isObserver, team
            if tag in scalars or wire != 0:
                return None
            scalars[tag] = value
        elif 2 <= tag <= 8:  # Repeated UTF-8 strings in the shipped contract.
            if wire != 2:
                return None
            bytes(value).decode('utf-8')
            text_tags.add(tag)
    scene = scalars.get(1, 0)
    team = scalars.get(11)
    if 0 < scene < 2**31 and scalars.get(10) == 0 and team in (1, 2) and len(text_tags) >= 3:
        return GameInitEvidence(scene, team)
    return None


def _parse_game_init_frame(frame):
    try:
        message_id, body = _apc_envelope(frame)
        return _parse_game_init_body(body) if message_id == _ARCHIVED_GAME_INIT_ID else None
    except (IndexError, ValueError):
        return None


def _same_server_stream(expected, observed, direction):
    return (direction == 'server_to_unity' and type(expected) is BattleStream and type(observed) is BattleStream
            and expected._valid() and observed._valid() and expected == observed)


def classify_game_init_frame(frame: bytes, *, expected: BattleStream, observed: BattleStream,
                             direction: str) -> GameInitEvidence | None:
    """Require independent current launch, scene, and gap-free stream provenance.

    The caller binds the complete frame and its direction to the observed TCP
    incarnation. Neither metadata record may be derived from the frame itself.
    """
    if not _same_server_stream(expected, observed, direction):
        return None
    evidence = _parse_game_init_frame(frame)
    return evidence if evidence is not None and evidence.scene_id == expected.scene_id else None


def _opening_room_matches(body, expected, mode_id):
    values = {}
    for tag, wire, value in _fields(body):
        if tag in (1, 2, 18):  # RaceType, SceneId, RoomId
            if tag in values or wire != (2 if tag == 18 else 0):
                return False
            values[tag] = value
    if values.get(1) != mode_id or values.get(2) != expected.scene_id:
        return False
    if 18 not in values:
        return True
    room = bytes(values[18])
    expected_id = str(expected.room_id).encode('ascii')
    if room == expected_id:
        return True
    composite = re.fullmatch(rb'[A-Za-z0-9.-]+\$([0-9]{1,5})\$([0-9]+)', room)
    return composite is not None and 0 < int(composite[1]) <= 65535 and composite[2] == expected_id


def classify_battle_opening(opening: bytes, *, expected: BattleStream, observed: BattleStream,
                            direction: str, mode_id: int) -> GameInitEvidence | None:
    """Check RoomData and the first GameInit in a gap-free server TCP prefix.

    Capture must start at the first server payload of the independently bound
    TCP connection. RoomData may omit RoomId, so the native launch must still
    establish the same room. This is an offline diagnostic for archived IDs.
    """
    if (not _same_server_stream(expected, observed, direction) or type(mode_id) is not int
            or not 0 < mode_id < 2**31 or type(opening) is not bytes or len(opening) > _MAX_FRAME_BYTES):
        return None
    pos = 0
    room_matches = False
    try:
        while pos + 4 < len(opening):
            size = int.from_bytes(opening[pos:pos + 4], 'big')
            end = pos + 4 + size
            message_id, body = _apc_envelope(opening[pos:end])
            if message_id == _ARCHIVED_ROOM_DATA_ID:
                if room_matches or not _opening_room_matches(body, expected, mode_id):
                    return None
                room_matches = True
            elif message_id == _ARCHIVED_GAME_INIT_ID:
                evidence = _parse_game_init_body(body) if room_matches else None
                return evidence if evidence is not None and evidence.scene_id == expected.scene_id else None
            pos = end
    except (IndexError, ValueError):
        pass
    return None
