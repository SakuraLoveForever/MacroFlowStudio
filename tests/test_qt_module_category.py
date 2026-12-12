"""Pure helpers behind the module page context menu (category moves)."""
import unittest

from macroflow.core.models import END_CURRENT_SCRIPT_LABEL
from macroflow.ui.qt.pages.modules import duplicated_global, moved_category


class MovedCategoryTests(unittest.TestCase):
    def test_special_category_cannot_be_converted(self) -> None:
        obj = {"category": "switch", "name": "甲", "actions": []}
        with self.assertRaisesRegex(ValueError, '特殊模块'):
            moved_category(obj, "module:1", "special")
        self.assertEqual(obj["category"], "switch")  # source untouched

    def test_special_end_script_label_maps_to_end_action(self) -> None:
        with self.assertRaisesRegex(ValueError, '特殊模块'):
            moved_category({}, END_CURRENT_SCRIPT_LABEL, 'special')

    def test_switching_away_from_special_clears_pure_action(self) -> None:
        changed = moved_category({"pure_action": True, "special_action_type": "delay"}, "k", "recognition")
        self.assertNotIn('pure_action', changed)
        self.assertEqual(changed["category"], "recognition")
        self.assertEqual(changed['module_kind'], 'recognition')


class DuplicatedGlobalTests(unittest.TestCase):
    def test_copy_gets_target_category_and_template_name(self) -> None:
        obj = {"category": "workflow_global", "template": "C:/tpl/领奖.png"}
        changed = duplicated_global(obj, "module:1", "script_global")
        self.assertEqual(changed["category"], "script_global")
        self.assertEqual(changed["name"], "领奖")
        self.assertEqual(obj["category"], "workflow_global")

    def test_existing_name_is_kept(self) -> None:
        changed = duplicated_global({"name": "已有名称", "template": "a.png"}, "k", "workflow_global")
        self.assertEqual(changed["name"], "已有名称")


if __name__ == "__main__":
    unittest.main()
