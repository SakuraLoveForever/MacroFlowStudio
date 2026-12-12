"""Pure-background tests for the Qt inline trigger editor (no QApplication)."""
import unittest
from macroflow.core.module_schema import new_recognition_module

from macroflow.ui.qt.trigger_editor import (
    build_trigger,
    trigger_module_options,
    trigger_summary,
)


def _build(**kwargs):
    base = dict(module_key="", modules={}, template="hall.png", mode="screen",
                region=[], threshold=0.85, interval_seconds=3, hold_ms=1000,
                template_regions={})
    base.update(kwargs)
    return build_trigger(**base)


class TriggerModuleOptionsTests(unittest.TestCase):
    def test_filters_categories_pure_and_non_image(self):
        modules = {
            "a": {"name": "甲", "category": "switch", "recognize": "image"},
            "b": {"name": "乙", "category": "special", "recognize": "image"},
            "c": {"name": "丙", "category": "script_global", "recognize": "image"},
            "d": {"name": "丁", "category": "switch", "recognize": "text"},
            "e": {"name": "戊", "category": "workflow_global", "pure_action": True},
            "f": {"name": "己", "category": "workflow_global"},
        }
        self.assertEqual(trigger_module_options(modules),
                         [("c", "丙"), ("f", "己"), ("a", "甲")])

    def test_ignores_non_dict_entries(self):
        self.assertEqual(trigger_module_options({"x": None}), [])


class TriggerSummaryTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(trigger_summary(None), "未配置触发条件")
        self.assertEqual(trigger_summary({}), "未配置触发条件")

    def test_custom_region_and_hold(self):
        text = trigger_summary({"template": "C:/imgs/hall.png",
                                "region_mode": "custom", "region": [1, 2, 3, 4],
                                "hold_ms": 2500})
        self.assertIn("hall.png", text)
        self.assertIn("1,2,3,4", text)
        self.assertIn("2500 ms", text)

    def test_module_name_wins_over_template(self):
        text = trigger_summary({"module_key": "mod1", "name": "主城",
                                "template": "x.png", "region_mode": "template"})
        self.assertIn("mod1", text)
        self.assertIn("模板", text)


class BuildTriggerTests(unittest.TestCase):
    def test_plain_template_defaults(self):
        result = _build()
        self.assertEqual(result["template"], "hall.png")
        self.assertEqual(result["region_mode"], "screen")
        self.assertEqual(result["region"], [])
        self.assertIsNone(result["click_point"])
        self.assertEqual(result["restart_delay_ms"], 0)
        self.assertEqual(result["interval_ms"], 3000)

    def test_known_template_forces_template_mode(self):
        result = _build(template_regions={"hall.png": [1, 2, 3, 4]})
        self.assertEqual(result["region_mode"], "template")

    def test_module_binding_overrides_template_and_region(self):
        modules = {"m": new_recognition_module(name='主城', template='m.png',
                                                region=[5, 6, 70, 80])}
        result = _build(module_key="m", modules=modules, mode="screen")
        self.assertEqual(result["template"], "m.png")
        self.assertEqual(result["region_mode"], "template")
        self.assertEqual(result["region"], [5, 6, 70, 80])
        self.assertEqual(result["module_key"], "m")

    def test_custom_region_requires_four_positive(self):
        with self.assertRaisesRegex(ValueError, "四个正整数"):
            _build(mode="custom", region=[1, 2, 0, 4])
        with self.assertRaisesRegex(ValueError, "四个正整数"):
            _build(mode="custom", region=[1, 2])

    def test_missing_template_rejected(self):
        with self.assertRaisesRegex(ValueError, "模板"):
            _build(template="  ")

    def test_missing_module_rejected(self):
        with self.assertRaisesRegex(ValueError, "不存在"):
            _build(module_key="gone")

    def test_clamps_threshold_and_interval(self):
        result = _build(threshold=9, interval_seconds=0, hold_ms=-5)
        self.assertEqual(result["threshold"], 1.0)
        self.assertEqual(result["interval_ms"], 1000)
        self.assertEqual(result["hold_ms"], 0)
        result = _build(threshold=0.01)
        self.assertEqual(result["threshold"], 0.1)


if __name__ == "__main__":
    unittest.main()
