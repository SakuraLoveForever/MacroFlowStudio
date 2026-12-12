"""Policy and native-Qt selection boundaries without constructing a GUI app."""
from contextlib import ExitStack
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st
from PySide6 import QtWidgets

from tests import run_headless


ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = (None, '', 'windows', 'offscreen')
POLICY_CASES = (
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_qt_model_module_execution_preserves_platform',
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_editor_setup_restores_environment_after_success',
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_editor_setup_restores_environment_after_error',
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_editor_setup_restores_environment_after_skip',
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_editor_setup_restores_environment_with_existing_application',
    'tests.test_headless_environment_isolation.HeadlessEnvironmentIsolationTests.test_original_headless_constructor_guard_still_skips_and_restores_environment',
    'tests.test_headless_gui_subprocess.GuiSubprocessPolicyTests.test_inherited_platform_is_used_only_without_explicit_environment',
    'tests.test_headless_gui_subprocess.GuiSubprocessOSBoundaryTests.test_popen_explicit_and_inherited_environments_are_checked_before_os',
    'tests.test_headless_gui_subprocess.GuiSubprocessOSBoundaryTests.test_win32_explicit_and_inherited_environment_are_checked_before_os',
    'tests.test_headless_process_boundaries.HeadlessProcessBoundaryTests.test_python_subprocess_and_cleanup_keep_their_native_backends',
)
QT_ENTRIES = ('documents', 'workflow', 'queue')


def exercise_qt_entry(entry, *, existing=False, failure=None, guard=None):
    """Reach real setup code with plain Python constructors and stop before widgets."""
    module_name, class_name = {
        'documents': ('tests.test_qt_document_file_actions', 'DocumentFileActionTests'),
        'workflow': ('tests.test_qt_python_workflow_page', 'PythonWorkflowPageTests'),
        'queue': ('tests.test_qt_task_queue', 'QueueWidgetTests'),
    }[entry]
    module = import_module(module_name)
    cls = getattr(module, class_name)
    arguments = []
    created = []

    class Application:
        def __init__(self, args):
            arguments.append(list(args))
            if guard is not None:
                guard(None, args)
            if failure is not None:
                raise failure
            created.append(self)

    previous = object.__new__(Application) if existing else None
    Application.instance = Mock(return_value=previous)

    class ReachedWidgetBody(Exception):
        pass

    with ExitStack() as stack:
        stack.enter_context(patch.object(module, 'QApplication', Application))
        stack.enter_context(patch.object(cls, 'app', None, create=True))
        theme = import_module('macroflow.ui.qt.theme')
        apply_theme = stack.enter_context(patch.object(theme, 'apply_theme'))
        if entry == 'documents':
            # The actual test's environment/constructor prefix runs unchanged.
            # Its widget body is stopped before any real QWidget is created.
            page = stack.enter_context(patch.object(module.workflows, 'WorkflowsPage',
                                                     side_effect=ReachedWidgetBody))
            case = cls('test_workflow_file_menu_places_notepad_after_open_folder')
            try:
                case.test_workflow_file_menu_places_notepad_after_open_folder()
            except ReachedWidgetBody:
                pass
            if page.call_count != 1:
                raise AssertionError('document fixture did not reach its widget boundary')
            app = previous if existing else created[0]
        else:
            cls.setUpClass()
            app = cls.app
        return {'arguments': arguments, 'app': app, 'previous': previous,
                'created': created, 'instance_calls': Application.instance.call_count,
                'theme_calls': apply_theme.call_count, 'file': module.__file__}


