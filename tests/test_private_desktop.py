import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_desktop import BackgroundDesktop


class PrivateDesktopTests(unittest.TestCase):
    def setUp(self):
        from macroflow.services.private_desktop import PrivateDesktop

        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='private desktop '))
        self.executable = Path(directory) / 'Example App.EXE'
        self.executable.touch()
        self.native_handle = Mock()
        self.home = Mock()
        self.current = Mock()
        self.input_name = 'Default'
        self.handle, self.thread = Mock(), Mock()
        self.create = self.enterContext(patch('win32service.CreateDesktop', return_value=self.native_handle))
        self.enterContext(patch('win32service.GetProcessWindowStation'))
        def object_name(handle, _index):
            if handle is self.current:
                return self.input_name
            if handle is self.home:
                return 'Default'
            return 'WinSta0'
        self.enterContext(patch('win32service.GetUserObjectInformation', side_effect=object_name))
        self.enterContext(patch('win32service.OpenInputDesktop',
                                side_effect=lambda _flags, _inherit, access: self.current if access == 1 else self.home))
        self.companion = self.enterContext(patch('macroflow.services.private_desktop.WorkspaceCompanion')).return_value
        self.launch = self.enterContext(patch('win32process.CreateProcess', return_value=(self.handle, self.thread, 42, 43)))
        self.switch = self.enterContext(patch('macroflow.execution.adventure_desktop.switch_desktop'))
        self.switch.side_effect = self._switch_to
        self.enterContext(patch('macroflow.execution.adventure_desktop.input_desktop', return_value=self.home))
        self.enterContext(patch('macroflow.execution.adventure_desktop.set_thread_desktop', return_value=True))
        self.key = self.enterContext(patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False))
        self.desktop = PrivateDesktop()
        self.addCleanup(self.desktop.close)

    def _switch_to(self, handle):
        self.input_name = self.create.call_args.args[0] if handle is self.native_handle else 'Default'

    def test_adventure_display_reuses_plugin_desktop_and_leaves_it_owned_by_plugin(self):
        from macroflow.services.private_desktop import PrivateDesktop

        game = Mock(visible=False)
        plugin = Mock(private_desktop=True, running=True)
        plugin.toggle_game_desktop.side_effect = lambda *, expected_desktop, target_visible: setattr(
            expected_desktop, 'visible', target_visible)
        settings = PrivateDesktop(lambda: (plugin, game))

        self.assertTrue(settings.toggle())
        self.assertTrue(settings.visible)
        plugin.toggle_game_desktop.assert_called_once_with(expected_desktop=game, target_visible=True)
        self.assertFalse(settings.toggle())
        self.assertFalse(settings.visible)
        plugin.toggle_game_desktop.assert_called_with(expected_desktop=game, target_visible=False)

        game.visible = True  # The plugin can also show this desktop independently.
        self.assertTrue(settings.visible)
        settings.close()
        game.hide.assert_not_called()
        game.close.assert_not_called()
        self.create.assert_not_called()
        self.companion.ensure_ready.assert_not_called()

    def test_unready_adventure_does_not_open_an_unrelated_workspace(self):
        from macroflow.services.private_desktop import PrivateDesktop

        plugin = Mock(private_desktop=True, running=True)
        settings = PrivateDesktop(lambda: (plugin, None))
        with self.assertRaisesRegex(RuntimeError, '冒险私有桌面尚未就绪'):
            settings.toggle()
        plugin.toggle_game_desktop.assert_not_called()
        self.create.assert_not_called()

    def test_game_switch_failure_does_not_open_an_unrelated_workspace(self):
        from macroflow.services.private_desktop import PrivateDesktop

        game = Mock(visible=False)
        plugin = Mock(toggle_game_desktop=Mock(return_value='战斗端已退出'))
        settings = PrivateDesktop(lambda: (plugin, game))
        with self.assertRaisesRegex(RuntimeError, '战斗端已退出'):
            settings.toggle()
        self.create.assert_not_called()

    def test_visible_workspace_returns_home_even_if_game_becomes_ready(self):
        from macroflow.services.private_desktop import PrivateDesktop

        target = Mock(return_value=(None, None))
        settings = PrivateDesktop(target)
        self.addCleanup(settings.close)
        self.assertTrue(settings.toggle())
        plugin = Mock()
        target.return_value = plugin, Mock(visible=False)
        self.assertFalse(settings.toggle())
        self.switch.assert_called_with(self.home)
        plugin.toggle_game_desktop.assert_not_called()

    def test_hidden_launch_reuses_its_desktop_and_releases_process_handles(self):
        def create_on_worker(*_args):
            self.assertIsNot(threading.current_thread(), caller)
            return self.native_handle

        caller = threading.current_thread()
        self.create.side_effect = create_on_worker
        self.assertFalse(self.desktop.visible)
        self.assertFalse(self.desktop.hide())
        self.desktop.close()
        self.create.assert_not_called()

        self.assertEqual(self.desktop.launch_program(self.executable), 42)
        self.assertEqual(self.desktop.launch_program(str(self.executable)), 42)
        self.create.assert_called_once()
        name = self.create.call_args.args[0]
        self.assertTrue(name.startswith('MacroFlowWorkspace-'))
        for args in self.launch.call_args_list:
            program, command_line, _, _, inherits, _, env, cwd, startup = args.args
            self.assertEqual(program, str(self.executable))
            self.assertEqual(command_line, f'"{self.executable}"')
            self.assertFalse(inherits)
            self.assertIsNone(env)
            self.assertEqual(cwd, str(self.executable.parent))
            self.assertEqual(startup.lpDesktop, f'WinSta0\\{name}')
        self.assertEqual(self.handle.Close.call_count, 2)
        self.assertEqual(self.thread.Close.call_count, 2)
        self.native_handle.CloseDesktop.assert_not_called()
        self.switch.assert_not_called()
        self.desktop.close()
        self.native_handle.CloseDesktop.assert_called_once()
        self.handle.terminate.assert_not_called()

    def test_adventure_recovery_cannot_adopt_the_workspace(self):
        self.desktop.launch_program(self.executable)
        name = self.create.call_args.args[0]
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(123,)))
        with patch('win32service.GetThreadDesktop', return_value=Mock()), \
                patch('win32service.GetUserObjectInformation', return_value=name), \
                patch('win32service.OpenDesktop') as open_desktop:
            self.assertIsNone(BackgroundDesktop.open_for_process(process))
            with self.assertRaises(RuntimeError):
                BackgroundDesktop(name=name)
        open_desktop.assert_not_called()

    def test_toggle_reuses_the_desktop_and_close_returns_home_first(self):
        self.assertTrue(self.desktop.toggle())
        self.assertTrue(self.desktop.show())
        self.assertFalse(self.desktop.toggle())
        self.assertTrue(self.desktop.toggle())
        self.native_handle.CloseDesktop.side_effect = lambda: self.switch.assert_called_with(self.home)
        self.desktop.close()
        self.desktop.close()
        self.assertFalse(self.desktop.visible)
        self.assertEqual([args.args[0] for args in self.switch.call_args_list],
                         [self.native_handle, self.home, self.native_handle, self.home])
        self.create.assert_called_once()
        self.native_handle.CloseDesktop.assert_called_once()

    def test_workspace_ignores_held_f11_at_entry_and_returns_on_the_next_release(self):
        from macroflow.execution.adventure_desktop import VK_F7

        returned = threading.Event()
        self.key.side_effect = [True, True, False, True, True, False]
        def switch_and_return(handle):
            self._switch_to(handle)
            if handle is self.home:
                returned.set()
        self.switch.side_effect = switch_and_return
        self.desktop.show()
        self.assertTrue(returned.wait(timeout=2))
        self.desktop.close()
        self.assertEqual([args.args[0] for args in self.key.call_args_list], [VK_F7] * 6)
        self.assertEqual(self.switch.call_count, 2)

    def test_rejects_missing_non_executable_nonlocal_and_relative_paths(self):
        directory = self.executable.parent
        (directory / 'directory.exe').mkdir()
        (directory / 'script.cmd').touch()
        for path in ('', 'relative.exe', r'\\server\share\remote.exe',
                     directory / 'missing.exe', directory / 'directory.exe', directory / 'script.cmd'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.desktop.launch_program(path)
        with patch('win32file.GetDriveType', return_value=4), self.assertRaises(ValueError):
            self.desktop.launch_program(self.executable)
        self.create.assert_not_called()
        self.launch.assert_not_called()

    def test_accepts_extended_length_local_path(self):
        executable = '\\\\?\\' + str(self.executable)
        self.assertEqual(self.desktop.launch_program(executable), 42)
        self.assertEqual(self.launch.call_args.args[0], executable)

    def test_native_launch_failure_uses_no_fallback_and_allows_retry(self):
        import pywintypes

        self.launch.side_effect = [pywintypes.error(5, 'CreateProcess', 'denied'),
                                   (self.handle, self.thread, 42, 43)]
        with self.assertRaises(RuntimeError):
            self.desktop.launch_program(self.executable)
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(self.desktop.launch_program(self.executable), 42)
        self.create.assert_called_once()
        self.switch.assert_not_called()

    def test_workspace_attachment_opens_owned_handles_without_using_thread_handle(self):
        workspace, home = Mock(), Mock()
        with patch('win32service.OpenDesktop', side_effect=[workspace, home]) as open_desktop, \
                patch('win32service.GetThreadDesktop') as borrowed, \
                patch.object(BackgroundDesktop, 'workspace_visible', return_value=False):
            attached = BackgroundDesktop.open_workspace('MacroFlowWorkspace-existing', 'Default')
            self.assertIs(attached.handle, workspace)
            self.assertIs(attached.home, home)
            self.assertEqual([call.args[0] for call in open_desktop.call_args_list],
                             ['MacroFlowWorkspace-existing', 'Default'])
            attached.close()
        borrowed.assert_not_called()
        workspace.CloseDesktop.assert_called_once()
        home.CloseDesktop.assert_called_once()

    def test_actual_input_query_releases_handle_even_when_query_fails(self):
        self.desktop.launch_program(self.executable)
        self.current.CloseDesktop.reset_mock()
        with patch('win32service.GetUserObjectInformation', side_effect=OSError('denied')):
            with self.assertRaises(OSError):
                _ = self.desktop.visible
        self.current.CloseDesktop.assert_called_once()

    def test_return_failure_keeps_companion_and_desktop_for_retry(self):
        self.desktop.show()
        self.switch.side_effect = RuntimeError('return denied')
        with self.assertRaises(RuntimeError):
            self.desktop.close()
        self.companion.close.assert_not_called()
        self.native_handle.CloseDesktop.assert_not_called()
        self.switch.side_effect = self._switch_to
        self.desktop.close()

    def test_invalid_workspace_attachment_does_not_open_game_or_nested_desktop(self):
        for name, home in [('MacroFlowAdventure-other', 'Default'),
                           ('MacroFlowWorkspace-a', 'MacroFlowWorkspace-b'),
                           ('MacroFlowWorkspace-a', r'WinSta0\Default')]:
            with self.subTest(name=name, home=home), patch('win32service.OpenDesktop') as open_desktop:
                with self.assertRaises(ValueError):
                    BackgroundDesktop.open_workspace(name, home)
                open_desktop.assert_not_called()
