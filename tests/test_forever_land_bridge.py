import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge, NativeSendNotSent, NativeSendUncertain
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc
from tests.helpers.adventure_transport import mock_packet_send


class ForeverLandBridgeTests(unittest.TestCase):
    def bridge(self):
        bridge = AdventureBridge(Mock())
        bridge.script, bridge.session = Mock(), object()
        bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
        bridge.socket_tokens.update(master=1, rpg=2, festival=3)
        wire = mock_packet_send(bridge)
        return bridge, wire

    def probe_after_settle(self, bridge, stopped):
        with patch('macroflow.execution.adventure_bridge.time.monotonic', return_value=bridge._festival_ready_at):
            return bridge.probe_festival(stopped)

    def test_discovery_uses_festival_endpoint_and_unique_reply_before_mutations(self):
        bridge, wire = self.bridge()
        stopped = threading.Event()
        self.assertTrue(bridge.enter_festival(stopped))
        socket, packet, token = wire.call_args.args
        self.assertEqual((socket, token), ('master', 1))
        message = FrameStream().feed(bytes(packet))[0]
        self.assertEqual(message['functionName'], 'getGameChannelServerInfo')
        self.assertEqual(list(message['parameters']), ['festival', None])
        bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
            'parameters': [1, {'type': 'festival', 'port': 3456}]}, 2000)
        bridge.observe('festival', 'out', {'functionName': 'heartBeat', 'parameters': []}, 3456)
        with self.assertRaises(RuntimeError):
            bridge.send('festival', 'pickForeverLandItem', [10001], stopped)
        self.assertTrue(self.probe_after_settle(bridge, stopped))
        socket, packet, token = wire.call_args.args
        self.assertEqual((socket, token), ('festival', 3))
        self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'], 'getForeverLandUserBean')
        reply = {'functionName': 'callbackGetForeverLandUserBean', 'parameters': [{'level': 50}]}
        bridge.observe('festival', 'in', reply, 3456)
        bridge.receiver.receive.assert_called_once_with(reply)
        bridge.send('festival', 'pickForeverLandItem', [10001], stopped)
        self.assertEqual(wire.call_args.args[0], 'festival')

    def test_festival_reply_cannot_assign_a_known_master_or_rpg_socket(self):
        bridge, _wire = self.bridge()
        for socket in ('master', 'rpg'):
            bridge.observe(socket, 'in', {'functionName': 'callbackGetForeverLandUserBean',
                           'parameters': [{}]}, 2000)
        self.assertIsNone(bridge.festival_socket)
        bridge.receiver.receive.assert_not_called()

    def test_festival_discovery_retries_requests_the_native_bridge_did_not_send(self):
        bridge, _wire = self.bridge()
        stopped = threading.Event()
        outcomes = iter((False, True, False, True))
        wire = mock_packet_send(bridge, lambda _socket, packet, _token: len(packet) if next(outcomes) else 0)

        with self.assertRaises(NativeSendNotSent):
            bridge.enter_festival(stopped)
        self.assertTrue(bridge.enter_festival(stopped))
        bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
            'parameters': [1, {'type': 'festival', 'port': 3456}]}, 2000)
        bridge.observe('festival', 'out', {'functionName': 'heartBeat', 'parameters': []}, 3456)
        with self.assertRaises(NativeSendNotSent):
            self.probe_after_settle(bridge, stopped)
        self.assertTrue(self.probe_after_settle(bridge, stopped))
        self.assertFalse(self.probe_after_settle(bridge, stopped))
        self.assertEqual([call.args[0] for call in wire.call_args_list], ['master', 'master', 'festival', 'festival'])

    def festival_candidate(self):
        bridge, wire = self.bridge()
        stopped = threading.Event()
        self.assertTrue(bridge.enter_festival(stopped))
        bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
            'parameters': [1, {'type': 'festival', 'port': 3456}]}, 2000)
        bridge.observe('festival', 'out', {'functionName': 'heartBeat', 'parameters': []}, 3456)
        wire.reset_mock()
        return bridge, wire, stopped

    def test_festival_waits_for_settle_then_sends_only_one_discovery_read(self):
        with patch('macroflow.execution.adventure_bridge.time.monotonic', return_value=100) as clock:
            bridge, wire, stopped = self.festival_candidate()
            self.assertFalse(bridge.probe_festival(stopped))
            clock.return_value = 107.99
            self.assertFalse(bridge.probe_festival(stopped))
            bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
                'parameters': [1, {'type': 'festival', 'port': 3456}]}, 2000)
            wire.assert_not_called()
            clock.return_value = 108
            self.assertTrue(bridge.probe_festival(stopped))
            clock.return_value = 200
            self.assertFalse(bridge.probe_festival(stopped))
        wire.assert_called_once()
        socket, packet, token = wire.call_args.args
        self.assertEqual((socket, token), ('festival', 3))
        self.assertEqual(FrameStream().feed(bytes(packet))[0]['functionName'], 'getForeverLandUserBean')
        reply = {'functionName': 'callbackGetForeverLandUserBean', 'parameters': [{'level': 50}]}
        bridge.observe('festival', 'in', reply, 3456)
        self.assertEqual(bridge.festival_socket, 'festival')

    def test_festival_reply_rejects_changed_master_candidate_or_role(self):
        for changed in ('master', 'candidate', 'role'):
            with self.subTest(changed=changed):
                bridge, wire, stopped = self.festival_candidate()
                self.assertTrue(self.probe_after_settle(bridge, stopped))
                if changed == 'master':
                    bridge.socket_tokens['master'] = 4
                elif changed == 'candidate':
                    bridge.socket_tokens['festival'] = 4
                else:
                    bridge.rpg_socket = 'festival'
                self.assertFalse(self.probe_after_settle(bridge, stopped))
                wire.assert_called_once()
                bridge.observe('festival', 'in', {'functionName': 'callbackGetForeverLandUserBean',
                    'parameters': [{'level': 50}]}, 3456)
                self.assertIsNone(bridge.festival_socket)

    def test_festival_read_with_uncertain_native_send_never_retries(self):
        bridge, _, stopped = self.festival_candidate()
        wire = mock_packet_send(bridge, lambda _socket, packet, _token: len(packet) - 1)
        with self.assertRaises(NativeSendUncertain):
            self.probe_after_settle(bridge, stopped)
        self.assertFalse(self.probe_after_settle(bridge, stopped))
        wire.assert_called_once()

    def test_old_unsent_result_does_not_clear_replacement_festival_entry(self):
        bridge, _wire = self.bridge()
        stopped = threading.Event()

        def send(target, _packet, _stopped, **_kwargs):
            if target[2] == 1:
                bridge._detached(source_session=bridge.session)
                bridge.session, bridge.script, bridge.master_socket = object(), Mock(), 'master'
                bridge.socket_tokens['master'] = 4
                self.assertTrue(bridge.enter_festival(stopped))
                raise NativeSendNotSent('old socket was replaced')

        with patch.object(bridge, '_send_packet', side_effect=send) as native:
            with self.assertRaises(NativeSendNotSent):
                bridge.enter_festival(stopped)
            self.assertFalse(bridge.enter_festival(stopped))
            self.assertEqual(native.call_count, 2)

    def test_replaced_master_can_request_a_new_festival_endpoint(self):
        bridge, wire = self.bridge()
        stopped = threading.Event()
        self.assertTrue(bridge.enter_festival(stopped))
        bridge.socket_closed('master')
        bridge.socket_tokens['new-master'] = 4
        bridge.observe('new-master', 'in', {'functionName': 'callbackGetClientRpgUserInfo',
                       'parameters': [{'rpgBean': {'uid': 99}}]}, 2000)

        self.assertTrue(bridge.enter_festival(stopped))
        self.assertEqual(wire.call_args.args[0], 'new-master')
        bridge.observe('master', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
                       'parameters': [1, {'type': 'festival', 'port': 3456}]}, 2000)
        bridge.observe('festival', 'out', {'functionName': 'heartBeat', 'parameters': []}, 3456)
        self.assertFalse(bridge.probe_festival(stopped))

    def test_login_change_rejects_previous_festival_socket_until_its_incarnation_changes(self):
        bridge, wire = self.bridge()
        stopped = threading.Event()
        endpoint = {'functionName': 'callbackGetGameChannelServerInfo',
                    'parameters': [1, {'type': 'festival', 'port': 3456}]}
        user = {'functionName': 'callbackGetForeverLandUserBean', 'parameters': [{'level': 50}]}
        heartbeat = {'functionName': 'heartBeat', 'parameters': []}

        self.assertTrue(bridge.enter_festival(stopped))
        bridge.observe('master', 'in', endpoint, 2000)
        bridge.observe('festival', 'out', heartbeat, 3456)
        self.assertTrue(self.probe_after_settle(bridge, stopped))
        bridge.observe('festival', 'in', user, 3456)
        self.assertEqual(bridge.festival_socket, 'festival')

        bridge.observe('master', 'in', {'functionName': 'callBackLoginSuccess', 'parameters': [{'userId': 99}]}, 2000)
        self.assertIsNone(bridge.festival_socket)
        self.assertTrue(bridge.enter_festival(stopped))
        bridge.observe('master', 'in', endpoint, 2000)
        bridge.observe('festival', 'in', user, 3456)
        self.assertFalse(self.probe_after_settle(bridge, stopped))
        self.assertIsNone(bridge.festival_socket)

        bridge.socket_closed('festival')
        bridge.socket_tokens['festival'] = 4
        bridge.observe('festival', 'out', heartbeat, 3456)
        bridge.observe('festival', 'in', user, 3456)
        self.assertIsNone(bridge.festival_socket)
        self.assertTrue(self.probe_after_settle(bridge, stopped))
        bridge.observe('festival', 'in', user, 3456)
        self.assertEqual(bridge.festival_socket, 'festival')
        self.assertEqual(wire.call_args.args[2], 4)

    def test_integer_point_ids_round_trip_and_invalid_point_arrays_are_rejected(self):
        message = FrameStream().feed(encode_rpc('getForeverLandPickBeans', [[1, 10001]]))[0]
        self.assertEqual(list(message['parameters'][0]), [1, 10001])
        for values in ([], ['1'], [True], [1, 1], list(range(1, 10))):
            with self.subTest(values=values), self.assertRaises(ValueError):
                encode_rpc('getForeverLandPickBeans', [values])
