"""Reader-only fixtures must not rewrite the inherited native environment."""
from contextlib import ExitStack
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import unittest

from hypothesis import example, given, settings, strategies as st

from macroflow.execution import adventure_bridge, memory_plugin
from macroflow.services import feishu_notifications
from tests import test_adventure_bridge, test_feishu_notifications, test_memory_plugin_discovery


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = {
    'bridge': (adventure_bridge, test_adventure_bridge.AdventureBridgeTests,
               'test_account_probe_can_retry_reused_socket_after_close'),
    'feishu': (feishu_notifications, test_feishu_notifications.FeishuNotificationsTests,
               'test_disable_environment_prevents_access_to_config_or_transport'),
    'memory': (memory_plugin, test_memory_plugin_discovery.MemoryPluginDiscoveryTests,
               'test_override_does_not_bypass_missing_broken_or_script_manifest'),
}
VALUES = st.text(alphabet=st.characters(blacklist_categories=('Cs',), blacklist_characters='\x00'),
                 max_size=40)
INPUTS = st.dictionaries(st.text(alphabet='ABCDE测试环境_', min_size=1, max_size=10)
                        .map(lambda name: 'MACROFLOW_FIXTURE_' + name), VALUES, max_size=8)
SCRIPT_PICKER_CASE = ('tests.test_script_picker_chapters.OpenScriptDialogTests.'
                      'test_archive_is_rejected_by_normal_script_open_without_external_launch')
READER_CASES = (
    ('macroflow.execution.adventure_plugin', 'tests.test_adventure_plugin.AdventurePluginTests.test_unexpected_tick_error_keeps_waiting_instead_of_stopping_the_farm'),
    ('macroflow.execution.adventure_plugin', 'tests.test_adventure_plugin.AdventurePluginTests.test_missing_frida_agent_stops_immediately_without_returning_or_replaying'),
    ('macroflow.execution.adventure_recovery', 'tests.test_adventure_recovery.AdventureRecoveryTests.test_cold_launch_and_restart_use_launcher_dpi_profile_on_either_desktop'),
    ('macroflow.execution.adventure_recovery', 'tests.test_game_server.LauncherDpiCompatibilityTests.test_launcher_profile_preserves_dpi_intent_without_copying_other_layers'),
    ('macroflow.execution.adventure_recovery', 'tests.test_game_server.ServerScalingWarningTests.test_cold_workflow_dispatches_once_and_waits_for_warning_to_disappear_and_native_lobby'),
    ('macroflow.execution.cache_guard', 'tests.test_microclient_cache_plugin.MicroClientCachePluginTests.test_one_shot_clean_keeps_login_state'),
    ('macroflow.execution.cache_guard', 'tests.test_microclient_cache_plugin.MicroClientCachePluginTests.test_one_shot_on_missing_profile_says_nothing_to_clean'),
    ('macroflow.ui.qt.document_files', 'tests.test_qt_document_file_actions.DocumentFileActionTests.test_notepad_opens_the_original_saved_workflow'),
    ('macroflow.ui.qt.document_files', SCRIPT_PICKER_CASE),
    ('macroflow.ui.app.startup', 'tests.test_ui_shell.StartupVisibilityTests.test_spawn_new_instance_resets_pyinstaller_extraction_environment'),
    ('macroflow.services.workshop', 'tests.test_workshop.WorkshopPowerWorkerTests.test_resident_power_checks_once_and_closes_its_connection'),
)


def run_reader_case(name):
    if name == SCRIPT_PICKER_CASE:
        # This body uses plain page/context fakes; its class's unrelated Qt
        # setup is not needed. Keep the original GUI class skip and guard intact.
        module, cls, method = name.rsplit('.', 2)
        case = getattr(import_module(module), cls)(method)
        getattr(case, method)()
    else:
        unittest.defaultTestLoader.loadTestsFromName(name).debug()


