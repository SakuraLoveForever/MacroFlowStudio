"""Batch script reads share a fresh, lazy library snapshot without executing sources."""
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.services import library, module_library
from macroflow.script_source import fingerprint


class ModuleLibrarySnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.scripts = self.root / 'scripts'
        self.first, self.second = self.scripts / 'first', self.scripts / 'second'
        self.first.mkdir(parents=True)
        self.second.mkdir()
        self.settings = {key: '' for _, key, _ in storage.SCRIPT_CATEGORY_DIRS}
        self.settings.update(challenge_scripts_dir=str(self.first), level_scripts_dir=str(self.second),
                             mainline_scripts_dir=str(self.first))
        stack = self.enterContext(ExitStack())
        for name, value in (('BASE_DIR', self.root), ('SCRIPTS_DIR', self.scripts),
                            ('WORKFLOWS_DIR', self.root / 'workflows')):
            stack.enter_context(patch.object(storage, name, value))
        stack.enter_context(patch.object(storage, 'load_app_settings', return_value=self.settings))

    def target(self, folder=None):
        path = (folder or self.second) / 'target.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'name': 'target', 'actions': []}), encoding='utf-8')
        return path.resolve()

    def source(self, name, *, sidecar=False, reference='target'):
        path = self.first / f'{name}.py'
        options = '' if sidecar else ', settings={}'
        path.write_text('from macroflow.script_code import run_script, sequence\n'
                        f'def build_script():\n    return sequence(run_script({reference!r}){options})\n',
                        encoding='utf-8')
        if sidecar:
            path.with_suffix('.py.meta').write_text(json.dumps({
                'format': 'macroflow-script-1', 'script': {}, 'rows': []}), encoding='utf-8')
        return path.resolve()

    def discover_count(self):
        return patch.object(library, 'discover_library', wraps=library.discover_library)

    def test_mixed_inline_sidecar_batch_discovers_library_once_across_duplicate_roots(self):
        target = self.target()
        inline = self.source('inline')
        sidecar = self.source('sidecar', sidecar=True)
        invalid = self.first / 'invalid.py'
        invalid.write_text('raise AssertionError("must never execute")\n'
                           'def build_script():\n    return missing()\n', encoding='utf-8')
        with self.discover_count() as discover:
            paths = module_library.configured_script_files(self.settings)
        self.assertEqual(paths, [inline, sidecar, target])
        self.assertEqual(discover.call_count, 1)
        paths.clear()
        self.assertEqual(module_library.configured_script_files(self.settings), [inline, sidecar, target])

    def test_direct_root_batch_shares_references_for_inline_and_sidecar(self):
        self.target()
        inline, sidecar = self.source('inline'), self.source('sidecar', sidecar=True)
        with self.discover_count() as discover:
            self.assertEqual(module_library.valid_scripts_in(self.first), [inline, sidecar])
        self.assertEqual(discover.call_count, 1)

    def test_relative_references_do_not_discover_library(self):
        target = self.target(self.first)
        inline = self.source('inline', reference='./target.json')
        sidecar = self.source('sidecar', sidecar=True, reference='./target.json')
        with self.discover_count() as discover:
            self.assertEqual(module_library.valid_scripts_in(self.first), [inline, sidecar, target])
        self.assertEqual(discover.call_count, 0)

    def test_each_batch_reads_new_deleted_renamed_and_ambiguous_targets(self):
        inline, sidecar = self.source('inline'), self.source('sidecar', sidecar=True)
        self.assertEqual(module_library.configured_script_files(self.settings), [])
        target = self.target()
        self.assertEqual(module_library.configured_script_files(self.settings), [inline, sidecar, target])
        renamed = target.with_name('renamed.json')
        target.rename(renamed)
        self.assertEqual(module_library.configured_script_files(self.settings), [renamed])
        renamed.unlink()
        self.assertEqual(module_library.configured_script_files(self.settings), [])
        target = self.target()
        duplicate = self.target(self.first)
        self.assertEqual(set(module_library.configured_script_files(self.settings)), {target, duplicate})
        duplicate.unlink()
        self.assertEqual(module_library.configured_script_files(self.settings), [inline, sidecar, target])

    def test_sidecar_expected_target_check_is_not_bypassed_by_shared_snapshot(self):
        target = self.target()
        inline, sidecar = self.source('inline'), self.source('sidecar', sidecar=True)
        pinned = self.target(self.root / 'outside')
        sidecar.with_suffix('.py.meta').write_text(json.dumps({
            'format': 'macroflow-script-1', 'script': {}, 'rows': [{
                'call': fingerprint('run_script', ['target'], {}), 'kind': 'script_ref',
                'script': str(pinned), 'script_name': 'target', 'script_target': str(pinned),
            }]}), encoding='utf-8')
        self.assertEqual(module_library.configured_script_files(self.settings), [inline, target])

    def test_module_reference_search_uses_one_snapshot_and_returns_independent_actions(self):
        self.target()
        inline, sidecar = self.source('inline'), self.source('sidecar', sidecar=True)
        for source in (inline, sidecar):
            body = source.read_text('utf-8').replace('run_script, sequence', 'run_script, sequence, action')
            body = body.replace('sequence(run_script', 'sequence(action("image_match", module_ref=True, module_key="module:test"), run_script')
            source.write_text(body, encoding='utf-8')
        with self.discover_count() as discover:
            references = module_library.find_module_references('module:test', [inline, sidecar])
        self.assertEqual([(row['path'], row['index']) for row in references], [(inline, 0), (sidecar, 0)])
        self.assertEqual(discover.call_count, 1)
        references[0]['action']['module_key'] = 'changed'
        self.assertEqual(module_library.module_usage_counts('module:test', [inline, sidecar]),
                         {inline: 1, sidecar: 1})

    def module_objects(self):
        objects = {'module:test': new_action_module(name='测试模块', recognition_key='recognition'),
                   'recognition': new_recognition_module(name='识别', recognize='image', template='image.png')}
        self.enterContext(patch.object(module_library, 'load_module_objects', return_value=objects))
        self.enterContext(patch.object(storage, 'load_module_objects', return_value=objects))

    def test_batch_module_load_and_save_share_snapshot_for_inline_and_sidecar(self):
        target = self.target().rename(self.second / '目标.json')
        inline = self.source('原生', reference='目标')
        sidecar = self.source('旁车', sidecar=True, reference='目标')
        self.module_objects()
        for operation in (
                lambda: module_library.prepend_module_to_scripts('module:test', 'switch', [inline, sidecar]),
                lambda: module_library.remove_module_from_scripts('module:test', [inline, sidecar])):
            with self.discover_count() as discover:
                self.assertEqual(operation(), (2, [], []))
            self.assertEqual(discover.call_count, 1)
            self.assertTrue(sidecar.with_suffix('.py.meta').is_file())
            for path in (inline, sidecar):
                references = [row for row in storage.load_script(path).actions if row['type'] == 'script_ref']
                self.assertEqual([row['script'] for row in references], [str(target)])
        module_library.prepend_module_to_scripts('module:test', 'switch', [inline, sidecar])
        references = module_library.find_module_references('module:test', [inline, sidecar])
        with self.discover_count() as discover:
            self.assertEqual(module_library.remove_module_references(references), (2, [], []))
        self.assertEqual(discover.call_count, 1)

    def test_ambiguous_batch_module_application_preserves_sources_and_reports_errors(self):
        self.target()
        self.target(self.first)
        inline, sidecar = self.source('inline'), self.source('sidecar', sidecar=True)
        self.module_objects()
        original = {path: path.read_bytes() for path in (inline, sidecar)}
        with self.discover_count() as discover:
            changed, skipped, errors = module_library.prepend_module_to_scripts(
                'module:test', 'switch', [inline, sidecar])
        self.assertEqual((changed, skipped), (0, []))
        self.assertEqual([path for path, _ in errors], [inline, sidecar])
        self.assertTrue(all('重名' in message for _, message in errors))
        self.assertEqual({path: path.read_bytes() for path in original}, original)
        self.assertEqual(discover.call_count, 1)
