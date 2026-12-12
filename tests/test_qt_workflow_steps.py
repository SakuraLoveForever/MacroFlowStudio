"""Pure background contracts for Qt workflow steps and module validation."""
from __future__ import annotations

import unittest
from unittest.mock import patch
from types import SimpleNamespace

from macroflow.ui.qt.module_editor import ModuleEditorDialog
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.workflow_editor import build_global_action, build_module_action
from macroflow.services.session import WorkflowSession


def image_module(**overrides):
    obj = {
        "name": "确认按钮",
        "category": "switch",
        "enabled": True,
        "recognize": "image",
        "template": "images\\confirm.png",
        "region": [10, 20, 100, 40],
        "threshold": 0.85,
        "not_found_timeout_ms": 4000,
    }
    obj.update(overrides)
    return obj


class WorkflowStepBuilderTests(unittest.TestCase):
    def setUp(self):
        from macroflow.core.module_schema import new_recognition_module
        patcher = patch('macroflow.core.modules.load_module_objects', return_value={
            'recognition': new_recognition_module(template='images/confirm.png', region=[10, 20, 100, 40]),
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_module_action_references_module(self):
        from macroflow.core.module_schema import new_action_module
        action = build_module_action("images\\confirm.png", new_action_module(name='确认按钮', recognition_key='recognition'))
        self.assertEqual(action["type"], "image_match")
        self.assertTrue(action["module_ref"])
        self.assertEqual(action["module_key"], "images\\confirm.png")
        self.assertEqual(action["module_name"], "确认按钮")
        self.assertEqual(action["region"], [10, 20, 100, 40])
        self.assertTrue(action.get("action_id"))

    def test_global_action_is_global_detect(self):
        from macroflow.core.module_schema import new_action_module
        action = build_global_action("module_x", new_action_module(name='确认按钮', category='workflow_global', recognition_key='recognition'))
        self.assertEqual(action["type"], "global_detect")
        self.assertTrue(action["module_ref"])
        self.assertEqual(action["module_category"], "workflow_global")
        self.assertEqual(action["region_mode"], "template")

    def test_workflow_session_step_ids_stay_unique(self):
        session = WorkflowSession.new("流程")
        session.add_step({"kind": "script", "script": "scripts\\a.json"})
        session.add_step({"kind": "script", "script": "scripts\\b.json"})
        duplicate = session.duplicate_index(0)
        steps = session.steps
        ids = [step["step_id"] for step in steps]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(duplicate, 1)
        self.assertTrue(session.undo())


class _FakeAdventurePlugin:
    instances: list = []

    def __init__(self, app, *, paused=None, on_message=None, run_state=None, on_stop_request=None):
        self.app = app
        self.on_message = on_message
        self.pause_source = paused
        self.start_kwargs = None
        self.closed = False
        self.thread = None
        self.snapshots = [
            {"running": True, "room_count": 3, "status": "已进入房间"},
            {"running": False, "room_count": 3, "workflow_terminal_failure": "未确认 4399 平台"},
        ]
        _FakeAdventurePlugin.instances.append(self)

    def start(self, **kwargs):
        self.start_kwargs = kwargs

    def snapshot(self):
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]

    def close(self):
        self.closed = True


class _FakePlayback:
    paused = False
    def __init__(self):
        import threading

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None

            def wait_while_paused(self):
                return None

            def handle_guard_hit(self, hit):
                raise AssertionError("no guard hit expected")

        self.player = Player()

    def _heartbeat(self):
        return None


class AdventureWorkflowTests(unittest.TestCase):
    def setUp(self):
        _FakeAdventurePlugin.instances.clear()
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from macroflow.execution.adventure_plugin import save_selection
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = patch('macroflow.execution.adventure_plugin.selection_path',
                        return_value=Path(temporary.name) / 'adventure.json')
        patcher.start()
        self.addCleanup(patcher.stop)
        save_selection([1, 3], [1, 3], stay_minutes=5, min_peer_level=80)

    def test_plugin_step_requires_chapters(self):
        from macroflow.services.workflow import _run_plugin_step
        from macroflow.execution.adventure_plugin import save_selection
        save_selection([1, 3], [])
        step = {"kind": "plugin", "plugin": "adventure_rooms", "config": {}}
        with self.assertRaisesRegex(RuntimeError, "章节"):
            _run_plugin_step(_FakePlayback(), step, None, 0)

    def test_adventure_runs_until_plugin_stops(self):
        from unittest.mock import patch
        from macroflow.services.workflow import _run_adventure_rooms

        playback = _FakePlayback()
        messages = []
        with patch("macroflow.execution.adventure_plugin.AdventureRoomPlugin", _FakeAdventurePlugin):
            with self.assertRaisesRegex(RuntimeError, "未确认 4399 平台"):
                _run_adventure_rooms(playback, {"chapters": [1, 3], "stay_minutes": 5,
                                                "min_peer_level": 80},
                                     lambda message, **_options: messages.append(message))
            self.assertTrue(_FakeAdventurePlugin.instances)
            plugin = _FakeAdventurePlugin.instances[0]
            self.assertTrue(plugin.closed)
            self.assertEqual(plugin.start_kwargs["chapters"], [3, 1])
            self.assertEqual(plugin.start_kwargs['chapter_sort'], 'desc')
            self.assertEqual(plugin.start_kwargs["stay_minutes"], 5)
            self.assertEqual(plugin.start_kwargs["min_peer_level"], 80)
            self.assertTrue(plugin.start_kwargs["room_only"])
            self.assertFalse(plugin.start_kwargs["auto_restart"])
            self.assertNotIn("afk", plugin.start_kwargs)
            self.assertEqual(plugin.start_kwargs['stall_seconds'], 20)
            self.assertEqual(plugin.start_kwargs['server_id'], 1)
            self.assertFalse(plugin.start_kwargs['private_desktop'])
            self.assertTrue(plugin.start_kwargs['hide_after_battle'])
            self.assertFalse(plugin.pause_source())
            playback.paused = True
            self.assertTrue(plugin.pause_source())
            self.assertEqual(plugin.app.__dict__, {})
        self.assertTrue(any("冒险挂机" in message for message in messages))

    def test_a_guard_jump_ends_the_plugin_step_instead_of_failing_the_workflow(self):
        # 冒险挂机不在 player.play() 里跑，守卫处理段抛出的跳转没人接；照脚本
        # 步骤的语义结束这一轮插件步骤，不能让异常把整轮工作流记成失败。
        from unittest.mock import patch
        from macroflow.execution.player import EndCurrentScriptRequest, GuardJumpRequest
        from macroflow.services.workflow import _run_adventure_rooms

        for request in (GuardJumpRequest("", 3), EndCurrentScriptRequest()):
            playback = _FakePlayback()
            playback.player.on_guard_poll = lambda: {"kind": "success"}
            playback.player.handle_guard_hit = lambda hit, _request=request: (_ for _ in ()).throw(_request)
            messages = []
            with patch("macroflow.execution.adventure_plugin.AdventureRoomPlugin", _FakeAdventurePlugin):
                _run_adventure_rooms(
                    playback, {"chapters": [1]},
                    lambda message, **_options: messages.append(message),
                )
            self.assertTrue(_FakeAdventurePlugin.instances[-1].closed)
            self.assertTrue(any("继续工作流下一项" in message for message in messages), messages)


class MultiStepMoveTests(unittest.TestCase):
    def _session(self) -> WorkflowSession:
        session = WorkflowSession.new("多选排序")
        for name in ("A", "B", "C", "D"):
            session.add_step({"kind": "script", "script": f"{name}.json"})
        return session

    def _names(self, session: WorkflowSession) -> list[str]:
        return [str(step.get("script") or "") for step in session.steps]

    def test_moves_selected_block_up_and_down(self) -> None:
        session = self._session()
        self.assertEqual(session.move_steps([1, 2], -1), [0, 1])
        self.assertEqual(self._names(session), ["B.json", "C.json", "A.json", "D.json"])
        self.assertEqual(session.move_steps([0, 1], 1), [1, 2])
        self.assertEqual(self._names(session), ["A.json", "B.json", "C.json", "D.json"])

    def test_block_stops_at_edges(self) -> None:
        session = self._session()
        self.assertEqual(session.move_steps([0, 1], -1), [0, 1])
        self.assertEqual(session.move_steps([2, 3], 1), [2, 3])
        self.assertEqual(self._names(session), ["A.json", "B.json", "C.json", "D.json"])

    def test_move_is_undoable(self) -> None:
        session = self._session()
        session.checkpoint()
        session.move_steps([0], 2)
        self.assertEqual(self._names(session), ["B.json", "C.json", "A.json", "D.json"])
        self.assertTrue(session.undo())
        self.assertEqual(self._names(session), ["A.json", "B.json", "C.json", "D.json"])

    def test_empty_selection_is_noop(self) -> None:
        session = self._session()
        self.assertEqual(session.move_steps([], 1), [])
        self.assertEqual(self._names(session), ["A.json", "B.json", "C.json", "D.json"])


class ScriptStepRepeatStartTests(unittest.TestCase):
    def _playback(self):
        import threading
        from types import SimpleNamespace

        calls = []

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None

            def play(self, actions, **kwargs):
                calls.append((actions, kwargs))
                return True

        playback = SimpleNamespace(player=Player(), calls=calls)
        return playback, calls

    def _run(self, step, actions, playback):
        from types import SimpleNamespace
        from unittest.mock import patch

        script = SimpleNamespace(name="测试脚本", actions=actions, settings={})
        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import _run_script_step
            _run_script_step(playback, step, None, False, 500, 2, None, 0, False)

    def test_repeat_start_id_is_forwarded(self):
        from macroflow.core.models import ensure_action_ids
        actions = [{"type": "delay", "ms": 1}, {"type": "delay", "ms": 2}]
        ensure_action_ids(actions)
        playback, calls = self._playback()
        step = {"script": "scripts/a.json", "repeat_start_action_id": actions[1]["action_id"]}
        self._run(step, actions, playback)
        self.assertEqual(calls[0][1]["repeat_start_action_id"], actions[1]["action_id"])
        self.assertEqual(calls[0][1]["repeats"], 2)

    def test_activation_window_is_resolved_per_script(self):
        from macroflow.core.models import ensure_action_ids
        from types import SimpleNamespace
        from unittest.mock import patch

        actions = [{"type": "delay", "ms": 1}]
        ensure_action_ids(actions)
        playback, calls = self._playback()
        script = SimpleNamespace(name="脚本", actions=actions, settings={
            "activation_window_enabled": True,
            "activation_window": {"title": "游戏客户端"},
            "activation_window_interval_ms": 700,
        })
        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.activation.resolve_activation_hwnd", return_value=4242), \
                patch("macroflow.services.activation.prepare_activation",
                      return_value=(True, "已在前置窗口准备阶段激活前置窗口。")):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import _run_script_step
            _run_script_step(playback, {"script": "scripts/a.json"}, None, True, 500, 1, None, 0, False)
        kwargs = calls[0][1]
        self.assertEqual(kwargs["activation_hwnd"], 4242)
        self.assertTrue(kwargs["activation_prepared"])
        self.assertEqual(kwargs["activation_interval_ms"], 700)
        self.assertIsNotNone(kwargs["activation_prepared_at"])

    def test_missing_activation_window_continues_without_it(self):
        from macroflow.core.models import ensure_action_ids
        from types import SimpleNamespace
        from unittest.mock import patch

        actions = [{"type": "delay", "ms": 1}]
        ensure_action_ids(actions)
        playback, calls = self._playback()
        script = SimpleNamespace(name="脚本", actions=actions, settings={
            "activation_window_enabled": True,
            "activation_window": {"title": "游戏客户端"},
        })
        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.activation.resolve_activation_hwnd",
                      side_effect=RuntimeError("脚本的前置窗口当前未打开。")):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import _run_script_step
            _run_script_step(playback, {"script": "scripts/a.json"}, None, True, 500, 1, None, 0, False)
        kwargs = calls[0][1]
        self.assertIsNone(kwargs["activation_hwnd"])
        self.assertFalse(kwargs["activation_prepared"])

    def test_unknown_repeat_start_falls_back_to_first_row(self):
        from macroflow.core.models import ensure_action_ids
        actions = [{"type": "delay", "ms": 1}]
        ensure_action_ids(actions)
        playback, calls = self._playback()
        step = {"script": "scripts/a.json", "repeat_start_action_id": "missing"}
        self._run(step, actions, playback)
        self.assertIsNone(calls[0][1]["repeat_start_action_id"])


