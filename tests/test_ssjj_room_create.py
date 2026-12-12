from dataclasses import asdict
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import _NormalChannel, SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream, arguments
from macroflow.execution.season_weekly import SeasonWeeklyClient
from macroflow.execution.ssjj_room_create import (
    NormalRoomLeftBeforeStart, NormalRoomRelease, NormalRoomSettings, RoomCreationBridge,
)
from tools import ssjj_create_room as cli


class RoomCreationTests(TestCase):
    def setUp(self):
        self.receiver = Mock()
        self.bridge = RoomCreationBridge(self.receiver, require_unity=False)
        self.bridge.script, self.bridge.session = object(), object()
        self.bridge.master_socket = 'master'
        self.bridge.normal_socket = 'normal'
        self.bridge.socket_ports = {'master': 2000, 'normal': 2303, 'other': 2304}
        self.bridge.socket_tokens = {'master': 1, 'normal': 2, 'other': 3}
        self.bridge.normal_channels = {431: 2303}
        account = self.bridge._normal_account()
        self.bridge._normal_channel = _NormalChannel(431, account, 'normal', 2)
        self.stop = Event()
        self.settings = NormalRoomSettings(
            name='丧尸围城', password='12', race_type=1001, scene_id=47, limit_number=6,
            sub_race_type=0, rule_type=4, rule_value=1,
        )
        self.joined = {
            'roomName': '丧尸围城', 'password': '12', 'roomId': 118472376727853,
            'raceType': 1001, 'sceneId': 47, 'createCharacterId': 3001,
            'subRaceType': 0, 'ruleType': 4, 'ruleValue': 1, 'limitNumber': 6, 'reLiveTime': 0,
            'observerFlag': False, 'quickStartFlag': False, 'mateBoomHurtInvalid': False,
        }
        self.bridge.socket_ports['rpg'] = 2400
        self.bridge.socket_tokens['rpg'] = 4
        self.bridge._send_packet = Mock(side_effect=self.post)

    def observe(self, socket, name, params):
        with self.bridge.lock:
            self.bridge.observe(socket, 'in', {'functionName': name, 'parameters': params},
                                self.bridge.socket_ports[socket])

    def post(self, target, packet, stopped, *, operation, before_post):
        self.assertEqual(target, (self.bridge.script, 'normal', 2))
        with self.bridge.lock:
            self.assertTrue(before_post())
        message, = FrameStream().feed(packet)
        self.assertEqual(message['functionName'], operation)
        if operation == 'createRoom':
            room, = arguments(message)
            self.assertEqual(room.alias, 'bean.RoomInfo')
            fields = ('roomName', 'password', 'raceType', 'sceneId', 'subRaceType', 'ruleType',
                      'ruleValue', 'limitNumber', 'botLevel', 'botWeapon')
            self.assertEqual(tuple(room[key] for key in fields),
                             ('丧尸围城', '12', 1001, 47, 0, 4, 1, 6, 1, 7))
            self.observe('other', 'callBackJoinRoom', [1, self.joined | {'roomId': 1}, []])
            self.observe('normal', 'callBackJoinRoom', [1, self.joined, []])
        elif operation == 'startGame':
            self.assertEqual(arguments(message), [])
            self.observe('normal', 'callBackStartGame', [3001, 2, 'wrong', 1, 't', 'p', 'm'])
            self.observe('normal', 'callBackStartGame',
                         [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])
        else:
            self.fail(f'Unexpected operation {operation}')

    def test_confirmed_same_channel_create_and_start(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.assertEqual(asdict(room), {'room_id': str(self.joined['roomId']), 'channel_id': 431,
                                      'race_type': 1001, 'scene_id': 47, 'password_protected': True})
        started = self.bridge.start_normal_room(room, self.stop)
        self.assertEqual(asdict(started), {'room_id': room.room_id})
        self.assertEqual(self.bridge._send_packet.call_count, 2)
        with self.assertRaises(RuntimeError):
            self.bridge.start_normal_room(room, self.stop)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_confirmed_current_room_leave_releases_pending_start_for_replacement(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        context = self.bridge.normal_room_context(room)

        def leave(_target, _packet, _stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            with self.bridge.lock:
                self.assertTrue(before_post())
            self.observe('normal', 'callBackLeaveRoom', [])
            return True

        self.bridge._send_packet.side_effect = leave
        with self.assertRaisesRegex(NormalRoomLeftBeforeStart, '普通房间已离开') as departure:
            self.bridge.start_normal_room(room, self.stop)

        self.assertIs(departure.exception.room, room)
        self.assertEqual(departure.exception.context, context)
        self.assertEqual(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)
        self.assertIsNone(self.bridge._room_operation)
        self.joined['roomId'] += 1
        self.bridge._send_packet.side_effect = self.post
        replacement = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001,
                                                     retry_room=(room, context))
        self.assertNotEqual(replacement.room_id, room.room_id)

    def test_confirmed_leave_during_start_checkpoint_preserves_exact_returned_receipt(self):
        from tools import ssjj_create_room as cli

        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        context = self.bridge.normal_room_context(room)
        client = SimpleNamespace(bridge=self.bridge)

        def checkpoint():
            self.observe('normal', 'callBackLeaveRoom', [])

        with (patch.object(cli, '_require_no_battle'),
              patch.object(cli, 'desktop_key_down', return_value=False),
              self.assertRaises(NormalRoomLeftBeforeStart) as departure):
            cli._start_normal(client, 73, room, self.stop, checkpoint=checkpoint)
        self.assertIs(departure.exception.room, room)
        self.assertEqual(departure.exception.context, context)
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)
        self.bridge._send_packet.assert_called_once()

    def test_confirmed_leave_during_queued_start_prevents_dispatch_and_preserves_release(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        context = self.bridge.normal_room_context(room)
        dispatch = Mock()

        def queued(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            self.observe('normal', 'callBackLeaveRoom', [])
            with self.bridge.lock:
                if not before_post():
                    return False
                dispatch()
                return True

        self.bridge._send_packet.side_effect = queued
        with self.assertRaises(NormalRoomLeftBeforeStart) as departure:
            self.bridge.start_normal_room(room, self.stop)
        self.assertIs(departure.exception.room, room)
        self.assertEqual(departure.exception.context, context)
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)
        self.assertIsNone(self.bridge._room_operation)
        dispatch.assert_not_called()

    def test_latched_departure_rejects_a_copied_receipt_and_late_start(self):
        from dataclasses import replace

        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.observe('normal', 'callBackLeaveRoom', [])
        with self.assertRaisesRegex(RuntimeError, '未确认本会话建成的房间'):
            self.bridge.start_normal_room(replace(room), self.stop)
        with self.assertRaises(NormalRoomLeftBeforeStart):
            self.bridge.start_normal_room(room, self.stop)

        self.observe('normal', 'callBackStartGame',
                     [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])
        self.observe('normal', 'callBackLeaveRoom', [])
        with self.assertRaisesRegex(RuntimeError, '未确认本会话建成的房间'):
            self.bridge.start_normal_room(room, self.stop)
        self.bridge._send_packet.assert_called_once()

    def test_late_accepted_start_invalidates_departure_even_after_another_leave(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)

        def leave(_target, _packet, _stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            with self.bridge.lock:
                self.assertTrue(before_post())
            self.observe('normal', 'callBackLeaveRoom', None)
            return True

        self.bridge._send_packet.side_effect = leave
        with self.assertRaises(NormalRoomLeftBeforeStart) as departure:
            self.bridge.start_normal_room(room, self.stop)

        self.observe('normal', 'callBackStartGame',
                     [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])
        self.observe('normal', 'callBackLeaveRoom', [])
        with self.assertRaisesRegex(InterruptedError, '房间已变化'):
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001,
                                           retry_room=(room, departure.exception.context))
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_kick_after_dispatch_does_not_unlock_the_pending_start(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)

        def kick(_target, _packet, _stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            with self.bridge.lock:
                self.assertTrue(before_post())
            self.observe('normal', 'callBackWasKickedRoom', [])
            return True

        self.bridge._send_packet.side_effect = kick
        with self.assertRaisesRegex(InterruptedError, '被服务器踢出') as departure:
            self.bridge.start_normal_room(room, self.stop)

        self.assertNotIsInstance(departure.exception, NormalRoomLeftBeforeStart)
        self.assertIsNotNone(self.bridge._room_operation)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_normal_catalog_queries_accept_only_valid_current_account_reply(self):
        context = self.bridge.normal_catalog_context()

        def post(target, packet, stopped, *, operation, before_post, **_options):
            self.assertEqual(target, (self.bridge.script, 'master', 1))
            self.assertIs(stopped, self.stop)
            self.assertEqual(operation, 'getRoomChannel')
            with self.bridge.lock:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            self.assertEqual(message['functionName'], 'getRoomChannel')
            self.assertIsNone(message['parameters'])

        self.bridge._send_packet.side_effect = post
        self.assertIsNone(self.bridge.normal_catalog(context))
        self.bridge.query_normal_catalog(self.stop, context)
        self.observe('other', 'callChannelList', [[{'id': 431, 'port': 2303}], {}])
        self.assertIsNone(self.bridge.normal_catalog(context))
        self.observe('master', 'callChannelList', [[{'id': '431', 'port': 2303}], {}])
        self.assertEqual(self.bridge.normal_catalog(context), {})
        self.bridge.query_normal_catalog(self.stop, context)
        self.observe('master', 'callChannelList', [[{'id': 431, 'port': 2303}], {}])
        self.assertEqual(self.bridge.normal_catalog(context), {431: 2303})
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_normal_catalog_query_checks_relogin_at_send_barrier(self):
        context = self.bridge.normal_catalog_context()

        def post(_target, _packet, _stopped, *, operation, before_post, **_options):
            self.assertEqual(operation, 'getRoomChannel')
            with self.bridge.lock:
                self.bridge._invalidate_normal_account()
                before_post()
            self.fail('Prepared catalog request was approved after relogin')

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(SendContextChanged, '大厅账号连接已变化'):
            self.bridge.query_normal_catalog(self.stop, context)
        self.assertFalse(self.bridge.normal_requested)
        with self.assertRaisesRegex(SendContextChanged, '大厅账号连接已变化'):
            self.bridge.normal_catalog(context)

    def test_room_channel_choice_uses_current_server_type_and_account(self):
        self.bridge.normal_requested = True
        rows = [
            {'id': 431, 'port': 2303, 'allowedRoomTypeId': 2, 'position': 8},
            {'id': 76, 'port': 2304, 'allowedRoomTypeId': 1, 'position': 3},
        ]
        self.observe('other', 'callChannelList', [rows, {}])
        with self.assertRaises(SendContextChanged):
            self.bridge.normal_channel_for_type(1)
        self.observe('master', 'callChannelList', [rows, {}])
        self.assertEqual(self.bridge.normal_channel_for_type(1), 76)
        self.assertEqual(self.bridge.normal_channel_for_type(2), 431)
        with self.assertRaisesRegex(ValueError, '没有支持'):
            self.bridge.normal_channel_for_type(99)
        self.bridge._invalidate_normal_account()
        with self.assertRaises(SendContextChanged):
            self.bridge.normal_channel_for_type(1)

    def test_room_creation_switch_uses_channel_receipts_without_season_sync(self):
        self.bridge.normal_requested = True
        self.bridge.normal_channels[76] = 2304
        self.bridge._normal_catalog_account = self.bridge._normal_account()
        self.receiver.invalidate.reset_mock()
        self.receiver.bridge, self.receiver.stopped = self.bridge, self.stop
        self.receiver.read_room_owner_identity.return_value = True
        self.receiver.refresh.side_effect = TimeoutError('等待赛季任务同步超时')

        def post(target, packet, stopped, *, before_post, **_options):
            self.assertEqual(target, (self.bridge.script, 'master', 1))
            self.assertTrue(before_post())
            self.assertEqual(self.bridge.normal_channel_id, 431)
            self.bridge.socket_closed('normal')
            self.receiver.invalidate.assert_not_called()
            self.observe('master', 'onChannelAvaliable', [76, 1])
            self.observe('other', 'callEnterChannelSuccess', [1, 76])
            self.bridge.socket_closed('other')
            self.bridge.socket_ports['other'] = 2304
            self.bridge.socket_tokens['other'] = 7
            self.observe('other', 'callEnterChannelSuccess', [1, 76])
            self.observe('other', 'callBackShowRoomList', [[], 76])
            return True

        self.bridge._send_packet.side_effect = post
        with (patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, '_require_no_battle')):
            cli._confirm_normal_channel(self.receiver, 76)
        self.receiver.read_room_owner_identity.assert_called_once_with()
        self.receiver.refresh.assert_not_called()
        self.assertEqual(self.bridge.normal_channel_id, 76)
        self.assertEqual(self.bridge.normal_socket, 'other')
        self.assertIsNone(self.bridge._normal_admission)

    def test_switch_timeout_reports_authenticated_channel_closed_before_room_list(self):
        self.bridge.normal_requested = True
        self.bridge.normal_channels[76] = 2304
        self.bridge._normal_catalog_account = self.bridge._normal_account()

        def post(_target, _packet, _stopped, *, before_post, **_options):
            self.assertTrue(before_post())
            self.observe('master', 'onChannelAvaliable', [76, 1])
            self.observe('other', 'callEnterChannelSuccess', [1, 76])
            self.bridge.socket_closed('other')
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(TimeoutError, '服务器已确认普通频道登录，但频道连接随后关闭，未重发'):
            self.bridge.admit_normal(76, self.stop, timeout=.01)

        self.bridge._send_packet.assert_called_once()
        self.assertIsNone(self.bridge.normal_channel_id)

    def test_switch_timeout_distinguishes_live_login_waiting_for_room_list(self):
        self.bridge.normal_requested = True
        self.bridge.normal_channels[76] = 2304
        self.bridge._normal_catalog_account = self.bridge._normal_account()

        def post(_target, _packet, _stopped, *, before_post=None, **_options):
            if before_post is not None:
                self.assertTrue(before_post())
                self.observe('master', 'onChannelAvaliable', [76, 1])
                self.observe('other', 'callEnterChannelSuccess', [1, 76])
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(TimeoutError, '普通频道已登录，未收到房间列表，未重发'):
            self.bridge.admit_normal(76, self.stop, timeout=.01)

        self.assertIsNone(self.bridge.normal_channel_id)

    def test_room_channel_switch_does_not_accept_an_unrelated_login(self):
        self.bridge.normal_requested = True
        self.bridge.normal_channels[76] = 2304
        self.bridge._normal_catalog_account = self.bridge._normal_account()

        def post(_target, _packet, _stopped, *, before_post, **_options):
            self.assertTrue(before_post())
            self.observe('master', 'onChannelAvaliable', [76, 1])
            self.observe('other', 'callEnterChannelSuccess', [1, 67])
            self.observe('other', 'callBackShowRoomList', [[], 67])
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(TimeoutError, '未确认'):
            self.bridge.admit_normal(76, self.stop, timeout=.01)
        self.assertEqual(self.bridge.normal_channel_id, 431)

    def test_room_channel_switch_aborts_when_master_connection_changes(self):
        self.bridge.normal_channels[76] = 2304
        self.bridge._normal_catalog_account = self.bridge._normal_account()

        def post(_target, _packet, _stopped, *, before_post, **_options):
            self.assertTrue(before_post())
            self.bridge.socket_closed('master')
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '账号连接已变化'):
            self.bridge.admit_normal(76, self.stop, timeout=.01)

    def test_normal_catalog_query_skips_repost_if_previous_reply_arrives_at_send_barrier(self):
        context = self.bridge.normal_catalog_context()
        self.bridge.normal_requested = True

        def post(_target, _packet, _stopped, *, before_post, **_options):
            self.observe('master', 'callChannelList', [[{'id': 431, 'port': 2303}], {}])
            with self.bridge.lock:
                return before_post()

        self.bridge._send_packet.side_effect = post
        self.assertFalse(self.bridge.query_normal_catalog(self.stop, context))
        self.assertEqual(self.bridge.normal_catalog(context), {431: 2303})

    def test_retry_requires_a_leave_on_the_same_room_socket(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.bridge.start_normal_room(room, self.stop)
        context = self.bridge.normal_room_context(room)
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.PENDING)
        self.observe('other', 'callBackLeaveRoom', [])
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.PENDING)
        self.observe('normal', 'callBackLeaveRoom', [])
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)

    def test_expired_opening_deadline_blocks_start_at_send_barrier(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        clock = 149

        def post(_target, _packet, _stopped, *, operation, before_post):
            nonlocal clock
            self.assertEqual(operation, 'startGame')
            clock = 150
            with self.bridge.lock:
                return before_post()

        self.bridge._send_packet.side_effect = post
        with (patch('macroflow.execution.ssjj_room_create.monotonic', side_effect=lambda: clock),
              self.assertRaisesRegex(TimeoutError, '未发送开局请求')):
            self.bridge.start_normal_room(room, self.stop, deadline=150)
        self.assertIsNone(self.bridge._room_operation)

    def reconnect_normal(self, *, channel=431):
        self.bridge.normal_requested = True
        self.bridge._normal_catalog_account = self.bridge._normal_account()
        self.bridge.normal_channels[channel] = 2305
        self.bridge.socket_ports['replacement'] = 2305
        self.bridge.socket_tokens['replacement'] = 5
        self.bridge.normal_probes.add('replacement')
        self.observe('replacement', 'callBackShowRoomList', [[], channel])

    def test_timeout_returns_matching_loading_process_after_channel_closes_then_retries(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.bridge.start_normal_room(room, self.stop)
        context = self.bridge.normal_room_context(room)
        self.bridge.socket_closed('normal')
        observer = Mock()
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.is_running.return_value = True
        observer.find_battle.side_effect = lambda _: process.pid if process.is_running() else None
        observer.watch.return_value = process.pid

        def return_from_battle(*_args, **_kwargs):
            process.is_running.return_value = False
            return process.pid

        observer.request.side_effect = return_from_battle
        launch = [f'04:53:08,087 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId {room.room_id}']
        with (patch.object(cli, 'AdventureBattleExit', return_value=observer),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch('macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=launch),
              patch.object(self.stop, 'wait')):
            release = cli._wait_for_normal_room_release(
                SimpleNamespace(bridge=self.bridge), 73, room, context, 100, self.stop)
        self.assertIs(release, NormalRoomRelease.DISCONNECTED)
        observer.request.assert_called_once_with(73, self.stop, expected_process=process, ready_only=True)
        process.terminate.assert_not_called()

        client = self.receiver
        client.bridge, client.stopped, client._combat_identity = self.bridge, self.stop, 3001
        client.mutation_context.return_value = 'same account, disconnected room channel'

        def admit(_channel, _stopped, *, expected_context):
            self.assertEqual(expected_context, 'same account, disconnected room channel')
            self.reconnect_normal()
            client.mutation_context.return_value = 'same account, confirmed replacement channel'

        with (patch.object(cli, '_wait_for_normal_catalog', return_value={431: 2303}),
              patch.object(cli, '_require_no_battle'),
              patch.object(self.bridge, 'admit_normal', side_effect=admit) as admit_channel,
              patch.object(cli, 'monotonic', side_effect=[0, 5])):
            replacement = cli._confirm_normal_channel(client, 431, retry_room=(room, context))
        admit_channel.assert_called_once_with(431, self.stop, expected_context='same account, disconnected room channel')
        client.read_room_owner_identity.assert_not_called()
        client.refresh.assert_not_called()

        def post(target, _packet, _stopped, *, operation, before_post):
            self.assertEqual(target, (self.bridge.script, 'replacement', 5))
            self.assertEqual(operation, 'createRoom')
            with self.bridge.lock:
                self.assertTrue(before_post())
            self.observe('replacement', 'callBackJoinRoom', [1, self.joined | {'roomId': 400}, []])

        self.bridge._send_packet.side_effect = post
        next_room = self.bridge.create_normal_room(
            431, self.settings, self.stop, character_id=3001,
            retry_room=(room, context, replacement))
        self.assertEqual(next_room.room_id, '400')

    def test_reconnected_channel_cannot_retry_after_another_room_was_joined_and_left(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        context = self.bridge.normal_room_context(room)
        self.bridge.socket_closed('normal')
        self.reconnect_normal()
        self.observe('replacement', 'callBackJoinRoom', [1, self.joined | {'roomId': 400}, []])
        self.observe('replacement', 'callBackLeaveRoom', [])
        self.bridge._send_packet.reset_mock()

        with self.assertRaisesRegex(InterruptedError, '账号、频道或房间已变化'):
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001,
                                           retry_room=(room, context, self.receiver.mutation_context()))
        self.bridge._send_packet.assert_not_called()

    def test_retry_admission_cannot_use_refreshed_tasks_from_a_replacement_account(self):
        client = SeasonWeeklyClient(timeout=.1)
        bridge = client.bridge = self.bridge
        bridge.socket_closed('normal')
        old = client.mutation_context()
        bridge.socket_tokens['master'] += 1
        client.tasks_context = client.mutation_context()
        with (patch.object(cli.AdventureBattleExit, 'find_battle', return_value=None),
              patch.object(bridge, 'admit_normal') as admit,
              self.assertRaises(SendContextChanged)):
            client.admit_normal_channel(431, expected_context=old)
        admit.assert_not_called()

    def test_timeout_force_closes_only_the_confirmed_battle_when_native_return_stalls(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        context = self.bridge.normal_room_context(room)
        observer = Mock(error='')
        process = Mock(pid=211)
        process.create_time.return_value = 101
        process.is_running.return_value = True
        observer.find_battle.side_effect = lambda _: process.pid if process.is_running() else None
        observer.watch.return_value = observer.request.return_value = process.pid
        clock = 0

        def wait(seconds):
            nonlocal clock
            clock += seconds

        def kill():
            self.assertGreaterEqual(clock, 10)
            process.is_running.return_value = False
            self.observe('normal', 'callBackLeaveRoom', [])

        process.kill.side_effect = kill
        launch = [f'04:53:08,087 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId {room.room_id}']
        with (patch.object(cli, 'AdventureBattleExit', return_value=observer),
              patch.object(cli.psutil, 'Process', return_value=process),
              patch.object(cli, 'lobby_pid', return_value=73),
              patch.object(cli, 'desktop_key_down', return_value=False),
              patch.object(cli, 'monotonic', side_effect=lambda: clock),
              patch('macroflow.execution.adventure_battle_exit._battle_launch_log', return_value=launch),
              patch.object(self.stop, 'wait', side_effect=wait)):
            cli._wait_for_normal_room_release(SimpleNamespace(bridge=self.bridge), 73, room, context, 100, self.stop)
        observer.request.assert_called_once_with(73, self.stop, expected_process=process, ready_only=True)
        process.kill.assert_called_once_with()

    def test_intervening_join_and_leave_blocks_old_room_retry_at_send_barrier(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.bridge.start_normal_room(room, self.stop)
        context = self.bridge.normal_room_context(room)
        self.observe('normal', 'callBackLeaveRoom', [])
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)

        def post(target, packet, stopped, *, operation, before_post):
            self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'roomId': 400}, []])
            self.observe('normal', 'callBackLeaveRoom', [])
            with self.bridge.lock:
                before_post()
            self.fail('发送前仍接受了期间加入过其他房间的旧凭据')

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(InterruptedError, '账号、频道或房间已变化'):
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001,
                                           retry_room=(room, context))

    def test_server_room_name_can_differ_when_owner_and_settings_match(self):
        joined = self.joined | {'roomName': '服务器房间名', 'password': ''}

        def post(target, packet, stopped, *, operation, before_post, **kwargs):
            self.assertTrue(before_post())
            if operation == 'createRoom':
                self.observe('normal', 'callBackJoinRoom', [1, joined, []])
            elif operation == 'roomList':
                self.observe('normal', 'callBackRefreshCurrentRoom', [joined | {'roomName': '房间列表显示名'}])
                self.observe('normal', 'callBackShowRoomList', [[joined | {'isEncrypt': True}], 431])
            else:
                self.assertEqual(operation, 'startGame')
                self.observe('normal', 'callBackStartGame',
                             [3001, joined['roomId'], 'battle', 3000, 't', 'token', 'm'])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001, timeout=.05)
        self.assertTrue(room.password_protected)
        self.observe('normal', 'callBackRefreshCurrentRoom', [joined])
        self.assertEqual(self.bridge.start_normal_room(room, self.stop).room_id, room.room_id)

    def test_refresh_display_name_during_start_keeps_room_confirmation(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            self.assertTrue(before_post())
            self.observe('normal', 'callBackRefreshCurrentRoom', [self.joined | {'roomName': '开局显示名'}])
            self.observe('normal', 'callBackStartGame',
                         [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])

        self.bridge._send_packet.side_effect = post
        self.assertEqual(self.bridge.start_normal_room(room, self.stop, timeout=.05).room_id, room.room_id)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_different_room_name_requires_trusted_matching_owner(self):
        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'roomName': '服务器房间名'}, []])

        for character_id in (None, 4001):
            with self.subTest(character_id=character_id):
                self.setUp()
                self.bridge._send_packet.side_effect = post
                with self.assertRaises(TimeoutError):
                    self.bridge.create_normal_room(431, self.settings, self.stop,
                                                   character_id=character_id, timeout=.01)

    def test_changed_room_id_prevents_start_even_when_room_settings_match(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.observe('normal', 'callBackRefreshCurrentRoom', [self.joined | {'roomId': 42}])

        with self.assertRaises(RuntimeError):
            self.bridge.start_normal_room(room, self.stop)
        self.bridge._send_packet.assert_called_once()

    def test_wrong_channel_cannot_post(self):
        with self.assertRaises(SendContextChanged):
            self.bridge.create_normal_room(432, self.settings, self.stop)
        self.bridge._send_packet.assert_not_called()

    def test_created_room_cannot_start_on_replaced_channel_socket(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.bridge.normal_socket = 'other'
        self.bridge.normal_channels[431] = 2304
        self.bridge._normal_channel = _NormalChannel(431, self.bridge._normal_account(), 'other', 3)

        with self.assertRaises(SendContextChanged):
            self.bridge.start_normal_room(room, self.stop)
        self.bridge._send_packet.assert_called_once()

    def test_unconfirmed_create_is_not_reposted(self):
        def unacknowledged(*args, before_post, **kwargs):
            with self.bridge.lock:
                self.assertTrue(before_post())
        self.bridge._send_packet.side_effect = unacknowledged
        with self.assertRaises(TimeoutError):
            self.bridge.create_normal_room(431, self.settings, self.stop, timeout=0.01)
        with self.assertRaises(RuntimeError):
            self.bridge.create_normal_room(431, self.settings, self.stop)
        self.bridge._send_packet.assert_called_once()

    def test_room_already_confirmed_on_this_channel_prevents_create(self):
        self.observe('normal', 'callBackRefreshCurrentRoom', [self.joined])
        with self.assertRaises(SendContextChanged):
            self.bridge.create_normal_room(431, self.settings, self.stop)
        self.bridge._send_packet.assert_not_called()

    def test_wrong_normal_room_rule_cannot_confirm_created_room(self):
        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'ruleValue': 3}, []])

        self.bridge._send_packet.side_effect = post
        with self.assertRaises(TimeoutError):
            self.bridge.create_normal_room(431, self.settings, self.stop, timeout=.01)

    def test_native_create_denial_returns_server_code(self):
        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            self.observe('normal', 'callBackCanNotCreateRoom', [-4])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '服务器拒绝普通建房（-4）'):
            self.bridge.create_normal_room(431, self.settings, self.stop, timeout=.01)

    def test_masked_password_requires_matching_protected_room_list_row(self):
        def post(target, packet, stopped, *, operation, before_post, **kwargs):
            if before_post is not None:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            if message['functionName'] == 'createRoom':
                self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'password': ''}, []])
            else:
                self.assertEqual(message['functionName'], 'roomList')
                row = self.joined | {'isEncrypt': True}
                row.pop('password')
                self.observe('other', 'callBackShowRoomList', [[row], 431])
                self.observe('normal', 'callBackShowRoomList', [
                    [row | {'roomId': 42}],
                    431,
                ])
                self.observe('normal', 'callBackShowRoomList', [[row], 431])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001, timeout=.05)
        self.assertEqual(room.room_id, str(self.joined['roomId']))
        self.assertTrue(room.password_protected)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_confirmed_leave_during_create_password_validation_releases_owned_room(self):
        for query_posted in (False, True):
            with self.subTest(query_posted=query_posted):
                self.joined['roomId'] += 1

                def post(target, packet, stopped, *, operation, before_post, **kwargs):
                    if operation == 'createRoom':
                        self.assertTrue(before_post())
                        self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'password': ''}, []])
                        return True
                    self.assertEqual(operation, 'roomList')
                    if query_posted:
                        self.assertTrue(before_post())
                    self.observe('normal', 'callBackLeaveRoom', [])
                    if not query_posted:
                        self.assertFalse(before_post())
                    return query_posted

                self.bridge._send_packet.side_effect = post
                with self.assertRaises(NormalRoomLeftBeforeStart) as departure:
                    self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
                room, context = departure.exception.room, departure.exception.context
                self.assertEqual(room.room_id, str(self.joined['roomId']))
                self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)
                self.assertIsNone(self.bridge._room_operation)

    def test_leave_after_join_result_before_create_returns_still_releases_exact_room(self):
        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'createRoom')
            self.assertTrue(before_post())
            self.observe('normal', 'callBackJoinRoom', [1, self.joined, []])
            self.observe('normal', 'callBackLeaveRoom', None)
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaises(NormalRoomLeftBeforeStart) as departure:
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        room, context = departure.exception.room, departure.exception.context
        self.assertIs(self.bridge.normal_room_release(room, context), NormalRoomRelease.RELEASED)
        self.bridge._send_packet.assert_called_once()

    def test_leave_after_create_candidate_has_started_does_not_authorize_replacement(self):
        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'createRoom')
            self.assertTrue(before_post())
            self.observe('normal', 'callBackJoinRoom', [1, self.joined, []])
            self.observe('normal', 'callBackStartGame',
                         [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])
            self.observe('normal', 'callBackLeaveRoom', [])
            return True

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(InterruptedError, '普通房间已离开') as departure:
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.assertNotIsInstance(departure.exception, NormalRoomLeftBeforeStart)
        self.assertIsNotNone(self.bridge._room_operation)
        self.bridge._send_packet.assert_called_once()

    def test_unlisted_created_room_preserves_unknown_protection_status(self):
        def post(target, packet, stopped, *, operation, before_post, **kwargs):
            self.assertTrue(before_post())
            if operation == 'createRoom':
                self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'password': ''}, []])
            elif operation == 'startGame':
                self.observe('normal', 'callBackStartGame',
                             [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])
            else:
                self.assertEqual(operation, 'roomList')
                self.observe('normal', 'callBackShowRoomList', [[], 431])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001, timeout=.05)
        self.assertEqual(room.room_id, str(self.joined['roomId']))
        self.assertIsNone(room.password_protected)
        self.assertEqual(self.bridge.start_normal_room(room, self.stop).room_id, room.room_id)
        self.assertEqual(self.bridge._send_packet.call_count, 3)

    def test_room_owner_change_during_password_query_invalidates_create(self):
        def post(target, packet, stopped, *, operation, before_post, **kwargs):
            self.assertTrue(before_post())
            if operation == 'createRoom':
                self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'password': ''}, []])
            else:
                self.assertEqual(operation, 'roomList')
                self.observe('normal', 'callBackRefreshCurrentRoom', [self.joined | {'createCharacterId': 4001}])
                self.observe('normal', 'callBackShowRoomList', [[self.joined | {'isEncrypt': True}], 431])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(InterruptedError, '房主已变化'):
            self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001, timeout=.05)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_refresh_map_change_during_start_invalidates_room_confirmation(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'startGame')
            self.assertTrue(before_post())
            self.observe('normal', 'callBackRefreshCurrentRoom',
                         [self.joined | {'roomName': '开局显示名', 'sceneId': 50}])
            self.observe('normal', 'callBackStartGame',
                         [3001, self.joined['roomId'], 'battle', 3000, 't', 'token', 'm'])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(InterruptedError, '设置已变化.*sceneId'):
            self.bridge.start_normal_room(room, self.stop, timeout=.05)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_changed_room_settings_prevent_start(self):
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001)
        self.observe('normal', 'callBackRefreshCurrentRoom', [self.joined | {'sceneId': 50}])

        with self.assertRaises(RuntimeError):
            self.bridge.start_normal_room(room, self.stop)
        self.bridge._send_packet.assert_called_once()

    def test_listed_open_room_cannot_start_if_password_was_requested(self):
        def post(target, packet, stopped, *, operation, before_post, **kwargs):
            self.assertTrue(before_post())
            if operation == 'createRoom':
                self.observe('normal', 'callBackJoinRoom', [1, self.joined | {'password': ''}, []])
            else:
                self.assertEqual(operation, 'roomList')
                self.observe('normal', 'callBackShowRoomList', [[self.joined | {'isEncrypt': False}], 431])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_normal_room(431, self.settings, self.stop, character_id=3001, timeout=.05)
        self.assertIs(room.password_protected, False)
        with self.assertRaisesRegex(RuntimeError, '没有密码保护'):
            self.bridge.start_normal_room(room, self.stop)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_adventure_prepares_owned_team_and_waits_for_room_binding(self):
        self.bridge.normal_socket = None
        self.bridge.rpg_socket = 'rpg'
        self.bridge.rpg_authenticated = True
        self.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}])
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [False])

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(target, (self.bridge.script, 'rpg', 4))
            with self.bridge.lock:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            self.assertEqual(message['functionName'], operation)
            if operation == 'createRpgTeam':
                self.assertEqual(arguments(message), [1012])
                self.observe('rpg', 'callbackCreateRpgTeam', [1, {
                    'teamId': 777, 'rpgGameDifficultyId': 1012, 'owner': {'uid': 501}, 'teamStatus': 0,
                }])
            else:
                self.assertEqual(arguments(message), [1012, '13'])
                self.observe('rpg', 'callbackAddRpgRoom', [{
                    'roomId': 4321, 'rpgGameDifficultyId': 1012, 'isPswRoom': True,
                }])
                self.observe('rpg', 'callbackCreateRpgRoom', [1, None])
                self.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_adventure_room(1012, '13', self.stop)
        self.assertEqual(asdict(room), {'room_id': '1234', 'difficulty_id': 1012,
                                      'password_protected': True, 'multiple_id': 1, 'camp': None})
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def test_adventure_room_accepts_room_push_without_callback_create_room(self):
        """冒险频道实测没有 callbackCreateRpgRoom：房间列表推送 + 开局回调就算成功。"""
        self.bridge.normal_socket = None
        self.bridge.rpg_socket = 'rpg'
        self.bridge.rpg_authenticated = True
        self.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}])
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [False])

        def post(target, packet, stopped, *, operation, before_post):
            with self.bridge.lock:
                self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            if operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [1, {
                    'teamId': 777, 'rpgGameDifficultyId': 1012, 'owner': {'uid': 501}, 'teamStatus': 0,
                }])
                return
            self.observe('rpg', 'callbackAddRpgRoom', [{
                'roomId': 4321, 'rpgGameDifficultyId': 1012, 'isPswRoom': True,
            }])
            self.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_adventure_room(1012, '13', self.stop)
        self.assertEqual(room.room_id, '1234')
        self.assertTrue(room.password_protected)
        self.assertEqual(self.bridge._send_packet.call_count, 2)

    def prepare_adventure(self):
        self.bridge.normal_socket = None
        self.bridge.rpg_socket = 'rpg'
        self.observe('master', 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 501}}])
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [False])
        self.observe('rpg', 'callbackCreateRpgTeam', [1, {
            'teamId': 777, 'rpgGameDifficultyId': 1012, 'owner': {'uid': 501}, 'teamStatus': 0,
        }])

    def test_adventure_existing_team_conflict_leaves_once_then_creates_room(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackLeaveRpgTeam', [])  # The current team is unknown on attach.
        operations = []

        def post(target, packet, stopped, *, operation, before_post, team_leave=False):
            operations.append(operation)
            self.assertEqual(target, (self.bridge.script, 'rpg', 4))
            self.assertTrue(before_post())
            message, = FrameStream().feed(packet)
            self.assertEqual(message['functionName'], operation)
            self.assertIs(team_leave, operation == 'leaveRpgTeam')
            if operations == ['createRpgTeam']:
                self.observe('rpg', 'callbackCreateRpgTeam', [-2, None])
            elif operation == 'leaveRpgTeam':
                self.assertEqual(arguments(message), [])
                self.observe('rpg', 'callbackLeaveRpgTeam', None)
            elif operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [1, {
                    'teamId': 778, 'rpgGameDifficultyId': 1012, 'owner': {'uid': 501}, 'teamStatus': 0,
                }])
            elif operation == 'createRpgRoom':
                self.observe('rpg', 'callbackCreateRpgRoom', [1, None])
                self.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet.side_effect = post
        room = self.bridge.create_adventure_room(1012, '', self.stop, timeout=.05)
        self.assertEqual(room.room_id, '1234')
        self.assertEqual(operations, ['createRpgTeam', 'leaveRpgTeam', 'createRpgTeam', 'createRpgRoom'])

    def test_adventure_leave_ignores_wrong_channel_or_invalid_receipt(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackLeaveRpgTeam', [])
        operations = []

        def post(target, packet, stopped, *, operation, before_post, **options):
            operations.append(operation)
            self.assertTrue(before_post())
            if operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [-2, None])
            elif operation == 'leaveRpgTeam':
                self.observe('other', 'callbackLeaveRpgTeam', [])
                self.observe('rpg', 'callbackLeaveRpgTeam', [-1])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(TimeoutError, '退队回执'):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.assertEqual(operations, ['createRpgTeam', 'leaveRpgTeam'])

    def test_adventure_recovery_does_not_leave_twice_on_repeated_conflict(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackLeaveRpgTeam', [])
        operations = []

        def post(target, packet, stopped, *, operation, before_post, **options):
            operations.append(operation)
            self.assertTrue(before_post())
            if operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [-2, None])
            elif operation == 'leaveRpgTeam':
                self.observe('rpg', 'callbackLeaveRpgTeam', [])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '已经在其他队伍.*-2'):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.assertEqual(operations, ['createRpgTeam', 'leaveRpgTeam', 'createRpgTeam'])

    def test_adventure_leave_aborts_recovery_if_channel_changes(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackLeaveRpgTeam', [])
        operations = []

        def post(target, packet, stopped, *, operation, before_post, **options):
            operations.append(operation)
            self.assertTrue(before_post())
            if operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [-2, None])
            elif operation == 'leaveRpgTeam':
                self.observe('rpg', 'callbackLeaveRpgTeam', [])
                self.bridge.socket_tokens['rpg'] = 8

        self.bridge._send_packet.side_effect = post
        with self.assertRaises(InterruptedError):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.assertEqual(operations, ['createRpgTeam', 'leaveRpgTeam'])

    def test_adventure_leaves_an_observed_idle_team_before_preparing(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackJoinRpgTeam', [1, {
            'teamId': 779, 'rpgGameDifficultyId': 1013, 'owner': {'uid': 502}, 'teamStatus': 0,
        }])
        operations = []

        def post(target, packet, stopped, *, operation, before_post, **options):
            operations.append(operation)
            self.assertTrue(before_post())
            if operation == 'leaveRpgTeam':
                self.observe('rpg', 'callbackLeaveRpgTeam', [])
            elif operation == 'createRpgTeam':
                self.observe('rpg', 'callbackCreateRpgTeam', [-1, None])

        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '冒险队伍准备失败'):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.assertEqual(operations, ['leaveRpgTeam', 'createRpgTeam'])

    def test_adventure_does_not_leave_an_observed_busy_team(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackJoinRpgTeam', [1, {
            'teamId': 779, 'rpgGameDifficultyId': 1013, 'owner': {'uid': 502}, 'teamStatus': 1,
        }])
        with self.assertRaises(SendContextChanged):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.bridge._send_packet.assert_not_called()

    def test_adventure_does_not_leave_if_the_team_changes_before_sending(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackJoinRpgTeam', [1, {
            'teamId': 779, 'rpgGameDifficultyId': 1013, 'owner': {'uid': 502}, 'teamStatus': 0,
        }])

        def post(target, packet, stopped, *, operation, before_post, **options):
            self.assertEqual(operation, 'leaveRpgTeam')
            with self.bridge.lock:
                self.observe('rpg', 'callbackJoinRpgTeam', [1, {
                    'teamId': 780, 'rpgGameDifficultyId': 1013, 'owner': {'uid': 503}, 'teamStatus': 0,
                }])
                return before_post()

        self.bridge._send_packet.side_effect = post
        with self.assertRaises(SendContextChanged):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.bridge._send_packet.assert_called_once()

    def test_adventure_team_change_after_create_cannot_confirm_another_room(self):
        self.prepare_adventure()

        def post(target, packet, stopped, *, operation, before_post):
            self.assertEqual(operation, 'createRpgRoom')
            self.assertTrue(before_post())
            self.observe('rpg', 'callbackChangeRpgTeam', [1, 1013, 1])
            self.observe('rpg', 'callbackCreateRpgRoom', [1, None])
            self.observe('rpg', 'callBackStartRpgGame', ['1234', 'battle', 3000, 't', 'token'])

        self.bridge._send_packet.side_effect = post
        with self.assertRaises(InterruptedError):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.bridge._send_packet.assert_called_once()

    def test_adventure_reconnect_prompt_blocks_create_until_out_of_battle(self):
        self.prepare_adventure()
        self.observe('rpg', 'callbackEnterRpgServerSuccess', [True])

        with self.assertRaises(SendContextChanged):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.bridge._send_packet.assert_not_called()

        def post(target, packet, stopped, *, operation, before_post):
            self.assertTrue(before_post())
            self.observe('rpg', 'callbackCreateRpgRoom', [-1, None])

        self.observe('rpg', 'callbackRpgUserChangeInGameServer', [False])
        self.bridge._send_packet.side_effect = post
        with self.assertRaisesRegex(RuntimeError, '服务器拒绝冒险建房'):
            self.bridge.create_adventure_room(1012, '', self.stop, timeout=.01)
        self.bridge._send_packet.assert_called_once()
