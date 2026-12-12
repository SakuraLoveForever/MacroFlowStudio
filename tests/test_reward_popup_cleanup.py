"""Exercise reward identities and confirmations with synthetic images only."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from macroflow.execution import reward_popup_cleanup as cleanup


class GiftPanelIdentityTests(unittest.TestCase):
    def synthetic(self, *, x=333, y=224, path=cleanup.TITLE_PATH):
        title = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        image = np.full((650, 1024, 3), 30, dtype=np.uint8)
        alpha = title[:, :, 3:4].astype(float) / 255
        image[y:y + title.shape[0], x:x + title.shape[1]] = (
            title[:, :, :3] * alpha + 30 * (1 - alpha)).astype(np.uint8)
        return image

    def test_original_reward_title_matches_its_centered_panel(self):
        image = self.synthetic()
        self.assertTrue(cleanup.gift_panel_visible(image))
        self.assertTrue(cleanup.gift_panel_visible(cv2.resize(image, (1536, 975))))

    def test_same_title_elsewhere_or_plain_lobby_is_not_a_reward_modal(self):
        self.assertFalse(cleanup.gift_panel_visible(self.synthetic(x=30, y=40)))
        self.assertFalse(cleanup.gift_panel_visible(np.full((650, 1024, 3), 30, dtype=np.uint8)))

    def test_both_common_reward_titles_match_without_treating_gift_as_common(self):
        for path in (cleanup.COMMON_TITLE_PATH, cleanup.ITEM_TITLE_PATH):
            with self.subTest(path=path):
                image = self.synthetic(x=420, y=199, path=path)
                self.assertTrue(cleanup.common_panel_visible(image))
                self.assertFalse(cleanup.gift_panel_visible(image))

    def test_equipment_requires_both_its_title_and_cancel_button(self):
        image = self.synthetic(x=463, y=204, path=cleanup.EQUIP_TITLE_PATH)
        self.assertFalse(cleanup.equipment_panel_visible(image))
        button = cv2.imdecode(np.fromfile(str(cleanup.EQUIP_CANCEL_PATH), dtype=np.uint8), -1)
        alpha = button[:, :, 3:4].astype(float) / 255
        image[415:415 + button.shape[0], 506:506 + button.shape[1]] = (
            button[:, :, :3] * alpha + 30 * (1 - alpha)).astype(np.uint8)
        self.assertTrue(cleanup.equipment_panel_visible(image))


class RewardCleanupTests(unittest.TestCase):
    def test_stopped_caller_does_not_enter_cleanup_after_lock(self):
        token = threading.Event()
        token.set()
        with patch.object(cleanup, '_close_reward_popups') as run:
            with self.assertRaises(InterruptedError):
                cleanup.close_reward_popups(7, token)
        run.assert_not_called()

    def test_clear_requires_two_observations_after_scoped_dismiss(self):
        token = threading.Event()
        frame = (Mock(), (0, 0), 5, (0, 0, 1024, 650))
        with patch.object(cleanup, 'AdventureRecovery'), \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup, '_panel_fingerprint', return_value=('same',)), \
                patch.object(cleanup, 'equipment_panel_visible', return_value=False), \
                patch.object(cleanup, 'common_panel_visible', return_value=False), \
                patch.object(cleanup, 'gift_panel_visible', side_effect=[True, False, False]), \
                patch.object(cleanup, '_dismiss_gift_panel') as dismiss, \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.return_value = frame
            self.assertEqual(cleanup.close_reward_popups(7, token), 1)
        self.assertEqual(entry.return_value._capture.call_count, 3)
        dismiss.assert_called_once()

    def test_unavailable_background_frame_never_reports_clear_or_sends_key(self):
        token = threading.Event()
        clock = iter([0, 0, 13])
        with patch.object(cleanup, 'AdventureRecovery'), \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup.time, 'monotonic', side_effect=lambda: next(clock)), \
                patch.object(cleanup, '_dismiss_gift_panel') as dismiss, \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.return_value = None
            with self.assertRaisesRegex(RuntimeError, '无法确认'):
                cleanup.close_reward_popups(7, token)
        dismiss.assert_not_called()

    def test_persistent_panel_stops_after_two_attempts(self):
        token = threading.Event()
        with patch.object(cleanup, 'AdventureRecovery'), \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup, 'equipment_panel_visible', return_value=False), \
                patch.object(cleanup, 'common_panel_visible', return_value=False), \
                patch.object(cleanup, 'gift_panel_visible', return_value=True), \
                patch.object(cleanup, '_panel_fingerprint', return_value=('same',)), \
                patch.object(cleanup, '_dismiss_gift_panel') as dismiss, \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.return_value = (Mock(), (0, 0), 5, (0, 0, 1024, 650))
            with self.assertRaisesRegex(RuntimeError, '仍存在'):
                cleanup.close_reward_popups(7, token)
        self.assertEqual(dismiss.call_count, 2)

    def test_common_reward_uses_identified_panel_click_instead_of_enter(self):
        token = threading.Event()
        with patch.object(cleanup, 'AdventureRecovery'), \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup, '_panel_fingerprint', return_value=('same',)), \
                patch.object(cleanup, 'equipment_panel_visible', return_value=False), \
                patch.object(cleanup, 'common_panel_visible', side_effect=[True, False, False]), \
                patch.object(cleanup, 'gift_panel_visible', return_value=False), \
                patch.object(cleanup, '_dismiss_common_panel') as click, \
                patch.object(cleanup, '_dismiss_gift_panel') as key, \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.return_value = (Mock(), (0, 0), 5, (0, 0, 1024, 650))
            self.assertEqual(cleanup.close_reward_popups(7, token), 1)
        click.assert_called_once()
        key.assert_not_called()

    def test_three_different_equipment_rewards_all_cancel_before_clear(self):
        token = threading.Event()
        images = [np.full((650, 1024, 3), value, dtype=np.uint8) for value in (30, 60, 90, 0, 0)]
        with patch.object(cleanup, 'AdventureRecovery'), \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup, 'equipment_panel_visible', side_effect=[True, True, True, False, False]), \
                patch.object(cleanup, 'common_panel_visible', return_value=False), \
                patch.object(cleanup, 'gift_panel_visible', return_value=False), \
                patch.object(cleanup, '_dismiss_common_panel') as click, \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.side_effect = [
                (image, (0, 0), 5, (0, 0, 1024, 650)) for image in images]
            self.assertEqual(cleanup.close_reward_popups(7, token), 3)
        self.assertEqual(click.call_count, 3)
        self.assertTrue(all(call.kwargs == {'equipment': True} for call in click.call_args_list))

    def test_only_revalidated_air_window_receives_enter(self):
        token = threading.Event()
        rect = (0, 0, 1024, 650)
        frame = (Mock(), (0, 0), 5, rect)
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={5: 7}), \
                patch('macroflow.input.wininput.get_window_info', return_value=SimpleNamespace(
                    class_name='ApolloRuntimeContentWindow', window_rect=rect)), \
                patch('macroflow.input.wininput.user32.PostMessageW', return_value=True) as post:
            cleanup._dismiss_gift_panel(frame, recovery, token)
        self.assertEqual([call.args[:3] for call in post.call_args_list],
                         [(5, 0x0100, 13), (5, 0x0101, 13)])

    def test_equipment_dismissal_clicks_only_later_cancel_choice(self):
        entry = Mock()
        frame = (np.zeros((650, 1024, 3), dtype=np.uint8), (0, 0), 5, (0, 0, 1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={5: 7}), \
                patch('macroflow.input.wininput.get_window_info', return_value=SimpleNamespace(
                    class_name='ApolloRuntimeContentWindow', window_rect=frame[3])):
            cleanup._dismiss_common_panel(entry, frame, recovery, threading.Event(), equipment=True)
        self.assertEqual(entry._click.call_args.args[1], {'center_x': 560, 'center_y': 431})

    def test_reused_handle_cannot_receive_common_or_equipment_click(self):
        frame = (np.zeros((650, 1024, 3), dtype=np.uint8), (0, 0), 5, (0, 0, 1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), desktop=None)
        for equipment in (False, True):
            for windows, class_name in (({}, 'ApolloRuntimeContentWindow'), ({5: 7}, 'OtherWindow')):
                with self.subTest(equipment=equipment, windows=windows, class_name=class_name), \
                        patch('macroflow.execution.adventure_recovery._windows_for', return_value=windows), \
                        patch('macroflow.input.wininput.get_window_info', return_value=SimpleNamespace(
                            class_name=class_name, window_rect=frame[3])):
                    entry = Mock()
                    with self.assertRaisesRegex(RuntimeError, '窗口已变化'):
                        cleanup._dismiss_common_panel(entry, frame, recovery, threading.Event(), equipment=equipment)
                    entry._click.assert_not_called()


if __name__ == '__main__':
    unittest.main()
