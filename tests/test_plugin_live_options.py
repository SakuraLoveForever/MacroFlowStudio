"""Changing a running background plugin's saved timeout affects its active wait."""
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.background_game_actions import run_background_game_action


class LivePluginOptionsTests(unittest.TestCase):
    def test_shorter_timeout_applies_while_waiting_for_lobby(self):
        clock = [0.0]
        options = {'wait_timeout_seconds': 30, 'block_until_success': False}
        def wait(seconds):
            clock[0] += seconds
            if clock[0] >= .25:
                options['wait_timeout_seconds'] = 1
            return True
        progress = Mock()
        with patch('macroflow.execution.background_game_actions.time.monotonic', side_effect=lambda: clock[0]), \
                patch('macroflow.execution.background_game_actions.game_processes', return_value=[]):
            run_background_game_action('lobby_adventure_open', stopped=lambda: False,
                                       wait=wait, progress=progress,
                                       runtime_options=lambda: options)
        self.assertLessEqual(clock[0], 1)
        self.assertIn('1 秒', str(progress.call_args))


if __name__ == '__main__':
    unittest.main()
