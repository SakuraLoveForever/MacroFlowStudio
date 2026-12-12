"""Game catalog selections retain the real adventure multiplier through room creation."""
import ast
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_room_catalog as catalog
from macroflow.execution.adventure_protocol import FrameStream, arguments
from macroflow.execution.autoroute_actions import boost_actions, create_room_and_run, prepare_adventure
from macroflow.execution.python_script import ScriptContext
from macroflow.execution.ssjj_challenge_actions import room_action_error, run_challenge_action
from macroflow.execution.ssjj_room_create import RoomCreationBridge
from macroflow.services.script_properties import read_script_properties, update_script_properties
from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source


class AdventureDifficultySelectionTests(TestCase):
    def test_game_labels_resolve_every_expert_tier_without_inventing_ids(self):
        choices = catalog.adventure_difficulty_choices('1')
        self.assertEqual([name for name in choices if name.startswith('专家')],
                         [f'专家{tier}' for tier in range(1, 8)])
        self.assertIn('剧情', choices)
        self.assertIn('极速', choices)
        self.assertNotIn('炼狱', choices)
        self.assertNotIn('地狱', choices)
        for tier, multiple in enumerate((2, 3, 4, 5, 101601, 101602, 101603), 1):
            self.assertEqual(catalog.adventure_difficulty_selection('1', f'专家{tier}'), (1016, multiple))
        self.assertEqual(catalog.adventure_difficulty_selection('1', '普通'), (1011, 1))
        self.assertEqual(catalog.adventure_difficulty_selection('1', 1016), (1016, 1))
        with self.assertRaises(ValueError):
            catalog.adventure_difficulty_selection('1', 1016, 6)
        with self.assertRaises(ValueError):
            catalog.adventure_difficulty_selection('1', 1026, 2)

    def test_script_properties_uses_shared_game_choices_and_preserves_source(self):
        source = ("ROOM_DIFFICULTY = '普通'  # 保留注释\n"
                  "SCRIPT_PROPERTIES = {'ROOM_DIFFICULTY': {'label': '难度', "
                  "'choices_from': 'adventure_difficulties', 'mode': '1'}}\n")
        property_, = read_script_properties(source)
        self.assertEqual(property_.choices, catalog.adventure_difficulty_choices('1'))
        rewritten = update_script_properties(source, {'ROOM_DIFFICULTY': '专家5'})
        self.assertEqual(rewritten, source.replace("= '普通'", "= '专家5'"))
        with self.assertRaises(ValueError):
            update_script_properties(source, {'ROOM_DIFFICULTY': '专家8'})

    def test_new_autoroute_difficulty_uses_dynamic_source(self):
        defaults = get_defaults({})
        defaults['script']['USE_CUSTOM_NAVIGATION'] = False
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        properties = {item.name: item for item in read_script_properties(source)}
        # The properties editor saves the user's choice into this local script.
        self.assertIn(properties['ROOM_DIFFICULTY'].value, properties['ROOM_DIFFICULTY'].choices)
        self.assertIn('专家5', properties['ROOM_DIFFICULTY'].choices)
        for difficulty in ('普通', '专家6'):
            with self.subTest(difficulty=difficulty):
                rewritten = update_script_properties(source, {'ROOM_DIFFICULTY': difficulty})
                saved = {item.name: item for item in read_script_properties(rewritten)}
                self.assertEqual(saved['ROOM_DIFFICULTY'].value, difficulty)
                self.assertEqual(saved['ROOM_DIFFICULTY'].choices, properties['ROOM_DIFFICULTY'].choices)
        declarations = [node.value for node in ast.parse(source).body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == 'SCRIPT_PROPERTIES'
                                for target in node.targets)]
        self.assertNotIn('choices', ast.literal_eval(declarations[0])['ROOM_DIFFICULTY'])

    def test_new_autoroute_boost_uses_integer_seconds_and_has_no_hold_property(self):
        defaults = get_defaults({})
        defaults['script']['USE_CUSTOM_NAVIGATION'] = False
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        properties = {item.name: item for item in read_script_properties(source)}
        self.assertNotIn('BOOST_KEY_HOLD_MS', properties)
        self.assertNotIn('BOOST_LOOP_INTERVAL_MS', properties)
        self.assertIs(type(properties['BOOST_LOOP_INTERVAL_SECONDS'].value), int)
        self.assertEqual(properties['BOOST_LOOP_INTERVAL_SECONDS'].value, 20)
        self.assertEqual(properties['BOOST_LOOP_INTERVAL_SECONDS'].label, '整套循环间隔（秒）')
        self.assertIs(type(properties['BOOST_KEY_INTERVAL_MS'].value), int)

    def test_boost_has_single_taps_and_only_inter_key_waits(self):
        self.assertEqual(boost_actions(' 3e ', 50), [('3', 0), (None, 50), ('e', 0)])
        self.assertEqual(boost_actions('', 50), [])
        runtime = Mock()
        runtime.position.return_value = (1, 1, 1)
        runtime.boost_ready.return_value = True
        prepare_adventure(runtime, backpack=3, boost_keys='3e', boost_key_interval_ms=50,
                          boost_loop_interval_seconds=20)
        runtime.configure_boost.assert_called_once_with('3e', 50, 20)

    def test_autoroute_passes_real_expert_selection_before_starting_route(self):
        ctx = Mock()
        create_room_and_run(ctx, '工业1.py', channel='adventure', mode='1', difficulty='专家5', password='132')
        ctx.create_room.assert_not_called()
        ctx.run_native_autoroute.assert_called_once_with('工业1.py', room={
            'channel': 'adventure', 'mode': '1', 'difficulty': 1016,
            'multiple_id': 101601, 'room_password': '132'})

    def test_action_rejects_unknown_multiplier_before_any_request(self):
        action = dict(channel='adventure', mode='1', difficulty=1016, room_password='132', multiple_id=6)
        self.assertTrue(room_action_error(action))
        action['multiple_id'] = 101601
        self.assertEqual(room_action_error(action), '')

    def test_room_summary_displays_real_expert_tier_without_internal_ids(self):
        from macroflow.services.actions import action_summary

        action = dict(type='ssjj_create_and_join_room', channel='adventure', mode='1',
                      difficulty=1016, multiple_id=101601, room_password='132')
        detail = action_summary(action)[1]
        self.assertIn('专家5', detail)
        self.assertNotIn('101601', detail)
        self.assertNotIn('1016', detail)
        action['multiple_id'] = 1
        detail = action_summary(action)[1]
        self.assertIn('专家', detail)
        self.assertNotIn('专家1', detail)

    def test_script_context_and_action_forward_the_selected_multiplier(self):
        connection = Mock()
        connection.recv.return_value = (True, None)
        ctx = ScriptContext(connection, Path('.'))
        ctx.create_room(channel='adventure', mode='1', difficulty=1016, multiple_id=101601, password='132')
        method, payload = connection.send.call_args.args[0]
        self.assertEqual(method, 'action')
        action = payload['action']
        self.assertEqual(action['multiple_id'], 101601)
        player = SimpleNamespace(stop_event=Event(), _held_keys=set(), _held_buttons=set(),
                                 _created_challenge_battle=None, _stop_mojin_aim=Mock(),
                                 wait_while_paused=Mock(), _log_event=Mock())

        def enter(**options):
            self.assertEqual((options['difficulty_id'], options['multiple_id']), (1016, 101601))
            options['on_lobby_bound'](Mock(pid=502))
            options['report']({'joined_room_id': '1234'})
            return Mock(pid=501)

        with patch('tools.ssjj_create_room.create_and_enter_adventure', side_effect=enter):
            run_challenge_action(player, action)
        self.assertEqual(player._created_challenge_battle.room_id, '1234')

    def test_room_entry_helper_forwards_multiplier_and_rejects_mismatched_receipt(self):
        from tools import ssjj_create_room as cli

        client = Mock()
        receipt = SimpleNamespace(room_id='1234', difficulty_id=1016, multiple_id=101601,
                                  password_protected=True, camp=None)
        client.bridge.create_adventure_room.return_value = receipt
        stopped, report, process = Event(), Mock(), Mock()
        with (patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, '_require_no_battle'),
              patch.object(cli, '_room_connection') as connect,
              patch.object(cli, '_confirm_adventure_channel'),
              patch.object(cli, '_confirm_battle_entry', return_value=process) as battle):
            connect.return_value.__enter__.return_value = (client, 73)
            options = dict(difficulty_id=1016, multiple_id=101601, scene_id=100001,
                           password='132', stopped=stopped, report=report)
            self.assertIs(cli.create_and_enter_adventure(**options), process)
            client.bridge.create_adventure_room.assert_called_once_with(
                1016, '132', stopped, multiple_id=101601, camp=None, expected_context=client.mutation_context())
            self.assertEqual(report.call_args.args[0]['multiple_id'], 101601)
            receipt.multiple_id = 101602
            with self.assertRaisesRegex(cli.RoomEntryError, '冒险难度与请求不一致'):
                cli.create_and_enter_adventure(**options)
            battle.assert_called_once()


