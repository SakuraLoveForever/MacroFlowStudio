"""A script preview owns one lazy successful module-name snapshot, never runtime state."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from macroflow import cli_documents
from macroflow.core import module_schema, storage
from macroflow.services import actions
from macroflow.services.execution_preview import execution_preview


class LibraryPreviewSnapshotTests(unittest.TestCase):
    key = 'module:action'
    recognition_key = 'module:recognition'

    def setUp(self):
        parent = Path(__file__).resolve().parents[1] / '.tmp' / 'preview-snapshot-tests'
        parent.mkdir(parents=True, exist_ok=True)
        temporary = TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = self.root / 'modules.json'
        self.script = self.root / 'script.json'
        self.enterContext(patch.object(storage, 'TEMPLATE_REGIONS_PATH', self.repository))
        self.raw = {
            self.key: module_schema.new_action_module(name='原名称', recognition_key=self.recognition_key),
            self.recognition_key: module_schema.new_recognition_module(
                name='识别名称', template='images/target.png', region=[1, 2, 30, 40]),
        }
        self.raw.update({f'unrelated:{i}': module_schema.new_recognition_module(
            name=f'其它 {i}', template=f'images/{i}.png', region=[1, 2, 30, 40]) for i in range(240)})
        self.write_repository(self.raw)

    def write_repository(self, value, *, path=None, atomic=False):
        target = path or self.repository
        raw = json.dumps(value, ensure_ascii=False).encode('utf-8')
        if atomic:
            replacement = target.with_suffix('.replacement')
            replacement.write_bytes(raw)
            replacement.replace(target)
        else:
            target.write_bytes(raw)

    def write_script(self, values):
        rows = [dict(value, action_id=f'row-{i}') for i, value in enumerate(values)]
        self.script.write_text(json.dumps({'name': 'preview', 'actions': rows,
                                         'settings': {'trigger': {'fixture': True}}}, ensure_ascii=False), encoding='utf-8')
        return self.script

    def reference(self, **changes):
        return {'type': 'image_match', 'module_ref': True, 'module_key': self.key, **changes}

    def preview(self, objects=None):
        return execution_preview('script', self.script, objects)

    def expected_reference(self, row, name='原名称'):
        return (str(row), '模块', f'{name} · 成功 continue / 失败 continue', '0 ms')

    def test_complete_128_action_preview_reads_and_normalizes_real_repository_once(self):
        values = [self.reference() if i % 3 == 0 else {'type': 'delay', 'ms': i % 9} for i in range(128)]
        self.write_script(values)
        original_script, original_repository = self.script.read_bytes(), self.repository.read_bytes()
        expected = [self.expected_reference(i + 1) if i % 3 == 0 else
                    (str(i + 1), '延时', f'等待 {i % 9} ms', '0 ms') for i in range(128)]
        with (patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read,
              patch.object(storage, '_normalize_object', wraps=storage._normalize_object) as normalize):
            self.assertEqual(self.preview(), expected)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(normalize.call_count, 242)
        self.assertEqual(self.script.read_bytes(), original_script)
        self.assertEqual(self.repository.read_bytes(), original_repository)

    def test_script_still_ignores_none_empty_nonempty_and_hostile_caller_mappings(self):
        class Unused(dict):
            def __bool__(self):
                raise AssertionError('script caller mapping was consumed')

            def get(self, *args):
                raise AssertionError('script caller mapping was consumed')

        self.write_script([self.reference(), self.reference()])
        for supplied in [None, {}, {self.key: {'name': '外部旧名称'}}, Unused({self.key: {}})]:
            with self.subTest(mapping_type=type(supplied).__name__):
                with patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read:
                    self.assertEqual(self.preview(supplied), [self.expected_reference(1), self.expected_reference(2)])
                self.assertEqual(read.call_count, 1)

    def test_empty_delay_and_keyless_rows_never_load_the_repository(self):
        cases = [[], [{'type': 'delay', 'ms': 7}], [self.reference(module_key='')],
                 [self.reference(module_key='  ')], [{'type': 'global_detect', 'jump_row': 1, 'template': ''}]]
        for values in cases:
            with self.subTest(values=values):
                self.write_script(values)
                with patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read:
                    result = self.preview()
                self.assertEqual(len(result), len(values))
                read.assert_not_called()

    def test_python_logic_metadata_remains_unexecuted_and_does_not_load_modules(self):
        source = self.root / 'logic.py'
        source.write_text('raise AssertionError("USER SOURCE EXECUTED")\ndef main(ctx): pass\n', encoding='utf-8')
        with patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read:
            self.assertEqual(execution_preview('script', source),
                             [('1', '脚本逻辑', str(source.resolve()), '0 ms')])
        read.assert_not_called()

    def test_nonreference_template_rows_also_share_name_snapshot_without_live_fallback(self):
        self.write_script([{'type': 'image_match', 'template': self.key},
                           {'type': 'global_detect', 'template': self.key, 'jump_row': 1}])
        with (patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read,
              patch.object(storage, 'registered_module_object', wraps=storage.registered_module_object) as live):
            self.assertEqual(self.preview(), [('1', '识图', '原名称 · 全屏', '0 ms'),
                                              ('2', '全局检测', '原名称 · 全屏', '0 ms')])
        self.assertEqual(read.call_count, 1)
        live.assert_not_called()

    def test_actual_infinity_error_stays_per_row_and_cli_does_not_fail_the_page(self):
        broken = {**self.raw, 'legacy-broken': {'region': [0, 0, float('inf'), 5]}}
        self.write_repository(broken)
        self.write_script([self.reference(), {'type': 'delay', 'ms': 7}, self.reference()])
        stdout = StringIO()
        with (patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read,
              redirect_stdout(stdout)):
            status = cli_documents._preview_library(SimpleNamespace(kind='script', path=str(self.script)))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(stdout.getvalue()), [
            {'row': 1, 'type': '动作', 'content': '配置有误', 'delay': '0 ms'},
            {'row': 2, 'type': '延时', 'content': '等待 7 ms', 'delay': '0 ms'},
            {'row': 3, 'type': '动作', 'content': '配置有误', 'delay': '0 ms'},
        ])
        self.assertEqual(read.call_count, 2)

    def test_failed_load_retries_once_on_next_row_then_keeps_first_success(self):
        self.write_repository({**self.raw, 'legacy-broken': {'region': [0, 0, float('inf'), 5]}})
        self.write_script([self.reference(), self.reference(), self.reference()])
        original_read = storage._read_module_repository
        calls = []

        def recover_after_read():
            value = original_read()
            calls.append(value)
            if len(calls) == 1:
                self.write_repository(self.raw, atomic=True)
            return value

        with patch.object(storage, '_read_module_repository', side_effect=recover_after_read):
            self.assertEqual(self.preview(), [('1', '动作', '配置有误', '0 ms'),
                                              self.expected_reference(2), self.expected_reference(3)])
        self.assertEqual(len(calls), 2)

    def test_mid_preview_rename_or_delete_is_visible_only_to_the_next_preview(self):
        self.write_script([self.reference(), self.reference(), self.reference()])
        for change in ['rename', 'delete']:
            with self.subTest(change=change):
                self.write_repository(self.raw)
                changed = deepcopy(self.raw)
                if change == 'rename':
                    changed[self.key]['name'] = '新名称'
                else:
                    del changed[self.key]
                original_read = storage._read_module_repository
                calls = []

                def replace_after_read():
                    value = original_read()
                    calls.append(value)
                    if len(calls) == 1:
                        self.write_repository(changed, atomic=True)
                    return value

                with patch.object(storage, '_read_module_repository', side_effect=replace_after_read):
                    self.assertEqual(self.preview(), [self.expected_reference(i) for i in range(1, 4)])
                    name = '新名称' if change == 'rename' else '模块已失效'
                    self.assertEqual(self.preview(), [self.expected_reference(i, name) for i in range(1, 4)])
                self.assertEqual(len(calls), 2)

    def test_each_preview_observes_repository_replacement_removal_and_path_switch(self):
        self.write_script([self.reference()])
        original_read = storage._read_module_repository
        with patch.object(storage, '_read_module_repository', wraps=original_read) as read:
            self.assertEqual(self.preview(), [self.expected_reference(1)])
            changed = deepcopy(self.raw)
            changed[self.key]['name'] = '已替换'
            self.write_repository(changed, atomic=True)
            self.assertEqual(self.preview(), [self.expected_reference(1, '已替换')])
            self.repository.unlink()
            self.assertEqual(self.preview(), [self.expected_reference(1, '模块已失效')])
            other = self.root / 'other.json'
            changed[self.key]['name'] = '另一个仓库'
            self.write_repository(changed, path=other)
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', other):
                self.assertEqual(self.preview(), [self.expected_reference(1, '另一个仓库')])
        self.assertEqual(read.call_count, 4)

    def test_corrupt_repository_warns_once_per_preview_and_again_next_time(self):
        self.write_script([self.reference(), self.reference(), self.reference()])
        for raw in [b'{', b'\xff', b'[]']:
            with self.subTest(raw=raw):
                self.repository.write_bytes(raw)
                for _ in range(2):
                    with (self.assertLogs(storage.__name__, level='WARNING') as logs,
                          patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read):
                        self.assertEqual(self.preview(), [self.expected_reference(i, '模块已失效') for i in range(1, 4)])
                    self.assertEqual(len(logs.output), 1)
                    self.assertIn('已损坏', logs.output[0])
                    self.assertEqual(read.call_count, 1)
                self.assertEqual(self.repository.read_bytes(), raw)

    def test_repository_read_failure_warns_once_without_becoming_a_silent_empty_store(self):
        self.write_script([self.reference(), self.reference()])
        original = Path.read_bytes

        def fail_owned_repository(path):
            if path == self.repository:
                raise PermissionError('explicit owned read error')
            return original(path)

        with (patch.object(Path, 'read_bytes', fail_owned_repository),
              self.assertLogs(storage.__name__, level='WARNING') as logs,
              patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read):
            self.assertEqual(self.preview(), [self.expected_reference(1, '模块已失效'),
                                              self.expected_reference(2, '模块已失效')])
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn('explicit owned read error', logs.output[0])

    def test_successful_empty_raw_repository_is_still_cached_for_the_preview(self):
        self.write_repository({})
        self.write_script([self.reference(), self.reference()])
        with (self.assertNoLogs(storage.__name__, level='WARNING'),
              patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read):
            self.assertEqual(self.preview(), [self.expected_reference(1, '模块已失效'),
                                              self.expected_reference(2, '模块已失效')])
        self.assertEqual(read.call_count, 1)

    def test_display_names_keep_disabled_recognition_legacy_and_missing_fallback_semantics(self):
        self.raw[self.key]['enabled'] = False
        self.raw['images/legacy.png'] = [1, 2, 30, 40]
        self.write_repository(self.raw)
        values = [self.reference(), self.reference(module_key=self.recognition_key),
                  self.reference(module_key='images/legacy.png'),
                  self.reference(module_key='module:missing', module_name='旧显示名'),
                  self.reference(module_key='module:missing'), {'type': 'delay', 'ms': 'bad'},
                  {'type': 'jump', 'jump_action_id': 'row-0'}]
        self.write_script(values)
        self.assertEqual(self.preview(), [self.expected_reference(1), self.expected_reference(2, '识别名称'),
            self.expected_reference(3, 'legacy'), self.expected_reference(4, '旧显示名'),
            self.expected_reference(5, '模块已失效'), ('6', '动作', '配置有误', '0 ms'),
            ('7', '跳转', '跳转到 第 1 行', '0 ms')])

    def test_runtime_trace_and_generic_registered_lookup_remain_fresh(self):
        event = {'action': self.reference()}
        original_read = storage._read_module_repository
        with patch.object(storage, '_read_module_repository', wraps=original_read) as read:
            self.assertIn('原名称', actions.trace_action_text(event))
            changed = deepcopy(self.raw)
            changed[self.key]['name'] = '实时新名称'
            self.write_repository(changed)
            self.assertIn('实时新名称', actions.trace_action_text(event))
            self.assertEqual(storage.registered_module_object(self.key)['name'], '实时新名称')
        self.assertEqual(read.call_count, 3)

    def test_workflow_preview_keeps_existing_caller_mapping_semantics(self):
        workflow = self.root / 'workflow.json'
        workflow.write_text(json.dumps({'steps': [{'kind': 'module', 'step_id': 'step-0',
            'action': {'module_key': self.key}}]}), encoding='utf-8')
        with patch.object(storage, '_read_module_repository', wraps=storage._read_module_repository) as read:
            for supplied in [None, {}]:
                self.assertEqual(execution_preview('workflow', workflow, supplied),
                                 [('1', '模块 · module:action', '', '')])
            self.assertEqual(execution_preview('workflow', workflow, {self.key: {'name': '调用方名称'}}),
                             [('1', '模块 · 调用方名称', '', '')])
        read.assert_not_called()
