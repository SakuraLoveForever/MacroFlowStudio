"""后台领取排程：登录后领取、领空结束、查询失败退避。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from macroflow.execution.lobby_rewards import LobbyRewards, RewardRefused
from macroflow.services import rewards as rewards_module
from macroflow.services.rewards import RewardService, claim_all


DAILY_KEYS = ('daily_sign_in', 'daily_artifact_essence', 'mail_attachments')


def make_service(*, ready=True, session=None, auto_claim=True):
    service = RewardService(autostart=False, auto_claim=auto_claim)
    service.rewards = mock.Mock()
    service.rewards.ready = ready
    service.rewards.unknown = False
    service.rewards.reward_popup_pending = False
    service.rewards.reason = '就绪'
    service.rewards.snapshot.return_value = {
        'ready': ready, 'reason': '就绪', 'events': [], 'event_count': 0,
        'month_card': None, 'messages': [], 'month_state': '', 'task_clean': True,
        'task_note': '', 'daily_rewards': {
            key: {'clean': True, 'failed': False, 'note': ''} for key in (*DAILY_KEYS, 'makeup_card')},
    }
    service.rewards.messages = []
    service.rewards.condition = __import__('threading').Condition()
    # claim_all 现在按三处结论判断是否停循环；Mock 默认真值会把用例判成成功。
    service.rewards.month_state = ''
    service.rewards.event_claimed = True
    service.rewards.task_clean = True
    service.rewards.ether_clean = True
    service.rewards.ether_failed = False
    service.rewards.claim_ether_rewards.return_value = {'done': False, 'reason': ''}
    for key in DAILY_KEYS:
        getattr(service.rewards, f'claim_{key}').return_value = {
            'done': False, 'reason': '', 'claimed': 0}
    service.rewards.claim_makeup_card.return_value = {'done': False, 'reason': '', 'claimed': 0}
    service.rewards.event_count = 0
    service.rewards.claim_month_card.return_value = {'label': '月卡福利', 'done': True,
                                                     'reason': ''}
    service.rewards.claim_all_free_events.return_value = [1]
    # 任务奖励还没有可用协议：done=False，不算进这一轮领到的清单。
    service.rewards.claim_task_rewards.return_value = {'label': '任务奖励', 'done': False,
                                                       'reason': ''}
    bridge = SimpleNamespace(session=session, pid=4321, master_socket='master')
    service.rewards.bridge = bridge
    return service


class ClaimAllTests(unittest.TestCase):
    def test_one_failing_claim_does_not_block_the_other(self) -> None:
        rewards = make_service().rewards
        rewards.claim_month_card.side_effect = TimeoutError('月卡福利：等待服务器确认超时')
        rewards.claim_all_free_events.return_value = {'label': '冒险日志', 'done': True}
        rewards.claim_task_rewards.return_value = {'label': '任务奖励', 'done': False}
        rewards.claim_ether_rewards.return_value = {'done': False}
        self.assertEqual(claim_all(rewards), ['冒险日志'])
        self.assertIn('月卡福利', rewards._note.call_args.args[0])

    def test_业务失败只记账_不中断后面的项(self) -> None:
        rewards = make_service().rewards
        rewards.claim_all_free_events.side_effect = RewardRefused('服务器未减少可领事件数')
        rewards.claim_ether_rewards.return_value = {'done': False}
        rewards.claim_task_rewards.return_value = {'label': '任务奖励', 'done': False}
        self.assertEqual(claim_all(rewards), ['月卡福利'])
        self.assertIn('冒险日志', rewards._note.call_args.args[0])
        rewards.claim_task_rewards.assert_called_once()

    def test_没有已完成任务时不发领取请求(self) -> None:
        rewards = LobbyRewards()
        rewards.ready = True
        rewards.tasks_ready = True
        rewards.bridge = mock.Mock()
        def reply(_socket, name, _params, _stopped):
            if name == 'getClientRpgUserInfo':
                rewards.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgTaskProgressMap': {}, 'completedTaskSet': []}]})
            elif name == 'getWeeklyActiveTask':
                rewards.receive({'functionName': 'callbackGetWeeklyActiveTaskNew', 'parameters': [{}, []]})
        rewards.bridge.send.side_effect = reply
        self.assertEqual(rewards.claim_task_rewards(), {'label': '任务奖励', 'done': False,
                                                        'reason': ''})
        self.assertEqual([call.args[1] for call in rewards.bridge.send.call_args_list],
                         ['getClientRpgUserInfo', 'getWeeklyActiveTask'])

    def test_interrupt_stops_the_round(self) -> None:
        rewards = mock.Mock()
        rewards.claim_month_card.side_effect = InterruptedError('已停止')
        with self.assertRaises(InterruptedError):
            claim_all(rewards)
        rewards.claim_all_free_events.assert_not_called()


class AutoClaimTests(unittest.TestCase):
    def test_auto_claim_defaults_off(self):
        service = RewardService(autostart=False)
        self.assertFalse(service.auto_claim)
        self.assertFalse(service.looping())

    def test_attached_ready_service_does_not_claim_or_dismiss_without_opt_in(self):
        service = RewardService(autostart=False)
        service.rewards = mock.Mock(ready=True, unknown=False, reward_popup_pending=False,
                                    bridge=SimpleNamespace(session=object()))
        with mock.patch.object(rewards_module, 'claim_all') as claim:
            service._claim_after_login()
        claim.assert_not_called()
        service.rewards.dismiss_reward_popups.assert_not_called()

    def test_direct_claim_keeps_unknown_result_stopped(self):
        service = make_service(session=object())
        def uncertain(_rewards, _selection):
            service.rewards.unknown = True
            service.rewards.reason = '发送结果未知'
            return []
        with mock.patch.object(rewards_module, 'claim_all', side_effect=uncertain):
            service.claim()
        self.assertTrue(service.rewards.unknown)
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')
        with mock.patch.object(rewards_module, 'claim_all') as claim_again:
            with self.assertRaisesRegex(RuntimeError, '结果未知'):
                service.claim()
            claim_again.assert_not_called()

    def test_manual_claim_is_queued_and_resets_retry_backoff(self):
        service = make_service(ready=True, session=object())
        service.stop_loop()
        service.claim_retry_at = 999999999
        with mock.patch.object(service, 'start_listening') as start:
            service.request_claim()
        self.assertTrue(service.looping())
        self.assertEqual(service.claim_retry_at, 0.0)
        service.rewards.claim_month_card.assert_not_called()
        start.assert_called_once()

    def test_manual_refresh_only_queues_work_for_the_listener(self):
        service = make_service(ready=True, session=object())
        with mock.patch.object(service, 'start_listening') as start:
            service.request_refresh()
        self.assertTrue(service.refresh_requested.is_set())
        service.rewards.refresh.assert_not_called()
        start.assert_called_once()
        service._initialize_rewards()
        service.rewards.refresh.assert_called_once()
        self.assertFalse(service.refresh_requested.is_set())

    def test_account_connection_initializes_missing_reward_data_before_claiming(self):
        service = make_service(ready=False, session=object())
        service.rewards.refresh.side_effect = lambda: setattr(service.rewards, 'ready', True)
        service._initialize_rewards()
        service.rewards.refresh.assert_called_once()
        self.assertTrue(service.rewards.ready)

    def test_failed_initialization_has_a_retry_delay_and_keeps_the_error(self):
        service = make_service(ready=False, session=object())
        service.rewards.refresh.side_effect = TimeoutError('列表查询超时')
        service._initialize_rewards()
        service._initialize_rewards()
        service.rewards.refresh.assert_called_once()
        self.assertIn('列表查询超时', service.rewards.reason)

    def test_manual_stop_during_the_last_batch_keeps_the_explicit_stop(self):
        service = make_service(session=object())
        service.selection['warehouse'] = False
        service.rewards.month_state = 'empty'
        preferences = []
        service.on_loop_changed = preferences.append

        def stop_during_claim(**_kwargs):
            service.stop_loop()
            return {'done': False, 'reason': ''}

        service.rewards.claim_ether_rewards.side_effect = stop_during_claim
        service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'stopped')
        self.assertEqual(preferences, [False])

    def test_循环一直领到月卡成功且日志清空(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.selection['warehouse'] = False
        service.rewards.month_state = 'done'
        service.rewards.event_count = 2
        service._claim_after_login()
        self.assertTrue(service.looping())

        def drain_logs(**_kwargs):
            service.rewards.event_count = 0
            return [1, 1]

        service.rewards.claim_all_free_events.side_effect = drain_logs
        service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertEqual(service.cycles, 2)

    def test_连续几轮没有新奖励就停循环_不再反复弹窗(self) -> None:
        service = make_service(session=object())
        service.selection['warehouse'] = False
        service.rewards.month_state = ''
        service.rewards.claim_month_card.return_value = {'done': False, 'reason': ''}
        service.rewards.claim_all_free_events.return_value = []
        service.rewards.claim_task_rewards.return_value = {'done': False, 'reason': ''}
        service.rewards.claim_ether_rewards.return_value = {'done': False, 'reason': ''}
        for _ in range(rewards_module.IDLE_CYCLES_BEFORE_STOP):
            service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertIn('没有新奖励', service.stop_detail)

    def test_领到东西就重置空转计数(self) -> None:
        service = make_service(session=object())
        service.selection['warehouse'] = False
        service.rewards.month_state = ''
        service.rewards.claim_month_card.return_value = {'done': False, 'reason': ''}
        service.rewards.claim_task_rewards.return_value = {'done': False, 'reason': ''}
        service.rewards.claim_ether_rewards.return_value = {'done': False, 'reason': ''}
        service.rewards.claim_all_free_events.side_effect = [[1], []]
        service._claim_after_login()
        self.assertEqual(service._idle_cycles, 0)
        service._claim_after_login()
        self.assertEqual(service._idle_cycles, 1)
        self.assertFalse(service.looping())

    def test_停循环后不再自动领_再开立刻领(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.rewards.month_card = None
        service.rewards.event_count = 1
        service.stop_loop()
        service._claim_after_login()
        self.assertEqual(service.rewards.claim_month_card.call_count, 0)
        service.start_loop()
        service._claim_after_login()
        self.assertEqual(service.rewards.claim_month_card.call_count, 1)

    def test_relogin_during_batch_does_not_complete_using_the_old_snapshot(self):
        service = make_service(session=object())
        service.selection['warehouse'] = False
        service.rewards.month_state = 'empty'
        service.rewards.session_generation = 1

        def relogin(**_kwargs):
            service.rewards.session_generation += 1
            return {'done': False, 'reason': ''}

        service.rewards.claim_ether_rewards.side_effect = relogin
        service._claim_after_login()
        self.assertTrue(service.looping())
        service.rewards.claim_ether_rewards.side_effect = None
        service._claim_after_login()
        self.assertEqual(service.rewards.claim_ether_rewards.call_count, 2)
        self.assertEqual(service.stop_reason, 'completed')

    def test_业务失败停循环_不再按周期重发(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.rewards.month_state = 'failed'
        service.rewards.event_count = 0
        service.rewards.claim_month_card.return_value = {
            'label': '月卡福利', 'done': True,
            'reason': '服务器拒绝领取月卡福利（返回 2）'}
        service.rewards.reason = '服务器拒绝领取月卡福利（返回 2）'
        with mock.patch.object(rewards_module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
            self.assertFalse(service.looping())
            self.assertEqual(service.stop_reason, 'failed')
            self.assertIn('月卡福利', service.stop_detail)
            # 时间越走越远也不再发请求：失败就是不重发。
            service._claim_after_login()
        self.assertEqual(service.rewards.claim_month_card.call_count, 1)

    def test_冒险日志一条没领到算业务失败(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.rewards.event_count = 3
        service.rewards.event_claimed = False
        service.rewards.month_state = 'done'
        with mock.patch.object(rewards_module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'failed')

    def test_任务奖励领空仍检查其他所选奖励(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.selection['warehouse'] = False
        service.rewards.month_state = 'done'
        service.rewards.event_count = 0
        with mock.patch.object(rewards_module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
        service.rewards.claim_month_card.assert_called_once()
        service.rewards.claim_all_free_events.assert_called_once()
        service.rewards.claim_task_rewards.assert_called_once()
        self.assertEqual(service.stop_reason, 'completed')
        self.assertFalse(service.looping())

    def test_手动领取重新打开失败停下的循环(self) -> None:
        service = make_service(session=SimpleNamespace(marker='logged-in'))
        service.rewards.month_state = 'failed'
        service.rewards.event_count = 0
        with mock.patch.object(rewards_module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
        self.assertFalse(service.looping())
        service.rewards.month_state = ''
        service.rewards.claim_month_card.reset_mock()
        service.claim()
        self.assertTrue(service.looping())
        self.assertEqual(service.stop_reason, '')
        service.rewards.claim_month_card.reset_mock()
        with mock.patch.object(rewards_module.time, 'monotonic', return_value=100.0):
            service._claim_after_login()
        self.assertEqual(service.rewards.claim_month_card.call_count, 1)

    def test_not_ready_or_disabled_never_claims(self) -> None:
        service = make_service(ready=False, session=SimpleNamespace(marker='a'))
        service._claim_after_login()
        service = make_service(session=SimpleNamespace(marker='a'), auto_claim=False)
        service._claim_after_login()
        self.assertEqual(service.rewards.claim_month_card.call_count, 0)

    def test_manual_claim_works_before_auto_claim_ran(self) -> None:
        service = make_service(session=SimpleNamespace(marker='a'), auto_claim=False)
        service.selection['warehouse'] = False
        service.rewards.month_state = 'done'
        self.assertEqual(service.claim(), ['月卡福利', '冒险日志'])
        self.assertEqual(service.cycles, 1)
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')


class SnapshotTests(unittest.TestCase):
    def test_messages_are_handed_over_once_and_pid_is_exposed(self) -> None:
        service = make_service()
        service.rewards.messages = ['月卡福利已领取']
        first = service.snapshot()
        second = service.snapshot()
        self.assertEqual(first['messages'], ['月卡福利已领取'])
        self.assertEqual(second['messages'], [])
        self.assertEqual(first['pid'], 4321)
        self.assertFalse(first['busy'])


if __name__ == "__main__":
    unittest.main()
