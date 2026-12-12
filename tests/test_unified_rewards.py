"""Unified selection and serial batches, without windows or live requests."""
import threading
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services import rewards as module
from macroflow.services.warehouse import WarehouseService
from tests.test_rewards import DAILY_KEYS, make_service
from tests.test_warehouse_protocol import bean, rpc


def only(key):
    return {name: name == key for name in
            module.REWARD_OPTIONS}


class SelectionTests(unittest.TestCase):
    def test_first_start_enables_all_ten_and_restores_saved_choices(self):
        self.assertEqual(module.reward_selection(), {
            'warehouse': True, 'adventure_log': True,
            'month_card': True, 'activity': True, 'weekly_tasks': True,
            'weekly_chests': True, 'ether': True, 'daily_sign_in': True,
            'daily_artifact_essence': True, 'mail_attachments': True})
        saved = only('activity')
        self.assertEqual(module.reward_selection(saved), saved)
        self.assertTrue(module.reward_selection({'activity': 'false'})['activity'])

    def test_activity_only_does_not_claim_logs_or_month_card(self):
        service = make_service(session=object(), auto_claim=False)
        service.set_selection(only('activity'))
        service.rewards.claim_task_rewards.return_value = {'done': True}
        self.assertEqual(service.claim(), ['任务奖励'])
        service.rewards.claim_month_card.assert_not_called()
        service.rewards.claim_all_free_events.assert_not_called()

    def test_task_categories_share_one_serial_claim_with_exact_selection(self):
        for key in ('activity', 'weekly_tasks', 'weekly_chests'):
            with self.subTest(key=key):
                service = make_service(session=object(), auto_claim=False)
                service.set_selection(only(key))
                service.claim()
                service.rewards.claim_task_rewards.assert_called_once_with(
                    timeout=module.DEFAULT_TIMEOUT, include_standard=key == 'activity',
                    include_weekly_tasks=key == 'weekly_tasks',
                    include_weekly_chests=key == 'weekly_chests')
                service.rewards.claim_ether_rewards.assert_not_called()

    def test_weekly_only_failure_stops_and_unselected_task_failure_is_ignored(self):
        for key in ('weekly_tasks', 'weekly_chests', 'month_card'):
            with self.subTest(key=key):
                service = make_service(session=object(), auto_claim=False)
                service.set_selection(only(key))
                service.rewards.task_clean = False
                service.claim()
                self.assertEqual(service._failed(), key != 'month_card')
                self.assertEqual(service.looping(), key == 'month_card')

    def test_no_selection_cannot_start_or_send_any_claims(self):
        service = make_service(auto_claim=False)
        service.set_selection(only('none'))
        with self.assertRaisesRegex(ValueError, '至少选择'):
            service.request_claim()
        with self.assertRaisesRegex(ValueError, '至少选择'):
            service.claim()
        self.assertFalse(service.looping())
        service.rewards.claim_month_card.assert_not_called()
        service.rewards.claim_task_rewards.assert_not_called()

    def test_unselected_failures_do_not_stop_the_selected_category(self):
        service = make_service(session=object(), auto_claim=False)
        service.set_selection(only('activity'))
        service.rewards.month_state = 'failed'
        service.rewards.event_count = 3
        service.rewards.event_claimed = False
        service.claim()
        self.assertFalse(service._failed())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertFalse(service.looping())

    def test_selection_is_fixed_while_claiming_or_looping(self):
        service = make_service(auto_claim=False)
        service.claim_busy.set()
        with self.assertRaisesRegex(RuntimeError, '停止'):
            service.set_selection(only('activity'))
        service.claim_busy.clear()
        service.start_loop()
        with self.assertRaisesRegex(RuntimeError, '停止'):
            service.set_selection(only('activity'))


