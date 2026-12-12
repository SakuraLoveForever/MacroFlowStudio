"""快捷键脚本的收尾日志要区分完成、失败和被 F12 停掉。"""
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from hypothesis import given, settings, strategies as st

from macroflow.ui.qt.context import AppContext


def make_context(*, succeeded: bool, last_error: str = "", cancelled: bool = False,
                 recording: bool = False, focus: bool = False,
                 guard_active: bool = False):
    logs = []
    starts = []
    playback = SimpleNamespace(
        start_script=lambda *args, **kwargs: starts.append(args) or True,
        wait=lambda: None,
        succeeded=lambda: succeeded,
        last_error=last_error,
        focus_enabled=False,
        running=False,
        player=SimpleNamespace(),
    )
    fake = SimpleNamespace(
        bound_hwnd=None,
        settings={"focus_mode_enabled": focus},
        focus_guard=SimpleNamespace(active=guard_active),
        recording=SimpleNamespace(running=recording),
        hotkey_playback=playback,
        playback=SimpleNamespace(player=SimpleNamespace()),
        _hotkey_cancel=threading.Event(),
        _hotkey_lock=threading.Lock(),
        _hotkey_active=None,
        _hotkey_thread=None,
        _append_log=logs.append,
    )
    fake._apply_background_policy = AppContext._apply_background_policy.__get__(fake)
    if cancelled:
        fake._hotkey_cancel.set()
    fake.starts = starts
    return fake, logs


class HotkeyTriggerTests(unittest.TestCase):
    """活动项只在线程还活着时算数。"""

    def make_context(self):
        ctx = AppContext.__new__(AppContext)
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        ctx._hotkey_thread = dead
        ctx._hotkey_active = {"key": "K", "vk": 75}
        ctx._hotkey_cancel = threading.Event()
        ctx._hotkey_cancel.set()
        ctx._hotkey_lock = threading.Lock()
        ctx.logs = []
        ctx._append_log = ctx.logs.append
        ctx._stop_hotkey_script = lambda: ctx.logs.append("stopped")
        return ctx

    def test_stopping_the_hotkey_round_drops_its_script_scope(self):
        # 被 F12 打断的那一轮不会走到 finished 里的清场，作用域和守卫得在
        # 停止这一处一并撤掉，否则共享守卫还带着旧脚本的行号。
        ctx = self.make_context()
        calls = []
        ctx.hotkey_playback = SimpleNamespace(
            stop=lambda wait=True: calls.append("stop"),
            set_script_scope=lambda *a: calls.append(a),
            set_script_guards=lambda *a: calls.append(a),
        )
        AppContext._stop_hotkey_script(ctx)
        self.assertEqual(calls, ["stop", (None, None), (None, None)])
        self.assertTrue(ctx._hotkey_cancel.is_set())

    def test_a_finished_thread_is_not_treated_as_the_running_round(self):
        # 线程刚跑完还没收尾：_hotkey_active 还是上一轮的键，不能因此
        # 把新按下的同一个键当成「取消」，否则这一轮根本起不来。
        ctx = self.make_context()
        started = []
        with mock.patch("macroflow.ui.qt.context.threading.Thread") as thread_cls:
            thread_cls.return_value = SimpleNamespace(
                start=lambda: started.append(True), is_alive=lambda: False)
            AppContext._trigger_hotkey_script(ctx, {"key": "K", "vk": 75})
        self.assertEqual(started, [True])
        self.assertNotIn("stopped", ctx.logs)
        self.assertEqual(ctx._hotkey_active, {"key": "K", "vk": 75})
        self.assertFalse(ctx._hotkey_cancel.is_set())


