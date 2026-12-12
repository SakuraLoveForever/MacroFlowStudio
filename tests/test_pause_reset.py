"""停止时正在暂停：新一轮的暂停计时不能沿用上一轮的起点。"""
import time
import unittest

from macroflow.execution.player import MacroPlayer


class PauseResetTests(unittest.TestCase):
    def test_stale_pause_start_does_not_leak_into_next_run(self):
        player = MacroPlayer()
        player.pause()
        time.sleep(0.2)
        player.stop()
        # stop() 会放行暂停等待（_resume_event.set()），所以这里已经不是暂停态，
        # 但暂停起点仍停在旧值上，必须由 reset() 清掉。
        self.assertFalse(player.paused)
        self.assertIsNotNone(player._pause_started_at)
        player.reset()
        self.assertIsNone(player._pause_started_at)

    def test_resume_after_reset_adds_no_pause_credit(self):
        player = MacroPlayer()
        player.pause()
        time.sleep(0.2)
        player.stop()
        player.reset()
        before = player._total_pause_seconds
        player.resume()
        # 上一轮那次暂停本来就在累计值里；reset 后再 resume 不该重复记账。
        self.assertLess(time.perf_counter(), 1e18)
        self.assertEqual(player._total_pause_seconds, before)
        self.assertFalse(player.paused)


class LongWaitInterruptTests(unittest.TestCase):
    """长延时切片里每片末尾都要扫一遍停止标记：F12 不能等整段延时跑完。"""

    def test_a_stop_lands_within_one_slice(self):
        import threading

        player = MacroPlayer()
        # 页面库预加载（84 张特征约 2 秒）会淹没计时差，量到的就不是停止延迟
        # 本身了。这里换掉 _track_page，只量切片与停止路径。
        player._track_page = lambda: None
        thread = threading.Thread(
            target=lambda: self._play(player, [{"type": "delay", "ms": 5000}]),
            daemon=True,
        )
        thread.start()
        time.sleep(0.5)
        started = time.perf_counter()
        player.stop()
        thread.join(3)
        self.assertFalse(thread.is_alive(), "停止请求没能打断长延时")
        self.assertLess(time.perf_counter() - started, 1.0)

    @staticmethod
    def _play(player, actions):
        try:
            player.play(actions, hwnd=None)
        except Exception:
            pass


class StoppedWhilePausedTests(unittest.TestCase):
    """暂停中结束的一轮不能把暂停状态留给下一轮。"""

    def test_a_new_round_starts_unpaused(self):
        player = MacroPlayer()
        player.pause()
        # 播放线程此刻还挂在 wait_while_paused 里时被人按了 F12：stop() 之外
        # 的路径（例如新一轮只调 reset()）不会碰 _resume_event。
        player.reset()
        self.assertFalse(player.paused)
        # 新一轮的第一步能过暂停门，不会原地挂到用户再按一次暂停/继续。
        self.assertEqual(player.wait_while_paused(), 0.0)


if __name__ == "__main__":
    unittest.main()
