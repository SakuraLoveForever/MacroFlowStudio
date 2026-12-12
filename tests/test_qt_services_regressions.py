"""Data safety regressions for the Qt migration; no GUI objects or real data."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.services.actions import action_defaults
from macroflow.services.actions import validate_action
from macroflow.services.session import ScriptSession


class GuardRecheckTests(unittest.TestCase):
    def test_recheck_needs_a_second_look_after_the_delay(self):
        # 复查不是「等够时间再识别一次就触发」：等够之后那次识别是复查本身，
        # 还得再识别一次仍然命中才执行动作。
        from macroflow.services.guards import Guard, GuardService
        guard = Guard('m', {'recheck_enabled': True, 'recheck_delay_ms': 5000})
        service = GuardService(clock=lambda: 0.0)
        self.assertTrue(service._recheck_waiting(guard, 0.0))
        self.assertTrue(service._recheck_waiting(guard, 1.0))
        self.assertTrue(service._recheck_waiting(guard, 5.0))
        self.assertFalse(service._recheck_waiting(guard, 5.2))
        self.assertIsNone(guard.recheck_started_at)


class QtServiceDataSafetyTests(unittest.TestCase):
    def test_global_image_match_preserves_threshold_origin_and_region(self):
        from macroflow.core.module_schema import new_action_module, new_recognition_module, resolve_bound_module
        from macroflow.services.guards import Guard, GuardService
        screen = object()
        recognition = new_recognition_module(template='target.png', threshold=0.93,
                                             region=[-900, 50, 300, 200])
        guard = Guard('test', resolve_bound_module(new_action_module(recognition_key='r'), {'r': recognition}))
        path = Path('target.png')
        with patch('macroflow.services.guards.resolve_path', return_value=path), \
             patch.object(Path, 'is_file', return_value=True), \
             patch('macroflow.services.guards.find_template_in_image', return_value={'score': 0.95}) as match:
            present, _, _ = GuardService()._recognition(guard, screen, (-1920, 0))
        self.assertTrue(present)
        match.assert_called_once_with(path, screen, threshold=0.93,
                                      origin=(-1920, 0), region=(-900, 50, 300, 200), scale=1.0,
                                      all_matches=True, strict_geometry=True)

    def test_action_fields_match_existing_player_wire_contract(self):
        self.assertIn('args', action_defaults('open_app'))
        self.assertIn('name', action_defaults('close_app'))
        self.assertNotIn('process_name', action_defaults('close_app'))
        self.assertIn('jump_row', action_defaults('jump'))
        self.assertIn('click_region', action_defaults('ocr_compare'))
        self.assertEqual(validate_action({'type': 'close_app', 'name': 'Game.exe'}), [])
        self.assertTrue(validate_action({'type': 'close_app', 'process_name': 'Game.exe'}))
        for kind in ('page', 'ocr_compare', 'multi_condition_click', 'row_list_condition_click'):
            self.assertTrue(validate_action(action_defaults(kind)), kind)

    def test_undo_preserves_modern_inline_global_detection(self):
        session = ScriptSession.new()
        action = action_defaults('global_detect')
        action['module_key'] = 'module:test'
        modules = {'module:test': {
            'module_kind': 'action', 'category': 'special', 'enabled': True,
        }}
        with patch('macroflow.core.modules.load_module_objects', return_value=modules):
            session.add_action(action)
        session.add_action(action_defaults('delay'))
        session.undo()
        self.assertEqual([row['type'] for row in session.actions], ['global_detect'])
        self.assertFalse(session.script.settings.get('trigger'))

    def test_inserted_actions_have_unique_ids_and_keep_internal_targets(self):
        session = ScriptSession.new()
        target = action_defaults('delay')
        jump = action_defaults('jump')
        jump['jump_action_id'] = target['action_id']
        session.add_action(target)
        session.add_actions([target, jump])
        ids = [row['action_id'] for row in session.actions]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(session.actions[2]['jump_action_id'], ids[1])

    def test_deleting_a_branch_target_is_rejected_instead_of_jumping_to_first_row(self):
        session = ScriptSession.new()
        target = action_defaults('delay')
        session.add_action(target)
        branch = action_defaults('image_match')
        branch.update(template='target.png', on_found='jump',
                      found_jump_action_id=target['action_id'])
        session.add_action(branch)
        session.remove_indices([0])
        self.assertTrue(session.validation_errors())

    def test_imported_workflow_is_never_opened_as_an_empty_script(self):
        from macroflow.services.library import discover_library
        with TemporaryDirectory() as folder:
            root = Path(folder)
            workflow = root / 'imports/bundle/workflows/task.json'
            workflow.parent.mkdir(parents=True)
            workflow.write_text(json.dumps({'name': 'Task', 'steps': [{'script': 'x.json'}]}), encoding='utf-8')
            with patch('macroflow.services.library.storage.BASE_DIR', root), \
                 patch('macroflow.services.library.storage.SCRIPTS_DIR', root / 'scripts'), \
                 patch('macroflow.services.library.storage.WORKFLOWS_DIR', root / 'workflows'):
                items = discover_library()
            self.assertEqual([(item.kind, item.path) for item in items], [('workflow', workflow)])

    def test_import_library_lists_documents_without_python_support_files(self):
        from macroflow.core import storage
        from macroflow.services.library import discover_library
        with TemporaryDirectory() as folder:
            root = Path(folder)
            paths = {
                'scripts/local.py': 'script',
                'imports/bundle/scripts/nested/task.json': 'script',
                'imports/bundle/workflows/flow.json': 'workflow',
                'imports/bundle/python/0001/entry.py': None,
                'imports/bundle/python/0001/helpers/workflows/config.json': None,
            }
            for name in paths:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                if path.suffix == '.py':
                    path.write_text('def main(ctx): pass\n', encoding='utf-8')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                items = discover_library()
            self.assertEqual({item.path.relative_to(root).as_posix(): item.kind for item in items},
                             {name: kind for name, kind in paths.items() if kind is not None})

    def test_legacy_runner_uses_configured_library_and_restores_selection(self):
        from macroflow.core import storage
        from macroflow.ui.app.runner import MacroFlowRunner

        with TemporaryDirectory() as folder:
            root = Path(folder)
            entry = root / 'custom/entry.py'
            helper = root / 'scripts/helper.py'
            workflow = root / 'imports/bundle/workflows/nested/flow.json'
            for path in (entry, helper, workflow):
                path.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text('def main(ctx): pass\n', encoding='utf-8')
            helper.write_text('def step(ctx): pass\n', encoding='utf-8')
            workflow.write_text('{"steps": []}', encoding='utf-8')
            library = Mock()
            library.get_children.return_value = ('previous',)
            runner = SimpleNamespace(runner_library=library, runner_kind='workflow',
                                     workflow_path=workflow, app_settings={'level_scripts_dir': 'custom'})

            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                MacroFlowRunner.refresh_script_files(runner)

            self.assertEqual(runner.runner_items, {'0': ('script', entry), '1': ('workflow', workflow)})
            library.delete.assert_called_once_with('previous')
            self.assertEqual(library.insert.call_args_list, [
                call('', 'end', iid='0', values=('脚本', 'entry')),
                call('', 'end', iid='1', values=('工作流', 'flow')),
            ])
            library.selection_set.assert_called_once_with('1')
