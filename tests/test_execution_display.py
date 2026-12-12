"""Fixed display execution without changing displays or sending real input."""
import unittest
import numpy as np
from unittest.mock import Mock, patch

from macroflow.execution.player import MacroPlayer
from macroflow.input import wininput
from macroflow.services.playback import PlaybackService
from macroflow.services.guards import GuardService
from macroflow.services import workflow as workflow_service
from macroflow.core.models import Workflow

DISPLAY1 = r'\\.\DISPLAY1'
AREA1 = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}


class ExecutionDisplayTests(unittest.TestCase):
    def player(self):
        player = PlaybackService().player
        player.execution_display = DISPLAY1
        return player

    def setUp(self):
        selected = patch.object(wininput, 'get_execution_display_device_name', return_value=DISPLAY1)
        selected.start()
        self.addCleanup(selected.stop)
        area = patch.object(wininput, 'get_display_rect', return_value=AREA1)
        area.start()
        self.display_rect_patch = area
        self.addCleanup(area.stop)

    def test_service_players_automatically_select_the_execution_display(self):
        player = PlaybackService().player
        self.assertEqual(getattr(player, 'execution_display', None), 'auto')

    def test_resolution_without_reference_does_not_need_a_ui_window(self):
        player = PlaybackService().player
        self.assertEqual(getattr(player, 'execution_display', None), 'auto')
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch.object(wininput, 'get_display_resolution', return_value=(1920, 1080, 60)), \
                patch.object(wininput, 'get_display_scaling', return_value=100), \
                patch.object(wininput, 'set_display_resolution') as change:
            player._execute_action({'type': 'set_resolution', 'width': 1920,
                                    'height': 1080, 'scale_percent': 100}, None)
        change.assert_not_called()

    def test_coordinate_reference_ignores_a_window_on_display_two(self):
        player = self.player()
        self.assertTrue(hasattr(player, 'execution_screen_rect'))
        with patch.object(wininput, 'get_display_rect', return_value=AREA1) as area:
            self.assertEqual(player.execution_screen_rect(222), AREA1)
        area.assert_called_once_with(DISPLAY1)

    def test_keyboard_cannot_activate_a_bound_window_on_display_two(self):
        player = self.player()
        with patch.object(wininput, 'get_display_device_name_for_window', return_value=r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.window.activate_window') as activate:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'key_press', 'vk': 65}, 222)
        activate.assert_not_called()

    def test_guard_can_click_after_the_workflow_bound_window_closes(self):
        player = self.player()
        player.guard_settle_ms = 0
        player.park_cursor_after_click = False
        player._wait = Mock()
        with patch('macroflow.execution.player.guards.is_window', return_value=False), \
                patch.object(wininput, 'get_display_device_name_for_window', return_value=None), \
                patch('macroflow.execution.player.core.send_move_absolute') as move, \
                patch('macroflow.execution.player.core.send_button') as button:
            player.handle_guard_hit({'hwnd': 222, 'actions': [
                {'type': 'click', 'x': 749, 'y': 677, 'button': 'left'},
            ]})
        move.assert_called_once_with(749, 677)
        self.assertEqual([call.args for call in button.call_args_list], [('left', True), ('left', False)])

    def test_guard_rejects_a_live_window_on_the_other_display_without_a_success_wait(self):
        player = self.player()
        with patch('macroflow.execution.player.guards.is_window', return_value=True), \
                patch.object(wininput, 'get_display_device_name_for_window', return_value=r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.core.send_button') as button, \
                patch.object(player.stop_event, 'wait') as wait:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player.handle_guard_hit({'hwnd': 222, 'actions': [
                    {'type': 'click', 'x': 749, 'y': 677, 'button': 'left'},
                ]})
        button.assert_not_called()
        wait.assert_not_called()
        self.assertIsNone(player._guard_settle_deadline)

    def test_resolution_change_targets_display_one_even_with_a_saved_reference(self):
        player = self.player()
        player._wait = Mock()
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch.object(wininput, 'get_display_resolution', side_effect=[(2560, 1440, 60), (1920, 1080, 60)]), \
                patch.object(wininput, 'get_display_scaling', side_effect=[200, 100]), \
                patch.object(wininput, 'set_display_resolution', return_value=True) as mode, \
                patch.object(wininput, 'set_display_scaling', return_value=True) as scale, \
                patch('macroflow.execution.player.core.resolve_window_signature') as resolve:
            player._execute_action({'type': 'set_resolution', 'width': 1920, 'height': 1080,
                                    'scale_percent': 100, 'window': {'title': '2 号屏窗口'}}, None)
        mode.assert_called_once_with(DISPLAY1, 1920, 1080, 0)
        scale.assert_called_once_with(DISPLAY1, 100)
        resolve.assert_not_called()
        self.assertEqual(player._target_screen, AREA1)

    def test_mouse_points_and_recognition_regions_cannot_escape_display_one(self):
        player = self.player()
        with patch.object(wininput, 'get_display_rect', return_value=AREA1):
            self.assertEqual(player._clamp_click_point(-2000, 50, None), (0, 50))
            self.assertEqual(player._clamp_click_point(3000, 2000, None), (1919, 1079))
            self.assertEqual(player.execution_region(None), (0, 0, 1920, 1080))
            self.assertEqual(player.execution_region((-10, 10, 50, 50)), (0, 10, 40, 50))
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player.execution_region((-2500, 0, 100, 100))

    def test_unavailable_selected_display_stops_before_execution(self):
        player = self.player()
        with patch.object(wininput, 'get_display_rect', return_value=None), \
                patch.object(wininput, 'get_primary_screen_rect') as primary:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player.execution_screen_rect(222)
        primary.assert_not_called()

    def test_guard_capture_uses_only_the_fixed_screen(self):
        service = GuardService(screen_provider=lambda: AREA1, clock=lambda: 100.0)
        for key in ('image1', 'image2'):
            service.register_module(key, {'name': key, 'enabled': True, 'recognize': 'image',
                                         'template': 'template.png', 'after_action': 'continue'})
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        with patch('macroflow.services.guards.capture_bgr', return_value=(frame, (0, 0))) as capture, \
                patch.object(service, '_recognition', return_value=(False, None, '')) as recognize:
            service.poll()
        capture.assert_called_once_with((0, 0, 1920, 1080))
        self.assertEqual(recognize.call_count, 2)
        self.assertTrue(all(call.args[1] is frame and call.args[2] == (0, 0)
                            for call in recognize.call_args_list))

    def test_device_rectangle_is_physical_and_preserves_a_negative_origin(self):
        self.display_rect_patch.stop()
        def enumerate_mode(device, flags, mode):
            self.assertEqual(device, DISPLAY1)
            mode._obj.dmPelsWidth = 2560
            mode._obj.dmPelsHeight = 1440
            mode._obj.dmUnion.dmPosition.x = -2560
            mode._obj.dmUnion.dmPosition.y = 0
            return True
        with patch.object(wininput.user32, 'EnumDisplaySettingsW', side_effect=enumerate_mode):
            self.assertEqual(wininput.get_display_rect(DISPLAY1),
                             {'left': -2560, 'top': 0, 'width': 2560, 'height': 1440})

    def test_current_position_click_does_not_send_buttons_on_display_two(self):
        player = self.player()
        player._activate_target = False
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch('macroflow.execution.player.window.get_cursor_pos', return_value=(-100, 50)), \
                patch('macroflow.execution.player.core.send_button') as button:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'click', 'pos_mode': 'current'}, None)
        button.assert_not_called()

    def test_relative_mouse_does_not_send_to_a_foreground_window_on_display_two(self):
        player = self.player()
        player._activate_target = False
        with patch('macroflow.execution.player.window.get_foreground_window_info', return_value=Mock(hwnd=222)), \
                patch.object(wininput, 'get_display_device_name_for_window', return_value=r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.core.send_move_relative') as move:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'mouse_move', 'mode': 'relative', 'dx': 50, 'dy': 0}, None)
        move.assert_not_called()

    def test_relative_target_cannot_override_a_valid_display_one_binding(self):
        player = self.player()
        player._activate_target = True
        player._relative_target_hwnd = 222
        with patch.object(wininput, 'get_display_device_name_for_window',
                          side_effect=lambda hwnd: DISPLAY1 if hwnd == 111 else r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.window.is_window', return_value=True), \
                patch('macroflow.execution.player.window.is_window_process_foreground', return_value=False), \
                patch('macroflow.execution.player.window.activate_window') as activate:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._ensure_foreground_for_input(111)
        activate.assert_not_called()

    def test_keyboard_checks_actual_foreground_when_activation_is_disabled(self):
        player = self.player()
        player._activate_target = False
        with patch.object(wininput, 'get_display_device_name_for_window',
                          side_effect=lambda hwnd: DISPLAY1 if hwnd == 111 else r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.window.get_foreground_window_info', return_value=Mock(hwnd=222)), \
                patch('macroflow.execution.player.core.send_key') as key:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'key_press', 'vk': 65}, 111)
        key.assert_not_called()

    def test_auxiliary_module_ocr_cannot_use_the_whole_virtual_desktop(self):
        player = self.player()
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch('macroflow.execution.player.image.recognize_region_with_boxes',
                      return_value=('完成', [])) as recognize, \
                patch('macroflow.execution.player.image.ocr_match_center', return_value=None):
            player._match_recognition_module({'recognize': 'text', 'expected_text': '完成'}, None)
        self.assertEqual(recognize.call_args.args[0], (0, 0, 1920, 1080))

    def test_relative_mouse_also_rejects_a_cursor_on_display_two(self):
        player = self.player()
        player._activate_target = False
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch.object(wininput, 'get_display_device_name_for_window', return_value=DISPLAY1), \
                patch('macroflow.execution.player.window.get_foreground_window_info', return_value=Mock(hwnd=111)), \
                patch('macroflow.execution.player.window.get_cursor_pos', return_value=(-100, 20)), \
                patch('macroflow.execution.player.core.send_move_relative') as move:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'mouse_move', 'mode': 'relative', 'dx': 50, 'dy': 0}, None)
        move.assert_not_called()

    def test_guard_region_outside_the_captured_display_is_not_reinterpreted_at_its_edge(self):
        service = GuardService(screen_provider=lambda: AREA1)
        guard = Mock(obj={'recognize': 'text', 'region': [-200, 10, 50, 50], 'expected_text': 'hit'})
        with patch('macroflow.services.guards.recognize_image_with_boxes', return_value=('hit', [])) as ocr:
            matched, _, _ = service._recognition(guard, np.zeros((100, 100, 3)), (0, 0))
        self.assertFalse(matched)
        ocr.assert_not_called()

    def test_long_text_stops_if_focus_moves_to_display_two_between_characters(self):
        player = self.player()
        player._activate_target = False
        foreground = [111]
        player._wait = lambda _ms: foreground.__setitem__(0, 222)
        with patch.object(wininput, 'get_display_device_name_for_window',
                          side_effect=lambda hwnd: DISPLAY1 if hwnd == 111 else r'\\.\DISPLAY2'), \
                patch('macroflow.execution.player.window.get_foreground_window_info',
                      side_effect=lambda: Mock(hwnd=foreground[0])), \
                patch('macroflow.execution.player.core.send_text') as text:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'text', 'text': 'AB', 'char_delay_ms': 10}, 111)
        text.assert_called_once_with('A', 0)

    def test_scroll_stops_if_the_cursor_leaves_display_one_between_steps(self):
        player = self.player()
        player._activate_target = False
        position = [(50, 50)]
        player._wait = lambda _ms: position.__setitem__(0, (-100, 50))
        with patch.object(wininput, 'get_display_rect', return_value=AREA1), \
                patch('macroflow.execution.player.window.get_cursor_pos', side_effect=lambda: position[0]), \
                patch('macroflow.execution.player.core.send_scroll') as scroll:
            with self.assertRaisesRegex(RuntimeError, '运行显示器'):
                player._execute_action({'type': 'scroll', 'dx': 0, 'dy': 2}, None)
        scroll.assert_called_once_with(0, 1)

    def test_workflow_global_guards_use_the_fixed_display_provider(self):
        playback = PlaybackService()
        workflow = Workflow(name='固定屏测试', steps=[{'kind': 'script', 'script': 'unused.json'}])
        with patch.object(workflow_service, 'GuardService') as factory:
            factory.return_value.register_workflow.side_effect = RuntimeError('stop after guard setup')
            with self.assertRaisesRegex(RuntimeError, 'stop after guard setup'):
                workflow_service.run_workflow(playback, workflow, hwnd=222, test_mode=True)
            provider = factory.call_args.kwargs['screen_provider']
        with patch.object(wininput, 'get_display_rect', return_value=AREA1):
            self.assertEqual(provider(), AREA1)
