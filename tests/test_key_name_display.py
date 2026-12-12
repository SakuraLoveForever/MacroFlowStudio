"""高级动作编辑把虚键码显示成按键名；后台验证，不创建窗口。"""
import unittest
from unittest.mock import patch

from tests.helpers.core import add_src_to_path

from macroflow.ui.dialogs import actions as action_dialogs
from macroflow.ui.dialogs.actions import JsonActionDialog
from macroflow.ui.dialogs.helpers import jump_row_value


class AdvancedEditorKeyNameTests(unittest.TestCase):
    """编辑键盘动作时显示 W/E/SPACE 这类名称，保存时再换回虚键码。"""

    def test_key_events_show_names_inside_recorded_inputs(self):
        action = {'type': 'ssjj_recording', 'map_id': 100001, 'inputs': [
            {'type': 'key', 'vk': 87, 'name': 'w', 'down': True, 'recorded_at_ms': 0},
            {'type': 'mouse_button', 'button': 'left', 'down': True, 'recorded_at_ms': 0},
            {'type': 'key', 'vk': 0x20, 'down': False, 'recorded_at_ms': 900}]}
        shown = JsonActionDialog._with_key_names(action)
        self.assertEqual(shown['inputs'][0]['vk'], 'W')
        self.assertNotIn('name', shown['inputs'][0])
        self.assertEqual(shown['inputs'][2]['vk'], 'SPACE')
        self.assertEqual(shown['inputs'][1]['button'], 'left')
        self.assertEqual(action['inputs'][0]['vk'], 87)      # 原动作不被改动

    def test_typed_letters_become_virtual_key_codes_again(self):
        stored = JsonActionDialog._with_key_codes({'type': 'recorded_input', 'steps': [
            {'type': 'key', 'vk': 'E', 'down': True},
            {'type': 'key_press', 'vk': 'space'}]})
        self.assertEqual(stored['steps'][0], {'type': 'key', 'vk': 69, 'name': 'E', 'down': True})
        self.assertEqual(stored['steps'][1], {'type': 'key_press', 'vk': 0x20, 'name': 'SPACE'})

    def test_display_round_trip_keeps_codes_and_syncs_the_name(self):
        action = {'type': 'key', 'vk': 87, 'name': 'w', 'down': True}
        stored = JsonActionDialog._with_key_codes(JsonActionDialog._with_key_names(action))
        self.assertEqual(stored, {'type': 'key', 'vk': 87, 'name': 'W', 'down': True})

    def test_unknown_names_are_shown_as_is_and_rejected_on_save(self):
        self.assertEqual(JsonActionDialog._with_key_names({'type': 'key', 'vk': '未知键'})['vk'], '未知键')
        with self.assertRaises(ValueError):
            JsonActionDialog._with_key_codes({'type': 'key', 'vk': '没有这个键', 'down': True})

    def test_non_key_actions_are_untouched(self):
        action = {'type': 'mouse_button', 'button': 'left', 'down': True, 'vk': 0}
        self.assertEqual(JsonActionDialog._with_key_names(action), action)
        self.assertEqual(JsonActionDialog._with_key_codes(action), action)


class EditDelayActionTests(unittest.TestCase):
    """手改过的脚本里 ms 写成文字时，“编辑这一行”不该抛。"""

    def _initial_delay(self, action):
        seen = {}

        class FakeDuration:
            def __init__(self, _parent, _title, _label, initial):
                seen['initial'] = initial

            def show(self):
                return None

        with patch.object(action_dialogs, 'DurationDialog', FakeDuration):
            action_dialogs.edit_action(None, action)
        return seen['initial']

    def test_broken_ms_falls_back_to_the_default(self):
        self.assertEqual(self._initial_delay({'type': 'delay', 'ms': 'abc'}), 100)

    def test_valid_ms_is_passed_through(self):
        self.assertEqual(self._initial_delay({'type': 'delay', 'ms': 250}), 250)


class JumpRowValueTests(unittest.TestCase):
    """对话框构造时读跳转行号；手改过的脚本里可能是文字。"""

    def test_text_falls_back_to_the_default(self):
        self.assertEqual(jump_row_value({'found_jump_row': 'abc'}, 'found_jump_row'), 1)

    def test_missing_key_uses_the_default(self):
        self.assertEqual(jump_row_value({}, 'timeout_jump_row'), 1)

    def test_valid_row_is_kept_and_zero_clamped(self):
        self.assertEqual(jump_row_value({'found_jump_row': 4}, 'found_jump_row'), 4)
        self.assertEqual(jump_row_value({'found_jump_row': 0}, 'found_jump_row'), 1)


if __name__ == "__main__":
    unittest.main()
