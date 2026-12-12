"""Delayed battle snapshots cannot reopen a round whose exit is in progress."""
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests import test_adventure_rooms as rooms


class AdventureExitStateBarrierTests(unittest.TestCase):
    def session(self):
        session = RoomSession(RoomPolicy(rooms.catalog()))
        session.clock = Mock(return_value=10)
        session.start([1])
        session.phase = 'occupied'
        session.entered_at = 0
        session.battle_started = session.battle_loaded = True
        session.target = rooms.room()
        return session

    @staticmethod
    def receive(session, name, *values):
        session.receive({'functionName': name, 'parameters': list(values)})

    def test_old_battle_notifications_preserve_exit_and_its_pending_request(self):
        notifications = (
            ('callBackStartRpgGame', []),
            ('callbackRpgUserChangeInGameServer', [True]),
            ('callbackRpgTeamChangeStatus', [3]),
            ('callbackEnterRpgServerSuccess', [True]),
            ('callbackEnterRpgServerSuccess', [False]),
        )
        for phase in ('exiting', 'leaving_team'):
            for name, values in notifications:
                with self.subTest(phase=phase, name=name, values=values):
                    session = self.session()
                    if phase == 'exiting':
                        session._begin_exit(10, 'return requested')
                    else:
                        session.phase = 'leaving_team'
                        session.entered_at = None
                        self.assertEqual(session.next_request(10), ('rpg', 'leaveRpgTeam', []))
                    pending = session.pending
                    self.receive(session, name, *values)
                    self.assertEqual(session.phase, phase)
                    self.assertEqual(session.pending, pending)
                    self.assertIsNone(session.snapshot()['remaining_seconds'])
                    self.assertIsNone(session.next_request(11))

    def test_late_settlement_and_return_cannot_replace_the_team_leave_ack(self):
        for order in (
                ('callbackRpgUserChangeInGameServer', 'callBackBattleEnd'),
                ('callBackBattleEnd', 'callbackRpgUserChangeInGameServer')):
            with self.subTest(order=order):
                session = self.session()
                session.phase = 'leaving_team'
                self.assertEqual(session.next_request(10), ('rpg', 'leaveRpgTeam', []))
                pending = session.pending
                for name in order:
                    self.receive(session, name, False if name == 'callbackRpgUserChangeInGameServer' else {})
                self.assertEqual(session.phase, 'leaving_team')
                self.assertEqual(session.pending, pending)
                self.assertIsNone(session.next_request(11))
                self.receive(session, 'callbackLeaveRpgTeam')
                self.assertEqual(session.phase, 'idle')
                self.assertIsNone(session.pending)

    def test_confirmed_leave_allows_a_new_join_and_battle_start(self):
        session = self.session()
        session.phase = 'leaving_team'
        session.next_request(10)
        self.receive(session, 'callbackLeaveRpgTeam')
        session.pending = ('joinRpgRoom', 40)
        self.receive(session, 'callbackJoinRpgRoom', 1)
        self.receive(session, 'callBackStartRpgGame')
        self.assertEqual(session.phase, 'occupied')
        self.assertTrue(session.battle_started)
        self.assertEqual(session.entered_at, 10)

    def test_reusing_team_ignores_old_battle_messages_until_new_join(self):
        session = self.session()
        session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        session.team_known = True
        session.confirm_battle_process_end()
        for name, values in (('callBackStartRpgGame', []),
                             ('callbackRpgUserChangeInGameServer', [True]),
                             ('callbackRpgTeamChangeStatus', [3])):
            self.receive(session, name, *values)
        self.assertEqual(session.phase, 'idle')
        self.assertFalse(session.battle_started)
        session.pending = ('joinRpgRoom', 40)
        self.receive(session, 'callbackJoinRpgRoom', 1)
        self.receive(session, 'callBackStartRpgGame')
        self.assertTrue(session.battle_started)


if __name__ == '__main__':
    unittest.main()
