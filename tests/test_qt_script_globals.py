"""Standalone script global-detect guards (Qt path)."""
import threading
import unittest
from unittest.mock import Mock

from hypothesis import given, settings, strategies as st

from macroflow.core.models import MacroScript

from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.execution.player import MacroPlayer
from macroflow.services.guards import GuardService, inline_guard_object, script_guard_object
from macroflow.services.playback import PlaybackService


class ScriptGuardObjectTests(unittest.TestCase):
    def test_inline_action_becomes_guard_object(self):
        obj = script_guard_object({
            "type": "global_detect",
            "action_id": "a1",
            "template": "images\\boss.png",
            "region": [1, 2, 3, 4],
            "interval_ms": 120,
            "threshold": 0.96,
            "jump_action_id": "a9",
        })
        self.assertEqual(obj["name"], "boss")
        self.assertEqual(obj["interval_ms"], 1000)
        self.assertAlmostEqual(obj["threshold"], 0.96)
        self.assertEqual(obj["after_action"], "click_match")
        self.assertEqual(obj["region"], [1, 2, 3, 4])

    def test_module_ref_reads_repository_object(self):
        modules = {
            "m1": new_action_module(name="引用模块", category="script_global", recognition_key="r"),
            "r": new_recognition_module(recognize="text", expected_text="开始", region=[5, 6, 7, 8]),
        }
        obj = script_guard_object({
            "type": "global_detect", "action_id": "a2",
            "module_ref": True, "module_key": "m1",
        }, modules)
        self.assertEqual(obj["recognize"], "text")
        self.assertEqual(obj["expected_text"], "开始")
        modules["r"]["expected_text"] = "结束"
        self.assertEqual(obj["recognition_module"]["expected_text"], "开始")

    def test_disabled_module_is_skipped_and_missing_module_is_reported(self):
        self.assertIsNone(script_guard_object(
            {"type": "global_detect", "module_ref": True, "module_key": "m1"},
            {"m1": new_action_module(name="x", enabled=False)}))
        with self.assertRaisesRegex(ValueError, "动作模块不存在：nope"):
            script_guard_object({"type": "global_detect", "module_ref": True, "module_key": "nope"}, {})
        self.assertIsNone(script_guard_object({"type": "key", "template": "a.png"}))
        self.assertIsNone(script_guard_object({"type": "global_detect"}))

    def test_inline_trigger_defaults_do_not_click(self):
        obj = inline_guard_object({"template": "t.png"}, default_name="脚本触发",
                                  action="continue")
        self.assertEqual(obj["after_action"], "continue")
        self.assertEqual(obj["name"], "t")


class RegisterActionsTests(unittest.TestCase):
    def setUp(self):
        self.service = GuardService(clock=lambda: 0.0)

    def test_row_range_limits_registration(self):
        actions = [
            {"type": "key", "key": "a"},
            {"type": "global_detect", "action_id": "g1", "template": "one.png"},
            {"type": "global_detect", "action_id": "g2", "template": "two.png"},
        ]
        keys = self.service.register_actions(actions, start_row=2, end_row=2)
        self.assertEqual(keys, ["script:g2"])
        self.assertEqual(len(self.service.guards), 1)
        self.assertEqual(self.service.guards[0].key, "script:g2")

    def test_hit_carries_scope_jump_and_click_count(self):
        actions = [
            {"type": "global_detect", "action_id": "g1", "template": "one.png",
             "jump_action_id": "g2", "click_count": 3},
            {"type": "global_detect", "action_id": "g2", "template": "two.png"},
        ]
        keys = self.service.register_actions(actions)
        self.assertEqual(len(keys), 2)
        hit = self.service._build_hit(
            self.service.guards[0], {"center_x": 10, "center_y": 20}, kind="success")
        self.assertEqual(hit["jump_action_id"], "g2")
        self.assertEqual(hit["click"], [10, 20])
        self.assertEqual(hit["click_count"], 3)
        self.assertIn("g1", hit["scope_action_ids"])
        self.assertIn("g2", hit["scope_action_ids"])

    def test_trigger_replay_skips_click_and_clears(self):
        replay = {"actions": [{"type": "delay", "ms": 1}], "hwnd": 7,
                  "source_screen": None, "activation_hwnd": 9,
                  "activate_target": True}
        keys = self.service.register_trigger(
            {"template": "t.png", "interval_ms": 500},
            key="script-trigger", replay=replay)
        self.assertEqual(keys, ["script-trigger"])
        hit = self.service._build_hit(
            self.service.guards[0], {"center_x": 1, "center_y": 2}, kind="success")
        self.assertNotIn("click", hit)
        self.assertEqual(hit["actions"], replay["actions"])
        self.assertEqual(hit["activation_hwnd"], 9)
        self.assertTrue(hit["activate_target"])
        self.service.clear_keys(keys)
        self.assertEqual(self.service.guards, [])


class _FakePlayer(MacroPlayer):
    def __init__(self):
        super().__init__()
        self.stop_event.wait = Mock(side_effect=lambda _seconds: self.stop_event.set() or True)
        self.handled = []

    def wait_while_paused(self):
        return None

    def handle_guard_hit(self, hit):
        self.handled.append(hit)


class _FakeGuardService:
    def __init__(self):
        self.registered = []
        self.cleared = []
        self.hit = {"kind": "success", "actions": [{"type": "delay", "ms": 1}]}

    def register_trigger(self, trigger, *, source="script", key="trigger", replay=None):
        self.registered.append((trigger, source, key, replay))
        return ["script-trigger"]

    def poll(self):
        hit, self.hit = self.hit, None
        return hit

    def clear_keys(self, keys):
        self.cleared.append(list(keys))


