"""Aim editor setup must preserve setdefault semantics without native env writes."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st
from PySide6 import QtWidgets

from tests import test_ssjj_aim


ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = (None, '', 'windows', 'offscreen')


def exercise_aim_setup(*, existing=False, failure=None, guard=None):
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
    cls = test_ssjj_aim.AimEditorTests
    original_app = object()
    with patch.object(QtWidgets, 'QApplication', Application), \
            patch.object(cls, 'app', original_app, create=True):
        try:
            cls.setUpClass()
        except BaseException:
            if cls.app is not original_app:
                raise AssertionError('failed setup changed the existing class app state')
            raise
        return {'arguments': arguments, 'app': cls.app, 'previous': previous,
                'created': created, 'instance_calls': Application.instance.call_count}


class AimEditorEnvironmentTests(unittest.TestCase):
    @settings(max_examples=30, derandomize=True, deadline=None)
    @example(platform=None, existing=False, outcome='success')
    @example(platform='', existing=False, outcome='success')
    @example(platform='windows', existing=False, outcome='error')
    @example(platform='offscreen', existing=True, outcome='skip')
    @given(platform=st.sampled_from(PLATFORMS), existing=st.booleans(),
           outcome=st.sampled_from(('success', 'error', 'skip')))
    def test_setup_preserves_platform_presence_reuse_and_failure(self, platform, existing, outcome):
        environment = dict(os.environ)
        environment.pop('QT_QPA_PLATFORM', None)
        environment['MACROFLOW_AIM_EMPTY'] = ''
        environment['MACROFLOW_AIM_UNICODE'] = '中文🧪'
        if platform is not None:
            environment['QT_QPA_PLATFORM'] = platform
        before = environment.copy()
        failure = {'success': None, 'error': RuntimeError('fixture setup'),
                   'skip': unittest.SkipTest('fixture setup')}[outcome]
        with patch.object(os, 'environ', environment):
            if failure is not None and not existing:
                with self.assertRaises(type(failure)) as caught:
                    exercise_aim_setup(failure=failure)
                self.assertIs(caught.exception, failure)
            else:
                result = exercise_aim_setup(existing=existing, failure=failure)
                expected = [test_ssjj_aim.__file__]
                if platform is None:
                    expected += ['-platform', 'offscreen']
                self.assertEqual(result['arguments'], [] if existing else [expected])
                self.assertEqual(result['instance_calls'], 1)
                self.assertIs(result['app'], result['previous'] if existing else result['created'][0])
            self.assertEqual(environment, before)

    def test_original_headless_guard_still_rejects_new_application(self):
        guard = QtWidgets.QApplication.__init__
        self.assertIsInstance(guard, Mock)
        with self.assertRaisesRegex(unittest.SkipTest, 'requires a real window'):
            exercise_aim_setup(guard=guard)

    def test_actual_setup_preserves_native_empty_values_on_all_exits(self):
        script = r'''
import json, subprocess, sys, unittest
sys.stdout.reconfigure(encoding='utf-8'); sys.stderr.reconfigure(encoding='utf-8')
from tests import run_headless
probe = "import json,os;print(json.dumps({k:os.environ.get(k) for k in ('MACROFLOW_AIM_EMPTY','MACROFLOW_AIM_UNICODE')}))"
class NativeAimSetup(unittest.TestCase):
    def runTest(self):
        from tests.test_aim_editor_environment import exercise_aim_setup
        def snapshot():
            result = subprocess.run([sys.executable, '-c', probe], capture_output=True,
                                    text=True, encoding='utf-8', check=True, timeout=10)
            return json.loads(result.stdout)
        records = [('before', snapshot())]
        exercise_aim_setup()
        records.append(('new:success', snapshot()))
        for failure in (RuntimeError('native fixture'), unittest.SkipTest('native fixture')):
            with self.assertRaises(type(failure)) as caught:
                exercise_aim_setup(failure=failure)
            self.assertIs(caught.exception, failure)
            records.append(('new:' + type(failure).__name__, snapshot()))
        exercise_aim_setup(existing=True)
        records.append(('existing:success', snapshot()))
        print('SNAPSHOTS=' + json.dumps(records), flush=True)
sys.argv = ['aim-native-sequence', '__main__.NativeAimSetup']
raise SystemExit(run_headless.main())
'''
        started = monotonic()
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT,
                                env={**os.environ, 'MACROFLOW_AIM_EMPTY': '',
                                     'MACROFLOW_AIM_UNICODE': '继承🧪'},
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        print(f'aim-native child elapsed={monotonic() - started:.3f}s timeout=30s', flush=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = next(line.removeprefix('SNAPSHOTS=') for line in result.stdout.splitlines()
                       if line.startswith('SNAPSHOTS='))
        snapshots = json.loads(records)
        self.assertEqual(len(snapshots), 5)
        expected = {'MACROFLOW_AIM_EMPTY': '', 'MACROFLOW_AIM_UNICODE': '继承🧪'}
        for name, values in snapshots:
            with self.subTest(stage=name):
                self.assertEqual(values, expected)
