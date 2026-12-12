"""Cancellation while loading page features must precede any screenshot."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.core.page_state import PageMatcher
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped


class PageWarmCancellationTests(unittest.TestCase):
    def test_stop_during_first_feature_skips_remaining_library_and_capture(self):
        player = MacroPlayer()
        matcher = PageMatcher(Path('unused-test-library'))
        player._page_matcher_cache = matcher
        player._status = Mock()
        tracker = player._page_tracker_cache = Mock()

        def feature(_path):
            player.stop_event.set()
            return object()

        with patch.object(matcher, 'page_paths', return_value={'a': Path('a.png'), 'b': Path('b.png')}), \
                patch.object(matcher, '_feature', side_effect=feature) as load, \
                self.assertRaises(PlaybackStopped):
            player._track_page()
        self.assertEqual(load.call_count, 1)
        tracker.poll.assert_not_called()
