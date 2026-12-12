from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream, arguments
from macroflow.execution.ssjj_challenge_actions import CREATE_AND_JOIN_ROOM, execution_blocker, run_challenge_action
from macroflow.execution.ssjj_room_catalog import adventure_room_entry, normal_room_settings, room_entries, room_entry
from macroflow.execution.ssjj_room_create import RoomCreationBridge
from macroflow.services.actions import action_defaults


class QuickRoomExecutionTests(TestCase):
    def action(self, channel, mode, difficulty):
        return action_defaults(CREATE_AND_JOIN_ROOM) | {
            'channel': channel, 'mode': mode, 'difficulty': difficulty,
        }

    def test_every_catalog_selection_reaches_its_backend(self):
        for channel in ('competitive', 'adventure', 'challenge', 'activity'):
            for entry in room_entries(channel):
                for option, _label in entry.options:
                    with self.subTest(channel=channel, mode=entry.key, option=option):
                        self.assertEqual(execution_blocker(
                            CREATE_AND_JOIN_ROOM, action=self.action(channel, entry.key, option)), '')

    def test_normal_room_values_use_rule_targets_and_real_sub_modes(self):
        bombing = normal_room_settings(room_entry('competitive', '2:921'), 2, 'abc')
        self.assertEqual((bombing.race_type, bombing.sub_race_type, bombing.scene_id,
                          bombing.rule_type, bombing.rule_value), (2, 0, 921, 3, 9))
        knife = next(entry for entry in room_entries('competitive') if entry.group_id == 41)
        settings = normal_room_settings(knife, knife.options[0][0], '')
        self.assertEqual((settings.race_type, settings.sub_race_type), (4, 41))
        personal = next(entry for entry in room_entries('competitive') if entry.group_id == 51)
        settings = normal_room_settings(personal, personal.options[0][0], '')
        self.assertEqual((settings.race_type, settings.sub_race_type), (5, 51))
        titan = normal_room_settings(room_entry('challenge', '1002:62'), 3, '')
        self.assertEqual((titan.race_type, titan.scene_id, titan.rule_type, titan.rule_value),
                         (1002, 62, 4, 3))

    def test_all_normal_entries_have_complete_configured_settings(self):
        for channel in ('competitive', 'challenge'):
            for entry in room_entries(channel):
                for option, _label in entry.options:
                    with self.subTest(channel=channel, mode=entry.key, option=option):
                        settings = normal_room_settings(entry, option, '')
                        self.assertEqual(settings.scene_id, entry.map_id)
                        self.assertGreater(settings.limit_number, 0)
                        self.assertGreater(settings.race_type, 0)

    def test_adventure_uses_the_complete_room_catalog_including_regular_and_story_options(self):
        for entry in room_entries('adventure'):
            if entry.transport != 'rpg':
                continue
            for option, _label in entry.options:
                with self.subTest(mode=entry.key, option=option):
                    self.assertIs(adventure_room_entry(option), entry)
        self.assertEqual(adventure_room_entry(1011).map_id, 100001)
        self.assertEqual(adventure_room_entry(1015).map_id, 100001)
        for value in (True, '1011', -1, 999999999):
            with self.subTest(value=value), self.assertRaises(ValueError):
                adventure_room_entry(value)

    def test_competitive_and_adventure_dispatch_keep_selected_map(self):
        process, lobby = Mock(pid=501), Mock(pid=502)
        player = SimpleNamespace(
            stop_event=Event(), _held_keys=set(), _held_buttons=set(), _created_challenge_battle=None,
            _stop_mojin_aim=Mock(), wait_while_paused=Mock(), _log_event=Mock(),
        )

        def normal(**options):
            self.assertEqual(options['channel_type'], 1)
            self.assertEqual(options['settings'].scene_id, 921)
            self.assertEqual(options['settings'].rule_value, 7)
            options['on_lobby_bound'](lobby)
            options['report']({'joined_room_id': '123', 'battle_pid': process.pid})
            return process

        def adventure(**options):
            self.assertEqual((options['scene_id'], options['difficulty_id']), (100001, 1012))
            options['on_lobby_bound'](lobby)
            options['report']({'joined_room_id': '124', 'battle_pid': process.pid})
            return process

        with (patch('tools.ssjj_create_room.create_and_enter_normal', side_effect=normal),
              patch('tools.ssjj_create_room.create_and_enter_adventure', side_effect=adventure),
              patch('tools.ssjj_create_room.create_and_enter_zombie') as zombie):
            run_challenge_action(player, self.action('competitive', '2:921', 1))
            self.assertEqual(player._created_challenge_battle.map_id, 921)
            run_challenge_action(player, self.action('adventure', '1', 1012))
            self.assertEqual(player._created_challenge_battle.map_id, 100001)
            zombie.assert_not_called()

    def test_activity_stage_uses_festival_identity_and_its_map(self):
        player = SimpleNamespace(
            stop_event=Event(), _held_keys=set(), _held_buttons=set(), _created_challenge_battle=None,
            _stop_mojin_aim=Mock(), wait_while_paused=Mock(), _log_event=Mock(),
        )

        def activity(**options):
            self.assertEqual((options['festival_id'], options['difficulty_id'], options['scene_id']),
                             (66, 1340011, 134001))
            options['on_lobby_bound'](Mock(pid=502))
            options['report']({'joined_room_id': '124', 'battle_pid': 501, 'race_type': 134001})
            return Mock(pid=501)

        with (patch('tools.ssjj_create_room.create_and_enter_activity', side_effect=activity),
              patch('tools.ssjj_create_room.create_and_enter_zombie') as zombie,
              patch('tools.ssjj_create_room.create_and_enter_adventure') as ordinary_adventure):
            for category in ('adventure', 'activity'):
                run_challenge_action(player, self.action(category, '66:134001', 1340011))
        self.assertEqual((player._created_challenge_battle.map_id, player._created_challenge_battle.race_type),
                         (134001, 134001))
        zombie.assert_not_called()
        ordinary_adventure.assert_not_called()


class FestivalRoomCreationTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.bridge = RoomCreationBridge(Mock(), require_unity=False)
        self.bridge.script, self.bridge.session = object(), object()
        self.bridge.master_socket, self.bridge.festival_socket = 'master', 'festival'
        self.bridge.socket_tokens = {'master': 1, 'festival': 2}
        self.bridge.socket_ports = {'master': 2000, 'festival': 2300}
        self.bridge._festival_entry_target = self.bridge._send_target('master')
        self.bridge._festival_entry_account = self.bridge._normal_account()
        self.bridge._adventure_user = (self.bridge._normal_account(), '3001')
        self.team = {'teamId': 4001, 'ownerId': 3001, 'festivalId': 66,
                     'difficultyId': 1340011, 'teamStatus': 0}
        self.operations = []
        self.bridge._send_packet = Mock(side_effect=self.post)

    def observe(self, name, params, *, socket='festival', direction='in'):
        self.bridge.observe(socket, direction, {'functionName': name, 'parameters': params},
                            self.bridge.socket_ports[socket])

    def post(self, target, packet, stopped, *, operation, before_post):
        self.assertEqual(target, (self.bridge.script, 'festival', 2))
        self.assertTrue(before_post())
        self.assertIs(stopped, self.stop)
        message, = FrameStream().feed(packet)
        self.operations.append((operation, message))
        if operation == 'createFestivalChannelTeam':
            self.assertEqual(arguments(message), [66, 1340011])
            self.observe('callbackCreateChannelTeam', [1, self.team])
        elif operation == 'leaveFestivalTeam':
            self.assertEqual(message['functionName'], 'leaveChannelTeam')
            self.assertIsNone(message['parameters'])
            self.observe('callbackLeaveChannelTeam', None)
        else:
            self.assertEqual(operation, 'startFestivalGame')
            self.assertEqual(message['functionName'], 'startGame')
            self.assertIsNone(message['parameters'])
            self.observe('callbackChannelTeamChangeStatus', [1])
            self.observe('callbackStartChannelGame', ['998', '127.0.0.1', 1200, 'battle', 'key'])
        return True

    def test_activity_creation_requires_matching_team_then_real_start_receipt(self):
        receipt = self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual((receipt.room_id, receipt.festival_id, receipt.difficulty_id), ('998', 66, 1340011))
        self.assertEqual([name for name, _ in self.operations], ['createFestivalChannelTeam', 'startFestivalGame'])
        self.assertIsNone(self.bridge._room_operation)

    def test_native_festival_login_binds_the_announced_endpoint_without_extra_probe(self):
        self.bridge.festival_socket = None
        self.observe('callbackGetGameChannelServerInfo', [1, {'type': 'festival', 'port': 2300}], socket='master')
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.assertEqual(self.bridge.festival_socket, 'festival')
        self.bridge._send_packet.assert_not_called()

    def relogin_with_live_festival_socket(self):
        self.lifecycle_sends = []

        def post(target, packet, stopped, *, operation='getGameChannelServerInfo', before_post=None, **_options):
            self.assertIs(stopped, self.stop)
            if before_post is not None:
                self.assertTrue(before_post())
            self.lifecycle_sends.append((operation, target[1], target[2]))
            if operation == 'createFestivalChannelTeam':
                self.observe('callbackCreateChannelTeam', [1, self.team], socket=target[1])
            elif operation == 'startFestivalGame':
                self.observe('callbackStartChannelGame', ['998', '127.0.0.1', 1200, 'battle', 'key'], socket=target[1])
            return True

        self.bridge._send_packet = Mock(side_effect=post)
        self.bridge.festival_socket = self.bridge._festival_entry_target = None
        self.bridge.enter_festival(self.stop)
        self.observe('callbackGetGameChannelServerInfo', [1, {'type': 'festival', 'port': 2300}], socket='master')
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.assertEqual(self.bridge.festival_socket, 'festival')
        self.observe('callBackGetUserDataByLogin', [{'characterId': 3002}], socket='master')
        self.observe('callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 3002}}], socket='master')
        self.assertIsNone(self.bridge.festival_socket)
        self.assertEqual(self.bridge._retired_festival_tokens['festival'], 2)
        self.assertEqual(self.bridge.adventure_user_id, '3002')
        self.bridge.enter_festival(self.stop)
        self.observe('callbackGetGameChannelServerInfo', [1, {'type': 'festival', 'port': 2300}], socket='master')
        self.team['ownerId'] = 3002

    def test_retired_festival_login_and_queue_cannot_bind_or_send_after_relogin(self):
        self.relogin_with_live_festival_socket()
        self.assertFalse(self.bridge._festival_candidate('festival', self.bridge._festival_entry_target))
        self.observe('callbackEnterChannelQueuePosition', [-1903, 0])
        self.assertIsNone(self.bridge.festival_entry_error)
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.assertIsNone(self.bridge.festival_socket)
        sent = len(self.lifecycle_sends)
        with self.assertRaises(SendContextChanged):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(len(self.lifecycle_sends), sent)

    def test_retired_festival_login_cannot_send_preparation_after_relogin(self):
        self.relogin_with_live_festival_socket()
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        sent = len(self.lifecycle_sends)
        with self.assertRaises(SendContextChanged):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(len(self.lifecycle_sends), sent)

    def test_new_festival_socket_can_create_after_old_socket_is_retired(self):
        self.relogin_with_live_festival_socket()
        self.bridge.socket_ports['new-festival'] = 2300
        self.bridge.socket_tokens['new-festival'] = 3
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []], socket='new-festival')
        self.assertEqual(self.bridge.festival_socket, 'new-festival')
        receipt = self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(receipt.room_id, '998')
        requests = [row for row in self.lifecycle_sends if row[0] in ('createFestivalChannelTeam', 'startFestivalGame')]
        self.assertEqual(requests, [('createFestivalChannelTeam', 'new-festival', 3),
                                    ('startFestivalGame', 'new-festival', 3)])

    def test_reused_socket_handle_with_new_token_can_bind_after_relogin(self):
        self.relogin_with_live_festival_socket()
        self.bridge.socket_tokens['festival'] = 3
        self.assertTrue(self.bridge._festival_candidate('festival', self.bridge._festival_entry_target))
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.assertEqual(self.bridge.festival_socket, 'festival')
        receipt = self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(receipt.room_id, '998')
        self.assertEqual(self.lifecycle_sends[-2:], [('createFestivalChannelTeam', 'festival', 3),
                                                    ('startFestivalGame', 'festival', 3)])

    def test_master_token_change_before_festival_login_prevents_binding_and_send(self):
        self.relogin_with_live_festival_socket()
        self.bridge.socket_ports['new-festival'] = 2300
        self.bridge.socket_tokens['new-festival'] = 3
        self.bridge.socket_tokens['master'] = 4
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []], socket='new-festival')
        self.assertIsNone(self.bridge.festival_socket)
        sent = len(self.lifecycle_sends)
        with self.assertRaises(SendContextChanged):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(len(self.lifecycle_sends), sent)

    def test_festival_queue_and_endpoint_errors_have_concrete_status(self):
        self.bridge.festival_socket = None
        self.assertEqual(self.bridge.festival_entry_status(), '未收到活动频道地址')
        self.observe('callbackGetGameChannelServerInfo', [1, {'type': 'festival', 'port': 2300}], socket='master')
        self.assertIn('未确认客户端登录', self.bridge.festival_entry_status())
        self.observe('callbackEnterChannelQueuePosition', [1, 12])
        self.assertEqual(self.bridge.festival_entry_status(), '活动频道排队中，前方 12 人')
        self.observe('callbackEnterChannelQueuePosition', [-1903, 0])
        with self.assertRaisesRegex(RuntimeError, '服务器拒绝活动频道排队（-1903）'):
            self.bridge.festival_entry_status()

    def test_festival_login_on_an_unannounced_port_is_not_accepted(self):
        self.bridge.festival_socket = None
        self.bridge.festival_port = 2400
        self.observe('callbackEnterChannelServer', [51, 1, {'isInGame': False}, []])
        self.assertIsNone(self.bridge.festival_socket)

    def test_festival_endpoint_rejection_and_relogin_abort_entry(self):
        self.bridge.festival_socket = None
        self.observe('callbackGetGameChannelServerInfo', [-8, None], socket='master')
        with self.assertRaisesRegex(RuntimeError, '服务器拒绝进入活动频道（-8）'):
            self.bridge.festival_entry_status()
        self.bridge._invalidate_normal_account()
        with self.assertRaisesRegex(SendContextChanged, '大厅账号连接已变化'):
            self.bridge.festival_entry_status()

    def test_invalid_activity_selection_never_sends(self):
        for festival, difficulty in ((66, 100021), (True, 1340011), (68, 1340011)):
            with self.subTest(festival=festival, difficulty=difficulty), self.assertRaises(ValueError):
                self.bridge.create_festival_room(festival, difficulty, self.stop, timeout=.01)
        self.bridge._send_packet.assert_not_called()

    def test_unrelated_owner_or_difficulty_cannot_confirm_preparation(self):
        for changed in ({'ownerId': 999}, {'difficultyId': 1340012}):
            with self.subTest(changed=changed):
                self.setUp()
                self.team.update(changed)
                with self.assertRaisesRegex(TimeoutError, '没有收到'):
                    self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.01)
                self.assertEqual(len(self.operations), 1)

    def test_existing_activity_team_is_left_only_after_explicit_server_rejection(self):
        original = self.post
        first = True

        def post(*args, **options):
            nonlocal first
            if options['operation'] == 'createFestivalChannelTeam' and first:
                first = False
                self.assertTrue(options['before_post']())
                self.observe('callbackCreateChannelTeam', [-2, None])
                return True
            return original(*args, **options)

        self.bridge._send_packet.side_effect = post
        receipt = self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(receipt.room_id, '998')
        self.assertEqual([name for name, _ in self.operations],
                         ['leaveFestivalTeam', 'createFestivalChannelTeam', 'startFestivalGame'])

    def test_native_start_after_team_callback_is_observed_without_duplicate_request(self):
        original = self.post

        def post(*args, **options):
            result = original(*args, **options)
            self.observe('startGame', None, direction='out')
            self.observe('callbackStartChannelGame', ['999', '127.0.0.1', 1200, 'battle', 'key'])
            return result

        self.bridge._send_packet.side_effect = post
        receipt = self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(receipt.room_id, '999')
        self.assertEqual([name for name, _ in self.operations], ['createFestivalChannelTeam'])

    def test_activity_start_rejection_is_reported_and_not_retried(self):
        original = self.post

        def post(*args, **options):
            if options['operation'] == 'startFestivalGame':
                self.assertTrue(options['before_post']())
                self.observe('callbackStartChannelGameFail', [-8, 3001])
                return True
            return original(*args, **options)

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '服务器拒绝活动开局（-8）'):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_shared_activity_failure_during_preparation_reports_real_account_requirement(self):
        def post(_target, _packet, _stopped, *, before_post, **_options):
            self.assertTrue(before_post())
            self.observe('callbackStartChannelGameFail', [-15, 3001])
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, r'服务器拒绝活动开局（-15）：剩余耐久不足或未激活'):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(self.bridge._send_packet.call_count, 1)

    def test_relogin_after_team_creation_prevents_start(self):
        original = self.post

        def post(*args, **options):
            result = original(*args, **options)
            self.bridge._invalidate_normal_account()
            return result

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(InterruptedError, '房间频道已变化'):
            self.bridge.create_festival_room(66, 1340011, self.stop, timeout=.05)
        self.assertEqual(len(self.operations), 1)
