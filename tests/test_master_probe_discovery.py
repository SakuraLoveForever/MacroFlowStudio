"""Account discovery uses decoded traffic; all transport calls stay mocked."""
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import background_game_actions as actions
from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream
from tests.helpers.adventure_transport import mock_packet_send


class MasterProbeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.receiver = Mock()
        self.bridge = AdventureBridge(self.receiver)
        self.bridge.script = Mock()
        self.wire = mock_packet_send(self.bridge)
        self.stopped = threading.Event()

    def observe(self, socket, name='callbackUnknownStatus', direction='in'):
        self.bridge.observe(socket, direction, {'functionName': name, 'parameters': []}, 2000)

    def test_decoded_rpc_can_be_queried_before_the_next_heartbeat(self):
        for direction in ('in', 'out'):
            with self.subTest(direction=direction):
                self.observe(direction, direction=direction)
                self.assertTrue(self.bridge.probe_master(self.stopped))
                socket, packet, _token = self.wire.call_args.args
                self.assertEqual(socket, direction)
                self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'],
                                 'getClientRpgUserInfo')
                self.assertIsNone(self.bridge.master_socket)
                self.assertFalse(self.bridge.probe_master(self.stopped))

    def test_chat_and_adventure_traffic_are_excluded_from_account_queries(self):
        self.observe('chat', 'onSyncNewMessage')
        self.observe('rpg', 'callbackGetRpgRoomList')
        self.observe('account')
        self.assertTrue(self.bridge.probe_master(self.stopped))
        self.assertEqual(self.wire.call_args.args[0], 'account')
        self.assertFalse(self.bridge.probe_master(self.stopped))
        self.assertIsNone(self.bridge.master_socket)

    def test_closed_candidate_loses_rpc_evidence_until_new_traffic(self):
        self.observe('candidate')
        self.bridge.socket_closed('candidate')
        self.assertFalse(self.bridge.probe_master(self.stopped))
        self.observe('candidate')
        self.assertTrue(self.bridge.probe_master(self.stopped))

    def test_discovery_status_distinguishes_traffic_query_and_account_confirmation(self):
        self.assertIn('等待大厅通信', self.bridge.master_probe_status)
        self.observe('private-socket')
        self.assertIn('可查询 1', self.bridge.master_probe_status)
        self.bridge.probe_master(self.stopped)
        self.assertIn('等待账号资料回包', self.bridge.master_probe_status)
        self.assertNotIn('private-socket', self.bridge.master_probe_status)
        self.observe('private-socket', 'callbackGetClientRpgUserInfo')
        self.assertEqual(self.bridge.master_socket, 'private-socket')
        self.assertIn('已确认账号连接', self.bridge.master_probe_status)

    def test_afk_logs_discovery_phases_and_waits_for_account_reply_before_starting(self):
        clock = 0.0
        pending_account_reply = False
        requests = []
        messages = []

        def send_packet(socket, packet, _token):
            nonlocal pending_account_reply
            name = FrameStream().feed(bytes(packet))[0]['functionName']
            requests.append(name)
            if name == 'getClientRpgUserInfo':
                pending_account_reply = True
                self.assertIsNone(self.bridge.master_socket)
            elif name == 'kingScuffleStartAfk':
                self.assertFalse(pending_account_reply)
                self.assertEqual(self.bridge.master_socket, socket)
                self.bridge.observe(socket, 'in', {
                    'functionName': 'callbackStartKingScuffleAfk', 'parameters': [1, 123]}, 2000)
            return len(packet)

        def connect(receiver):
            self.bridge.receiver = receiver
            self.bridge.connect = Mock()
            self.wire.side_effect = send_packet
            return self.bridge

        def wait(seconds):
            nonlocal clock, pending_account_reply
            clock += seconds
            if pending_account_reply:
                self.bridge.observe('private-socket', 'in', {
                    'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{}]}, 2000)
                pending_account_reply = False
            elif seconds and not self.bridge.last_rpc:
                self.observe('private-socket')
            return True

        with patch.object(actions, 'AdventureBridge', side_effect=connect), \
                patch.object(actions, 'AdventureRecovery'), \
                patch('psutil.process_iter', return_value=[
                    Mock(pid=7, **{'name.return_value': 'AirLobbyPreloader.exe'})]), \
                patch.object(actions.time, 'monotonic', side_effect=lambda: clock):
            actions.run_background_game_action(
                'king_scuffle_afk', stopped=lambda: False, wait=wait,
                progress=messages.append, wait_timeout_seconds=20)

        self.assertEqual(requests, ['getClientRpgUserInfo', 'kingScuffleStartAfk'])
        phases = ['等待大厅通信', '可查询 1', '等待账号资料回包', '已确认账号连接，识别耗时',
                  '已发送一次后台托管请求', '服务器已确认开启乱斗托管']
        positions = [next(index for index, message in enumerate(messages) if phase in message)
                     for phase in phases]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(all('private-socket' not in message for message in messages))


if __name__ == '__main__':
    unittest.main()
