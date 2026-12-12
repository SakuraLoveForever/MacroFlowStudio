"""Adventure process scans tolerate shared psutil cache mutation and process exit."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import psutil

from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_recovery import AdventureRecovery, game_processes, minimize_game_windows
from macroflow.execution.adventure_rooms import RoomPolicy
from macroflow.execution import game_server


def live_process(pid, name):
    return SimpleNamespace(pid=pid, name=Mock(return_value=name), exe=Mock(return_value='E:/Game/MicroClient.exe'),
                           create_time=Mock(return_value=123), is_running=Mock(return_value=True))


def vanished_process():
    return SimpleNamespace(pid=99, name=Mock(side_effect=psutil.NoSuchProcess(99)),
                           is_running=Mock(side_effect=psutil.NoSuchProcess(99)))


class AdventureProcessScanTests(unittest.TestCase):
    def test_reused_lobby_pid_does_not_block_cold_server_selection(self):
        # Use psutil's real Windows name cache and identity check. No game is launched.
        stale = psutil.Process(os.getpid())
        stale._name = 'AirLobbyPreloader.exe'
        stale._ident = (stale.pid, stale.create_time() - 1)
        with patch('psutil.process_iter', return_value=[stale]), \
                patch.object(game_server, 'AdventureRecovery') as recovery, \
                patch.object(game_server, 'AdventureLoginCache') as cache, \
                patch.object(game_server, 'launch_on_user_desktop', return_value=None) as launch:
            recovery.return_value.directory = Path('E:/Game')
            recovery.return_value.client_entry = Path('E:/Game/MicroClient64/MicroClient.exe')
            recovery.return_value.bind.side_effect = RuntimeError('未确认本次游戏的原启动器')
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                         progress=Mock())
        recovery.return_value.bind.assert_not_called()
        recovery.return_value.configure.assert_called_once_with(cache.return_value.configured_directory(), 1)
        launch.assert_called_once()

    def test_reused_non_game_pid_is_refreshed_before_matching_game_name(self):
        stale = Mock(pid=23)
        stale.name.return_value = 'python.exe'
        stale.is_running.return_value = False
        current = live_process(23, 'AirLobbyPreloader.exe')
        with patch('psutil.process_iter', return_value=[stale]), \
                patch('psutil.Process', return_value=current):
            self.assertEqual(game_processes({'airlobbypreloader.exe'}), [current])

    def test_exited_cached_lobby_is_skipped_when_pid_no_longer_exists(self):
        stale = Mock(pid=23)
        stale.name.return_value = 'AirLobbyPreloader.exe'
        stale.is_running.return_value = False
        with patch('psutil.process_iter', return_value=[stale]), \
                patch('psutil.Process', side_effect=psutil.NoSuchProcess(23)):
            self.assertEqual(game_processes({'airlobbypreloader.exe'}), [])

    def test_server_selection_reads_live_process_fields(self):
        directory = Path('E:/Game')
        client_path = directory / 'MicroClient64' / 'MicroClient.exe'
        client = live_process(22, 'MicroClient.exe')
        client.exe.return_value = str(client_path)
        client.ppid = Mock(return_value=8)
        client.cmdline = Mock(return_value=[str(client_path)])
        client.children = Mock(return_value=[])
        client.parents = Mock(return_value=[])
        lobby = live_process(23, 'AirLobbyPreloader.exe')
        lobby.exe.return_value = str(directory / 'Lobby' / 'AirLobbyPreloader.exe')
        instance = Mock(directory=directory, client_entry=client_path, client=client, lobby=lobby,
                        desktop=None, server_id=1, platform_supported=True)
        with patch('psutil.process_iter', return_value=[vanished_process(), client, lobby]), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch('macroflow.execution.adventure_recovery._windows_for', return_value={}), \
                patch.object(game_server, 'AdventureRecovery', return_value=instance):
            game_server.enter_game_server(1, stopped=lambda: False, wait=lambda seconds: seconds == 0,
                                         progress=Mock())
        instance.bind.assert_called_once_with(23, publish=False, require_native_server=True)

    def test_begin_start_attaches_without_cached_info_and_skips_exited_process(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy({'chapters': [], 'difficulties': {}}))
        plugin.room_only = True
        candidate = Mock()
        plugin.restart_requested = candidate
        plugin.recovery = Mock(platform_supported=True)
        plugin.bridge = Mock()
        plugin._activate = Mock()
        with patch('psutil.process_iter', return_value=[vanished_process(), live_process(17, 'AirLobbyPreloader.exe')]):
            plugin._begin_start(candidate)
        plugin.bridge.connect.assert_called_once_with(17)

    def test_running_worker_attaches_without_cached_info(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy({'chapters': [], 'difficulties': {}}))
        plugin.session.running = True
        plugin.last_attach = -100
        plugin._attach_waiting_lobby = Mock()
        plugin._note_tick_error = Mock()
        plugin.tick = lambda now: plugin.closed.set()
        plugin.bridge.close = Mock()
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        with patch('psutil.process_iter', return_value=[vanished_process(), live_process(18, 'AirLobbyPreloader.exe')]):
            plugin.run()
        plugin._attach_waiting_lobby.assert_called_once_with(18)
        plugin._note_tick_error.assert_not_called()

    def test_minimizing_scans_without_cached_info_and_skips_inaccessible_processes(self):
        denied = SimpleNamespace(pid=98, name=Mock(side_effect=psutil.AccessDenied(98)))
        gone = vanished_process()
        root = live_process(19, 'MicroClient.exe')
        for process in (root, denied, gone):
            process.is_running = Mock(return_value=True)
        root.children = Mock(return_value=[denied, gone])
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={}) as windows:
            minimize_game_windows(root, Path('E:/Game').resolve())
        windows.assert_called_once_with({19})

    def test_starting_clients_skips_exit_or_access_denied_during_metadata_reads(self):
        recovery = AdventureRecovery()
        recovery.directory = Path('E:/Game').resolve()
        good = live_process(20, 'MicroClient.exe')
        gone = live_process(21, 'MicroClient.exe')
        gone.exe.side_effect = psutil.NoSuchProcess(21)
        denied = live_process(22, 'MicroClient.exe')
        denied.create_time.side_effect = psutil.AccessDenied(22)
        with patch('psutil.process_iter', return_value=[vanished_process(), gone, denied, good]):
            self.assertEqual(recovery.starting_clients(), [good])
