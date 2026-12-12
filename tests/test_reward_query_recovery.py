"""A lost read-only reply must not disable automatic reward claims."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.lobby_rewards import LobbyRewards, RewardQueryError
from macroflow.services.rewards import REWARD_OPTIONS, RewardService


class RewardQueryRecoveryTests(unittest.TestCase):
    def rewards(self):
        rewards = LobbyRewards()
        rewards.bridge = SimpleNamespace(session=object(), master_socket='master', send=Mock())
        return rewards

    def test_read_only_query_timeouts_do_not_create_unknown_claims(self):
        for name in ('getRpgAdventureEvent', 'getClientRpgUserInfo', 'getWeeklyActiveTask'):
            with self.subTest(name=name):
                rewards = self.rewards()
                with self.assertRaises(TimeoutError):
                    rewards._send(name, [], lambda sent: False, 0, 'reward query')
                self.assertFalse(rewards.unknown)
                rewards.bridge.send.assert_called_once()

    def test_read_only_send_failure_is_classified_for_retry(self):
        rewards = self.rewards()
        rewards.bridge.send.side_effect = OSError('connection interrupted')
        with self.assertRaises(RewardQueryError) as caught:
            rewards._send('getClientRpgUserInfo', [], lambda sent: False, 0, 'task query')
        self.assertIsInstance(caught.exception.__cause__, OSError)
        self.assertFalse(rewards.unknown)

    def test_initialization_timeout_preserves_loop_and_retries_successfully(self):
        selection = {key: key == 'adventure_log' for key in REWARD_OPTIONS}
        service = RewardService(autostart=False, auto_claim=True, selection=selection)
        self.addCleanup(service.close)
        service.rewards = self.rewards()
        with patch('macroflow.execution.lobby_rewards.DEFAULT_TIMEOUT', 0):
            service._initialize_rewards()
        service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertTrue(service.auto_claim)
        self.assertFalse(service.rewards.unknown)

        def reply(*_args):
            service.rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
                {'bean': {'eventList': [], 'eventCount': 0}}]})

        service.rewards.bridge.send.side_effect = reply
        service.refresh_retry_at = 0
        service._initialize_rewards()
        service._claim_after_login()
        self.assertTrue(service.rewards.ready)
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertEqual(service.cycles, 1)
        self.assertEqual([call.args[1] for call in service.rewards.bridge.send.call_args_list],
                         ['getRpgAdventureEvent'] * 3)  # Failed initialization, retry, then a fresh claim-round query.

    def test_task_list_timeout_keeps_other_categories_and_backs_off_without_disabling(self):
        selection = {key: key in ('activity', 'ether') for key in REWARD_OPTIONS}
        service = RewardService(autostart=False, auto_claim=True, selection=selection)
        self.addCleanup(service.close)
        service.rewards = self.rewards()
        service.rewards.ready = True
        service.rewards.claim_ether_rewards = Mock(return_value={'done': False})
        with patch('macroflow.services.rewards.DEFAULT_TIMEOUT', 0):
            service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertFalse(service.rewards.unknown)
        self.assertGreater(service.claim_retry_at, 0)
        service.rewards.claim_ether_rewards.assert_called_once()

        def reply(*_args):
            service.rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                'rpgTaskProgressMap': {}, 'completedTaskSet': []}]})

        service.rewards.bridge.send.side_effect = reply
        service.claim_retry_at = 0
        service.rewards.ether_clean = True
        service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertTrue(service.rewards.task_clean)
        self.assertEqual(service.cycles, 1)

    def test_business_failure_still_stops_when_a_task_query_also_times_out(self):
        selection = {key: key in ('activity', 'month_card') for key in REWARD_OPTIONS}
        service = RewardService(autostart=False, auto_claim=True, selection=selection)
        self.addCleanup(service.close)
        service.rewards = self.rewards()
        service.rewards.ready = True

        def refused(**_kwargs):
            service.rewards.month_state = 'failed'
            return {'done': True, 'reason': 'server refused'}

        service.rewards.claim_month_card = refused
        with patch('macroflow.services.rewards.DEFAULT_TIMEOUT', 0):
            service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')
