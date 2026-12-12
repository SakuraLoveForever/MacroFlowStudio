"""Reward loop persistence and diagnostics without a UI or live game connection."""
import unittest

from macroflow.services import rewards as module
from tests.test_rewards import make_service


def ether_only():
    return {key: key == 'ether' for key in module.REWARD_OPTIONS}


class RewardLoopPreferenceTests(unittest.TestCase):
    def test_empty_selection_does_not_resume_a_loop_that_locks_the_checkboxes(self):
        service = module.RewardService(autostart=False, auto_claim=True,
            selection={key: False for key in module.REWARD_OPTIONS})
        self.assertFalse(service.looping())
        self.assertFalse(service.auto_claim)

    def test_start_and_explicit_stop_persist_and_restore_exact_enabled_state(self):
        saved = {'enabled': False}
        changes = []
        def save(enabled):
            saved['enabled'] = enabled
            changes.append(enabled)
        service = module.RewardService(autostart=False, auto_claim=saved['enabled'],
                                       selection=ether_only(), on_loop_changed=save)
        self.assertFalse(service.looping())
        self.assertEqual(changes, [])
        service.start_loop()
        self.assertEqual(changes, [True])
        self.assertTrue(service.auto_claim)
        service.close()
        self.assertTrue(saved['enabled'])
        restored = module.RewardService(autostart=False, auto_claim=saved['enabled'],
                                        selection=ether_only(), on_loop_changed=save)
        self.assertTrue(restored.looping())
        self.assertEqual(restored.selection, ether_only())
        restored.stop_loop()
        self.assertFalse(saved['enabled'])
        self.assertFalse(restored.auto_claim)
        disabled = module.RewardService(autostart=False, auto_claim=saved['enabled'],
                                        selection=ether_only(), on_loop_changed=save)
        self.assertFalse(disabled.looping())
        self.assertEqual(changes, [True, False])

    def test_failure_stop_is_persisted_and_does_not_restart_after_reopen(self):
        changes = []
        service = module.RewardService(autostart=False, auto_claim=True,
                                       on_loop_changed=changes.append)
        service.stop_loop('failed', '以钛：确认超时，结果未知')
        service.stop_loop('failed', '以钛：确认超时，结果未知')
        self.assertEqual(changes, [False])
        restored = module.RewardService(autostart=False, auto_claim=changes[-1])
        self.assertFalse(restored.looping())

    def test_busy_workflow_defers_once_and_idle_resumes_without_new_start(self):
        service = make_service(session=object())
        service.selection = ether_only()
        messages = []
        service.on_message = messages.append
        occupied = [True]
        service.busy_provider = lambda: occupied[0]
        service._initialize_rewards()
        service._claim_after_login()
        service._claim_after_login()
        service.rewards.claim_ether_rewards.assert_not_called()
        self.assertTrue(service.looping())
        self.assertEqual(sum('等待' in message for message in messages), 1)
        occupied[0] = False
        service._claim_after_login()
        service.rewards.claim_ether_rewards.assert_called_once()
        self.assertEqual(sum(message.startswith('脚本、工作流或录制已结束') for message in messages), 1)

    def test_ether_status_is_forwarded_without_snapshot_and_repetition_is_bounded(self):
        service = make_service(session=object())
        service.selection = ether_only()
        messages = []
        service.on_message = messages.append
        service.rewards.ether_note = '已领取 0 个以钛果实；没有已成熟果实'
        service._claim_after_login()
        self.assertIn('以钛领取：已领取 0 个以钛果实；没有已成熟果实', messages)
        service._claim_after_login()
        self.assertEqual(messages.count('以钛领取：已领取 0 个以钛果实；没有已成熟果实'), 1)

    def test_exact_ether_error_is_forwarded_and_persists_disabled_loop(self):
        service = make_service(session=object())
        service.selection = ether_only()
        changes, messages = [], []
        service.on_loop_changed = changes.append
        service.on_message = messages.append
        service.rewards.claim_ether_rewards.side_effect = TimeoutError('以钛服务器确认超时；未重发')
        service._claim_after_login()
        self.assertIn('以钛领取：以钛服务器确认超时；未重发', messages)
        self.assertFalse(service.looping())
        self.assertEqual(changes, [False])

    def test_persistence_failure_is_reported_without_disrupting_explicit_stop(self):
        messages = []
        def failing_save(enabled):
            raise OSError('disk full')
        service = module.RewardService(autostart=False, auto_claim=True,
                                       on_message=messages.append, on_loop_changed=failing_save)
        service.stop_loop()
        self.assertFalse(service.looping())
        self.assertTrue(any('disk full' in text for text in messages))

    def test_host_pause_does_not_overwrite_explicit_stop_preference(self):
        service = make_service(session=object())
        changes = []
        service.on_loop_changed = changes.append
        service.busy_provider = lambda: True
        service._claim_after_login()
        self.assertEqual(changes, [])
        service.stop_loop()
        service.busy_provider = lambda: False
        service._claim_after_login()
        self.assertEqual(changes, [False])
        service.rewards.claim_ether_rewards.assert_not_called()


if __name__ == '__main__':
    unittest.main()
