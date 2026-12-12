"""Pure logic for the workflow step "repeat from row N" picker (no QApplication)."""
import unittest

from macroflow.ui.qt.workflow_editor import repeat_start_choices


class RepeatStartChoiceTests(unittest.TestCase):
    def test_empty_script_keeps_default_only(self):
        self.assertEqual(repeat_start_choices([], ""), [("始终从第 1 行开始", "")])

    def test_rows_are_listed_with_ids(self):
        actions = [
            {"type": "delay", "delay_ms": 500, "action_id": "a1"},
            {"type": "block", "delay_ms": 0, "action_id": "a2"},
        ]
        choices = repeat_start_choices(actions, "a2")
        self.assertEqual(choices[0], ("始终从第 1 行开始", ""))
        self.assertEqual([item[1] for item in choices[1:]], ["a1", "a2"])
        self.assertTrue(choices[1][0].startswith("第 1 行 · "))

    def test_stale_id_survives_missing_script(self):
        choices = repeat_start_choices([], "gone")
        self.assertEqual(choices[-1], ("原来的起始行（脚本当前不可用）", "gone"))


if __name__ == "__main__":
    unittest.main()