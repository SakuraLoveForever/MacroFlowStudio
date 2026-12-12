"""Recover existing private desktop handles without moving or starting a game."""
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_desktop import BackgroundDesktop
from tests import test_adventure_recovery as recovery_tests


class DesktopReuseTests(unittest.TestCase):
    def test_open_existing_private_desktop_keeps_borrowed_handles_unclosed(self):
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
        borrowed, owned = Mock(), Mock()
        name = 'MacroFlowAdventure-existing'
        with patch('win32service.GetThreadDesktop', return_value=borrowed), \
                patch('win32service.GetUserObjectInformation', side_effect=[name, 'WinSta0']), \
                patch('win32service.GetProcessWindowStation'), \
                patch('win32service.OpenDesktop', return_value=owned) as open_desktop, \
                patch('win32service.CreateDesktop') as create, \
                patch('win32process.CreateProcess') as launch, \
                patch('macroflow.execution.adventure_desktop.switch_desktop') as switch:
            desktop = BackgroundDesktop.open_for_process(process)
            self.assertIs(desktop.handle, owned)
            self.assertEqual(desktop.name, name)
            desktop.close()
        open_desktop.assert_called_once()
        self.assertEqual(open_desktop.call_args.args[:3], (name, 0, False))
        borrowed.Detach.assert_called_once()
        borrowed.CloseDesktop.assert_not_called()
        owned.CloseDesktop.assert_called_once()
        create.assert_not_called()
        launch.assert_not_called()
        switch.assert_not_called()

    def test_normal_and_foreign_desktops_are_never_opened_or_created(self):
        for name in ('Default', 'OtherApp-Private'):
            with self.subTest(name=name):
                process = Mock()
                self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
                with patch('win32service.GetThreadDesktop', return_value=Mock()), \
                        patch('win32service.GetUserObjectInformation', return_value=name), \
                        patch('win32service.OpenDesktop') as open_desktop, \
                        patch('win32service.CreateDesktop') as create:
                    self.assertIsNone(BackgroundDesktop.open_for_process(process))
                open_desktop.assert_not_called()
                create.assert_not_called()

    def test_ambiguous_private_desktops_are_rejected(self):
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1, 2)))
        with patch('win32service.GetThreadDesktop', side_effect=[Mock(), Mock()]), \
                patch('win32service.GetUserObjectInformation', side_effect=[
                    'MacroFlowAdventure-first', 'MacroFlowAdventure-second']), \
                patch('win32service.OpenDesktop') as open_desktop:
            with self.assertRaisesRegex(RuntimeError, '多个'):
                BackgroundDesktop.open_for_process(process)
        open_desktop.assert_not_called()

    def test_open_failure_never_creates_a_replacement_desktop(self):
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
        with patch('win32service.GetThreadDesktop', return_value=Mock()), \
                patch('win32service.GetUserObjectInformation', side_effect=[
                    'MacroFlowAdventure-existing', 'WinSta0']), \
                patch('win32service.GetProcessWindowStation'), \
                patch('win32service.OpenDesktop', side_effect=OSError('denied')), \
                patch('win32service.CreateDesktop') as create:
            with self.assertRaisesRegex(RuntimeError, '打开已有'):
                BackgroundDesktop.open_for_process(process)
        create.assert_not_called()

    def test_process_ending_while_opening_releases_the_new_handle(self):
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
        process.is_running.side_effect = [True, False]
        borrowed, owned = Mock(), Mock()
        with patch('win32service.GetThreadDesktop', return_value=borrowed), \
                patch('win32service.GetUserObjectInformation', side_effect=[
                    'MacroFlowAdventure-existing', 'WinSta0']), \
                patch('win32service.GetProcessWindowStation'), \
                patch('win32service.OpenDesktop', return_value=owned):
            with self.assertRaisesRegex(RuntimeError, '进程已退出'):
                BackgroundDesktop.open_for_process(process)
        owned.CloseDesktop.assert_called_once()
        borrowed.CloseDesktop.assert_not_called()

    def test_unreadable_desktop_cannot_silently_fall_back_to_normal_desktop(self):
        import pywintypes
        process = Mock()
        self.enterContext(patch('macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
        with patch('win32service.GetThreadDesktop', side_effect=pywintypes.error(5, '', 'denied')), \
                patch('win32service.OpenDesktop') as open_desktop:
            with self.assertRaisesRegex(RuntimeError, '无法确认'):
                BackgroundDesktop.open_for_process(process)
        open_desktop.assert_not_called()

    def test_lobby_bind_recovers_private_desktop_and_close_preserves_game_processes(self):
        helper = recovery_tests.AdventureRecoveryTests()
        self.addCleanup(helper.doCleanups)
        recovery, root, client, lobby, *_ = helper.fixture()
        recovery.desktop = None
        desktop = Mock()
        with patch('macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process',
                   return_value=desktop, create=True) as discover, \
                patch('psutil.Process', return_value=lobby):
            recovery.bind(lobby.pid)
        self.assertIs(recovery.desktop, desktop)
        discover.assert_called_once_with(lobby)
        with patch.object(recovery, '_close_processes') as close_processes:
            recovery.close()
        desktop.close.assert_called_once()
        close_processes.assert_not_called()
        root.terminate.assert_not_called()
        client.terminate.assert_not_called()

    def test_starting_client_bind_recovers_its_existing_private_desktop(self):
        helper = recovery_tests.AdventureRecoveryTests()
        self.addCleanup(helper.doCleanups)
        recovery, _root, client, *_ = helper.fixture()
        recovery.desktop = None
        desktop = Mock()
        with patch('macroflow.execution.adventure_recovery.BackgroundDesktop.open_for_process',
                   return_value=desktop) as discover, \
                patch.object(recovery, 'starting_clients', return_value=[client]):
            recovery.bind_starting_client(client)
        self.assertIs(recovery.desktop, desktop)
        discover.assert_called_once_with(client)

    def test_server_entry_releases_borrowed_desktop_after_reuse_or_error(self):
        from macroflow.execution import game_server

        directory = Path('C:/game')
        client_path = directory / 'MicroClient64' / 'MicroClient.exe'
        client = Mock(pid=16, **{'exe.return_value': str(client_path), 'ppid.return_value': 8,
                                 'cmdline.return_value': [str(client_path)], 'is_running.return_value': True,
                                 'create_time.return_value': 1000, 'children.return_value': [],
                                 'parents.return_value': []})
        lobby = Mock(pid=17, **{'exe.return_value': str(directory / 'Lobby' / 'AirLobbyPreloader.exe'),
                                'is_running.return_value': True, 'create_time.return_value': 1001})

        def processes(names):
            return [process for process, name in ((client, 'microclient.exe'), (lobby, 'airlobbypreloader.exe'))
                    if name in names]

        for server, ready in ((1, False), (1, True), (12, False), (12, True)):
            desktop = Mock()
            instance = game_server.AdventureRecovery()
            instance.directory, instance.client_entry = directory, client_path
            instance.client, instance.lobby = client, lobby
            instance.platform_supported, instance.server_id = True, server
            progress = Mock()
            with (self.subTest(server=server, ready=ready),
                  patch.object(game_server, 'game_processes', side_effect=processes),
                  patch.object(game_server, 'AdventureLoginCache'),
                  patch.object(game_server, 'AdventureRecovery', return_value=instance),
                  patch.object(game_server._LobbyAccountConfirmation, 'ready', return_value=ready) as confirmed,
                  patch.object(game_server, 'game_focus_protection_enabled', return_value=False),
                  patch.object(game_server.ScalingWarningCloser, 'step', return_value=False),
                  patch.object(instance, 'configure'),
                  patch.object(instance, 'bind', side_effect=lambda *a, **kw: setattr(instance, 'desktop', desktop))):
                game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                              progress=progress)
            desktop.close.assert_called_once()
            self.assertEqual(any('继续工作流' in call.args[0] for call in progress.call_args_list), server == 1 and ready)
            if server == 1:
                confirmed.assert_called_once_with(lobby)
            else:
                confirmed.assert_not_called()

    def test_background_action_releases_borrowed_desktop_on_bind_failure(self):
        from macroflow.execution.background_game_actions import run_background_game_action
        with patch('macroflow.execution.background_game_actions.game_processes', return_value=[Mock(pid=17)]), \
                patch('macroflow.execution.background_game_actions.AdventureRecovery') as recovery:
            recovery.return_value.bind.side_effect = RuntimeError('bind failed')
            with self.assertRaisesRegex(RuntimeError, 'bind failed'):
                run_background_game_action('lobby_adventure_open', stopped=lambda: False,
                                           wait=lambda _: True, progress=Mock())
        recovery.return_value.close.assert_called_once()

    def test_reward_cleanup_releases_borrowed_desktop_on_bind_failure(self):
        from macroflow.execution.reward_popup_cleanup import close_reward_popups
        with patch('macroflow.execution.reward_popup_cleanup.AdventureRecovery') as recovery:
            recovery.return_value.bind.side_effect = RuntimeError('bind failed')
            with self.assertRaisesRegex(RuntimeError, 'bind failed'):
                close_reward_popups(17, threading.Event())
        recovery.return_value.close.assert_called_once()

    def test_reward_cleanup_releases_borrowed_desktop_after_clear_confirmation(self):
        from macroflow.execution import reward_popup_cleanup as cleanup
        token = threading.Event()
        with patch.object(cleanup, 'AdventureRecovery') as recovery, \
                patch.object(cleanup, 'AdventureEntry') as entry, \
                patch.object(cleanup, 'equipment_panel_visible', return_value=False), \
                patch.object(cleanup, 'common_panel_visible', return_value=False), \
                patch.object(cleanup, 'gift_panel_visible', return_value=False), \
                patch.object(token, 'wait', return_value=False):
            entry.return_value._capture.return_value = (Mock(), (0, 0), 5, (0, 0, 1024, 650))
            self.assertEqual(cleanup.close_reward_popups(17, token), 0)
        recovery.return_value.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