class RestartPlanTests(unittest.TestCase):
    """重启工作流时续跑剩余计划，不能把多轮计划压成单轮。"""

    def setUp(self):
        # These namespace hosts model row planning, not game-process lifecycle.
        self.enterContext(patch('macroflow.services.workflow._prepare_workflow_replay'))

    def _workflow(self, rows):
        from macroflow.core.models import Workflow

        steps = [{"kind": "script", "script": f"scripts/{name}.json", "enabled": True,
                  "repeats": 1}
                 for name in rows]
        return Workflow(name="流程", steps=steps)

    def test_restart_keeps_the_remaining_segment_rounds(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        rounds = []
        state = {"restarted": False}

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

            def wait_while_paused(self):
                pass

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )
        script = SimpleNamespace(name="测试脚本", actions=[{"type": "delay", "ms": 1}],
                                 settings={})

        def run_step(_playback, _step, _hwnd, _activate, _interval, _repeats,
                     _guards, index, _globals, _on_repeat_complete):
            rounds.append(index)
            # 第一次跑到第 1 行就请求重启，模拟守卫里点「重新执行工作流」。
            if index == 0 and not state["restarted"]:
                state["restarted"] = True
                playback._restart_impl({"restart_workflow_target_row": 1})

        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.workflow._run_script_step", run_step):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, self._workflow(["a", "b"]),
                         segment=(0, 1), segment_repeats=3)

        # 两行跑 3 圈：第 1 圈第 1 行请求重启，从第 1 行重来，剩下的两圈都还在。
        # 旧实现拼成 range(0, 2) 只跑一圈就结束，后面两圈直接丢掉。
        self.assertEqual(rounds, [0, 0, 1, 0, 1, 0, 1])

    def test_workflow_teardown_clears_the_guard_pause_flag(self):
        # paused 是守卫 service 自己复位不了的标记：这一轮守卫撤了以后没人
        # 再碰它，留着真值会让下一轮的边界插件唤醒一直以为仍在暂停。
        import threading
        from unittest.mock import patch

        seen = {}

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )

        script = SimpleNamespace(name="测试脚本", actions=[{"type": "delay", "ms": 1}],
                                 settings={})

        def run_step(_playback, _step, _hwnd, _activate, _interval, _repeats,
                     _guards, _index, _globals, _on_repeat_complete):
            _guards.paused = True
            seen["paused"] = _guards

        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.workflow._run_script_step", run_step):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, self._workflow(["a"]))

        self.assertIsNotNone(seen.get("paused"))
        self.assertFalse(seen["paused"].paused)

    def test_restart_from_a_later_row_keeps_the_remaining_rounds(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        rounds = []
        state = {"restarted": False}

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

            def wait_while_paused(self):
                pass

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )
        script = SimpleNamespace(name="测试脚本", actions=[{"type": "delay", "ms": 1}],
                                 settings={})

        def run_step(_playback, _step, _hwnd, _activate, _interval, _repeats,
                     _guards, index, _globals, _on_repeat_complete):
            rounds.append(index)
            if not state["restarted"]:
                state["restarted"] = True
                # 从第 2 行重启：第 0 圈剩下的第 0 行要丢掉，后面整圈照跑。
                playback._restart_impl({"restart_workflow_target_row": 2})

        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.workflow._run_script_step", run_step):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, self._workflow(["a", "b"]),
                         segment=(0, 1), segment_repeats=3)

        # 第 1 圈 a 请求从 b 重来：[a] → 丢掉剩下的 a → [b] 收尾第 1 圈，
        # 然后整圈重来两次。旧过滤按 index >= 1 也会砍掉后两圈开头的 a。
        self.assertEqual(rounds, [0, 1, 0, 1, 0, 1])

    def test_restart_target_counts_executable_rows_only(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        rounds = []
        state = {"restarted": False}

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

            def wait_while_paused(self):
                pass

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )

        def run_step(_playback, _step, _hwnd, _activate, _interval, _repeats,
                     _guards, index, _globals, _on_repeat_complete):
            rounds.append(index)
            if not state["restarted"]:
                state["restarted"] = True
                # 目标按可执行行计数，排在前面的全局模块不占行号。
                playback._restart_impl({"restart_workflow_target_row": 2})

        workflow = self._workflow(["a", "b", "c"])
        workflow.steps.insert(0, {"kind": "global_module", "enabled": True,
                                  "action": {"type": "global_detect"}})
        script = SimpleNamespace(name="测试脚本", actions=[{"type": "delay", "ms": 1}],
                                 settings={})
        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.workflow._run_script_step", run_step):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, workflow)

        # 第 1 个可执行行请求跳到 b，随后执行 c。
        self.assertEqual(rounds, [0, 1, 2])

    def test_rebind_window_switches_the_target_for_later_steps(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        seen = []

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False
                self.rebound_target_hwnd = None

        player = Player()
        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=player,
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            last_error="",
        )
        script = SimpleNamespace(name="测试脚本",
                                 actions=[{"type": "rebind_window"}], settings={})

        def run_step(_playback, _step, hwnd, _activate, _interval, _repeats,
                     _guards, index, _globals, _on_repeat_complete):
            seen.append((index, hwnd))
            if index == 0:
                # 播放器跑完「重新绑定目标窗口」后报出新窗口。
                player.rebound_target_hwnd = 4242

        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.load_script", return_value=script), \
                patch("macroflow.services.workflow._run_script_step", run_step):
            resolve.return_value.is_file.return_value = True
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, RestartPlanTests._workflow(self, ["a", "b"]), hwnd=11)

        # 第 1 步用开跑时的窗口，重新绑定之后第 2 步必须换成新窗口。
        self.assertEqual(seen, [(0, 11), (1, 4242)])


