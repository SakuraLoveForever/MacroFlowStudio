"""Background loading-label evidence from bound game windows."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from macroflow.core.image_match import load_image
from macroflow.core.models import Workflow
from macroflow.execution import game_network_watch as network
from macroflow.execution.adventure_network_error import resource_loading_visible
from macroflow.execution.game_network_watch import GameNetworkReplayRequested
from macroflow.execution.player import PlaybackStopped
from macroflow.services import workflow
from macroflow.services.playback import PlaybackService
from tests import test_game_network_watch


def loading_frame():
    asset = Path(__file__).parents[1] / 'src/macroflow/ui/assets/game/resource_loading_label.png'
    label = load_image(asset)
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    image[396:420, 912:988] = label
    return image


class ResourceLoadingDetectionTests(unittest.TestCase):
    def test_original_and_small_resized_game_frames(self):
        image = loading_frame()
        for crop in (image, image[100:980, 120:1800]):
            for scale in (.5, 2 / 3, .75, 1.0, 1.25, 1.5, 2.0):
                with self.subTest(width=crop.shape[1], scale=scale):
                    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
                    frame = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=interpolation)
                    self.assertTrue(resource_loading_visible(frame))

    def test_blank_or_different_text_does_not_match(self):
        image = loading_frame()
        label = image[396:420, 912:988].copy()
        image[396:420, 912:988] = np.roll(label, 38, axis=1)
        for frame in (None, np.zeros_like(image), image):
            self.assertFalse(resource_loading_visible(frame))


class ResourceLoadingWatchTests(unittest.TestCase):
    def setUp(self):
        test_game_network_watch.GameNetworkWatchTests.setUp(self)
        self.detector.return_value = False
        self.frame = loading_frame()
        self.watch.entry._capture.return_value = (self.frame, (0, 0), 42)
        self.find_battle = self.enterContext(
            patch.object(network.AdventureBattleExit, 'find_battle', return_value=None))

    def test_ten_seconds_of_bound_air_loading_replays_row_one_at_checkpoint(self):
        for now in range(10):
            self.watch.tick(now)
            self.assertFalse(self.watch.failure)
        self.watch.tick(9.99)
        self.assertFalse(self.watch.failure)
        self.watch.tick(10)
        self.player.on_restart_workflow_request.assert_not_called()
        with self.assertRaises(GameNetworkReplayRequested) as replay:
            self.watch.checkpoint()
        self.assertIn('正在加载资源', replay.exception.reason)
        action = self.player.on_restart_workflow_request.call_args.args[0]
        self.assertEqual(action['restart_workflow_target_row'], 1)
        self.assertTrue(action['restart_workflow_restore_repeats'])
        self.assertEqual(action['trigger_module'], '正在加载资源')

    def test_evidence_restarts_after_unreadable_frame_or_a_different_window(self):
        for interruption in (None, (self.frame, (0, 0), 47), (np.zeros_like(self.frame), (0, 0), 42)):
            with self.subTest(interruption=type(interruption)):
                self.watch.reset()
                self.watch.bind(self.recovery)
                self.watch.entry._capture.return_value = (self.frame, (0, 0), 42)
                for now in range(7):
                    self.watch.tick(now)
                self.watch.entry._capture.return_value = interruption
                self.watch.tick(7)
                self.watch.entry._capture.return_value = (self.frame, (0, 0), 42)
                for now in range(8, 18):
                    self.watch.tick(now)
                    self.assertFalse(self.watch.failure)
                self.watch.tick(18)
                self.assertIn('正在加载资源', self.watch.failure)

    def test_native_host_cannot_extend_loading_evidence_from_air(self):
        for now in range(7):
            self.watch.tick(now)
        self.watch.entry._capture.return_value = None
        self.watch._capture_client.return_value = (self.frame, 42)
        for now in range(7, 17):
            self.watch.tick(now)
            self.assertFalse(self.watch.failure)
        self.watch.tick(17)
        self.assertIn('正在加载资源', self.watch.failure)

    def test_owned_battle_invalidates_stale_lobby_loading_pixels(self):
        for now in range(7):
            self.watch.tick(now)
        self.find_battle.return_value = 97
        for now in range(7, 20):
            self.watch.tick(now)
            self.assertFalse(self.watch.failure)
        self.find_battle.return_value = None
        self.watch.tick(20)
        self.assertFalse(self.watch.failure)

    def test_pause_clears_evidence_even_if_checkpoint_already_read_pause_total(self):
        for now in range(7):
            self.watch.tick(now)
        self.player._total_pause_seconds += 4
        self.watch.checkpoint()
        for now in range(10, 20):
            self.watch.tick(now)
            self.assertFalse(self.watch.failure)
        self.watch.tick(20)
        self.assertIn('正在加载资源', self.watch.failure)

    def test_sparse_samples_do_not_prove_continuous_loading(self):
        self.watch.tick(0)
        self.watch.tick(10)
        self.assertFalse(self.watch.failure)

    def test_manual_stop_wins_after_ten_seconds_have_been_confirmed(self):
        for now in range(11):
            self.watch.tick(now)
        self.assertIn('正在加载资源', self.watch.failure)
        self.player.stop_event.set()
        with self.assertRaises(PlaybackStopped) as stopped:
            self.watch.checkpoint()
        self.assertNotIsInstance(stopped.exception, GameNetworkReplayRequested)
        self.player.on_restart_workflow_request.assert_not_called()

    def test_plugin_wait_replays_the_first_row(self):
        playback = PlaybackService()
        workflow_plan = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'lobby_adventure_open', 'repeats': 1},
        ])
        recovery = SimpleNamespace(client=self.recovery.client, lobby=self.recovery.lobby,
                                   desktop=None, platform_supported=True)
        rows = Mock(return_value=True)
        events = []
        playback.on_event = events.append

        def plugin(_kind, *, wait, **_kwargs):
            watch = network._active.get()
            network.publish_game_binding(recovery)
            self.assertTrue(wait(0))
            for now in range(11):
                watch.tick(now)
            self.assertFalse(wait(0))
            return False

        def first_row(*args):
            if rows.call_count:
                playback.player.stop_event.set()
            return rows(*args)

        with (patch.object(workflow, '_run_module_step', side_effect=first_row),
              patch.object(workflow, 'run_background_game_action', side_effect=plugin),
              patch.object(workflow, 'get_plugin_settings', return_value={}),
              patch.object(network.GameNetworkWatch, '_run'),
              patch.object(network.GameNetworkWatch, '_capture_client', return_value=None),
              patch('macroflow.execution.adventure_entry.AdventureEntry._capture',
                    return_value=(self.frame, (0, 0), 42))):
            workflow.run_workflow(playback, workflow_plan, include_global_modules=False)
        self.assertEqual(rows.call_count, 2)
        self.assertTrue(any('正在加载资源' in event.get('text', '') for event in events))


if __name__ == '__main__':
    unittest.main()
