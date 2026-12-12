"""Adventure camp changes require the actual player's exact server notification."""
from threading import Event
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_protocol import FrameStream, arguments
from macroflow.execution.ssjj_room_create import RoomCreationBridge


class AdventureCampSelectionTests(TestCase):
    def setUp(self):
        self.bridge = RoomCreationBridge(Mock(), require_unity=False)
        self.bridge.script, self.bridge.session = object(), object()
        self.bridge.master_socket, self.bridge.normal_socket = 'master', None
        self.bridge.rpg_socket = 'rpg'
        self.bridge.socket_ports = {'master': 2000, 'rpg': 2400}
        self.bridge.socket_tokens = {'master': 1, 'rpg': 4}
        self.stopped = Event()
        self.observe('callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}], socket='master')
        self.observe('callbackEnterRpgServerSuccess', [False])

    def observe(self, name, params, *, socket='rpg'):
        with self.bridge.lock:
            self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': params},
                                self.bridge.socket_ports[socket])

    def team(self, camp=2, team_id=777):
        self.observe('callbackCreateRpgTeam', [1, {
            'teamId': team_id, 'owner': {'uid': 501, 'gCid': 9001, 'camp': camp},
            'rpgGameDifficultyId': 1016, 'multipleId': 101601, 'teamStatus': 0,
        }])

    def test_team_preparation_then_exact_camp_ack_then_room_creation(self):
        operations = []

        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            operations.append(operation)
            if operation == 'createMultipleRpgTeam':
                self.assertEqual(arguments(message), [1016, 101601])
                self.team(2)
            elif operation == 'changeRpgCamp':
                self.assertEqual(arguments(message), [1])
                self.observe('callbackRpgUserChangeTeam', [9001, 1])
            else:
                self.assertEqual(operation, 'createRpgRoom')
                self.assertEqual(arguments(message), [1016, '132'])
                self.observe('callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet = Mock(side_effect=post)
        receipt = self.bridge.create_adventure_room(1016, '132', self.stopped,
                                                   multiple_id=101601, camp=1, timeout=.02)
        self.assertEqual(operations, ['createMultipleRpgTeam', 'changeRpgCamp', 'createRpgRoom'])
        self.assertEqual((receipt.room_id, receipt.multiple_id, receipt.camp), ('1234', 101601, 1))

    def test_confirmed_target_camp_and_none_skip_redundant_change(self):
        for selected in (2, None):
            with self.subTest(camp=selected):
                self.setUp()
                self.team(2)

                def post(target, packet, stopped, *, operation, before_post):
                    self.assertEqual(operation, 'createRpgRoom')
                    self.assertTrue(before_post())
                    self.observe('callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

                self.bridge._send_packet = Mock(side_effect=post)
                receipt = self.bridge.create_adventure_room(1016, '', self.stopped,
                                                           multiple_id=101601, camp=selected, timeout=.02)
                self.assertEqual(receipt.camp, 2)
                self.bridge._send_packet.assert_called_once()

    def test_wrong_player_or_camp_notification_never_releases_room_request(self):
        for acknowledgement in ([9002, 1], [9001, 2]):
            with self.subTest(acknowledgement=acknowledgement):
                self.setUp()
                self.team(2)

                def post(target, packet, stopped, *, operation, before_post):
                    self.assertEqual(operation, 'changeRpgCamp')
                    self.assertTrue(before_post())
                    self.observe('callbackRpgUserChangeTeam', acknowledgement)

                self.bridge._send_packet = Mock(side_effect=post)
                with self.assertRaises(TimeoutError):
                    self.bridge.create_adventure_room(1016, '', self.stopped,
                                                     multiple_id=101601, camp=1, timeout=.01)
                self.bridge._send_packet.assert_called_once()

    def test_team_replacement_and_late_ack_stop_before_room_creation(self):
        self.team(2)

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'changeRpgCamp')
            self.assertTrue(before_post())
            self.team(2, team_id=778)
            self.observe('callbackRpgUserChangeTeam', [9001, 1])

        self.bridge._send_packet = Mock(side_effect=post)
        with self.assertRaises(InterruptedError):
            self.bridge.create_adventure_room(1016, '', self.stopped, multiple_id=101601, camp=1, timeout=.01)
        self.bridge._send_packet.assert_called_once()

    def test_room_entry_helper_forwards_camp_and_checks_actual_receipt(self):
        from tools import ssjj_create_room as cli

        client, report, process = Mock(), Mock(), Mock()
        receipt = SimpleNamespace(room_id='1234', difficulty_id=1016, multiple_id=101601,
                                  password_protected=True, camp=1)
        client.bridge.create_adventure_room.return_value = receipt
        with (patch.object(cli, 'lobby_pid', return_value=73), patch.object(cli, '_require_no_battle'),
              patch.object(cli, '_room_connection') as connect, patch.object(cli, '_confirm_adventure_channel'),
              patch.object(cli, '_confirm_battle_entry', return_value=process) as battle):
            connect.return_value.__enter__.return_value = (client, 73)
            options = dict(difficulty_id=1016, multiple_id=101601, camp=1, scene_id=100001,
                           password='132', stopped=self.stopped, report=report)
            self.assertIs(cli.create_and_enter_adventure(**options), process)
            self.assertEqual(client.bridge.create_adventure_room.call_args.kwargs['camp'], 1)
            self.assertEqual(report.call_args.args[0]['camp'], 1)
            receipt.camp = 2
            with self.assertRaisesRegex(cli.RoomEntryError, '阵营与请求不一致'):
                cli.create_and_enter_adventure(**options)
            battle.assert_called_once()

    def test_new_autoroute_default_and_parent_action_forward_real_camp(self):
        from macroflow.execution.python_script import ScriptContext
        from macroflow.execution.ssjj_challenge_actions import room_action_error, run_challenge_action
        from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source

        pilot = Path('new-industrial1.py')
        defaults = get_defaults({})
        defaults['script']['USE_CUSTOM_NAVIGATION'] = False
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        namespace, context = {'__file__': str(pilot)}, Mock()
        exec(compile(source, str(pilot), 'exec'), namespace)
        namespace['main'](context)
        self.assertEqual(namespace['ROOM_CAMP'], 1)
        self.assertEqual(context.run_native_autoroute.call_args.kwargs['room']['camp'], 1)
        connection = Mock()
        connection.recv.return_value = (True, None)
        ScriptContext(connection, pilot.parent).create_room(channel='adventure', mode='1', difficulty=1016,
                                                           multiple_id=101601, camp=2, password='132')
        action = connection.send.call_args.args[0][1]['action']
        self.assertEqual(action['camp'], 2)
        self.assertEqual(room_action_error(action), '')
        self.assertTrue(room_action_error({**action, 'camp': 0}))
        player = SimpleNamespace(stop_event=Event(), _held_keys=set(), _held_buttons=set(),
                                 _created_challenge_battle=None, _stop_mojin_aim=Mock(),
                                 wait_while_paused=Mock(), _log_event=Mock())

        def enter(**options):
            self.assertEqual(options['camp'], 2)
            options['on_lobby_bound'](Mock(pid=73))
            options['report']({'joined_room_id': '1234'})
            return Mock(pid=74)

        with patch('tools.ssjj_create_room.create_and_enter_adventure', side_effect=enter):
            run_challenge_action(player, action)
