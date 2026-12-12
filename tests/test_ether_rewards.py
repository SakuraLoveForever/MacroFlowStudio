import threading
import unittest

from macroflow.execution.adventure_protocol import FrameStream, encode_rpc
from macroflow.execution.lobby_rewards import LobbyRewards, RewardRefused


class EtherBridge:
    def __init__(self, receiver, fruits):
        self.receiver, self.fruits = receiver, list(fruits)
        self.session, self.master_socket = object(), 'master'
        self.pid = 4321
        self.sent = []
        self.ack = lambda index: [index]
        self.now = 14400000
        self.after_claim = None

    def send(self, role, name, params, stopped):
        self.sent.append((name, list(params)))
        if name == 'syncServerTime':
            self.reply('callBackSyncServerTime', [self.now, 0])
        elif name == 'onUserEtherBeanInfo':
            self.reply('callbackUserEtherBeanInfo', [{'fruitList': list(self.fruits)}])
        elif name == 'onGiveTitaniumGift':
            values = self.ack(params[0])
            if values is not None:
                self.reply('callbackGiveTitaniumGift', values)
            if values == params:
                self.fruits.pop(params[0])
                if self.after_claim:
                    self.after_claim()

    def reply(self, name, values):
        self.receiver.receive({'functionName': name, 'parameters': values})


def fruit(ripe=0, amount=5, pos=12):
    return {'timeFruitRipe': ripe, 'amount': amount, 'pos': pos}


def attached(fruits):
    rewards = LobbyRewards()
    bridge = EtherBridge(rewards, fruits)
    rewards.bridge = bridge
    rewards.ready = True
    return rewards, bridge