class StandaloneMonitorTests(unittest.TestCase):
    def _playback(self, service):
        playback = PlaybackService.__new__(PlaybackService)
        playback.player = _FakePlayer()
        playback._script_guard_service = service
        playback._script_trigger = {"template": "t.png"}
        playback._heartbeat = lambda: None
        playback.events = []
        playback._emit = lambda kind, **payload: playback.events.append((kind, payload))
        return playback

    def test_trigger_guard_stays_alive_after_body(self):
        service = _FakeGuardService()
        playback = self._playback(service)
        playback._monitor_standalone_trigger(
            actions=[{"type": "delay", "ms": 1}], hwnd=None, activate_target=True,
            activation_hwnd=None, source_screen=None)
        self.assertEqual(len(service.registered), 1)
        _trigger, source, key, replay = service.registered[0]
        self.assertEqual((source, key), ("script-trigger", "script-trigger"))
        self.assertEqual(replay["actions"], [{"type": "delay", "ms": 1}])
        self.assertEqual(len(playback.player.handled), 1)
        self.assertEqual(service.cleared, [["script-trigger"]])
        self.assertTrue(any(kind == "status" and "全局检测运行中" in payload.get("text", "")
                            for kind, payload in playback.events))

    def test_no_trigger_means_no_monitoring(self):
        service = _FakeGuardService()
        playback = self._playback(service)
        playback._script_trigger = None
        playback._monitor_standalone_trigger(
            actions=[], hwnd=None, activate_target=True,
            activation_hwnd=None, source_screen=None)
        self.assertEqual(service.registered, [])

    def test_run_modes_skip_global_rows_and_post_script_monitor_when_disabled(self):
        script = MacroScript(name="脚本", actions=[{"type": "delay", "ms": 1}])
        for mode in ({}, {"single_action": True}, {"segment": (0, 0), "segment_repeats": 2}):
            with self.subTest(mode=mode):
                playback = PlaybackService()
                playback.player = Mock(stop_event=threading.Event())
                playback._monitor_standalone_trigger = Mock()
                def start(label, job, *, execution_hwnd=None, execution_kind='background'):
                    self.assertEqual((label, execution_hwnd, execution_kind), ('脚本', None, 'script'))
                    return job()['ok']
                playback._start = Mock(side_effect=start)
                self.assertTrue(playback.start_script(script, enable_script_globals=False, **mode))
                playback._start.assert_called_once()
                self.assertEqual(playback.player.play.call_count, mode.get("segment_repeats", 1))
                for call in playback.player.play.call_args_list:
                    self.assertEqual(call.args, (script.actions,))
                    self.assertIs(call.kwargs["enable_script_globals"], False)
                playback._monitor_standalone_trigger.assert_not_called()


    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(mode=st.sampled_from(('default', 'single', 'segment')), enabled=st.booleans(),
           repeats=st.integers(-2, 4), segment_repeats=st.integers(-2, 4))
    def test_script_globals_follow_explicit_mode_and_selection(self, mode, enabled, repeats, segment_repeats):
        script = MacroScript(name='fixture', actions=[{'type': 'delay', 'ms': 1}])
        playback = PlaybackService()
        playback.player.play = Mock()
        playback._monitor_standalone_trigger = Mock()
        def start(label, job, *, execution_hwnd=None, execution_kind='background'):
            self.assertEqual((label, execution_hwnd, execution_kind), ('fixture', 7, 'script'))
            return job()['ok']
        playback._start = Mock(side_effect=start)
        options = {'single_action': True} if mode == 'single' else (
            {'segment': (0, 0), 'segment_repeats': segment_repeats} if mode == 'segment' else {})
        self.assertTrue(playback.start_script(script, repeats=repeats, hwnd=7,
                                             enable_script_globals=enabled, **options))
        playback._start.assert_called_once()
        self.assertEqual(playback.player.play.call_count,
                         max(1, segment_repeats) if mode == 'segment' else 1)
        for invocation in playback.player.play.call_args_list:
            self.assertEqual(invocation.args, (script.actions,))
            self.assertIs(invocation.kwargs['enable_script_globals'], enabled)
            self.assertEqual(invocation.kwargs['repeats'], 1 if mode == 'segment' else max(1, repeats))
        if enabled and mode == 'default':
            playback._monitor_standalone_trigger.assert_called_once()
            self.assertEqual(playback._monitor_standalone_trigger.call_args.kwargs['actions'], script.actions)
        else:
            playback._monitor_standalone_trigger.assert_not_called()
        self.assertEqual(script.actions, [{'type': 'delay', 'ms': 1}])


class ScopeCallbackTests(unittest.TestCase):
    def test_scope_callbacks_are_forwarded_and_errors_are_logged(self):
        playback = PlaybackService.__new__(PlaybackService)
        playback.events = []
        playback._emit = lambda kind, **payload: playback.events.append((kind, payload))
        entered = []
        playback._script_scope_enter = lambda actions, origin, last: entered.append(
            (list(actions), origin, last))
        playback._script_scope_exit = lambda keys: entered.append(tuple(keys))
        self.assertEqual(playback._enter_script_scope([{"type": "key"}], 3, 8), None)
        self.assertEqual(entered, [([{"type": "key"}], 3, 8)])
        playback._exit_script_scope(["script:g1"])
        self.assertEqual(entered[-1], ("script:g1",))

        def boom(*_args, **_kwargs):
            raise RuntimeError("仓库读取失败")

        playback._script_scope_enter = boom
        self.assertIsNone(playback._enter_script_scope([], 0, None))
        self.assertTrue(any("脚本全局检测注册失败" in payload.get("text", "")
                            for kind, payload in playback.events))


if __name__ == "__main__":
    unittest.main()
