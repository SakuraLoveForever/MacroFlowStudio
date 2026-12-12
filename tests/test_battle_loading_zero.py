"""Initial room-login EOF and local helper TCP must not mask a dead launch."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import adventure_battle_exit as battle_exit


BOOT = '13:02:15,809 INFO FpsDisplay - Run From Command Unity.exe --la current-launch\n'
LOGIN = '13:02:18,368 INFO ConnectToServerUtility - Now Send LoginData To Server,RoomId 7\n'
EOF = '13:02:18,434 ERROR TcpSocket - tcp socket error, phase : EndReceive, msg : ReciveLen = 0\n'
INIT = '13:02:18,400 INFO OnGameinitDataHandler - Receive Data,Loading.....\n'


def connection(ip, port, status=psutil.CONN_ESTABLISHED):
    return SimpleNamespace(raddr=SimpleNamespace(ip=ip, port=port), status=status)


class BattleLoadingZeroTests(unittest.TestCase):
    def test_remote_connection_ignores_local_helper_and_http_but_preserves_unknown(self):
        process = Mock()
        process.net_connections.return_value = [connection('127.0.0.1', 38365), connection('203.0.113.1', 80),
                                                connection('203.0.113.2', 1807, psutil.CONN_CLOSE_WAIT)]
        self.assertIs(battle_exit.battle_process_connected(process), False)
        process.net_connections.return_value.append(connection('203.0.113.2', 1807))
        self.assertIs(battle_exit.battle_process_connected(process), True)
        process.net_connections.side_effect = psutil.AccessDenied(17)
        self.assertIsNone(battle_exit.battle_process_connected(process))
        process.net_connections.side_effect = PermissionError('TCP table denied')
        self.assertIsNone(battle_exit.battle_process_connected(process))

    def launch(self, folder):
        executable = Path(folder) / 'Unity.exe'
        process = Mock(pid=17)
        process.exe.return_value = str(executable)
        process.cmdline.return_value = [str(executable), '--la', 'current-launch']
        process.is_running.return_value = True
        process.create_time.return_value = 1.
        process.net_connections.return_value = [connection('127.0.0.1', 38365),
                                                connection('203.0.113.2', 1807, psutil.CONN_CLOSE_WAIT)]
        process.kill.side_effect = lambda: setattr(process.is_running, 'return_value', False)
        log = executable.parent / 'log' / 'debug.log'
        log.parent.mkdir()
        log.write_text(BOOT + LOGIN + EOF, 'utf-8')
        return process, log

    def test_same_room_early_eof_is_closed_after_three_stable_disconnected_samples(self):
        with TemporaryDirectory() as folder:
            process, log = self.launch(folder)
            stopped, checkpoint, check_stop = Mock(), Mock(), Mock()
            with patch.object(psutil, 'process_iter', return_value=[process]):
                reason = battle_exit.close_disconnected_loading_battle(
                    process, '7', stopped, still_owned=lambda: True, check_stop=check_stop, checkpoint=checkpoint)
            self.assertIn('13:02:18,434', reason)
            self.assertEqual(stopped.wait.call_count, 2)
            self.assertEqual(checkpoint.call_count, 2)
            self.assertEqual(process.net_connections.call_count, 3)
            process.kill.assert_called_once_with()
            process.wait.assert_called_once_with(timeout=5)

    def test_early_eof_does_not_close_other_room_new_launch_initialized_or_reconnected_battle(self):
        for label, suffix, expected_room in (
            ('different room', '', '8'),
            ('different launch', BOOT.replace('current-launch', 'another-launch'), '7'),
            ('initialized', INIT, '7'),
            ('same-room newer login', LOGIN, '7'),
            ('reconnected', '13:02:19,000 INFO TcpSocket - Connect Tcp Success!\n', '7'),
            ('no explicit room', '', None),
        ):
            with self.subTest(label=label), TemporaryDirectory() as folder:
                process, log = self.launch(folder)
                log.write_text(BOOT + LOGIN + EOF + suffix, 'utf-8')
                with patch.object(psutil, 'process_iter', return_value=[process]):
                    self.assertIsNone(battle_exit.close_disconnected_loading_battle(
                        process, expected_room, Mock(), still_owned=lambda: True, check_stop=Mock()))
                process.kill.assert_not_called()

    def test_early_eof_rechecks_ownership_tcp_evidence_identity_and_stop(self):
        for change in ('ownership', 'remote', 'TCP denied', 'new login', 'stopped', 'PID reused'):
            with self.subTest(change=change), TemporaryDirectory() as folder:
                process, log = self.launch(folder)
                owned = [True]
                def checkpoint():
                    if change == 'ownership':
                        owned[0] = False
                    elif change == 'remote':
                        process.net_connections.return_value.append(connection('203.0.113.2', 1807))
                    elif change == 'TCP denied':
                        process.net_connections.side_effect = PermissionError('denied')
                    elif change == 'new login':
                        log.write_text(BOOT + LOGIN + EOF + LOGIN, 'utf-8')
                    elif change == 'PID reused':
                        process.is_running.return_value = False
                stop_check = Mock(side_effect=InterruptedError('F12')) if change == 'stopped' else Mock()
                with patch.object(psutil, 'process_iter', return_value=[process]):
                    if change == 'stopped':
                        with self.assertRaisesRegex(InterruptedError, 'F12'):
                            battle_exit.close_disconnected_loading_battle(
                                process, '7', Mock(), still_owned=lambda: owned[0],
                                check_stop=stop_check, checkpoint=checkpoint)
                    else:
                        self.assertIsNone(battle_exit.close_disconnected_loading_battle(
                            process, '7', Mock(), still_owned=lambda: owned[0],
                            check_stop=stop_check, checkpoint=checkpoint))
                process.kill.assert_not_called()
