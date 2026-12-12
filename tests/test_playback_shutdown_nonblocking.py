"""App teardown cancels workers without joining them on the Qt thread."""
import unittest
from unittest.mock import Mock

from macroflow.services.playback import PlaybackService


class PlaybackShutdownTests(unittest.TestCase):
    def test_nonblocking_shutdown_still_cancels_player_and_marks_finished(self):
        service = PlaybackService()
        service._thread = Mock()
        service.shutdown(wait=False)
        self.assertTrue(service.player.stop_event.is_set())
        self.assertTrue(service._finished.is_set())
        service._thread.join.assert_not_called()


if __name__ == '__main__':
    unittest.main()
