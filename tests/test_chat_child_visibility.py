"""Chat visibility belongs to its AIR child, not the maximized wrapper size."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil
import win32gui

from macroflow.execution.background_game_actions import _chat_panel_expanded


CHAT_PATH = 'E:/SSJJ-4399/chat/AirAloneChat.exe'
OTHER_CHAT_PATH = 'E:/OtherGame/chat/AirAloneChat.exe'


class ChatChildVisibilityTests(unittest.TestCase):
    def check_state(self, visible, *, width=1920, minimized=False,
                    path=CHAT_PATH, children=(6,), helpers=()):
        frame = ('image', (448, 45), 5, (448, 45, 1024, 650))
        recovery = SimpleNamespace(lobby=SimpleNamespace(pid=7), client=SimpleNamespace(pid=8),
                                   desktop=None, directory=Path('E:/SSJJ-4399'))
        info = {
            5: SimpleNamespace(class_name='ApolloRuntimeContentWindow',
                               window_rect=frame[3], client_size=(1024, 650)),
            9: SimpleNamespace(class_name='SSJJ_MainWnd', window_rect=(0, 0, width, 1080)),
            6: SimpleNamespace(class_name='ApolloRuntimeContentWindow', process_path=path),
            10: SimpleNamespace(class_name='ApolloRuntimeContentWindow', process_path=path),
        }

        def enumerate_children(hwnd, callback, data):
            if children is None:
                raise win32gui.error(1400, 'EnumChildWindows', 'Invalid window handle')
            for child in children:
                callback(child, data)

        with patch('macroflow.input.wininput.get_window_info', side_effect=info.get), \
                patch('macroflow.input.wininput.user32.GetAncestor', return_value=9), \
                patch('macroflow.execution.adventure_recovery._windows_for', return_value={5: 7, 9: 8}), \
                patch('macroflow.execution.background_game_actions.game_processes', return_value=helpers), \
                patch('win32gui.EnumChildWindows', side_effect=enumerate_children), \
                patch('win32gui.GetWindowLong', return_value=0x10000000 if visible else 0), \
                patch('macroflow.input.wininput.user32.IsIconic', return_value=minimized), \
                patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=False):
            return _chat_panel_expanded(frame, recovery)

    def test_hidden_chat_is_collapsed_even_with_a_maximized_wrapper(self):
        self.assertIs(self.check_state(False), False)

    def test_visible_chat_is_expanded_even_with_a_narrow_wrapper(self):
        self.assertIs(self.check_state(True, width=1080), True)

    def test_minimizing_or_hiding_parent_does_not_collapse_the_chat_child(self):
        self.assertIs(self.check_state(True, minimized=True), True)

    def test_absent_chat_child_and_helper_is_collapsed(self):
        self.assertIs(self.check_state(False, children=()), False)

    def test_absent_child_stays_unknown_while_this_installations_helper_is_running(self):
        helper = Mock(exe=Mock(return_value=CHAT_PATH))
        self.assertIsNone(self.check_state(False, children=(), helpers=(helper,)))

    def test_an_unattached_helper_from_another_installation_does_not_block(self):
        helper = Mock(exe=Mock(return_value=OTHER_CHAT_PATH))
        self.assertIs(self.check_state(False, children=(), helpers=(helper,)), False)

    def test_unknown_helper_or_air_child_identity_does_not_confirm_collapse(self):
        helper = Mock(exe=Mock(side_effect=psutil.AccessDenied(7)))
        self.assertIsNone(self.check_state(False, children=(), helpers=(helper,)))
        self.assertIsNone(self.check_state(False, path=''))
        self.assertIsNone(self.check_state(False, children=(11,)))

    def test_failed_child_enumeration_does_not_confirm_collapse(self):
        self.assertIsNone(self.check_state(False, children=None))

    def test_ambiguous_chat_children_are_unknown(self):
        self.assertIsNone(self.check_state(False, children=(6, 10)))

    def test_a_chat_process_from_a_different_installation_is_not_accepted(self):
        self.assertIsNone(self.check_state(False, path=OTHER_CHAT_PATH))
