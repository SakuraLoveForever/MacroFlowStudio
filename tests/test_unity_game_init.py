from dataclasses import replace
import unittest

from tools.unity_game_init import BattleStream, GameInitEvidence, classify_battle_opening, classify_game_init_frame


def frame(body, *, message_id=3):
    envelope = bytes((8, message_id, 18, len(body))) + body
    return len(envelope).to_bytes(4, 'big') + envelope


SCENE_AND_LISTS = b'\x08\x7b\x12\x01p\x1a\x01w\x22\x01v'
PLAYER = SCENE_AND_LISTS + b'\x50\x00\x58\x01'
STREAM = BattleStream(pid=118, process_created_ns=1000, launch_id='launch-1', room_id=11,
                      stream_id='tcp-1', scene_id=123)


class UnityGameInitTests(unittest.TestCase):
    def classify(self, packet, *, observed=STREAM, direction='server_to_unity', expected=STREAM):
        return classify_game_init_frame(packet, expected=expected, observed=observed, direction=direction)

    def test_accepts_explicit_non_observer_on_same_launch_and_scene(self):
        self.assertEqual(self.classify(frame(PLAYER)), GameInitEvidence(scene_id=123, team=1))

    def test_rejects_missing_true_or_ambiguous_observer(self):
        for observer in (b'', b'\x50\x01', b'\x50\x02', b'\x52\x01\x00', b'\x50\x00\x50\x00'):
            with self.subTest(observer=observer):
                self.assertIsNone(self.classify(frame(SCENE_AND_LISTS + observer + b'\x58\x01')))

    def test_rejects_missing_or_non_combat_team(self):
        for team in (b'', b'\x58\x00', b'\x58\x03', b'\x58\x01\x58\x02'):
            with self.subTest(team=team):
                self.assertIsNone(self.classify(frame(SCENE_AND_LISTS + b'\x50\x00' + team)))

    def test_rejects_any_mismatch_in_independent_stream_metadata(self):
        mismatches = dict(pid=119, process_created_ns=1001, launch_id='launch-2', room_id=12,
                          stream_id='tcp-2', scene_id=124)
        for key, value in mismatches.items():
            with self.subTest(key=key):
                self.assertIsNone(self.classify(frame(PLAYER), observed=replace(STREAM, **{key: value})))
        self.assertIsNone(self.classify(frame(PLAYER), direction='client_to_server'))

    def test_rejects_same_invalid_provenance_and_wrong_scene(self):
        for changes in (dict(pid=True), dict(process_created_ns=0), dict(launch_id=''),
                        dict(room_id=0), dict(stream_id=''), dict(scene_id=124)):
            with self.subTest(changes=changes):
                invalid = replace(STREAM, **changes)
                self.assertIsNone(self.classify(frame(PLAYER), observed=invalid, expected=invalid))

    def test_rejects_other_ids_unexpected_schema_and_malformed_frames(self):
        packet = frame(PLAYER)
        for other in (frame(PLAYER, message_id=4), frame(b'\x08\x7b\x50\x00\x58\x01'),
                      frame(PLAYER + b'\x08\x7b'), frame(PLAYER.replace(b'\x01p', b'\x01\xff')),
                      frame(PLAYER + b'\x00'), frame(PLAYER + b'\x20' + b'\x80' * 11),
                      packet[:-1], packet + b'\x00', b'\x00\x00\x00\x01\x80'):
            with self.subTest(packet=other):
                self.assertIsNone(self.classify(other))

    def test_opening_requires_matching_room_data_and_the_first_explicit_combat_init(self):
        def opening(*frames):
            return classify_battle_opening(b''.join(frames), expected=STREAM, observed=STREAM,
                                           direction='server_to_unity', mode_id=3)

        room = frame(b'\x08\x03\x10\x7b', message_id=12)
        room_with_id = frame(b'\x08\x03\x10\x7b\x92\x01\x02' + b'11', message_id=12)
        init = frame(PLAYER)
        def composite_room(key):
            return frame(b'\x08\x03\x10\x7b\x92\x01' + bytes([len(key)]) + key, message_id=12)

        self.assertEqual(opening(room, init), GameInitEvidence(123, 1))
        self.assertEqual(opening(frame(b'', message_id=2), room_with_id, init), GameInitEvidence(123, 1))
        self.assertEqual(opening(composite_room(b'battle.example$1800$11'), init), GameInitEvidence(123, 1))
        for frames in ((init,), (init, room), (room, room, init),
                       (frame(b'\x08\x06\x10\x7b', message_id=12), init),
                       (frame(b'\x08\x03\x10\x7c', message_id=12), init),
                       (frame(b'\x08\x03\x10\x7b\x92\x01\x02' + b'12', message_id=12), init),
                       (composite_room(b'battle.example$11$12'), init),
                       (composite_room(b'battle.example$70000$11'), init),
                       (composite_room(b'battle.example$11'), init),
                       (frame(b'\x08\x03\x10\x7b\x10\x7b', message_id=12), init),
                       (room, init[:-1]),
                       (room, frame(PLAYER.replace(b'\x50\x00', b'\x50\x01')), init)):
            with self.subTest(frames=frames):
                self.assertIsNone(opening(*frames))
        self.assertIsNone(classify_battle_opening(room + init, expected=STREAM, observed=replace(STREAM, pid=119),
                                                  direction='server_to_unity', mode_id=3))
