"""Persistent plugins bound recognition phases, not normal task lifetime."""
import unittest
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession, load_catalog, ROOM_ACK_SECONDS
from macroflow.execution import ssjj_rift_plugin


class PluginPhaseDeadlineTests(unittest.TestCase):
    def test_room_reply_confirmation_is_one_minute(self):
        self.assertEqual(ROOM_ACK_SECONDS, 60)
        session = RoomSession(RoomPolicy(load_catalog()))
        session.running = True
        session._set_pending(0, 'rpg', 'createRpgTeam', [])
        self.assertEqual(session.pending, ('createRpgTeam', 60))
        self.assertIsNone(session.next_request(59.9))
        self.assertTrue(session.running)
        self.assertIsNone(session.next_request(60))
        self.assertFalse(session.running)

    def test_join_rechecks_share_one_minute_instead_of_extending_it(self):
        session = RoomSession(RoomPolicy(load_catalog()))
        session.running = True
        session._set_pending(0, 'rpg', 'joinRpgRoom', [])
        for now in (45, 50, 55):
            self.assertEqual(session.next_request(now), ('rpg', 'getRpgRoomList', []))
            self.assertTrue(session.running)
        self.assertIsNone(session.next_request(59.9))
        self.assertTrue(session.running)
        self.assertIsNone(session.next_request(60))
        self.assertFalse(session.running)

    def test_rift_detection_confirmation_constants_do_not_limit_task_lifetime(self):
        for name in ('_LOAD_TIMEOUT', '_LAUNCH_TIMEOUT', '_RECONNECT_TIMEOUT', '_NATIVE_RETURN_TIMEOUT'):
            with self.subTest(phase=name):
                self.assertEqual(getattr(ssjj_rift_plugin, name), 60)

    def test_game_server_plugin_readiness_confirmation_is_one_minute(self):
        from macroflow.execution.game_server import LOBBY_WAIT_LIMIT_SECONDS
        self.assertEqual(LOBBY_WAIT_LIMIT_SECONDS, 60)

    def test_postbattle_team_confirmation_does_not_wait_forever_after_its_budget(self):
        session = RoomSession(RoomPolicy(load_catalog()))
        session.running = True
        session.battle_returned_at = 0
        session.pending = ('createRpgTeam', 60)
        self.assertTrue(session.wait_for_postbattle_team(59.9))
        self.assertTrue(session.running)
        self.assertTrue(session.wait_for_postbattle_team(60))
        self.assertFalse(session.running)
        self.assertEqual(session.phase, 'uncertain')
        self.assertEqual(session.pending, ('createRpgTeam', 60))

    def test_delayed_join_polls_never_extend_the_actual_send_budget(self):
        for schedule in ((60,), (70,), (50, 59, 60), (45, 58, 60), (100,)):
            with self.subTest(schedule=schedule):
                session = RoomSession(RoomPolicy(load_catalog()))
                session.running = True
                session._set_pending(0, 'rpg', 'joinRpgRoom', [])
                for now in schedule:
                    result = session.next_request(now)
                    if now >= 60:
                        self.assertIsNone(result)
                        self.assertFalse(session.running)
                    else:
                        self.assertTrue(session.running)

    def test_join_absolute_deadline_moves_with_pause_but_not_late_polling(self):
        session = RoomSession(RoomPolicy(load_catalog()))
        session.running = True
        session._set_pending(0, 'rpg', 'joinRpgRoom', [])
        session.pending = (session.pending[0], session.pending[1] + 60)  # Existing pause adjustment.
        self.assertIsNone(session.next_request(120))
        self.assertFalse(session.running)
