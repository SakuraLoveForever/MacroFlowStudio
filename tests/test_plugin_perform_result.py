"""A plugin round only counts as done when the whole action list really ran."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.services.playback import PlaybackService
from macroflow.ui.qt.context import AppContext


def make_context(succeeded: bool = True):
    calls = []
    policy_logs = []

    def play_actions(payload, **kwargs):
        calls.append(("play", payload, kwargs.get("label")))
        return True

    def succeeded_call():
        calls.append(("succeeded",))
        return succeeded

    fake = SimpleNamespace(
        bound_hwnd=None,
        _workflow_run_options={},
        settings={"focus_mode_enabled": True},
        playback=SimpleNamespace(
            player=SimpleNamespace(),
            _lock=threading.RLock(), running=False, _thread=None,
            play_actions=play_actions, succeeded=succeeded_call,
            set_restart_handler=lambda callback: calls.append(("handler", callback)),
            # 插件块不动宿主那轮的脚本作用域，只把回调原样放回去。
            set_script_scope=lambda *args: calls.append(("scope", args)),
            set_script_guards=lambda *args: calls.append(("guards", args)),
        ),
        _plugin_round=False,
        _append_log=policy_logs.append,
        policy_logs=policy_logs,
    )
    fake._apply_background_policy = AppContext._apply_background_policy.__get__(fake)
    return fake, calls


class PluginPerformResultTests(unittest.TestCase):
    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    def test_rejected_plugin_cannot_change_the_active_plugin_or_host_scope(self):
        fake, calls = make_context()
        fake.playback.running = True
        fake._plugin_round = True
        self.assertFalse(self.perform(fake, [{'type': 'notice', 'text': 'late'}]))
        self.assertTrue(fake._plugin_round)
        self.assertEqual(calls, [])

    def perform(self, fake, actions, label="定时检查"):
        return AppContext._perform_plugin_actions(fake, actions, label)

    def test_finished_round_reports_success(self):
        fake, calls = make_context(succeeded=True)
        self.assertTrue(self.perform(fake, [{"type": "notice", "text": "hi"}]))
        # 插件这一轮不是工作流：先撤掉可能残留的启动回调，再播放，再判结果。
        self.assertEqual(
            [call[0] for call in calls],
            ["handler", "scope", "guards", "play", "succeeded", "scope", "guards"],
        )
        self.assertIsNone(calls[0][1])
        self.assertIs(fake.playback.player._background_no_focus, True)
        self.assertEqual(len(fake.policy_logs), 1)
        self.focus_protection.assert_called_once_with(False)

    def test_plugin_round_leaves_a_workflow_restart_hook_alone(self):
        # 工作流正在跑的时候插件不会被派活；真到了这儿也不能把它的接管者撤掉。
        fake, calls = make_context(succeeded=True)
        fake._workflow_run_options = {"test_mode": False}
        self.assertTrue(self.perform(fake, [{"type": "notice", "text": "hi"}]))
        self.assertEqual(
            [call[0] for call in calls],
            ["scope", "guards", "play", "succeeded", "scope", "guards"],
        )
        # 放回去的是原来那一对回调（这里是空的），不是插件块自己的。
        self.assertEqual(calls[0][1], (None, None))

    def test_interrupted_round_is_not_success(self):
        # 被杀掉或被别的任务接管：动作没跑完，不能算成功。
        fake, _ = make_context(succeeded=False)
        self.assertFalse(self.perform(fake, [{"type": "notice", "text": "hi"}]))

    def test_empty_or_busy_round_reports_failure(self):
        fake, calls = make_context(succeeded=True)
        self.assertFalse(self.perform(fake, []))
        self.assertFalse(self.perform(fake, ["not a dict"]))
        self.assertEqual(calls, [])
        fake.playback.play_actions = lambda payload, **kwargs: False
        self.assertFalse(self.perform(fake, [{"type": "notice", "text": "hi"}]))


class PlaybackSucceededTests(unittest.TestCase):
    def run_job(self, job):
        service = PlaybackService()
        service._run_job(job)
        return service

    def test_clean_round_reports_success(self):
        service = self.run_job(lambda: {"ok": True})
        self.assertTrue(service.succeeded())
        self.assertIs(service.last_ok, True)

    def test_stopped_round_is_not_success_even_without_an_error(self):
        # PlaybackStopped 不写 last_error，只 set stop_event；旧判定会漏掉。
        from macroflow.execution.player import PlaybackStopped

        def job():
            raise PlaybackStopped()

        service = self.run_job(job)
        self.assertEqual(service.last_error, "")
        self.assertFalse(service.succeeded())

    def test_failed_job_is_not_success(self):
        service = self.run_job(lambda: {"ok": False, "detail": "步骤失败"})
        self.assertFalse(service.succeeded())

    def test_succeeded_waits_for_the_round_to_finish(self):
        service = PlaybackService()
        done = threading.Event()
        service._finished.clear()
        service._last_ok = True
        threading.Timer(0.05, lambda: (done.set(), service._finished.set())).start()
        self.assertTrue(service.succeeded())
        self.assertTrue(done.is_set())


if __name__ == "__main__":
    unittest.main()


class StaleStopFlagTests(unittest.TestCase):
    def test_a_ready_plugin_block_starts_after_the_previous_round_was_stopped(self):
        service = PlaybackService()
        service.set_between_actions(lambda: None)
        service.player.stop()
        self.assertTrue(service.player.stop_event.is_set())
        events = []
        service.on_event = lambda event: events.append(dict(event))
        started = service.play_actions([{"type": "delay", "ms": 1}], label="插件 · 试用")
        self.assertTrue(started, "停止过的一轮之后，插件块应该能正常开跑")
        self.assertTrue(service.succeeded())
        self.assertEqual([event["kind"] for event in events if event["kind"] == "finished"], ["finished"])
