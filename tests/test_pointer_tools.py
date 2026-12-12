from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.input.pointer_tools import CoordinateRead, inspect_pointer_window
from macroflow.ui.app.main import MacroFlowApp


class PointerToolsTests(unittest.TestCase):
    def test_copy_freezes_coordinates_and_ends_reading(self):
        capture = CoordinateRead()
        self.assertIsNone(capture.update((-100, 20)))
        self.assertEqual(capture.update((-25, -50), copy=True), '-25, -50')
        self.assertFalse(capture.active)
        self.assertIsNone(capture.update((900, 800), copy=True))
        self.assertEqual(capture.position, (-25, -50))

    def test_escape_does_not_copy(self):
        capture = CoordinateRead()
        self.assertIsNone(capture.update((1, 2), cancel=True))
        self.assertFalse(capture.active)

    def test_drag_result_contains_process_and_window_identity_without_binding(self):
        info = SimpleNamespace(process_path='C:\\Games\\MicroClient.exe', title='游戏', class_name='Main', hwnd=123)
        with patch('macroflow.input.pointer_tools.window_from_point', return_value=info) as find:
            result = inspect_pointer_window(-10, 50)
        find.assert_called_once_with(-10, 50)
        self.assertIn('MicroClient.exe', result)
        self.assertIn('游戏', result)
        self.assertIn('HWND：123', result)

    def test_tk_reader_copies_then_stops_without_rescheduling(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.cursor_tracking = True
        app._coordinate_read = CoordinateRead()
        app.cursor_position_var = Mock()
        app.root = Mock()
        app._stop_cursor_tracking = Mock()
        app._set_status = Mock()
        with patch('macroflow.ui.app.window_binding.get_cursor_pos', return_value=(40, 70)), \
             patch('macroflow.ui.app.window_binding.capture_shortcuts', return_value=(True, False)):
            app._poll_cursor_position()
        app.root.clipboard_append.assert_called_once_with('40, 70')
        app._stop_cursor_tracking.assert_called_once()
        app.root.after.assert_not_called()

    def test_overlay_exclusion_uses_top_level_handle(self):
        from macroflow.input import wininput
        with patch.object(wininput, 'user32') as api:
            api.GetAncestor.return_value = 456
            self.assertTrue(wininput.exclude_window_from_capture(123))
        self.assertEqual(api.SetWindowDisplayAffinity.call_args.args[0].value, 456)
        self.assertEqual(api.SetWindowDisplayAffinity.call_args.args[1], 0x11)

    def test_mini_height_grows_with_content(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.mini_mode = 'execution'
        app._mini_body = Mock()
        app._mini_body.winfo_reqheight.return_value = 245
        self.assertEqual(app._operation_mini_size(), (420, 245))

    def test_workflow_module_context_menu_opens_editor_directly(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.root = Mock()
        app.workflow_tree = Mock()
        app.workflow_tree.identify_row.return_value = '0'
        app.workflow_tree.selection.return_value = ('0',)
        app._workflow_only_steps = Mock(return_value=[{'kind': 'module'}])
        app._workflow_module_key = Mock(return_value='module:test')
        app._selected_row_segment = Mock(return_value=None)
        app._open_module_object_editor = Mock()
        with patch('macroflow.ui.app.scripts.tk.Menu') as menu_type:
            app._show_workflow_context_menu(Mock())
        commands = menu_type.return_value.add_command.call_args_list
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0].kwargs['label'], '编辑')
        commands[0].kwargs['command']()
        app._open_module_object_editor.assert_called_once_with('module:test')
