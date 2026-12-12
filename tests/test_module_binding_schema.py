import unittest

from macroflow.core import module_schema as schema
from macroflow.services.actions import validate_action


class ModuleBindingSchemaTests(unittest.TestCase):
    def test_four_recognition_modes_are_condition_only(self):
        for mode in ('image', 'text', 'number', 'process'):
            obj = schema.new_recognition_module(name='识别', recognize=mode)
            self.assertEqual(obj['module_kind'], 'recognition')
            self.assertNotIn('on_success_actions', obj)
            self.assertNotIn('start_delay_ms', obj)
            self.assertNotIn('interval_ms', obj)

    def test_direct_action_cannot_bypass_recognition(self):
        obj = schema.new_action_module(name='直接执行', recognition_enabled=False,
                                       recognition_key='missing')
        with self.assertRaisesRegex(ValueError, '识别模块'):
            schema.validate_module(obj, {}, validate_action=validate_action)

    def test_binding_requires_enabled_recognition(self):
        obj = schema.new_action_module(name='动作', recognition_key='recognition')
        with self.assertRaisesRegex(ValueError, '识别模块'):
            schema.validate_module(obj, {}, validate_action=validate_action)
        recognition = schema.new_recognition_module(name='识别', recognize='process', process_name='Game.exe')
        schema.validate_module(obj, {'recognition': recognition}, validate_action=validate_action)
        with self.assertRaisesRegex(ValueError, '禁用'):
            schema.validate_module(obj, {'recognition': {**recognition, 'enabled': False}}, validate_action=validate_action)
        with self.assertRaisesRegex(ValueError, '识别模块'):
            schema.validate_module(obj, {'recognition': obj}, validate_action=validate_action)

    def test_normalization_drops_obsolete_behavior(self):
        obj = schema.normalize_module({**schema.new_action_module(), 'recheck_enabled': True,
                                       'after_action': 'second_match', 'hold_enabled': True})
        self.assertFalse({'after_action', 'recheck_enabled', 'recognition_enabled'} & obj.keys())
        self.assertTrue(obj['hold_enabled'])
        self.assertIsNone(schema.normalize_module([1, 2, 3, 4]))
        self.assertIsNone(schema.normalize_module({'name': '旧模块', 'after_action': 'click_match'}))

    def test_region_validation_and_all_recognition_modes(self):
        for mode in ('image', 'text', 'number'):
            obj = schema.new_recognition_module(name='识别', recognize=mode, template='images/test.png', region=[-10, 5, 80, 20])
            schema.validate_module(obj, {}, validate_action=validate_action)
            with self.assertRaisesRegex(ValueError, '区域'):
                schema.validate_module({**obj, 'region': [0, 0, 0, 5]}, {}, validate_action=validate_action)
        with self.assertRaisesRegex(ValueError, '进程名'):
            schema.validate_module(schema.new_recognition_module(name='进程', recognize='process', process_name='C:/Game.exe'), {}, validate_action=validate_action)

    def test_number_comparison_belongs_to_action(self):
        recognition = schema.new_recognition_module(name='次数', recognize='number', region=[0, 0, 20, 20])
        obj = schema.new_action_module(name='次数为零', recognition_key='number', expected_number=0)
        schema.validate_module(obj, {'number': recognition}, validate_action=validate_action)
        self.assertNotIn('expected_number', recognition)
        with self.assertRaisesRegex(ValueError, '比较数字'):
            schema.validate_module({**obj, 'expected_number': None}, {'number': recognition}, validate_action=validate_action)

    def test_match_position_requires_a_visual_success_branch(self):
        click = {'type': 'match_click'}
        obj = schema.new_action_module(name='动作', recognition_enabled=False, on_success_actions=[click])
        with self.assertRaisesRegex(ValueError, '识别模块'):
            schema.validate_module(obj, {}, validate_action=validate_action)
        obj = schema.new_action_module(name='动作', recognition_key='visual', on_timeout_actions=[click])
        recognition = schema.new_recognition_module(name='图像', template='a.png', region=[0, 0, 10, 10])
        with self.assertRaisesRegex(ValueError, '超时'):
            schema.validate_module(obj, {'visual': recognition}, validate_action=validate_action)


if __name__ == '__main__':
    unittest.main()
