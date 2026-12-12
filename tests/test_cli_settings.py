import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from macroflow.cli_settings import add_settings_commands
from macroflow.core import storage
from macroflow.services import plugin_settings


class CliSettingsTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.repository = self.root / 'template_regions.json'
        self.app_settings = self.root / 'app_settings.json'
        self.plugin_settings = self.root / 'plugin_settings.json'
        self.entered = []
        self.acquire = True
        self.enterContext(patch.multiple(storage, BASE_DIR=self.root,
                                         TEMPLATE_REGIONS_PATH=self.repository, SETTINGS_PATH=self.app_settings))
        self.enterContext(patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH', self.plugin_settings))
        self.parser = argparse.ArgumentParser()
        add_settings_commands(self.parser.add_subparsers(required=True), self.execution_lock)

    @contextmanager
    def execution_lock(self, path):
        self.entered.append(path)
        yield self.acquire

    def write(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return path

    def call(self, *argv):
        args = self.parser.parse_args([str(value) for value in argv])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = args.handler(args)
        return status, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def test_module_roundtrip_preserves_other_entries_and_resolves_names(self):
        legacy = {'images/old.png': [1, 2, 3, 4]}
        self.write(self.repository.name, legacy)
        recognition = {'module_kind': 'recognition', 'name': '大厅', 'recognize': 'process',
                       'process_name': 'MicroClient.exe'}
        self.assertEqual(self.call('module', 'put', 'module_lobby', self.write('recognition.json', recognition))[0], 0)
        action = {'module_kind': 'action', 'name': '等大厅', 'recognition_key': 'module_lobby',
                  'on_success_actions': [{'type': 'delay', 'ms': 20}]}
        self.assertEqual(self.call('module', 'put', 'module:wait', self.write('action.json', action))[0], 0)
        by_name = self.call('module', 'show', '等大厅')[1]
        self.assertEqual(by_name, self.call('module', 'show', 'module:wait')[1])
        self.assertEqual(by_name['on_success_actions'], action['on_success_actions'])
        self.assertIn({'key': 'module:wait', 'name': '等大厅', 'kind': 'action', 'category': 'switch',
                       'enabled': True, 'recognition_key': 'module_lobby'}, self.call('module', 'list')[1])
        after = json.loads(self.repository.read_text(encoding='utf-8'))
        self.assertEqual(after['images/old.png'], legacy['images/old.png'])
        self.assertEqual(set(after), {*legacy, 'module_lobby', 'module:wait'})
        self.assertEqual(self.entered, [self.root, self.root])

    def test_rejects_ambiguous_names_invalid_definitions_and_unsafe_ids(self):
        definition = {'module_kind': 'recognition', 'name': '同名', 'recognize': 'process',
                      'process_name': 'client.exe'}
        self.write(self.repository.name, {'one': definition, 'two': definition})
        before = self.repository.read_bytes()
        with self.assertRaisesRegex(ValueError, '不唯一'):
            self.call('module', 'show', '同名')
        self.assertEqual(self.call('module', 'show', 'one')[1]['name'], '同名')
        with self.assertRaisesRegex(ValueError, '模块 ID'):
            self.call('module', 'put', '../module', self.write('definition.json', definition))
        with self.assertRaisesRegex(ValueError, '识别模块不存在'):
            self.call('module', 'put', 'action', self.write('definition.json', {
                'module_kind': 'action', 'name': '未绑定', 'recognition_key': 'missing',
            }))
        with self.assertRaisesRegex(ValueError, '未知动作'):
            self.call('module', 'put', 'action', self.write('definition.json', {
                'module_kind': 'action', 'name': '错误动作', 'category': 'special',
                'on_success_actions': [{'type': 'missing'}],
            }))
        self.assertEqual(self.repository.read_bytes(), before)

    def test_put_will_not_replace_a_corrupt_store_or_write_while_busy(self):
        definition = self.write('definition.json', {'module_kind': 'recognition', 'name': '大厅',
                                                    'recognize': 'process', 'process_name': 'client.exe'})
        self.repository.write_bytes(b'broken')
        with self.assertRaisesRegex(ValueError, '仓库'):
            self.call('module', 'put', 'lobby', definition)
        self.acquire = False
        self.assertEqual(self.call('module', 'put', 'lobby', definition)[0], 1)
        self.assertEqual(self.repository.read_bytes(), b'broken')

    def test_plugin_config_patch_uses_shared_validators_and_retains_unrelated_options(self):
        self.write(self.plugin_settings.name, {'game_server': {'server_id': 1},
                                               'lobby_popup_cleanup': {'entry_wait_enabled': True}})
        path = self.write('config.json', {'block_until_success': True})
        before = self.call('config', 'plugin', 'lobby_popup_cleanup')[1]
        self.assertEqual(self.call('config', 'plugin', 'lobby_popup_cleanup', path)[1],
                         {**before, 'block_until_success': True})
        self.assertEqual(self.call('config', 'plugin', 'game_server')[1], {'server_id': 1})
        raw = self.plugin_settings.read_bytes()
        for invalid in ({'wait_timeout_seconds': 0}, {'unknown_option': False}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.call('config', 'plugin', 'lobby_popup_cleanup', self.write('config.json', invalid))
            self.assertEqual(self.plugin_settings.read_bytes(), raw)

    def test_lists_workflow_plugin_options_and_identifies_separate_configuration(self):
        entries = {entry['key']: entry for entry in self.call('config', 'plugin')[1]}
        self.assertEqual(entries['game_server']['fields'], ['server_id'])
        self.assertEqual(entries['adventure_rooms']['fields'], [])
        self.assertEqual(entries['ssjj_rift']['fields'], [])
        with self.assertRaisesRegex(ValueError, '运行配置'):
            self.call('config', 'plugin', 'ssjj_rift', self.write('config.json', {}))
        self.assertFalse(self.plugin_settings.exists())

    def test_probe_resolves_only_recognition_and_uses_machine_readable_results(self):
        self.write(self.repository.name, {
            'condition': {'module_kind': 'recognition', 'name': '大厅', 'recognize': 'process',
                          'process_name': 'client.exe'},
            'action': {'module_kind': 'action', 'name': '等待大厅', 'recognition_key': 'condition'},
        })
        with patch('macroflow.services.module_probe.recognize_module_once', return_value=(False, '未识别')) as probe:
            self.assertEqual(self.call('module', 'probe', '等待大厅')[:2], (1, {'matched': False, 'detail': '未识别'}))
            self.call('module', 'put', 'condition', self.write('disabled.json', {
                'module_kind': 'recognition', 'name': '大厅', 'enabled': False,
                'recognize': 'process', 'process_name': 'client.exe',
            }))
            for name in ('大厅', '等待大厅'):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, '禁用'):
                    self.call('module', 'probe', name)
            probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0]['process_name'], 'client.exe')
        self.assertEqual(probe.call_args.args[0]['module_kind'], 'recognition')

    def test_references_inspect_configured_scripts_by_name_without_running_or_editing(self):
        self.write(self.repository.name, {
            'module:test': {'module_kind': 'action', 'name': '测试动作', 'enabled': False},
        })
        self.write(self.app_settings.name, {
            'level_scripts_dir': 'custom', 'switch_scripts_dir': 'custom', 'direction_scripts_dir': '',
        })
        (self.root / 'custom').mkdir()
        script = self.write('custom/scene.json', {'actions': [
            {'type': 'delay', 'ms': 20, 'module_key': 'module:test'},
            {'type': 'image_match', 'module_ref': True, 'module_key': 'module:test',
             'action_id': 'action-one', 'template': 'private-template.png'},
            {'type': 'image_match', 'module_ref': True, 'module_key': 'module:test'},
            {'type': 'image_match', 'module_ref': True, 'module_key': 'module:test',
             'action_id': {'unexpected': 'do not print'}},
        ]})
        (self.root / 'custom' / 'broken.json').write_text('{', encoding='utf-8')
        self.write('custom/broken-actions.json', {
            'actions': [None], 'settings': {'trigger': {'ready': True}},
        })
        (self.root / 'custom' / 'helper.py').write_text(
            'raise AssertionError("source executed")\ndef main(ctx): pass\n', encoding='utf-8')
        before = script.read_bytes()
        expected = [
            {'path': str(script.resolve()), 'row': 2, 'action_id': 'action-one'},
            {'path': str(script.resolve()), 'row': 3, 'action_id': None},
            {'path': str(script.resolve()), 'row': 4, 'action_id': None},
        ]
        self.assertEqual(self.call('module', 'references', '测试动作'), (0, expected, ''))
        self.assertEqual(self.call('module', 'references', 'module:test', 'custom/scene.json', script),
                         (0, expected, ''))
        self.assertEqual(script.read_bytes(), before)
        self.assertEqual(self.entered, [])

    def test_references_reject_explicit_non_script_or_malformed_file(self):
        self.write(self.repository.name, {'module:test': {'module_kind': 'action', 'name': '测试动作'}})
        invalid = [
            self.root / 'missing.json',
            self.write('flow.json', {'name': 'Workflow', 'steps': []}),
            self.write('bad-actions.json', {'actions': [None], 'settings': {'trigger': {'ready': True}}}),
            self.write('wrong-extension.txt', {'actions': []}),
        ]
        (self.root / 'no-entry.py').write_text('number = 1\n', encoding='utf-8')
        invalid.append(self.root / 'no-entry.py')
        for path in invalid:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, path.name.replace('.', r'\.')):
                self.call('module', 'references', 'module:test', path)

    def test_explicit_reference_path_does_not_recover_by_basename(self):
        self.write(self.repository.name, {'module:test': {'module_kind': 'action', 'name': '测试动作'}})
        (self.root / 'scripts' / 'real').mkdir(parents=True)
        script = self.write('scripts/real/sample.json', {'actions': [
            {'type': 'image_match', 'module_ref': True, 'module_key': 'module:test'},
        ]})
        for path in ('scripts/missing/sample.json', self.root / 'scripts' / 'missing' / 'sample.json'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'missing'):
                self.call('module', 'references', 'module:test', path)
        self.assertEqual(self.call('module', 'references', 'module:test', r'scripts\real\sample.json')[:2],
                         (0, [{'path': str(script.resolve()), 'row': 1, 'action_id': None}]))

    def test_image_inventory_uses_default_directory_and_filters_adoption(self):
        images = self.root / 'templates'
        images.mkdir()
        (images / 'adopted.png').touch()
        (images / 'unused.jpg').touch()
        (images / 'ignored.txt').touch()
        self.write(self.repository.name, {
            'image-one': {'module_kind': 'recognition', 'name': '模板甲', 'template': 'templates/adopted.png'},
            'image-two': {'module_kind': 'recognition', 'name': '模板乙', 'template': 'templates/adopted.png'},
        })
        with patch.object(storage, 'load_module_images_dir', return_value=images):
            status, rows, error = self.call('module', 'images')
        self.assertEqual((status, error), (0, ''))
        self.assertEqual([(Path(row['path']).name, row['module_keys']) for row in rows],
                         [('adopted.png', ['image-one', 'image-two']), ('unused.jpg', [])])
        self.assertEqual(self.call('module', 'images', '--directory', 'templates', '--status', 'adopted'),
                         (0, rows[:1], ''))
        self.assertEqual(self.call('module', 'images', '--directory', images, '--status', 'unused'),
                         (0, rows[1:], ''))
        with self.assertRaisesRegex(ValueError, 'missing-directory'):
            self.call('module', 'images', '--directory', 'missing-directory')
        self.assertFalse((self.root / 'missing-directory').exists())
        self.assertEqual(self.entered, [])

    def test_explicit_image_directory_does_not_rebase_an_old_absolute_path(self):
        folder = self.root / 'images' / 'templates'
        folder.mkdir(parents=True)
        (folder / 'sample.png').touch()
        missing = self.root / 'other' / 'images' / 'templates'
        with self.assertRaisesRegex(ValueError, 'other'):
            self.call('module', 'images', '--directory', missing)
        self.assertEqual(len(self.call('module', 'images', '--directory', r'images\templates')[1]), 1)

    def test_preferences_return_studio_defaults_and_keep_other_settings_private(self):
        self.write(self.app_settings.name, {
            'unknown_setting': {'secret': 'do not print'},
            'workflow_draft': {'name': 'private'},
        })
        values = self.call('config', 'get')[1]
        self.assertEqual(values['repeat'], 1)
        self.assertEqual(values['close_action'], 'exit')
        self.assertEqual(values['execution_mini_corner'], 'bottom_right')
        self.assertEqual(values['ui_font_scale'], 100)
        self.assertTrue(values['activate_target_enabled'])
        self.assertFalse(values['focus_mode_enabled'])
        self.assertIsNone(values['game_setup_note'])
        self.assertEqual(values['hotkey_scripts'], [])
        self.assertEqual(values['level_scripts_dir'], 'scripts/关卡')
        self.assertEqual(values['resolution_styles'][0]['width'], 1920)
        self.assertNotIn('unknown_setting', values)
        self.assertNotIn('workflow_draft', values)
        self.assertEqual(self.call('config', 'get', 'log_cleanup_days')[1], 3)
        self.assertEqual(self.call('config', 'set', 'log_cleanup_days', self.write('value.json', 7))[1], 7)
        self.assertEqual(self.call('config', 'get', 'log_cleanup_days')[1], 7)
        self.assertEqual(json.loads(self.app_settings.read_text(encoding='utf-8'))['unknown_setting'],
                         {'secret': 'do not print'})
        with self.assertRaisesRegex(ValueError, '日志'):
            self.call('config', 'set', 'log_auto_scroll', self.write('value.json', 1))

    def test_studio_preferences_round_trip_scalars_and_create_category_directories(self):
        absolute_directory = self.root.parent / self.root.name / 'absolute' / 'custom'
        updates = {
            'sound_enabled': False,
            'activate_target_enabled': False,
            'focus_mode_enabled': True,
            'repeat': 999999,
            'close_action': 'tray',
            'execution_mini_corner': 'bottom_left',
            'ui_font_scale': 95,
            'game_setup_note': '说明',
            'level_scripts_dir': 'custom/关卡',
            'switch_scripts_dir': str(absolute_directory),
        }
        for key, value in updates.items():
            with self.subTest(key=key):
                self.assertEqual(self.call('config', 'set', key, self.write('value.json', value))[:2], (0, value))
                self.assertEqual(self.call('config', 'get', key)[:2], (0, value))
        self.assertTrue((self.root / 'custom' / '关卡').is_dir())
        self.assertTrue(absolute_directory.is_dir())
        self.assertEqual({key: storage.load_app_settings()[key] for key in updates}, updates)
        self.assertEqual(self.call('config', 'set', 'game_setup_note', self.write('value.json', None))[:2],
                         (0, None))
        self.assertIsNone(self.call('config', 'get', 'game_setup_note')[1])

    def test_hotkey_preferences_save_studio_bindings_for_existing_json_scripts(self):
        self.write('sample.json', {'name': 'sample', 'actions': [{'type': 'delay', 'ms': 1}]})
        value = [{'key': 'f2', 'script': 'sample.json'},
                 {'key': 'VK_0x5d', 'vk': 93, 'script': 'sample.json', 'enabled': False}]
        expected = [{'key': 'F2', 'vk': 113, 'script': 'sample.json', 'enabled': True},
                    {'key': 'VK_0X5D', 'vk': 93, 'script': 'sample.json', 'enabled': False}]
        self.assertEqual(self.call('config', 'set', 'hotkey_scripts', self.write('value.json', value))[:2],
                         (0, expected))
        self.assertEqual(self.call('config', 'get', 'hotkey_scripts')[:2], (0, expected))
        self.assertEqual(storage.load_app_settings()['hotkey_scripts'], expected)

    def test_hotkey_preferences_bind_python_entry_without_executing_source(self):
        script = self.root / '日常任务.py'
        script.write_text(
            'from pathlib import Path\n'
            'Path(__file__).with_suffix(".ran").touch()\n'
            'MACROFLOW = {"modules": ["领取奖励"]}\n'
            'def main(ctx): pass\n',
            encoding='utf-8',
        )
        self.write(self.app_settings.name, {'editor_draft': {'name': 'keep'}})
        expected = [{'key': 'F2', 'vk': 113, 'script': script.name, 'enabled': True}]
        value = self.write('value.json', [{'key': 'f2', 'script': script.name}])

        self.assertEqual(self.call('config', 'set', 'hotkey_scripts', value)[:2], (0, expected))
        self.assertEqual(self.call('config', 'get', 'hotkey_scripts')[:2], (0, expected))
        self.assertEqual(storage.load_app_settings()['editor_draft'], {'name': 'keep'})
        self.assertFalse(script.with_suffix('.ran').exists())

    def test_hotkey_preferences_reject_invalid_python_without_changing_bindings(self):
        self.write(self.app_settings.name, {'hotkey_scripts': [{'key': 'F3', 'script': 'old.json'}]})
        original = self.app_settings.read_bytes()
        source = self.root / 'task.py'
        value = self.write('value.json', [{'key': 'F2', 'script': source.name}])
        for code, detail in (
            ('def helper(ctx): pass\n', r'main\(ctx\)'),
            ('MACROFLOW = {"modules": "helper"}\ndef main(ctx): pass\n', 'MACROFLOW'),
            ('def main(ctx\n', 'line 1'),
        ):
            with self.subTest(code=code):
                source.write_text(code, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, f'快捷键第 1 项.*{detail}'):
                    self.call('config', 'set', 'hotkey_scripts', value)
                self.assertEqual(self.app_settings.read_bytes(), original)

    def test_preferences_keep_reading_with_bad_old_hotkey_or_resolution_data(self):
        self.write(self.app_settings.name, {
            'repeat': 7,
            'hotkey_scripts': [{'key': 'F2', 'vk': float('inf'), 'script': 'sample.json'}],
            'resolution_styles': [{'name': 'Bad', 'width': float('inf'), 'height': 720}],
        })
        original = self.app_settings.read_bytes()
        self.assertEqual(self.call('config', 'get', 'repeat')[:2], (0, 7))
        values = self.call('config', 'get')[1]
        self.assertEqual(values['hotkey_scripts'],
                         [{'key': 'F2', 'vk': 113, 'script': 'sample.json', 'enabled': True}])
        self.assertEqual(values['resolution_styles'][0]['name'], '1920×1080')
        self.assertEqual(self.app_settings.read_bytes(), original)

    def test_direct_preferences_service_uses_the_same_store_as_the_terminal(self):
        from macroflow.services.app_preferences import get_preference, set_preference

        self.assertIs(set_preference('sound_enabled', False), False)
        self.assertIs(self.call('config', 'get', 'sound_enabled')[1], False)
        self.call('config', 'set', 'repeat', self.write('value.json', 4))
        self.assertEqual(get_preference('repeat'), 4)
        with self.assertRaises(ValueError):
            get_preference('editor_draft')
        with self.assertRaises(ValueError):
            set_preference('editor_draft', {})

    def test_resolution_preferences_use_studio_defaults_and_save_normalized_styles(self):
        value = [{'name': ' 低分辨率 ', 'width': 1280, 'height': 720, 'scale_percent': 125}]
        expected = [{'name': '低分辨率', 'width': 1280, 'height': 720, 'refresh_rate': 0, 'scale_percent': 125}]
        self.assertEqual(self.call('config', 'set', 'resolution_styles', self.write('value.json', value))[:2],
                         (0, expected))
        self.assertEqual(self.call('config', 'get', 'resolution_styles')[:2], (0, expected))
        self.assertEqual(storage.load_app_settings()['resolution_styles'], expected)
        self.assertEqual(self.call('config', 'set', 'resolution_styles', self.write('value.json', []))[1][0]['name'],
                         '1920×1080')

    def test_invalid_studio_preferences_do_not_rewrite_settings(self):
        self.write(self.app_settings.name, {'repeat': 7, 'editor_draft': {'name': 'keep'}})
        original = self.app_settings.read_bytes()
        self.write('sample.json', {'name': 'sample', 'actions': [{'type': 'delay', 'ms': 1}]})
        self.write('workflow.json', {'name': 'not a script', 'steps': []})
        bind = {'key': 'F2', 'script': 'sample.json'}
        style = {'name': 'Low', 'width': 1280, 'height': 720}
        for key, value in (
            ('repeat', True), ('repeat', 0), ('repeat', 1000000), ('sound_enabled', 'false'),
            ('close_action', 'quit'), ('execution_mini_corner', 'left'), ('ui_font_scale', 92),
            ('game_setup_note', 1), ('level_scripts_dir', ''), ('switch_scripts_dir', 'sample.json'),
            ('hotkey_scripts', [{**bind, 'key': 'F8'}]),
            ('hotkey_scripts', [{**bind, 'key': 'F7'}]),
            ('hotkey_scripts', [{**bind, 'key': 'CTRL'}]),
            ('hotkey_scripts', [{**bind, 'key': 'VK_0x100'}]),
            ('hotkey_scripts', [{**bind, 'key': 'VK_0xFF'}]),
            ('hotkey_scripts', [{**bind, 'vk': 114}]),
            ('hotkey_scripts', [bind, {**bind, 'key': 'VK_0x71'}]),
            ('hotkey_scripts', [{**bind, 'enabled': 'false'}]),
            ('hotkey_scripts', [{**bind, 'script': 'missing.json'}]),
            ('hotkey_scripts', [{**bind, 'script': 'workflow.json'}]),
            ('resolution_styles', [style, {**style, 'name': 'low'}]),
            ('resolution_styles', [{**style, 'scale_percent': 0}]),
            ('resolution_styles', [{**style, 'width': 1280.5}]),
        ):
            with self.subTest(key=key, value=value), self.assertRaises((OSError, ValueError)):
                self.call('config', 'set', key, self.write('value.json', value))
            self.assertEqual(self.app_settings.read_bytes(), original)
        self.acquire = False
        self.assertEqual(self.call('config', 'set', 'level_scripts_dir',
                                   self.write('value.json', 'not-created'))[0], 1)
        self.assertFalse((self.root / 'not-created').exists())
        self.assertEqual(self.app_settings.read_bytes(), original)

    def test_preferences_command_never_imports_qt(self):
        value = self.write('value.json', 105)
        source = """
import sys
from pathlib import Path

class RejectQt:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'PySide6' or fullname.startswith('PySide6.'):
            raise AssertionError(fullname)

sys.meta_path.insert(0, RejectQt())
from macroflow.cli import main
from macroflow.core import storage
storage.BASE_DIR = Path(sys.argv[1])
storage.SETTINGS_PATH = storage.BASE_DIR / 'app_settings.json'
assert main(['config', 'get']) == 0
assert main(['config', 'set', 'ui_font_scale', sys.argv[2]]) == 0
assert storage.load_app_settings()['ui_font_scale'] == 105
"""
        result = subprocess.run([sys.executable, '-B', '-c', source, str(self.root), str(value)],
                                env=os.environ.copy(), capture_output=True, text=True,
                                encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
