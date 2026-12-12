"""Script discovery and categories for the Studio pickers, without a UI session."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.services import library


class StudioScriptCategoryTests(unittest.TestCase):
    def test_picker_categories_use_folder_then_supported_source_metadata(self):
        cases = (
            (None, {"category": "challenge"}, "challenge"),
            ("自定义/工业区.json", {"category": "switch", "script_type": "event"}, "switch"),
            ("自定义/摸金战场.json", {"category": "switch"}, "switch"),
            ("scripts/切换/主线首页.json", {}, "switch"),
            ("scripts/关卡/工业1跑图.json", {}, "level"),
            ("scripts/关卡/经典主线随机房间.json", {"category": "mainline"}, "level"),
            ("scripts/关卡/霓虹之夜.json", {"script_type": "event"}, "level"),
            ("python/挑战模式的丧尸围城.py", {}, "challenge"),
            ("python/摸金战场.py", {}, "event"),
            ("scripts/主线/新脚本.json", {}, "mainline"),
            ("scripts/关卡封装/工业1封装.json", {}, "level_pack"),
            ("scripts/关卡/未知.json", {"script_type": []}, "level"),
            ("scripts/未知.json", {}, "level"),
        )
        for path, kwargs, expected in cases:
            with self.subTest(path=path, kwargs=kwargs):
                self.assertEqual(library.script_type_for_picker(path, **kwargs), expected)

    def test_category_options_share_the_seven_default_folders(self):
        categories = ('挑战', '主线', '活动', '关卡', '关卡封装', '切换', '方向')
        self.assertEqual(tuple(library.SCRIPT_TYPE_LABELS.values()), categories)
        self.assertEqual(
            {key: Path(folder).name for key, _, folder in storage.SCRIPT_CATEGORY_DIRS},
            library.SCRIPT_TYPE_LABELS,
        )

    def test_discovers_native_text_in_category_directories_and_ignores_other_text(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                "scripts/挑战/路线.TXT": "寻路(1, 2, 3)\n",
                "custom/main/路线.txt": "寻路(4, 5, 6)\n",
                "scripts/挑战/说明.txt": "这里只是说明。\n",
                "scripts/挑战/草稿.txt": "寻路(1, 2, )\n",
                "scripts/挑战/空.txt": "\n",
            }
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / "scripts",
                                WORKFLOWS_DIR=root / "workflows"):
                settings = {"mainline_scripts_dir": "custom/main"}
                for studio_scripts in (False, True):
                    with self.subTest(studio_scripts=studio_scripts):
                        items = library.discover_library(settings, studio_scripts=studio_scripts)
                        self.assertEqual(
                            [(item.path.relative_to(root).as_posix(), item.category) for item in items],
                            [("scripts/挑战/路线.TXT", "challenge"), ("custom/main/路线.txt", "mainline")],
                        )

    def test_only_studio_enumerates_runnable_source_scripts_and_script_type_metadata(self):
        files = {
            "scripts/关卡/工业1.json": '{"actions":[]}',
            "scripts/关卡/匿名脚本.json": json.dumps({"actions": [], "settings": {"script_type": "event"}}),
            "scripts/关卡/旧草稿.json": "{",
            "scripts/python/摸金战场.py": 'raise AssertionError("discovery must not run scripts")\ndef main(ctx): pass\n',
            "scripts/python/chosen.py": 'MACROFLOW = {"script_type": "challenge"}\ndef main(ctx): pass\n',
            "scripts/python/切换/read_point.py": "def main(ctx): pass\n",
            "scripts/python/missing_context.py": "def main(): pass\n",
            "scripts/python/route.json": '{"points":[]}',
            "scripts/python/helpers.py": "def helper(ctx): pass\n",
            "scripts/python/debug_draft.py": "def main(ctx): pass\n",
            "scripts/python/test_entry.py": "def main(ctx): pass\n",
            "scripts/python/another_plugin.py": 'PLUGIN = {"name":"内部"}\ndef main(ctx): pass\n',
            "workflows/流程.json": '{"steps":[]}',
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for relative, content in files.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / "scripts",
                                WORKFLOWS_DIR=root / "workflows"):
                settings = {"level_scripts_dir": "scripts/关卡", "switch_scripts_dir": "scripts/python/切换"}
                default_items = library.discover_library(settings)
                self.assertEqual({item.name: item.category for item in default_items}, {
                    "工业1": "level", "匿名脚本": "level", "旧草稿": "level", "流程": "",
                })
                studio_items = library.discover_library(settings, studio_scripts=True)
                self.assertEqual({item.name: item.category for item in studio_items}, {
                    "工业1": "level", "匿名脚本": "level", "旧草稿": "level",
                    "摸金战场": "event", "chosen": "challenge", "read_point": "switch", "流程": "",
                })
                self.assertEqual(len(studio_items), 7)
                self.assertTrue(all(item.path.is_file() for item in studio_items))
