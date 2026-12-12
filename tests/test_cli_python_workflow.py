import io
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import py_compile
import sys
import tempfile
import unittest
from unittest.mock import patch

from macroflow import cli


class PythonWorkflowCliTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/python-workflow-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=root))).resolve()
        self.workflow = self.root / '调试流程.py'
        self.output = self.root / '工作流.json'
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))
        self.settings = self.enterContext(patch('macroflow.core.storage.load_app_settings', return_value={}))
        self.enterContext(patch('macroflow.core.storage.BASE_DIR', self.root))
        self.enterContext(patch.dict(sys.modules, {'macroflow.ui.qt.cli_execution_mini': None}))
        self.f12 = self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False))

    def write(self, path, source):
        path.write_text(source, encoding='utf-8')

    def author(self):
        self.write(self.root / 'local_helper.py', 'DELAY = 1\n')
        self.write(self.root / 'prepare.py', 'def main(ctx):\n    ctx.log("准备完成")\n')
        self.write(self.workflow,
                   'from local_helper import DELAY\n'
                   'from macroflow.workflow_code import action, script\n'
                   'def build_workflow():\n'
                   '    print("正在生成工作流")\n'
                   '    return {"name": "本地调试", "steps": [script("prepare.py"), action("delay", ms=DELAY)]}\n')

    def test_run_python_workflow_loads_siblings_without_modifying_source(self):
        self.author()
        original = self.workflow.read_bytes()
        self.assertEqual(cli.main(['workflow', 'run', str(self.workflow), '--headless', '--no-globals', '--trace']), 0)
        self.assertEqual(self.workflow.read_bytes(), original)
        self.assertNotIn('local_helper', sys.modules)
        self.assertIn('本地调试', self.stdout.getvalue())
        self.assertIn('准备完成', self.stdout.getvalue())
        self.assertIn('[动作]', self.stdout.getvalue())
        self.assertIn('delay', self.stdout.getvalue())
        self.assertNotIn('正在生成工作流', self.stdout.getvalue())

    def test_compile_writes_normal_json_and_preserves_relative_references(self):
        self.author()
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]), 0)
        original = self.output.read_bytes()
        data = json.loads(original)
        self.assertEqual(data['steps'][0]['script'], str(self.root / 'prepare.py'))
        self.assertEqual(data['steps'][1]['action']['ms'], 1)
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]), 2)
        self.assertEqual(self.output.read_bytes(), original)

    def test_compile_reloads_local_modules_after_same_size_and_timestamp_edits(self):
        package = self.root / 'sibling_package'
        package.mkdir()
        self.write(package / '__init__.py', '')
        for name, helper in (('sibling', self.root / 'sibling.py'),
                             ('sibling_package.helper', package / 'helper.py')):
            with self.subTest(module=name):
                self.write(self.workflow,
                           f'from {name} import DELAY\n'
                           'from macroflow.workflow_code import action\n'
                           'def build_workflow():\n'
                           '    return {"steps": [action("delay", ms=DELAY)]}\n')
                self.write(helper, 'DELAY = 10\n')
                timestamp = helper.stat()
                py_compile.compile(str(helper), doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
                for delay in (10, 20):
                    self.write(helper, f'DELAY = {delay}\n')
                    os.utime(helper, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
                    output = self.root / f'{name}-{delay}.json'
                    self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(output)]), 0)
                    definition = json.loads(output.read_text(encoding='utf-8'))
                    self.assertEqual(definition['steps'][0]['action']['ms'], delay)

    def test_compile_accepts_workflow_instance_and_anchors_inline_python_action(self):
        self.write(self.root / 'helper.py', 'def main(ctx): pass\n')
        self.write(self.workflow,
                   'from pathlib import Path\n'
                   'from macroflow.core.models import Workflow\n'
                   'def build_workflow():\n'
                   '    return Workflow(steps=[{"action": {"type": "python_script", "path": Path("helper.py")}}])\n')
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]), 0)
        data = json.loads(self.output.read_bytes())
        self.assertEqual(data['steps'][0]['action']['path'], str(self.root / 'helper.py'))

    def test_compile_keeps_module_and_plugin_ids(self):
        self.write(self.workflow,
                   'from macroflow.workflow_code import plugin\n'
                   'def build_workflow():\n'
                   '    return {"steps": [{"kind": "module", "script": "module:example"},\n'
                   '                      plugin("lobby_popup_cleanup")]}\n')
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]), 0)
        data = json.loads(self.output.read_bytes())
        self.assertEqual(data['steps'][0]['script'], 'module:example')
        self.assertEqual(data['steps'][1]['plugin'], 'lobby_popup_cleanup')

    def test_workflow_helpers_compile_standard_steps_with_stable_ids(self):
        self.write(self.root / 'prepare.py', 'def main(ctx): pass\n')
        self.write(self.root / 'modules.json', json.dumps({
            'module:inventory': {'module_kind': 'action', 'name': '库存模块', 'recognition_key': 'recognition'},
            'recognition': {'module_kind': 'recognition', 'template': 'images/inventory.png'},
        }))
        self.write(self.workflow,
                   'from pathlib import Path\n'
                   'from macroflow.core import storage\n'
                   'from macroflow.workflow_code import action, module, plugin, script, workflow\n'
                   'storage.TEMPLATE_REGIONS_PATH = Path("modules.json")\n'
                   'storage.BASE_DIR = Path("project").resolve()\n'
                   'def build_workflow():\n'
                   '    return workflow(script("prepare.py", step_id="prepare"),\n'
                   '                    module("库存模块", repeats=2, step_id="inventory"),\n'
                   '                    action("delay", ms=50, step_id="delay"),\n'
                   '                    plugin("lobby_popup_cleanup", step_id="cleanup"),\n'
                   '                    foreground_minimize_interval_ms=8000)\n')
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]),
                         0, self.stderr.getvalue())
        data = json.loads(self.output.read_bytes())
        self.assertEqual(data['name'], self.workflow.stem)
        self.assertEqual(data['foreground_minimize_interval_ms'], 8000)
        self.assertEqual([step['step_id'] for step in data['steps']], ['prepare', 'inventory', 'delay', 'cleanup'])
        self.assertEqual(data['steps'][0]['script'], str(self.root / 'prepare.py'))
        self.assertEqual(data['steps'][1]['kind'], 'module')
        self.assertEqual(data['steps'][1]['repeats'], 2)
        module_action = data['steps'][1]['action']
        self.assertEqual(module_action['type'], 'image_match')
        self.assertEqual(module_action['module_key'], 'module:inventory')
        self.assertTrue(module_action['module_ref'])
        self.assertEqual(module_action['template'], str(self.root / 'project' / 'images' / 'inventory.png'))
        self.assertEqual(data['steps'][2]['action']['ms'], 50)
        self.assertNotIn('step_id', data['steps'][2]['action'])
        self.assertEqual(data['steps'][3]['plugin'], 'lobby_popup_cleanup')

    def test_global_module_helper_registers_the_saved_workflow_guard(self):
        from macroflow.core.models import Workflow
        from macroflow.services.guards import GuardService

        registry = self.root / 'modules.json'
        self.write(registry, json.dumps({
            'module:guard': {'module_kind': 'action', 'name': '全局监控',
                             'category': 'workflow_global', 'recognition_key': 'recognition'},
            'recognition': {'module_kind': 'recognition', 'recognize': 'process', 'process_name': 'fixture.exe'},
        }))
        self.write(self.workflow,
                   'from pathlib import Path\n'
                   'from macroflow.core import storage\n'
                   'from macroflow.workflow_code import action, global_module, workflow\n'
                   'storage.TEMPLATE_REGIONS_PATH = Path("modules.json")\n'
                   'def build_workflow():\n'
                   '    return workflow(global_module("全局监控", step_id="guard"), action("delay", ms=50),\n'
                   '                    name="带全局监控的工作流")\n')
        self.assertEqual(cli.main(['workflow', 'compile', str(self.workflow), str(self.output)]),
                         0, self.stderr.getvalue())
        data = json.loads(self.output.read_bytes())
        self.assertEqual(data['name'], '带全局监控的工作流')
        step = data['steps'][0]
        self.assertEqual(step['kind'], 'global_module')
        self.assertTrue(step['unlimited'])
        self.assertEqual(step['config']['type'], 'global_detect')
        guards = GuardService()
        with patch('macroflow.core.storage.TEMPLATE_REGIONS_PATH', registry):
            self.assertEqual(guards.register_workflow(Workflow.from_dict(data)), 1)
        self.assertEqual(guards.guards[0].metadata, {'step_id': 'guard', 'module_key': 'module:guard'})

    def test_saved_python_workflow_is_never_evaluated_implicitly(self):
        self.write(self.workflow, 'from pathlib import Path\nPath("marker").write_text("unexpected")\n')
        self.settings.return_value = {'workflow_path': str(self.workflow)}
        self.assertEqual(cli.main(['workflow', 'run', '--headless']), 2)
        self.assertFalse((self.root / 'marker').exists())

    def test_failing_builder_and_wrong_return_fail_without_playback(self):
        for source in ('def build_workflow(): return 42\n', 'def build_workflow(): raise ValueError("出错")\n',
                       'def build_workflow(): return {"steps": [{"action": {"type": "unknown"}}]}\n',
                       'def build_workflow(): return {"steps": [{"script": "missing.py"}]}\n'):
            with self.subTest(source=source), patch('macroflow.services.playback.PlaybackService') as service:
                self.write(self.workflow, source)
                self.assertEqual(cli.main(['workflow', 'run', str(self.workflow), '--headless']), 2)
                service.assert_not_called()

    def test_builder_counts_toward_timeout(self):
        self.write(self.workflow, 'def build_workflow():\n    while True: pass\n')
        with patch('macroflow.services.playback.PlaybackService') as service:
            self.assertEqual(cli.main(['workflow', 'run', str(self.workflow), '--headless', '--timeout', '.1']), 124)
            service.assert_not_called()

    def test_f12_stops_builder_before_playback(self):
        self.write(self.workflow, 'def build_workflow():\n    while True: pass\n')
        self.f12.side_effect = (False, True)
        with patch('macroflow.services.playback.PlaybackService') as service:
            self.assertEqual(cli.main(['workflow', 'run', str(self.workflow), '--headless']), 130)
            service.assert_not_called()

    def test_rows_select_inclusive_script_slice_with_trace_and_repeats(self):
        script = self.root / 'rows.json'
        self.write(script, json.dumps({'actions': [{'type': 'delay', 'ms': 1}] * 3}))
        result = cli.main(['script', 'run', str(script), '--rows', '2:3', '--repeats', '2', '--trace', '--no-globals'])
        self.assertEqual(result, 0)
        lines = self.stdout.getvalue()
        self.assertEqual(lines.count('[动作] 行 2/3'), 2)
        self.assertEqual(lines.count('[动作] 行 3/3'), 2)
        self.assertNotIn('[动作] 行 1/3', lines)

    def test_script_row_selection_refuses_invalid_and_python_ranges(self):
        script = self.root / 'rows.json'
        self.write(script, '{"actions":[{"type":"delay","ms":1}]}')
        self.write(self.workflow, 'def main(ctx): pass\n')
        for args in ([str(script), '--rows', '2'], [str(self.workflow), '--rows', '1'],
                     [str(script), '--rows', '1', '--restart-on-respawn']):
            with self.subTest(args=args), patch('macroflow.services.playback.PlaybackService') as service:
                self.assertEqual(cli.main(['script', 'run', *args]), 2)
                service.assert_not_called()

    def test_trace_omits_action_arguments(self):
        cli._print_playback_event({'kind': 'action_trace', 'index': 1, 'total': 3,
                                   'elapsed_ms': 3.2, 'waited_ms': 1.5,
                                   'action': {'type': 'text', 'text': 'private-content'}}, trace=True)
        self.assertIn('[动作] 行 2/3', self.stdout.getvalue())
        self.assertIn('text', self.stdout.getvalue())
        self.assertNotIn('private-content', self.stdout.getvalue())
