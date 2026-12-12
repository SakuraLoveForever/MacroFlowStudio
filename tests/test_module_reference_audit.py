import json
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from macroflow.core import storage
from macroflow.core.bundles import export_bundle, import_bundle
from macroflow.core.models import MacroScript, Workflow
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.modules import action_with_live_module_binding, module_action_for_key
from macroflow.execution.adventure_entry import AdventureEntry
from macroflow.execution.player import MacroPlayer
from macroflow.execution.python_script import _request
from macroflow.services.guards import GuardService, script_guard_object
from macroflow.services.module_library import prepend_module_to_scripts


class ModuleReferenceAuditTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.root = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        for field, value in {
            'BASE_DIR': self.root, 'IMAGES_DIR': self.root / 'images',
            'SCRIPTS_DIR': self.root / 'scripts', 'WORKFLOWS_DIR': self.root / 'workflows',
            'TEMPLATE_REGIONS_PATH': self.root / 'modules.json',
        }.items():
            self.context.enter_context(patch.object(storage, field, value))
        storage.ensure_dirs()
        (self.root / 'images' / 'target.png').write_bytes(b'template fixture')
        self.recognition = new_recognition_module(
            name='同名模块', template='images/target.png', region=[10, 20, 30, 40], threshold=0.93)
        self.action = new_action_module(
            name='同名模块', recognition_key='recognition', category='workflow_global',
            on_success_actions=[{'type': 'delay', 'ms': 7}])
        self.objects = {'recognition': self.recognition, 'action': self.action}
        self.save()
        self.player = MacroPlayer()
        self.player._scale_region = lambda region: region
        self.player._template_scale = lambda: 1.0

    def save(self):
        storage.save_module_objects(self.objects)

    def test_popup_cleaner_resolves_named_recognition_without_executing_disabled_action(self):
        self.objects['recognition']['name'] = '资讯叉叉'
        self.objects[r'images\部分\资讯叉叉.png'] = {**self.action, 'enabled': False}
        self.save()
        frame = (np.zeros((650, 1024, 3), dtype=np.uint8), (0, 0), 0, (0, 0, 1024, 650))
        with patch('macroflow.execution.adventure_entry.find_template_in_image', return_value=None) as match:
            self.assertIsNone(AdventureEntry()._match('资讯叉叉', frame))
        self.assertEqual(match.call_args.args[0], self.root / 'images' / 'target.png')
        self.assertEqual(match.call_args.args[2], 0.93)

    def test_multi_condition_uses_bound_template_and_region(self):
        with patch('macroflow.execution.player.ocr.find_template', return_value={'x': 1}) as match:
            self.assertTrue(self.player._multi_condition_matches(
                {'type': 'image', 'module_ref': True, 'module_key': 'action'}, None))
        self.assertEqual(match.call_args.args[:3],
                         (self.root / 'images' / 'target.png', 0.93, (10, 20, 30, 40)))

    def test_row_condition_uses_bound_template_and_translated_region(self):
        for snapshot in (None, (np.zeros((80, 80, 3), dtype=np.uint8), (0, 0))):
            with self.subTest(snapshot=snapshot is not None):
                self.player._row_list_active_snapshot = snapshot
                function = 'find_template' if snapshot is None else 'find_template_in_image'
                with patch('macroflow.execution.player.row_list.' + function, return_value={'x': 1}) as match:
                    self.assertTrue(self.player._row_list_condition_matches(
                        {'type': 'image', 'module_key': 'action'}, (5, 6, 7, 8)))
                self.assertEqual(match.call_args.args[0], self.root / 'images' / 'target.png')
                self.assertEqual(match.call_args.args[4 if snapshot is not None else 2], (5, 6, 7, 8))
                self.assertEqual(match.call_args.args[2 if snapshot is not None else 1], 0.93)

    def test_image_conditions_reject_non_image_and_disabled_recognition(self):
        for changes, message in (({'recognize': 'text'}, '图像'), ({'enabled': False}, '禁用')):
            self.objects['recognition'] = {**self.recognition, **changes}
            self.save()
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, message):
                    self.player._multi_condition_matches(
                        {'type': 'image', 'module_ref': True, 'module_key': 'action'}, None)
                with self.assertRaisesRegex(ValueError, message):
                    self.player._row_list_condition_matches(
                        {'type': 'image', 'module_key': 'action'}, (1, 2, 3, 4))

    def test_reference_binding_uses_recognition_but_keeps_action_identity(self):
        result = module_action_for_key('action', 'workflow_global')
        self.assertEqual(result['type'], 'global_detect')
        self.assertEqual(result['module_key'], 'action')
        self.assertEqual(result['module_category'], 'workflow_global')
        self.assertEqual(result['template'], 'images/target.png')
        self.assertEqual(result['region'], [10, 20, 30, 40])

    def test_live_binding_reports_missing_module(self):
        with self.assertRaisesRegex(ValueError, '不存在'):
            action_with_live_module_binding({'module_ref': True, 'module_key': 'missing'})

    def test_standalone_global_module_test_executes_instead_of_registering_guard(self):
        result = module_action_for_key('action', 'switch')
        self.assertEqual(result['type'], 'image_match')
        self.assertEqual(result['module_category'], 'workflow_global')

    def test_special_reference_executes_configured_actions(self):
        self.objects['special'] = new_action_module(
            name='特殊', category='special', on_success_actions=[{'type': 'delay', 'ms': 7}])
        self.save()
        reference = module_action_for_key('special', 'special')
        self.assertTrue(reference.get('module_ref'))
        self.assertEqual(reference['module_key'], 'special')
        self.player._run_bound_action_list = Mock()
        self.player._module_result_route = Mock()
        self.player._execute_image(reference, None)
        self.assertEqual(self.player._run_bound_action_list.call_args.args[0], [{'type': 'delay', 'ms': 7}])

    def test_python_name_selects_action_when_recognition_has_same_name(self):
        player = SimpleNamespace(_execute_action=lambda action, *args, **kwargs: action)
        result = _request('module', {'key': '同名模块'}, player, None, set(), 0, {})
        self.assertEqual(result['module_key'], 'action')
        self.assertEqual(result['template'], 'images/target.png')

    def test_python_rejects_recognition_id_and_ambiguous_action_names(self):
        player = SimpleNamespace(_execute_action=Mock())
        with self.assertRaisesRegex(ValueError, '找不到动作模块「recognition」'):
            _request('module', {'key': 'recognition'}, player, None, set(), 0, {})
        self.objects['second'] = self.action
        self.save()
        with self.assertRaisesRegex(ValueError, '^动作模块「同名模块」重名，请在模块库中改成不同名称。$'):
            _request('module', {'key': '同名模块'}, player, None, set(), 0, {})
        player._execute_action.assert_not_called()

    def test_batch_insert_rejects_persisted_number_binding(self):
        self.objects['recognition'] = {**self.recognition, 'recognize': 'number'}
        self.save()
        path = storage.save_script(MacroScript(name='脚本', actions=[]))
        added, skipped, errors = prepend_module_to_scripts('action', 'switch', [path])
        self.assertEqual((added, skipped), (0, []))
        self.assertIn('读取数字', errors[0][1])
        self.assertEqual(storage.load_script(path).actions, [])

    def test_batch_insert_reports_missing_recognition_without_writing(self):
        self.objects.pop('recognition')
        self.save()
        path = storage.save_script(MacroScript(name='脚本', actions=[]))
        added, _, errors = prepend_module_to_scripts('action', 'switch', [path])
        self.assertEqual(added, 0)
        self.assertIn('识别模块', errors[0][1])
        self.assertEqual(storage.load_script(path).actions, [])

    def test_guard_keeps_action_name_category_and_branches(self):
        self.objects['recognition']['name'] = '识别名称'
        self.save()
        result = script_guard_object({'type': 'global_detect', 'module_ref': True, 'module_key': 'action'})
        self.assertEqual(result['name'], '同名模块')
        self.assertEqual(result['category'], 'workflow_global')
        self.assertEqual(result['template'], 'images/target.png')
        self.assertEqual(result['on_success_actions'], [{'type': 'delay', 'ms': 7}])

    def test_trigger_missing_reference_does_not_use_stale_template(self):
        service = GuardService()
        with self.assertRaisesRegex(ValueError, '不存在'):
            service.register_trigger({'module_key': 'missing', 'template': 'images/stale.png'})
        self.assertEqual(service.guards, [])

    def test_action_execution_rejects_missing_recognition_and_disabled_actions(self):
        for key in ('missing', 'recognition'):
            with self.subTest(key=key), self.assertRaisesRegex((ValueError, RuntimeError), '动作模块'):
                self.player._execute_image({'type': 'image_match', 'module_ref': True, 'module_key': key}, None)
        self.objects['action']['enabled'] = False
        self.save()
        with self.assertRaisesRegex((ValueError, RuntimeError), '禁用'):
            self.player._execute_image({'type': 'image_match', 'module_ref': True, 'module_key': 'action'}, None)

    def test_bundle_round_trip_includes_recognition_and_relocates_binding(self):
        script = MacroScript(name='模块引用', actions=[{'type': 'image_match', 'module_ref': True, 'module_key': 'action'}])
        bundle = self.root / 'modules.zip'
        export_bundle(bundle, script=script)
        with zipfile.ZipFile(bundle) as archive:
            objects = json.loads(archive.read('modules.json'))
            self.assertEqual(set(objects), {'action', 'recognition'})
            self.assertEqual(len([name for name in archive.namelist() if name.startswith('images/')]), 1)
        _, entry = import_bundle(bundle)
        key = storage.load_script(entry).actions[0]['module_key']
        objects = storage.load_module_objects()
        imported = objects[key]
        self.assertNotEqual(imported['recognition_key'], 'recognition')
        self.assertEqual(imported['on_success_actions'], [{'type': 'delay', 'ms': 7}])
        self.assertTrue(storage.resolve_path(objects[imported['recognition_key']]['template']).is_file())

    def test_python_bundle_name_resolves_action(self):
        source = self.root / 'source.py'
        source.write_text('MACROFLOW = {"modules": ["同名模块"]}\ndef main(ctx):\n    ctx.module("同名模块")\n', encoding='utf-8')
        script = MacroScript(name='Python', actions=[{'type': 'python_script', 'path': str(source)}])
        bundle = self.root / 'python.zip'
        export_bundle(bundle, script=script)
        _, entry = import_bundle(bundle)
        key = storage.load_script(entry).actions[0]['module_bindings']['同名模块']
        self.assertEqual(storage.load_module_objects()[key]['module_kind'], 'action')

    def test_workflow_builder_resolves_recognition_fields(self):
        from macroflow.ui.qt.workflow_editor import build_global_action, build_module_action
        for builder in (build_module_action, build_global_action):
            with self.subTest(builder=builder.__name__):
                result = builder('action', self.action)
                self.assertEqual(result['template'], 'images/target.png')
                self.assertEqual(result['region'], [10, 20, 30, 40])
                self.assertEqual(result['module_name'], '同名模块')

    def test_workflow_guards_resolve_saved_recognition(self):
        service = GuardService()
        workflow = Workflow(steps=[{'kind': 'global_module', 'config': {'module_key': 'action'}}])
        self.assertEqual(service.register_workflow(workflow), 1)
        self.assertEqual(service.guards[0].obj['template'], 'images/target.png')
        self.assertEqual(service.guards[0].obj['category'], 'workflow_global')

    def test_trigger_binding_uses_supplied_registry_snapshot(self):
        from macroflow.ui.qt.trigger_editor import build_trigger
        objects = {'local-action': self.action, 'recognition': self.recognition}
        result = build_trigger(module_key='local-action', modules=objects, template='',
                               mode='template', region=[], threshold=0.85,
                               interval_seconds=3, hold_ms=1000, template_regions={})
        self.assertEqual(result['template'], 'images/target.png')
        self.assertEqual(result['region'], [10, 20, 30, 40])

    def test_interval_plugin_resolves_bound_recognition(self):
        from macroflow.ui.qt.context import AppContext
        context = SimpleNamespace(module_objects=self.objects, playback=SimpleNamespace(player=None))
        with patch('macroflow.core.image_match.find_template', return_value={'x': 1}) as match:
            self.assertTrue(AppContext._recognize_plugin_condition(context, {'module_key': 'action'}))
        self.assertEqual(match.call_args.args[:3],
                         (self.root / 'images' / 'target.png', 0.93, (10, 20, 30, 40)))

    def test_interval_candidates_use_bound_type_and_enabled_status(self):
        from macroflow.services.interval_plugins import condition_candidates, recognition_condition
        self.objects['recognition']['recognize'] = 'text'
        self.assertEqual(recognition_condition({'module_key': 'action'}, self.objects)['type'], 'ocr_match')
        self.objects['recognition']['recognize'] = 'number'
        self.assertEqual(condition_candidates(self.objects), [])
        self.objects['recognition']['recognize'] = 'image'
        self.objects['recognition']['enabled'] = False
        self.assertEqual(condition_candidates(self.objects), [])

    def test_script_editor_rejects_recognition_execution_reference(self):
        from macroflow.ui.qt.action_editor import ActionDialog
        context = SimpleNamespace(kind='image_match', module_objects=self.objects)
        with self.assertRaisesRegex(ValueError, '动作模块'):
            ActionDialog._validate_module_row(context, {'module_ref': True, 'module_key': 'recognition'})

    def test_script_editor_number_comparison_is_stored_on_action(self):
        from macroflow.ui.qt.action_editor import ActionDialog
        self.objects['recognition']['recognize'] = 'number'
        self.objects['action']['expected_number'] = 0
        context = SimpleNamespace(kind='image_match', module_objects=self.objects)
        ActionDialog._validate_module_row(context, {'module_ref': True, 'module_key': 'action'})


if __name__ == '__main__':
    unittest.main()
