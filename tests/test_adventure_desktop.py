import threading
import unittest
from unittest.mock import Mock, call, patch

import win32con

from macroflow.execution.adventure_desktop import (
    BackgroundDesktop, BackgroundProcess, launch_on_user_desktop,
)


class BackgroundDesktopTests(unittest.TestCase):
    def setUp(self):
        self.panel_factory = self.enterContext(patch(
            'macroflow.execution.adventure_desktop.AdventureReturnPanel', create=True))
        self.panel = self.panel_factory.return_value
        self.panel.poll_return.return_value = False
        self.register = self.enterContext(patch('win32gui.RegisterHotKey'))
        self.unregister = self.enterContext(patch('win32gui.UnregisterHotKey'))
        self.messages = self.enterContext(patch('win32gui.PeekMessage', return_value=(False, None)))

    def test_foreign_desktop_and_unconnected_worker_threads_are_not_owned(self):
        import pywintypes
        desktop = object.__new__(BackgroundDesktop)
        desktop.name = 'MacroFlowAdventure-test'
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1, 2)))
        handle = Mock()
        with patch('win32service.GetThreadDesktop', side_effect=[handle, pywintypes.error(18, 'GetThreadDesktop', 'no desktop')]), \
                patch('win32service.GetUserObjectInformation', return_value='Default'):
            self.assertFalse(desktop.owns_process(process))
        handle.Detach.assert_called_once()

    def test_native_start_targets_private_desktop_and_never_inherits_handles(self):
        desktop = object.__new__(BackgroundDesktop)
        desktop.name, desktop.station, desktop.handle = 'MacroFlowAdventure-test', 'WinSta0', Mock()
        desktop._lock = threading.RLock()
        desktop._launched_roots = {}
        process, thread = Mock(), Mock()
        with patch('win32process.CreateProcess', return_value=(process, thread, 77, 88)) as create, \
                patch('psutil.Process', return_value=Mock(pid=77)), \
                patch.object(BackgroundProcess, 'poll', return_value=None):
            launched = desktop.start(['E:/My Game/MicroClient.exe', 'https://my.4399.com/yxssjj/wd?atonce=12'],
                                     cwd='E:/My Game', env={'SSJJ_PLATFORM': '4399'})
        args = create.call_args.args
        self.assertEqual(args[0], 'E:/My Game/MicroClient.exe')
        self.assertIn('"E:/My Game/MicroClient.exe"', args[1])
        self.assertFalse(args[4])
        self.assertEqual(args[6], {'SSJJ_PLATFORM': '4399'})
        self.assertEqual(args[7], 'E:/My Game')
        self.assertEqual(args[8].lpDesktop, 'WinSta0\\MacroFlowAdventure-test')
        thread.Close.assert_called_once()
        self.assertEqual(launched.pid, 77)

    def test_normal_desktop_launch_keeps_the_window_visible_without_activating_it(self):
        process, thread = Mock(), Mock()
        with patch('win32process.CreateProcess', return_value=(process, thread, 77, 88)) as create:
            launched = launch_on_user_desktop(['E:/My Game/MicroClient.exe'], cwd='E:/My Game',
                                              env={'SSJJ_PLATFORM': '4399'})
        args = create.call_args.args
        self.assertEqual(args[8].lpDesktop, 'WinSta0\\Default')
        self.assertEqual(args[8].wShowWindow, 4)
        self.assertEqual(args[6], {'SSJJ_PLATFORM': '4399'})
        thread.Close.assert_called_once()
        self.assertEqual(launched.pid, 77)

    def test_create_failure_does_not_start_any_process_or_switch_desktops(self):
        with patch('win32service.CreateDesktop', side_effect=OSError('denied')), \
                patch('win32process.CreateProcess') as create, \
                self.assertRaisesRegex(RuntimeError, '后台桌面'):
            BackgroundDesktop()
        create.assert_not_called()

    def test_close_releases_desktop_handle_once(self):
        desktop = self.desktop()
        handle = desktop.handle
        desktop.close()
        desktop.close()
        handle.CloseDesktop.assert_called_once()

    def desktop(self):
        desktop = object.__new__(BackgroundDesktop)
        desktop.name = 'MacroFlowAdventure-test'
        desktop.handle = Mock()
        desktop.home = None
        desktop.visible = False
        desktop.shown_at = 0.0
        desktop.f12_requested = False
        desktop.closing = False
        desktop._watch = None
        desktop._lock = threading.RLock()
        desktop._launched_roots = {}
        desktop._workspace = False
        desktop._switch_complete = threading.Event()
        desktop._switch_complete.set()
        return desktop

    def test_show_switches_to_game_desktop_and_hide_returns_to_the_original_one(self):
        desktop = self.desktop()
        with patch.object(BackgroundDesktop, '_watch_keys', lambda view: view._ready.set()), \
                patch('macroflow.execution.adventure_desktop.input_desktop', return_value=7), \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch:
            desktop.show()
            self.assertTrue(desktop.visible)
            switch.assert_called_once_with(desktop.handle)
            desktop.hide()
        self.assertFalse(desktop.visible)
        self.assertEqual(switch.call_args_list[-1].args, (7,))

    def test_show_refuses_to_switch_when_keys_cannot_be_watched_on_that_desktop(self):
        desktop = self.desktop()
        with patch('macroflow.execution.adventure_desktop.threading.Thread'), \
                patch('macroflow.execution.adventure_desktop.threading.Event') as event, \
                patch('macroflow.execution.adventure_desktop.input_desktop', return_value=7), \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch, \
                self.assertRaisesRegex(RuntimeError, '按键'):
            event.return_value.wait.return_value = False
            desktop.show()
        switch.assert_not_called()
        self.assertFalse(desktop.visible)

    def test_return_button_switches_only_the_display_and_releases_the_panel(self):
        desktop = self.desktop()
        home = Mock()
        self.panel.poll_return.return_value = True
        with (patch('macroflow.execution.adventure_desktop.input_desktop', return_value=home),
              patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              patch('macroflow.execution.adventure_desktop.desktop_key_down') as keys,
              patch('macroflow.execution.adventure_desktop.time.monotonic', return_value=100.0)):
            desktop.show()
            try:
                desktop._watch.join(timeout=0.5)
                self.assertFalse(desktop._watch.is_alive())
                self.assertEqual([call.args[0] for call in switch.call_args_list], [desktop.handle, home])
                self.assertFalse(desktop.visible)
                self.assertFalse(desktop.closing)
                self.assertFalse(desktop.f12_requested)
                keys.assert_not_called()
                self.panel.close.assert_called_once()
            finally:
                desktop.close()

    def test_panel_creation_failure_leaves_the_native_desktop_visible(self):
        desktop = self.desktop()
        self.panel_factory.side_effect = OSError('could not create the button')
        with (patch('macroflow.execution.adventure_desktop.input_desktop') as input_desktop,
              patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              self.assertRaisesRegex(RuntimeError, '返回按钮')):
            desktop.show()
        desktop._watch.join(timeout=0.5)
        switch.assert_not_called()
        input_desktop.assert_not_called()
        self.assertFalse(desktop.visible)

    def test_shows_return_panel_only_after_the_desktop_switch(self):
        desktop = self.desktop()
        native = Mock()
        operations = Mock()
        rendered = threading.Event()
        operations.attach_mock(self.register, 'register')
        operations.attach_mock(self.panel.poll_return, 'update_panel')
        self.panel.poll_return.side_effect = rendered.set
        with (patch('macroflow.execution.adventure_desktop.input_desktop', return_value=native),
              patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False)):
            operations.attach_mock(switch, 'switch')
            desktop.show()
            try:
                self.assertTrue(rendered.wait(0.5))
                self.register.assert_called_once()
                self.assertEqual(operations.mock_calls[:3], [
                    call.register(0, self.register.call_args.args[1], win32con.MOD_NOREPEAT, win32con.VK_F7),
                    call.switch(desktop.handle),
                    call.update_panel(),
                ])
            finally:
                desktop.close()
            self.unregister.assert_called_once_with(0, self.register.call_args.args[1])

    def test_queued_return_shortcut_works_before_touching_the_missing_panel(self):
        desktop = self.desktop()
        native = Mock()
        sent_message = (11, win32con.WM_PAINT, 0, 0, 100, (0, 0))
        self.panel.poll_return.side_effect = OSError('return button window no longer exists')

        def message(*_args):
            self.messages.side_effect = None
            self.messages.return_value = (True, (0, win32con.WM_HOTKEY, self.register.call_args.args[1],
                                                 win32con.VK_F7 << 16, 100, (0, 0)))
            return True, sent_message

        self.messages.side_effect = message
        with (patch('macroflow.execution.adventure_desktop.input_desktop', return_value=native),
              patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False) as keys,
              patch('macroflow.execution.adventure_desktop.time.monotonic', return_value=100.0),
              patch('win32gui.TranslateMessage'), patch('win32gui.DispatchMessage') as dispatch):
            desktop.show()
            try:
                desktop._watch.join(timeout=0.5)
                self.assertFalse(desktop._watch.is_alive())
                self.assertEqual(switch.call_args_list, [call(desktop.handle), call(native)])
                self.assertFalse(desktop.f12_requested)
                self.panel.poll_return.assert_not_called()
                keys.assert_called_once_with(win32con.VK_F7)
                dispatch.assert_called_once_with(sent_message)
                self.unregister.assert_called_once_with(0, self.register.call_args.args[1])
            finally:
                desktop.close()

    def test_shortcut_registration_failure_keeps_the_native_desktop(self):
        desktop = self.desktop()
        self.register.side_effect = OSError('shortcut already registered')
        with (patch('macroflow.execution.adventure_desktop.input_desktop', return_value=Mock()),
              patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False)):
            try:
                with self.assertRaisesRegex(RuntimeError, 'F7'):
                    desktop.show()
                switch.assert_not_called()
                self.unregister.assert_not_called()
            finally:
                desktop.close()

    def test_workspace_hotkeys_do_not_start_the_adventure_panel(self):
        desktop = self.desktop()
        desktop._workspace = True
        desktop._ready = threading.Event()
        with patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True):
            desktop._watch_keys()
        self.assertTrue(desktop._ready.is_set())
        self.panel_factory.assert_not_called()
        self.register.assert_not_called()

    def test_slow_desktop_switch_keeps_emergency_key_listener_alive(self):
        desktop = self.desktop()

        def switch(handle):
            if handle is desktop.handle:
                desktop._watch.join(timeout=0.15)
                self.assertTrue(desktop._watch.is_alive(), 'listener exited before desktop became visible')

        try:
            with patch('macroflow.execution.adventure_desktop.input_desktop', return_value=7), \
                    patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True), \
                    patch('macroflow.execution.adventure_desktop.switch_desktop', side_effect=switch), \
                    patch('macroflow.execution.adventure_desktop.desktop_key_down', side_effect=lambda vk: vk == 0x7B):
                desktop.show()
                desktop.shown_at = 0
                desktop._watch.join(timeout=1)
                self.assertTrue(desktop.f12_requested)
                self.assertFalse(desktop.visible)
        finally:
            desktop.closing = True
            if desktop._watch is not None:
                desktop._watch.join(timeout=1)

    def test_failed_desktop_switch_releases_listener_without_polling_keys(self):
        desktop = self.desktop()
        with patch('macroflow.execution.adventure_desktop.input_desktop', return_value=7), \
                patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True), \
                patch('macroflow.execution.adventure_desktop.switch_desktop', side_effect=RuntimeError('switch failed')), \
                patch('macroflow.execution.adventure_desktop.desktop_key_down') as key:
            with self.assertRaisesRegex(RuntimeError, 'switch failed'):
                desktop.show()
            desktop._watch.join(timeout=1)
        self.assertFalse(desktop._watch.is_alive())
        self.assertFalse(desktop.visible)
        key.assert_not_called()
        self.panel.close.assert_called_once()
        self.unregister.assert_called_once()
        self.unregister.assert_called_with(0, self.register.call_args.args[1])

    def test_close_returns_to_the_original_desktop_before_releasing_handles(self):
        desktop = self.desktop()
        home = Mock()
        with patch.object(BackgroundDesktop, '_watch_keys', lambda view: view._ready.set()), \
                patch('macroflow.execution.adventure_desktop.input_desktop', return_value=home), \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch:
            desktop.show()
            desktop.close()
        self.assertEqual(switch.call_args_list[-1].args, (home,))
        home.CloseDesktop.assert_called_once()
        self.assertFalse(desktop.visible)

    def test_close_keeps_desktop_available_if_return_fails(self):
        desktop = self.desktop()
        handle = desktop.handle
        home = Mock()
        with patch.object(BackgroundDesktop, '_watch_keys', lambda view: view._ready.set()), \
                patch('macroflow.execution.adventure_desktop.input_desktop', return_value=home), \
                patch('macroflow.execution.adventure_desktop.switch_desktop',
                      side_effect=[None, RuntimeError('return failed'), None]):
            desktop.show()
            with self.assertRaisesRegex(RuntimeError, 'return failed'):
                desktop.close()
            self.assertTrue(desktop.visible)
            self.assertFalse(desktop.closing)
            handle.CloseDesktop.assert_not_called()
            home.CloseDesktop.assert_not_called()
            desktop.close()
        handle.CloseDesktop.assert_called_once()
        home.CloseDesktop.assert_called_once()

    def test_f7_listener_survives_a_failed_return(self):
        desktop = self.desktop()
        home = Mock()
        self.messages.side_effect = lambda *_: (True, (0, win32con.WM_HOTKEY,
                                                       self.register.call_args.args[1], 0, 100, (0, 0)))
        with patch('macroflow.execution.adventure_desktop.input_desktop', return_value=home), \
                patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True), \
                patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False), \
                patch('macroflow.execution.adventure_desktop.switch_desktop',
                      side_effect=[None, RuntimeError('return failed'), None]) as switch:
            desktop.show()
            try:
                desktop.shown_at = 0
                desktop._watch.join(timeout=1)
                self.assertFalse(desktop.visible)
                self.assertEqual([args.args[0] for args in switch.call_args_list], [desktop.handle, home, home])
            finally:
                desktop.close()

    def test_show_after_hide_captures_the_current_home(self):
        desktop = self.desktop()
        handle = desktop.handle
        first_home, second_home = Mock(), Mock()
        with patch.object(BackgroundDesktop, '_watch_keys', lambda view: view._ready.set()), \
                patch('macroflow.execution.adventure_desktop.input_desktop', side_effect=[first_home, second_home]), \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch:
            desktop.show()
            desktop.hide()
            desktop.show()
            desktop.close()
        self.assertEqual([args.args[0] for args in switch.call_args_list],
                         [handle, first_home, handle, second_home])
        first_home.CloseDesktop.assert_called_once()
        second_home.CloseDesktop.assert_called_once()

    def test_process_poll_uses_retained_handle_not_reused_pid(self):
        process = BackgroundProcess(Mock(), 77)
        with patch('win32event.WaitForSingleObject', return_value=258):
            self.assertIsNone(process.poll())
        with patch('win32event.WaitForSingleObject', return_value=0), \
                patch('win32process.GetExitCodeProcess', return_value=3):
            self.assertEqual(process.poll(), 3)

    def test_f7_returns_on_release_and_services_other_controls_while_held(self):
        desktop = self.desktop()
        native = desktop.home = Mock()
        desktop.visible = True
        desktop._ready = Mock()
        operations = Mock()
        operations.attach_mock(self.panel.poll_return, 'poll_panel')

        def post_f7(*_args):
            self.messages.side_effect = None
            return True, (0, win32con.WM_HOTKEY, self.register.call_args.args[1], win32con.VK_F7 << 16, 100, (0, 0))

        self.messages.side_effect = post_f7
        with (patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True),
              patch('macroflow.execution.adventure_desktop.desktop_key_down',
                    side_effect=[True, False, False]) as key,
              patch('macroflow.execution.adventure_desktop.switch_desktop') as switch,
              patch('macroflow.execution.adventure_desktop.time.sleep'),
              patch('macroflow.execution.adventure_desktop.time.monotonic', return_value=100)):
            operations.attach_mock(key, 'key_down')
            operations.attach_mock(switch, 'switch')
            desktop._watch_keys()
        self.assertEqual(operations.mock_calls, [
            call.key_down(win32con.VK_F7), call.poll_panel(),
            call.key_down(win32con.VK_F12),
            call.key_down(win32con.VK_F7), call.switch(native),
        ])
