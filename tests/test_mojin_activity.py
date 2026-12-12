from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from macroflow.execution.adventure_protocol import FrameStream, WEEKLY_SELF_RANK_ID, arguments
from macroflow.execution.mojin_activity import MojinRoomCreationBridge
from macroflow.execution.ssjj_room_create import FestivalMatchBusy
from tools import ssjj_create_room as cli


class MojinRoomCreationTests(TestCase):
    def setUp(self):
        self.bridge = MojinRoomCreationBridge(Mock(), require_unity=False)
        self.bridge.script, self.bridge.session = object(), object()
        self.bridge.pid = 300
        self.bridge._process_identity = (300, 100.0)
        self.bridge.master_socket = 'master'
        self.bridge.socket_ports = {'master': 2000, 'other': 2303}
        self.bridge.socket_tokens = {'master': 1, 'other': 2}
        self.bridge._adventure_user = self.bridge._normal_account(), '512'
        self.stop = Event()

    def receive(self, sock, name, params):
        with self.bridge.lock:
            self.bridge.observe(sock, 'in', {'functionName': name, 'parameters': params},
                                self.bridge.socket_ports[sock])

    def test_only_explicit_busy_rejection_survives_activity_entry_for_retry(self):
        bridge = self.bridge
        bridge.festival_socket = 'other'
        bridge._festival_entry_target = bridge._send_target('master')
        bridge._festival_entry_account = bridge._normal_account()
        team = {'teamId': 610, 'ownerId': 1000200000003.0, 'festivalId': 68,
                'difficultyId': 100021, 'teamStatus': 0}
        connection = MagicMock()
        connection.__enter__.return_value = Mock(bridge=bridge), bridge.pid

        def confirm_owner(*_, **__):
            bridge._owner_reply = (bridge._normal_account(), bridge.adventure_user_id), '1000200000003'

        for code, error_type in ((-10, FestivalMatchBusy), (-3, cli.RoomEntryError)):
            operations = []

            def post(target, packet, stopped, *, operation, before_post):
                with bridge.lock:
                    self.assertTrue(before_post())
                operations.append(operation)
                if operation == 'createFestivalChannelTeam':
                    self.receive('other', 'callbackCreateChannelTeam', [1, team])
                else:
                    self.receive('other', 'callbackStartChannelGameFail', [code])
                return True

            bridge._send_packet = Mock(side_effect=post)
            with (self.subTest(code=code),
                  patch.object(cli, '_room_connection', return_value=connection),
                  patch.object(cli, '_require_no_battle'),
                  patch.object(cli, '_confirm_festival_channel'),
                  patch.object(bridge, 'confirm_festival_owner', side_effect=confirm_owner),
                  self.assertRaises(error_type)):
                cli.create_and_enter_activity(festival_id=68, difficulty_id=100021, scene_id=109000,
                                              stopped=self.stop, report=Mock())
            self.assertEqual(operations, ['createFestivalChannelTeam', 'startFestivalGame'])

    def test_other_activity_busy_error_keeps_the_room_entry_wrapper(self):
        entry = next(item for category in ('adventure', 'activity') for item in cli.room_entries(category)
                     if item.transport == 'festival' and item.map_id != 109000)
        client = Mock()
        client.bridge.create_festival_room.side_effect = FestivalMatchBusy('busy')
        connection = MagicMock()
        connection.__enter__.return_value = client, 300
        with (patch.object(cli, '_room_connection', return_value=connection),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, '_confirm_festival_channel'),
              self.assertRaises(cli.RoomEntryError)):
            cli.create_and_enter_activity(festival_id=entry.group_id, difficulty_id=entry.options[0][0],
                                          scene_id=entry.map_id, stopped=self.stop, report=Mock())

    def test_uses_unique_same_host_connection_only_after_festival_callback(self):
        target_peer = '192.0.2.1'
        remote = SimpleNamespace(ip=target_peer, port=2303)
        process = Mock(**{'create_time.return_value': 100.0,
                          'net_connections.return_value': [SimpleNamespace(raddr=remote, status='ESTABLISHED')]})
        self.bridge._send_packet = Mock(return_value=True)
        self.bridge.enter_festival(self.stop)
        self.receive('master', 'callbackGetGameChannelServerInfo',
                     [1, {'type': 'festival', 'domain': target_peer, 'port': 2308}])
        with patch('macroflow.execution.mojin_activity.psutil.Process', return_value=process), \
                patch('macroflow.execution.adventure_bridge.time.monotonic', return_value=10**10):
            self.assertTrue(self.bridge.probe_festival(self.stop))
        packet = self.bridge._send_packet.call_args.args[1]
        self.assertEqual(self.bridge._send_packet.call_args.args[0], (self.bridge.script, 'other', 2))
        self.assertEqual(FrameStream().feed(packet)[0]['functionName'], 'getForeverLandUserBean')
        self.assertIsNone(self.bridge.festival_socket)
        self.receive('other', 'callbackGetForeverLandUserBean', [{'level': 1}])
        self.assertEqual(self.bridge.festival_socket, 'other')

    def test_rank_owner_must_come_from_current_master_session(self):
        self.bridge.festival_socket = 'other'
        response = [1, WEEKLY_SELF_RANK_ID, {'infoBean': {'operatorId': 1, 'loginId': 2, 'charId': 3}}]

        def request(role, name, params, stopped, *, before_post):
            self.assertEqual((role, name, params, stopped),
                             ('master', 'getReducedRankOverviewInfo', [WEEKLY_SELF_RANK_ID], self.stop))
            self.assertTrue(before_post())
            self.receive('other', 'callbackGetMyRankOverviewInfo', response)
            self.assertIsNone(self.bridge._festival_owner_id())
            self.receive('master', 'callbackGetMyRankOverviewInfo', [1, WEEKLY_SELF_RANK_ID + 1, response[2]])
            self.assertIsNone(self.bridge._festival_owner_id())
            self.receive('master', 'callbackGetMyRankOverviewInfo', response)
            return True

        self.bridge.send = Mock(side_effect=request)
        self.bridge.confirm_festival_owner(self.stop)
        self.assertEqual(self.bridge._festival_owner_id(), '1000200000003')
        self.assertEqual(self.bridge.adventure_user_id, '512')
        self.bridge.socket_tokens['master'] = 3
        self.assertIsNone(self.bridge._festival_owner_id())

    def test_creates_and_starts_only_the_confirmed_global_characters_team(self):
        bridge = self.bridge
        bridge.festival_socket = 'other'
        bridge._festival_entry_target = bridge._send_target('master')
        bridge._festival_entry_account = bridge._normal_account()
        bridge._owner_reply = (bridge._normal_account(), bridge.adventure_user_id), '1000200000003'
        team = {'teamId': 610, 'ownerId': 1000200000003.0, 'festivalId': 68,
                'difficultyId': 100021, 'teamStatus': 0}

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(target, bridge._send_target('other'))
            self.assertIs(stopped, self.stop)
            with bridge.lock:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            if operation == 'createFestivalChannelTeam':
                self.assertEqual(message['functionName'], operation)
                self.assertEqual(arguments(message), [68, 100021])
                self.receive('other', 'callbackCreateChannelTeam', [1, team | {'ownerId': 512}])
                self.assertIsNone(bridge._festival_team_key())
                self.receive('other', 'callbackCreateChannelTeam', [1, team])
            else:
                self.assertEqual((operation, message['functionName']), ('startFestivalGame', 'startGame'))
                self.assertEqual(bridge._festival_team_key(), ('610', '1000200000003', 68, 100021))
                self.receive('other', 'callbackStartChannelGame', [620, 'battle', 2308, 'a', 'b'])
            return True

        bridge._send_packet = Mock(side_effect=post)
        receipt = bridge.create_festival_room(68, 100021, self.stop)
        self.assertEqual((receipt.room_id, receipt.festival_id, receipt.difficulty_id), ('620', 68, 100021))
        self.assertEqual(bridge._send_packet.call_count, 2)

    def test_existing_team_is_left_with_the_clients_empty_argument_vector_before_recreating(self):
        bridge = self.bridge
        bridge.festival_socket = 'other'
        bridge._festival_entry_target = bridge._send_target('master')
        bridge._festival_entry_account = bridge._normal_account()
        bridge._owner_reply = (bridge._normal_account(), bridge.adventure_user_id), '1000200000003'
        team = {'teamId': 610, 'ownerId': 1000200000003.0, 'festivalId': 68,
                'difficultyId': 100021, 'teamStatus': 0}
        operations = []

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(target, bridge._send_target('other'))
            self.assertIs(stopped, self.stop)
            with bridge.lock:
                self.assertTrue(before_post())
            operations.append(operation)
            message, = FrameStream().feed(packet)
            if operation == 'createFestivalChannelTeam':
                if len(operations) == 1:
                    self.receive('other', 'callbackCreateChannelTeam', [-2, None])
                else:
                    self.receive('other', 'callbackCreateChannelTeam', [1, team])
            elif operation == 'leaveFestivalTeam':
                # TeamChannelLogic.leaveTeam passes NewArray(0) to callRemote.
                self.assertEqual(message['functionName'], 'leaveChannelTeam')
                self.assertEqual(message['parameters'], [])
                self.receive('master', 'callbackLeaveChannelTeam', [])
                self.assertIsNone(bridge._room_operation.result)
                self.receive('other', 'callbackLeaveChannelTeam', None)
            else:
                self.assertEqual(operation, 'startFestivalGame')
                self.receive('other', 'callbackStartChannelGame', [620, 'battle', 2308, 'a', 'b'])
            return True

        bridge._send_packet = Mock(side_effect=post)
        receipt = bridge.create_festival_room(68, 100021, self.stop)
        self.assertEqual(receipt.room_id, '620')
        self.assertEqual(operations, ['createFestivalChannelTeam', 'leaveFestivalTeam',
                                      'createFestivalChannelTeam', 'startFestivalGame'])

    def test_existing_team_is_not_recreated_without_its_leave_receipt(self):
        bridge = self.bridge
        bridge.festival_socket = 'other'
        bridge._festival_entry_target = bridge._send_target('master')
        bridge._festival_entry_account = bridge._normal_account()
        bridge._owner_reply = (bridge._normal_account(), bridge.adventure_user_id), '1000200000003'
        operations = []

        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            operations.append(operation)
            if operation == 'createFestivalChannelTeam':
                self.receive('other', 'callbackCreateChannelTeam', [-2, None])
            return True

        bridge._send_packet = Mock(side_effect=post)
        with self.assertRaises(TimeoutError):
            bridge.create_festival_room(68, 100021, self.stop, timeout=.001)
        self.assertEqual(operations, ['createFestivalChannelTeam', 'leaveFestivalTeam'])
