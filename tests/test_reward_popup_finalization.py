"""Reward batch cleanup runs before releasing the service's busy state."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.lobby_rewards import LobbyRewards
from macroflow.services.rewards import RewardService, claim_all, finalize_rewards
from tests.test_rewards import DAILY_KEYS


class RewardPopupFinalizationTests(unittest.TestCase):
    def rewards(self):
        rewards = LobbyRewards()
        rewards.bridge = SimpleNamespace(pid=4321)
        rewards.claim_month_card = Mock(return_value={'done': False})
        rewards.claim_all_free_events = Mock(return_value=[])
        rewards.claim_task_rewards = Mock(return_value={'done': False})
        rewards.claim_ether_rewards = Mock(return_value={'done': False})
        for key in DAILY_KEYS:
            setattr(rewards, f'claim_{key}', Mock(return_value={'done': False}))
        return rewards

    def test_successful_reward_callback_closes_popup_after_all_claims(self):
        rewards = self.rewards()
        def month(**kwargs):
            rewards.receive({'functionName': 'callbackClaimMonthlyCardPack', 'parameters': [1, [{'id': 2}]]})
            return {'done': True}
        rewards.claim_month_card.side_effect = month
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', return_value=1) as close:
            self.assertEqual(claim_all(rewards), ['月卡福利'])
        close.assert_called_once()
        self.assertEqual(close.call_args.args[:2], (4321, rewards.stopped))
        self.assertTrue(rewards.claim_task_rewards.called)

    def test_partial_claim_failure_still_closes_received_reward_popup(self):
        rewards = self.rewards()
        def task(**kwargs):
            rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})
            raise TimeoutError('later task timed out')
        rewards.claim_task_rewards.side_effect = task
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', return_value=1) as close:
            claim_all(rewards)
        close.assert_called_once()

    def test_failed_popup_cleanup_stops_the_reward_loop(self):
        rewards = self.rewards()
        rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', side_effect=RuntimeError('无法确认弹窗已关闭')):
            claim_all(rewards)
        self.assertTrue(rewards.unknown)
        self.assertIn('弹窗', rewards.reason)

    def test_popup_cleanup_failure_preserves_the_earlier_uncertain_claim(self):
        rewards = self.rewards()
        rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})
        rewards.unknown = True
        rewards.reason = '邮件一键领取：等待服务器回执超时，领取结果未知'
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups',
                   side_effect=RuntimeError('关闭未确认')):
            finalize_rewards(rewards)
        self.assertIn('邮件一键领取', rewards.reason)
        self.assertTrue(any('弹窗' in note for note in rewards.messages))

    def test_no_reward_callback_never_captures_or_sends_input(self):
        rewards = self.rewards()
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups') as close:
            claim_all(rewards)
        close.assert_not_called()

    def test_late_success_is_cleaned_even_after_timeout_stops_claiming(self):
        service = RewardService(autostart=False)
        service.rewards = self.rewards()
        service.rewards.unknown = True
        service.rewards.reason = '等待服务器确认超时'
        service.stop_loop('failed', service.rewards.reason)
        service.rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})

        def cleanup(*args, **kwargs):
            self.assertTrue(service.busy())
            return 1

        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', side_effect=cleanup) as close:
            service._claim_after_login()
            service._claim_after_login()
        close.assert_called_once()
        self.assertFalse(service.busy())
        self.assertFalse(service.looping())
        self.assertTrue(service.rewards.unknown)
        service.rewards.claim_month_card.assert_not_called()
        service.rewards.claim_all_free_events.assert_not_called()
        service.rewards.claim_task_rewards.assert_not_called()

    def test_callback_during_cleanup_is_not_lost(self):
        service = RewardService(autostart=False, auto_claim=False)
        service.rewards = self.rewards()
        receipt = {'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]}
        service.rewards.receive(receipt)
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', return_value=1) as close:
            close.side_effect = lambda *args, **kwargs: service.rewards.receive(receipt)
            service._claim_after_login()
            self.assertTrue(service.rewards.reward_popup_pending)
            close.side_effect = None
            service._claim_after_login()
            self.assertEqual(close.call_count, 2)
        self.assertFalse(service.rewards.reward_popup_pending)

    def test_cleanup_failure_does_not_repeat_input_on_every_listener_tick(self):
        service = RewardService(autostart=False)
        service.rewards = self.rewards()
        service.rewards.receive({'functionName': 'callbackCompleteRpgTask', 'parameters': [1, 99, []]})
        with patch('macroflow.execution.reward_popup_cleanup.close_reward_popups', side_effect=RuntimeError('无法确认')) as close:
            service._claim_after_login()
            service._claim_after_login()
        close.assert_called_once()
        self.assertFalse(service.busy())
        self.assertFalse(service.looping())
        self.assertIn('无法确认', service.stop_detail)
