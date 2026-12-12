"""冒险频道试探：纯 mock 协议，不连接游戏进程。"""
import threading
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream
from macroflow.execution.background_game_actions import PROBE_ANSWER_SECONDS
from tests.helpers.adventure_transport import mock_packet_send


def rpc_name(packet):
    return FrameStream().feed(bytes(packet))[0]['functionName']


class BridgeProbeTests(unittest.TestCase):
    def setUp(self):
        self.receiver = Mock()
        self.bridge = AdventureBridge(self.receiver)
        self.bridge.script = Mock()
        self.wire = mock_packet_send(self.bridge)

    def heartbeat(self, *sockets):
        for socket in sockets:
            self.bridge.observe(socket, 'out', {'functionName': 'heartBeat', 'parameters': []}, 2000)

    def account(self, socket='master'):
        self.bridge.observe(socket, 'in',
                            {'functionName': 'onPushMessageByBugleType', 'parameters': []}, 2000)

    def sent(self):
        return [call.args[0] for call in self.wire.call_args_list]

    def test_chat_socket_absence_still_allows_probe(self):
        self.account()
        self.heartbeat('0x9d4', '0xa20')
        self.assertEqual(self.bridge.chat_sockets, set())
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(len(self.sent()), 1)
        self.assertIn(self.sent()[0], {'0x9d4', '0xa20'})

    def test_multiple_candidates_are_probed_one_by_one_until_one_answers(self):
        self.account()
        self.heartbeat('0x9d4', '0xa20', '0xb30')
        tried = []
        while self.bridge.probe_rpg(threading.Event()):
            tried.append(self.sent()[-1])
            if len(tried) == 2:
                # 第二个候选回房间列表，observe 随即认定角色。
                self.bridge.observe(tried[-1], 'in',
                                    {'functionName': 'callbackGetRpgRoomList', 'parameters': [[]]}, 2401)
        self.assertEqual(len(tried), 2)
        self.assertEqual(len(set(tried)), 2)
        self.assertNotEqual(tried[-1], 'master')
        self.assertEqual(self.bridge.rpg_socket, tried[-1])
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(len(self.sent()), 2)

    def test_failed_probe_is_never_resent(self):
        self.account()
        self.heartbeat('0x9d4')
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        for _ in range(5):
            self.assertFalse(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(len(self.sent()), 1)
        self.assertIsNone(self.bridge.rpg_socket)

    def test_probe_works_without_account_socket(self):
        self.heartbeat('0x9d4')
        self.assertIsNone(self.bridge.master_socket)
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(self.sent(), ['0x9d4'])

    def test_channel_info_rpg_port_establishes_role_without_room_list(self):
        self.account()
        self.heartbeat('0x9d4', '0xa20')
        self.bridge.observe('0x9d4', 'in', {'functionName': 'callbackGetGameChannelServerInfo',
                                           'parameters': [1, {'type': 'rpg', 'port': 2401}]}, 2000)
        self.bridge.observe('0xa20', 'out',
                            {'functionName': 'heartBeat', 'parameters': []}, 2401)
        self.assertEqual(self.bridge.rpg_socket, '0xa20')
        self.assertFalse(self.bridge.probe_rpg(threading.Event()))

    def test_status_names_reason_without_packet_contents(self):
        self.account()
        self.heartbeat('0x9d4')
        self.bridge.probe_rpg(threading.Event())
        status = self.bridge.probe_status
        self.assertIn('0x9d4', status)
        self.assertIn('未确认', '未确认冒险频道：' + status)
        self.assertNotIn('claimMonthlyCardPack', status)
        empty = AdventureBridge(self.receiver)
        empty.script = Mock()
        self.assertIn('未识别账号连接', empty.probe_status)
        self.assertIn('0 个', empty.probe_status)

    def test_stop_and_duplicate_probe_conventions_hold(self):
        self.account()
        self.heartbeat('0x9d4', '0xa20')
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            self.bridge.probe_rpg(stopped)
        self.assertEqual(self.sent(), [])
        self.assertTrue(self.bridge.probe_rpg(threading.Event()))
        self.assertEqual(PROBE_ANSWER_SECONDS, 1.5)


if __name__ == '__main__':
    unittest.main()
