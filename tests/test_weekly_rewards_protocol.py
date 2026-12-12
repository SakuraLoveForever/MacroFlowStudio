"""Weekly reward requests and account-channel dispatch without a game process."""
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc


class WeeklyRewardsProtocolTests(unittest.TestCase):
    def test_weekly_query_has_no_arguments(self):
        message = FrameStream().feed(encode_rpc('getWeeklyActiveTask', []))[0]
        self.assertEqual(message['functionName'], 'getWeeklyActiveTask')
        self.assertEqual(list(message['parameters']), [])

    def test_weekly_replies_reach_reward_receiver_on_account_channel(self):
        for name in ('callbackGetWeeklyActiveTaskNew', 'callbackGetWeeklyActiveTask'):
            with self.subTest(name=name):
                receiver = Mock()
                bridge = AdventureBridge(receiver)
                message = {'functionName': name, 'parameters': [{}, []]}
                bridge.observe('account', 'in', message, 2002)
                self.assertEqual(bridge.master_socket, 'account')
                receiver.receive.assert_called_once_with(message)
