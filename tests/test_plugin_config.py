"""Declarative plugin settings: schema normalization, defaults, persistence."""
import json
import tempfile
import unittest
from pathlib import Path

from macroflow.core import plugin_config


SCHEMA = {
    "title": "测试插件设置",
    "fields": [
        {"key": "hide", "label": "隐藏窗口", "type": "bool", "default": True, "group": "开关"},
        {"key": "size", "label": "目标尺寸", "type": "size", "default": [1280, 720], "group": "参数"},
        {"key": "seconds", "label": "时长", "type": "int", "default": 0, "min": 0, "max": 60,
         "unit": "秒", "group": "参数"},
        {"key": "folder", "label": "目录", "type": "text", "default": "", "group": "参数"},
    ],
}


class SchemaTests(unittest.TestCase):
    def test_fields_keep_declaration_order_and_groups(self):
        fields = plugin_config.normalize_schema(SCHEMA)
        self.assertEqual([field["key"] for field in fields], ["hide", "size", "seconds", "folder"])
        groups = plugin_config.grouped_fields(fields)
        self.assertEqual([name for name, _ in groups], ["开关", "参数"])
        self.assertEqual([field["key"] for field in groups[1][1]], ["size", "seconds", "folder"])

    def test_invalid_entries_are_skipped_not_fatal(self):
        fields = plugin_config.normalize_schema({"fields": [
            "nope",
            {"key": "bad key", "type": "bool"},
            {"key": "weird", "type": "colour"},
            {"key": "ok", "type": "bool", "default": False},
            {"key": "ok", "type": "bool", "default": True},
        ]})
        self.assertEqual([field["key"] for field in fields], ["ok"])
        self.assertFalse(fields[0]["default"])

    def test_missing_or_broken_settings_block_is_empty(self):
        self.assertEqual(plugin_config.normalize_schema(None), [])
        self.assertEqual(plugin_config.normalize_schema({}), [])
        self.assertEqual(plugin_config.normalize_schema({"fields": "x"}), [])

    def test_title_falls_back_to_plugin_name(self):
        self.assertEqual(plugin_config.schema_title({"title": "面板"}, "插件"), "面板")
        self.assertEqual(plugin_config.schema_title({}, "插件"), "插件")

    def test_int_bounds_are_normalized(self):
        field = plugin_config.normalize_field(
            {"key": "n", "type": "int", "min": 10, "max": 5, "default": 99})
        self.assertEqual(field["min"], 10)
        self.assertEqual(field["max"], 10)
        self.assertEqual(plugin_config.coerce_value(field, 3), 10)
        self.assertEqual(plugin_config.coerce_value(field, "x"), 10)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.fields = plugin_config.normalize_schema(SCHEMA)

    def test_defaults_when_no_file(self):
        values = plugin_config.load_values(self.folder, self.fields)
        self.assertEqual(values, {"hide": True, "size": [1280, 720], "seconds": 0, "folder": ""})

    def test_values_are_coerced_and_unknown_keys_ignored(self):
        (self.folder / "config.json").write_text(json.dumps({
            "hide": "yes", "seconds": "900", "folder": 42, "size": [0, 0], "extra": 1}),
            encoding="utf-8")
        values = plugin_config.load_values(self.folder, self.fields)
        self.assertFalse(values["hide"])          # only literal true counts
        self.assertEqual(values["seconds"], 60)   # clamped to max
        self.assertEqual(values["folder"], "42")
        self.assertEqual(values["size"], [1280, 720])  # invalid size falls back
        self.assertNotIn("extra", values)

    def test_corrupt_file_falls_back_to_defaults(self):
        (self.folder / "config.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(plugin_config.load_values(self.folder, self.fields)["hide"])

    def test_save_merges_and_keeps_plugin_owned_keys(self):
        (self.folder / "config.json").write_text(json.dumps({"guard": {"block_exit": 0}}), encoding="utf-8")
        saved = plugin_config.save_values(self.folder, self.fields, {
            "hide": False, "size": [1920, 1080], "seconds": 5, "folder": "C:/x"})
        self.assertEqual(saved["size"], [1920, 1080])
        data = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(data["guard"], {"block_exit": 0})
        self.assertFalse(data["hide"])
        self.assertEqual(data["seconds"], 5)
        self.assertFalse((self.folder / "config.json.tmp").exists())

    def test_save_rejects_non_object(self):
        with self.assertRaises(ValueError):
            plugin_config.save_values(self.folder, self.fields, ["bad"])

    def test_reset_writes_defaults(self):
        plugin_config.save_values(self.folder, self.fields, {"hide": False, "seconds": 30})
        plugin_config.reset_values(self.folder, self.fields)
        self.assertTrue(plugin_config.load_values(self.folder, self.fields)["hide"])
        self.assertEqual(plugin_config.load_values(self.folder, self.fields)["seconds"], 0)


class ChoiceFieldTests(unittest.TestCase):
    def test_choice_options_are_normalized_and_defaulted(self):
        fields = plugin_config.normalize_schema({"fields": [
            {"key": "mode", "type": "choice", "default": "b",
             "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]},
            {"key": "bad", "type": "choice", "options": []},
        ]})
        self.assertEqual([field["key"] for field in fields], ["mode"])
        self.assertEqual(fields[0]["default"], "b")
        self.assertEqual(plugin_config.coerce_value(fields[0], "zzz"), "b")
        self.assertEqual(plugin_config.coerce_value(fields[0], "a"), "a")


if __name__ == "__main__":
    unittest.main()
