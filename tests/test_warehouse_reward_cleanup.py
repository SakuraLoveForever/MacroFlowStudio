"""Warehouse receipt cleanup ordering; no game, capture, input, or windows."""
import unittest
from unittest.mock import Mock, patch

from macroflow.services.warehouse import WarehouseService


class WarehouseRewardCleanupTests(unittest.TestCase):
    def service(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False)
        service.bridge = Mock(pid=1234)
        service.inventory = Mock()
        service.inventory.snapshot.return_value = {'busy': False, 'ready': True}
        service.inventory.openable.return_value = []
        return service

    def run_batch(self, service, open_all, cleanup=None):
        service.inventory.open_all.side_effect = open_all
        with patch('macroflow.services.warehouse.threading.Thread') as worker, \
                patch('macroflow.services.warehouse.close_reward_popups', create=True,
                      side_effect=cleanup, return_value=1) as close:
            worker.side_effect = lambda **kwargs: Mock(start=kwargs['target'])
            service.start()
        return close, service.drain_messages()

    @staticmethod
    def confirmed(send, stopped, progress, *, expected_revision):
        progress(3)
        return 3

    def test_completion_waits_for_verified_popup_cleanup(self):
        service = self.service()
        def cleanup(pid, stopped, **kwargs):
            self.assertEqual(pid, 1234)
            self.assertIs(stopped, service.stop_event)
            self.assertFalse(any('完成' in text for text in list(service.messages.queue)))
        close, messages = self.run_batch(service, self.confirmed, cleanup)
        close.assert_called_once()
        self.assertEqual(messages[-1], '完成：共开启 3 个礼包')

    def test_empty_batch_does_not_inspect_or_close_other_panels(self):
        close, messages = self.run_batch(self.service(), lambda *args, **kwargs: 0)
        close.assert_not_called()
        self.assertEqual(messages[-1], '完成：共开启 0 个礼包')

    def test_partial_failure_still_cleans_up_received_rewards(self):
        def partial(send, stopped, progress, *, expected_revision):
            progress(2)
            raise RuntimeError('后续领取失败')
        close, messages = self.run_batch(self.service(), partial)
        close.assert_called_once()
        self.assertEqual(messages[-1], '后续领取失败')
        self.assertFalse(any('完成' in text for text in messages))

    def test_cleanup_verification_failure_prevents_success_message(self):
        def unavailable(*args, **kwargs):
            raise RuntimeError('无法确认奖励弹窗已关闭')
        close, messages = self.run_batch(self.service(), self.confirmed, unavailable)
        close.assert_called_once()
        self.assertEqual(messages[-1], '无法确认奖励弹窗已关闭')
        self.assertFalse(any('完成' in text for text in messages))

    def test_user_stop_prevents_cleanup_input_after_partial_receipts(self):
        def stopped(send, stop_event, progress, *, expected_revision):
            progress(2)
            stop_event.set()
            raise InterruptedError('已停止')
        close, messages = self.run_batch(self.service(), stopped)
        close.assert_not_called()
        self.assertEqual(messages[-1], '已停止')

    def test_relogin_prevents_popup_cleanup_for_old_receipts(self):
        service = self.service()
        service.inventory.revision = 1

        def superseded(send, stop_event, progress, *, expected_revision):
            progress(2)
            service.inventory.revision = 2
            raise RuntimeError('仓库被重新同步，已停止批量开启')

        close, messages = self.run_batch(service, superseded)
        close.assert_not_called()
        self.assertIn('仓库被重新同步', messages[-1])


if __name__ == '__main__':
    unittest.main()