class HotkeyScriptPauseTests(unittest.TestCase):
    """快捷键脚本跑在另一个播放器上：F8 也要能暂停/继续它。"""

    def make_context(self):
        from unittest import mock
        from macroflow.ui.qt.context import AppContext

        fake = AppContext.__new__(AppContext)
        fake.playback = mock.Mock(running=False)
        fake.hotkey_playback = mock.Mock(running=True)
        fake.playback.paused = fake.hotkey_playback.paused = False
        fake.interval_plugins = mock.Mock()
        fake.adventure_plugin = None
        fake.hotkey_map = {}
        fake._hotkey_pressed = set()
        fake.toggle_recording = mock.Mock()
        fake.recording = mock.Mock(running=False)
        return fake

    def test_f12_stops_the_main_round_before_the_hotkey_one(self):
        from unittest import mock
        from macroflow.ui.qt.context import AppContext

        fake = AppContext.__new__(AppContext)
        order = []
        fake.stop = lambda **_options: order.append("main")
        fake._stop_hotkey_script = lambda: order.append("hotkey")
        fake.recording = mock.Mock(running=False)
        fake.statusChanged = mock.Mock()
        fake._append_log = mock.Mock()
        AppContext.emergency_stop(fake)
        # 两个播放器共用一份输入锁，主播放器必须先开始收尾。
        self.assertEqual(order, ["main", "hotkey"])

    def test_f8_pauses_the_hotkey_round(self):
        from macroflow.ui.qt.context import AppContext, VK_F8

        fake = self.make_context()
        AppContext._on_hotkey_pressed(fake, VK_F8)
        fake.hotkey_playback.pause.assert_called_once_with()
        fake.toggle_recording.assert_not_called()


