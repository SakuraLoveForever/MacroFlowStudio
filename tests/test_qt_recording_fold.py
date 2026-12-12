"""Background tests for the Qt recording fold path and record hook plumbing."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.core.models import MacroScript
from macroflow.services.session import ScriptSession
from macroflow.ui.qt import action_editor
from macroflow.ui.qt.context import AppContext


class _Emitter:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def emit(self, *args) -> None:
        self.events.append(args)


class _Timer:
    def __init__(self) -> None:
        self.started = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False


class _Recorder:
    def __init__(self, actions: list[dict]) -> None:
        self.running = False
        self.started = False
        self._actions = [
            {"type": "key", "parameters": {"key": "a"}},
            {"type": "delay", "parameters": {"ms": 120}},
        ] if actions is None else actions

    def start(self, **kwargs) -> None:
        self.started = True
        self.kwargs = kwargs

    def stop(self) -> dict:
        self.running = False
        return {"actions": [dict(action) for action in self._actions], "unsupported_buttons": [1]}


class _Playback:
    running = False


class _FakeContext:
    """Attribute bag that the real AppContext recording methods can bind to."""

    def __init__(self, actions: list[dict] | None = None) -> None:
        self.recording = _Recorder(actions)
        self.playback = _Playback()
        self.noticeRequested = _Emitter()
        self._sound = lambda *args, **kwargs: None
        self.statusChanged = _Emitter()
        self.scriptChanged = _Emitter()
        self._recording_mode = "auto"
        self._recording_timer = _Timer()
        self._pending_recorded = None
        self._pending_recorded_label = "已插入录制动作"
        self._record_replace = True
        self._logs: list[str] = []
        self.script_session = ScriptSession.new()
        self.hotkey_filter_vks = frozenset()
        self.settings: dict = {}
        self._recording_screen = None
        self._recording_session = None
        self._apply_recorded_screen = apply_recorded_screen.__get__(self)

    @property
    def bound_hwnd(self):
        return None

    def _append_log(self, text: str) -> None:
        self._logs.append(str(text))

start_recording = AppContext.start_recording
stop_recording = AppContext.stop_recording
apply_recorded_screen = AppContext._apply_recorded_screen


class RecordingFoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self._patches = [
            patch("macroflow.ui.qt.context.force_english_input", return_value=True),
        ]
        for item in self._patches:
            item.start()
            self.addCleanup(item.stop)

    def test_start_without_handler_keeps_actions_until_stop_replaces_them(self) -> None:
        ctx = _FakeContext()
        original = [{"type": "key", "action_id": "old"}]
        ctx.script_session.script.actions = list(original)
        self.assertTrue(start_recording.__get__(ctx)(insert=False))
        # 开始录制不清空动作表：清空后一旦录不到任何动作就再也拿不回来。
        self.assertEqual(ctx.script_session.script.actions, original)
        self.assertTrue(ctx.recording.started)
        stop_recording.__get__(ctx)()
        self.assertEqual([action["type"] for action in ctx.script_session.script.actions],
                         ["key", "delay"])

    def test_empty_replace_keeps_the_previous_actions(self) -> None:
        ctx = _FakeContext(actions=[])
        original = [{"type": "key", "action_id": "old"}]
        ctx.script_session.script.actions = list(original)
        start_recording.__get__(ctx)(insert=False)
        stop_recording.__get__(ctx)()
        self.assertEqual(ctx.script_session.script.actions, original)

    def test_start_with_handler_keeps_actions(self) -> None:
        ctx = _FakeContext()
        original = [{"type": "key", "action_id": "old"}]
        ctx.script_session.script.actions = list(original)
        received: list[list[dict]] = []
        self.assertTrue(start_recording.__get__(ctx)(insert=True, on_recorded=received.append))
        self.assertEqual(ctx.script_session.script.actions, original)
        result = stop_recording.__get__(ctx)()
        self.assertEqual(result["actions"], [
            {"type": "key", "parameters": {"key": "a"}},
            {"type": "delay", "parameters": {"ms": 120}},
        ])
        self.assertEqual(len(received), 1)
        self.assertTrue(all(step.get("action_id") for step in received[0]))
        self.assertEqual(ctx.script_session.script.actions, original)
        self.assertIsNone(ctx._pending_recorded)

    def test_empty_fold_reports_no_content(self) -> None:
        ctx = _FakeContext(actions=[])
        received: list[list[dict]] = []
        start_recording.__get__(ctx)(insert=True, on_recorded=received.append)
        stop_recording.__get__(ctx)()
        self.assertEqual(received, [])
        self.assertTrue(any("没有录到内容" == item[0] for item in ctx.noticeRequested.events))

    def test_insert_without_handler_appends(self) -> None:
        ctx = _FakeContext()
        ctx.script_session.script.actions = [{"type": "key", "action_id": "old"}]
        start_recording.__get__(ctx)(insert=True)
        stop_recording.__get__(ctx)()
        self.assertEqual(len(ctx.script_session.script.actions), 3)

    def test_switching_documents_stops_the_running_recording(self) -> None:
        ctx = _FakeContext()
        start_recording.__get__(ctx)(insert=False)
        self.assertTrue(ctx.recording.started)
        # 真 recorder 在 start() 里置 running，stop() 里落回 False；假件要一起模拟。
        ctx.recording.running = True
        def fake_stop():
            ctx.recording.running = False
            return {"actions": [], "unsupported_buttons": []}

        ctx.recording.stop = fake_stop
        ctx.stop_recording = stop_recording.__get__(ctx)
        ctx.scriptChanged = _Emitter()
        ctx.settings = {}
        ctx.save_settings = lambda: None
        AppContext._discard_pending_recording.__get__(ctx)()
        self.assertFalse(ctx.recording.running)
        self.assertTrue(any("已结束本次录制" in text for text in ctx._logs))

    def test_switching_documents_drops_the_old_guard_registrations(self) -> None:
        # 检测器/触发条件注册在共享守卫上、带的是旧文档的行号：换文档不撤，
        # 新脚本执行时按行号匹配到的就是另一个脚本的检测器。
        ctx = _FakeContext()
        cleared: list[str] = []
        ctx.guard_service = SimpleNamespace(
            clear=lambda: cleared.append("clear"), paused=True)
        ctx.settings = {}
        ctx.save_settings = lambda: None
        AppContext._discard_pending_recording.__get__(ctx)()
        self.assertEqual(cleared, ["clear"])
        # 暂停标记也复位：留着的这一轮会整场不轮询守卫。
        self.assertFalse(ctx.guard_service.paused)

    def test_switching_documents_keeps_an_idle_recorder_alone(self) -> None:
        ctx = _FakeContext()
        ctx.settings = {}
        ctx.save_settings = lambda: None
        AppContext._discard_pending_recording.__get__(ctx)()
        self.assertEqual(ctx._logs, [])

    def test_recording_is_refused_while_focus_mode_would_lock_the_mouse(self) -> None:
        # 专注模式只在执行时锁键鼠，录制期间没人锁；勾着这个选项还去录，录到
        # 的就是一串切窗口的操作。
        ctx = _FakeContext()
        ctx.settings = {"focus_mode_enabled": True}
        self.assertFalse(start_recording.__get__(ctx)(insert=False))
        self.assertFalse(ctx.recording.started)
        self.assertTrue(any("专注模式" in text for text in ctx._logs))
        ctx.settings = {"focus_mode_enabled": False}
        self.assertTrue(start_recording.__get__(ctx)(insert=False))

    def test_the_recording_screen_is_written_into_the_script(self) -> None:
        # 执行时按 recorded_screen 把坐标换算到当前屏幕；Qt 侧不写就一直按
        # 1920×1080 缩放，换分辨率或录在副屏上整体偏位。
        ctx = _FakeContext()
        screen = {"left": 0, "top": 0, "width": 2560, "height": 1440}
        with patch("macroflow.ui.qt.context.get_primary_screen_rect", return_value=screen), \
                patch("macroflow.ui.qt.context.get_monitor_rect_for_window", return_value=None):
            self.assertTrue(start_recording.__get__(ctx)(insert=False))
            stop_recording.__get__(ctx)()
        self.assertEqual(ctx.script_session.script.settings["recorded_screen"], screen)
        self.assertIsNone(ctx._recording_screen)

    def test_a_folded_segment_also_records_the_screen(self) -> None:
        # 折录（插入片段）走提前 return 的分支，屏幕尺寸同样要落。
        ctx = _FakeContext()
        screen = {"left": 1920, "top": 0, "width": 1920, "height": 1080}
        with patch("macroflow.ui.qt.context.get_primary_screen_rect", return_value=screen), \
                patch("macroflow.ui.qt.context.get_monitor_rect_for_window", return_value=None):
            start_recording.__get__(ctx)(insert=True, on_recorded=lambda actions: None)
            stop_recording.__get__(ctx)()
        self.assertEqual(ctx.script_session.script.settings["recorded_screen"], screen)

    def test_recorded_actions_are_not_written_into_another_script(self) -> None:
        # 录制中新建/打开了别的脚本：录到的按键属于上一个脚本，写进新文档就是
        # 把别人的操作塞进用户刚打开的东西里。
        ctx = _FakeContext()
        recorded = ctx.script_session
        recorded.script.actions = [{"type": "key", "action_id": "old"}]
        start_recording.__get__(ctx)(insert=False)
        other = ScriptSession.new("另一个")
        ctx.script_session = other
        stop_recording.__get__(ctx)()
        self.assertEqual(other.script.actions, [])
        self.assertEqual([a["type"] for a in recorded.script.actions], ["key"])
        self.assertTrue(any("切换了脚本" in text for text in ctx._logs))
        titles = [item[0] for item in ctx.noticeRequested.events if item]
        self.assertIn("录制期间切换了脚本", titles)

    def test_record_hook_roundtrip(self) -> None:
        def hook(callback) -> bool:
            return True

        action_editor.set_record_hook(hook)
        self.addCleanup(action_editor.set_record_hook, None)
        self.assertIs(action_editor.record_hook(), hook)


if __name__ == "__main__":
    unittest.main()