"""Late application startup must not let stale warehouse data stop other rewards."""
import unittest
from unittest.mock import Mock

from tests import test_unified_rewards as unified


class RewardStartupTests(unittest.TestCase):
    def service(self, *, ready=True):
        service = unified.UnifiedBatchTests().service(ready=ready)
        service.warehouse.inventory.revision = 1
        service.warehouse.drain_messages.return_value = []
        service.rewards.month_state = 'empty'
        service.start_listening = Mock()
        return service

    def test_stale_warehouse_failure_is_reported_after_other_rewards_are_checked(self):
        service = self.service()
        service.warehouse.claim.side_effect = RuntimeError('本地快照可能已过期')
        service._claim_after_login()
        service.rewards.claim_all_free_events.assert_called_once()
        service.rewards.claim_task_rewards.assert_called_once()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')
        self.assertIn('本地快照可能已过期', service.stop_detail)
        self.assertEqual(service.cycles, 1)

    def test_warehouse_failure_before_remote_initialization_does_not_prevent_later_claims(self):
        service = self.service(ready=False)
        service.rewards.task_clean = False
        service.rewards.snapshot.return_value['task_clean'] = False
        service.warehouse.claim.side_effect = RuntimeError('本地快照可能已过期')
        for _ in range(3):
            service._claim_after_login()
            self.assertTrue(service.looping())
            self.assertEqual(service._idle_cycles, 0)
            self.assertEqual(service.stop_reason, '')
        service.rewards.claim_all_free_events.assert_not_called()
        service.warehouse.claim.assert_called_once()
        service.rewards.ready = True
        service.rewards.task_clean = True
        service.rewards.snapshot.return_value.update(ready=True, task_clean=True)
        service._claim_after_login()
        service.rewards.claim_all_free_events.assert_called_once()
        self.assertEqual(service.stop_reason, 'failed')

    def test_manual_combined_batch_does_not_reenable_failed_warehouse_automatically(self):
        service = self.service()
        service.rewards.event_count = 1
        service.warehouse.claim.side_effect = RuntimeError('本地快照可能已过期')
        service.claim()
        service._claim_after_login()
        service.warehouse.claim.assert_called_once()
        self.assertTrue(service.looping())

    def test_failed_warehouse_is_not_repeated_until_fresh_login_inventory(self):
        service = self.service()
        service.rewards.event_count = 1
        service.warehouse.claim.side_effect = [RuntimeError('结果不明'), 2]
        service._claim_after_login()
        service._claim_after_login()
        self.assertEqual(service.warehouse.claim.call_count, 1)
        self.assertEqual(service.rewards.claim_all_free_events.call_count, 2)
        service.warehouse.inventory.revision += 1
        service.rewards.event_count = 0
        service._claim_after_login()
        self.assertEqual(service.warehouse.claim.call_count, 2)
        self.assertEqual(service._warehouse_error, '')
        self.assertEqual(service.stop_reason, 'completed')

    def test_manual_restart_allows_warehouse_to_check_remaining_items(self):
        service = self.service()
        service.warehouse.claim.side_effect = [RuntimeError('结果不明'), 2]
        service._claim_after_login()
        self.assertEqual(service.stop_reason, 'failed')
        service.request_claim()
        service._claim_after_login()
        self.assertEqual(service.warehouse.claim.call_count, 2)

    def test_warehouse_only_failure_still_reports_failure(self):
        service = self.service()
        service.selection = unified.only('warehouse')
        service.warehouse.claim.side_effect = RuntimeError('结果不明')
        service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')

    def test_warehouse_failure_is_visible_without_marking_other_rewards_unknown(self):
        service = self.service()
        service.warehouse.claim.side_effect = RuntimeError('本地快照可能已过期')
        service._claim_after_login()
        state = service.snapshot()
        self.assertFalse(state['warehouse']['ready'])
        self.assertIn('快照可能已过期', state['warehouse']['reason'])
        self.assertFalse(service.rewards.unknown)