class EtherRewardsTests(unittest.TestCase):
    def test_live_decimal_string_amounts_claim_four_mature_fruits(self):
        rows = [fruit(ripe, amount) for ripe, amount in (
            (1792771200.0, '280.2741569'), (1792843200.0, '421.7491871'),
            (1792886400.0, '302.4153909'), (1793404800.0, '465.5099155'),
            (1793419200.0, '425.9439214'))]
        rewards, bridge = attached(rows)
        bridge.now = 1793427275409.0
        result = rewards.claim_ether_rewards(timeout=.1)
        self.assertEqual(result['claimed'], 4)
        self.assertEqual(bridge.fruits, rows[-1:])
        self.assertEqual([params for name, params in bridge.sent
                          if name == 'onGiveTitaniumGift'], [[0]] * 4)

    def test_invalid_decimal_amounts_and_string_timestamps_never_mutate(self):
        rows = [fruit(amount=value) for value in
                ('', 'garbage', '-1', 'NaN', 'Infinity', '1e9999', '9007199254740992')]
        rows.append(fruit(ripe='0', amount='5.0'))
        for row in rows:
            with self.subTest(row=row):
                rewards, bridge = attached([row])
                with self.assertRaises(RewardRefused):
                    rewards.claim_ether_rewards(timeout=.1)
                self.assertFalse(any(name == 'onGiveTitaniumGift' for name, _ in bridge.sent))

    def test_wire_query_uses_null_and_claim_uses_nonnegative_index(self):
        query = FrameStream().feed(encode_rpc('onUserEtherBeanInfo', []))[0]
        self.assertIsNone(query['parameters'])
        claim = FrameStream().feed(encode_rpc('onGiveTitaniumGift', [0]))[0]
        self.assertEqual(list(claim['parameters']), [0])
        for params in ([-1], [True], ['0'], [], [0, 1]):
            with self.subTest(params=params), self.assertRaises(ValueError):
                encode_rpc('onGiveTitaniumGift', params)

    def test_claims_boundary_mature_zero_index_and_requeries_shifted_list(self):
        rewards, bridge = attached([fruit(), fruit(1), fruit(amount=7, pos=1)])
        result = rewards.claim_ether_rewards(timeout=.1)
        self.assertEqual(result['claimed'], 2)
        self.assertTrue(result['done'])
        self.assertEqual(bridge.sent, [('syncServerTime', []), ('onUserEtherBeanInfo', []),
                                      ('onGiveTitaniumGift', [0]), ('onUserEtherBeanInfo', []),
                                      ('onGiveTitaniumGift', [1]), ('onUserEtherBeanInfo', [])])
        self.assertTrue(rewards.snapshot()['ether_clean'])

    def test_server_time_controls_maturity_instead_of_local_wall_clock(self):
        rewards, bridge = attached([fruit(1)])
        result = rewards.claim_ether_rewards(timeout=.1)
        self.assertFalse(result['done'])
        self.assertFalse(any(name == 'onGiveTitaniumGift' for name, _ in bridge.sent))

    def test_malformed_fruit_lists_never_mutate(self):
        for data in ([fruit(amount=True)], [fruit(ripe=float('nan'))],
                     [fruit(amount=-1)], [{'timeFruitRipe': 0}], 'serialized', None):
            with self.subTest(data=data):
                rewards, bridge = attached([])
                bridge.fruits = data
                original = bridge.send
                def send(role, name, params, stopped):
                    if name == 'onUserEtherBeanInfo':
                        bridge.sent.append((name, list(params)))
                        bridge.reply('callbackUserEtherBeanInfo', [{'fruitList': data}])
                    else:
                        original(role, name, params, stopped)
                bridge.send = send
                with self.assertRaises(RewardRefused):
                    rewards.claim_ether_rewards(timeout=.1)
                self.assertFalse(any(name == 'onGiveTitaniumGift' for name, _ in bridge.sent))

    def test_bad_or_absent_claim_confirmation_stops_without_replay(self):
        for response in (None, [], [True], [-1], [1], [0, 0], ['0']):
            with self.subTest(response=response):
                rewards, bridge = attached([fruit()])
                bridge.ack = lambda index: response
                with self.assertRaises((TimeoutError, RewardRefused)):
                    rewards.claim_ether_rewards(timeout=.01)
                self.assertTrue(rewards.unknown)
                rewards.unknown = False  # Service reset must not replay an uncertain mutation.
                with self.assertRaises(RuntimeError):
                    rewards.claim_ether_rewards(timeout=.01)
                self.assertEqual(sum(name == 'onGiveTitaniumGift' for name, _ in bridge.sent), 1)

    def test_cross_thread_synchronous_callbacks_do_not_deadlock(self):
        rewards, bridge = attached([fruit()])
        original = bridge.send
        workers = []
        def send(*args):
            worker = threading.Thread(target=original, args=args, daemon=True)
            workers.append(worker)
            worker.start()
            worker.join(.3)
            if worker.is_alive():
                raise TimeoutError('receiver blocked by sender lock')
        bridge.send = send
        self.assertEqual(rewards.claim_ether_rewards(timeout=.1)['claimed'], 1)
        for worker in workers:
            worker.join(1)

    def test_stopped_claim_never_sends_and_invalidation_clears_state(self):
        rewards, bridge = attached([fruit()])
        bridge.reply('callbackUserEtherBeanInfo', [{'fruitList': [fruit()]}])
        rewards.invalidate('disconnected')
        self.assertFalse(rewards.snapshot()['ether_ready'])
        rewards.close()
        with self.assertRaises(InterruptedError):
            rewards.claim_ether_rewards(timeout=.01)
        self.assertEqual(bridge.sent, [])

    def test_disconnect_during_claim_does_not_wait_or_replay(self):
        rewards, bridge = attached([fruit()])
        original = bridge.send
        def send(role, name, params, stopped):
            if name == 'onGiveTitaniumGift':
                bridge.sent.append((name, list(params)))
                rewards.invalidate('disconnected')
            else:
                original(role, name, params, stopped)
        bridge.send = send
        with self.assertRaises(RuntimeError):
            rewards.claim_ether_rewards(timeout=.1)
        self.assertTrue(rewards.unknown)

    def test_malformed_time_never_sends_a_claim(self):
        for stamp in (True, 0, -1, float('inf'), '14400000'):
            with self.subTest(stamp=stamp):
                rewards, bridge = attached([fruit()])
                bridge.now = stamp
                with self.assertRaises(RewardRefused):
                    rewards.claim_ether_rewards(timeout=.1)
                self.assertEqual(bridge.sent, [('syncServerTime', [])])

    def test_send_failure_blocks_uncertain_claim_even_after_service_reset(self):
        rewards, bridge = attached([fruit()])
        original = bridge.send
        def send(role, name, params, stopped):
            if name == 'onGiveTitaniumGift':
                bridge.sent.append((name, list(params)))
                raise OSError('partial send')
            original(role, name, params, stopped)
        bridge.send = send
        with self.assertRaises(OSError):
            rewards.claim_ether_rewards(timeout=.1)
        rewards.unknown = False
        with self.assertRaises(RuntimeError):
            rewards.claim_ether_rewards(timeout=.1)
        self.assertEqual(sum(name == 'onGiveTitaniumGift' for name, _ in bridge.sent), 1)

    def test_real_bridge_cleanup_cannot_erase_uncertain_game_process(self):
        rewards, bridge = attached([fruit()])
        original = bridge.send
        def send(role, name, params, stopped):
            if name == 'onGiveTitaniumGift':
                bridge.sent.append((name, list(params)))
                bridge.session = bridge.pid = None
                rewards.invalidate('连接已关闭')
                raise OSError('partial send')
            original(role, name, params, stopped)
        bridge.send = send
        with self.assertRaises(OSError):
            rewards.claim_ether_rewards(timeout=.1)
        replacement = EtherBridge(rewards, [fruit()])
        rewards.bridge = replacement
        rewards.unknown = False
        with self.assertRaisesRegex(RuntimeError, '重启游戏大厅'):
            rewards.claim_ether_rewards(timeout=.1)
        self.assertEqual(replacement.sent, [])
        replacement.pid = 4322
        self.assertEqual(rewards.claim_ether_rewards(timeout=.1)['claimed'], 1)

    def test_fruit_push_after_query_prevents_using_stale_index(self):
        rewards, bridge = attached([fruit()])
        original = bridge.send
        def send(role, name, params, stopped):
            original(role, name, params, stopped)
            if name == 'onUserEtherBeanInfo':
                bridge.reply('callbackTitaniumStatePush', [1, fruit(9)])
        bridge.send = send
        with self.assertRaises(RewardRefused):
            rewards.claim_ether_rewards(timeout=.1)
        self.assertFalse(any(name == 'onGiveTitaniumGift' for name, _ in bridge.sent))

    def test_currency_and_calculation_pushes_do_not_discard_fruit_indexes(self):
        for name, values in (
                ('callbackTitaniumStatePush', [2, '12.5']),
                ('callbackTitaniumStatePush', [3, '30.5']),
                ('callbackSyncEtherCalcStatus', [True])):
            with self.subTest(name=name, values=values):
                rewards, bridge = attached([fruit()])
                original = bridge.send

                def send(role, request, params, stopped):
                    original(role, request, params, stopped)
                    if request == 'onUserEtherBeanInfo':
                        bridge.reply(name, values)

                bridge.send = send
                self.assertEqual(rewards.claim_ether_rewards(timeout=.1)['claimed'], 1)
                self.assertEqual(bridge.fruits, [])

    def test_unchanged_refreshed_list_does_not_repeat_a_claim(self):
        rewards, bridge = attached([fruit()])
        bridge.after_claim = lambda: bridge.fruits.append(fruit())
        with self.assertRaises(RewardRefused):
            rewards.claim_ether_rewards(timeout=.1)
        self.assertEqual(sum(name == 'onGiveTitaniumGift' for name, _ in bridge.sent), 1)

    def test_new_growing_fruit_does_not_hide_confirmed_mature_fruit_removal(self):
        rewards, bridge = attached([fruit(), fruit(amount=7)])
        bridge.after_claim = lambda: bridge.fruits.append(fruit(ripe=14400))
        self.assertEqual(rewards.claim_ether_rewards(timeout=.1)['claimed'], 2)
        self.assertEqual(len(bridge.fruits), 2)
        self.assertTrue(rewards.ether_clean)

    def test_stop_during_wait_marks_mutation_uncertain(self):
        rewards, bridge = attached([fruit()])
        bridge.ack = lambda index: None
        timer = threading.Timer(.02, rewards.close)
        timer.start()
        try:
            with self.assertRaises(InterruptedError):
                rewards.claim_ether_rewards(timeout=1)
        finally:
            timer.join(1)
        self.assertTrue(rewards.unknown)
        self.assertEqual(sum(name == 'onGiveTitaniumGift' for name, _ in bridge.sent), 1)