class EnvironmentFixtureIsolationTests(TestCase):
    @settings(max_examples=40, derandomize=True, deadline=None)
    @example(inherited={'MACROFLOW_FIXTURE_EMPTY': '', 'MACROFLOW_FIXTURE_环境': '中文🧪'},
             sequence=['bridge', 'feishu', 'memory', 'bridge'])
    @given(inherited=INPUTS, sequence=st.lists(st.sampled_from(tuple(FIXTURES)), min_size=1, max_size=6))
    def test_generated_fixture_sequences_preserve_their_reader_input(self, inherited, sequence):
        native_mapping = os.environ
        source = {**inherited, 'LOCALAPPDATA': 'inherited-profile',
                  'MACROFLOW_DISABLE_FEISHU': '1', 'MACROFLOW_MEMORY_PLUGIN': 'inherited-plugin'}
        with ExitStack() as stack:
            readers = {}
            for name, (owner, _case_type, _method) in FIXTURES.items():
                readers[name] = SimpleNamespace(environ=source.copy())
                stack.enter_context(patch.object(owner, 'os', readers[name]))
            for name in sequence:
                owner, case_type, method = FIXTURES[name]
                case = case_type(method)
                try:
                    case.setUp()
                    self.assertIsNot(owner.os, readers[name])
                    self.assertIsNot(owner.os.environ, readers[name].environ)
                    self.assertEqual({key: owner.os.environ[key] for key in inherited}, inherited)
                    if name == 'bridge':
                        self.assertNotEqual(owner.os.environ['LOCALAPPDATA'], source['LOCALAPPDATA'])
                    elif name == 'feishu':
                        self.assertEqual(owner.os.environ['MACROFLOW_DISABLE_FEISHU'], '0')
                    else:
                        self.assertNotIn('MACROFLOW_MEMORY_PLUGIN', owner.os.environ)
                    getattr(case, method)()
                finally:
                    case.doCleanups()
                self.assertIs(owner.os, readers[name])
                self.assertEqual(readers[name].environ, source)
                self.assertIs(os.environ, native_mapping)

    @settings(max_examples=25, derandomize=True, deadline=None)
    @example(inherited={'MACROFLOW_FIXTURE_EMPTY': '', 'MACROFLOW_FIXTURE_环境': '中文🧪'},
             sequence=list(READER_CASES))
    @given(inherited=INPUTS, sequence=st.lists(st.sampled_from(READER_CASES), min_size=1, max_size=3))
    def test_generated_reader_entry_sequences_preserve_owner_inputs(self, inherited, sequence):
        native_mapping = os.environ
        source = {**os.environ, **inherited}
        with ExitStack() as stack:
            readers = {}
            for owner_name, _case in READER_CASES:
                if owner_name not in readers:
                    owner = import_module(owner_name)
                    readers[owner_name] = owner, SimpleNamespace(environ=source.copy())
                    stack.enter_context(patch.object(owner, 'os', readers[owner_name][1]))
            for _owner_name, name in sequence:
                run_reader_case(name)
                for owner, reader in readers.values():
                    self.assertIs(owner.os, reader)
                    self.assertEqual(reader.environ, source)
                self.assertIs(os.environ, native_mapping)

    def test_actual_fixture_sequence_preserves_native_empty_and_unicode_values(self):
        names = [f'{case_type.__module__}.{case_type.__name__}.{method}'
                 for _owner, case_type, method in FIXTURES.values()]
        self.check_native_sequence(names)

    def test_actual_reader_sequence_preserves_native_empty_and_unicode_values(self):
        self.check_native_sequence([name for _owner, name in READER_CASES])

    def check_native_sequence(self, names):
        script = r'''
import json, os, subprocess, sys, unittest
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
from tests import run_headless
names = json.loads(sys.argv[1])
probe = "import json,os;print(json.dumps({key:os.environ.get(key) for key in ('MACROFLOW_FIXTURE_EMPTY','MACROFLOW_FIXTURE_UNICODE')}))"
class NativeSequence(unittest.TestCase):
    def runTest(self):
        from tests.test_environment_fixture_isolation import run_reader_case
        def snapshot():
            result = subprocess.run([sys.executable, '-c', probe], capture_output=True,
                                    text=True, encoding='utf-8', check=True, timeout=10)
            return json.loads(result.stdout)
        results = [('before', snapshot())]
        for name in names:
            run_reader_case(name)
            results.append((name, snapshot()))
        print('SNAPSHOTS=' + json.dumps(results), flush=True)
sys.argv = ['fixture-native-sequence', '__main__.NativeSequence']
raise SystemExit(run_headless.main())
'''
        result = subprocess.run([sys.executable, '-c', script, json.dumps(names)], cwd=ROOT,
                                env={**os.environ, 'MACROFLOW_FIXTURE_EMPTY': '',
                                     'MACROFLOW_FIXTURE_UNICODE': '继承环境🧪'},
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = next(line.removeprefix('SNAPSHOTS=') for line in result.stdout.splitlines()
                       if line.startswith('SNAPSHOTS='))
        snapshots = json.loads(records)
        self.assertEqual(len(snapshots), len(names) + 1)
        expected = {'MACROFLOW_FIXTURE_EMPTY': '', 'MACROFLOW_FIXTURE_UNICODE': '继承环境🧪'}
        for name, values in snapshots:
            with self.subTest(stage=name):
                self.assertEqual(values, expected)
