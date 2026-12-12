"""定时插件要能真的插进正在跑的脚本里。

长延时、重复间隔这些「等一会儿」原来只在行与行之间检查暂停，插件的条件即使
早就满足，也要等到当前这一行跑完才轮到它。播放器现在在这些等待的末尾停一下
（``BETWEEN_ACTIONS_PAUSE_MS``），播放服务把这段停顿换成一次插件唤醒。
"""
import threading
import time
import unittest
from types import SimpleNamespace

from tests.helpers.core import add_src_to_path


class BetweenActionsPauseTests(unittest.TestCase):
    def test_between_actions_callback_runs_once_per_boundary(self):
        from macroflow.services.playback import PlaybackService

        service = PlaybackService()
        service.player.running = True
        seen = []

        service.set_between_actions(lambda: seen.append(1))
        service.player._between_actions()
        service.player._between_actions()
        self.assertEqual(seen, [1, 1])

    def test_a_paused_boundary_does_not_wait_for_a_plugin_block(self):
        from macroflow.services.playback import PlaybackService

        service = PlaybackService()
        service.player.running = True
        service.player.pause()
        # 暂停时扫描回调会被插件服务的暂停判断挡回去，不会起插件线程；
        # 边界若照等 _finished，就要一直等到用户点继续。
        started = time.monotonic()
        service.set_between_actions(lambda: None)
        service.player._between_actions()
        self.assertLess(time.monotonic() - started, 0.5)

    def test_no_sweep_while_guards_are_paused(self):
        from macroflow.services.playback import PlaybackService

        service = PlaybackService()
        service.player.running = True
        calls = []
        service._guard_service = SimpleNamespace(paused=True)
        service.set_between_actions(lambda: calls.append(1))
        service.player._between_actions()
        self.assertEqual(calls, [])
        service._guard_service.paused = False
        service.player._between_actions()
        self.assertEqual(calls, [1])

    def test_sweep_is_skipped_while_a_sweep_is_already_running(self):
        from macroflow.services.playback import PlaybackService

        service = PlaybackService()
        service.player.running = True
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def sweep():
            calls.append(1)
            entered.set()
            release.wait(2)

        service.set_between_actions(sweep)
        worker = threading.Thread(target=service.player._between_actions)
        worker.start()
        self.assertTrue(entered.wait(2))
        service.player._between_actions()
        release.set()
        worker.join(2)
        self.assertEqual(calls, [1])
        self.assertFalse(service.player.paused)


class IntervalWakeTests(unittest.TestCase):
    def make_service(self):
        from macroflow.services.interval_plugins import IntervalPluginService

        self.now = 0.0
        self.busy = False
        service = IntervalPluginService(
            {},
            save_settings=lambda: None,
            recognize=lambda condition: True,
            perform=lambda actions, label: True,
            busy=lambda: self.busy,
            on_log=lambda text: None,
        )
        service.on_state = lambda: None
        from macroflow.execution.interval_plugin import IntervalConditionPlugin

        plugin = IntervalConditionPlugin(clock=lambda: self.now)
        plugin.configure({'enabled': True, 'interval_ms': 1000,
                          'condition': {'module_ref': True, 'module_key': 'image'},
                          'actions': [{'type': 'notice', 'text': 'test'}]})
        plugin.arm()
        plugin.next_check = 0.0
        service._plugins = [plugin]
        return service, plugin

    def test_wake_runs_even_though_the_runner_still_counts_as_busy(self):
        # 这一轮的播放线程还活着，busy() 一直是 True；边界唤醒正是它松手的瞬间。
        service, plugin = self.make_service()
        self.busy = True
        started = []
        service._spawn = lambda plugin, claimed: started.append(claimed)
        service.wake()
        self.assertEqual(len(started), 1)

    def test_wake_stands_down_while_paused(self):
        # 插件抢到播放器后那块 play_actions 会 resume()：暂停中唤醒等于把
        # 用户按下的暂停解掉。
        service, _plugin = self.make_service()
        started = []
        service._spawn = lambda plugin, claimed: started.append(claimed)
        service._paused = lambda: True
        service.wake()
        self.assertEqual(started, [])

    def test_monitor_sweep_still_stands_down_while_the_runner_is_busy(self):
        service, plugin = self.make_service()
        self.busy = True
        started = []
        service._spawn = lambda plugin, claimed: started.append(claimed)
        service._sweep()
        self.assertEqual(started, [])

    def test_wake_starts_a_due_plugin_once_the_runner_stands_aside(self):
        service, plugin = self.make_service()
        self.busy = False
        entered = threading.Event()

        def perform(actions, label):
            # 这一轮还没结束：插件执行期间仍然算忙。
            self.busy = True
            entered.set()
            return True

        service.perform = perform
        service.on_state = lambda: None
        service.wake()
        self.assertTrue(entered.wait(2), '插件没有被唤醒执行')
        self.busy = False


