"""Server entry keeps the native lobby separate from private adventure battles."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.execution import adventure_recovery, game_server
from macroflow.execution.background_policy import NoFocusError
from macroflow.input import game_window_focus


class ServerNoFocusTests(unittest.TestCase):
    def setUp(self):
        from tests.helpers.server_account import confirmed_account
        confirmed_account(self)
        game_window_focus.set_game_focus_protection(True)
        self.addCleanup(game_window_focus.set_game_focus_protection, False)
        self.directory = Path('E:/game').resolve()
        self.executable = self.directory / 'MicroClient64' / 'MicroClient.exe'
        self.recovery = game_server.AdventureRecovery()
        self.recovery.directory = self.directory
        self.recovery.client_entry = self.executable
        self.recovery.platform_supported = True
        self.recovery.server_id = 12
        self.client = Mock(pid=71, **{
            'exe.return_value': str(self.executable), 'name.return_value': 'MicroClient.exe',
            'is_running.return_value': True, 'create_time.return_value': 1000.,
            'children.return_value': [], 'parents.return_value': [],
        })
        self.lobby = Mock(pid=73, **{
            'exe.return_value': str(self.directory / 'Lobby' / 'AirLobbyPreloader.exe'),
            'is_running.return_value': True, 'create_time.return_value': 1001.,
        })
        self.warning = Mock(pending=None, close_unqueued=False)
        self.warning.step.return_value = False
        self.now = 0.
        self.stopped = False
        self.existing = False
        self.progress = []
        self.published = []
        self.native = self.enterContext(patch.object(game_server, 'launch_on_user_desktop',
            return_value=Mock(pid=71, **{'poll.return_value': None})))
        self.create = self.enterContext(patch.object(adventure_recovery, 'BackgroundDesktop'))
        self.enterContext(patch.object(game_server, 'AdventureRecovery', return_value=self.recovery))
        self.enterContext(patch.object(self.recovery, 'configure'))
        self.enterContext(patch.object(self.recovery, '_close_processes'))
        self.enterContext(patch.object(self.recovery, 'bind', side_effect=self.bind))
        self.enterContext(patch.object(game_server, 'AdventureLoginCache'))
        self.enterContext(patch.object(game_server, 'microclient_launch_env',
                                     return_value={'SSJJ_PLATFORM': '4399'}))
        self.enterContext(patch.object(game_server, 'ScalingWarningCloser', return_value=self.warning))
        self.enterContext(patch.object(game_server, 'game_processes', side_effect=self.processes))
        self.enterContext(patch.object(game_server, '_starting_client', side_effect=lambda _:
                                     self.client if self.existing or self.native.called else None))
        self.enterContext(patch.object(game_server.psutil, 'Process', return_value=self.client))
        self.enterContext(patch.object(game_server.time, 'monotonic', side_effect=lambda: self.now))
        self.enterContext(patch.object(game_server, 'publish_game_binding',
                                     side_effect=lambda recovery: self.published.append(recovery.desktop)))

    def bind(self, *_args, **_kwargs):
        self.recovery.client = self.client
        self.recovery.lobby = self.lobby

    def processes(self, names):
        if not self.existing and not self.native.called:
            return []
        return [process for process, name in (
            (self.client, 'microclient.exe'), (self.lobby, 'airlobbypreloader.exe'),
        ) if name in names]

    def wait(self, seconds):
        self.now += seconds
        return not self.stopped and self.now < 2

    def run_server(self):
        game_server.enter_game_server(12, stopped=lambda: self.stopped, wait=self.wait,
                                      progress=self.progress.append)

    def test_protected_cold_launch_uses_native_desktop_once_and_publishes_native_lobby(self):
        self.run_server()
        self.native.assert_called_once_with(
            [str(self.executable), game_server.resume_url(12)],
            cwd=str(self.executable.parent), env={'SSJJ_PLATFORM': '4399'},
        )
        self.create.assert_not_called()
        self.assertEqual(self.published, [None])
        self.assertTrue(any('原生桌面后台发起' in message for message in self.progress))
        self.assertTrue(any('继续工作流' in message for message in self.progress))
        self.assertTrue(all(call.args[1] is None for call in self.warning.step.call_args_list))
        self.recovery._close_processes.assert_not_called()

    def test_unprotected_cold_launch_also_uses_native_desktop(self):
        game_window_focus.set_game_focus_protection(False)
        self.run_server()
        self.native.assert_called_once()
        self.create.assert_not_called()
        self.assertEqual(self.published, [None])

    def test_failed_protected_native_launch_stops_without_another_launch_or_migration(self):
        self.native.side_effect = OSError('start denied')
        with self.assertRaisesRegex(NoFocusError, '启动游戏失败'):
            self.run_server()
        self.native.assert_called_once()
        self.create.assert_not_called()
        self.recovery._close_processes.assert_not_called()
        self.assertEqual(self.published, [])

    def test_stop_before_launch_prevents_process_creation(self):
        def environment(_directory):
            self.stopped = True
            return {}

        self.enterContext(patch.object(game_server, 'microclient_launch_env', side_effect=environment))
        self.run_server()
        self.native.assert_not_called()
        self.create.assert_not_called()
        self.assertEqual(self.published, [])

    def test_existing_native_lobby_is_reused_without_relaunch(self):
        self.existing = True
        self.run_server()
        self.native.assert_not_called()
        self.create.assert_not_called()
        self.assertEqual(self.published, [None])

    def test_protected_former_private_lobby_stops_without_closing_the_game(self):
        self.existing = True
        previous = self.recovery.desktop = Mock()
        with self.assertRaisesRegex(NoFocusError, '请结束该游戏实例后重新选服'):
            self.run_server()
        self.native.assert_not_called()
        self.create.assert_not_called()
        self.assertEqual(self.published, [])
        self.recovery._close_processes.assert_not_called()
        previous.show.assert_not_called()
        previous.close.assert_called_once_with()

    def test_real_lobby_binding_confirms_and_publishes_native_desktop(self):
        launcher = Mock(pid=72, **{
            'exe.return_value': str(self.directory / 'WDlauncher.exe'),
            'name.return_value': 'WDlauncher.exe', 'parent.return_value': self.client,
            'cmdline.return_value': ['WDlauncher.exe', '{"serverId":12}'],
        })
        self.client.parent.return_value = None
        self.lobby.name.return_value = 'AirLobbyPreloader.exe'
        self.lobby.parent.return_value = launcher
        self.recovery.bind.side_effect = lambda *args, **kwargs: type(self.recovery).bind(
            self.recovery, *args, **kwargs)
        self.enterContext(patch.object(game_server.psutil, 'Process',
                                     side_effect=lambda pid: {71: self.client, 73: self.lobby}[pid]))
        config = self.enterContext(patch.object(adventure_recovery.configparser, 'ConfigParser'))
        config.return_value.get.return_value = '4399'
        self.create.open_for_process.return_value = None
        self.run_server()
        self.create.open_for_process.assert_called_once_with(self.lobby)
        self.native.assert_called_once()
        self.assertEqual(self.published, [None])
        self.recovery._close_processes.assert_not_called()


if __name__ == '__main__':
    unittest.main()
