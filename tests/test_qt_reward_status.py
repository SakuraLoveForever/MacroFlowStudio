"""Reward connection errors remain visible without constructing Qt widgets."""
import unittest
from unittest.mock import Mock, patch

from macroflow.services.rewards import RewardService
from macroflow.ui.qt.pages.plugins import PluginsPage
from macroflow.ui.qt.rewards_dialog import RewardsWindow, reward_status_text


def snapshot():
    return dict(pid=None, ready=False, reason='挂接大厅失败：访问被拒绝',
                month_card=None, looping=True, busy=False, cycles=0,
                messages=[], event_count=0, events=[],
                selection={'warehouse': True, 'adventure_log': True,
                           'month_card': True, 'activity': True},
                warehouse={'ready': False, 'packs': 0})


class RewardStatusTests(unittest.TestCase):
    def test_manual_stop_buttons_do_not_wait_for_network_on_qt(self):
        window = Mock()
        window._stop_claim.side_effect = lambda: RewardsWindow._stop_claim(window)
        RewardsWindow._toggle_claim(window)
        window.service.stop_loop.assert_called_once()
        window.service.claim.assert_not_called()
        page = Mock()
        PluginsPage._toggle_reward(page)
        page.context.reward_service.stop_loop.assert_called_once()
        page.context.reward_service.claim.assert_not_called()

    def test_unchecked_categories_are_omitted_from_status(self):
        state = snapshot()
        state['selection'] = {'warehouse': False, 'adventure_log': False,
                              'month_card': False, 'activity': True}
        text = reward_status_text(state)
        self.assertIn('已选 1 项', text)
        self.assertIn('活跃度', text)
        self.assertNotIn('冒险日志', text)
        self.assertNotIn('月卡', text)

    def test_selected_new_categories_display_their_own_results(self):
        state = snapshot()
        state['selection'].update(daily_sign_in=True, daily_artifact_essence=False,
                                  mail_attachments=True)
        state['daily_rewards'] = {
            'daily_sign_in': {'note': '今日已签到'},
            'daily_artifact_essence': {'note': '每日免费奖励已领'},
            'mail_attachments': {'note': '邮件无待领附件'},
        }
        text = reward_status_text(state)
        self.assertIn('每日福利签到：今日已签到', text)
        self.assertIn('邮件一键领取：邮件无待领附件', text)
        self.assertNotIn('神器精华免费领', text)

    def test_new_category_status_waits_for_sync_without_a_lobby_connection(self):
        service = RewardService(autostart=False)
        text = reward_status_text(service.snapshot())
        for label in ('每日福利签到', '神器精华免费领', '邮件一键领取'):
            self.assertIn(f'{label}：等待同步', text)

    def test_card_shows_attach_error_instead_of_claiming_the_game_is_not_running(self):
        page = Mock()
        page.context.reward_service.snapshot.return_value = snapshot()
        PluginsPage._refresh_reward(page)
        self.assertIn('挂接大厅失败：访问被拒绝', page.reward_label.setText.call_args.args[0])
        page.reward_button.setEnabled.assert_called_once_with(True)

    def test_stopped_reward_entries_queue_resume_without_waiting_for_protocol(self):
        window, page = Mock(), Mock()
        for service in (window.service, page.context.reward_service):
            service.looping.return_value = False
            service.busy.return_value = False
        RewardsWindow._toggle_claim(window)
        PluginsPage._toggle_reward(page)
        for service in (window.service, page.context.reward_service):
            service.request_claim.assert_called_once_with()
            service.claim.assert_not_called()

    def test_resume_is_blocked_until_stopping_round_finishes(self):
        window, page = Mock(), Mock()
        for service in (window.service, page.context.reward_service):
            service.looping.return_value = False
            service.busy.return_value = True
        RewardsWindow._toggle_claim(window)
        PluginsPage._toggle_reward(page)
        for service in (window.service, page.context.reward_service):
            service.request_claim.assert_not_called()

    def test_stopped_button_state_distinguishes_waiting_and_resumable(self):
        for busy in (True, False):
            with self.subTest(busy=busy):
                state = {**snapshot(), 'looping': False, 'busy': busy}
                page, window = Mock(), Mock()
                window.checks = {}
                page.context.reward_service.snapshot.return_value = state
                window.service.snapshot.return_value = state
                PluginsPage._refresh_reward(page)
                RewardsWindow.refresh(window)
                for button in (page.reward_button, window.claim_button):
                    button.setText.assert_called_once_with('停止中…' if busy else '开始领取')
                    button.setEnabled.assert_called_once_with(not busy)

    def test_dialog_preserves_attach_error(self):
        window = Mock()
        window.checks = {}
        window.service.snapshot.return_value = snapshot()
        with patch('macroflow.ui.qt.rewards_dialog.update_history') as update:
            RewardsWindow.refresh(window)
        rows = dict(update.call_args.args[1])
        self.assertEqual(rows['大厅'], '挂接大厅失败：访问被拒绝')
        self.assertEqual(rows['冒险日志'], '等待同步')

    def test_status_exposes_unconfirmed_warehouse_items(self):
        state = snapshot()
        state['pid'] = 4321
        state['warehouse'] = {'ready': True, 'packs': 0, 'uncertain': 2,
                              'reason': '2 个物品等待确认超时，已跳过；重新登录可刷新'}
        text = reward_status_text(state)
        self.assertIn('等待确认', text)
        self.assertIn('重新登录可刷新', text)


if __name__ == '__main__':
    unittest.main()
