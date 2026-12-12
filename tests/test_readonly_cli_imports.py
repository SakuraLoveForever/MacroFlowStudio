"""Cold read-only CLI branches and their genuine workflow-label first use."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tests.test_cli_local_imports import HEAVY_FAMILIES, ROOT, install_probe_guards


def readonly_probe(case, folder):
    """Use real owners and parser; redirect only stores to parent-owned fixtures."""
    folder = Path(folder).resolve()
    reads, errors = [], []

    def reject(*_args, **_kwargs):
        raise AssertionError('read-only CLI probe forbids runtime work or private stores')

    def audit(event, args):
        if event == 'exec' and Path(args[0].co_filename).resolve().is_relative_to(folder):
            reject()
        if event != 'open' or isinstance(args[0], int):
            return
        path = Path(os.fsdecode(args[0])).resolve()
        if path.name.casefold() in {'app_settings.json', 'runner_settings.json', 'plugin_settings.json',
                                    'module_settings.json', 'template_regions.json'}:
            reject()
        if path.suffix.casefold() not in {'.py', '.pyc', '.pyd'} and any(
                key in str(path).casefold() for key in ('account', 'handytools', 'login_cache')):
            reject()
        if path.is_relative_to(folder):
            reads.append(path.name)

    def patch_owner(module):
        name = module.__name__
        for key, value in list(vars(module).items()):
            if (isinstance(value, type) and value.__module__ == name
                    and (key.endswith(('Service', 'Player', 'Plugin')) or key in ('AdventureLoginCache', 'SSJJAccountVault'))):
                value.__init__ = reject
        if name == 'macroflow.core.storage':
            assert module.BASE_DIR.resolve() == ROOT.resolve()
            module.TEMPLATE_REGIONS_PATH = folder / 'modules.json'
            module.MODULE_SETTINGS_PATH = folder / 'module-options.json'
        elif name == 'macroflow.services.plugin_settings':
            assert 'lobby_popup_cleanup' in module.PLUGIN_KEYS
            module.PLUGIN_SETTINGS_PATH = folder / 'plugin.json'
        elif name == 'macroflow.services.workflow':
            module._ForegroundMinimizer.__init__ = reject
        elif name == 'macroflow.services.execution_preview':
            original = module.execution_preview

            def preview(*args, **kwargs):
                try:
                    return original(*args, **kwargs)
                except Exception as exc:
                    errors.append((type(exc).__name__, str(exc)))
                    raise

            module.execution_preview = preview
        elif name == 'mss':
            module.mss = reject
        elif name == 'mss.base':
            module.MSSBase.grab = reject
        elif name == 'cv2':
            for key in ('imshow', 'namedWindow', 'startWindowThread'):
                setattr(module, key, reject)

    hooks = {f'macroflow.{path.relative_to(ROOT / "src/macroflow").with_suffix("").as_posix().replace("/", ".")}': patch_owner
             for area in ('services', 'execution') for path in (ROOT / 'src/macroflow' / area).rglob('*.py')
             if path.name != '__init__.py'}
    hooks.update({name: patch_owner for name in ('macroflow.core.storage', 'mss', 'mss.base', 'cv2')})
    install_probe_guards(hooks)
    sys.addaudithook(audit)
    from macroflow import cli

    original_parse = argparse.ArgumentParser.parse_args
    registry = []

    def parse(parser, *args, **kwargs):
        if parser.prog == 'run.bat':
            registry.append(sorted(next(action.choices for action in parser._actions
                                        if isinstance(action, argparse._SubParsersAction))))
        return original_parse(parser, *args, **kwargs)

    argparse.ArgumentParser.parse_args = parse

    def execute(*argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_cold():
        families = (*HEAVY_FAMILIES, 'macroflow.services.workflow')
        loaded = sorted(name for name in sys.modules if any(
            name == family or name.startswith(family + '.') for family in families))
        assert loaded == [], 'Unused workflow/player/vision imports: ' + repr(loaded)

    def preview(kind, name):
        return execute('library', 'preview', kind, str(folder / name))

    def assert_json(result, expected):
        assert result == (0, json.dumps(expected, ensure_ascii=False) + '\n', ''), result

    if case.startswith('plugin') or case == 'first-all':
        result = execute('config', 'plugin', 'lobby_popup_cleanup')
        if case in ('plugin-invalid-shape', 'plugin-invalid-option'):
            message = ('插件配置文件必须是对象。' if case == 'plugin-invalid-shape'
                       else '插件阻塞直到执行成功选项必须是布尔值。')
            assert result == (2, '', message + '\n'), result
            from macroflow.services import plugin_settings
            try:
                plugin_settings.get_plugin_settings('lobby_popup_cleanup')
            except ValueError as exc:
                assert str(exc) == message
            else:
                raise AssertionError('invalid plugin store was accepted')
        else:
            from macroflow.services.plugin_settings import validate_plugin_settings
            wait_input = ({'wait_timeout_seconds': 9, 'block_until_success': True}
                          if case == 'plugin-config' else {})
            wait_options = validate_plugin_settings('lobby_popup_cleanup', wait_input)
            assert_json(result, {'wait_timeout_seconds': wait_options['wait_timeout_seconds'],
                                 'block_until_success': wait_options['block_until_success'],
                                 'entry_wait_enabled': case == 'plugin-config',
                                 'entry_wait_seconds': 5 if case == 'plugin-config' else 3})
        assert_cold()
        if case == 'first-all':
            assert 'macroflow.services.workflow' not in sys.modules
            code, output, error = execute('config', 'plugin')
            assert code == 0 and error == ''
            from macroflow.services import plugin_settings, workflow
            expected = [{'key': key, 'label': workflow.PLUGIN_LABELS.get(key, key),
                         'fields': list(plugin_settings.get_plugin_settings(key))}
                        for key in plugin_settings.PLUGIN_KEYS]
            assert output == json.dumps(expected, ensure_ascii=False) + '\n'
            assert len(expected) == 8
            assert execute('config', 'plugin') == (code, output, error)
    else:
        filename = {'preview-empty': 'empty.json', 'preview-python': 'source.py',
                    'preview-syntax': 'syntax.py', 'preview-shape': 'shape.json',
                    'workflow-python': 'source.py'}.get(case, 'delay.json')
        result = preview('workflow' if case == 'workflow-python' else 'script', filename)
        if case in ('preview-syntax', 'preview-shape'):
            message = ("脚本语法错误：第 1 行 expected ':'" if case == 'preview-syntax' else
                       f"文档格式无效：{folder / filename}。'list' object has no attribute 'get'")
            assert result == (2, '', message + '\n'), result
            assert errors == [('SyntaxError', "expected ':' (syntax.py, line 1)")
                              if case == 'preview-syntax' else
                              ('AttributeError', "'list' object has no attribute 'get'")], errors
        elif case == 'workflow-python':
            assert result == (2, '', '请先用 workflow compile 将 工作流导出为 JSON，再预览。\n'), result
            assert 'macroflow.services.execution_preview' in sys.modules
            assert errors == []
        elif case == 'preview-python':
            assert_json(result, [{'row': 1, 'type': '脚本逻辑', 'content': str(folder / filename), 'delay': '0 ms'}])
        else:
            assert_json(result, [] if case == 'preview-empty' else [
                {'row': 1, 'type': '延时', 'content': '等待 1 ms', 'delay': '0 ms'}])
        assert_cold()
        if case == 'first-workflow':
            assert_json(preview('workflow', 'workflow.json'), [
                {'row': 1, 'type': '模块 · Fixture Pick', 'content': '', 'delay': ''},
                {'row': 2, 'type': '脚本 · start', 'content': '', 'delay': ''},
                {'row': 3, 'type': '插件 · 后台弹窗清理', 'content': '', 'delay': ''}])
            from macroflow.services.execution_preview import execution_preview
            # Actual workflow-label first use stays before workflow-source validation.
            try:
                execution_preview('workflow', folder / 'syntax.py', {})
            except ValueError as exc:
                assert '语法' in str(exc), str(exc)
            else:
                raise AssertionError('invalid workflow source was accepted')
    if case.startswith('first-'):
        assert 'macroflow.services.workflow' in sys.modules
        assert all(any(name == family or name.startswith(family + '.') for name in sys.modules)
                   for family in HEAVY_FAMILIES)
    assert registry and all(value == registry[0] for value in registry)
    assert set(registry[0]) == {'action', 'bundle', 'config', 'diagnose', 'game-page', 'interval', 'library',
                                'logs', 'module', 'mojin', 'plugin', 'record', 'script', 'window', 'workflow'}
    catalogue = sys.modules.get('macroflow.services.actions')
    if catalogue is not None:
        assert len(catalogue.ACTION_SPECS) == 47
        assert 'ssjj_account_login' in catalogue.ACTION_SPECS
    if case not in ('first-all', 'first-workflow'):
        assert 'modules.json' not in reads, reads
    print(json.dumps({'case': case, 'registry': registry[0], 'errors': errors,
                      'catalogue_count': len(catalogue.ACTION_SPECS) if catalogue is not None else None}))


class ReadonlyCliImportTests(unittest.TestCase):
    def run_probe(self, case):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            plugin = [] if case == 'plugin-invalid-shape' else {}
            if case == 'plugin-config':
                plugin['lobby_popup_cleanup'] = {'wait_timeout_seconds': 9, 'block_until_success': True,
                                                 'entry_wait_enabled': True, 'entry_wait_seconds': 5}
            elif case == 'plugin-invalid-option':
                plugin['lobby_popup_cleanup'] = {'block_until_success': 'yes'}
            documents = {'plugin.json': plugin, 'module-options.json': {},
                         'modules.json': {'module:pick': {'name': 'Fixture Pick', 'category': 'special',
                                                         'pure_action': True, 'recognition_enabled': False,
                                                         'on_success_actions': [{'type': 'delay', 'ms': 1}]}},
                         'delay.json': {'actions': [{'type': 'delay', 'ms': 1, 'delay_ms': 0}]},
                         'empty.json': {'actions': []}, 'shape.json': [],
                         'workflow.json': {'steps': [
                             {'kind': 'module', 'action': {'module_key': 'module:pick'}},
                             {'kind': 'script', 'script': 'nested/start.json'},
                             {'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'}]}}
            for name, value in documents.items():
                (folder / name).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            (folder / 'source.py').write_text('raise RuntimeError("readonly source executed")\ndef main(ctx): pass\n', encoding='utf-8')
            (folder / 'syntax.py').write_text('def main(ctx)\n', encoding='utf-8')
            before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir()}
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8',
                   'MACROFLOW_DISABLE_FEISHU': '1',
                   'PYTHONPATH': os.pathsep.join(str(ROOT / path) for path in ('.tmp/dev-deps', '.deps', 'src', '.'))}
            child = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--readonly-probe', case, str(folder)],
                                   cwd=ROOT, env=env, capture_output=True, encoding='utf-8', timeout=30)
            self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
            self.assertEqual(before, {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir()})
            return json.loads(child.stdout)

    def test_explicit_plugin_empty_and_populated_stores_stay_cold(self):
        for case in ('plugin-empty', 'plugin-config'):
            with self.subTest(case=case):
                self.run_probe(case)

    def test_plugin_validation_preserves_value_errors_without_workflow(self):
        for case in ('plugin-invalid-shape', 'plugin-invalid-option'):
            with self.subTest(case=case):
                self.run_probe(case)

    def test_empty_and_delay_json_previews_stay_cold(self):
        for case in ('preview-empty', 'preview-delay'):
            with self.subTest(case=case):
                self.run_probe(case)

    def test_python_source_preview_validates_without_execution(self):
        self.run_probe('preview-python')

    def test_syntax_and_shape_error_types_and_output_stay_cold(self):
        for case in ('preview-syntax', 'preview-shape'):
            with self.subTest(case=case):
                self.run_probe(case)

    def test_workflow_python_cli_rejection_precedes_workflow_label_import(self):
        self.run_probe('workflow-python')

    def test_workflow_preview_loads_real_labels_on_first_use(self):
        self.run_probe('first-workflow')

    def test_all_plugin_list_loads_real_labels_on_first_use(self):
        self.run_probe('first-all')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--readonly-probe']:
        readonly_probe(*sys.argv[2:])
    else:
        unittest.main()
