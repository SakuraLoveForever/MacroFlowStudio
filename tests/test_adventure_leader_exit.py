import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests.test_adventure_rooms import catalog, room


class AdventureLeaderExitTests(unittest.TestCase):
    def session(self):
        session = RoomSession(RoomPolicy(catalog()))
        session.start([1], peer_level_enabled=False, peer_vip_enabled=False)
        session.phase, session.entered_at, session.target = 'occupied', 0, room()
        return session

    def test_five_deaths_do_not_exit_and_six_actual_deaths_exit_immediately(self):
        session = self.session()
        session.update_leader({'id': 8, 'deaths': 5}, 10)
        self.assertIsNone(session.next_request(10))
        session.update_leader({'id': 8, 'deaths': 6}, 11)
        self.assertEqual(session.next_request(11), ('battle', 'return_to_lobby', []))
        self.assertIn(session.room_key(room()), session.skipped_rooms)

    def test_replaced_leader_discards_previous_players_death_count(self):
        session = self.session()
        session.update_leader({'id': 8, 'deaths': 6}, 10)
        session.update_leader({'id': 9, 'deaths': 2}, 11)
        self.assertEqual(session.leader_id, 9)
        self.assertEqual(session.leader_deaths, 2)
        self.assertIsNone(session.next_request(11))

    def test_stale_missing_and_new_round_samples_cannot_trigger_old_exit(self):
        for change in ('stale', 'missing', 'start'):
            with self.subTest(change=change):
                session = self.session()
                session.update_leader({'id': 8, 'deaths': 6}, 10)
                if change == 'missing':
                    session.update_leader(None, 11)
                elif change == 'start':
                    session.start([1])
                self.assertIsNone(session.next_request(14))

    def test_observer_leader_has_same_freshness_and_binding_lifetime_as_roster(self):
        observer = AdventureBattleExit()
        observer.process = Mock()
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=100):
            observer._message({'payload': {'kind': 'peer_levels', 'levels': [50],
                                          'leader': {'id': 8, 'deaths': 6}}}, None)
            self.assertEqual(observer.leader(), {'id': 8, 'deaths': 6})
        with patch('macroflow.execution.adventure_battle_exit.time.monotonic', return_value=104):
            self.assertIsNone(observer.leader())
        observer.close()
        self.assertIsNone(observer.leader())


if __name__ == '__main__':
    unittest.main()
