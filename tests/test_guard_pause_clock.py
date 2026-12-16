"""Guard and user-pause intervals share one clock and exclude their union once."""
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped


class GuardPauseClockTests(unittest.TestCase):
    def exercise(self, events, expected_guard, *, pause_before=None, resume_after=None, failure=None):
        now = [-2.]
        player = MacroPlayer(guard_settle_ms=0)
        player.on_guard_poll = Mock(side_effect=[{'guard_key': 'reward'}, None])
        with patch('time.perf_counter', side_effect=lambda: now[0]), \
                patch('time.monotonic', side_effect=lambda: now[0]):
            if pause_before is not None:
                now[0] = pause_before
                player.pause()
            now[0] = 0.
            def handle(_hit):
                for at, action in events:
                    now[0] = at
                    getattr(player, action)()
                now[0] = 1.
                if failure is not None:
                    raise failure
            player.handle_guard_hit = handle
            if failure is not None:
                with self.assertRaises(type(failure)):
                    player._poll_guards()
            else:
                self.assertTrue(player._poll_guards())
            self.assertAlmostEqual(player._guard_handling_seconds, expected_guard)
            if resume_after is not None:
                self.assertTrue(player.paused)
                now[0] = resume_after
                player.resume()
            self.assertAlmostEqual(player._guard_handling_seconds, expected_guard)
            return player, now[0]

    def test_pause_union_matrix_including_ongoing_pauses_at_both_boundaries(self):
        cases = [
            ('no pause', [], 1., None, None),
            ('completed inside', [(.25, 'pause'), (.75, 'resume')], .5, None, None),
            ('started before', [(.25, 'resume')], .75, -1., None),
            ('ends after', [(.25, 'pause')], .25, None, 10.),
            ('whole handler paused', [], 0., -1., 10.),
            ('multiple, ongoing last', [(.1, 'pause'), (.2, 'resume'), (.7, 'pause')], .6, None, 10.),
        ]
        for label, events, expected, before, after in cases:
            with self.subTest(label=label):
                self.exercise(events, expected, pause_before=before, resume_after=after)

    def test_exception_and_cancellation_keep_the_same_pause_union(self):
        for failure in (RuntimeError('handler failed'), PlaybackStopped()):
            with self.subTest(failure=type(failure).__name__):
                player, now = self.exercise([(.25, 'pause')], .25, resume_after=10., failure=failure)
                self.assertAlmostEqual(player._total_pause_seconds + player._guard_handling_seconds, now)

    def test_real_settlement_with_pause_ending_later_excludes_exactly_ten_seconds(self):
        player = MacroPlayer(guard_settle_ms=1000)
        now = [0.]
        player.on_guard_poll = Mock(side_effect=[{'guard_key': 'reward'}, None])
        def wait(_seconds):
            now[0] = .25
            player.pause()
            now[0] = 1.
            return False
        with patch('time.perf_counter', side_effect=lambda: now[0]), \
                patch('time.monotonic', side_effect=lambda: now[0]), \
                patch.object(player.stop_event, 'wait', side_effect=wait):
            self.assertTrue(player._poll_guards())
            self.assertAlmostEqual(player._guard_handling_seconds, .25)
            now[0] = 10.
            player.resume()
            self.assertAlmostEqual(player._total_pause_seconds + player._guard_handling_seconds, 10.)

    def test_plugin_clock_includes_an_ongoing_pause_before_handler_resume(self):
        from macroflow.services.playback import PlaybackService
        from macroflow.services import workflow
        playback = PlaybackService()
        player = playback.player
        player.guard_settle_ms = 0
        now = [0.]
        player.on_guard_poll = Mock(side_effect=[{'guard_key': 'reward'}, None])
        def handle(_hit):
            now[0] = .25
            player.pause()
            now[0] = 1.
        player.handle_guard_hit = handle
        def operation(_kind, **options):
            self.assertTrue(options['wait'](0))
            self.assertTrue(player.paused)
            self.assertAlmostEqual(options['paused_seconds'](), 1.)
            now[0] = 10.
            player.resume()
            self.assertAlmostEqual(options['paused_seconds'](), 10.)
            return True
        with patch('time.perf_counter', side_effect=lambda: now[0]), \
                patch('time.monotonic', side_effect=lambda: now[0]), \
                patch.object(workflow, 'get_plugin_settings', return_value={'wait_timeout_seconds': 60}), \
                patch.object(workflow, '_wait_active'), \
                patch.object(workflow, 'run_background_game_action', side_effect=operation):
            self.assertTrue(workflow._dispatch_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, None, 0))
