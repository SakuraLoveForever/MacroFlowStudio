import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow import workflow_code
from macroflow.core import storage
from macroflow.core.models import MacroScript, Workflow
from macroflow.execution.python_script import ScriptContext
from macroflow.script_sidecar import save_legacy_plan
from macroflow.services.library import LibraryItem, discover_library
from macroflow.services.script_references import remap_references_on_disk
from macroflow.services.session import ScriptSession


class NamedScriptReferenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.scripts = self.root / "scripts"
        self.workflows = self.root / "workflows"
        self.settings = self.root / "app_settings.json"
        self.extra = self.root / "额外脚本库"
        self.settings.write_text(json.dumps({"level_scripts_dir": str(self.extra)}), encoding="utf-8")
        for name, value in {
            "BASE_DIR": self.root,
            "SCRIPTS_DIR": self.scripts,
            "WORKFLOWS_DIR": self.workflows,
            "SETTINGS_PATH": self.settings,
        }.items():
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.object(workflow_code, "prepare_python_source"))

    def script_file(self, location):
        location.parent.mkdir(parents=True, exist_ok=True)
        # Indexing a runnable entry must not execute its Python source.
        location.write_text("raise RuntimeError('不可执行')\ndef main(ctx):\n    pass\n", encoding="utf-8")
        return location

    def test_action_plan_resolves_configured_library_and_reports_duplicate(self):
        target = self.script_file(self.extra / "主线第一页.py")
        source = self.scripts / "主线" / "入口.py"
        source.parent.mkdir(parents=True)

        def write_reference(reference):
            source.write_text("from macroflow.script_code import run_script, sequence\n"
                              "def build_script():\n"
                              f"    return sequence(run_script({reference!r}, repeats=100))\n",
                              encoding="utf-8")

        write_reference("主线第一页")
        action, = storage.load_script(source).actions
        self.assertEqual((Path(action["script"]), action["repeats"]), (target, 100))
        sibling = self.script_file(source.parent / target.name)
        with self.assertRaisesRegex(ValueError, "重名"):
            storage.load_script(source)
        write_reference(f"./{sibling.name}")
        self.assertEqual(Path(storage.load_script(source).actions[0]["script"]), sibling)
        write_reference("找不到的文件")
        with self.assertRaisesRegex(ValueError, "脚本.*不存在"):
            storage.load_script(source)

    def test_saved_call_is_short_but_keeps_action_and_pins_the_target(self):
        target = self.script_file(self.scripts / "切换" / "主线第一页.py")
        source = self.scripts / "主线" / "入口.py"
        original = MacroScript(actions=[
            {"type": "script_ref", "script": str(target.relative_to(self.root)), "repeats": 100,
             "action_id": "stable", "after_delay_ms": 0},
            {"type": "script_ref", "script": str(target.relative_to(self.root)), "repeats": 2,
             "action_id": "delay", "after_delay_ms": 50},
        ])
        save_legacy_plan(original, source)
        body = source.read_text("utf-8")
        self.assertIn("run_script('主线第一页', repeats=100)", body)
        self.assertIn("run_script('主线第一页', repeats=2, after_delay_ms=50)", body)
        self.assertEqual(storage.load_script(source).to_dict(), original.to_dict())
        self.script_file(self.extra / target.name)
        with self.assertRaisesRegex(ValueError, "重名"):
            storage.load_script(source)
        target.write_text("# 原文件仍在，但已经没有脚本入口\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已指向"):
            storage.load_script(source)

    def test_ctx_resolves_the_same_library_name(self):
        target = self.script_file(self.scripts / "切换" / "Prep.py")

        class Receiver:
            def send(self, message):
                self.message = message

            def recv(self):
                return True, self.message[1]["action"]

        ctx = ScriptContext(Receiver(), self.root)
        action = ctx.run_script("prep", repeats=3)
        self.assertEqual((Path(action["script"]), action["repeats"]), (target, 3))
        explicit = ctx.run_script("scripts/切换/Prep.py")
        self.assertEqual(Path(explicit["script"]), target)

    def test_named_workflow_steps_keep_their_saved_metadata(self):
        target = self.script_file(self.scripts / "切换" / "准备.py")
        self.workflows.mkdir()
        source = self.workflows / "任务.py"
        original = Workflow.from_dict({"name": source.stem, "steps": [
            {"script": str(target.relative_to(self.root)), "step_id": "legacy-step", "repeats": 30}
        ]})
        body, metadata = workflow_code.render_workflow_source(original, source)
        self.assertIn("script('准备', repeats=30)", body.decode("utf-8"))
        workflow_code.save_workflow_source(source, body, metadata)
        restored, = workflow_code._build(source).steps
        self.assertEqual((Path(restored["script"]), restored["step_id"]), (target, "legacy-step"))
        self.script_file(self.extra / target.name)
        with self.assertRaisesRegex(ValueError, "重名"):
            workflow_code._build(source)
        target.write_text("# 原文件仍在，但已经没有脚本入口\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已指向"):
            workflow_code._build(source)

    def test_named_references_keep_running_after_a_category_move(self):
        target = self.script_file(self.scripts / "切换" / "准备.py")
        source = self.scripts / "入口.py"
        save_legacy_plan(MacroScript(actions=[
            {"type": "script_ref", "script": str(target.relative_to(self.root)), "action_id": "saved-action"},
        ]), source)
        self.workflows.mkdir()
        workflow = self.workflows / "任务.py"
        body, metadata = workflow_code.render_workflow_source(Workflow.from_dict({
            "steps": [{"script": str(target.relative_to(self.root)), "step_id": "saved-step"}]
        }), workflow)
        workflow_code.save_workflow_source(workflow, body, metadata)

        destination = self.scripts / "活动" / target.name
        destination.parent.mkdir()
        target.rename(destination)
        action, = storage.load_script(source).actions
        self.assertEqual((Path(action["script"]), action["action_id"]), (destination, "saved-action"))
        step, = workflow_code._build(workflow).steps
        self.assertEqual((Path(step["script"]), step["step_id"]), (destination, "saved-step"))

    def test_saved_python_paths_survive_same_name_files_and_rebase_on_save_as(self):
        target = self.script_file(self.scripts / "原处" / "准备.py")
        self.script_file(self.extra / target.name)
        source = self.scripts / "入口" / "原版.py"
        original = MacroScript(actions=[{
            "type": "script_ref", "script": str(target), "repeats": 2,
            "after_delay_ms": 0, "action_id": "script-call",
        }])
        storage.save_script(original, source)
        original_bytes = source.read_bytes()
        self.assertIn("run_script('../原处/准备.py',", original_bytes.decode("utf-8"))
        renamed = source.with_name("副本.py")
        renamed.write_bytes(original_bytes)
        self.assertEqual(storage.load_script(renamed).actions, original.actions)
        moved = self.extra / "子目录" / "副本.py"
        ScriptSession.load(renamed).save(moved)
        self.assertIn("run_script('../../scripts/原处/准备.py',", moved.read_text("utf-8"))
        self.assertEqual(storage.load_script(moved).actions, original.actions)
        self.assertEqual(source.read_bytes(), original_bytes)
        target.unlink()
        with self.assertRaisesRegex(ValueError, "脚本文件不存在"):
            storage.load_script(moved)

    def test_studio_move_rewrites_generated_references_and_preserves_python_edits(self):
        target = self.script_file(self.scripts / "原处" / "原名称.py")
        source = self.scripts / "入口.py"
        storage.save_script(MacroScript(actions=[{
            "type": "script_ref", "script": str(target), "action_id": "script-call",
        }]), source)
        source.write_text(source.read_text("utf-8").replace(
            "action_id='script-call',", "action_id='script-call',  # 保留注释\n        "
        ), encoding="utf-8")
        original = source.read_bytes()
        destination = self.script_file(self.extra / "新名称.py")
        library = [LibraryItem(kind="script", path=source, name=source.stem)]
        remap_references_on_disk(target, destination, library, None)
        self.assertEqual(source.read_bytes(), original.replace(
            "原处/原名称.py".encode("utf-8"), "../额外脚本库/新名称.py".encode("utf-8")
        ))
        self.assertEqual(Path(storage.load_script(source).actions[0]["script"]), destination)

    def test_library_reads_inline_category_without_loading_action_rows(self):
        path = self.scripts / "普通任务.py"
        path.parent.mkdir()
        path.write_text(
            "from macroflow.script_code import sequence, wait\n"
            "def build_script():\n"
            "    return sequence(wait(fail_if_called()), settings={'category': 'challenge'})\n",
            encoding="utf-8",
        )
        path.with_suffix(".py.meta").write_text("stale invalid data", encoding="utf-8")
        items = discover_library(storage.load_app_settings(), studio_scripts=True)
        self.assertEqual(next(item.category for item in items if item.path == path), "challenge")
        with self.assertRaisesRegex(ValueError, "字面量"):
            storage.load_script(path, strict=True)

    def test_studio_move_relinks_expanded_keywords_and_keyword_action_kind(self):
        original = self.script_file(self.scripts / "旧目录" / "child.py")
        target = self.script_file(self.scripts / "新目录" / "child.py")
        source = original.with_name("parent.py")
        original_source = (
            "from macroflow.script_code import action, run_script, sequence\n"
            "def build_script():\n"
            "    return sequence(\n"
            "        run_script(**{'path': './child.py'}),  # 保留展开形式\n"
            f"        action(kind='script_ref', script={str(original)!r}),  # 保留命名形式\n"
            "        settings={},\n"
            "    )\n"
        )
        source.write_text(original_source, encoding="utf-8")
        self.assertEqual([Path(row["script"]) for row in storage.load_script(source).actions],
                         [original, original])
        library = [LibraryItem(kind="script", path=source, name=source.stem)]
        remap_references_on_disk(original, target, library, None)
        original.unlink()
        self.assertEqual(source.read_text("utf-8"), original_source.replace(
            "'./child.py'", "'../新目录/child.py'"
        ).replace(repr(str(original)), repr(storage.display_path(target))))
        for row in storage.load_script(source).actions:
            self.assertEqual(storage.resolve_path(row["script"]), target)

    def test_studio_move_updates_direct_and_nested_literal_paths_once(self):
        original = self.script_file(self.scripts / "旧.py")
        target = self.script_file(self.scripts / "新目录" / "替换后的较长脚本名.py")
        source = original.with_name("调用者.py")
        absolute = repr(str(original))
        local = repr(storage.display_path(original))
        updated = repr(storage.display_path(target))
        original_source = (
            "from macroflow.script_code import action, sequence\n"
            "def build_script():\n"
            "    return sequence(\n"
            f"        action('script_ref', **{{'type': 'script_ref', 'script': {absolute}}}),  # 直引\n"
            f"        action('recorded_input', steps=[{{'type': 'script_ref', 'script': {local}}}]),  # 嵌套\n"
            f"        settings={{'trigger': {{'type': 'script_ref', 'script': {local}}}}},  # 设置\n"
            "    )\n"
        )
        source.write_bytes(original_source.replace("\n", "\r\n").encode("utf-8"))
        restored = storage.load_script(source)
        self.assertEqual(Path(restored.actions[0]["script"]), original)
        library = [LibraryItem(kind="script", path=source, name=source.stem)]
        remap_references_on_disk(original, target, library, None)
        original.unlink()
        expected = original_source.replace(absolute, updated).replace(local, updated)
        self.assertEqual(source.read_bytes(), expected.replace("\n", "\r\n").encode("utf-8"))
        restored = storage.load_script(source, strict=True)
        for row in (restored.actions[0], restored.actions[1]["steps"][0], restored.settings["trigger"]):
            self.assertEqual(storage.resolve_path(row["script"]), target)

    def test_uncompilable_rewrite_leaves_the_caller_unchanged(self):
        original = self.script_file(self.scripts / "child.py")
        target = self.script_file(self.scripts / "renamed.py")
        source = original.with_name("parent.py")
        storage.save_script(MacroScript(actions=[{
            "type": "script_ref", "script": str(original), "action_id": "script-call",
        }]), source)
        previous = source.read_bytes()
        library = [LibraryItem(kind="script", path=source, name=source.stem)]
        with patch("macroflow.script_files.compile", side_effect=SyntaxError("test invalid rewrite"), create=True):
            with self.assertRaisesRegex(ValueError, "重写.*语法"):
                remap_references_on_disk(original, target, library, None)
        self.assertEqual(source.read_bytes(), previous)
        self.assertTrue(original.is_file())
