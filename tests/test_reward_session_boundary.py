"""A new login cannot acknowledge a request sent by the previous session."""
import threading
import unittest

from macroflow.execution.lobby_rewards import RewardQueryError
from tests.test_lobby_rewards import FakeBridge, ready_rewards


class RewardSessionBoundaryTests(unittest.TestCase):
    def test_connection_loss_wakes_a_waiting_claim_without_waiting_for_timeout(self):
        rewards, bridge = ready_rewards()
        sent, finished = threading.Event(), threading.Event()
        failures = []
        bridge.send = lambda *_args: sent.set()

        def claim():
            try:
                rewards.claim_month_card(timeout=30)
            except Exception as exc:
                failures.append(exc)
            finally:
                finished.set()

        worker = threading.Thread(target=claim, daemon=True)
        worker.start()
        try:
            self.assertTrue(sent.wait(1))
            rewards.invalidate('大厅连接已断开')
            self.assertTrue(finished.wait(1), 'claim kept waiting after confirmed invalidation')
            self.assertEqual(len(failures), 1)
            self.assertIsInstance(failures[0], RuntimeError)
            self.assertIn('连接已变化', str(failures[0]))
            self.assertTrue(rewards.unknown)
        finally:
            rewards.close()
            worker.join(1)
        self.assertFalse(worker.is_alive())

    def test_relogin_response_cannot_confirm_an_old_month_card_claim(self):
        rewards, bridge = ready_rewards()

        def send(*_args):
            rewards.invalidate('大厅连接已断开')
            rewards.bridge = FakeBridge(rewards)
            rewards.receive(FakeBridge._echo('getRpgAdventureEvent', []))
            rewards.receive(FakeBridge._echo('claimMonthlyCardPack', []))

        bridge.send = send
        with self.assertRaisesRegex(RuntimeError, '连接已变化'):
            rewards.claim_month_card(timeout=0)
        self.assertTrue(rewards.unknown)
        self.assertNotEqual(rewards.month_state, 'done')
        self.assertEqual(rewards.bridge.sent, [])

    def test_relogin_response_does_not_complete_an_old_read_only_query(self):
        rewards, bridge = ready_rewards()

        def send(*_args):
            rewards.invalidate('大厅连接已断开')
            rewards.bridge = FakeBridge(rewards)
            rewards.receive(FakeBridge._echo('getRpgAdventureEvent', []))

        bridge.send = send
        with self.assertRaisesRegex(RewardQueryError, '连接已变化'):
            rewards.refresh()
        self.assertFalse(rewards.unknown)
        # A fresh, explicit query may now use the replacement connection.
        rewards.refresh()
        self.assertEqual(len(rewards.bridge.sent), 1)
