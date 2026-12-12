"""Document the ordinary player's foreground contract without native effects."""
import unittest
from unittest.mock import patch

from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.base import get_playback_screen_rect


class PlayerDesktopContractTests(unittest.TestCase):
    def test_window_binding_uses_monitor_geometry_not_a_private_desktop_frame(self):
        rect = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
        with patch('macroflow.execution.player.base.get_monitor_rect_for_window', return_value=rect) as monitor:
            self.assertIs(get_playback_screen_rect(123), rect)
        monitor.assert_called_once_with(123)

    def test_bound_image_probe_still_uses_screen_template_capture(self):
        player = MacroPlayer()
        with patch.object(player, 'execution_region', return_value=(1, 2, 300, 200)), patch(
                'macroflow.execution.player.image.find_template', return_value=None) as find:
            self.assertFalse(player._probe_bound_recognition(
                {'recognize': 'image', 'template': 'test.png', 'region': [0, 0, 400, 300]},
                123)['matched'])
        self.assertEqual(find.call_args.args[2], (1, 2, 300, 200))
        self.assertNotIn('hwnd', find.call_args.kwargs)

    def test_disabling_activation_does_not_replace_system_key_input(self):
        player = MacroPlayer()
        player._activate_target = False
        with patch.object(player, '_validate_execution_display'), patch.object(
                player, '_ensure_foreground_for_input') as ensure, patch(
                'macroflow.execution.player.core.send_key') as send:
            player._execute_action({'type': 'key', 'vk': 65, 'down': True}, 123)
        ensure.assert_called_once_with(123)
        send.assert_called_once_with(65, True)