class AdventureMultiplierProtocolTests(TestCase):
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

    def team(self, multiple):
        self.observe('callbackCreateRpgTeam', [1, {'teamId': 777, 'owner': {'uid': 501},
                     'rpgGameDifficultyId': 1016, 'multipleId': multiple, 'teamStatus': 0}])

    def test_create_and_change_use_multiple_rpc_and_confirm_exact_ack(self):
        for existing, operation in ((None, 'createMultipleRpgTeam'), (2, 'changeMultipleRpgTeam')):
            with self.subTest(operation=operation):
                self.setUp()
                if existing is not None:
                    self.team(existing)
                operations = []

                def post(target, packet, stopped, *, operation, before_post):
                    self.assertTrue(before_post())
                    message, = FrameStream().feed(packet)
                    self.assertEqual(message['functionName'], operation)
                    operations.append(operation)
                    if operation == 'createMultipleRpgTeam':
                        self.assertEqual(arguments(message), [1016, 101601])
                        self.team(101601)
                    elif operation == 'changeMultipleRpgTeam':
                        self.assertEqual(arguments(message), [1016, 101601])
                        self.observe('callbackChangeRpgTeam', [1, 1016, 101601])
                    else:
                        self.assertEqual(arguments(message), [1016, '132'])
                        self.observe('callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

                self.bridge._send_packet = Mock(side_effect=post)
                receipt = self.bridge.create_adventure_room(1016, '132', self.stopped,
                                                           multiple_id=101601, timeout=.02)
                self.assertEqual((receipt.difficulty_id, receipt.multiple_id), (1016, 101601))
                self.assertEqual(operations, [operation, 'createRpgRoom'])

    def test_wrong_multiplier_ack_does_not_create_room(self):
        self.team(2)

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'changeMultipleRpgTeam')
            self.assertTrue(before_post())
            self.observe('callbackChangeRpgTeam', [1, 1016, 3])

        self.bridge._send_packet = Mock(side_effect=post)
        with self.assertRaises(TimeoutError):
            self.bridge.create_adventure_room(1016, '132', self.stopped, multiple_id=101601, timeout=.01)
        self.bridge._send_packet.assert_called_once()

    def test_multiplier_change_after_room_request_invalidates_receipt(self):
        self.team(101601)

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'createRpgRoom')
            self.assertTrue(before_post())
            self.observe('callbackChangeRpgTeam', [1, 1016, 101602])
            self.observe('callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet = Mock(side_effect=post)
        with self.assertRaises(InterruptedError):
            self.bridge.create_adventure_room(1016, '132', self.stopped, multiple_id=101601, timeout=.01)
