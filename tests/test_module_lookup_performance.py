"""Fresh, owned single-key module reads without whole-library normalization."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from macroflow.core import module_schema as schema, modules, storage
from macroflow.core.models import END_CURRENT_SCRIPT_LABEL
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player import image as player_image


class ModuleLookupPerformanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'modules.json'
        self.enterContext(patch.object(storage, 'TEMPLATE_REGIONS_PATH', self.path))
        self.recognition = schema.new_recognition_module(
            name='识别', template='test.png', region=[1, 2, 30, 40])
        self.action = schema.new_action_module(
            name='动作', recognition_key='r', start_delay_ms=0,
            on_success_actions=[{'type': 'delay', 'ms': 7}])
        self.raw = {'a': self.action, 'r': self.recognition}
        self.raw.update({f'unrelated:{i}': self.recognition for i in range(240)})
        self.write(self.raw)

    def write(self, value):
        self.path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def test_image_lookup_normalizes_only_requested_dependency_set_and_reads_once(self):
        with patch.object(storage, '_normalize_object', wraps=storage._normalize_object) as normalize, \
                patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read:
            result = modules.image_module_for_key('a')
        self.assertEqual(result['template'], 'test.png')
        self.assertEqual(result['name'], '动作')
        read.assert_called_once_with()
        self.assertLessEqual(normalize.call_count, 4)
        self.assertEqual({call.args[1] for call in normalize.call_args_list}, {'a', 'r'})

    def test_bound_execution_uses_narrow_one_snapshot_read(self):
        player = MacroPlayer()
        player._probe_bound_recognition = Mock(return_value={'matched': True})
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock(return_value=('done', 7))
        original_read = storage._read_module_repository

        def read_then_edit():
            snapshot = original_read()
            self.write({'a': {**self.action, 'name': 'edited'},
                        'r': {**self.recognition, 'template': 'edited.png'}})
            return snapshot

        with patch.object(storage, '_read_module_repository', side_effect=read_then_edit) as read, \
                patch.object(storage, '_normalize_object', wraps=storage._normalize_object) as normalize:
            result = player._execute_bound_module({'module_key': 'a'})
        read.assert_called_once_with()
        self.assertLessEqual(normalize.call_count, 4)
        self.assertEqual(result, ('done', 7))
        self.assertEqual(player._probe_bound_recognition.call_args.args[0]['template'], 'test.png')
        self.assertEqual(player._run_bound_action_list.call_args.kwargs['module']['name'], '动作')

    def test_targeted_values_match_full_strict_legacy_and_builtin_normalization(self):
        self.raw.update({
            'legacy.png': [1, 2, 30, 40],
            'legacy': {'category': 'global', 'threshold': 4, 'recheck_after_3s': True},
            'invalid': False, '  ': self.recognition,
            '结束当前脚本，执行工作流下一项': self.action,
            'spaced': {**self.action, 'recognition_key': ' r '},
            'numeric': {**self.action, 'recognition_key': 123},
            '123': self.recognition,
        })
        self.write(self.raw)
        full = storage.load_module_objects()
        for key in (*self.raw, END_CURRENT_SCRIPT_LABEL, '重新执行工作流', 'missing'):
            with self.subTest(key=key):
                narrowed = storage.load_module_objects(key=key)
                self.assertEqual(narrowed.get(key), full.get(key))
                for builtin in (END_CURRENT_SCRIPT_LABEL, '重新执行工作流'):
                    self.assertEqual(narrowed[builtin], full[builtin])
                obj = full.get(key, {})
                if obj.get('module_kind') == 'action':
                    ref = str(obj.get('recognition_key') or '').strip()
                    self.assertEqual(narrowed.get(ref), full.get(ref))
        self.assertNotIn('结束当前脚本，执行工作流下一项',
                         storage.load_module_objects(key='结束当前脚本，执行工作流下一项'))

    def test_custom_builtins_and_builtin_recognition_references_are_not_overwritten(self):
        for builtin in (END_CURRENT_SCRIPT_LABEL, '重新执行工作流'):
            with self.subTest(builtin=builtin):
                self.write({builtin: self.recognition, 'a': {**self.action, 'recognition_key': builtin}})
                full = storage.load_module_objects()
                narrowed = storage.load_module_objects(key='a')
                self.assertEqual(narrowed[builtin], full[builtin])
                self.assertEqual(modules.image_module_for_key('a')['template'], 'test.png')

    def test_resolution_errors_match_full_repository(self):
        cases = [({}, 'missing'), ({'a': {**self.action, 'enabled': False}}, 'a'),
                 ({'a': self.recognition}, 'a'),
                 ({'a': self.action}, 'a'),
                 ({'a': self.action, 'r': self.action}, 'a'),
                 ({'a': self.action, 'r': {**self.recognition, 'enabled': False}}, 'a'),
                 ({'a': self.action, 'r': {**self.recognition, 'recognize': 'text'}}, 'a'),
                 ({'legacy': [1, 2, 30, 40]}, 'legacy'),
                 ({}, END_CURRENT_SCRIPT_LABEL),
                 ({'a': {**self.action, 'recognition_key': '结束当前脚本，执行工作流下一项'},
                   '结束当前脚本，执行工作流下一项': self.recognition}, 'a')]
        for raw, key in cases:
            with self.subTest(raw=raw, key=key):
                self.write(raw)
                full = storage.load_module_objects()
                def from_full():
                    recognition = modules.recognition_module_for_key(key, full)
                    if recognition.get('recognize') != 'image':
                        raise ValueError(f'图片条件需要图像识别模块：{full[key].get("name") or key}')
                    return {**recognition, 'name': full[key].get('name') or recognition.get('name')}
                try:
                    expected = from_full()
                except ValueError as error:
                    with self.assertRaises(ValueError) as actual:
                        modules.image_module_for_key(key)
                    self.assertEqual(str(actual.exception), str(error))
                else:
                    self.assertEqual(modules.image_module_for_key(key), expected)

    def test_bound_execution_errors_and_callbacks_match_full_repository(self):
        cases = [({}, 'missing'), ({'a': {**self.action, 'enabled': False}}, 'a'),
                 ({'a': self.recognition}, 'a'), ({'a': self.action}, 'a'),
                 ({'a': self.action, 'r': self.action}, 'a'),
                 ({'a': self.action, 'r': {**self.recognition, 'enabled': False}}, 'a'),
                 ({'a': self.action, 'r': self.recognition}, 'a'),
                 ({}, END_CURRENT_SCRIPT_LABEL), ({}, '重新执行工作流'),
                 ({END_CURRENT_SCRIPT_LABEL: {**self.action, 'recognition_key': 'r'},
                   'r': self.recognition}, END_CURRENT_SCRIPT_LABEL),
                 ({'结束当前脚本，执行工作流下一项': self.action}, '结束当前脚本，执行工作流下一项')]

        def execute(key):
            player = MacroPlayer()
            player._wait = Mock()
            player._probe_bound_recognition = Mock(return_value={'matched': True})
            player._run_bound_action_list = Mock()
            player._module_result_route = Mock(return_value=('done', 7))
            try:
                result = ('return', player._execute_bound_module({'module_key': key}))
            except (ValueError, RuntimeError) as error:
                result = ('error', type(error), str(error))
            return (result, player._wait.call_args_list,
                    player._probe_bound_recognition.call_args_list,
                    player._run_bound_action_list.call_args_list,
                    player._module_result_route.call_args_list)

        for raw, key in cases:
            with self.subTest(raw=raw, key=key):
                self.write(raw)
                full = storage.load_module_objects()
                with patch.object(player_image, 'load_module_objects', return_value=full):
                    expected = execute(key)
                self.assertEqual(execute(key), expected)

    def test_edits_replacement_deletion_and_path_switch_are_visible_immediately(self):
        self.assertEqual(modules.image_module_for_key('a')['template'], 'test.png')
        self.raw['r'] = {**self.recognition, 'template': 'edit.png'}
        self.write(self.raw)
        self.assertEqual(modules.image_module_for_key('a')['template'], 'edit.png')
        replacement = self.path.with_suffix('.replacement')
        replacement.write_text(json.dumps({'r': {**self.recognition, 'template': 'replace.png'}}), encoding='utf-8')
        replacement.replace(self.path)
        self.assertEqual(modules.image_module_for_key('r')['template'], 'replace.png')
        with self.assertRaisesRegex(ValueError, '模块不存在：a'):
            modules.image_module_for_key('a')
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, '模块不存在：r'):
            modules.image_module_for_key('r')
        other = self.path.with_name('other.json')
        other.write_text(json.dumps({'r': {**self.recognition, 'template': 'other.png'}}), encoding='utf-8')
        with patch.object(storage, 'TEMPLATE_REGIONS_PATH', other):
            self.assertEqual(modules.image_module_for_key('r')['template'], 'other.png')

    def test_image_resolution_retains_action_and_recognition_from_one_raw_read(self):
        original_read = storage._read_module_repository
        def read_then_edit():
            snapshot = original_read()
            self.write({'a': {**self.action, 'name': 'edited'},
                        'r': {**self.recognition, 'template': 'edited.png'}})
            return snapshot
        with patch.object(storage, '_read_module_repository', side_effect=read_then_edit) as read:
            image = modules.image_module_for_key('a')
        read.assert_called_once_with()
        self.assertEqual((image['name'], image['template']), ('动作', 'test.png'))

    def test_each_lookup_owns_nested_values_without_mutating_source_or_other_reads(self):
        before = self.path.read_bytes()
        first = storage.load_module_objects(key='a')
        second = storage.load_module_objects(key='a')
        first['a']['on_success_actions'][0]['ms'] = 999
        first['r']['region'][0] = 999
        image = modules.image_module_for_key('a')
        image['region'][1] = 999
        self.assertEqual(second['a']['on_success_actions'][0]['ms'], 7)
        self.assertEqual(second['r']['region'], [1, 2, 30, 40])
        self.assertEqual(modules.image_module_for_key('a')['region'], [1, 2, 30, 40])
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_and_unreadable_repositories_preserve_full_loader_logs_and_builtins(self):
        for data in (b'{', b'[]', b'null', b'42', b'\xff'):
            with self.subTest(data=data):
                self.path.write_bytes(data)
                with self.assertLogs(storage.__name__, level='WARNING') as full_logs:
                    full = storage.load_module_objects()
                with self.assertLogs(storage.__name__, level='WARNING') as narrow_logs:
                    narrowed = storage.load_module_objects(key='a')
                self.assertEqual(full, narrowed)
                self.assertEqual(full_logs.output, narrow_logs.output)
                self.assertEqual(self.path.read_bytes(), data)
        with patch.object(Path, 'read_bytes', side_effect=PermissionError('fixture denied')):
            with self.assertLogs(storage.__name__, level='WARNING') as full_logs:
                full = storage.load_module_objects()
            with self.assertLogs(storage.__name__, level='WARNING') as narrow_logs:
                narrowed = storage.load_module_objects(key='a')
        self.assertEqual(full, narrowed)
        self.assertEqual(full_logs.output, narrow_logs.output)

    def test_missing_and_empty_repositories_are_normal_reads(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    self.path.unlink()
                else:
                    self.write({})
                with self.assertNoLogs(storage.__name__, level='WARNING'):
                    self.assertEqual(storage.load_module_objects(key='a'), storage.load_module_objects())

    def test_default_full_load_and_save_keep_unrelated_modules(self):
        with patch.object(storage, '_normalize_object', wraps=storage._normalize_object) as normalize:
            full = storage.load_module_objects()
        self.assertEqual(normalize.call_count, 242)
        full['a']['name'] = 'saved'
        storage.save_module_objects(full)
        loaded = storage.load_module_objects()
        self.assertEqual(set(full), set(loaded))
        self.assertEqual(loaded['unrelated:239'], full['unrelated:239'])
        self.assertEqual(loaded['a']['name'], 'saved')
