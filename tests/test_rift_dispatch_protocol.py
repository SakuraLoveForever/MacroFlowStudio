"""Exact expedition wire shapes and callback routing, without a real transport."""
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc


class ExpeditionWireTests(unittest.TestCase):
    def test_query_and_mutation_shapes(self):
        for name, params in (('getExpeditionTaskBeans', []),
                             ('getUpgradeInfo', ['gunSpiritExpedition']),
                             ('queryExpeditionConditions', [[167, 166]]),
                             ('expediteTask', [167, 24, ['1234567890123']]),
                             ('acquireExpeditionReward', [167])):
            data = FrameStream().feed(encode_rpc(name, params))[0]
            self.assertEqual(data['functionName'], name)
            self.assertEqual(data['parameters'], params if params else None)

    def test_unsafe_counts_members_and_systems_are_rejected(self):
        for name, params in (('expediteTask', [167, 101, ['123']]),
                             ('expediteTask', [167, 1, [5001]]),
                             ('expediteTask', [167, 1, ['123', '123']]),
                             ('queryExpeditionConditions', [[1] * 9]),
                             ('getUpgradeInfo', ['otherSystem'])):
            with self.assertRaises(ValueError):
                encode_rpc(name, params)

    def test_only_master_callbacks_reach_dispatch_receiver(self):
        receiver = Mock()
        bridge = AdventureBridge(receiver)
        bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
        message = {'functionName': 'callbackGetExpeditionTaskBeans', 'parameters': [{}]}
        bridge.observe('rpg', 'in', message, 2001)
        receiver.receive.assert_not_called()
        bridge.observe('master', 'in', message, 2000)
        receiver.receive.assert_called_once_with(message)
