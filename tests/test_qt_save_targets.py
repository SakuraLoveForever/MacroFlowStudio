"""Backend tests for script/workflow save targets (rename + move, no UI)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macroflow.core import storage
from macroflow.services.library import LibraryItem
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.session import (
    ScriptSession,
    WorkflowSession,
    script_category_directory,
    script_save_target,
    workflow_save_target,
)


class ScriptSaveTargetTests(unittest.TestCase):
    def test_saving_to_another_category_updates_local_references_before_removing_source(self):
        from macroflow.ui.qt.context import AppContext

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            scripts, workflows = root / 'scripts', root / 'workflows'
            source = scripts / '关卡' / '示例.json'
            source.parent.mkdir(parents=True)
            target = scripts / '挑战' / '示例 (2).json'
            target.parent.mkdir()
            target.with_name('示例.json').write_text('{}', encoding='utf-8')
            source.write_text('{"name": "示例", "actions": []}', encoding='utf-8')
            workflows.mkdir()
            workflow = workflows / '流程.json'
            workflow.write_text(json.dumps({'steps': [{'script': str(source)}],
                                           'custom_field': 1}), encoding='utf-8')
            referring_script = scripts / '关卡' / '引用者.json'
            referring_script.write_text(json.dumps({'actions': [{'type': 'recorded_input', 'steps': [
                {'type': 'script_ref', 'script': str(source)},
                {'type': 'comment', 'script': str(source)},
            ]}]}), encoding='utf-8')
            module_repository = root / 'template_regions.json'
            modules = {'module:test': {'module_kind': 'action', 'category': 'switch',
                                       'run_code_after_action': True,
                                       'on_success_actions': [{'type': 'script_ref', 'script': str(source)}]}}
            module_repository.write_text(json.dumps(modules), encoding='utf-8')
            with mock.patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                     WORKFLOWS_DIR=workflows, IMAGES_DIR=root / 'images',
                                     TEMPLATE_REGIONS_PATH=module_repository):
                session = ScriptSession.load(source)
                session.checkpoint()
                session.script.settings['category'] = 'challenge'
                open_workflow = WorkflowSession.load(workflow)
                open_workflow.checkpoint()
                context = SimpleNamespace(
                    _library_refresh=LibraryRefresh(mock.Mock()),
                    _library_needs_scan=False, _library_workflow_updates={},
                    script_session=session, recording=SimpleNamespace(running=False),
                    workflow_session=open_workflow, workflowChanged=mock.Mock(),
                    settings={}, hotkey_bindings=[{'script': 'scripts/关卡/示例.json'}],
                    set_hotkey_bindings=mock.Mock(), save_settings=mock.Mock(), refresh_library=mock.Mock(),
                    _append_log=mock.Mock(),
                    module_objects=storage.load_module_objects(), modulesChanged=mock.Mock(),
                    library=[LibraryItem('script', referring_script, '引用者'), LibraryItem('workflow', workflow, '流程')],
                )
                context._remap_moved_script = AppContext._remap_moved_script.__get__(context)
                context._finish_script_move = AppContext._finish_script_move.__get__(context)
                self.assertEqual(AppContext.save_script(context), target)
                relative = storage.display_path(target)
                self.assertEqual(context.hotkey_bindings[0]['script'], relative)
                self.assertEqual(open_workflow.steps[0]['script'], relative)
                self.assertEqual(context.settings['workflow_draft']['data']['steps'][0]['script'], relative)
                self.assertTrue(open_workflow.undo())
                self.assertEqual(open_workflow.steps[0]['script'], relative)
                workflow_data = json.loads(workflow.read_text(encoding='utf-8'))
                self.assertEqual(workflow_data, {'steps': [{'script': relative}], 'custom_field': 1})
                actions = json.loads(referring_script.read_text(encoding='utf-8'))['actions'][0]['steps']
                self.assertEqual(actions[0]['script'], relative)
                self.assertEqual(actions[1]['script'], str(source))
                saved_module = json.loads(module_repository.read_text(encoding='utf-8'))['module:test']
                self.assertEqual(saved_module['on_success_actions'][0]['script'], relative)
                self.assertEqual(set(saved_module), set(modules['module:test']))
                self.assertEqual(context.module_objects['module:test']['on_success_actions'][0]['script'], relative)
                context.modulesChanged.emit.assert_called_once()
                self.assertFalse(source.exists())
                self.assertEqual(AppContext.save_script(context), target)

    def test_saving_an_empty_destination_category_does_not_follow_reference_fallback(self):
        from macroflow.ui.qt.context import AppContext

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            scripts, workflows = root / 'scripts', root / 'workflows'
            source = scripts / '关卡' / '示例.json'
            source.parent.mkdir(parents=True)
            source.write_text('{"name": "示例", "actions": []}', encoding='utf-8')
            with mock.patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                     WORKFLOWS_DIR=workflows, IMAGES_DIR=root / 'images',
                                     TEMPLATE_REGIONS_PATH=root / 'template_regions.json'):
                session = ScriptSession.load(source)
                session.checkpoint()
                session.script.settings['category'] = 'challenge'
                context = SimpleNamespace(script_session=session, recording=SimpleNamespace(running=False),
                                          _library_refresh=LibraryRefresh(mock.Mock()),
                                          _library_needs_scan=False, _library_workflow_updates={},
                                          workflow_session=None, library=[], hotkey_bindings=[], settings={}, module_objects={},
                                          save_settings=mock.Mock(), refresh_library=mock.Mock())
                context._remap_moved_script = AppContext._remap_moved_script.__get__(context)
                context._finish_script_move = AppContext._finish_script_move.__get__(context)
                target = scripts / '挑战' / '示例.json'
                self.assertEqual(AppContext.save_script(context), target)
                self.assertFalse(source.exists())
                self.assertEqual(storage.load_script(target).settings['category'], 'challenge')

    def test_script_move_preserves_old_file_when_references_cannot_be_written(self):
        from macroflow.ui.qt.context import AppContext

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            scripts, workflows = root / 'scripts', root / 'workflows'
            source = scripts / '关卡' / '示例.json'
            source.parent.mkdir(parents=True)
            source.write_text('{"name": "示例", "actions": []}', encoding='utf-8')
            with mock.patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                     WORKFLOWS_DIR=workflows, IMAGES_DIR=root / 'images',
                                     TEMPLATE_REGIONS_PATH=root / 'template_regions.json'):
                session = ScriptSession.load(source)
                session.checkpoint()
                session.script.settings['category'] = 'challenge'
                context = SimpleNamespace(script_session=session, recording=SimpleNamespace(running=False),
                                          _library_refresh=LibraryRefresh(mock.Mock()),
                                          settings={}, library=[], save_settings=mock.Mock(), refresh_library=mock.Mock(),
                                          _remap_moved_script=mock.Mock(side_effect=PermissionError('denied')))
                context._finish_script_move = AppContext._finish_script_move.__get__(context)
                target = scripts / '挑战' / '示例.json'
                with self.assertRaisesRegex(ValueError, '保留旧脚本'):
                    AppContext.save_script(context)
                self.assertTrue(source.exists())
                self.assertTrue(target.exists())
                context._remap_moved_script.side_effect = None
                self.assertEqual(AppContext.save_script(context), target)
                self.assertFalse(source.exists())
                self.assertTrue(target.exists())

    def test_save_retry_completes_a_partial_move_even_when_category_changes_again(self):
        from macroflow.ui.qt.context import AppContext

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            scripts, workflows = root / 'scripts', root / 'workflows'
            source = scripts / '关卡' / '示例.json'
            source.parent.mkdir(parents=True)
            source.write_text('{"name": "示例", "actions": []}', encoding='utf-8')
            workflows.mkdir()
            first = workflows / '1.json'
            second = workflows / '2.json'
            for path in (first, second):
                path.write_text(json.dumps({'steps': [{'kind': 'script', 'script': str(source)}]}),
                                encoding='utf-8')
            with mock.patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                     WORKFLOWS_DIR=workflows, IMAGES_DIR=root / 'images',
                                     TEMPLATE_REGIONS_PATH=root / 'template_regions.json'):
                session = ScriptSession.load(source)
                session.checkpoint()
                session.script.settings['category'] = 'challenge'
                target = scripts / '挑战' / '示例.json'
                context = SimpleNamespace(script_session=session, recording=SimpleNamespace(running=False),
                                          _library_refresh=LibraryRefresh(mock.Mock()),
                                          _library_needs_scan=False, _library_workflow_updates={},
                                          workflow_session=None, hotkey_bindings=[], settings={}, module_objects={},
                                          save_settings=mock.Mock(), refresh_library=mock.Mock(), library=[
                                              LibraryItem('workflow', first, '1'), LibraryItem('workflow', second, '2'),
                                          ])
                for name in ('_remap_moved_script', '_finish_script_move'):
                    setattr(context, name, getattr(AppContext, name).__get__(context))
                remap_file = storage.remap_script_references_in_file

                def fail_second(path, replacements):
                    if path == second:
                        raise PermissionError('second file locked')
                    return remap_file(path, replacements)

                with mock.patch.object(storage, 'remap_script_references_in_file', side_effect=fail_second):
                    with self.assertRaisesRegex(ValueError, '保留旧脚本'):
                        AppContext.save_script(context)
                self.assertTrue(source.is_file())
                self.assertTrue(target.is_file())
                self.assertEqual(storage.load_workflow(first).steps[0]['script'], storage.display_path(target))
                self.assertEqual(storage.load_workflow(second).steps[0]['script'], str(source))

                session.checkpoint()
                session.script.settings['category'] = 'event'
                final = scripts / '活动' / '示例.json'
                self.assertEqual(AppContext.save_script(context), final)
                self.assertFalse(source.exists())
                self.assertFalse(target.exists())
                for path in (first, second):
                    self.assertEqual(storage.load_workflow(path).steps[0]['script'], storage.display_path(final))

    def test_python_source_save_as_uses_a_distinct_python_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            for category in (folder, folder / "关卡"):
                with self.subTest(category=category):
                    category.mkdir(exist_ok=True)
                    existing = folder / "入口.PY"
                    source = b"def main(ctx):\n    pass\n"
                    existing.write_bytes(source)
                    self.assertEqual(script_save_target(existing, "入口", category), (existing, None))
                    occupied = category / "入口 (2).py" if category == folder else category / "入口.py"
                    occupied.write_bytes(b"def main(ctx): return 1\n")
                    target, moved = script_save_target(existing, "入口", category, force_new=True)
                    self.assertEqual(target, category / ("入口 (3).py" if category == folder else "入口 (2).py"))
                    self.assertIsNone(moved)
                    ScriptSession.load(existing).save(target)
                    self.assertEqual(existing.read_bytes(), source)
                    self.assertEqual(occupied.read_bytes(), b"def main(ctx): return 1\n")
                    saved = storage.load_script(target)
                    self.assertEqual(saved.actions[0]["path"], str(target.resolve()))

    def test_unchanged_name_saves_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            existing = folder / "关卡.json"
            existing.write_text("{}", encoding="utf-8")
            target, moved = script_save_target(existing, "关卡", folder)
            self.assertEqual(target, existing)
            self.assertIsNone(moved)

    def test_relative_category_folder_still_saves_in_place(self) -> None:
        # 目录来自设置（scripts/关卡 这种相对路径），而 session.path 打开时已解析成
        # 绝对路径；两者其实指向同一个文件夹，直接比较会判成换了目录、另存一份。
        folder = Path("scripts/关卡")
        existing = folder.resolve() / "关卡.json"
        target, moved = script_save_target(existing, "关卡", folder)
        self.assertEqual(target, existing)
        self.assertIsNone(moved)

    def test_rename_moves_to_new_file(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            existing = folder / "旧名.json"
            existing.write_text("{}", encoding="utf-8")
            target, moved = script_save_target(existing, "新名", folder)
            self.assertEqual(target, folder / "新名.json")
            self.assertEqual(moved, existing)

    def test_category_change_moves_folder_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            old_folder = Path(raw) / "a"
            new_folder = Path(raw) / "b"
            old_folder.mkdir()
            new_folder.mkdir()
            existing = old_folder / "同名.json"
            existing.write_text("{}", encoding="utf-8")
            (new_folder / "同名.json").write_text("{}", encoding="utf-8")
            target, moved = script_save_target(existing, "同名", new_folder)
            self.assertEqual(target, new_folder / "同名 (2).json")
            self.assertEqual(moved, existing)

    def test_force_new_ignores_existing_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            existing = folder / "关卡.json"
            existing.write_text("{}", encoding="utf-8")
            target, moved = script_save_target(existing, "关卡", folder, force_new=True)
            self.assertEqual(target.name, "关卡 (2).json")
            self.assertEqual(moved, existing)

    def test_category_directory_uses_settings_override(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = str(Path(raw) / "custom")
            resolved = script_category_directory({"level_scripts_dir": folder}, "level")
            self.assertEqual(resolved, storage.resolve_path(folder))
            self.assertEqual(
                script_category_directory({}, "unknown"),
                Path(storage.SCRIPTS_DIR),
            )


class WorkflowSaveTargetTests(unittest.TestCase):
    def test_new_workflow_gets_unique_name(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder):
                (folder / "流程.json").write_text("{}", encoding="utf-8")
                target, moved = workflow_save_target(None, "流程")
            self.assertEqual(target, folder / "流程 (2).json")
            self.assertIsNone(moved)

    def test_unchanged_workflow_keeps_its_numbered_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            numbered = folder / "流程 (2).json"
            numbered.write_text('{"name": "流程"}', encoding="utf-8")
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder):
                target, moved = workflow_save_target(numbered, "流程")
            self.assertEqual(target, numbered)
            self.assertIsNone(moved)

    def test_unchanged_workflow_saves_in_place_after_save_as(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            custom = folder / "另存文件.json"
            custom.write_text('{"name": "流程"}', encoding="utf-8")
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder / "workflows"):
                target, moved = workflow_save_target(custom, "流程")
            self.assertEqual(target, custom)
            self.assertIsNone(moved)

    def test_workflow_path_does_not_depend_on_unrelated_saved_fields(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            custom = folder / "另存文件.json"
            custom.write_text('{"name": "流程", "version": 1e999}', encoding="utf-8")
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder):
                self.assertEqual(workflow_save_target(custom, "流程"), (custom, None))

    def test_rename_deletes_nothing_but_reports_old_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            existing = folder / "旧.json"
            existing.write_text("{}", encoding="utf-8")
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder):
                target, moved = workflow_save_target(existing, "新名")
            self.assertEqual(target, folder / "新名.json")
            self.assertEqual(moved, existing)

    def test_blank_name_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            with mock.patch.object(storage, "WORKFLOWS_DIR", folder):
                target, _moved = workflow_save_target(None, "   ")
            self.assertEqual(target.name, "未命名工作流.json")


if __name__ == "__main__":
    unittest.main()
