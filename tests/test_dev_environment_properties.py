"""Keep development environment fixtures out of the native process environment."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from tools import dev_check


ENV_VALUES = st.text(alphabet=st.characters(blacklist_categories=('Cs',), blacklist_characters='\x00'),
                     max_size=80)
ENV_INPUTS = st.dictionaries(st.from_regex(r'MACROFLOW_PROPERTY_[A-Z]{1,8}', fullmatch=True),
                            ENV_VALUES, max_size=12)


class DevEnvironmentProperties(TestCase):
    @settings(max_examples=60, derandomize=True, deadline=None)
    @example(inherited={'MACROFLOW_PROPERTY_EMPTY': '', 'MACROFLOW_PROPERTY_UNICODE': '中文🧪'},
             existing_path='路径;工具', disable='old', storage='old')
    @given(inherited=ENV_INPUTS, existing_path=ENV_VALUES, disable=ENV_VALUES, storage=ENV_VALUES)
    def test_environment_copies_arbitrary_values_and_only_overrides_owned_keys(
            self, inherited, existing_path, disable, storage):
        source = {**inherited, 'PYTHONPATH': existing_path,
                  'MACROFLOW_DISABLE_FEISHU': disable, 'HYPOTHESIS_STORAGE_DIRECTORY': storage}
        before = source.copy()
        with patch.object(dev_check, 'os', SimpleNamespace(environ=source, pathsep=os.pathsep)):
            result = dev_check.environment()
        self.assertIsNot(result, source)
        self.assertEqual(source, before)
        self.assertEqual({key: result[key] for key in inherited}, inherited)
        paths = [dev_check.ROOT / '.tmp/dev-deps', dev_check.ROOT / '.deps',
                 dev_check.ROOT / 'src', dev_check.ROOT]
        self.assertEqual(result['PYTHONPATH'], os.pathsep.join([*map(str, paths), existing_path]))
        self.assertEqual(result['MACROFLOW_DISABLE_FEISHU'], '1')
        self.assertEqual(result['HYPOTHESIS_STORAGE_DIRECTORY'], str(dev_check.ROOT / '.tmp/hypothesis'))
        self.assertEqual(set(result), set(source))
        result['MACROFLOW_PROPERTY_OUTPUT_ONLY'] = 'changed'
        self.assertEqual(source, before, 'mutating output must not mutate caller input')

    def test_environment_without_pythonpath_still_preserves_other_empty_values(self):
        source = {'MACROFLOW_PROPERTY_EMPTY': '', 'MACROFLOW_PROPERTY_UNICODE': '路径🧪'}
        with patch.object(dev_check, 'os', SimpleNamespace(environ=source, pathsep=os.pathsep)):
            result = dev_check.environment()
        self.assertEqual(result['MACROFLOW_PROPERTY_EMPTY'], '')
        self.assertEqual(result['MACROFLOW_PROPERTY_UNICODE'], '路径🧪')
        self.assertTrue(result['PYTHONPATH'].endswith(os.pathsep))
        self.assertEqual(set(source), {'MACROFLOW_PROPERTY_EMPTY', 'MACROFLOW_PROPERTY_UNICODE'})

    def test_original_environment_test_preserves_empty_values_in_native_children(self):
        # Explicit child environment blocks can contain empty values on Windows.
        # Probe inheritance, not the parent's cached Python os.environ mapping.
        script = r'''
import json, os, subprocess, sys
from tests.test_dev_validation import DevValidationTests
probe = "import json, os; print(json.dumps({k: os.environ.get(k) for k in ('MACROFLOW_NATIVE_EMPTY', 'MACROFLOW_NATIVE_UNICODE')}))"
def snapshot():
    result = subprocess.run([sys.executable, '-c', probe], capture_output=True,
                            text=True, encoding='utf-8', check=True, timeout=10)
    return json.loads(result.stdout)
before = snapshot()
DevValidationTests('test_environment_keeps_development_dependencies_local').debug()
after = snapshot()
print(json.dumps({'before': before, 'after': after}))
'''
        environment = {**os.environ, 'MACROFLOW_NATIVE_EMPTY': '',
                       'MACROFLOW_NATIVE_UNICODE': '原生继承🧪'}
        result = subprocess.run([sys.executable, '-c', script], cwd=dev_check.ROOT,
                                env=environment, capture_output=True, text=True,
                                encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        snapshots = json.loads(result.stdout)
        expected = {'MACROFLOW_NATIVE_EMPTY': '', 'MACROFLOW_NATIVE_UNICODE': '原生继承🧪'}
        self.assertEqual(snapshots['before'], expected)
        self.assertEqual(snapshots['after'], expected,
                         'the original test must not delete native empty environment entries')
