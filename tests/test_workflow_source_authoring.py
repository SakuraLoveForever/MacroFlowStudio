import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow import workflow_code
from macroflow.core import storage
from macroflow.core.models import Workflow


class WorkflowSourceAuthoringTests(unittest.TestCase):
    def setUp(self):
        fixtures = Path('.tmp/workflow-source-authoring')
        fixtures.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=fixtures))).resolve()
        self.path = self.root / 'workflows' / '流程.py'
        self.path.parent.mkdir()
        self.prepare = self.root / 'scripts' / 'prepare.py'
        self.prepare.parent.mkdir()
        self.prepare.write_text('def main(ctx):\n    pass\n', encoding='utf-8')
        self.registry = self.root / 'modules.json'
        self.modules = {
            'action-guard': {'module_kind': 'action', 'name': '点击游戏画面',
                             'category': 'workflow_global', 'recognition_key': 'vision'},
            'vision': {'module_kind': 'recognition', 'template': 'images/default.png'},
            'action-prepare': {'module_kind': 'action', 'name': '准备对局', 'recognition_key': 'vision'},
        }
        self.registry.write_text(json.dumps(self.modules), encoding='utf-8')
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))
        self.enterContext(patch.object(storage, 'SCRIPTS_DIR', self.prepare.parent))
        self.enterContext(patch.object(storage, 'WORKFLOWS_DIR', self.path.parent))
        self.enterContext(patch.object(storage, 'SETTINGS_PATH', self.root / 'app_settings.json'))
        self.enterContext(patch.object(storage, 'TEMPLATE_REGIONS_PATH', self.registry))
        # The real entry point changes cwd for sibling imports in its disposable process.
        self.enterContext(patch.object(workflow_code, 'prepare_python_source'))

    def guard(self, **changes):
        return {'kind': 'global_module', 'step_id': 'stable-guard', 'script': '',
                'repeats': 1, 'original_repeats': 1, 'before_ms': 0, 'unlimited': True,
                'config': {'type': 'global_detect', 'module_key': 'action-guard',
                           'module_name': '归档名', 'template': 'images/custom.png',
                           'region': [3, 4, 50, 60], 'action_id': 'stable-action', **changes}}

    def render(self, workflow):
        self.assertTrue(hasattr(workflow_code, 'render_workflow_source'), '缺少 Python 工作流导出')
        source, metadata = workflow_code.render_workflow_source(workflow, self.path)
        self.path.write_bytes(source)
        if metadata:
            workflow_code.workflow_metadata_path(self.path).write_bytes(metadata)
        return source.decode()

    def test_named_modules_require_unique_action_names(self):
        module = workflow_code.module('准备对局')
        self.assertEqual(module['action']['module_key'], 'action-prepare')
        for selector in ('不存在的模块', 'action-prepare'):
            with self.assertRaisesRegex(ValueError, '找不到动作模块'):
                workflow_code.module(selector)
        self.modules['another-guard'] = self.modules['action-guard']
        self.registry.write_text(json.dumps(self.modules), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '重名'):
            workflow_code.global_module('点击游戏画面')
        self.modules['another-guard'] = {**self.modules['action-guard'], 'category': 'script_global'}
        self.registry.write_text(json.dumps(self.modules), encoding='utf-8')
        self.assertEqual(workflow_code.global_module('点击游戏画面（工作流全局）')['config']['module_key'],
                         'action-guard')
        source = self.render(Workflow.from_dict({'steps': [self.guard()]}))
        self.assertIn("global_module('点击游戏画面（工作流全局）')", source)
        self.assertEqual(workflow_code._build(self.path).steps[0]['config']['module_name'], '归档名')

    def test_migration_preserves_options_bindings_and_runtime_ids_across_source_edits(self):
        workflow = Workflow.from_dict({'name': '流程', 'foreground_minimize_interval_ms': 8000,
                                      'steps': [self.guard(),
                                                {'kind': 'script', 'script': 'scripts/prepare.py',
                                                 'step_id': 'stable-script', 'repeats': 2,
                                                 'original_repeats': 3, 'before_ms': 0},
                                                {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup',
                                                 'step_id': 'stable-plugin', 'repeats': 1}]})
        source = self.render(workflow)
        self.assertIn("global_module('点击游戏画面'),", source)
        self.assertIn("script('prepare', repeats=2),", source)
        self.assertIn("plugin('lobby_popup_cleanup'),", source)
        for internal in ('stable-', 'original_repeats', 'custom.png', 'before_ms', 'repeat_interval_ms'):
            self.assertNotIn(internal, source)
        expected = workflow.to_dict()
        expected['steps'][0]['config']['template'] = str(self.root / 'images' / 'custom.png')
        expected['steps'][1]['script'] = str(self.prepare)
        self.assertEqual(workflow_code._build(self.path).to_dict(), expected)

        lines = source.splitlines(keepends=True)
        guard = next(i for i, line in enumerate(lines) if "global_module('点击游戏画面')" in line)
        script = next(i for i, line in enumerate(lines) if "script('prepare'" in line)
        lines[guard], lines[script] = lines[script].replace('repeats=2', 'repeats=4'), lines[guard]
        self.path.write_text(''.join(lines), encoding='utf-8')
        edited = workflow_code._build(self.path).steps
        self.assertEqual([row['step_id'] for row in edited], ['stable-script', 'stable-guard', 'stable-plugin'])
        self.assertEqual(edited[0]['repeats'], 4)
        self.assertEqual(edited[0]['original_repeats'], 4)
        self.assertEqual(edited[1]['config'], expected['steps'][0]['config'])

    def test_duplicate_rows_keep_distinct_saved_bindings_and_refuse_uncertain_edits(self):
        first = self.guard(region=[1, 2, 30, 40])
        first['before_ms'] = 250
        second = self.guard(region=[5, 6, 70, 80])
        second['step_id'] = 'another-guard'
        source = self.render(Workflow.from_dict({'steps': [first, second]}))
        rows = [line for line in source.splitlines() if "global_module('点击游戏画面'" in line]
        reordered = source.replace('\n'.join(rows), '\n'.join(reversed(rows)))
        self.path.write_text(reordered, encoding='utf-8')
        self.assertEqual([row['config']['region'] for row in workflow_code._build(self.path).steps],
                         [[5, 6, 70, 80], [1, 2, 30, 40]])
        self.path.write_text(reordered.replace('before_ms=250', 'before_ms=500'), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '无法匹配'):
            workflow_code._build(self.path)

    def test_inline_action_and_process_guard_preserve_sparse_rows(self):
        workflow = Workflow.from_dict({'name': '旧流程', 'version': 2, 'steps': [
            {'kind': 'global_module', 'config': {'plugin': 'process_absence_restart',
             'process_name': 'fixture.exe', 'duration_ms': 120000}, 'step_id': 'stable-guard'},
            {'kind': 'script', 'action': {'type': 'delay', 'ms': 125}, 'step_id': 'stable-wait'},
        ]})
        source = self.render(workflow)
        self.assertIn("watch_process('fixture.exe', duration_ms=120000, unlimited=False)", source)
        self.assertIn("action('delay', ms=125)", source)
        self.assertEqual(workflow_code._build(self.path).to_dict(), workflow.to_dict())
