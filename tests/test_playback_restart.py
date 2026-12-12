"""停止后再运行：上一次的 stop 不能把新一轮立刻打成“已停止”。"""
import time
import unittest
from unittest.mock import patch

from macroflow.core.models import MacroScript, Workflow
from macroflow.services.playback import PlaybackService


def _workflow(name="t", repeats=2):
    return Workflow(name=name, steps=[
        {"kind": "module", "action": {"type": "delay", "ms": 20}, "repeats": repeats},
    ])


class PlaybackRestartTests(unittest.TestCase):
    def test_stopping_standalone_script_reports_cancelled_instead_of_completed(self):
        events = []

        def on_event(event):
            if event["kind"] == "action_started":
                service.stop()
            elif event["kind"] == "finished":
                events.append(event)

        service = PlaybackService(on_event=on_event)
        script = MacroScript(name="停止", actions=[{"type": "delay", "ms": 500}])
        try:
            self.assertTrue(service.start_script(script))
            self.assertTrue(service.wait(5))
            self.assertEqual([(event["ok"], event["detail"]) for event in events],
                             [(False, "执行已停止")])
            self.assertFalse(service.succeeded())
        finally:
            service.shutdown()

    def test_stop_then_start_runs_again(self):
        events = []
        service = PlaybackService(on_event=lambda event: events.append(dict(event)))
        try:
            self.assertTrue(service.start_workflow(_workflow("first", 50)))
            time.sleep(0.05)
            service.stop(wait=True)
            # 停止事件也会落进 events；等「第一轮已停止」收尾完再清，否则
            # 刚清完就被它追加，断言拿到的是上一轮的 finished。
            deadline = time.time() + 5
            while not any(event["kind"] == "finished" for event in events):
                self.assertLess(time.time(), deadline, "第一轮没有收尾")
                time.sleep(0.01)
            events.clear()
            self.assertTrue(service.start_workflow(_workflow("second", 2)))
            # 首次跑工作流要先建页面库（84 张整屏特征，本机 4 秒以上），
            # 固定的 5 秒等待会在它还没收尾时就断言。
            self.assertTrue(service.wait(60), "第二轮没有在 60 秒内收尾")
        finally:
            service.shutdown()
        finished = [event for event in events if event["kind"] == "finished"]
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0]["ok"], finished[0].get("detail"))


    def test_finished_comes_after_the_display_lock_is_released(self):
        # 插件执行与看门狗恢复重启都在 wait() 之后立刻继续干活：结束事件必须
        # 等这一轮的焦点/输入锁放掉之后才发出，否则监听者会拿还没收尾的
        # 播放器接着跑下一轮。
        seen = []

        def on_event(event):
            if event["kind"] == "finished":
                seen.append(service._focus_entered)
                finished.set()

        import threading
        finished = threading.Event()
        service = PlaybackService(on_event=on_event)
        try:
            self.assertTrue(service.play_actions([{"type": "delay", "ms": 5}]))
            self.assertTrue(service.wait(5))
            time.sleep(0.05)
        finally:
            service.shutdown()
        self.assertEqual(seen, [False])  # 结束事件里焦点已经放掉

    def test_only_the_last_run_is_marked_as_the_end_of_the_round(self):
        # 分段执行一圈发一次 finished（脚本自己 play 一遍，不带 repeats），
        # 插件靠 last_run 判断这一轮到底结束了没有，不能见 finished 就撤。
        from macroflow.core.models import MacroScript

        events = []
        service = PlaybackService(on_event=lambda event: events.append(dict(event)))
        script = MacroScript(name="分段", actions=[
            {"type": "delay", "ms": 5}, {"type": "delay", "ms": 5},
        ])
        try:
            self.assertTrue(service.start_script(
                script, segment=(0, 1), segment_repeats=3))
            self.assertTrue(service.wait(10))
            time.sleep(0.05)
            self.assertEqual((service._round_runs, service._round_run), (3, 3))
        finally:
            service.shutdown()
        finished = [event for event in events if event["kind"] == "finished"]
        self.assertEqual(len(finished), 1)
        # 分段圈数由 start_script 自己循环，只有最后一遍收尾时才算这一轮结束。
        self.assertTrue(finished[0]["last_run"])
        self.assertEqual(
            [event["text"] for event in events
             if event["kind"] == "status" and event["text"].startswith("动作")].count("动作 2/2"),
            3,
            "三圈都要跑完",
        )

    def test_plugin_actions_inside_a_run_count_as_their_own_round(self):
        # 定时插件在工作流/脚本中途跑的那一块也发 finished。若轮次计数还留着
        # 宿主那一轮的（_round_run 追不上 _round_runs），这块会被当成中途结束，
        # 定时插件在自己的动作里被撤掉。
        events = []
        service = PlaybackService(on_event=lambda event: events.append(dict(event)))
        try:
            service._round_runs, service._round_run = 3, 1
            self.assertTrue(service.play_actions([{"type": "delay", "ms": 5}]))
            self.assertTrue(service.succeeded())
            # 插件块跑完不改宿主的轮次计数（还停在 3 圈里的第 1 圈）。
            self.assertEqual((service._round_runs, service._round_run), (3, 1))
        finally:
            service.shutdown()
        finished = [event for event in events if event["kind"] == "finished"]
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0]["last_run"])

    def test_wait_returns_when_another_task_takes_over(self):
        # 定时插件执行线程在 play_actions 之后调 wait() 等自己那一轮结束。
        # 若期间用户又点了运行，_start 会 clear 掉 _finished，插件线程就
        # 一直在等别人的那一轮，插件永远停在 running，之后不会再触发。
        import threading
        service = PlaybackService(on_event=lambda event: None)
        try:
            self.assertTrue(service.play_actions([{"type": "delay", "ms": 2000}]))
            waiter = threading.Thread(target=service.wait, args=(30,))
            waiter.start()
            time.sleep(0.05)
            service.stop(wait=True)
            self.assertTrue(service.start_workflow(_workflow("takeover", 20)))
            waiter.join(5)
            self.assertFalse(waiter.is_alive(), "被接管后 wait() 仍在等别人的那一轮")
        finally:
            service.shutdown()


if __name__ == "__main__":
    unittest.main()
