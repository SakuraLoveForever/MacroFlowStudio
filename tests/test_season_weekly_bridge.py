import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream, _packet, encode_rpc
from macroflow.execution.season_weekly import SeasonWeeklyClient
from tests.helpers.adventure_transport import mock_packet_send


class SeasonWeeklyBridgeTests(unittest.TestCase):
    def bridge(self):
        bridge = AdventureBridge(Mock())
        bridge.session, bridge.script = object(), Mock()
        bridge.master_socket = 'master'
        wire = mock_packet_send(bridge)
        return bridge, wire

    def test_only_master_channel_list_and_matching_room_list_identify_normal_channel(self):
        bridge, wire = self.bridge()
        stopped = threading.Event()
        bridge.discover_normal(stopped)
        packet = wire.call_args.args[1]
        self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'], 'getRoomChannel')
        bridge.observe('master', 'in', {'functionName': 'callChannelList',
            'parameters': [[{'id': 2, 'port': 2401}], {}]}, 2000)
        bridge.observe('normal', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2401)
        bridge.probe_normal(stopped)
        self.assertEqual(wire.call_args.args[0], 'normal')
        bridge.observe('normal', 'in', {'functionName': 'callBackShowRoomList',
                       'parameters': [[], 99]}, 2401)
        self.assertIsNone(bridge.normal_socket)
        bridge.observe('normal', 'in', {'functionName': 'callBackShowRoomList',
                       'parameters': [[], 2]}, 2401)
        self.assertEqual(bridge.normal_socket, 'normal')
        bridge.send('normal', 'roomList', [], stopped)
        self.assertEqual(wire.call_args.args[0], 'normal')

    def test_malformed_room_list_reply_does_not_identify_a_channel(self):
        bridge, _wire = self.bridge()
        stopped = threading.Event()
        bridge.discover_normal(stopped)
        bridge.observe('master', 'in', {'functionName': 'callChannelList',
                       'parameters': [[{'id': 2, 'port': 2401}], {}]}, 2000)
        bridge.observe('normal', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2401)
        bridge.observe('normal', 'in', {'functionName': 'callBackShowRoomList',
                       'parameters': []}, 2401)
        self.assertIsNone(bridge.normal_socket)

    def test_normal_mutations_are_rejected_on_master_rpg_and_festival(self):
        bridge, _wire = self.bridge()
        for role in ('master', 'rpg', 'festival'):
            with self.subTest(role=role), self.assertRaises(ValueError):
                bridge.send(role, 'fastJoinRoom', [1, 0, 0, 0], threading.Event())
        with self.assertRaises(ValueError):
            bridge.send('master', 'channelAvaliable', [2], threading.Event(), before_post=lambda: True)

    def test_room_writes_cannot_bypass_native_engine_role_and_settlement(self):
        bridge, wire = self.bridge()
        bridge.normal_socket, bridge.global_socket = 'normal', 'global'
        stopped = threading.Event()
        for name, values in (('fastJoinRoom', [3, 0, 0, 0]), ('joinRoom', [1.0, '']),
                             ('startGame', []), ('leaveRoom', [])):
            for encode in (encode_rpc, _packet):
                with self.subTest(name=name, encoder=encode.__name__), self.assertRaises(ValueError):
                    encode(name, values)
            for role in ('normal', 'global'):
                with self.subTest(name=name, role=role), self.assertRaises(ValueError):
                    bridge.send(role, name, values, stopped)
        wire.assert_not_called()

    def test_blocked_room_write_keeps_the_account_available_for_task_claims(self):
        client = SeasonWeeklyClient()
        bridge = client.bridge = AdventureBridge(client)
        bridge.normal_socket, bridge.master_socket = 'normal', 'master'
        client.tasks_context = client.mutation_context()

        with self.assertRaises(ValueError):
            client.join(3)

        self.assertFalse(client.unknown)
        self.assertEqual(client.phase, 'idle')
        self.assertIsNone(client.pending)
        self.assertEqual(client.tasks_context, client.mutation_context())

    def test_self_rank_identity_read_cannot_be_routed_to_a_room_socket(self):
        bridge, wire = self.bridge()
        for role in ('normal', 'global', 'rpg', 'festival'):
            with self.subTest(role=role), self.assertRaises(ValueError):
                bridge.send(role, 'getReducedRankOverviewInfo', [2043001], threading.Event())
        wire.assert_not_called()

    def test_room_list_queries_use_null_noarg_vectors(self):
        for name in ('roomList', 'getRoomChannel', 'getGlobalRoomChannel'):
            self.assertIsNone(FrameStream().feed(encode_rpc(name, []))[0]['parameters'])

    def admission_bridge(self):
        bridge, _wire = self.bridge()
        bridge.socket_tokens['master'] = 1
        bridge.discover_normal(threading.Event())
        bridge.observe('master', 'in', {'functionName': 'callChannelList',
                       'parameters': [[{'id': 2, 'port': 2401}], {}]}, 2000)
        return bridge

    def test_all_area_search_accepts_only_the_current_master_reply_and_exact_mode(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        context = bridge.receiver.mutation_context.return_value
        row = {'roomId': 2 * 2**38 + 5, 'raceType': 3}

        def send(socket, packet, token):
            self.assertEqual((socket, token), ('master', 1))
            rpc, = FrameStream().feed(bytes(packet))
            self.assertEqual((rpc['functionName'], list(rpc['parameters'])),
                             ('searchRoomListAllChannel', [3, 0, 0]))
            for source, rows in (('other', []), ('master', [{'raceType': 6}]), ('master', [row])):
                bridge.observe(source, 'in', {'functionName': 'onSearchRoomListAllChannel',
                               'parameters': [rows]}, 2000)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        self.assertEqual(bridge.search_normal_rooms(3, stopped, expected_context=context, timeout=.1), [row])
        wire.assert_called_once()

    def test_all_area_search_does_not_use_previous_reply_as_a_fresh_search(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        wire = mock_packet_send(bridge)
        with self.assertRaises(TimeoutError):
            bridge.search_normal_rooms(3, stopped, timeout=.001)
        with self.assertRaises(TimeoutError):
            bridge.search_normal_rooms(6, stopped, timeout=.001)
        wire.assert_called_once()
        bridge.observe('master', 'in', {'functionName': 'onSearchRoomListAllChannel',
                       'parameters': [[]]}, 2000)
        with self.assertRaises(TimeoutError):
            bridge.search_normal_rooms(6, stopped, timeout=.001)
        self.assertEqual(wire.call_count, 2)

    def test_room_status_refresh_rejects_wrong_reply_socket_mode_and_id(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        room_id = 2 * 2**38 + 5
        row = {'roomId': float(room_id), 'raceType': 3, 'status': 0}
        context = bridge.receiver.mutation_context.return_value

        def send(socket, packet, token):
            self.assertEqual((socket, token), ('master', 1))
            rpc, = FrameStream().feed(bytes(packet))
            self.assertEqual((rpc['functionName'], list(rpc['parameters'])), ('refreshRoomStatus', [str(room_id)]))
            for source, name, rows in (
                    ('other', 'onRefreshRoomStatus', [row]),
                    ('master', 'onSearchRoomListAllChannel', [row]),
                    ('master', 'onRefreshRoomStatus', [{**row, 'roomId': room_id + 1}]),
                    ('master', 'onRefreshRoomStatus', [{**row, 'raceType': 6}]),
                    ('master', 'onRefreshRoomStatus', [row, row]),
                    ('master', 'onRefreshRoomStatus', [row])):
                bridge.observe(source, 'in', {'functionName': name, 'parameters': [rows]}, 2000)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        self.assertEqual(bridge.refresh_normal_rooms(3, [room_id], stopped,
                                                     expected_context=context, timeout=.1), [row])
        wire.assert_called_once()
        with self.assertRaises(ValueError):
            bridge.send('master', 'refreshRoomStatus', [str(room_id)], stopped)

    def test_unconfirmed_room_status_refresh_fences_late_same_socket_replies(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        room_id = 2 * 2**38 + 5
        wire = mock_packet_send(bridge)
        for _ in range(2):
            with self.assertRaises(TimeoutError):
                bridge.refresh_normal_rooms(3, [room_id], stopped, timeout=.001)
        wire.assert_called_once()
        bridge.observe('master', 'in', {'functionName': 'onSearchRoomListAllChannel', 'parameters': [[]]}, 2000)
        with self.assertRaises(TimeoutError):
            bridge.refresh_normal_rooms(3, [room_id], stopped, timeout=.001)
        wire.assert_called_once()
        bridge.observe('master', 'in', {'functionName': 'onRefreshRoomStatus', 'parameters': [[]]}, 2000)
        with self.assertRaises(TimeoutError):
            bridge.refresh_normal_rooms(3, [room_id], stopped, timeout=.001)
        self.assertEqual(wire.call_count, 2)

    def test_room_status_refresh_does_not_follow_a_recycled_master_socket(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        room_id = 2 * 2**38 + 5

        def send(socket, packet, _token):
            bridge.socket_tokens[socket] += 1
            bridge.observe(socket, 'in', {'functionName': 'onRefreshRoomStatus',
                           'parameters': [[{'roomId': room_id, 'raceType': 3}]]}, 2000)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        with self.assertRaises(SendContextChanged):
            bridge.refresh_normal_rooms(3, [room_id], stopped, timeout=.1)
        wire.assert_called_once()

    def test_all_area_search_discards_reply_after_login_even_if_master_handle_is_unchanged(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()

        def send(socket, packet, _token):
            bridge.observe(socket, 'in', {'functionName': 'callBackGetUserDataByLogin',
                           'parameters': [{'characterId': 456}]}, 2000)
            bridge.observe(socket, 'in', {'functionName': 'onSearchRoomListAllChannel',
                           'parameters': [[{'raceType': 3}]]}, 2000)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        with self.assertRaises(SendContextChanged):
            bridge.search_normal_rooms(3, stopped, timeout=.1)
        wire.assert_called_once()

    def test_checked_generic_mutation_revalidates_context_inside_native_post_fence(self):
        bridge = self.admission_bridge()
        bridge.normal_socket = 'normal'
        bridge.socket_tokens['normal'] = 2
        context = ('old account',)
        bridge.receiver.mutation_context.return_value = context
        wire = mock_packet_send(bridge)
        original = bridge._send_packet

        def change_account_before_send(*args, **kwargs):
            bridge.receiver.mutation_context.return_value = ('new account',)
            return original(*args, **kwargs)

        with patch.object(bridge, '_send_packet', side_effect=change_account_before_send):
            with self.assertRaises(SendContextChanged):
                bridge.send('master', 'completeTask', [8003535, False], threading.Event(), expected_context=context)
        wire.assert_not_called()

    def test_confirmed_normal_channel_id_expires_on_socket_reuse(self):
        bridge = self.admission_bridge()
        bridge.socket_tokens['normal'] = 2
        bridge.observe('normal', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2401)
        stopped = threading.Event()
        bridge.probe_normal(stopped)
        bridge.observe('normal', 'in', {'functionName': 'callBackShowRoomList',
                       'parameters': [[], 2]}, 2401)
        self.assertEqual(bridge.normal_channel_id, 2)
        bridge.socket_tokens['normal'] = 3
        self.assertIsNone(bridge.normal_channel_id)

    def test_admission_requires_matching_master_permission_login_and_room_list(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        bridge.socket_tokens['normal'] = 2

        def receive(socket, name, values, port):
            bridge.observe(socket, 'in', {'functionName': name, 'parameters': values}, port)

        def send(socket, packet, _token):
            rpc = FrameStream().feed(bytes(packet))[0]
            if rpc['functionName'] == 'channelAvaliable':
                self.assertEqual((socket, list(rpc['parameters'])), ('master', [2]))
                receive('other', 'onChannelAvaliable', [2, 1], 2000)
                receive('normal', 'callEnterChannelSuccess', [1, 2], 2401)
                receive('normal', 'callBackShowRoomList', [[], 2], 2401)
                self.assertIsNone(bridge.normal_socket)
                receive('master', 'onChannelAvaliable', [99, 1], 2000)
                receive('master', 'onChannelAvaliable', [2, 1], 2000)
                receive('normal', 'callEnterChannelSuccess', [1, 2], 2401)
                self.assertIsNone(bridge.normal_socket)
            else:
                self.assertEqual((socket, rpc['functionName']), ('normal', 'roomList'))
                receive('normal', 'callBackShowRoomList', [[], 99], 2401)
                self.assertIsNone(bridge.normal_socket)
                receive('normal', 'callBackShowRoomList', [[], 2], 2401)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        bridge.admit_normal(2, stopped, timeout=.1)
        self.assertEqual(bridge.normal_socket, 'normal')
        self.assertEqual(bridge.normal_channel_id, 2)
        self.assertEqual(wire.call_count, 2)

    def check_admission_waits_for_login(self, *, probe_before_admission):
        bridge = self.admission_bridge()
        stopped = threading.Event()
        bridge.socket_tokens['normal'] = 2

        calls = []
        logged_in = False

        def send(socket, packet, token):
            rpc, = FrameStream().feed(bytes(packet))
            calls.append((socket, token, rpc['functionName']))
            if rpc['functionName'] == 'channelAvaliable':
                bridge.observe('master', 'in', {'functionName': 'onChannelAvaliable',
                               'parameters': [2, 1]}, 2000)
            elif logged_in:
                bridge.observe('normal', 'in', {'functionName': 'callBackShowRoomList',
                               'parameters': [[], 2]}, 2401)
            return len(packet)

        def login_on_first_wait(_timeout):
            nonlocal logged_in
            if logged_in:
                return wait(_timeout)
            logged_in = True
            bridge.observe('normal', 'in', {'functionName': 'callEnterChannelSuccess',
                           'parameters': [1, 2]}, 2401)
            return False

        mock_packet_send(bridge, send)
        bridge.observe('normal', 'out', {'functionName': 'heartBeat', 'parameters': []}, 2401)
        if probe_before_admission:
            self.assertTrue(bridge.probe_normal(stopped, channel_id=2))
        wait = stopped.wait
        with patch.object(stopped, 'wait', side_effect=login_on_first_wait):
            bridge.admit_normal(2, stopped, timeout=.1)
        self.assertEqual(bridge.normal_channel_id, 2)
        return calls

    def test_admission_does_not_use_its_room_list_probe_before_login(self):
        self.assertEqual(self.check_admission_waits_for_login(probe_before_admission=False),
                         [('master', 1, 'channelAvaliable'), ('normal', 2, 'roomList')])

    def test_admission_probes_after_login_even_if_the_socket_was_already_probed(self):
        self.assertEqual(self.check_admission_waits_for_login(probe_before_admission=True),
                         [('normal', 2, 'roomList'), ('master', 1, 'channelAvaliable'),
                          ('normal', 2, 'roomList')])

    def test_admission_accepts_a_replacement_channel_socket(self):
        bridge = self.admission_bridge()
        stopped = threading.Event()

        def receive(socket, name, values, port):
            bridge.observe(socket, 'in', {'functionName': name, 'parameters': values}, port)

        def send(socket, packet, _token):
            self.assertEqual(socket, 'master')
            receive('master', 'onChannelAvaliable', [2, 1], 2000)
            bridge.socket_tokens['normal'] = 2
            receive('normal', 'callEnterChannelSuccess', [1, 2], 2401)
            bridge.socket_tokens['normal'] = 3  # The first channel connection was replaced.
            bridge.socket_tokens['normal2'] = 1
            receive('normal2', 'callEnterChannelSuccess', [1, 2], 2401)
            receive('normal2', 'callBackShowRoomList', [[], 2], 2401)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        bridge.admit_normal(2, stopped, timeout=.1)
        self.assertEqual(bridge.normal_socket, 'normal2')
        self.assertEqual(bridge.normal_channel_id, 2)
        self.assertEqual(wire.call_count, 1)

    def test_admission_timeout_never_reposts_membership_request(self):
        bridge = self.admission_bridge()
        wire = mock_packet_send(bridge)
        with self.assertRaises(TimeoutError):
            bridge.admit_normal(2, threading.Event(), timeout=.01)
        with self.assertRaises(RuntimeError):
            bridge.admit_normal(2, threading.Event(), timeout=.01)
        self.assertIsNone(bridge.normal_socket)
        self.assertEqual(wire.call_count, 1)

    def test_master_socket_incarnation_change_rejects_catalog(self):
        bridge = self.admission_bridge()
        wire = mock_packet_send(bridge)
        bridge.socket_tokens['master'] = 3
        with self.assertRaises(SendContextChanged):
            bridge.admit_normal(2, threading.Event(), timeout=.01)
        wire.assert_not_called()

    def test_master_login_change_after_post_fences_even_if_the_socket_is_reused(self):
        bridge = self.admission_bridge()

        def send(_socket, packet, _token):
            bridge.observe('master', 'in', {'functionName': 'callBackGetUserDataByLogin',
                           'parameters': [{'characterId': 456}]}, 2000)
            bridge.normal_requested = True
            bridge.observe('master', 'in', {'functionName': 'callChannelList',
                           'parameters': [[{'id': 2, 'port': 2401}], {}]}, 2000)
            bridge.observe('master', 'in', {'functionName': 'onChannelAvaliable',
                           'parameters': [2, 1]}, 2000)
            return len(packet)

        wire = mock_packet_send(bridge, send)
        with self.assertRaisesRegex(RuntimeError, '账号连接已变化'):
            bridge.admit_normal(2, threading.Event(), timeout=.01)
        self.assertIsNone(bridge.normal_socket)
        self.assertEqual(wire.call_count, 1)

    def test_account_change_discards_previously_confirmed_normal_socket(self):
        bridge = self.admission_bridge()
        bridge.normal_socket = 'normal'
        bridge.observe('master', 'in', {'functionName': 'callBackGetUserDataByLogin',
                       'parameters': [{'characterId': 456}]}, 2000)
        self.assertIsNone(bridge.normal_socket)
        self.assertFalse(bridge.normal_channels)

    def test_room_connection_appearing_before_post_prevents_channel_change(self):
        bridge = self.admission_bridge()
        wire = mock_packet_send(bridge)
        original = bridge._send_packet

        def open_room_before_send(*args, **kwargs):
            bridge.rpg_socket = 'rpg'
            return original(*args, **kwargs)

        with patch.object(bridge, '_send_packet', side_effect=open_room_before_send):
            with self.assertRaises(SendContextChanged):
                bridge.admit_normal(2, threading.Event(), timeout=.01)
        wire.assert_not_called()

    def test_internal_entry_requires_reading_tasks_and_no_existing_battle(self):
        client = SeasonWeeklyClient(timeout=.1)
        bridge = client.bridge = Mock(session=object(), normal_socket=None, master_socket='master', pid=100)
        with self.assertRaises(SendContextChanged):
            client.admit_normal_channel(2)
        client.tasks_context = client.mutation_context()
        with patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit.find_battle', return_value=object()):
            with self.assertRaises(SendContextChanged):
                client.admit_normal_channel(2)
        bridge.admit_normal.assert_not_called()
        with patch('macroflow.execution.adventure_battle_exit.AdventureBattleExit.find_battle', return_value=None):
            client.admit_normal_channel(2)
        bridge.admit_normal.assert_called_once_with(
            2, client.stopped, expected_context=client.tasks_context, timeout=.1)
        self.assertEqual(client.phase, 'idle')
