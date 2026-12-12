import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from macroflow.execution.flash_crash import flash_crash_visible
from tests import test_game_network_watch


class FlashCrashDetectionTests(unittest.TestCase):
    def frame(self, *, header=True, retry=True, misplaced=False):
        root = Path(__file__).parents[1] / 'src/macroflow/ui/assets/game'
        image = np.zeros((1608, 2516, 3), dtype=np.uint8)
        for name, enabled, x, y in [('flash_crash_header.png', header, 748, 34),
                                    ('flash_crash_retry.png', retry, 1040 + (200 if misplaced else 0), 982)]:
            if enabled:
                tile = cv2.imdecode(np.fromfile(str(root / name), dtype=np.uint8), cv2.IMREAD_COLOR)
                image[y:y + tile.shape[0], x:x + tile.shape[1]] = tile
        return image

    def test_requires_both_supplied_features_in_their_relative_positions(self):
        self.assertTrue(flash_crash_visible(self.frame()))
        for image in (self.frame(retry=False), self.frame(header=False), self.frame(misplaced=True),
                      np.zeros((1080, 1920, 3), dtype=np.uint8)):
            self.assertFalse(flash_crash_visible(image))

    def test_resized_crash_page_retains_detection(self):
        image = self.frame()
        for scale in (.5, .75):
            self.assertTrue(flash_crash_visible(cv2.resize(image, None, fx=scale, fy=scale)))


class FlashCrashWatchTests(unittest.TestCase):
    setUp = test_game_network_watch.GameNetworkWatchTests.setUp

    def test_live_pid_and_tcp_do_not_hide_continuous_native_flash_crash(self):
        self.detector.return_value = False
        self.watch._capture_client = Mock(return_value=(FlashCrashDetectionTests().frame(), 20))
        self.watch.tick(0)
        self.watch.tick(2.99)
        self.assertFalse(self.watch.failure)
        self.watch.tick(3)
        self.assertIn('Flash', self.watch.failure)

    def test_missing_native_frame_interrupts_crash_evidence(self):
        self.detector.return_value = False
        self.watch._capture_client = Mock(return_value=(FlashCrashDetectionTests().frame(), 20))
        self.watch.tick(0)
        self.watch._capture_client.return_value = None
        self.watch.tick(2)
        self.watch._capture_client.return_value = (FlashCrashDetectionTests().frame(), 20)
        self.watch.tick(3)
        self.assertFalse(self.watch.failure)
        self.watch.tick(6)
        self.assertIn('Flash', self.watch.failure)

    def test_f12_during_native_capture_skips_recognition_and_air_capture(self):
        def capture(*_):
            self.player.stop_event.set()
            return FlashCrashDetectionTests().frame(), 20
        self.watch._capture_client = capture
        self.watch.tick(0)
        self.watch.entry._capture.assert_not_called()
        self.assertFalse(self.watch.failure)

    def test_native_capture_requires_bound_client_path_and_root_class(self):
        from types import SimpleNamespace
        from macroflow.execution.game_network_watch import GameNetworkWatch
        binding = self.watch.binding
        binding.client.exe.return_value = 'E:/Game/MicroClient.exe'
        info = SimpleNamespace(class_name='SSJJ_MainWnd', process_path='E:/Other/MicroClient.exe',
                               client_size=(1920, 1080))
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={20: 2}), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=20), \
                patch('macroflow.input.wininput.get_window_info', return_value=info), \
                patch('macroflow.execution.adventure_entry.background_frame', return_value='native') as capture:
            self.assertIsNone(GameNetworkWatch._capture_client(self.watch, binding, lambda: False))
            capture.assert_not_called()
            info.process_path = binding.client.exe.return_value
            self.assertEqual(GameNetworkWatch._capture_client(self.watch, binding, lambda: False), ('native', 20))
            capture.assert_called_once_with(20, 1920, 1080)


if __name__ == '__main__':
    unittest.main()
