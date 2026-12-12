"""Room exclusions and optional VIP filtering without game or UI access."""
import unittest

from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests.test_adventure_rooms import catalog, player, room


class AdventureRoomFilteringTests(unittest.TestCase):
    def session(self):
        session = RoomSession(RoomPolicy(catalog()))
        session.start([1, 2])
        session.player, session.guild = player(), ''
        session.rooms_ready = True
        session.rooms = {'1': room()}
        session.target = room()
        session.phase, session.entered_at = 'occupied', 0
        return session

    def test_manual_return_excludes_only_identical_room_stage_and_difficulty(self):
        session = self.session()
        session.observe_manual_return()
        session.phase, session.entered_at = 'idle', None
        self.assertIsNone(session.next_request(10))
        for replacement in (room(diff=19), room(diff=26), dict(room(), multipleId=99)):
            with self.subTest(replacement=replacement):
                session.rooms = {'1': replacement}
                self.assertIsNotNone(session.next_request(11))
                session.pending = None

    def test_natural_completed_settlement_does_not_exclude_the_room(self):
        session = self.session()
        session.battle_started = True
        session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        self.assertFalse(session.skipped_rooms)

    def test_late_settlement_does_not_undo_an_explicit_manual_exit(self):
        session = self.session()
        previous = session.room_key(room(diff=19))
        session.skipped_rooms.add(previous)
        session.observe_manual_return()
        session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        self.assertEqual(session.skipped_rooms, {previous, session.room_key(room())})

    def test_explicit_new_start_clears_the_previous_runs_exclusions(self):
        session = self.session()
        session.observe_manual_return()
        session.stop()
        session.start([1])
        self.assertFalse(session.skipped_rooms)

    def test_settlement_keeps_a_room_excluded_before_the_current_battle(self):
        session = self.session()
        previous = session.room_key(room())
        session.skipped_rooms.add(previous)
        session.observe_manual_return()
        session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        self.assertEqual(session.skipped_rooms, {previous})

    def test_unknown_or_unowned_manual_return_does_not_exclude_any_room(self):
        session = self.session()
        session.target = None
        session.observe_manual_return()
        self.assertFalse(session.skipped_rooms)

    def test_vip_filter_can_be_disabled_and_uses_the_highest_other_player(self):
        session = self.session()
        session.peer_vip_enabled = False
        session.update_peer_levels([100, 100], 10, vips=[2, 6])
        self.assertIsNone(session.next_request(10))
        session.peer_vip_enabled = True
        self.assertEqual(session.next_request(10), ('battle', 'return_to_lobby', []))
        for vips in ([1, 7], [18, 1]):
            session = self.session()
            session.peer_vip_enabled = True
            session.update_peer_levels([100, 100], 10, vips=vips)
            self.assertIsNone(session.next_request(10))

    def test_unknown_stale_or_empty_vip_roster_never_proves_low_vip(self):
        for vips in (None, [None], [1, None], [], [True], [-1]):
            with self.subTest(vips=vips):
                session = self.session()
                session.peer_vip_enabled = True
                session.update_peer_levels([100] * len(vips or [1]), 10, vips=vips)
                self.assertIsNone(session.next_request(10))
        session = self.session()
        session.peer_vip_enabled = True
        session.update_peer_levels([100], 10, vips=[6])
        self.assertIsNone(session.next_request(14))

    def test_custom_vip_threshold_and_start_validation(self):
        session = self.session()
        session.start([1], peer_vip_enabled=True, min_peer_vip=18)
        session.phase, session.entered_at = 'occupied', 0
        session.update_peer_levels([100], 10, vips=[17])
        self.assertEqual(session.next_request(10)[0], 'battle')
        for threshold in (6, 19, True, 'bad'):
            with self.assertRaises(ValueError):
                session.start([1], min_peer_vip=threshold)