class PluginBlockBoundaryTests(unittest.TestCase):
    """宿主在自己的动作边界内完成插件，不等待宿主结束事件。"""

    def test_the_boundary_executes_its_plugin_synchronously(self):
        from macroflow.services.playback import PlaybackService

        service = PlaybackService()
        service.player.running = True
        order = []

        def sweep():
            order.append("block-start")
            order.append("block-run")

        service.set_between_actions(sweep)
        service.player._between_actions()
        order.append("boundary-done")
        self.assertEqual(order, ["block-start", "block-run", "boundary-done"])


class PausedWaitBoundaryTests(unittest.TestCase):
    """暂停越过片边界时不能碰边界钩子：到点插件会在那里抢走播放器。"""

    def test_a_long_wait_takes_the_time_it_was_asked_for(self):
        from macroflow.execution.player import MacroPlayer

        player = MacroPlayer()
        started = time.monotonic()
        player.play([{"type": "delay", "ms": 600}], hwnd=None)
        self.assertGreaterEqual(time.monotonic() - started, 0.55)

    def test_a_pause_during_a_long_wait_stays_out_of_the_middle(self):
        # 暂停期间长延时不许继续推进（否则记录下来的步间间隔会缩短），但边界
        # 钩子本身会响——那一行不执行了，轮到插件。
        from macroflow.execution.player import MacroPlayer

        player = MacroPlayer()
        # 首轮 play() 要加载整屏页面特征库（约 2 秒），它的请求比暂停线程的
        # 定时更长；完整的测试套里前面的用例已经把库缓存热了，固定 sleep 的
        # 暂停就会赶在 play() 真正开始之前落地，一片边界都轮不到。这里按墙钟
        # 等第一片边界出现再暂停。
        player._track_page = lambda: None
        boundaries = []
        player.on_between_actions = lambda: boundaries.append(time.monotonic())
        paused = threading.Event()
        released = threading.Event()

        def pause_after_a_slice():
            # 先让至少一片跑完，才能在暂停时看到「钩子响过、之后不再推进」。
            deadline = time.monotonic() + 5
            while not boundaries and time.monotonic() < deadline:
                time.sleep(0.01)
            player.pause()
            paused.set()
            released.wait(1.0)

        threading.Thread(target=pause_after_a_slice, daemon=True).start()
        runner = threading.Thread(
            target=lambda: player.play([{"type": "delay", "ms": 900}], hwnd=None),
            daemon=True,
        )
        runner.start()
        self.assertTrue(paused.wait(2), "暂停没有生效")
        # 等播放线程真的挂进 wait_while_paused，再看它是否还在推进：最后一次
        # 边界可能正好落在暂停生效的边沿上，给收尾一个宽限窗口。
        time.sleep(0.15)
        seen_while_paused = list(boundaries)
        time.sleep(0.3)
        self.assertEqual(boundaries, seen_while_paused, "暂停中长延时还在推进")
        self.assertGreaterEqual(len(boundaries), 1, "边界钩子应该已经响过")
        player.resume()
        released.set()
        runner.join(5)
        self.assertFalse(runner.is_alive(), "继续执行后没有跑完")


if __name__ == "__main__":
    unittest.main()