class UnifiedBatchTests(unittest.TestCase):
    def test_sign_in_selection_checks_card_even_when_today_already_signed(self):
        service = make_service(session=object(), auto_claim=False)
        service.set_selection(only('daily_sign_in'))
        service.rewards.claim_makeup_card.return_value = {'done': True, 'claimed': 1}
        self.assertEqual(service.claim(), ['补签卡'])
        service.rewards.claim_daily_sign_in.assert_called_once()
        service.rewards.claim_makeup_card.assert_called_once()

    def test_active_card_wait_is_throttled_and_does_not_repeat_other_rewards(self):
        service = make_service(session=object())
        service.selection = only('daily_sign_in')
        service.rewards.snapshot.return_value['daily_rewards']['makeup_card']['clean'] = False
        with patch.object(module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
            service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertEqual(service.claim_retry_at, 100.0 + module.CLAIM_RETRY_INTERVAL)
        self.assertEqual(service.rewards.claim_daily_sign_in.call_count, 1)
        self.assertEqual(service.rewards.claim_makeup_card.call_count, 1)
        service.rewards.claim_makeup_card.return_value = {'done': True, 'claimed': 1}
        with patch.object(module.time, 'monotonic', return_value=161.0):
            service._claim_after_login()
        self.assertEqual(service.rewards.claim_daily_sign_in.call_count, 1)
        self.assertEqual(service.rewards.claim_makeup_card.call_count, 2)
        self.assertTrue(service.looping())
        service.stop_loop()
        with patch.object(module.time, 'monotonic', return_value=300.0):
            service._claim_after_login()
        self.assertEqual(service.rewards.claim_makeup_card.call_count, 2)

    def test_card_only_failure_stops_business_refusal_and_retries_only_queries(self):
        for error, unknown, keep_loop in ((module.RewardRefused('卡奖励拒绝'), False, False),
                                          (TimeoutError('回执未知'), True, False),
                                          (module.RewardQueryError('查询超时'), False, True)):
            with self.subTest(error=error):
                service = make_service(session=object())
                service.selection = only('daily_sign_in')
                card = service.rewards.snapshot.return_value['daily_rewards']['makeup_card']
                card['clean'] = False
                service._makeup_only_session = service._remote_session()

                def fail(**_kwargs):
                    service.rewards.unknown = unknown
                    card['failed'] = isinstance(error, module.RewardRefused)
                    raise error

                service.rewards.claim_makeup_card.side_effect = fail
                service._claim_after_login()
                self.assertEqual(service.looping(), keep_loop)
                service.rewards.dismiss_reward_popups.assert_called_once()
                service.rewards.claim_daily_sign_in.assert_not_called()

    def test_new_session_clears_card_only_mode_and_runs_full_selected_batch(self):
        service = make_service(session=object())
        service.selection = only('daily_sign_in')
        service._makeup_only_session = service._remote_session()
        service.rewards.bridge.session = object()
        service._claim_after_login()
        service.rewards.claim_daily_sign_in.assert_called_once()
        self.assertIsNone(service._makeup_only_session)

    def service(self, *, ready=True):
        service = make_service(session=object(), ready=ready)
        warehouse = Mock()
        warehouse.bridge = SimpleNamespace(session=object(), socket='socket', pid=4321)
        warehouse.inventory.condition = threading.Condition()
        warehouse.inventory.snapshot.return_value = {'ready': True, 'live': True, 'busy': False}
        warehouse.inventory.openable.return_value = []
        warehouse.inventory.uncertain = set()
        warehouse.busy.return_value = False
        warehouse.claim.return_value = 2
        service.warehouse = warehouse
        return service

    def test_all_ten_confirmed_empty_stop_after_one_batch(self):
        service = self.service()
        service.warehouse.claim.return_value = 0
        service.rewards.month_state = 'empty'
        service.rewards.claim_month_card.return_value = {'done': False}
        service.rewards.claim_all_free_events.return_value = []
        service._claim_after_login()
        service._claim_after_login()
        self.assertEqual(sum(service.selection.values()), 10)
        self.assertEqual(service.cycles, 1)
        self.assertEqual(service.stop_reason, 'completed')
        self.assertFalse(service.looping())
        service.warehouse.claim.assert_called_once()
        service.rewards.claim_task_rewards.assert_called_once()
        service.rewards.claim_daily_sign_in.assert_called_once()
        service.rewards.claim_daily_artifact_essence.assert_called_once()
        service.rewards.claim_mail_attachments.assert_called_once()

    def test_selected_new_reward_alone_is_claimed_and_finishes(self):
        for key, label in zip(DAILY_KEYS, ('每日福利签到', '神器精华免费领', '邮件一键领取')):
            with self.subTest(key=key):
                service = make_service(session=object(), auto_claim=False)
                service.set_selection({**only('none'), key: True})
                claim = getattr(service.rewards, f'claim_{key}')
                claim.return_value = {'done': True, 'reason': '', 'claimed': 1}
                self.assertEqual(service.claim(), [label])
                self.assertEqual(service.stop_reason, 'completed')
                claim.assert_called_once_with(timeout=module.DEFAULT_TIMEOUT)
                for other_key in DAILY_KEYS:
                    if other_key != key:
                        getattr(service.rewards, f'claim_{other_key}').assert_not_called()
                service.rewards.claim_month_card.assert_not_called()

    def test_new_reward_query_failure_backs_off_and_remaining_selection_still_runs(self):
        service = make_service(session=object(), auto_claim=False)
        service.set_selection({**only('daily_sign_in'), 'mail_attachments': True})
        service.start_loop()
        service.rewards.claim_daily_sign_in.side_effect = module.RewardQueryError('刷新签到失败')
        with patch.object(module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
            service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertGreater(service.claim_retry_at, 100.0)
        service.rewards.claim_daily_sign_in.assert_called_once()
        service.rewards.claim_mail_attachments.assert_called_once()

    def test_failed_new_reward_stops_batch_with_reason(self):
        service = make_service(session=object(), auto_claim=False)
        service.set_selection({**only('none'), 'mail_attachments': True})
        service.start_loop()
        failure = '邮件一键领取：服务器拒绝领取附件'

        def refuse(**_kwargs):
            service.rewards.reason = failure
            service.rewards.snapshot.return_value['daily_rewards']['mail_attachments'].update(
                failed=True, clean=False, note=failure)
            return {'done': False, 'reason': failure, 'claimed': 0}

        service.rewards.claim_mail_attachments.side_effect = refuse
        service._claim_after_login()
        service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')
        self.assertEqual(service.stop_detail, failure)
        service.rewards.claim_mail_attachments.assert_called_once()

    def test_warehouse_only_stops_when_live_inventory_is_empty(self):
        service = self.service(ready=False)
        service.selection = only('warehouse')
        service.warehouse.claim.return_value = 0
        service._claim_after_login()
        self.assertEqual(service.stop_reason, 'completed')
        self.assertFalse(service.looping())
        service.rewards.claim_month_card.assert_not_called()

    def test_cached_or_unconfirmed_warehouse_does_not_report_completion(self):
        for live, uncertain in ((False, set()), (True, {'1001'})):
            with self.subTest(live=live, uncertain=uncertain):
                service = self.service(ready=False)
                service.selection = only('warehouse')
                service.warehouse.claim.return_value = 0
                inventory = service.warehouse.inventory
                inventory.snapshot.return_value.update(live=live, reason='请重新同步仓库')
                inventory.uncertain = uncertain
                service._claim_after_login()
                self.assertFalse(service.looping())
                self.assertEqual(service.stop_reason, 'failed')
                self.assertEqual(service.stop_detail, '请重新同步仓库')

    def test_warehouse_completes_before_other_claims(self):
        service = self.service()
        order = []
        service.warehouse.claim.side_effect = lambda **_kwargs: order.append('warehouse') or 2
        service.rewards.claim_month_card.side_effect = lambda **kw: order.append('month')
        service.rewards.claim_all_free_events.side_effect = lambda **kw: order.append('logs')
        service.rewards.claim_task_rewards.side_effect = lambda **kw: order.append('activity')
        service.claim()
        self.assertEqual(order, ['warehouse', 'month', 'logs', 'activity'])

    def test_warehouse_only_works_before_remote_lists_are_ready(self):
        service = self.service(ready=False)
        service.stop_loop()
        service.set_selection(only('warehouse'))
        service.start_loop()
        service._claim_after_login()
        service.warehouse.claim.assert_called_once()
        service.rewards.claim_month_card.assert_not_called()
        self.assertEqual(service.cycles, 1)

    def test_relogin_during_warehouse_claim_keeps_new_inventory_eligible(self):
        service = self.service(ready=False)
        service.stop_loop()
        service.set_selection(only('warehouse'))
        service.start_loop()
        service.warehouse.inventory.revision = 1

        def relogin(*, expected_revision):
            self.assertEqual(expected_revision, 1)
            service.warehouse.inventory.revision = 2
            raise RuntimeError('仓库被重新同步，已停止批量开启')

        service.warehouse.claim.side_effect = relogin
        service._claim_after_login()
        self.assertTrue(service.looping())
        self.assertTrue(service._warehouse_ready())
        self.assertEqual(service.cycles, 0)

        service.claim_retry_at = 0
        service.warehouse.claim.side_effect = None
        service._claim_after_login()
        self.assertEqual(service.warehouse.claim.call_count, 2)
        self.assertEqual(service.cycles, 1)

    def test_relogin_before_claim_preparation_does_not_start_on_new_inventory(self):
        service = self.service(ready=False)
        service.stop_loop()
        service.set_selection(only('warehouse'))
        service.start_loop()
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            warehouse = service.warehouse = WarehouseService(autostart=False)
        warehouse.inventory.persist = None
        warehouse.inventory.receive(rpc('callBackLoginSuccess', {'storageMap': {'1001': bean()}}))
        warehouse.bridge.session = object()
        warehouse.bridge.socket = 'master'
        claim = warehouse.claim

        def relogin_then_claim(*args, **kwargs):
            warehouse.inventory.receive(rpc('callBackLoginSuccess', {
                'userId': 2, 'storageMap': {'1002': bean('1002')},
            }))
            return claim(*args, **kwargs)

        def send(_name, params, **_kwargs):
            warehouse.inventory.receive(rpc('onDeleteStorage', params[0]))

        with patch.object(warehouse, 'claim', side_effect=relogin_then_claim), \
                patch.object(warehouse.bridge, 'send', side_effect=send) as sender, \
                patch('macroflow.execution.warehouse_protocol.EMPTY_SETTLE_SECONDS', 0), \
                patch('macroflow.services.warehouse.close_reward_popups', side_effect=RuntimeError('清理失败')):
            service._claim_after_login()
        sender.assert_not_called()
        self.assertTrue(service.looping())
        self.assertTrue(service._warehouse_ready())

    def test_missing_warehouse_data_does_not_block_ready_remote_rewards(self):
        service = self.service()
        service.rewards.month_state = 'empty'
        service.warehouse.inventory.snapshot.return_value['ready'] = False
        service._claim_after_login()
        service.warehouse.claim.assert_not_called()
        service.rewards.claim_task_rewards.assert_called_once()
        self.assertTrue(service.looping())
        service.warehouse.inventory.snapshot.return_value['ready'] = True
        service._claim_after_login()
        self.assertEqual(service.stop_reason, 'completed')

    def test_host_work_prevents_automatic_claim_requests(self):
        service = self.service()
        service.busy_provider = lambda: True
        service._claim_after_login()
        service.warehouse.claim.assert_not_called()
        service.rewards.claim_month_card.assert_not_called()

    def test_warehouse_only_does_not_wait_for_remote_list_initialization(self):
        service = self.service(ready=False)
        service.stop_loop()
        service.set_selection(only('warehouse'))
        service.start_loop()
        service._initialize_rewards()
        service._claim_after_login()
        service.rewards.refresh.assert_not_called()
        service.warehouse.claim.assert_called_once()

    def test_initialization_owns_the_same_batch_lock_as_claiming(self):
        service = self.service(ready=False)
        def initializing():
            self.assertTrue(service.busy())
            with self.assertRaisesRegex(RuntimeError, '正在领取'):
                service.claim()
        service.rewards.refresh.side_effect = initializing
        service._initialize_rewards()
        service.warehouse.claim.assert_not_called()

    def test_snapshot_preserves_unconfirmed_warehouse_reason(self):
        service = self.service()
        service.warehouse.inventory.snapshot.return_value.update(
            reason='一个物品等待确认超时，请重新登录刷新')
        service.warehouse.inventory.uncertain = {'pack-1'}
        service.warehouse.drain_messages.return_value = []
        state = service.snapshot()
        self.assertIn('超时', state['warehouse']['reason'])
        self.assertEqual(state['warehouse']['uncertain'], 1)


class WarehouseSynchronousTests(unittest.TestCase):
    def service(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False)
        service.bridge = Mock(pid=4321)
        service.inventory = Mock()
        service.inventory.snapshot.return_value = {'ready': True, 'busy': False}
        service.inventory.open_all.return_value = 2
        service.inventory.openable.return_value = []
        return service

    def test_synchronous_batch_stays_busy_through_popup_cleanup(self):
        service = self.service()
        def cleanup(*args, **kwargs):
            self.assertTrue(service.busy())
            with self.assertRaisesRegex(RuntimeError, '停止'):
                service.claim()
        with patch('macroflow.services.warehouse.close_reward_popups', side_effect=cleanup):
            self.assertEqual(service.claim(), 2)
        self.assertFalse(service.busy())

    def test_synchronous_cleanup_failure_propagates_and_clears_busy(self):
        service = self.service()
        with patch('macroflow.services.warehouse.close_reward_popups',
                   side_effect=RuntimeError('关闭未确认')):
            with self.assertRaisesRegex(RuntimeError, '关闭未确认'):
                service.claim()
        self.assertFalse(service.busy())


class SelectionPersistenceTests(unittest.TestCase):
    def test_context_saves_and_new_service_restores_the_ten_choices(self):
        from macroflow.core import storage
        from macroflow.ui.qt.context import AppContext
        service = module.RewardService(autostart=False)
        context = SimpleNamespace(reward_service=service, settings={})
        with tempfile.TemporaryDirectory(dir='.tmp/unified-rewards') as folder, \
                patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
            context.save_settings = lambda: storage.save_app_settings(context.settings)
            AppContext.set_reward_selection(context, only('activity'))
            restored = module.RewardService(
                autostart=False, selection=storage.load_app_settings()['reward_selection'])
        self.assertEqual(restored.selection, {
            'warehouse': False, 'adventure_log': False, 'month_card': False,
            'activity': True, 'weekly_tasks': False, 'weekly_chests': False, 'ether': False,
            'daily_sign_in': False, 'daily_artifact_essence': False, 'mail_attachments': False})

    def test_panel_save_uses_checked_items_and_does_not_claim(self):
        from macroflow.ui.qt.rewards_dialog import RewardsWindow
        window = SimpleNamespace(
            checks={key: Mock(isChecked=lambda enabled=value: enabled)
                    for key, value in only('activity').items()},
            context=Mock(), service=Mock(), refresh=Mock(), status_label=Mock())
        RewardsWindow._selection_changed(window)
        window.context.set_reward_selection.assert_called_once_with({
            'warehouse': False, 'adventure_log': False, 'month_card': False,
            'activity': True, 'weekly_tasks': False, 'weekly_chests': False, 'ether': False,
            'daily_sign_in': False, 'daily_artifact_essence': False, 'mail_attachments': False})
        window.service.request_claim.assert_not_called()



if __name__ == '__main__':
    unittest.main()
