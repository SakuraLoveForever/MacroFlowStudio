"""Pure-background tests for page-action validation (no widgets)."""
from __future__ import annotations

import unittest

from macroflow.services.actions import action_defaults, validate_action


class PageActionValidationTests(unittest.TestCase):
    def test_default_page_action_is_valid(self):
        action = action_defaults("page")
        action["page"] = "主城"
        self.assertEqual(validate_action(action), [])

    def test_missing_page_name_is_reported(self):
        action = action_defaults("page")
        action["page"] = "  "
        self.assertIn("请选择页面。", validate_action(action))

    def test_battle_ui_uses_ui_key_instead_of_page(self):
        action = action_defaults("page")
        action["source"] = "battle_ui"
        action["ui_key"] = ""
        self.assertIn("请选择战斗界面。", validate_action(action))
        action["ui_key"] = "战斗主界面"
        errors = validate_action(action)
        self.assertTrue(all("页面" not in error for error in errors))

    def test_invalid_wait_mode_is_rejected(self):
        action = action_defaults("page")
        action["page"] = "主城"
        action["mode"] = "later"
        self.assertIn("页面等待方式无效。", validate_action(action))

    def test_timeout_must_be_non_negative_when_present(self):
        action = action_defaults("page")
        action["page"] = "主城"
        action["timeout_ms"] = -5
        self.assertIn("超时时间不能小于 0。", validate_action(action))

    def test_absent_timeout_is_allowed(self):
        action = action_defaults("page")
        action["page"] = "主城"
        action.pop("timeout_ms", None)
        self.assertEqual(validate_action(action), [])

    def test_jump_timeout_branch_needs_target(self):
        action = action_defaults("page")
        action["page"] = "主城"
        action["on_timeout"] = "jump"
        action.pop("timeout_jump_action_id", None)
        errors = validate_action(action, require_targets=True)
        self.assertTrue(any("跳转目标" in error for error in errors))


class ActionValidationCoverageTests(unittest.TestCase):
    """每个新建入口都要能报出「这一行根本跑不起来」。"""

    def test_every_catalogue_entry_has_a_default_that_validates(self):
        from macroflow.services.actions import ACTION_SPECS
        # 这些动作的默认值是空的：那是用户必须选/填的内容，不是缺省字段。
        needs_input = {
            "text", "comment", "recorded_input", "notice",
            "image_match", "global_detect", "script_ref", "jump",
            "open_app", "close_app", "python_script", "page",
            "ocr_compare", "multi_condition_click", "row_list_condition_click",
            "activate_window", "background_query",
        }
        for kind in ACTION_SPECS:
            action = action_defaults(kind)
            if kind in needs_input:
                continue
            if kind in {"ssjj_route", "ssjj_recording"}:
                # 轨迹动作只能由录制器生成，新建菜单退回延时。
                self.assertEqual(action["type"], "delay", kind)
                continue
            for error in validate_action(action):
                self.fail(f"{kind} 的默认值校验失败：{error}")

    def test_empty_track_actions_fall_back_to_delay(self):
        for kind in ("ssjj_route", "ssjj_recording"):
            self.assertEqual(action_defaults(kind)["type"], "delay")

    def test_track_actions_reject_what_the_recorder_never_writes(self):
        route = {"type": "ssjj_route", "map_id": 1, "points": [[0, 0, 0]], "source_screen": None}
        errors = validate_action(route)
        self.assertIn("坐标跑图至少需要两个路径点，请重新录制。", errors)
        self.assertIn("坐标跑图缺少录制时的屏幕尺寸，请重新录制。", errors)
        route["points"] = [[0, 0, 0], [1, 1, 1]]
        clean = {**route, "source_screen": {"width": 1920, "height": 1080}}
        self.assertEqual(validate_action(clean), [])

    def test_empty_scroll_sequence_and_window_are_reported(self):
        self.assertIn("滚轮序列还没有内容。", validate_action({"type": "scroll_sequence", "x": 0, "y": 0}))
        self.assertIn("请选择要前置的窗口。", validate_action({"type": "activate_window", "window": {}}))

    def test_notice_needs_text(self):
        self.assertIn("请输入提醒文字。", validate_action(action_defaults("notice")))


if __name__ == "__main__":
    unittest.main()
