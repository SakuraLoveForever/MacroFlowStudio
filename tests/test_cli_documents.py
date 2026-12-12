import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow.cli_documents import add_document_commands
from macroflow.core import external_plugins, storage


class CliDocumentTests(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        self.runner = Mock(return_value=0)
        add_document_commands(self.parser.add_subparsers(required=True), self.runner, lambda _: None)

    def execute(self, *argv):
        args = self.parser.parse_args(argv)
        with redirect_stdout(io.StringIO()) as output:
            result = args.handler(args)
        return result, json.loads(output.getvalue()) if output.getvalue() else None

    def test_plugin_import_is_not_a_cli_command(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            self.parser.parse_args(('plugin', 'import', 'example.py'))
        self.assertEqual(error.exception.code, 2)

    def test_list_and_run_plugin_by_file_name(self):
        with TemporaryDirectory() as directory:
            plugins = Path(directory) / 'plugins'
            plugins.mkdir()
            source = plugins / 'test.py'
            source.write_text('PLUGIN = {"name": "Example"}\ndef main(ctx): pass\n', encoding='utf-8')
            with patch.multiple(external_plugins, PLUGINS_DIR=plugins,
                                BUILTIN_PLUGINS_DIR=Path(directory) / 'builtin-plugins'):
                self.assertEqual(self.execute('plugin', 'list'), (0, [{
                    'name': 'Example', 'kind': 'script', 'description': '',
                    'path': str(source), 'entry': str(source),
                }]))
                self.assertEqual(self.execute('plugin', 'run', 'test.py'), (0, None))
                self.assertEqual(self.runner.call_args.args[0].path, str(source))

    def test_plugin_list_seeds_only_the_configured_builtin_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            builtin = root / 'builtin-plugins/example'
            builtin.mkdir(parents=True)
            (builtin / 'plugin.json').write_text(json.dumps({
                'name': 'Bundled Example', 'type': 'script', 'version': '1',
            }), encoding='utf-8')
            code = 'raise RuntimeError("source ran")\ndef main(ctx): pass\n'
            (builtin / 'main.py').write_text(code, encoding='utf-8')
            plugins = root / 'plugins'
            entry = plugins / 'example/main.py'
            with patch.multiple(external_plugins, PLUGINS_DIR=plugins,
                                BUILTIN_PLUGINS_DIR=builtin.parent):
                first = self.execute('plugin', 'list')
                self.assertEqual(first, (0, [{
                    'name': 'Bundled Example', 'kind': 'script', 'description': '',
                    'path': str(entry.parent), 'entry': str(entry),
                }]))
                self.assertEqual(self.execute('plugin', 'list'), first)
                self.assertEqual(entry.read_text(encoding='utf-8'), code)
                self.assertEqual(self.execute('plugin', 'run', 'example'), (0, None))
                self.assertEqual(self.runner.call_args.args[0].path, str(entry))

    def test_bundle_export_uses_script_and_preserves_source_location(self):
        with (patch.object(storage, 'load_script') as load,
              patch('macroflow.core.bundles.export_bundle', return_value=Path('out.zip')) as export):
            result, value = self.execute('bundle', 'export', 'script', 'source.json', 'out.zip')
        self.assertEqual((result, value), (0, {'kind': 'script', 'path': 'out.zip'}))
        self.assertEqual(export.call_args.kwargs['script_path'], load.call_args.args[0])
        self.assertIs(export.call_args.kwargs['script'], load.return_value)

    def test_library_lists_local_and_imported_documents_with_saved_categories(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'scripts/custom/local.py'
            workflow = root / 'imports/bundle/workflows/flow.json'
            asset = root / 'imports/bundle/python/helpers.py'
            for path in (script, workflow, asset):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            script.write_text('def main(ctx): pass\n', encoding='utf-8')
            settings = root / 'app_settings.json'
            settings.write_text('{"level_scripts_dir":"scripts/custom"}', encoding='utf-8')
            with patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=settings, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                result, documents = self.execute('library', 'list')
                self.assertEqual(result, 0)
                self.assertEqual([(item['path'], item['kind'], item['category']) for item in documents],
                                 [(str(script), 'script', 'level'), (str(workflow), 'workflow', '')])
                self.assertEqual(self.execute('library', 'list', '--kind', 'workflow'), (0, [documents[1]]))

    def test_library_lists_configured_script_roots_without_duplicate_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / 'workspace'
            absolute = root.parent / 'absolute-scripts'
            relative = root / 'relative-scripts'
            missing = root / 'missing-scripts'
            local = root / 'scripts/local.py'
            external_json = absolute / 'nested/level.json'
            external_python = absolute / 'nested/run.py'
            parent_python = absolute / 'parent.py'
            relative_python = relative / 'navigate.py'
            bundled = root / 'imports/bundle/scripts/task.json'
            bundle_source = bundled.with_suffix('.py')
            for path in (local, external_json, external_python, parent_python, relative_python, bundled, bundle_source):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                if path.suffix == '.py':
                    path.write_text('def main(ctx): pass\n', encoding='utf-8')
            settings = root / 'app_settings.json'
            settings.write_text(json.dumps({
                'level_pack_scripts_dir': str(absolute),
                'switch_scripts_dir': str(absolute / 'nested'),
                'direction_scripts_dir': 'relative-scripts',
                'level_scripts_dir': 'missing-scripts',
            }), encoding='utf-8')
            with patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=settings, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                result, documents = self.execute('library', 'list', '--kind', 'script')
            self.assertEqual(result, 0)
            self.assertEqual([(item['path'], item['category'], item['detail']) for item in documents], [
                (str(local), '', 'scripts'),
                # The nested configured folder wins; its parent keeps its own category.
                (str(external_json), 'switch', str(absolute / 'nested')),
                (str(external_python), 'switch', str(absolute / 'nested')),
                (str(parent_python), 'level_pack', str(absolute)),
                (str(relative_python), 'direction', 'relative-scripts'),
                (str(bundled), '', str(Path('imports/bundle/scripts'))),
            ])
            self.assertFalse(missing.exists())

    def test_library_keeps_workflows_and_imports_reserved_when_script_root_overlaps(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'custom/run.py'
            workflow = root / 'workflows/local.json'
            imported_script = root / 'imports/bundle/scripts/task.json'
            imported_workflow = root / 'imports/bundle/workflows/flow.json'
            hidden = (
                imported_script.with_suffix('.py'),
                root / 'imports/bundle/python/0001/entry.py',
                root / 'imports/bundle/python/0001/settings.json',
            )
            for path in (script, workflow, imported_script, imported_workflow, *hidden):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                if path.suffix == '.py':
                    path.write_text('def main(ctx): pass\n', encoding='utf-8')
            settings = root / 'app_settings.json'
            with patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=settings, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                for overrides in ({'level_scripts_dir': '.'},
                                  {'level_scripts_dir': 'imports/bundle/python',
                                   'direction_scripts_dir': 'workflows'}):
                    with self.subTest(overrides=overrides):
                        settings.write_text(json.dumps(overrides), encoding='utf-8')
                        result, documents = self.execute('library', 'list')
                        self.assertEqual(result, 0)
                        visible = [(str(imported_script), 'script'), (str(workflow), 'workflow'),
                                   (str(imported_workflow), 'workflow')]
                        if overrides['level_scripts_dir'] == '.':
                            visible.insert(0, (str(script), 'script'))
                        observed = [(item['path'], item['kind']) for item in documents
                                    if Path(item['path']) != settings]
                        self.assertEqual(observed, visible)

    def test_library_excludes_direct_run_python_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / 'scripts'
            direct = scripts / 'python'
            direct.mkdir(parents=True)
            (direct / 'standalone.py').write_text('def main(): pass\n', encoding='utf-8')
            (direct / 'route.json').write_text('{"points": []}', encoding='utf-8')
            user_script = scripts / 'local.py'
            user_script.write_text('def main(ctx): pass\n', encoding='utf-8')
            settings = root / 'app_settings.json'
            settings.write_text('{"level_scripts_dir": "scripts/python"}', encoding='utf-8')

            with patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=settings, SCRIPTS_DIR=scripts,
                                WORKFLOWS_DIR=root / 'workflows'):
                result, documents = self.execute('library', 'list', '--kind', 'script')
            self.assertEqual(result, 0)
            self.assertEqual([item['path'] for item in documents], [str(user_script)])

    def test_library_skips_unresolvable_custom_subdirectory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'custom/run.py'
            broken = root / 'custom/unavailable'
            script.parent.mkdir()
            script.write_text('def main(ctx): pass\n', encoding='utf-8')
            broken.mkdir()
            (broken / 'hidden.py').touch()
            settings = root / 'app_settings.json'
            settings.write_text('{"level_scripts_dir":"custom"}', encoding='utf-8')
            resolve = Path.resolve

            def resolve_path(path, *args, **kwargs):
                if path == broken:
                    raise PermissionError(path)
                return resolve(path, *args, **kwargs)

            with (patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=settings, SCRIPTS_DIR=root / 'scripts',
                                 WORKFLOWS_DIR=root / 'workflows'), patch.object(Path, 'resolve', resolve_path)):
                result, documents = self.execute('library', 'list')
            self.assertEqual(result, 0)
            self.assertEqual([item['path'] for item in documents], [str(script)])

    def test_library_lists_only_python_entries_without_executing_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / 'scripts'
            scripts.mkdir()
            files = {
                'entry.PY': 'import missing_module\nraise RuntimeError("source ran")\ndef main(ctx): pass\n',
                'helper.py': 'def step(ctx): pass\n',
                'nested.py': 'class Helper:\n    def main(ctx): pass\n',
                'async.py': 'async def main(ctx): pass\n',
                'broken.py': 'def main(ctx)\n',
                'unreadable.py': 'def main(ctx): pass\n',
            }
            for name, source in files.items():
                (scripts / name).write_text(source, encoding='utf-8')
            read_bytes = Path.read_bytes

            def read_script(path):
                if path.name == 'unreadable.py':
                    raise PermissionError(path)
                return read_bytes(path)

            with (patch.multiple(storage, BASE_DIR=root, SETTINGS_PATH=root / 'app_settings.json',
                                 SCRIPTS_DIR=scripts, WORKFLOWS_DIR=root / 'workflows'),
                  patch.object(Path, 'read_bytes', read_script)):
                result, documents = self.execute('library', 'list', '--kind', 'script')

            self.assertEqual(result, 0)
            self.assertEqual([Path(item['path']).name for item in documents], ['entry.PY'])

    def test_library_previews_workflow_module_with_registered_name(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            workflow = root / 'flow.json'
            workflow.write_text(json.dumps({'steps': [
                {'kind': 'module', 'action': {'module_key': 'module:pick'}},
                {'kind': 'script', 'script': 'nested/start.json'},
            ]}), encoding='utf-8')
            with (patch.object(storage, 'BASE_DIR', root),
                  patch.object(storage, 'load_module_objects', return_value={'module:pick': {'name': 'Pick'}})):
                self.assertEqual(self.execute('library', 'preview', 'workflow', 'flow.json'), (0, [
                    {'row': 1, 'type': '模块 · Pick', 'content': '', 'delay': ''},
                    {'row': 2, 'type': '脚本 · start', 'content': '', 'delay': ''},
                ]))

    def test_library_preview_never_executes_python_source(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'script.py'
            path.write_text('raise RuntimeError("source ran")\ndef main(ctx): pass\n', encoding='utf-8')
            result, rows = self.execute('library', 'preview', 'script', str(path))
            self.assertEqual(result, 0)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['type'], '脚本逻辑')
            self.assertEqual(Path(rows[0]['content']), path.resolve())
            with self.assertRaisesRegex(ValueError, 'workflow compile'):
                self.execute('library', 'preview', 'workflow', str(path))

    def test_library_preview_reports_invalid_python_syntax(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.py'
            path.write_text('def main(ctx)\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '第 1 行'):
                self.execute('library', 'preview', 'script', str(path))

    def test_library_preview_rejects_invalid_document_shape(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.json'
            path.write_text('[]', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '文档格式无效'):
                self.execute('library', 'preview', 'script', str(path))