class MissingModuleRowTests(unittest.TestCase):
    """模块从库里删掉之后，工作流里引用它的那一行要说明并跳过。"""

    def test_deleted_module_row_is_skipped_with_a_log(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        logs = []
        played = []

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

            def play(self, actions, **kwargs):
                played.append(actions)

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda kind, **kwargs: logs.append({"kind": kind, **kwargs}),
            set_guard_poll=lambda *args: None,
            last_error="",
        )
        from macroflow.core.models import Workflow
        workflow = Workflow(name="流程", steps=[
            {"kind": "module", "script": "images/gone.png", "enabled": True, "repeats": 1},
        ])
        with patch("macroflow.services.workflow.registered_module_object", return_value=None):
            from macroflow.services.workflow import run_workflow
            result = run_workflow(playback, workflow)

        self.assertEqual(played, [])
        self.assertIn("不在模块库中", "".join(str(item.get("text")) for item in logs))
        # 整轮没有可执行的行：照实报「没有可执行的工作流步骤」，不当成成功。
        self.assertFalse(result["ok"])


class SkippedRowKeepsItsRepeatsTests(unittest.TestCase):
    """这一行根本没跑（模块被删/脚本文件没了）就不能扣执行次数。"""

    def test_a_missing_module_does_not_consume_the_row_repeats(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        from macroflow.core.models import Workflow

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )
        workflow = Workflow(name="流程", steps=[{
            "kind": "module", "script": "images/gone.png", "enabled": True,
            "repeats": 3,
        }])
        with patch("macroflow.services.workflow.registered_module_object", return_value=None), \
                patch("macroflow.services.workflow.save_workflow") as save:
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, workflow)

        self.assertEqual(workflow.steps[0]["repeats"], 3)
        save.assert_not_called()

    def test_a_missing_script_file_does_not_consume_the_row_repeats(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch

        from macroflow.core.models import Workflow

        class Player:
            def __init__(self):
                self.stop_event = threading.Event()
                self.on_guard_poll = None
                self.on_execution_check = None
                self._total_pause_seconds = 0
                self.paused = False

        playback = SimpleNamespace(
            _lock=threading.RLock(), stop_generation=0,
            player=Player(),
            _emit=lambda **kwargs: None,
            set_guard_poll=lambda *args: None,
            _restart_impl=None,
            last_error="",
        )
        workflow = Workflow(name="流程", steps=[{
            "kind": "script", "script": "scripts/gone.json", "enabled": True,
            "repeats": 2,
        }])
        with patch("macroflow.services.workflow.resolve_path") as resolve, \
                patch("macroflow.services.workflow.save_workflow") as save:
            resolve.return_value.is_file.return_value = False
            from macroflow.services.workflow import run_workflow
            run_workflow(playback, workflow)

        self.assertEqual(workflow.steps[0]["repeats"], 2)
        save.assert_not_called()


class ModuleValidationTests(unittest.TestCase):
    def test_valid_image_module_passes(self):
        ModuleEditorDialog.validate(image_module())

    def test_image_module_requires_region_and_template(self):
        with self.assertRaisesRegex(ValueError, "模板"):
            ModuleEditorDialog.validate(image_module(template="", region=[]))
        with self.assertRaisesRegex(ValueError, "区域"):
            ModuleEditorDialog.validate(image_module(region=[]))

    def test_recognition_category_keeps_number_recognition(self):
        ModuleEditorDialog.validate(image_module(category="recognition", recognize="number"))

    def test_number_module_only_for_switch(self):
        with self.assertRaisesRegex(ValueError, "切换"):
            ModuleEditorDialog.validate(
                image_module(recognize="number", category="script_global")
            )

    def test_process_name_rejects_paths(self):
        obj = image_module(recognize="process", process_name="bin/game.exe")
        with self.assertRaisesRegex(ValueError, "路径"):
            ModuleEditorDialog.validate(obj)

    def test_second_match_requires_template(self):
        obj = image_module(after_action="second_match", second_match_template="")
        with self.assertRaisesRegex(ValueError, "二次识别"):
            ModuleEditorDialog.validate(obj)

    def test_enabled_success_code_requires_actions(self):
        obj = image_module(run_code_after_action=True, on_success_actions=[])
        with self.assertRaisesRegex(ValueError, "代码段"):
            ModuleEditorDialog.validate(obj)


if __name__ == "__main__":
    unittest.main()


class MoveStepsToRowTests(unittest.TestCase):
    def _session(self) -> "WorkflowSession":
        from macroflow.services.session import WorkflowSession

        return WorkflowSession(workflow=__import__("macroflow.core.models", fromlist=["Workflow"]).Workflow(name="w"))

    def test_block_moves_to_requested_row(self) -> None:
        session = self._session()
        for name in ("a", "b", "c", "d"):
            session.add_step({"kind": "script", "script": f"{name}.json"})
        moved = session.move_steps_to([0, 1], 2)
        self.assertEqual(moved, [2, 3])
        self.assertEqual([s["script"] for s in session.steps], ["c.json", "d.json", "a.json", "b.json"])

    def test_target_is_clamped_to_the_tail(self) -> None:
        session = self._session()
        for name in ("a", "b", "c"):
            session.add_step({"kind": "script", "script": f"{name}.json"})
        moved = session.move_steps_to([0], 99)
        self.assertEqual(moved, [2])
        self.assertEqual([s["script"] for s in session.steps], ["b.json", "c.json", "a.json"])

    def test_gaps_and_noop_are_handled(self) -> None:
        session = self._session()
        for name in ("a", "b", "c"):
            session.add_step({"kind": "script", "script": f"{name}.json"})
        with self.assertRaises(ValueError):
            session.move_steps_to([0, 2], 1)
        dirty = session.history.dirty
        self.assertEqual(session.move_steps_to([1], 1), [1])
        self.assertEqual(session.history.dirty, dirty)

    def test_move_can_be_undone(self) -> None:
        session = self._session()
        for name in ("a", "b", "c"):
            session.add_step({"kind": "script", "script": f"{name}.json"})
        before = [s["script"] for s in session.steps]
        session.move_steps_to([2], 0)
        session.undo()
        self.assertEqual([s["script"] for s in session.steps], before)
