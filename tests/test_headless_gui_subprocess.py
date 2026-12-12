"""Test GUI subprocess decisions with fake OS backends, never a GUI child."""
import os
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import win32process
from hypothesis import example, given, settings, strategies as st

from tests import run_headless
from tests import test_headless_process_boundaries as process_boundaries


INDIRECT_GUI = [sys.executable, '-c',
                'from tests.test_qt_ui_font_scale import check_settings_control; check_settings_control()']

PLATFORM_KEY = st.tuples(*(st.booleans() for _ in 'QT_QPA_PLATFORM')).map(
    lambda bits: ''.join(char.lower() if lower else char
                         for char, lower in zip('QT_QPA_PLATFORM', bits)))


class GuiSubprocessPolicyTests(unittest.TestCase):
    @settings(max_examples=40, deadline=None)
    @given(key=PLATFORM_KEY, platform=st.sampled_from(('offscreen', 'minimal', 'windows')),
           explicit=st.booleans(), near=st.sampled_from(('', '_EXTRA', 'X')))
    def test_bf924b36_key_case_and_explicit_precedence_preserve_mappings(self, key, platform, explicit, near):
        inherited = {key: platform, 'UNCHANGED': 'inherited'}
        supplied = {key + near: platform, 'UNCHANGED': 'explicit'}
        before = inherited.copy(), supplied.copy()
        with patch.object(run_headless, 'os', SimpleNamespace(environ=inherited)):
            self.assertEqual(run_headless.gui_subprocess_requested(
                [sys.executable, '-c', 'pass'], supplied if explicit else None),
                not explicit or not near)
        self.assertEqual((inherited, supplied), before)

    @settings(max_examples=40, deadline=None)
    @example(platform='offscreen', shape='split', shell=False)
    @given(platform=st.sampled_from(('offscreen', 'minimal', 'windows')),
           shape=st.sampled_from(('split', 'equals', 'missing', 'empty', 'near')),
           shell=st.booleans())
    def test_bf924b36_platform_argv_common_api(self, platform, shape, shell):
        suffix = {'split': ['-platform', platform], 'equals': ['-platform=' + platform],
                  'missing': ['-platform'], 'empty': ['-platform='],
                  'near': ['--platform', platform]}[shape]
        command = [sys.executable, '-c', 'pass', *suffix]
        if shell:
            command = subprocess.list2cmdline(command)
        with patch.object(run_headless, 'os', SimpleNamespace(environ={})):
            # One argument is shared with the actual bf924b36 parent API.
            self.assertEqual(run_headless.gui_subprocess_requested(command),
                             shape in ('split', 'equals'))

    @settings(max_examples=20, deadline=None)
    @given(constructor=st.sampled_from(('QApplication', 'QGuiApplication', 'QWidget', 'Tk')),
           shape=st.sampled_from(('call', 'comment', 'string', 'alias')))
    def test_bf924b36_python_ast_distinguishes_calls_from_text(self, constructor, shape):
        code = {'call': f'{constructor}([])', 'comment': f'# {constructor}([])',
                'string': repr(f'{constructor}([])'),
                'alias': f'from fixture import {constructor} as C; C([])'}[shape]
        self.assertEqual(run_headless.gui_subprocess_requested(
            [sys.executable, '-c', code], {}), shape in ('call', 'alias'))

    def test_explicit_platform_environment_catches_indirect_gui(self):
        for platform in ('offscreen', 'minimal', 'windows'):
            with self.subTest(platform=platform):
                self.assertTrue(run_headless.gui_subprocess_requested(
                    INDIRECT_GUI, {'QT_QPA_PLATFORM': platform}))

    def test_inherited_platform_is_used_only_without_explicit_environment(self):
        with patch.object(run_headless, 'os', SimpleNamespace(
                environ={**run_headless.os.environ, 'QT_QPA_PLATFORM': 'offscreen'})):
            self.assertTrue(run_headless.gui_subprocess_requested(INDIRECT_GUI))
            self.assertFalse(run_headless.gui_subprocess_requested(INDIRECT_GUI, {}))
            self.assertFalse(run_headless.gui_subprocess_requested(
                INDIRECT_GUI, {'QT_QPA_PLATFORM': ''}))

    def test_qt_platform_arguments_catch_indirect_gui(self):
        for command in ((*INDIRECT_GUI, '-platform', 'offscreen'),
                        (*INDIRECT_GUI, '-platform=minimal'),
                        'python.exe -c "indirect_check()" -platform offscreen'):
            with self.subTest(command=command):
                self.assertTrue(run_headless.gui_subprocess_requested(command, {}))

    def test_non_gui_children_without_platform_configuration_stay_allowed(self):
        commands = ([sys.executable, '-c', 'print(123)'],
                    [sys.executable, '-c',
                     'from PySide6.QtCore import QCoreApplication; QCoreApplication([])'],
                    [sys.executable, '-m', 'compileall', '-q', 'src'])
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(run_headless.gui_subprocess_requested(command, {}))


