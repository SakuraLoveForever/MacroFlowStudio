"""An unacknowledged activity close must not wait forever."""
import unittest

from tests import test_plugin_single_wait as fixtures


class ActivityCloseRetryTests(unittest.TestCase):
    def setUp(self):
        self.action = fixtures.SinglePluginWaitTests()
        self.action.setUp()
        self.addCleanup(self.action.doCleanups)
        self.action.controller._capture.return_value = 'activity'

    def test_reidentifies_and_retries_an_ineffective_close(self):
        controller = self.action.controller
        controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2}
            if name == '精彩活动叉叉' and controller._click.call_count < 2 else None)
        self.assertIs(self.action.run_action('lobby_popup_cleanup', seconds=20), True)
        self.assertEqual(controller._click.call_count, 2)
        self.assertGreaterEqual(self.action.clock, 5)

    def test_persistent_activity_fails_instead_of_waiting_forever(self):
        self.action.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if name == '精彩活动叉叉' else None)
        original_wait = self.action.wait

        def bounded_wait(seconds):
            if self.action.clock > 30:
                self.action.cancelled = True
            return original_wait(seconds)

        self.action.wait = bounded_wait
        with self.assertRaisesRegex(RuntimeError, '精彩活动.*3.*未关闭'):
            self.action.run_action('lobby_popup_cleanup', block_until_success=True)
        self.assertEqual(self.action.controller._click.call_count, 3)

    def test_missing_frames_do_not_trigger_a_blind_retry(self):
        self.action.controller._capture.side_effect = lambda *_: (
            'activity' if self.action.clock == 0 else None)
        self.action.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if name == '精彩活动叉叉' else None)
        with self.assertRaisesRegex(RuntimeError, '结果未确认'):
            self.action.run_action('lobby_popup_cleanup', seconds=15)
        self.action.controller._click.assert_called_once()

    def test_timeout_reports_the_actual_number_of_close_attempts(self):
        self.action.controller._match.side_effect = lambda name, frame: (
            {'center_x': 1, 'center_y': 2} if name == '精彩活动叉叉' else None)
        with self.assertRaisesRegex(RuntimeError, '已发送 2 次'):
            self.action.run_action('lobby_popup_cleanup', seconds=8)
        self.assertEqual(self.action.controller._click.call_count, 2)
