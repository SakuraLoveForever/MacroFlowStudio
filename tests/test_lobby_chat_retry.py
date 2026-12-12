"""Exercise the real workflow replay with fake time and lobby windows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution import background_game_actions as actions
from macroflow.services import workflow
from macroflow.services.playback import PlaybackService


class LobbyChatRetryTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.stop_at = 25.0
        self.pause_for = 0.0
        self.captures = []
        self.clicks = []
        self.rows = []
        self.config = {'block_until_success': True, 'wait_timeout_seconds': 20}
        self.playback = PlaybackService()
        self.plan = Workflow(steps=[
            {'kind': 'module', 'label': 'first', 'repeats': 0, 'original_repeats': 1},
            {'kind': 'plugin', 'plugin': 'lobby_chat_collapse', 'repeats': 1},
            {'kind': 'module', 'label': 'next', 'repeats': 1},
        ])
        self.controller = Mock(status='等待后台画面')
        self.controller._capture.side_effect = self.capture
        self.controller._match.side_effect = lambda _, frame: {'center_x': frame, 'center_y': 2}
        self.controller._click.side_effect = self.click

        self.enterContext(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        self.enterContext(patch.object(actions, 'game_processes', return_value=[SimpleNamespace(pid=7)]))
        self.enterContext(patch.object(actions, 'AdventureRecovery', return_value=Mock(platform_supported=True)))
        self.enterContext(patch.object(actions, 'AdventureEntry', return_value=self.controller))
        self.expanded = self.enterContext(patch.object(actions, '_chat_panel_expanded', return_value=True))
        self.enterContext(patch.object(workflow, 'get_plugin_settings', return_value=self.config))
        self.enterContext(patch.object(workflow, '_wait_active', side_effect=self.wait))
        self.enterContext(patch.object(workflow, '_run_module_step', side_effect=self.run_row))

    def capture(self, *_args):
        self.captures.append(self.clock)
        return len(self.captures)

    def click(self, _name, hit, frame, _token):
        self.clicks.append((self.clock, hit['center_x'], frame))
        return True

    def wait(self, playback, seconds):
        if seconds <= 0:
            return
        self.clock += self.pause_for
        playback.player._total_pause_seconds += self.pause_for
        self.pause_for = 0.0
        self.clock = min(self.clock + seconds, self.stop_at)
        if self.clock >= self.stop_at:
            playback.player.stop_event.set()

    def run_row(self, playback, step, *_args):
        self.rows.append((step['label'], self.clock, step['repeats']))
        if step['label'] == 'first':
            playback.player.stop_event.set()
        return True

    def execute(self):
        return workflow.run_workflow(self.playback, self.plan, start_index=1, include_global_modules=False)

    def test_three_expanded_rechecks_replay_from_first_row_even_with_short_timeout(self):
        self.config.update(block_until_success=False, wait_timeout_seconds=1)
        self.execute()
        self.assertEqual(self.captures, [0, 3, 6, 9])
        self.assertEqual(self.clicks, [(0, 1, 1), (3, 2, 2), (6, 3, 3)])
        self.assertEqual(self.rows, [('first', 9, 1)])

    def test_second_click_closes_chat_and_advances_after_two_fresh_confirmations(self):
        self.expanded.side_effect = lambda *_: len(self.clicks) < 2
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.captures, [0, 3, 6, 7.5])
        self.assertEqual(self.clicks, [(0, 1, 1), (3, 2, 2)])
        self.assertEqual(self.rows, [('next', 7.5, 1)])

    def test_two_slow_collapsed_frames_confirm_the_final_click(self):
        def capture(*args):
            frame = self.capture(*args)
            if len(self.clicks) == 3:
                self.clock += 2
            return frame

        self.controller._capture.side_effect = capture
        self.expanded.side_effect = lambda *_: len(self.clicks) < 3
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.captures, [0, 3, 6, 9, 12.5])
        self.assertEqual(self.rows, [('next', 14.5, 1)])

    def test_blocking_workflow_restarts_if_final_check_cannot_get_a_frame(self):
        self.controller._capture.side_effect = lambda *args: (
            self.capture(*args) if len(self.clicks) < 3 else None)
        self.execute()
        self.assertEqual(self.clicks, [(0, 1, 1), (3, 2, 2), (6, 3, 3)])
        self.assertEqual(self.rows, [('first', 15, 1)])

    def test_retry_requires_known_expansion_and_a_current_chat_match(self):
        self.expanded.side_effect = [True, None, True, True, False, False]
        self.controller._match.side_effect = lambda _, frame: (
            None if frame == 3 else {'center_x': frame, 'center_y': 2})
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.captures, [0, 3, 4.5, 6, 9, 10.5])
        self.assertEqual(self.clicks, [(0, 1, 1), (6, 4, 4)])
        self.assertEqual(self.rows, [('next', 10.5, 1)])

    def test_stop_during_three_second_wait_prevents_recheck_and_replay(self):
        self.stop_at = 2
        self.assertFalse(self.execute()['ok'])
        self.assertEqual(self.captures, [0])
        self.assertEqual(self.clicks, [(0, 1, 1)])
        self.assertEqual(self.rows, [])

    def test_pause_time_does_not_count_toward_three_second_recheck(self):
        self.pause_for = 10
        self.execute()
        self.assertEqual(self.captures, [0, 13, 16, 19])
        self.assertEqual(self.clicks, [(0, 1, 1), (13, 2, 2), (16, 3, 3)])
        self.assertEqual(self.rows, [('first', 19, 1)])

    def test_finite_detection_timeout_skips_if_no_click_was_sent(self):
        self.config.update(block_until_success=False, wait_timeout_seconds=1)
        self.controller._match.return_value = None
        self.controller._match.side_effect = None
        self.assertTrue(self.execute()['ok'])
        self.assertEqual(self.clicks, [])
        self.assertEqual(self.rows, [('next', 1, 1)])