class GuiSubprocessOSBoundaryTests(unittest.TestCase):
    run_guarded = process_boundaries.HeadlessProcessBoundaryTests.run_guarded

    @settings(max_examples=60, deadline=None)
    @example(key='qt_qpa_platform', platform='offscreen', boundary='popen_keyword', mode='gui', inherited=False)
    @example(key='QT_QPA_PLATFORM', platform='minimal', boundary='create_keyword', mode='benign', inherited=True)
    @example(key='qt_qpa_platform', platform='offscreen', boundary='create_keyword', mode='gui', inherited=False)
    @given(key=PLATFORM_KEY, platform=st.sampled_from(('offscreen', 'minimal', 'windows')),
           boundary=st.sampled_from(('popen_keyword', 'popen_positional', 'create_keyword', 'create_positional')),
           mode=st.sampled_from(('gui', 'argv_split', 'argv_equal', 'benign', 'game')),
           inherited=st.booleans())
    def test_bf924b36_generated_os_boundary_never_launches_gui_or_game(
            self, key, platform, boundary, mode, inherited):
        environment = {key if mode in ('gui', 'game') else key + '_EXTRA': platform}
        before = environment.copy()
        command = ['MicroClient.exe'] if mode == 'game' else [sys.executable, '-c', 'pass']
        if mode == 'argv_split':
            command.extend(['-platform', platform])
        elif mode == 'argv_equal':
            command.append('-platform=' + platform)

        def action():
            if boundary == 'popen_keyword':
                subprocess.Popen(command, env=environment)
            elif boundary == 'popen_positional':
                subprocess.Popen(command, -1, None, None, None, None, None, True, False,
                                 None, environment)
            elif boundary == 'create_keyword':
                win32process.CreateProcess(None, subprocess.list2cmdline(command), None, None, False, 0,
                                           newEnvironment=environment, currentDirectory=None, startupinfo=None)
            else:
                win32process.CreateProcess(None, subprocess.list2cmdline(command), None, None, False, 0,
                                           environment, None, None)

        # Explicit mappings override inherited GUI selection; the real OS is replaced by run_guarded.
        with (patch.object(run_headless, 'os', SimpleNamespace(
                environ={'QT_QPA_PLATFORM': 'offscreen'} if inherited else {})),
              patch.object(process_boundaries.psutil, 'process_iter',
                           side_effect=AssertionError('process discovery'))):
            result, calls, output = self.run_guarded(action)
        self.assertEqual(environment, before)
        self.assertEqual(result, 1 if mode == 'game' else 0, output)
        self.assertEqual(calls, [('popen' if boundary.startswith('popen') else 'create')]
                         if mode == 'benign' else [], output)
        if mode in ('gui', 'argv_split', 'argv_equal'):
            self.assertIn('skipped', output)
        elif mode == 'game':
            self.assertIn('FAIL:', output)
            self.assertNotIn('skipped', output)

    def assert_gui_skipped(self, action):
        result, native_calls, output = self.run_guarded(action)
        self.assertEqual(result, 0, output)
        self.assertEqual(native_calls, [])
        self.assertIn('skipped', output)
        self.assertIn('Qt platform', output)

    def test_popen_explicit_and_inherited_environments_are_checked_before_os(self):
        self.assert_gui_skipped(lambda: subprocess.Popen(
            INDIRECT_GUI, env={'QT_QPA_PLATFORM': 'offscreen'}))
        with patch.object(run_headless, 'os', SimpleNamespace(
                environ={**run_headless.os.environ, 'QT_QPA_PLATFORM': 'offscreen'})):
            self.assert_gui_skipped(lambda: subprocess.Popen(INDIRECT_GUI))
            result, native_calls, output = self.run_guarded(
                lambda: subprocess.Popen([sys.executable, '-c', 'pass'], env={}))
            self.assertEqual((result, native_calls), (0, ['popen']), output)

    def test_popen_positional_environment_is_checked_before_os(self):
        self.assert_gui_skipped(lambda: subprocess.Popen(
            INDIRECT_GUI, -1, None, None, None, None, None, True, False, None,
            {'QT_QPA_PLATFORM': 'offscreen'}))

    def test_win32_explicit_and_inherited_environment_are_checked_before_os(self):
        command = subprocess.list2cmdline(INDIRECT_GUI)
        self.assert_gui_skipped(lambda: win32process.CreateProcess(
            None, command, None, None, False, 0,
            {'QT_QPA_PLATFORM': 'offscreen'}, None, None))
        with patch.object(run_headless, 'os', SimpleNamespace(
                environ={**run_headless.os.environ, 'QT_QPA_PLATFORM': 'offscreen'})):
            self.assert_gui_skipped(lambda: win32process.CreateProcess(
                None, command, None, None, False, 0, None, None, None))
            result, native_calls, output = self.run_guarded(
                lambda: win32process.CreateProcess(
                    None, 'python.exe -c pass', None, None, False, 0, {}, None, None))
            self.assertEqual((result, native_calls), (0, ['create']), output)

    def test_font_scale_harness_is_skipped_before_any_native_process_call(self):
        from tests.test_qt_ui_font_scale import UiFontScaleTests

        for check in ('check_settings_control', 'check_live_page_stack',
                      'check_startup_font_scale', 'check_adventure_entry'):
            with self.subTest(check=check):
                self.assert_gui_skipped(lambda: UiFontScaleTests().run_hidden_qt(check))

    def test_win32_keyword_environment_is_checked_before_os(self):
        self.assert_gui_skipped(lambda: win32process.CreateProcess(
            None, subprocess.list2cmdline(INDIRECT_GUI), None, None, False, 0,
            newEnvironment={'QT_QPA_PLATFORM': 'offscreen'},
            currentDirectory=None, startupinfo=None))

    def test_game_guard_still_fails_instead_of_skipping_with_platform_environment(self):
        result, native_calls, output = self.run_guarded(lambda: subprocess.Popen(
            ['MicroClient.exe'], env={'QT_QPA_PLATFORM': 'offscreen'}))
        self.assertEqual(result, 1, output)
        self.assertEqual(native_calls, [])
        self.assertIn('FAIL:', output)

    def test_windows_case_variant_environment_is_checked_at_both_os_boundaries(self):
        for name in ('qt_qpa_platform', 'Qt_Qpa_Platform'):
            with self.subTest(name=name):
                environment = {name: 'offscreen'}
                self.assert_gui_skipped(lambda: subprocess.Popen(
                    INDIRECT_GUI, env=environment))
                self.assert_gui_skipped(lambda: subprocess.Popen(
                    INDIRECT_GUI, -1, None, None, None, None, None, True, False,
                    None, environment))
                self.assert_gui_skipped(lambda: win32process.CreateProcess(
                    None, subprocess.list2cmdline(INDIRECT_GUI), None, None, False,
                    0, environment, None, None))
                self.assert_gui_skipped(lambda: win32process.CreateProcess(
                    None, subprocess.list2cmdline(INDIRECT_GUI), None, None, False,
                    0, newEnvironment=environment, currentDirectory=None,
                    startupinfo=None))
        self.assertFalse(run_headless.gui_subprocess_requested(
            INDIRECT_GUI, {'qt_qpa_platform': ''}))

    def test_platform_argument_is_checked_at_both_os_boundaries(self):
        self.assert_gui_skipped(lambda: subprocess.Popen(
            [*INDIRECT_GUI, '-platform', 'offscreen'], env={}))
        self.assert_gui_skipped(lambda: win32process.CreateProcess(
            None, 'python.exe -c "indirect_check()" -platform offscreen',
            None, None, False, 0, {}, None, None))


class PureQtCoreChildTests(unittest.TestCase):
    def test_non_gui_qtcore_child_runs_without_platform_configuration(self):
        environment = {key: value for key, value in os.environ.items()
                       if key != 'QT_QPA_PLATFORM'}
        result = subprocess.run(
            [sys.executable, '-c',
             'from PySide6.QtCore import QCoreApplication; '
             'app=QCoreApplication([]); print(type(app).__name__)'],
            env=environment, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'QCoreApplication')


if __name__ == '__main__':
    unittest.main()
