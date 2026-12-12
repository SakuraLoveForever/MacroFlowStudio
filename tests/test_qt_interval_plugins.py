"""Background contracts for timed plugins and workflow guard registration."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from macroflow.core.models import Workflow
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.services.guards import GuardService
from macroflow.services.interval_plugins import (
    SETTINGS_KEY,
    IntervalPluginService,
    condition_candidates,
    interval_display,
    interval_ms,
    module_condition_matches,
    period_display,
    period_ms,
    recognition_condition,
)


class IntervalMathTests(unittest.TestCase):
    def test_interval_round_trip(self):
        self.assertEqual(interval_ms("1", "s"), 1000)
        self.assertEqual(interval_ms("2.5", "min"), 150_000)
        self.assertEqual(interval_ms("1", "h"), 3_600_000)
        self.assertEqual(interval_display(3_600_000), ("1", "h"))
        self.assertEqual(interval_display(60_000), ("1", "min"))
        self.assertEqual(interval_display(90_000), ("90", "s"))

    def test_interval_rejects_out_of_range(self):
        for value, unit in (("0.5", "s"), ("366", "h" * 24), ("0", "min")):
            with self.subTest(value=value, unit=unit), self.assertRaises(ValueError):
                interval_ms(value, unit)
        with self.assertRaises(ValueError):
            interval_ms("1", "d")

    def test_period_round_trip_and_limits(self):
        self.assertEqual(period_ms("1", "30"), 5_400_000)
        self.assertEqual(period_display(5_400_000), ("1", "30"))
        self.assertEqual(period_display(3_600_000), ("1", "0"))
        for hours, minutes in (("0", "0"), ("1", "60"), ("8761", "0")):
            with self.subTest(hours=hours, minutes=minutes), self.assertRaises(ValueError):
                period_ms(hours, minutes)


def module(**overrides):
    obj = {"name": "确认按钮", "category": "switch", "recognize": "image",
           "template": "images\\a.png", "region": [1, 2, 3, 4]}
    obj.update(overrides)
    return obj


class ConditionTests(unittest.TestCase):
    def test_candidates_only_image_or_text_in_four_categories(self):
        modules = {
            "a": new_recognition_module(name="乙"),
            "b": new_recognition_module(name="甲", recognize="text"),
            "c": new_recognition_module(name="数字", recognize="number"),
            "d": new_action_module(name="脚本", category="script_global", recognition_key='a'),
        }
        self.assertEqual([key for key, _ in condition_candidates(modules)], ["a", "b", "d"])

    def test_recognition_condition_maps_type(self):
        modules = {"a": new_recognition_module(), "b": new_recognition_module(recognize="text")}
        self.assertEqual(recognition_condition({"module_key": "a"}, modules)["type"], "image_match")
        self.assertEqual(recognition_condition({"module_key": "b"}, modules)["type"], "ocr_match")
        with self.assertRaisesRegex(ValueError, "图片或文字"):
            recognition_condition({"module_key": "missing"}, modules)

    def test_module_condition_rejects_unsupported_modules(self):
        with self.assertRaisesRegex(ValueError, "不存在"):
            module_condition_matches(None)
        with self.assertRaisesRegex(ValueError, "只支持"):
            module_condition_matches(module(recognize="process"))
        with self.assertRaisesRegex(ValueError, "模板"):
            module_condition_matches(module(template=""))


class PluginFocusTests(unittest.TestCase):
    """插件动作不能收走这一轮脚本的专注锁。"""

    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    def make_context(self, started=True, succeeded=True):
        import threading
        from types import SimpleNamespace
        from unittest import mock
        from macroflow.ui.qt.context import AppContext

        playback = mock.Mock()
        playback._lock = threading.RLock()
        playback.running = False
        playback.play_actions.return_value = started
        playback.succeeded.return_value = succeeded
        playback.focus_enabled = True
        playback.player = SimpleNamespace()
        context = AppContext.__new__(AppContext)
        context.playback = playback
        context.bound_window = None
        context._workflow_run_options = {"start_index": 0}
        context.settings = {"focus_mode_enabled": True}
        context._plugin_round = False
        context._policy_logs = []
        context._append_log = context._policy_logs.append
        return context, playback

    # 方法在类上，__new__ 出来的实例上直接取类属性调用。

    def test_plugin_actions_run_without_the_focus_lock(self):
        context, playback = self.make_context()
        seen = []
        playback.play_actions.side_effect = lambda *a, **k: seen.append(playback.focus_enabled) or True
        from macroflow.ui.qt.context import AppContext
        self.assertTrue(AppContext._perform_plugin_actions(context, [{"type": "delay"}], "插件"))
        self.assertEqual(seen, [False])
        self.assertTrue(playback.focus_enabled)
        self.assertIs(playback.player._background_no_focus, True)
        self.focus_protection.assert_called_once_with(False)
        self.assertEqual(len(context._policy_logs), 1)

    def test_a_plugin_run_keeps_focus_mode_on_for_the_next_script(self):
        # play_actions 会关掉这个开关，插件块要还原成用户的真实设置，
        # 否则下一轮脚本不会再锁键鼠。
        context, playback = self.make_context()
        from macroflow.ui.qt.context import AppContext
        AppContext._perform_plugin_actions(context, [{"type": "delay"}], "插件")
        self.assertTrue(playback.focus_enabled)

    def test_a_rejected_plugin_run_restores_the_lock(self):
        context, playback = self.make_context(started=False)
        from macroflow.ui.qt.context import AppContext
        self.assertFalse(AppContext._perform_plugin_actions(context, [{"type": "delay"}], "插件"))
        self.assertTrue(playback.focus_enabled)


class PluginRoundTests(unittest.TestCase):
    """定时插件自己那一轮不能被当成宿主这一轮结束。"""

    def make_context(self, *, plugin_round=False, between=False):
        from unittest import mock
        from macroflow.ui.qt.context import AppContext

        playback = mock.Mock()
        playback._between_actions_running = between
        context = AppContext.__new__(AppContext)
        context.playback = playback
        context.interval_plugins = mock.Mock()
        context._plugin_round = plugin_round
        context._pending_workflow_restart = 0
        return context, playback

    def test_a_plugin_round_does_not_disarm_the_plugins(self):
        from macroflow.ui.qt.context import AppContext
        context, _ = self.make_context(plugin_round=True)
        context._append_log = lambda text: None
        context.statusChanged = _Emitter()
        context.guard_service = _Bag()
        context.recovery = _Bag()
        context._user_stopped = False
        context._resume_workflow_restart = lambda: None
        context.playbackEvent = _Emitter()
        context.settings = {"sound_enabled": False}
        AppContext._on_playback_event(context, {"kind": "finished", "ok": True})
        context.interval_plugins.disarm_all.assert_not_called()

    def test_host_round_finish_disarms_the_plugins(self):
        from macroflow.ui.qt.context import AppContext
        context, _ = self.make_context(plugin_round=False)
        context._append_log = lambda text: None
        context.statusChanged = _Emitter()
        context.guard_service = _Bag()
        context.recovery = _Bag()
        context._user_stopped = False
        context._resume_workflow_restart = lambda: None
        context.playbackEvent = _Emitter()
        context.settings = {"sound_enabled": False}
        AppContext._on_playback_event(context, {"kind": "finished", "ok": True})
        context.interval_plugins.disarm_all.assert_called_once_with()

    def test_an_intermediate_run_keeps_the_plugins_armed(self):
        from macroflow.ui.qt.context import AppContext
        context, _ = self.make_context()
        context._append_log = lambda text: None
        context.statusChanged = _Emitter()
        context.guard_service = _Bag()
        context.recovery = _Bag()
        context._user_stopped = False
        context._resume_workflow_restart = lambda: None
        context.playbackEvent = _Emitter()
        context.settings = {"sound_enabled": False}
        AppContext._on_playback_event(
            context, {"kind": "finished", "ok": True, "last_run": False})
        context.interval_plugins.disarm_all.assert_not_called()

    def test_a_plugin_round_skips_the_boundary_wake(self):
        from macroflow.ui.qt.context import AppContext
        context, _ = self.make_context(plugin_round=True, between=True)
        AppContext._sweep_interval_plugins(context)
        context.interval_plugins.wake.assert_not_called()

    def test_the_host_round_wakes_the_plugins(self):
        from macroflow.ui.qt.context import AppContext
        context, _ = self.make_context(plugin_round=False)
        AppContext._sweep_interval_plugins(context)
        context.interval_plugins.wake.assert_called_once_with()

    def test_other_plugins_wait_while_a_plugin_round_is_active(self):
        from macroflow.ui.qt.context import AppContext
        context, playback = self.make_context(plugin_round=True)
        playback.running = True
        playback.paused = False
        context.recording = _Bag(running=False)
        context._hotkey_thread = None
        self.assertTrue(AppContext._plugins_busy(context))


class _Emitter:
    def emit(self, *args, **kwargs):
        pass


class _Bag:
    """任意字段的替身；未定义的属性一律返回可调用的空实现。"""

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class ServiceRepositoryTests(unittest.TestCase):
    def make_service(self, settings=None):
        self.settings = {} if settings is None else settings
        self.saved = 0
        self.states = 0
        self.logs = []
        service = IntervalPluginService(
            self.settings,
            save_settings=self.save_count,
            recognize=lambda condition: True,
            perform=lambda actions, label: True,
            busy=lambda: False,
            on_log=self.logs.append,
            on_state=self.state_count,
            clock=lambda: 0.0,
        )
        service.module_keys = {"a"}
        return service

    def save_count(self):
        self.saved += 1

    def state_count(self):
        self.states += 1

    def test_save_persists_into_settings_and_reloads(self):
        service = self.make_service()
        plugin = service.save({
            "id": "plugin-1", "name": "定时检查", "enabled": True,
            "condition": {"module_key": "a", "module_ref": True},
            "actions": [{"type": "notice", "text": "hi"}],
        })
        self.assertEqual(plugin.config["interval_ms"], 3_600_000)
        self.assertEqual(self.settings[SETTINGS_KEY][0]["name"], "定时检查")
        self.assertEqual(self.saved, 1)
        self.assertEqual(self.states, 1)
        reloaded = self.make_service(self.settings)
        self.assertEqual(len(reloaded.configs()), 1)
        self.assertEqual(reloaded.configs()[0]["id"], "plugin-1")

    def test_save_requires_name_and_valid_interval(self):
        service = self.make_service()
        with self.assertRaisesRegex(ValueError, "名称"):
            service.save({"name": "  "})
        with self.assertRaises(ValueError):
            service.save({"name": "坏", "interval_ms": 10})

    def test_toggle_and_delete_persist(self):
        service = self.make_service()
        service.save({"id": "p", "name": "插件", "condition": {"module_key": "a"},
                      "actions": [{"type": "notice", "text": "x"}]})
        self.assertTrue(service.toggle("p", False))
        self.assertFalse(self.settings[SETTINGS_KEY][0].get("enabled", True))
        self.assertEqual(service.status("p"), "未启用")
        self.assertTrue(service.delete("p"))
        self.assertEqual(self.settings[SETTINGS_KEY], [])
        self.assertFalse(service.delete("p"))

    def test_save_refuses_a_condition_module_that_is_gone(self):
        service = self.make_service()
        service.module_keys = {"b"}
        with self.assertRaisesRegex(ValueError, "条件模块"):
            service.save({"id": "p", "name": "插件", "condition": {"module_key": "a"},
                          "actions": [{"type": "notice", "text": "x"}]})
        self.assertEqual(self.settings.get(SETTINGS_KEY), None)

    def test_a_repeated_pause_does_not_freeze_the_countdown_twice(self):
        service = self.make_service({"interval_condition_plugins": [{
            "id": "p1", "name": "检查", "enabled": True, "interval_ms": 60_000,
            "condition": {"module_key": "a", "module_ref": True},
            "actions": [{"type": "notice", "text": "hi"}],
        }]})
        plugin = service._plugins[0]
        service.pause()
        started = plugin._paused_at
        service.pause()
        self.assertEqual(plugin._paused_at, started)
        service.resume()
        self.assertFalse(plugin._paused)

    def test_reloading_while_paused_freezes_the_new_plugin(self):
        settings = {"interval_condition_plugins": [{
            "id": "p1", "name": "检查", "enabled": True, "interval_ms": 60_000,
            "condition": {"module_key": "a", "module_ref": True},
            "actions": [{"type": "notice", "text": "hi"}],
        }]}
        service = self.make_service(settings)
        service.pause()
        service.load()
        self.assertTrue(all(plugin._paused for plugin in service._plugins))

    def test_toggling_while_paused_keeps_the_new_countdown_frozen(self):
        service = self.make_service({"interval_condition_plugins": [{
            "id": "p1", "name": "检查", "enabled": False, "interval_ms": 60_000,
            "condition": {"module_key": "a", "module_ref": True},
            "actions": [{"type": "notice", "text": "hi"}],
        }]})
        service.pause()
        self.assertTrue(service.toggle("p1", True))
        plugin = service.plugin("p1")
        self.assertTrue(plugin.armed)
        self.assertTrue(plugin._paused)

    def test_corrupt_entries_are_skipped_with_a_log(self):
        settings = {SETTINGS_KEY: [{"name": "坏", "interval_ms": 5},
                                   {"id": "ok", "name": "好", "condition": {"module_key": "a"},
                                    "actions": [{"type": "notice", "text": "x"}]}]}
        service = self.make_service(settings)
        self.assertEqual([config["id"] for config in service.configs()], ["ok"])
        self.assertTrue(self.logs)

    def test_cancelled_claims_never_reach_the_player(self):
        from unittest.mock import Mock
        for cancel in ('disarm', 'delete', 'reload', 'shutdown', 'edit'):
            with self.subTest(cancel=cancel):
                service = self.make_service()
                now = [0.0]
                service.clock = lambda: now[0]
                plugin = service.save({
                    'id': 'p', 'name': '检查', 'enabled': True, 'interval_ms': 1000,
                    'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice'}],
                })
                now[0] = 1.0
                plugin.check(lambda condition: True)
                claimed = plugin.claim()
                if cancel == 'disarm':
                    service.disarm_all()
                elif cancel == 'delete':
                    service.delete('p')
                elif cancel == 'reload':
                    service.load()
                elif cancel == 'shutdown':
                    service.shutdown()
                else:
                    service.save(plugin.config)
                self.assertFalse(plugin.valid(claimed['generation']))
                service.perform = Mock()
                service._execute(plugin, claimed)
                service.perform.assert_not_called()

    def test_editing_existing_plugin_while_paused_restarts_its_frozen_interval(self):
        service = self.make_service()
        now = [0.0]
        service.clock = lambda: now[0]
        config = {
            'id': 'p', 'name': '检查', 'enabled': True, 'interval_ms': 1000,
            'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice'}],
        }
        plugin = service.save(config)
        service.pause()
        now[0] = 10.0
        service.save(config)
        now[0] = 20.0
        service.resume()
        self.assertEqual(plugin.next_check, 21.0)

    def test_new_run_after_paused_stop_has_an_active_timer(self):
        service = self.make_service()
        now = [0.0]
        service.clock = lambda: now[0]
        plugin = service.save({
            'id': 'p', 'name': '检查', 'enabled': True, 'interval_ms': 1000,
            'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice'}],
        })
        service.pause()
        service.disarm_all()
        service.arm_all()
        now[0] = 1.0
        plugin.check(lambda condition: True)
        self.assertIsNotNone(plugin.claim())
        self.assertFalse(service._frozen)

    def test_inline_claim_executes_in_host_player_and_completes_its_timer(self):
        from unittest.mock import Mock
        from macroflow.execution.player import MacroPlayer
        service = self.make_service()
        now = [0.0]
        service.clock = lambda: now[0]
        plugin = service.save({
            'id': 'p', 'name': '检查', 'enabled': True, 'interval_ms': 1000,
            'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice', 'text': 'inline'}],
        })
        now[0] = 1.0
        with patch.object(service, '_spawn') as spawn:
            hit = service.claim_hit(hwnd=123)
            self.assertEqual(hit['hwnd'], 123)
            self.assertTrue(hit['_plugin_valid']())
            self.assertTrue(hit['condition_result'])
            self.assertIsNone(service.claim_hit())
            player = MacroPlayer(guard_settle_ms=0, on_notice=Mock())
            player.handle_guard_hit(hit)
            player.on_notice.assert_called_once()
            spawn.assert_not_called()
        self.assertFalse(plugin.running)
        self.assertEqual(plugin.next_check, 2.0)

    def test_inline_claim_cannot_run_after_cancellation(self):
        from unittest.mock import Mock
        from macroflow.execution.player import MacroPlayer
        service = self.make_service()
        plugin = service.save({
            'id': 'p', 'name': '检查', 'enabled': True, 'interval_ms': 1000,
            'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice'}],
        })
        plugin.clock = lambda: 1.0
        hit = service.claim_hit()
        service.disarm_all()
        self.assertFalse(hit['_plugin_valid']())
        player = MacroPlayer(guard_settle_ms=0, on_notice=Mock())
        player.handle_guard_hit(hit)
        player.on_notice.assert_not_called()

    def test_new_plugin_saved_while_paused_gets_a_full_interval_after_resume(self):
        service = self.make_service()
        now = [0.0]
        service.clock = lambda: now[0]
        service.pause()
        now[0] = 10.0
        plugin = service.save({
            "id": "p", "name": "检查", "enabled": True, "interval_ms": 1000,
            "condition": {"module_key": "a"},
            "actions": [{"type": "notice", "text": "hi"}],
        })
        now[0] = 20.0
        service.resume()
        # The countdown restarts from the resume, not from the save made while frozen.
        self.assertAlmostEqual(plugin.next_check, 21.0)
        plugin.check(lambda condition: True)
        self.assertFalse(plugin.ready)
        now[0] = 21.0
        plugin.check(lambda condition: True)
        self.assertTrue(plugin.ready)

    def test_pause_during_recognition_prevents_claiming_actions(self):
        service = self.make_service()
        service.clock = lambda: 0.0
        plugin = service.save({
            "id": "p", "name": "检查", "enabled": True, "interval_ms": 1000,
            "condition": {"module_key": "a"},
            "actions": [{"type": "notice", "text": "hi"}],
        })
        plugin.clock = lambda: 2.0
        self.pause_during_recognition = False
        service._paused = lambda: service._frozen or self.pause_during_recognition

        def recognize(condition):
            self.pause_during_recognition = True
            service.pause()
            return True

        service.recognize = recognize
        with patch.object(service, "_spawn") as spawn:
            service._sweep()
        spawn.assert_not_called()
        self.assertFalse(plugin.running)


class GuardRegistrationTests(unittest.TestCase):
    def test_workflow_module_steps_resolve_repository_objects(self):
        workflow = Workflow(name="流程", steps=[{
            "kind": "global_module", "step_id": "s1", "config": {"module_key": "images\\a.png"},
        }])
        service = GuardService(clock=lambda: 0.0)
        with patch("macroflow.services.guards.load_module_objects", return_value={
            'images\\a.png': new_action_module(name='确认按钮', recognition_key='recognition'),
            'recognition': new_recognition_module(template='images/a.png', region=[1, 2, 3, 4]),
        }):
            self.assertEqual(service.register_workflow(workflow), 1)
        self.assertEqual(service.guards[0].key, "images\\a.png")
        self.assertEqual(service.guards[0].interval_ms, 3000)

    def test_process_absence_step_registers_restart_guard(self):
        workflow = Workflow(name="流程", steps=[{
            "kind": "global_module", "step_id": "abc",
            "config": {"plugin": "process_absence_restart", "process_name": "game.exe",
                       "duration_ms": 60_000},
        }])
        service = GuardService(clock=lambda: 0.0)
        self.assertEqual(service.register_workflow(workflow), 1)
        guard = service.guards[0]
        self.assertEqual(guard.key, "plugin:abc")
        self.assertEqual(guard.obj["recognize"], "process")
        self.assertEqual(guard.obj["not_found_timeout_ms"], 60_000)
        self.assertEqual(guard.interval_ms, 500)
        self.assertEqual(guard.obj["on_timeout_actions"][0]["type"], "restart_workflow")

    def test_paused_guard_service_returns_no_hits(self):
        service = GuardService(clock=lambda: 0.0)
        service.register_module("m", module())
        service.paused = True
        self.assertIsNone(service.poll())


if __name__ == "__main__":
    unittest.main()
