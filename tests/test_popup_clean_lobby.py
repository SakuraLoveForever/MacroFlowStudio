"""Popup completion uses positive lobby evidence, not the origin of the close."""
import unittest
from unittest.mock import Mock, patch
import numpy as np
from tests import test_background_game_actions as fixture
from tests import test_plugin_single_wait as workflow_fixture
from macroflow.execution import background_game_actions as actions


class PopupCleanLobbyTests(unittest.TestCase):
    def setUp(self):
        fixture.BackgroundGameActionsTests.setUp(self)
        self.enterContext(patch('macroflow.execution.background_policy.minimize_native_game_windows'))
    wait = fixture.BackgroundGameActionsTests.wait
    run_action = fixture.BackgroundGameActionsTests.run_action

    def frame(self, hwnd=11, blank=False):
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        if not blank:
            image[::2] = 200
        return image, (0, 0), hwnd, (0, 0, 1024, 650)

    def run_frames(self, frames, *, anchor=True, workflow=False, timeout=10):
        entry = Mock(status='等待后台画面')
        entry._capture.side_effect = frames
        entry._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '板块_冒险模式' and anchor else None)
        with patch.object(actions, 'AdventureEntry', return_value=entry):
            result = self.run_action('lobby_popup_cleanup',
                                     workflow_context=workflow,
                                     wait_timeout_seconds=timeout)
        return result, entry

    def test_clean_lobby_finishes_without_own_activity_click(self):
        for workflow in (False, True):
            with self.subTest(workflow=workflow):
                result, entry = self.run_frames([self.frame(), self.frame()], workflow=workflow)
                self.assertIs(result, True)
                entry._click.assert_not_called()

    def test_global_handler_closes_popup_before_local_click(self):
        # Simulate a global handler removing the popup during the initial wait.
        result, entry = self.run_frames([None, self.frame(), self.frame()], workflow=True)
        self.assertIs(result, True)
        entry._click.assert_not_called()

    def test_unreadable_frame_resets_confirmation(self):
        result, entry = self.run_frames([self.frame(), None, self.frame(), self.frame()])
        self.assertIs(result, True)
        self.assertEqual(entry._capture.call_count, 4)

    def test_window_change_requires_two_new_frames(self):
        result, entry = self.run_frames([self.frame(11), self.frame(12), self.frame(12)])
        self.assertIs(result, True)
        self.assertEqual(entry._capture.call_count, 3)

    def test_blank_frames_never_count_as_clean_lobby(self):
        result, entry = self.run_frames([self.frame(blank=True)] * 5, timeout=3)
        self.assertIs(result, False)
        entry._click.assert_not_called()

    def test_missing_positive_lobby_anchor_never_finishes(self):
        result, _ = self.run_frames([self.frame()] * 5, anchor=False, timeout=3)
        self.assertIs(result, False)

    def test_anchor_loss_resets_confirmation(self):
        frames = [self.frame() for _ in range(4)]
        entry = Mock(status='等待后台画面')
        entry._capture.side_effect = frames
        entry._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '板块_冒险模式' and frame is not frames[1] else None)
        with patch.object(actions, 'AdventureEntry', return_value=entry):
            self.assertIs(self.run_action('lobby_popup_cleanup'), True)
        self.assertEqual(entry._capture.call_count, 4)

    def test_native_news_interrupts_clean_confirmation(self):
        actions.NewsPopupCloser.return_value.step.side_effect = [False, True, False, False]
        result, entry = self.run_frames([self.frame(), self.frame(), self.frame()])
        self.assertIs(result, True)
        self.assertEqual(entry._capture.call_count, 3)

    def test_visible_activity_with_lobby_anchor_cannot_finish(self):
        entry = Mock(status='等待后台画面')
        entry._capture.return_value = self.frame()
        entry._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2}
            if name in ('精彩活动叉叉', '板块_冒险模式') else None)
        entry._click.return_value = True
        with patch.object(actions, 'AdventureEntry', return_value=entry):
            with self.assertRaises(actions.GameRuntimeFailure):
                self.run_action('lobby_popup_cleanup')
        self.assertFalse(any('清理完成' in c.args[0] for c in self.progress.call_args_list))

    def test_unconfigured_lobby_anchor_does_not_add_hard_failure(self):
        entry = Mock(status='等待后台画面')
        entry._capture.return_value = self.frame()
        def match(name, frame):
            if name == '板块_冒险模式':
                raise ValueError('识别模块名称不存在或不唯一')
        entry._match.side_effect = match
        with patch.object(actions, 'AdventureEntry', return_value=entry):
            self.assertIs(self.run_action('lobby_popup_cleanup', wait_timeout_seconds=3), False)

    def test_cancel_during_anchor_match_does_not_finish(self):
        entry = Mock(status='等待后台画面')
        entry._capture.return_value = self.frame()
        def match(name, frame):
            if name == '板块_冒险模式':
                self.stop = True
                return {'center_x': 1, 'center_y': 2}
        entry._match.side_effect = match
        with patch.object(actions, 'AdventureEntry', return_value=entry):
            self.assertIsNone(self.run_action('lobby_popup_cleanup'))
        entry._click.assert_not_called()


class WorkflowCleanLobbyAdvancesTests(unittest.TestCase):
    def setUp(self):
        workflow_fixture.WorkflowPopupCleanupDeadlineTests.setUp(self)
        self.enterContext(patch('macroflow.execution.background_policy.minimize_native_game_windows'))
    wait = workflow_fixture.WorkflowPopupCleanupDeadlineTests.wait
    run_row = workflow_fixture.WorkflowPopupCleanupDeadlineTests.run_row
    execute = workflow_fixture.WorkflowPopupCleanupDeadlineTests.execute

    def test_clean_lobby_advances_workflow_without_120_second_replay(self):
        image = np.zeros((650, 1024, 3), dtype=np.uint8)
        image[::2] = 200
        self.controller._capture.return_value = (image, (0, 0), 11, (0, 0, 1024, 650))
        self.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if name == '板块_冒险模式' else None)
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.rows, [('next', 1.5, 1)])
        self.controller._click.assert_not_called()
        self.assertFalse(any('重新执行工作流' in e.get('text', '') for e in self.events))


if __name__ == '__main__':
    unittest.main()
