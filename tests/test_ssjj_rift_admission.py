import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream
from macroflow.execution.ssjj_rift_catalog import CHAPTER_ID
from macroflow.execution.ssjj_rift_plugin import RiftRoomPlugin
from tests.helpers.adventure_transport import mock_packet_send


_DIFFICULTY = 1260011
_QUOTA = '126001'


class RiftAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.plugin = RiftRoomPlugin(SimpleNamespace())
        self.addCleanup(self.plugin.close)
        self.session = self.plugin.session
        self.session.start([CHAPTER_ID], difficulty_ids=[_DIFFICULTY])
        self.room = dict(roomId='7', rpgGameDifficultyId=_DIFFICULTY, multipleId=1,
                         capacity=6, currentUserCount=1, roomStatus=0, isPswRoom=False,
                         isTeamMember=False, isFriend=False, isBlackList=False,
                         bonus=0, rpgLevel=0)
        self.player = dict(bonus=1000, lv=20, normalActionPoint=5000,
                           challengeNumRecord={_QUOTA: 9})
        self.receive('callbackGetRpgRoomList', [self.room])
        self.update_player()
        self.receive('onGetTeamInfo', None)
        self.team = dict(teamId=10, rpgGameDifficultyId=_DIFFICULTY, multipleId=1)
        self.bridge = self.plugin.bridge
        self.bridge.script = Mock()
        self.bridge.pid = 42
        self.bridge.rpg_socket = 'rpg'
        self.bridge.socket_tokens['rpg'] = 100
        self.wire = mock_packet_send(self.bridge)
        self.plugin.battle_exit.find_battle = Mock(return_value=None)

    def receive(self, name, *params):
        self.session.receive({'functionName': name, 'parameters': params})

    def update_player(self, **changes):
        self.receive('callbackGetClientRpgUserInfo', {'rpgBean': dict(self.player, **changes)})

    def next_join(self):
        self.receive('callbackJoinRpgTeam', 1, self.team)
        request = self.plugin._next_room_request(1)
        self.assertEqual(request, ('rpg', 'joinRpgRoom', ['7', '']))
        return request

    def assert_idle_without_join(self):
        self.wire.assert_not_called()
        self.assertIsNone(self.session.pending)
        self.assertEqual(self.session.phase, 'idle')
        self.assertTrue(self.session.running)
        self.assertNotIn('7', self.session.rejected)

    def test_checks_quota_again_after_team_acknowledgment(self):
        self.assertEqual(self.plugin._next_room_request(0), ('rpg', 'createRpgTeam', [_DIFFICULTY]))
        self.update_player(challengeNumRecord={_QUOTA: 10})
        self.receive('callbackCreateRpgTeam', 1, self.team)
        self.assertIsNone(self.plugin._next_room_request(1))
        self.assert_idle_without_join()

    def test_rechecks_quota_after_battle_process_probe_then_reselects(self):
        request = self.next_join()
        self.plugin.battle_exit.find_battle.side_effect = lambda _pid: self.update_player(
            challengeNumRecord={_QUOTA: 10})
        self.plugin._send(*request)
        self.assert_idle_without_join()
        self.update_player()
        self.assertEqual(self.plugin._next_room_request(2), request)

    def test_rechecks_deleted_room_even_after_socket_was_selected(self):
        request = self.next_join()
        send_packet = self.bridge._send_packet

        def delete_before_post(*args, **kwargs):
            self.receive('callbackDeleteRpgRoom', '7')
            return send_packet(*args, **kwargs)

        with patch.object(self.bridge, '_send_packet', side_effect=delete_before_post):
            self.plugin._send(*request)
        self.assert_idle_without_join()

    def test_external_battle_state_clears_unposted_join_without_retrying(self):
        request = self.next_join()
        send_packet = self.bridge._send_packet

        def battle_before_post(*args, **kwargs):
            self.receive('callbackRpgTeamChangeStatus', 3)
            return send_packet(*args, **kwargs)

        with patch.object(self.bridge, '_send_packet', side_effect=battle_before_post):
            self.plugin._send(*request)

        self.wire.assert_not_called()
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIsNone(self.session.pending)
        self.assertIsNone(self.session.target)
        self.assertIsNone(self.session.joined_room)
        self.assertIsNone(self.session.next_request(40))
        self.assertEqual(self.session.join_checks, 0)

    def test_stale_dispatch_cannot_clear_replaced_target(self):
        request = self.next_join()
        send_packet = self.bridge._send_packet
        replacement = dict(self.session.target)
        pending = self.session.pending

        def replace_before_post(*args, **kwargs):
            self.session.target = replacement
            return send_packet(*args, **kwargs)

        with patch.object(self.bridge, '_send_packet', side_effect=replace_before_post):
            self.plugin._send(*request)

        self.wire.assert_not_called()
        self.assertIs(self.session.pending, pending)
        self.assertIs(self.session.target, replacement)

    def test_rejects_room_that_filled(self):
        request = self.next_join()
        self.receive('callbackUpdateRpgRoom', dict(self.room, currentUserCount=6))
        self.plugin._send(*request)
        self.assert_idle_without_join()

    def test_rejects_changed_room_difficulty(self):
        request = self.next_join()
        self.receive('callbackUpdateRpgRoom', dict(self.room, rpgGameDifficultyId=1260021))
        self.plugin._send(*request)
        self.assert_idle_without_join()

    def test_rejects_changed_team_difficulty(self):
        request = self.next_join()
        self.receive('callbackChangeRpgTeam', 1, 1260021, 1)
        self.plugin._send(*request)
        self.assert_idle_without_join()

    def test_rejects_deselected_stage(self):
        request = self.next_join()
        self.session.difficulty_ids = set()
        self.plugin._send(*request)
        self.assert_idle_without_join()

    def test_reselects_room_if_it_now_requires_restriction_rpc(self):
        request = self.next_join()
        self.receive('callbackGetRpgRoomList', [dict(self.room, bonus=5)])
        self.plugin._send(*request)
        self.assert_idle_without_join()
        self.assertEqual(self.plugin._next_room_request(2), ('rpg', 'joinRpgRestrictionRoom', ['7', '']))

    def test_sends_valid_room_with_one_remaining_attempt(self):
        self.plugin._send(*self.next_join())
        self.wire.assert_called_once()
        rpc = FrameStream().feed(bytes(self.wire.call_args.args[1]))[0]
        self.assertEqual(rpc['functionName'], 'joinRpgRoom')
        self.assertEqual(self.session.phase, 'joining')
        self.assertEqual(self.session.pending[0], 'joinRpgRoom')

    def test_three_definite_native_non_sends_skip_only_the_selected_room(self):
        self.receive('callbackAddRpgRoom', dict(self.room, roomId='8'))
        self.wire.side_effect = lambda *_args: 0
        request = self.next_join()
        for attempt in range(3):
            with self.assertRaises(SendContextChanged):
                self.plugin._send(*request)
            self.assertIsNone(self.session.pending)
            self.assertEqual(self.session.phase, 'idle')
            if attempt < 2:
                self.assertEqual(self.plugin._next_room_request(2 + attempt), request)

        self.assertEqual(self.session.skipped_rooms, {self.session.room_key(self.room)})
        self.assertEqual(self.plugin._next_room_request(4), ('rpg', 'joinRpgRoom', ['8', '']))

    def test_pause_during_native_non_send_does_not_count(self):
        def pause_and_resume(*_args):
            self.plugin.set_paused(True)
            self.plugin.set_paused(False)
            return 0

        self.wire.side_effect = pause_and_resume
        request = self.next_join()
        for attempt in range(3):
            with self.assertRaises(SendContextChanged):
                self.plugin._send(*request)
            self.assertEqual(self.plugin._next_room_request(2 + attempt), request)
        self.assertFalse(self.session.skipped_rooms)

    def test_unknown_send_after_two_non_sends_is_not_a_room_rejection(self):
        self.wire.side_effect = lambda *_args: 0
        request = self.next_join()
        for attempt in range(2):
            with self.assertRaises(SendContextChanged):
                self.plugin._send(*request)
            self.assertEqual(self.plugin._next_room_request(2 + attempt), request)

        self.wire.side_effect = lambda _socket, packet, _token: len(packet) - 1
        with self.assertRaisesRegex(RuntimeError, '请求结果未知'):
            self.plugin._send(*request)
        self.assertFalse(self.session.skipped_rooms)
        self.assertEqual(self.session.phase, 'uncertain')
        self.assertIsNone(self.plugin._next_room_request(4))

    def test_external_battle_before_third_native_receipt_does_not_skip_the_room(self):
        self.wire.side_effect = lambda *_args: 0
        request = self.next_join()
        for attempt in range(2):
            with self.assertRaises(SendContextChanged):
                self.plugin._send(*request)
            self.assertEqual(self.plugin._next_room_request(2 + attempt), request)

        def occupy_before_receipt(*_args):
            self.receive('callbackRpgTeamChangeStatus', 3)
            return 0

        self.wire.side_effect = occupy_before_receipt
        with self.assertRaises(SendContextChanged):
            self.plugin._send(*request)
        self.assertFalse(self.session.skipped_rooms)
        self.assertEqual(self.session.phase, 'occupied')
        self.assertIsNone(self.session.joined_room)

    def test_rechecks_high_tier_durability_and_returns_to_ordinary(self):
        high_id, multiple_id = 1260311, 10004
        high = dict(self.room, roomId='8', rpgGameDifficultyId=high_id, multipleId=multiple_id)
        high_team = dict(self.team, rpgGameDifficultyId=high_id, multipleId=multiple_id)
        self.receive('callbackAddRpgRoom', high)
        self.receive('callbackJoinRpgTeam', 1, high_team)
        profile = dict(rpgBean=dict(self.player, challengeNumRecord={_QUOTA: 6}))
        self.receive('callbackGetClientRpgUserInfo',
                     dict(profile, rpgExtBean={'durabilityNumRecord': {str(high_id): 1}}))
        request = self.plugin._next_room_request(1)
        self.assertEqual(request, ('rpg', 'joinRpgRoom', ['8', '']))

        self.receive('callbackGetClientRpgUserInfo', profile)
        self.plugin._send(*request)
        self.assert_idle_without_join()
        self.assertEqual(self.plugin._next_room_request(2), ('rpg', 'changeRpgTeam', [_DIFFICULTY]))
        self.receive('callbackChangeRpgTeam', 1, _DIFFICULTY, 1)
        self.assertEqual(self.plugin._next_room_request(3), ('rpg', 'joinRpgRoom', ['7', '']))


if __name__ == '__main__':
    unittest.main()
