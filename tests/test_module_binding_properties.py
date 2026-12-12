"""Strict module reference properties; no UI, recognition engine or input.

Historical contracts: bb431d55 splits recognition/action references and rejects
disabled definitions; 02e5b6d6 executes from one repository snapshot.
"""
from copy import deepcopy
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st

from macroflow.core import modules
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.execution.player import MacroPlayer


REGIONS = st.tuples(st.integers(-200, 200), st.integers(-200, 200),
                   st.integers(1, 1000), st.integers(1, 1000))


class ModuleBindingProperties(unittest.TestCase):
    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(mode=st.sampled_from(['image', 'text', 'number', 'process']), region=REGIONS)
    def test_execution_uses_one_snapshot_for_action_and_recognition(self, mode, region):
        recognition = new_recognition_module(name='recognition', recognize=mode,
                                             template='original.png', region=list(region),
                                             expected_text='needle', process_name='Game.exe')
        action = new_action_module(name='original action', recognition_key='r',
                                   start_delay_ms=0, expected_number=0)
        original = {'a': action, 'r': recognition}
        before = deepcopy(original)
        changed = {'a': {**action, 'name': 'changed action'},
                   'r': {**recognition, 'template': 'changed.png'}}
        read = Mock(side_effect=[original, changed])
        player = MacroPlayer()
        player._probe_bound_recognition = Mock(return_value={'matched': False})
        player._run_bound_action_list = Mock()
        player._module_result_route = Mock(return_value=('row', 1))
        with patch('macroflow.execution.player.image.load_module_objects', read):
            self.assertEqual(player._execute_image({'module_ref': True, 'module_key': 'a'}, None),
                             ('row', 1))
        read.assert_called_once_with(key='a')
        expected = {**recognition, '_expected_number': 0} if mode == 'number' else recognition
        player._probe_bound_recognition.assert_called_once_with(expected, None)
        self.assertEqual(player._run_bound_action_list.call_args.kwargs['module']['name'],
                         'original action')
        self.assertFalse(player._module_result_route.call_args.kwargs['succeeded'])
        self.assertEqual(original, before)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(region=REGIONS, category=st.sampled_from(['switch', 'workflow_global', 'script_global']))
    def test_triggers_accept_recognition_but_executable_rows_require_actions(self, region, category):
        recognition = new_recognition_module(name='recognition', template='test.png',
                                             region=list(region))
        action = new_action_module(name='action', category=category, recognition_key='r')
        repository = {'a': action, 'r': recognition}
        before = deepcopy(repository)
        for key in ('a', 'r'):
            binding = modules.module_reference_binding(key, modules=repository)
            self.assertEqual(binding['module_key'], key)
            self.assertEqual(binding['template'], recognition['template'])
            self.assertEqual(binding['region'], list(region))
        row = modules.module_action_for_key('a', category, modules=repository)
        self.assertEqual(row['type'], 'image_match' if category == 'switch' else 'global_detect')
        self.assertEqual(row['module_key'], 'a')
        with self.assertRaises(ValueError):
            modules.module_action_for_key('r', category, modules=repository)
        self.assertEqual(repository, before)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(fault=st.sampled_from(['disabled_action', 'disabled_recognition',
                                'missing_recognition', 'retyped_recognition']), region=REGIONS)
    def test_invalid_or_disabled_definitions_never_build_executable_references(self, fault, region):
        recognition = new_recognition_module(name='recognition', template='test.png',
                                             region=list(region))
        action = new_action_module(name='action', recognition_key='r')
        repository = {'a': action, 'r': recognition}
        if fault == 'disabled_action':
            action['enabled'] = False
        elif fault == 'disabled_recognition':
            recognition['enabled'] = False
        elif fault == 'missing_recognition':
            del repository['r']
        else:
            repository['r'] = new_action_module(name='not recognition', category='special')
        before = deepcopy(repository)
        with self.assertRaises(ValueError):
            modules.module_action_for_key('a', 'switch', modules=repository)
        self.assertEqual(repository, before)
