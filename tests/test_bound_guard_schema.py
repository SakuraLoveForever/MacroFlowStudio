import unittest
from unittest.mock import patch

from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.services.guards import script_guard_object


class BoundGuardSchemaTests(unittest.TestCase):
    def test_global_action_reference_resolves_recognition_without_old_fields(self):
        recognition = new_recognition_module(name='结算文字', recognize='text', region=[1, 2, 30, 40], expected_text='关闭')
        action = new_action_module(name='开启跳过', recognition_key='r', on_success_actions=[{'type': 'match_click'}])
        with patch('macroflow.services.guards.load_module_objects', return_value={'r': recognition, 'a': action}):
            result = script_guard_object({'type': 'global_detect', 'module_ref': True, 'module_key': 'a'})
        self.assertEqual(result['module_kind'], 'action')
        self.assertEqual(result['recognize'], 'text')
        self.assertEqual(result['expected_text'], '关闭')
        self.assertEqual(result['on_success_actions'], [{'type': 'match_click'}])

    def test_direct_action_guard_cannot_bypass_recognition(self):
        action = new_action_module(name='按键', recognition_enabled=False)
        with patch('macroflow.services.guards.load_module_objects', return_value={'a': action}):
            with self.assertRaisesRegex(ValueError, '识别模块'):
                script_guard_object({'type': 'global_detect', 'module_ref': True, 'module_key': 'a'})


if __name__ == '__main__':
    unittest.main()
