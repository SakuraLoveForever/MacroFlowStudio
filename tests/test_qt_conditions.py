import unittest

from macroflow.ui.qt.condition_editor import (
    normalize_conditions,
    validate_conditions,
)
from macroflow.ui.qt.row_list_editor import RowListConditionEditor, _relative_region


class ConditionEditorTests(unittest.TestCase):
    def test_normalize_pads_to_three_slots(self):
        conditions = normalize_conditions([{"enabled": True, "type": "ocr", "region": [1, 2, 3, 4]}])
        self.assertEqual(len(conditions), 3)
        self.assertEqual(conditions[0]["type"], "ocr")
        self.assertFalse(conditions[1]["enabled"])
        self.assertEqual(conditions[2]["type"], "image")

    def test_requires_at_least_one_enabled_condition(self):
        conditions = normalize_conditions([{"enabled": False}, {"enabled": False}, {"enabled": False}])
        self.assertIn("至少需要启用一个条件", validate_conditions(conditions))

    def test_enabled_image_requires_region_and_template(self):
        conditions = normalize_conditions([{"enabled": True, "type": "image", "region": [], "template": ""}])
        errors = validate_conditions(conditions)
        self.assertTrue(any("识别区域" in error for error in errors))
        self.assertTrue(any("图片模板" in error for error in errors))

    def test_threshold_bounds(self):
        good = {"enabled": True, "type": "image", "region": [0, 0, 10, 10],
                "template": "a.png", "threshold": 0.9}
        self.assertEqual(validate_conditions(normalize_conditions([good])), [])
        bad = dict(good, threshold=1.4)
        self.assertTrue(any("相似度" in error for error in validate_conditions(normalize_conditions([bad]))))

    def test_row_list_regions_are_relative_to_list_region(self):
        list_region = [100, 200, 400, 300]
        self.assertEqual(_relative_region([110, 230, 180, 20], list_region, "左列区域"),
                         [10, 30, 180, 20])
        self.assertEqual(RowListConditionEditor._absolute([10, 30, 180, 20], list_region),
                         [110, 230, 180, 20])

    def test_row_list_region_requires_list_region(self):
        with self.assertRaisesRegex(ValueError, "列表区域"):
            _relative_region([1, 2, 3, 4], [], "左列区域")
        with self.assertRaisesRegex(ValueError, "未设置"):
            _relative_region([], [0, 0, 10, 10], "点击区域")

    def test_ocr_number_requires_separator(self):
        condition = {"enabled": True, "type": "ocr", "ocr_mode": "number", "region": [0, 0, 10, 10],
                     "separator": ""}
        errors = validate_conditions(normalize_conditions([condition]))
        self.assertTrue(any("数字分隔符" in error for error in errors))
        condition["separator"] = "/"
        self.assertEqual(validate_conditions(normalize_conditions([condition])), [])


if __name__ == "__main__":
    unittest.main()
