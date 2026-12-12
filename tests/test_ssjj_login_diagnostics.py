"""Bounded, redacted startup diagnostics without starting a game or a service."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import game_server
from macroflow.execution.player.apps import AppsMixin


def load_error(server=1, code=-21, *, page='wd'):
    return (f'[1211/001003:ERROR:CefClientHandler.cpp(266)] browser 1: load error '
            f'https://my.4399.com/yxssjj/{page}?atonce={server}, ec {code}, '
            'msg sensitive-token-must-not-appear\n').encode()


class StartupPageErrorTests(unittest.TestCase):
    def test_only_new_target_login_page_error_codes_are_returned(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'debug.log'
            path.write_bytes(load_error())
            offset = game_server._startup_log_end(path)
            with path.open('ab') as log:
                log.write(load_error(server=2) + load_error(page='asset') + load_error(code=-100))
            self.assertEqual(game_server._startup_page_errors(path, offset, 1), (-100,))
            self.assertTrue(game_server._startup_connection_closed(path, offset, 1))
            self.assertEqual(game_server._startup_page_errors(path, path.stat().st_size, 1), ())
            self.assertEqual(game_server._startup_page_errors(path, None, 1), ())

    def test_reader_keeps_tail_bound_and_missing_file_is_not_a_failure(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'debug.log'
            self.assertEqual(game_server._startup_page_errors(path, 0, 1), ())
            path.write_bytes(load_error(code=-100) + b'x' * game_server._STARTUP_LOG_TAIL + b'\n' + load_error())
            self.assertEqual(game_server._startup_page_errors(path, 0, 1), (-21,))
            self.assertFalse(game_server._startup_connection_closed(path, 0, 1))


class AccountLoginDiagnosticsTests(unittest.TestCase):
    def run_login(self, folder, *, private, wait=True, outcome='success', fresh_error=True):
        root = Path(folder)
        exe = root / 'MicroClient64' / 'MicroClient.exe'
        exe.parent.mkdir()
        log = exe.with_name('debug.log')
        log.write_bytes(load_error())  # Old failures must never diagnose this new launch.
        player = AppsMixin()
        player.stop_event = Event()
        player.wait_while_paused = Mock()
        player._log_event = Mock()
        player._status = Mock()
        player._total_pause_seconds = 0
        desktop = Mock()
        desktop.name = 'MacroFlow-TestDesktop'
        process = SimpleNamespace(pid=7788, handle=Mock())
        desktop.start.return_value = process
        if outcome == 'creation_error':
            desktop.start.side_effect = OSError('fixture creation failed')
        workspace = SimpleNamespace(desktop=desktop) if private else None
        vault = Mock()
        vault.resolve_account.return_value = {'id': 'fixture-account'}
        vault.detect_game_dir.return_value = root

        def launch(_account, _root, **kwargs):
            proc = kwargs['popen']([str(exe), 'fixture-url'], cwd=str(exe.parent), env={})
            return {'pid': proc.pid, 'mode': 'direct_session', 'server_id': 1,
                    'message': '正在免密直登'}

        def enter(_server, **kwargs):
            if fresh_error:
                with log.open('ab') as stream:
                    stream.write(load_error())
            if outcome == 'cancelled':
                player.stop_event.set()
            elif outcome == 'error':
                raise RuntimeError('fixture lobby timeout')
            else:
                kwargs['progress']('已确认大厅')

        vault.launch_account.side_effect = launch
        with (
            patch('macroflow.services.ssjj_accounts.SSJJAccountVault', return_value=vault),
            patch('macroflow.execution.player.apps.workspace_instance.current_workspace', return_value=workspace),
            patch('macroflow.execution.player.apps.subprocess.Popen', return_value=process) as native,
            patch.object(game_server, 'enter_game_server', side_effect=enter) as enter_mock,
        ):
            if outcome == 'creation_error':
                native.side_effect = OSError('fixture creation failed')
            action = {'close_existing': False, 'wait_for_lobby': wait}
            if outcome == 'creation_error':
                with self.assertRaisesRegex(OSError, 'fixture creation failed'):
                    player._execute_ssjj_account_login(action)
            elif outcome == 'error' and wait:
                with self.assertRaisesRegex(RuntimeError, 'fixture lobby timeout'):
                    player._execute_ssjj_account_login(action)
            else:
                player._execute_ssjj_account_login(action)
        return player, desktop, process, native, enter_mock

    def test_creation_failure_never_logs_created_or_enters_lobby_wait(self):
        for private in (False, True):
            with self.subTest(private=private), TemporaryDirectory() as folder:
                player, _desktop, _process, _native, enter = self.run_login(
                    folder, private=private, outcome='creation_error')
                player._log_event.assert_not_called()
                enter.assert_not_called()

    def test_private_and_native_creation_are_not_reported_as_login_success(self):
        for private in (False, True):
            with self.subTest(private=private), TemporaryDirectory() as folder:
                player, desktop, process, native, enter = self.run_login(folder, private=private, wait=False)
                events = '\n'.join(call.args[0] for call in player._log_event.call_args_list)
                self.assertIn('PID 7788', events)
                self.assertIn('尚未确认大厅登录', events)
                self.assertIn('未启用等待大厅', events)
                self.assertIn('MacroFlow-TestDesktop' if private else '默认桌面', events)
                enter.assert_not_called()
                if private:
                    native.assert_not_called()
                    desktop.start.assert_called_once()
                    process.handle.Close.assert_called_once()
                else:
                    native.assert_called_once()
                    desktop.start.assert_not_called()

    def test_cancelled_or_failed_wait_reports_only_fresh_redacted_error(self):
        for outcome in ('cancelled', 'error'):
            for fresh in (False, True):
                with self.subTest(outcome=outcome, fresh=fresh), TemporaryDirectory() as folder:
                    player, *_ = self.run_login(folder, private=True, outcome=outcome, fresh_error=fresh)
                    events = '\n'.join(call.args[0] for call in player._log_event.call_args_list)
                    self.assertIn('大厅登录未确认', events)
                    self.assertEqual('错误码 -21' in events, fresh)
                    self.assertEqual('网络发生变化' in events, fresh)
                    self.assertNotIn('sensitive-token', events)
                    self.assertNotIn('https://', events)

    def test_success_does_not_read_failure_diagnostics(self):
        with TemporaryDirectory() as folder, patch.object(game_server, '_startup_page_errors') as read_errors:
            player, *_ = self.run_login(folder, private=True)
            read_errors.assert_not_called()
            self.assertNotIn('错误码', '\n'.join(c.args[0] for c in player._log_event.call_args_list))


if __name__ == '__main__':
    unittest.main()
