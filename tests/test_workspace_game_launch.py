"""Workflow game launches and recovery stay in their private workspace."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import adventure_recovery as recovery_module, game_server
from macroflow.execution.background_policy import NoFocusError
from macroflow.input import game_window_focus
from tests.test_adventure_recovery import process


class WorkspaceGameLaunchTests(TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.directory = Path(temporary)
        self.micro_path = self.directory / 'MicroClient64' / 'MicroClient.exe'
        self.lobby_path = self.directory / 'Lobby' / 'AirLobbyPreloader.exe'
        self.launcher_path = self.directory / 'WDlauncher.exe'
        for path in (self.micro_path, self.lobby_path, self.launcher_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.directory / 'platform.ini').write_text('[platform]\nname=4399\n', encoding='utf-8')
        self.desktop = Mock(name='workspace-desktop')
        self.desktop.name = 'MacroFlowWorkspace-test'
        self.desktop.owns_process.side_effect = lambda p: p.pid in (71, 72, 73)
        self.session = SimpleNamespace(desktop=self.desktop)
        self.enterContext(patch('macroflow.execution.workspace_instance._session', self.session))
        self.client = process(71, 'MicroClient.exe', self.micro_path)
        self.client.ppid.return_value = 10
        self.client.cmdline.return_value = [str(self.micro_path)]
        self.client.parents.return_value = []
        self.launcher = process(72, 'WDlauncher.exe', self.launcher_path, self.client)
        self.launcher.cmdline.return_value = [str(self.launcher_path), '{"serverId":12}']
        self.lobby = process(73, 'AirLobbyPreloader.exe', self.lobby_path, self.launcher)
        self.client.children.return_value = [self.launcher, self.lobby]
        self.foreign = process(99, 'MicroClient.exe', self.micro_path)
        self.running = False
        self.foreign_running = False
        self.clock = 0
        self.desktop.start.side_effect = self.launch
        self.progress = []
        self.published = []
        self.enterContext(patch.object(recovery_module, 'named_processes', side_effect=self.processes))
        self.enterContext(patch.object(game_server, 'AdventureLoginCache')).return_value.configured_directory.return_value = self.directory
        self.enterContext(patch.object(game_server, 'microclient_launch_env', return_value={}))
        self.enterContext(patch.object(recovery_module, 'microclient_launch_env', return_value={}))
        self.enterContext(patch.object(game_server.psutil, 'Process', side_effect=lambda pid: {
            71: self.client, 72: self.launcher, 73: self.lobby, 99: self.foreign}[pid]))
        warning = Mock(pending=None, close_unqueued=False)
        warning.step.return_value = False
        self.enterContext(patch.object(game_server, 'ScalingWarningCloser', return_value=warning))
        self.create = self.enterContext(patch.object(recovery_module, 'BackgroundDesktop'))
        self.native = self.enterContext(patch.object(game_server, 'launch_on_user_desktop'))
        self.recovery_native = self.enterContext(patch.object(recovery_module, 'launch_on_user_desktop'))
        self.enterContext(patch.object(game_server, 'publish_game_binding', side_effect=lambda r: self.published.append(r.desktop)))
        game_window_focus.set_game_focus_protection(True)
        self.addCleanup(game_window_focus.set_game_focus_protection, False)

    def launch(self, *_args, **_kwargs):
        self.running = True
        self.launched = Mock(pid=71, **{'poll.return_value': None})
        return self.launched

    def wait(self, seconds):
        self.clock += seconds
        return self.clock < 2

    def processes(self, names):
        candidates = [(self.foreign, 'microclient.exe')] if self.foreign_running else []
        if self.running:
            candidates += [(self.client, 'microclient.exe'), (self.lobby, 'airlobbypreloader.exe')]
        return [p for p, name in candidates if name in names]

    def test_server_cold_launch_and_lobby_binding_use_the_same_workspace(self):
        game_server.enter_game_server(12, stopped=lambda: False, wait=self.wait,
                                      progress=self.progress.append)
        self.desktop.start.assert_called_once_with(
            [str(self.micro_path), game_server.resume_url(12)], cwd=str(self.micro_path.parent), env={})
        self.assertEqual(self.published, [self.desktop])
        self.launched.handle.Close.assert_called_once_with()
        self.native.assert_not_called()
        self.create.assert_not_called()
        self.desktop.close.assert_not_called()

    def test_existing_workspace_lobby_is_reused_and_foreign_process_is_ignored(self):
        self.running = True
        self.foreign_running = True
        game_server.enter_game_server(12, stopped=lambda: False, wait=self.wait,
                                      progress=self.progress.append)
        self.desktop.start.assert_not_called()
        self.assertEqual(self.published, [self.desktop])
        self.foreign.terminate.assert_not_called()
        self.desktop.close.assert_not_called()

    def test_foreign_single_instance_blocks_a_new_workspace_launch(self):
        self.foreign_running = True
        with self.assertRaisesRegex(NoFocusError, '私有桌面'):
            game_server.enter_game_server(12, stopped=lambda: False, wait=self.wait,
                                          progress=self.progress.append)
        self.desktop.start.assert_not_called()
        self.foreign.terminate.assert_not_called()
        self.assertEqual(self.published, [])

    def test_recovery_launch_respects_workspace_even_for_native_lobby_option(self):
        recovery = recovery_module.AdventureRecovery()
        recovery.configure(self.directory, 12)
        recovery.launch(Event(), RLock(), lobby_on_user_desktop=True)
        self.assertIs(recovery.desktop, self.desktop)
        self.desktop.start.assert_called_once()
        self.recovery_native.assert_not_called()
        self.create.assert_not_called()
        recovery.close()
        self.launched.handle.Close.assert_called_once_with()
        recovery.close()
        self.launched.handle.Close.assert_called_once_with()
        self.desktop.close.assert_not_called()
        self.client.terminate.assert_not_called()

    def test_binding_foreign_lobby_fails_before_publishing_or_closing(self):
        self.desktop.owns_process.side_effect = lambda p: p.pid == 71
        recovery = recovery_module.AdventureRecovery()
        with self.assertRaisesRegex(RuntimeError, '私有桌面'):
            recovery.bind(self.lobby.pid)
        self.assertIsNone(recovery.lobby)
        self.desktop.close.assert_not_called()
        self.create.open_for_process.assert_not_called()

    def test_rebinding_releases_the_finished_launch_handle_and_borrows_workspace(self):
        recovery = recovery_module.AdventureRecovery()
        launched = recovery.launched = Mock(**{'poll.return_value': 0})
        replacement = process(74, 'MicroClient.exe', self.micro_path)
        recovery._prepare_rebind(self.client, replacement, replacement)
        launched.handle.Close.assert_called_once_with()
        self.assertIs(recovery.desktop, self.desktop)
        self.assertIsNone(recovery.launched)
        self.desktop.close.assert_not_called()

    def test_relaunch_releases_the_previous_workspace_launch_handle(self):
        recovery = recovery_module.AdventureRecovery()
        recovery.configure(self.directory, 12)
        launched = recovery.launched = Mock(**{'poll.return_value': 0})
        recovery._launch(Event(), lobby_on_user_desktop=True)
        launched.handle.Close.assert_called_once_with()
        self.assertIs(recovery.launched, self.launched)
        self.desktop.close.assert_not_called()

    def test_foreign_process_is_rejected_before_restart_closes_anything(self):
        recovery = recovery_module.AdventureRecovery()
        recovery.configure(self.directory, 12)
        recovery.root, recovery.client, recovery.lobby = self.client, self.client, self.lobby
        recovery.root_exe = self.micro_path
        self.desktop.owns_process.side_effect = lambda p: p.pid == 71
        with patch.object(recovery, '_close_processes') as close:
            with self.assertRaisesRegex(RuntimeError, '私有桌面'):
                recovery.restart(Event(), RLock())
        close.assert_not_called()
        self.desktop.start.assert_not_called()

    def test_cancelled_workspace_launch_has_no_process_or_desktop_side_effect(self):
        recovery = recovery_module.AdventureRecovery()
        recovery.configure(self.directory, 12)
        stopped = Event()
        stopped.set()
        with self.assertRaises(InterruptedError):
            recovery.launch(stopped, RLock(), lobby_on_user_desktop=True)
        self.desktop.start.assert_not_called()
        self.desktop.close.assert_not_called()
