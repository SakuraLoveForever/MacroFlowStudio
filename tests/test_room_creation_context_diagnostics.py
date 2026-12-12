"""Room cancellation identifies the failed guard without disclosing credentials."""
from threading import Event
import unittest
from unittest.mock import Mock

from macroflow.execution.ssjj_room_create import RoomCreationBridge
from tools.probe_season_weekly import PassiveSeasonWeeklyClient


class RoomCreationContextDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.stop = Event()
        self.client = PassiveSeasonWeeklyClient(timeout=.01)
        self.client.stopped = self.stop
        self.bridge = self.client.bridge = RoomCreationBridge(self.client, require_unity=False)
        self.bridge.script, self.bridge.session = object(), object()
        self.bridge.master_socket, self.bridge.rpg_socket = 'master', 'rpg'
        self.bridge.socket_ports = {'master': 2000, 'rpg': 2400}
        self.bridge.socket_tokens = {'master': 910110, 'rpg': 920220}
        self.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}])
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [False])
        self.observe('rpg', 'callbackCreateRpgTeam', [1, {
            'teamId': 777, 'rpgGameDifficultyId': 1012, 'owner': {'uid': 501, 'gCid': 601, 'camp': 1},
            'teamStatus': 0,
        }])

    def observe(self, socket, name, parameters):
        with self.bridge.lock:
            self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': parameters},
                                self.bridge.socket_ports[socket])

    def test_cancelled_post_names_changed_guard_and_never_resends(self):
        for change in ('master_token', 'target_token', 'receiver_context', 'channel_socket', 'stop'):
            with self.subTest(change=change):
                self.setUp()
                context = self.client.mutation_context()
                def post(target, packet, stopped, *, before_post, **options):
                    self.assertTrue(before_post())
                    if change == 'master_token':
                        self.bridge.socket_tokens['master'] = 930330
                    elif change == 'target_token':
                        self.bridge.socket_tokens['rpg'] = 940440
                    elif change == 'receiver_context':
                        self.client.invalidate('fixture disconnect')
                    elif change == 'channel_socket':
                        self.bridge.rpg_socket = None
                    else:
                        self.stop.set()
                self.bridge._send_packet = Mock(side_effect=post)
                with self.assertRaises(InterruptedError) as error:
                    self.bridge.create_adventure_room(1012, 'secret', self.stop, camp=1,
                                                      expected_context=context, timeout=.01)
                message = str(error.exception)
                self.assertIn(change, message)
                for secret in ('secret', '910110', '920220', '930330', '940440', '501', '601'):
                    self.assertNotIn(secret, message)
                self.bridge._send_packet.assert_called_once()

    def test_same_team_status_and_early_start_callback_confirm_exactly_one_create(self):
        for early_start in (True, False):
            with self.subTest(early_start=early_start):
                self.setUp()
                def post(target, packet, stopped, *, before_post, operation):
                    self.assertEqual(operation, 'createRpgRoom')
                    self.assertTrue(before_post())
                    self.observe('rpg', 'callbackRpgTeamChangeStatus', [1])
                    if not early_start:
                        self.observe('rpg', 'callbackCreateRpgRoom', [1, None])
                    self.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'secret-token'])
                    if early_start:
                        self.observe('rpg', 'callbackCreateRpgRoom', [1, None])
                self.bridge._send_packet = Mock(side_effect=post)
                result = self.bridge.create_adventure_room(1012, 'secret', self.stop, camp=1,
                                                          expected_context=self.client.mutation_context(), timeout=.01)
                self.assertEqual((result.room_id, result.difficulty_id, result.multiple_id, result.camp,
                                  result.password_protected), ('1234', 1012, 1, 1, True))
                self.bridge._send_packet.assert_called_once()
