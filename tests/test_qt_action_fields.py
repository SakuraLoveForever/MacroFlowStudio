"""Static contract for Qt action editor fields (no widget construction)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.services.actions import action_row_index, action_summary, validate_action
from macroflow.ui.qt.action_editor import ActionDialog, BOUND_ACTIONS, FIELDS


class PythonActionSaveTests(unittest.TestCase):
    def test_python_path_saves_with_optional_module_bindings(self) -> None:
        path = "scripts/python/ssjj_rift_exit.py"
        for bindings, expected in ((" ", {}), ('{"开始": "module_id"}', {"开始": "module_id"})):
            with self.subTest(bindings=bindings):
                dialog = SimpleNamespace(
                    kind="python_script", action={"type": "python_script", "action_id": "kept"},
                    widgets={"path": Mock(value=Mock(return_value=path)),
                             "module_bindings": Mock(toPlainText=Mock(return_value=bindings))},
                    findChildren=Mock(return_value=[]), delay_spin=Mock(value=Mock(return_value=0)),
                    failure_check=None, failure_editor=None, banner=Mock(), accept=Mock(),
                )
                dialog._collect = lambda: ActionDialog._collect(dialog)

                ActionDialog._save(dialog)

                dialog.banner.show_message.assert_not_called()
                dialog.accept.assert_called_once_with()
                self.assertEqual(dialog.action, {"type": "python_script", "action_id": "kept",
                                                "path": path, "module_bindings": expected, "delay_ms": 0})


class ModuleRowFieldTests(unittest.TestCase):
    def test_bound_actions_have_palette_defaults(self) -> None:
        self.assertEqual(set(BOUND_ACTIONS), {"match_click", "close_process"})
        self.assertEqual(BOUND_ACTIONS["match_click"][2]["offset_x"], 0)
        self.assertEqual(BOUND_ACTIONS["close_process"][2]["process_name"], "")

    def test_match_click_exposes_offset_and_hold_fields(self) -> None:
        fields = {field[0]: field for field in FIELDS["match_click"]}
        self.assertEqual(set(fields), {"count", "hold_ms", "button", "offset_x", "offset_y"})
        self.assertEqual(fields["count"][2], "int")

    def test_close_process_exposes_process_fields(self) -> None:
        fields = {field[0]: field for field in FIELDS["close_process"]}
        self.assertEqual(set(fields), {"process_name"})

    def test_image_match_exposes_row_level_module_options(self) -> None:
        keys = [field[0] for field in FIELDS["image_match"]]
        for key in (
            "expected_number",
            "after_delay_ms",
            "found_jump_action_id",
            "timeout_jump_action_id",
            "blocking_timeout_enabled",
            "blocking_timeout_ms",
        ):
            self.assertIn(key, keys)

    def test_optional_number_kind_is_used_for_expected_number(self) -> None:
        field = next(item for item in FIELDS["image_match"] if item[0] == "expected_number")
        self.assertEqual(field[2], "int_optional")

    def test_validation_requires_jump_targets_for_module_row(self) -> None:
        action = {
            "type": "image_match",
            "delay_ms": 0,
            "module_key": "module_1",
            "on_found": "jump",
            "on_timeout": "continue",
        }
        errors = validate_action(action, require_targets=True)
        self.assertTrue(any("跳转目标" in error for error in errors))
        action["found_jump_action_id"] = "target_1"
        self.assertFalse([e for e in validate_action(action, require_targets=True) if "跳转目标" in e])


class PostMatchAndFallbackFieldTests(unittest.TestCase):
    def test_image_match_exposes_wait_click_and_fallback_options(self) -> None:
        keys = {field[0]: field for field in FIELDS["image_match"]}
        for key in (
            "region_mode",
            "interval_ms",
            "wait_forever",
            "found_delay_ms",
            "timeout_delay_ms",
            "click_target",
            "click_point",
            "button",
            "show_result_notice",
            "fallback_template",
            "fallback_switch_ms",
            "fallback_region_mode",
            "fallback_region",
            "fallback_click",
            "fallback_on_match",
        ):
            self.assertIn(key, keys)
        self.assertEqual(keys["interval_ms"][5], 3000)
        self.assertEqual(keys["fallback_switch_ms"][5], 3000)
        self.assertTrue(keys["fallback_click"][3])

    def test_text_ocr_exposes_interval_delays_and_notice(self) -> None:
        keys = {field[0]: field for field in FIELDS["text_ocr"]}
        for key in (
            "region_mode",
            "interval_ms",
            "found_jump_action_id",
            "found_delay_ms",
            "timeout_jump_action_id",
            "timeout_delay_ms",
            "show_result_notice",
        ):
            self.assertIn(key, keys)
        self.assertEqual(keys["interval_ms"][5], 3000)
        self.assertTrue(keys["show_result_notice"][3])

    def test_global_detect_exposes_inline_region_and_threshold(self) -> None:
        keys = {field[0]: field for field in FIELDS["global_detect"]}
        for key in ("region_mode", "threshold", "interval_ms"):
            self.assertIn(key, keys)
        self.assertEqual(keys["interval_ms"][5], 1000)

    def test_close_app_elevated_retry_defaults_on(self) -> None:
        keys = {field[0]: field for field in FIELDS["close_app"]}
        self.assertEqual(keys["elevated_retry"][2], "bool")
        self.assertTrue(keys["elevated_retry"][3])


class TraceActionTextTests(unittest.TestCase):
    def test_uses_short_summary(self) -> None:
        from macroflow.services.actions import trace_action_text

        self.assertEqual(
            trace_action_text({"action": {"type": "delay", "ms": 500}}), "延时 · 等待 500 ms")
        empty_kind, empty_detail, _delay = action_summary({})
        expected = f"{empty_kind} · {empty_detail}" if empty_detail else empty_kind
        self.assertEqual(trace_action_text({}), expected)
        self.assertEqual(trace_action_text({"action": None}), expected)


class ActionRowIndexTests(unittest.TestCase):
    def test_jump_label_uses_row_index(self) -> None:
        actions = [
            {"type": "delay", "delay_ms": 100, "action_id": "a1"},
            {"type": "jump", "jump_action_id": "a1", "delay_ms": 0, "action_id": "a2"},
        ]
        _kind, detail, _delay = action_summary(actions[1], action_row_index(actions))
        self.assertEqual(detail, "跳转到 第 1 行")

    def test_row_index_skips_missing_ids(self) -> None:
        self.assertEqual(action_row_index([{}, {"action_id": "x"}]), {"x": 2})


if __name__ == "__main__":
    unittest.main()


class SequenceTokenTests(unittest.TestCase):
    def test_builds_mouse_and_delay_tokens(self) -> None:
        from macroflow.services.actions import sequence_token

        self.assertEqual(sequence_token("左键"), "[左键]")
        self.assertEqual(sequence_token("滚轮下", 3), "[滚轮下:3]")
        self.assertEqual(sequence_token(delay_ms=500), "[延时:500]")

    def test_rejects_bad_input(self) -> None:
        from macroflow.services.actions import sequence_token

        with self.assertRaises(ValueError):
            sequence_token("鼠标")
        with self.assertRaises(ValueError):
            sequence_token("滚轮上", 0)
        with self.assertRaises(ValueError):
            sequence_token(delay_ms=0)

    def test_key_sequence_field_uses_the_token_editor(self) -> None:
        fields = {field[0]: field for field in FIELDS["key_sequence"]}
        self.assertEqual(fields["keys"][2], "keyseq")


class DeltaPointFieldTests(unittest.TestCase):
    def test_mouse_move_uses_two_point_delta_editor(self) -> None:
        fields = {field[0]: field for field in FIELDS["mouse_move"]}
        self.assertEqual(fields["delta"][2], "delta_point")
        self.assertNotIn("dx", fields)
        self.assertNotIn("dy", fields)


class RegionHookTests(unittest.TestCase):
    def test_hook_roundtrip(self) -> None:
        from macroflow.ui.qt import action_editor

        calls: list[int] = []
        action_editor.set_region_hook(lambda: calls.append(1))
        try:
            self.assertIsNotNone(action_editor.region_hook())
            action_editor.region_hook()()
            self.assertEqual(calls, [1])
        finally:
            action_editor.set_region_hook(None)
        self.assertIsNone(action_editor.region_hook())

    def test_template_regions_dialog_is_importable(self) -> None:
        from macroflow.ui.qt.template_regions import TemplateRegionsDialog

        self.assertTrue(callable(TemplateRegionsDialog))


class ActionSummaryDelayTests(unittest.TestCase):
    """表格直接调 action_summary：坏的 delay_ms 不能把整张表打空。"""

    def test_a_non_numeric_delay_renders_as_zero(self) -> None:
        for value in ("abc", {}, [], None, ""):
            kind, _detail, delay = action_summary({"type": "delay", "ms": 10, "delay_ms": value})
            self.assertEqual(kind, "延时")
            self.assertEqual(delay, "0 ms", value)

    def test_a_valid_delay_still_renders(self) -> None:
        _kind, _detail, delay = action_summary({"type": "delay", "ms": 10, "delay_ms": 250})
        self.assertEqual(delay, "250 ms")

    def test_any_broken_number_field_degrades_to_one_row(self) -> None:
        # 手改的文件里任意一行的任意数字字段坏掉，都只能坏这一行。
        broken = [
            {"type": "click", "x": "abc", "y": 1, "hold_ms": 30},
            {"type": "mouse_move", "mode": "relative", "dx": {}, "dy": 2},
            {"type": "repeat_click", "x": 1, "y": 2, "count": "很多"},
            {"type": "delay", "ms": []},
            {"type": "scroll_sequence", "deltas": [1, 2], "interval_ms": "快"},
        ]
        for action in broken:
            kind, detail, delay = action_summary(action)
            self.assertEqual((kind, detail, delay), ("动作", "配置有误", "0 ms"), action)


class ComboWheelGuardTests(unittest.TestCase):
    def test_wheel_on_combo_is_consumed(self) -> None:
        from unittest import mock

        from PySide6.QtCore import QEvent

        from macroflow.ui.qt import theme

        class _FakeCombo:
            pass

        event = QEvent(QEvent.Type.Wheel)
        with mock.patch.object(theme, "QComboBox", _FakeCombo):
            guard = theme._ComboWheelGuard()
            self.assertTrue(guard.eventFilter(_FakeCombo(), event))
            non_wheel = QEvent(QEvent.Type.MouseButtonPress)
            self.assertFalse(guard.eventFilter(_FakeCombo(), non_wheel))
            self.assertFalse(guard.eventFilter(object(), event))