class HotkeyScriptResultTests(unittest.TestCase):
    script = SimpleNamespace(name="巡检", actions=[{"type": "delay", "ms": 1}])

    def setUp(self):
        self.focus_protection = self.enterContext(mock.patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(policies=st.lists(st.tuples(st.booleans(), st.booleans(), st.booleans()),
                             min_size=1, max_size=6),
           running=st.booleans(), requested_activation=st.booleans(),
           private_target=st.booleans())
    def test_background_policy_updates_both_players_on_every_settings_change(
            self, policies, running, requested_activation, private_target):
        fake, logs = make_context(succeeded=True)
        players = [SimpleNamespace(running=running,
                                   _foreground_activation_requested=requested_activation,
                                   _activate_target='unchanged', _private_execution=private_target)
                   for _ in range(2)]
        fake.playback.player, fake.hotkey_playback.player = players
        for private, no_focus, game in policies:
            fake.settings.update(background_private_desktop=private,
                                 background_no_focus=no_focus, game_windows_no_focus=game)
            self.focus_protection.reset_mock()
            logs.clear()
            fake._apply_background_policy()
            for player in players:
                self.assertIs(vars(player).get('_background_private_desktop'), private)
                self.assertIs(vars(player).get('_background_no_focus'), no_focus)
                self.assertIs(vars(player).get('_game_windows_no_focus'), game)
                self.assertIs(vars(player).get('_game_no_focus_target'), game)
                self.assertEqual(player._activate_target,
                                 requested_activation and not (no_focus or game)
                                 if running else 'unchanged')
            self.assertEqual(self.focus_protection.call_args_list,
                             [mock.call(game), mock.call(game)])
            self.assertEqual(len(logs), 2 if private and not private_target else 1)
            self.assertTrue(logs[-1].startswith('本次执行输入方式：'))

    def test_direct_python_binding_passes_the_current_entry_to_playback(self):
        fake, logs = make_context(succeeded=True)
        with TemporaryDirectory() as directory, \
                mock.patch("macroflow.ui.qt.context.keep_display_awake"), \
                mock.patch("macroflow.ui.qt.context.allow_display_sleep"):
            source = Path(directory) / "task.py"
            binding = {"key": "K", "script": str(source)}
            for module in ("first", "latest"):
                source.write_text(f'MACROFLOW = {{"modules": ["{module}"]}}\ndef main(ctx): pass\n',
                                  encoding="utf-8")
                AppContext._hotkey_script_worker(fake, binding)
                action = fake.starts[-1][0].actions[0]
                self.assertEqual(action["type"], "python_script")
                self.assertEqual(Path(action["path"]), source.resolve())
                self.assertEqual(action["module_bindings"], {module: module})
        self.assertEqual(logs.count("快捷键脚本执行完成：task"), 2)

    def run_worker(self, fake):
        from unittest.mock import patch
        path = SimpleNamespace(is_file=lambda: True)
        with patch("macroflow.ui.qt.context.storage.resolve_path", return_value=path), \
                patch("macroflow.ui.qt.context.storage.load_script", return_value=self.script), \
                patch("macroflow.ui.qt.context.keep_display_awake"), \
                patch("macroflow.ui.qt.context.allow_display_sleep"):
            AppContext._hotkey_script_worker(fake, {"key": "K", "script": "a.json"})

    def test_stopped_script_is_not_reported_as_finished(self):
        fake, logs = make_context(succeeded=False)
        # 跑到一半被 F12 停掉：取消标记是在起跑之后才置位的。
        fake.hotkey_playback.start_script = lambda *a, **k: fake._hotkey_cancel.set() or True
        self.run_worker(fake)
        self.assertIn("快捷键脚本已停止：K", logs)
        self.assertFalse([line for line in logs if "执行完成" in line])

    def test_a_run_cancelled_before_it_starts_does_not_start(self):
        # 上一次按同一个键取消过，取消标记还没被新一轮清掉：不能再开一轮。
        fake, logs = make_context(succeeded=True, cancelled=True)
        self.run_worker(fake)
        self.assertIn("快捷键脚本已取消：K", logs)
        self.assertEqual(fake.starts, [])

    def test_a_finished_run_leaves_no_cancel_flag(self):
        # 自己跑完的那一轮要把取消标记清掉：留着的话，之后别的任务收尾时
        # 读到的就是上一轮留下的「已取消」。
        fake, _ = make_context(succeeded=True)
        fake._hotkey_cancel.set()
        self.run_worker(fake)
        self.assertFalse(fake._hotkey_cancel.is_set())

    def test_failure_reports_the_error(self):
        fake, logs = make_context(succeeded=False, last_error="第 2 行识别超时")
        self.run_worker(fake)
        self.assertIn("快捷键脚本执行失败：K：第 2 行识别超时", logs)

    def test_hotkey_takes_the_lock_only_when_nothing_else_holds_it(self):
        fake, _ = make_context(succeeded=True, focus=True)
        self.run_worker(fake)
        self.assertTrue(fake.hotkey_playback.focus_enabled)
        # 主播放器正锁着：这一轮收尾时会把共享的锁放掉，脚本剩下的步骤就
        # 裸奔了，所以快捷键这一轮不接管。
        fake, _ = make_context(succeeded=True, focus=True, guard_active=True)
        self.run_worker(fake)
        self.assertFalse(fake.hotkey_playback.focus_enabled)
        fake, _ = make_context(succeeded=True, focus=False)
        self.run_worker(fake)
        self.assertFalse(fake.hotkey_playback.focus_enabled)

    def test_hotkey_run_locks_input_when_focus_mode_is_on(self):
        # 快捷键回放也是执行：勾了「执行时锁定键鼠」就得锁，否则注入的键鼠
        # 会落到用户正在操作的前台窗口上。
        from macroflow.services.playback import PlaybackService
        service = PlaybackService()
        guard = SimpleNamespace(start=lambda: True, block=lambda: True, stop=lambda: None,
                                set_before_input=lambda callback: None, active=True,
                                release=lambda: setattr(guard, "active", False))
        seen = []
        captured = []
        guard.set_before_input = captured.append
        service.set_focus_guard(guard, before_input=lambda player: seen.append(player))
        service.focus_enabled = True
        assert service._enter_focus() is True
        self.assertTrue(service._focus_entered)
        # 回调要拿到这个播放器自己：快捷键脚本和主脚本的目标窗口不同，回调里
        # 写死主播放器就会把前台拉错。
        self.assertEqual(len(captured), 1)
        captured[0]()
        self.assertEqual(seen, [service.player])
        # 收尾要把锁还回去；但若锁已被别人（暂停中按 F12）收走，就不再解一次。
        service._leave_focus()
        self.assertFalse(service._focus_entered)
        self.assertFalse(service._focus_holds_lock())
        service.focus_enabled = False
        service._leave_focus()

    def test_success_reports_completion(self):
        fake, logs = make_context(succeeded=True)
        self.run_worker(fake)
        self.assertIn("快捷键脚本执行完成：巡检", logs)
        self.assertIs(fake.playback.player._background_no_focus, True)
        self.assertIs(fake.hotkey_playback.player._background_no_focus, True)
        self.assertEqual(self.focus_protection.call_args_list, [mock.call(False), mock.call(False)])

    def test_recording_blocks_the_bound_script(self):
        fake, logs = make_context(succeeded=True, recording=True)
        self.run_worker(fake)
        self.assertIn("快捷键 K：正在录制，本次未执行。", logs)
        self.assertFalse([line for line in logs if "执行完成" in line])


if __name__ == "__main__":
    unittest.main()
