"""Module rules receive the application's validator without importing its services."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow.core import module_schema as schema, storage
from macroflow.services.actions import validate_action


class ModuleValidationBoundaryTests(unittest.TestCase):
    def bound_module(self, *, process=False, **values):
        recognition = schema.new_recognition_module(
            name='条件', recognize='process' if process else 'image',
            process_name='Game.exe', template='fixture.png', region=[0, 0, 100, 80])
        module = schema.new_action_module(name='动作', recognition_key='condition', **values)
        return module, {'condition': recognition}

    def test_both_branches_use_injected_validator_in_order_without_mutating_rows(self):
        module, modules = self.bound_module(
            on_success_actions=[{'type': 'delay', 'ms': 1}],
            on_timeout_actions=[{'type': 'delay', 'ms': 2}])
        original = deepcopy((module, modules))
        validator = Mock(return_value=[])
        schema.validate_module(module, modules, validate_action=validator)
        self.assertEqual([call.args[0] for call in validator.call_args_list],
                         [{'type': 'delay', 'ms': 1}, {'type': 'delay', 'ms': 2}])
        self.assertEqual((module, modules), original)
        self.assertIsNot(validator.call_args_list[0].args[0], module['on_success_actions'][0])

    def test_first_action_error_stops_validation_and_keeps_original_message(self):
        module, modules = self.bound_module(
            on_success_actions=[{'type': 'delay', 'ms': 1}],
            on_timeout_actions=[{'type': 'delay', 'ms': 2}])
        validator = Mock(return_value=['first error', 'second error'])
        with self.assertRaisesRegex(ValueError, '^first error$'):
            schema.validate_module(module, modules, validate_action=validator)
        validator.assert_called_once_with({'type': 'delay', 'ms': 1})

    def test_process_binding_context_is_only_added_to_validation_copy(self):
        module, modules = self.bound_module(process=True,
            on_success_actions=[{'type': 'close_process'}])
        validator = Mock(return_value=[])
        schema.validate_module(module, modules, validate_action=validator)
        validator.assert_called_once_with({'type': 'close_process', 'bound_recognition': True})
        self.assertEqual(module['on_success_actions'], [{'type': 'close_process'}])

    def test_recursive_recognition_rules_run_before_action_validator(self):
        module, modules = self.bound_module(on_success_actions=[{'type': 'delay', 'ms': 1}])
        modules['condition']['region'] = [0, 0, 0, 80]
        validator = Mock(return_value=[])
        with self.assertRaisesRegex(ValueError, '识别区域'):
            schema.validate_module(module, modules, validate_action=validator)
        validator.assert_not_called()

    def test_strict_storage_validates_special_actions_before_writing_and_keeps_input(self):
        module = schema.new_action_module(name='独立动作', category='special',
            on_success_actions=[{'type': 'delay', 'ms': -1}])
        original = deepcopy(module)
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            before = b'{"preserve": {"unknown": true}}'
            path.write_bytes(before)
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path):
                with self.assertRaisesRegex(ValueError, '等待时间不能小于 0'):
                    storage.put_module_object('test', module, validate_action=validate_action)
                self.assertEqual(path.read_bytes(), before)
                module['on_success_actions'][0]['ms'] = 1
                saved = storage.put_module_object('test', module, validate_action=validate_action)
                document = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(document['preserve'], {'unknown': True})
                self.assertEqual(document['test'], saved)
        original['on_success_actions'][0]['ms'] = 1
        self.assertEqual(module, original)

    def test_validator_is_required_at_both_boundaries(self):
        with self.assertRaises(TypeError):
            schema.validate_module({}, {})
        with self.assertRaises(TypeError):
            storage.put_module_object('test', {})
