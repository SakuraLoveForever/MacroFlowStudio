"""Execution HUD settings and event routing without creating any widgets."""
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QRect, QVariantAnimation
from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.services.workflow import _dispatch_plugin_step, _run_plugin_step, _run_room_plugin
from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.execution_mini import ExecutionMiniWindow, HEIGHT, WIDTH, _ScrollingLine
from macroflow.ui.qt.runner import RunnerWindow


class ExecutionMiniInformationTests(unittest.TestCase):
    def test_script_line_is_published_before_the_action_runs(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        event = {'script': '测试脚本', 'index': 2, 'total': 7, 'action': {'type': 'delay'}}
        self.assertIsNotNone(playback.player.on_action_start)
        playback.player.on_action_start(event)
        self.assertEqual(events[-1], {'kind': 'action_started', **event})

    def test_edge_hiding_is_opt_in_even_when_a_stale_tab_exists(self):
        window = SimpleNamespace(context=SimpleNamespace(settings={}),
                                 _collapsed=False, dragging=False, _tab=QRect(0, 0, 20, 100),
                                 _anchor=QRect(0, 0, 400, 148),
                                 _clock_timer=Mock(), _animate_to=Mock())
        ExecutionMiniWindow.collapse(window)
        self.assertFalse(window._collapsed)
        window._animate_to.assert_not_called()

    def test_default_position_at_the_edge_does_not_create_a_hidden_tab(self):
        window = SimpleNamespace(context=SimpleNamespace(settings={}))
        self.assertIsNone(ExecutionMiniWindow._edge_tab(window, 0, 0))

    def test_turning_off_edge_hiding_reveals_an_already_collapsed_window(self):
        window = SimpleNamespace(context=SimpleNamespace(settings={}),
                                 _recording=False,
                                 isVisible=lambda: True, _collapsed=True,
                                 _collapse_timer=Mock(), expand=Mock(), _tab=QRect(),
                                 _clock=Mock(), clock_label=Mock(), _check_display_geometry=Mock(), _refresh_minimap=Mock())
        window.expand.side_effect = lambda: setattr(window, '_collapsed', False)
        window._clock.isValid.return_value = False
        ExecutionMiniWindow._tick_clock(window)
        window.expand.assert_called_once()
        self.assertIsNone(window._tab)

    def test_enabled_edge_hiding_keeps_the_existing_animation(self):
        window = SimpleNamespace(context=SimpleNamespace(settings={'execution_mini_edge_hide': True}),
                                 _collapsed=False, dragging=False, _tab=QRect(0, 0, 20, 100),
                                 _anchor=QRect(0, 0, 400, 148),
                                 _clock_timer=Mock(), _animate_to=Mock(),
                                 _badge_rect=lambda: (0, 34, 32, 32),
                                 step_label=Mock(), action_label=Mock())
        window._set_collapsed = MethodType(ExecutionMiniWindow._set_collapsed, window)
        ExecutionMiniWindow.collapse(window)
        self.assertTrue(window._collapsed)
        window._animate_to.assert_called_once_with(QRect(0, 34, 32, 32))
        for label in (window.step_label, window.action_label):
            label.set_scroll_enabled.assert_called_once_with(False)

    def test_plugin_and_script_steps_publish_their_workflow_row(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': 'lobby_chat_collapse', 'repeats': 1},
            {'kind': 'script', 'script': 'scripts/example.json', 'repeats': 1},
        ])
        with patch('macroflow.services.workflow._run_plugin_step'), \
                patch('macroflow.services.workflow._run_script_step', return_value=True):
            run_workflow(playback, workflow, include_global_modules=False)
        rows = [event for event in events if event['kind'] == 'workflow_step']
        self.assertEqual([row['row'] for row in rows], [1, 2])
        self.assertEqual([row['total'] for row in rows], [2, 2])
        self.assertIn('后台收起聊天', rows[0]['text'])
        self.assertIn('example', rows[1]['text'])

    def test_real_plugin_wait_updates_use_the_progress_channel(self):
        events = []
        playback = PlaybackService(on_event=events.append)

        def execute(*args, **kwargs):
            kwargs['progress']('等待绑定游戏窗口及聊天布局稳定')

        with patch('macroflow.services.workflow.run_background_game_action', side_effect=execute):
            _run_plugin_step(playback, {'plugin': 'lobby_chat_collapse'}, None, 0)
        messages = [e['text'] for e in events if e['kind'] == 'progress']
        self.assertTrue(any('等待绑定游戏窗口' in text for text in messages))

    def test_room_progress_keeps_full_log_and_supplies_short_hud_status(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        stopped = playback.player.stop_event
        plugin = SimpleNamespace(
            snapshot=lambda: {"running": True, "room_count": 12, "status": "等待结算圈"},
            thread=None, closed=stopped, close=Mock(),
        )

        def run_room(playback, _config, progress, **_kwargs):
            _run_room_plugin(playback, plugin, progress, label="冒险", activity="冒险挂机")

        with patch.object(stopped, "wait", side_effect=lambda _seconds: stopped.set()), \
                patch("macroflow.services.workflow._run_adventure_rooms", side_effect=run_room):
            _dispatch_plugin_step(playback, {"plugin": "adventure_rooms"}, None, 0)
        event = next(event for event in events if event["kind"] == "progress")
        self.assertEqual(event.get("hud_text"), "等待结算圈")
        self.assertIn("已加载 12 个房间", event["text"])
        self.assertIn({"kind": "log", "text": event["text"]}, events)

    def hud(self):
        hud = SimpleNamespace(
            isVisible=lambda: True, _recording=False, _paused=False,
            _active_phase="执行中", _run_scope=(17, 4), _recovery=None, _step_progress="",
            _content=dict(title="工作流", step="", detail="准备目标窗口", tooltip=""),
            title_label=Mock(), step_label=Mock(), action_label=Mock(), pause_button=Mock(),
        )
        for name in ("update_playback", "set_paused", "_refresh_content", "update_action", "update_step",
                     "_set_collapsed"):
            setattr(hud, name, MethodType(getattr(ExecutionMiniWindow, name), hud))
        return hud

    def test_workflow_hud_in_studio_and_runner_prioritizes_recovery_and_ignores_logs(self):
        for route in (MainWindow._on_playback_event, RunnerWindow._on_playback):
            with self.subTest(route=route.__qualname__):
                mini = self.hud()
                window = SimpleNamespace(mini=mini, context=SimpleNamespace(
                    recording=SimpleNamespace(running=False)), _update_controls=Mock(),
                    _sync_activation_row=Mock(), _execution_window=Mock(), navigation_minimap=Mock())
                scope = {"workflow_id": 17, "workflow_run": 4}
                step = {"kind": "workflow_step", "row": 3, "total": 8,
                        "name": "次元裂隙", "text": "工作流第 3/8 行 · 插件 · 次元裂隙", **scope}
                route(window, step)
                route(window, {"kind": "progress", "text": "工作流 3/8 · 插件 · 次元裂隙", **scope})
                mini.action_label.set_line.assert_called_with("", "")
                progress = {"kind": "progress", "text": "插件[次元裂隙]：已加载 12 个房间 · 等待结算圈",
                            "hud_text": "等待结算圈", **scope}
                route(window, progress)
                for kind in ("log", "trace", "action_trace", "action_started"):
                    route(window, {"kind": kind, "text": "全局检测：识别文字", "script": "例程",
                                   "index": 2, "total": 7, "action": {"type": "delay"}, **scope})
                route(window, {"kind": "status", "text": "动作 3/7", **scope})
                route(window, step)
                mini.step_label.set_line.assert_called_with("3/8 · 次元裂隙")
                mini.action_label.set_line.assert_called_with("等待结算圈", progress["text"])
                route(window, {"kind": "workflow_recovery", "detail": "大厅连接断开，正在重连", **scope})
                route(window, progress)
                mini.action_label.set_line.assert_called_with("大厅连接断开，正在重连", "大厅连接断开，正在重连")
                self.assertIn("恢复中", mini.title_label.setText.call_args.args[0])
                route(window, {"kind": "paused", "paused": True, **scope})
                route(window, {"kind": "workflow_recovery", "phase": "running", "detail": "大厅已连接", **scope})
                route(window, {"kind": "workflow_recovery", "detail": "旧任务", **{**scope, "workflow_run": 3}})
                mini.action_label.set_line.assert_called_with("大厅已连接", "")
                self.assertIn("已暂停", mini.title_label.setText.call_args.args[0])
                mini.pause_button.setText.assert_called_with("继续")

    def test_execution_size_is_compact_and_recording_retains_its_height(self):
        self.assertEqual((WIDTH, HEIGHT), (288, 76))
        self.assertEqual(ExecutionMiniWindow._expanded_height(SimpleNamespace(_recording=True)), 92)

    def test_long_action_keeps_full_display_text_and_tooltip(self):
        hud = self.hud()
        content = "完整动作" * 200
        ExecutionMiniWindow.update_playback(hud, {"kind": "progress", "text": content})
        hud.action_label.set_line.assert_called_once_with(content, content)

    def test_standalone_script_line_preserves_the_script_and_action(self):
        hud = self.hud()
        hud._run_scope = (None, None)
        for event in (
            {"kind": "action_started", "script": "启动游戏", "index": 2, "total": 7,
             "action": {"type": "delay", "ms": 500}},
            {"kind": "action_trace", "script": "启动游戏", "index": 3, "total": 7,
             "action": {"type": "click"}},
            {"kind": "status", "text": "动作 3/7"},
            {"kind": "log", "text": "普通日志"},
        ):
            ExecutionMiniWindow.update_playback(hud, event)
        self.assertIn("启动游戏", hud.step_label.set_line.call_args.args[0])
        self.assertEqual(hud.action_label.set_line.call_args.args[0], "3/7 · 延时 · 等待 500 ms")

    def test_key_status_is_displayed(self):
        hud = self.hud()
        text = "全局检测要求执行工作流下一项"
        hud.update_playback({"kind": "status", "text": text, "workflow_id": 17, "workflow_run": 4})
        hud.action_label.set_line.assert_called_once_with(text, text)

    def test_reentering_same_step_clears_recovery_unless_handoff_is_pending(self):
        scope = {"workflow_id": 17, "workflow_run": 4}
        step = {"kind": "workflow_step", "row": 1, "total": 8, "name": "次元裂隙", **scope}
        detail = "等待大厅重连"
        for handoff in (False, True):
            with self.subTest(handoff=handoff):
                hud = self.hud()
                hud.update_playback(step)
                hud.update_playback({"kind": "workflow_recovery", "detail": detail,
                                     "handoff": handoff, **scope})
                hud.update_playback(step)
                if handoff:
                    hud.action_label.set_line.assert_called_with(detail, detail)
                    self.assertIn("恢复中", hud.title_label.setText.call_args.args[0])
                else:
                    hud.action_label.set_line.assert_called_with("", "")
                    self.assertIn("执行中", hud.title_label.setText.call_args.args[0])

    def test_new_start_resets_recovery_and_old_scope_cannot_replace_it(self):
        hud = self.hud()
        hud._started = True
        hud.context = SimpleNamespace(settings={}, playback=SimpleNamespace(paused=False))
        hud._tab = None
        hud._anchor = QRect(0, 0, WIDTH, HEIGHT)
        hud.isVisible = lambda: True
        hud.underMouse = lambda: True
        for name in ("container", "badge", "_collapse_timer", "_clock_timer", "_clock",
                     "_fit_content", "_tick_clock", "_transition", "_corner_rect", "_edge_tab",
                     "_expanded_height", "_refresh_minimap", "_place"):
            setattr(hud, name, Mock())
        previous = {"kind": "workflow_recovery", "workflow_id": 17, "workflow_run": 4,
                    "detail": "旧任务正在恢复", "handoff": True}
        hud.update_playback(previous)
        ExecutionMiniWindow.show_for(hud, "新工作流", "准备目标窗口", workflow_id=17, workflow_run=5)
        hud.update_playback(previous)
        hud.step_label.set_line.assert_called_with("新工作流")
        hud.action_label.set_line.assert_called_with("准备目标窗口", "")
        self.assertIn("执行中", hud.title_label.setText.call_args.args[0])
        hud.pause_button.setEnabled.assert_called_with(True)

    def test_recording_keeps_the_action_count_and_finish_shortcut(self):
        hud = self.hud()
        hud._recording = True
        hud._content["title"] = "脚本录制中"
        window = SimpleNamespace(mini=hud, _update_controls=Mock())
        MainWindow._on_recording_event(window, {"kind": "recording_progress", "count": 4})
        hud.step_label.set_line.assert_called_with("脚本录制中")
        hud.action_label.set_line.assert_called_with("4 个动作 · F8 结束录制", "")
        self.assertIn("录制中", hud.title_label.setText.call_args.args[0])


class ScrollingLineTests(unittest.TestCase):
    def line(self):
        # Drive Qt's keyframe interpolation manually, without a GUI or timer.
        animation = QVariantAnimation()
        view = SimpleNamespace(
            _animation=Mock(wraps=animation, start=Mock()),
            _scroll_distance=0, _scroll_enabled=True, _full_text="",
            label=Mock(**{"text.return_value": ""}), setToolTip=Mock(),
            width=Mock(return_value=100), height=lambda: 20, isVisible=Mock(return_value=True),
        )
        view.label.setText.side_effect = lambda text: setattr(view.label.text, "return_value", text)
        metrics = view.label.fontMetrics.return_value
        metrics.horizontalAdvance.side_effect = lambda text: 10 * len(text)
        metrics.boundingRect.return_value = QRect()
        for name in ("set_line", "eventFilter", "set_scroll_enabled", "_sync_scroll", "_stop_scroll"):
            setattr(view, name, MethodType(getattr(_ScrollingLine, name), view))
        return view, animation

    def test_fitting_line_stays_at_start_without_animating(self):
        view, _ = self.line()
        view.set_line("当前状态")
        view.label.resize.assert_called_with(100, 20)
        view.setToolTip.assert_called_once_with("")
        view.label.move.assert_called_with(0, 0)
        view._animation.start.assert_not_called()

    def test_overflow_scrolls_the_full_label_with_holds_at_both_ends(self):
        view, animation = self.line()
        text = "完整状态" * 4
        view.set_line(text, "完整日志\n" + text)
        view.label.setText.assert_called_once_with(text)
        view.setToolTip.assert_called_once_with("完整日志\n" + text)
        view.label.resize.assert_called_with(160, 20)
        view._animation.start.assert_called_once()
        for elapsed, offset in ((0, 0), (650, 0), (1300, -30), (1900, -60), (3100, -60)):
            with self.subTest(elapsed=elapsed):
                animation.setCurrentTime(elapsed)
                self.assertAlmostEqual(animation.currentValue(), offset, delta=1)

    def test_repeated_text_can_update_tooltip_without_resetting_scroll(self):
        view, _ = self.line()
        view.set_line("当前执行状态" * 3, "首条日志")
        view.label.move.reset_mock()
        view._animation.start.reset_mock()
        view.set_line("当前执行状态" * 3, "新日志")
        view.setToolTip.assert_called_with("新日志")
        view.label.move.assert_not_called()
        view._animation.start.assert_not_called()

    def test_hidden_or_collapsed_lines_resume_from_start_when_visible(self):
        view, _ = self.line()
        view.set_line("当前执行状态" * 3)
        view._animation.reset_mock()
        view.isVisible.return_value = False
        view.eventFilter(view, QEvent(QEvent.Hide))
        view.set_line("另一个执行状态" * 3)
        view._animation.stop.assert_called()
        view._animation.start.assert_not_called()
        view.isVisible.return_value = True
        view.eventFilter(view, QEvent(QEvent.Show))
        view._animation.start.assert_called_once()
        view._animation.reset_mock()
        view.set_scroll_enabled(False)
        view.set_line("第三个执行状态" * 3)
        view._animation.stop.assert_called()
        view._animation.start.assert_not_called()
        view.set_scroll_enabled(True)
        view._animation.start.assert_called_once()
        view.label.move.assert_called_with(0, 0)

    def test_resize_and_font_changes_recalculate_overflow(self):
        view, _ = self.line()
        view.set_line("当前执行状态" * 3)
        view._animation.reset_mock()
        view.width.return_value = 180
        view.eventFilter(view, QEvent(QEvent.Resize))
        view.label.resize.assert_called_with(180, 20)
        view._animation.stop.assert_called_once()
        view._animation.start.assert_not_called()
        view.label.fontMetrics.return_value.horizontalAdvance.side_effect = None
        view.label.fontMetrics.return_value.horizontalAdvance.return_value = 199
        view.eventFilter(view.label, QEvent(QEvent.FontChange))
        view.label.resize.assert_called_with(199, 20)
        view._animation.start.assert_called_once()


if __name__ == '__main__':
    unittest.main()
