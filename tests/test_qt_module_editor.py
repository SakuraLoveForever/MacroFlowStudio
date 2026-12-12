"""Static contracts for the compact module editor schema."""
from __future__ import annotations

import unittest

from macroflow.core import module_schema as schema
from macroflow.ui.qt.module_editor import (
    ACTION_FIELDS,
    RECOGNITION_FIELDS,
    RECOGNIZE_OPTIONS,
    ModuleEditorDialog,
)


class ModuleEditorValidationTests(unittest.TestCase):
    def test_editor_exposes_only_four_recognition_modes(self) -> None:
        self.assertEqual([value for value, _label in RECOGNIZE_OPTIONS], ["image", "text", "number", "process"])
        self.assertNotIn("none", [value for value, _label in RECOGNIZE_OPTIONS])

    def test_recognition_fields_match_schema(self) -> None:
        self.assertEqual(
            set(RECOGNITION_FIELDS),
            {"recognize", "template", "region", "threshold", "expected_text", "match_mode", "process_name"},
        )

    def test_action_fields_match_schema(self) -> None:
        self.assertEqual(
            set(ACTION_FIELDS),
            {"recognition_key", "start_delay_ms", "match_interval_ms", "interval_ms", "hold_enabled", "hold_ms",
             "expected_number", "on_success_actions", "on_timeout_actions"},
        )

    def test_validate_delegates_to_strict_schema(self) -> None:
        recognition = schema.new_recognition_module(
            name="图像", template="images/test.png", region=[0, 0, 20, 20]
        )
        action = schema.new_action_module(
            name="动作", recognition_key="visual", on_success_actions=[{"type": "delay", "ms": 10}]
        )
        ModuleEditorDialog.validate(recognition, {})
        ModuleEditorDialog.validate(action, {"visual": recognition})
        with self.assertRaisesRegex(ValueError, "识别模块"):
            ModuleEditorDialog.validate(action, {})

    def test_direct_action_is_rejected_without_recognition(self) -> None:
        action = schema.new_action_module(name="直接", recognition_enabled=False, recognition_key="missing")
        with self.assertRaisesRegex(ValueError, '识别模块'):
            ModuleEditorDialog.validate(action, {})


if __name__ == "__main__":
    unittest.main()
