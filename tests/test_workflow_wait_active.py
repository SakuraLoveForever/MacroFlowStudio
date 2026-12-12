import threading
import time
import unittest
from types import SimpleNamespace

from macroflow.services.workflow import _wait_active


class WaitActiveTests(unittest.TestCase):
    def make_playback(self):
        player = SimpleNamespace(
            wait_while_paused=lambda: None,
            stop_event=threading.Event(),
            on_guard_poll=None,
        )
        return SimpleNamespace(player=player)

    def test_the_wait_takes_the_time_it_was_asked_for(self):
        # 每片固定睡 0.1 秒再加轮询开销，按片数扣减会越等越久。
        playback = self.make_playback()
        started = time.perf_counter()
        _wait_active(playback, 1.0)
        elapsed = time.perf_counter() - started
        self.assertGreaterEqual(elapsed, 0.99)
        self.assertLess(elapsed, 1.05)


if __name__ == "__main__":
    unittest.main()