class EnvironmentBoundaryProperties(unittest.TestCase):
    @settings(max_examples=40, derandomize=True, deadline=None)
    @example(entry='documents', platform=None, existing=False, outcome='success')
    @example(entry='workflow', platform='', existing=False, outcome='error')
    @example(entry='queue', platform='windows', existing=False, outcome='skip')
    @example(entry='queue', platform='offscreen', existing=True, outcome='success')
    @given(entry=st.sampled_from(QT_ENTRIES), platform=st.sampled_from(PLATFORMS),
           existing=st.booleans(), outcome=st.sampled_from(('success', 'error', 'skip')))
    def test_qt_constructor_arguments_and_cleanup_preserve_platform(self, entry, platform, existing, outcome):
        environment = dict(os.environ)
        environment.pop('QT_QPA_PLATFORM', None)
        if platform is not None:
            environment['QT_QPA_PLATFORM'] = platform
        before = environment.copy()
        failure = {'success': None, 'error': RuntimeError('constructor fixture'),
                   'skip': unittest.SkipTest('constructor fixture')}[outcome]
        with patch.object(os, 'environ', environment):
            if failure is not None and not existing:
                with self.assertRaises(type(failure)) as caught:
                    exercise_qt_entry(entry, failure=failure)
                self.assertIs(caught.exception, failure)
            else:
                result = exercise_qt_entry(entry, existing=existing, failure=failure)
                self.assertEqual(result['instance_calls'], 1)
                self.assertEqual(result['arguments'], [] if existing else
                                 [[result['file'], '-platform', 'offscreen']])
                self.assertIs(result['app'], result['previous'] if existing else result['created'][0])
                self.assertEqual(result['theme_calls'], int(entry == 'queue'))
            self.assertEqual(environment, before)

    def test_original_constructor_guard_still_rejects_all_qt_entries(self):
        guard = QtWidgets.QApplication.__init__
        self.assertIsInstance(guard, Mock)
        for entry in QT_ENTRIES:
            with self.subTest(entry=entry), self.assertRaisesRegex(unittest.SkipTest, 'requires a real window'):
                exercise_qt_entry(entry, guard=guard)

    @settings(max_examples=25, derandomize=True, deadline=None)
    @example(platform=None)
    @example(platform='')
    @example(platform='windows')
    @example(platform='offscreen')
    @given(platform=st.sampled_from(PLATFORMS))
    def test_policy_keeps_explicit_empty_environment_distinct(self, platform):
        from types import SimpleNamespace
        environment = {'MACROFLOW_EMPTY': '', 'MACROFLOW_UNICODE': '中文🧪'}
        if platform is not None:
            environment['QT_QPA_PLATFORM'] = platform
        original = environment.copy()
        with patch.object(run_headless, 'os', SimpleNamespace(environ=environment)):
            command = [sys.executable, '-c', 'pass']
            self.assertEqual(run_headless.gui_subprocess_requested(command), bool(platform))
            self.assertFalse(run_headless.gui_subprocess_requested(command, {}))
            self.assertFalse(run_headless.gui_subprocess_requested(command, {'QT_QPA_PLATFORM': ''}))
        self.assertEqual(environment, original)

    def test_native_policy_fixture_sequence_preserves_empty_values(self):
        self.check_native_sequence('policy')

    def test_native_qt_failure_sequence_preserves_empty_values(self):
        self.check_native_sequence('qt')

    def check_native_sequence(self, mode):
        script = r'''
import json, subprocess, sys, unittest
sys.stdout.reconfigure(encoding='utf-8'); sys.stderr.reconfigure(encoding='utf-8')
from tests import run_headless
mode = sys.argv[1]
probe = "import json,os;print(json.dumps({k:os.environ.get(k) for k in ('MACROFLOW_BOUNDARY_EMPTY','MACROFLOW_BOUNDARY_UNICODE')}))"
class NativeBoundary(unittest.TestCase):
    def runTest(self):
        from tests.test_environment_boundary_properties import POLICY_CASES, QT_ENTRIES, exercise_qt_entry
        def snapshot():
            result = subprocess.run([sys.executable, '-c', probe], capture_output=True,
                                    text=True, encoding='utf-8', check=True, timeout=10)
            return json.loads(result.stdout)
        records = [('before', snapshot())]
        if mode == 'policy':
            for name in POLICY_CASES:
                unittest.defaultTestLoader.loadTestsFromName(name).debug()
                records.append((name, snapshot()))
        else:
            for entry in QT_ENTRIES:
                for failure in (RuntimeError('native fixture'), unittest.SkipTest('native fixture')):
                    with self.assertRaises(type(failure)) as caught:
                        exercise_qt_entry(entry, failure=failure)
                    self.assertIs(caught.exception, failure)
                    records.append((entry + ':' + type(failure).__name__, snapshot()))
        print('SNAPSHOTS=' + json.dumps(records), flush=True)
sys.argv = ['boundary-native-sequence', '__main__.NativeBoundary']
raise SystemExit(run_headless.main())
'''
        result = subprocess.run([sys.executable, '-c', script, mode], cwd=ROOT,
                                env={**os.environ, 'MACROFLOW_BOUNDARY_EMPTY': '',
                                     'MACROFLOW_BOUNDARY_UNICODE': '继承🧪'},
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = next(line.removeprefix('SNAPSHOTS=') for line in result.stdout.splitlines()
                       if line.startswith('SNAPSHOTS='))
        snapshots = json.loads(records)
        self.assertEqual(len(snapshots), 1 + (len(POLICY_CASES) if mode == 'policy' else len(QT_ENTRIES) * 2))
        expected = {'MACROFLOW_BOUNDARY_EMPTY': '', 'MACROFLOW_BOUNDARY_UNICODE': '继承🧪'}
        for name, values in snapshots:
            with self.subTest(stage=name):
                self.assertEqual(values, expected)
