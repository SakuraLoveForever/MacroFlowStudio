"""Pure background tests for the Qt-era service layer.

No Tk root, QApplication, widget, window, screenshot or application entry point
is created here.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from macroflow.execution.player import MacroPlayer
from macroflow.services.actions import (
    ACTION_GROUPS,
    ACTION_SPECS,
    action_defaults,
    action_summary,
    validate_action,
)
from macroflow.services.guards import GuardService
from macroflow.services.execution_preview import execution_preview
from macroflow.services.module_probe import normalize_region, recognize_module_once
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.services.workflow import workflow_step_label


class ActionCatalogueTests(unittest.TestCase):
    def test_every_action_has_unique_menu_placement_and_nonempty_summary(self):
        grouped = [key for keys in ACTION_GROUPS.values() for key in keys]
        self.assertEqual(len(grouped), len(set(grouped)))
        self.assertEqual(set(grouped), set(ACTION_SPECS))
        # Raw catalogue groups precede the editor's visible-tab merging/filtering.
        expected = {
            "键鼠输入": ("key_press", "key", "key_sequence", "text", "click", "repeat_click",
                         "mouse_move", "mouse_button", "turn", "scroll", "scroll_sequence"),
            "识别与检测": ("image_match", "global_detect", "text_ocr", "ocr_compare",
                           "multi_condition_click", "row_list_condition_click", "match_click"),
            "流程与等待": ("delay", "block", "page", "jump", "jump_current_script_last",
                           "end_current_script", "restart_workflow", "notice", "comment"),
            "等待与状态": ("ssjj_wait_mobs_absent",),
            "脚本与插件": ("background_query", "script_ref", "python_script", "ssjj_create_and_join_room"),
            "窗口与系统": ("activate_window", "rebind_window", "open_app", "close_app",
                           "ssjj_account_login", "set_resolution"),
            "录制与跑图": ("recorded_input", "ssjj_recording", "ssjj_route", "ssjj_mojin_navigate"),
            "战斗与自瞄": ("ssjj_aim",),
            "旧动作（已合并）": ("ssjj_mojin_aim_start", "ssjj_mojin_aim_stop", "ssjj_challenge_aim", "close_process"),
        }
        self.assertEqual(tuple(ACTION_GROUPS), tuple(expected))
        self.assertEqual(ACTION_GROUPS, expected)

    def test_live_module_reference_uses_registered_name_without_snapshot(self):
        action = {
            "type": "image_match",
            "module_ref": True,
            "module_key": "module:test",
            "on_found": "continue",
            "on_timeout": "continue",
        }
        with patch(
            "macroflow.core.storage.registered_module_object",
            return_value={"name": "结算关闭", "template": "images/部分/结算关闭.png"},
        ):
            _kind, detail, _delay = action_summary(action)
        self.assertIn("结算关闭", detail)
        self.assertNotIn("模块已失效", detail)
        for key in ACTION_SPECS:
            action = action_defaults(key)
            if key in {"ssjj_route", "ssjj_recording"}:
                # 轨迹动作只能由录制器生成，新建出来是空壳，退回延时。
                self.assertEqual(action["type"], "delay")
                continue
            self.assertEqual(action["type"], key)
            self.assertTrue(action["action_id"])
            label, detail, delay = action_summary(action)
            self.assertTrue(label)
            self.assertIn("ms", delay)
            self.assertIsInstance(detail, str)

    def test_defaults_are_deep_copied(self):
        first = action_defaults("key_sequence")
        second = action_defaults("key_sequence")
        first["keys"] = "B"
        self.assertEqual(second["keys"], "A")

    def test_required_fields_are_validated_for_common_actions(self):
        self.assertIn("请输入文本。", validate_action(action_defaults("text")))
        self.assertTrue(validate_action(action_defaults("script_ref")))
        self.assertTrue(validate_action(action_defaults("image_match")))
        key = action_defaults("key")
        self.assertEqual(validate_action(key), [])

    def test_jump_target_validation_can_be_deferred_or_strict(self):
        jump = action_defaults("jump")
        self.assertEqual(validate_action(jump), [])
        self.assertIn("请选择跳转目标。", validate_action(jump, require_targets=True))
        jump["jump_action_id"] = "missing"
        self.assertTrue(validate_action(jump, require_targets=True, action_ids={"other"}))


class SessionTests(unittest.TestCase):
    def test_script_undo_redo_and_copy_preserve_valid_ids(self):
        session = ScriptSession.new("测试")
        source = session.add_action(action_defaults("comment"))
        coefficient = session.add_action(action_defaults("delay"))
        self.assertEqual((source, coefficient), (0, 1))
        session.update_action(0, {**session.actions[0], "text": "changed"})
        self.assertTrue(session.undo())
        self.assertEqual(session.actions[0]["text"], "")
        self.assertTrue(session.redo())
        self.assertEqual(session.actions[0]["text"], "changed")
        session.duplicate_indices([0])
        ids = [action["action_id"] for action in session.actions]
        self.assertEqual(len(ids), len(set(ids)))

    def test_removing_target_keeps_jump_id_so_validation_reports_it(self):
        session = ScriptSession.new()
        target = session.add_action(action_defaults("comment"))
        jump = action_defaults("jump")
        jump["jump_action_id"] = session.actions[target]["action_id"]
        session.add_action(jump)
        session.remove_indices([0])
        self.assertEqual(session.actions[0]["jump_action_id"], jump["jump_action_id"])
        self.assertTrue(any("跳转" in error for error in session.validation_errors()))

    def test_workflow_undo_redo_and_step_ids(self):
        session = WorkflowSession.new("流程")
        session.add_step({"kind": "script", "script": "scripts/a.json"})
        session.add_step({"kind": "module", "action": {"type": "image_match", "module_key": "m"}})
        self.assertTrue(session.undo())
        self.assertEqual(len(session.steps), 1)
        self.assertTrue(session.redo())
        self.assertEqual(len(session.steps), 2)
        ids = [step["step_id"] for step in session.steps]
        self.assertEqual(len(ids), len(set(ids)))

    def test_workflow_labels_never_render_blank(self):
        self.assertIn("未设置", workflow_step_label({"kind": "script", "script": ""}))
        self.assertIn("未设置", workflow_step_label({"kind": "plugin", "plugin": ""}))
        self.assertIn("未设置", workflow_step_label({"kind": "module", "action": {}}))


class ModuleProbeTests(unittest.TestCase):
    def test_region_normalization(self):
        self.assertEqual(normalize_region([1, 2, 3, 4]), (1, 2, 3, 4))
        self.assertIsNone(normalize_region([]))
        with self.assertRaises(ValueError):
            normalize_region([1, 2, 0, 4])

    def test_pure_action_module_needs_no_screen(self):
        self.assertEqual(
            recognize_module_once({"category": "special", "pure_action": True})[1],
            "该模块无需识别，仅包含动作。",
        )

    def test_missing_process_name_is_reported(self):
        with self.assertRaises(ValueError):
            recognize_module_once({"recognize": "process", "process_name": ""})


class GuardServiceTests(unittest.TestCase):
    def _service(self, events):
        return GuardService(emit=lambda event: events.append(event), clock=lambda: 100.0)

    def test_process_guard_returns_hit_and_applies_cooldown(self):
        events = []
        service = self._service(events)
        service.register_module(
            "process:test",
            {
                "name": "进程检测",
                "enabled": True,
                "recognize": "process",
                "process_name": "explorer.exe",
                "interval_ms": 100,
                "cooldown_ms": 1000,
                "after_action": "continue",
                "on_success_actions": [{"type": "comment", "text": "hit"}],
            },
        )
        with patch("macroflow.services.guards.capture_bgr", return_value=(None, (0, 0))), \
                patch("macroflow.services.guards.running_process_names", return_value=["explorer.exe"]):
            hit = service.poll()
            self.assertIsNotNone(hit)
            self.assertEqual(hit["kind"], "success")
            self.assertTrue(hit["actions"])
            self.assertIsNone(service.poll())

    def test_recheck_module_waits_before_triggering(self):
        events = []
        now = [100.0]
        service = GuardService(emit=lambda event: events.append(event), clock=lambda: now[0])
        service.register_module(
            "recheck:test",
            {
                "name": "复查模块",
                "enabled": True,
                "recognize": "image",
                "recheck_enabled": True,
                "recheck_delay_ms": 5000,
                "interval_ms": 100,
                "after_action": "continue",
                "on_success_actions": [{"type": "comment", "text": "hit"}],
            },
        )
        with patch("macroflow.services.guards.capture_bgr", return_value=(None, (0, 0))), \
                patch.object(service, "_recognition", return_value=(True, {"center": [1, 2]}, "")):
            self.assertIsNone(service.poll())
            now[0] = 102.0
            service._next_sweep = 0.0
            self.assertIsNone(service.poll())
            # 等够时间的那次识别是复查本身，还要再识别一次仍命中才执行动作。
            now[0] = 106.0
            service._next_sweep = 0.0
            self.assertIsNone(service.poll())
            now[0] = 106.2
            service._next_sweep = 0.0
            hit = service.poll()
        self.assertIsNotNone(hit)
        self.assertEqual(hit["kind"], "success")

    def test_broken_guard_numbers_fall_back_instead_of_killing_the_sweep(self):
        events = []
        now = [100.0]
        service = GuardService(emit=lambda event: events.append(event), clock=lambda: now[0])
        service.register_module(
            "broken:test",
            {
                "name": "写坏的守卫",
                "enabled": True,
                "recognize": "text",
                "process_name": "explorer.exe",
                "interval_ms": 100,
                "hold_enabled": True,
                "hold_ms": "abc",
                "recheck_enabled": True,
                "recheck_delay_ms": "oops",
                "not_found_timeout_ms": "later",
                "after_action": "continue",
                "on_success_actions": [{"type": "comment", "text": "hit"}],
            },
        )
        with patch("macroflow.services.guards.capture_bgr", return_value=(None, (0, 0))), \
                patch.object(service, "_recognition", return_value=(True, None, "识别文字：确定")):
            # 坏掉的 hold_ms 当成 0，坏掉的 recheck_delay_ms 退回 5 秒：
            # 这一轮先开复查窗口，不产生命中。
            guard = service.guards[0]
            self.assertIsNone(service.poll())
            self.assertAlmostEqual(guard.recheck_started_at, 100.0)
            now[0] = 106.0
            service._next_sweep = 0.0
            guard.rechecked = True
            guard.recheck_started_at = None
            hit = service.poll()
        self.assertIsNotNone(hit)
        self.assertEqual(hit["kind"], "success")

    def test_broken_not_found_timeout_is_skipped_not_raised(self):
        service = self._service([])
        service.register_module(
            "broken:timeout",
            {
                "name": "写坏的守卫",
                "enabled": True,
                "recognize": "process",
                "process_name": "notepad.exe",
                "interval_ms": 100,
                "not_found_timeout_ms": "later",
                "after_action": "continue",
                "on_success_actions": [{"type": "comment", "text": "hit"}],
            },
        )
        with patch("macroflow.services.guards.capture_bgr", return_value=(None, (0, 0))), \
                patch("macroflow.services.guards.running_process_names", return_value=[]):
            self.assertIsNone(service.poll())

    def test_clearing_source_removes_only_that_group(self):
        service = self._service([])
        service.register_module("a", {"name": "A", "enabled": True,
                                      "recognize": "process", "process_name": "a.exe"},
                                source="script:1")
        service.register_module("b", {"name": "B", "enabled": True,
                                      "recognize": "process", "process_name": "b.exe"},
                                source="workflow")
        service.clear_source("script:1")
        self.assertEqual([guard.key for guard in service.guards], ["b"])


class OverlayInjectionTests(unittest.TestCase):
    def test_injected_overlay_does_not_touch_tk_overlay(self):
        calls = []
        player = MacroPlayer(on_overlay=lambda *args, **kwargs: calls.append((args, kwargs)))
        with patch("macroflow.ui.detect_overlay.show_overlay") as legacy:
            player._display_overlay(1, 2, 3, 4, label="5s", key="test")
        legacy.assert_not_called()
        self.assertEqual(calls[0][0], (1, 2, 3, 4))
        self.assertEqual(calls[0][1]["label"], "5s")


if __name__ == "__main__":
    unittest.main()

class ExecutionPreviewTests(unittest.TestCase):
    def test_script_preview_lists_rows_with_delays(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "预览脚本.json"
            path.write_text(json.dumps({
                "name": "预览脚本",
                "actions": [
                    {"type": "delay", "ms": 500, "delay_ms": 0, "action_id": "a1"},
                    {"type": "key", "key": "f1", "delay_ms": 200, "action_id": "a2"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            rows = execution_preview("script", path)
        self.assertEqual([row[0] for row in rows], ["1", "2"])
        self.assertIn("延时", rows[0][1])
        self.assertIn("等待 500 ms", rows[0][2])
        self.assertIn("200", rows[1][3])

    def test_workflow_preview_uses_step_labels(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "预览工作流.json"
            path.write_text(json.dumps({
                "name": "预览工作流",
                "steps": [
                    {"kind": "script", "script": "a.json", "repeats": 1, "step_id": "s1"},
                    {"kind": "module", "config": {"template": "b.png"}, "repeats": 1, "step_id": "s2"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            rows = execution_preview("workflow", path)
        self.assertEqual([row[0] for row in rows], ["1", "2"])
        self.assertTrue(any("脚本" in row[1] for row in rows))
