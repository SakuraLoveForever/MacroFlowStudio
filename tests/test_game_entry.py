import tempfile
import threading
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from tests.game_entry_fixture import game_dir, write_pe
from macroflow.services.game_entry import inspect_game_entry, read_shell_link, save_entry_settings
from macroflow.services.ssjj_accounts import SSJJAccountVault


class GameEntryTests(unittest.TestCase):
    def test_directory_and_client_do_not_require_unused_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp) / '中文路径')
            for source in (root, root / 'MicroClient64' / 'MicroClient.exe'):
                result = inspect_game_entry(source, running_probe=lambda: False)
                self.assertTrue(result.ok, result.checks)
                self.assertEqual(result.root, root)
                self.assertEqual(result.architecture, 'x64')

    def test_architecture_is_read_from_pe_not_directory_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp), 0x14c)
            result = inspect_game_entry(root, running_probe=lambda: False)
            self.assertTrue(result.ok)
            self.assertEqual(result.architecture, 'x86')
            (root / 'MicroClient64' / 'MicroClient.exe').write_bytes(b'MZ')
            self.assertFalse(inspect_game_entry(root, running_probe=lambda: False).ok)

    def test_explicit_invalid_input_never_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp) / 'valid')
            ht = Path(tmp) / 'ht'
            ht.mkdir()
            (ht / 'config.json').write_text('{"game_dir":' + __import__('json').dumps(str(root)) + '}')
            vault = SSJJAccountVault(vault_dir=Path(tmp)/'vault', handytools_dir=ht, running_probe=lambda: False)
            self.assertIsNone(vault.detect_game_dir(Path(tmp) / 'invalid'))
            self.assertFalse(inspect_game_entry(Path(tmp) / 'invalid', running_probe=lambda: False).ok)

    def test_shortcut_target_is_checked_arguments_never_executed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp) / 'game')
            launcher = write_pe(root / 'WDlauncher.exe', 0x14c)
            shortcut = Path(tmp) / '入口.lnk'
            shortcut.touch()
            with patch('macroflow.services.game_entry.read_shell_link', return_value=(str(launcher), '--ignored & calc.exe', str(root))), \
                    patch('subprocess.Popen', side_effect=AssertionError('must not execute')):
                result = inspect_game_entry(shortcut, running_probe=lambda: False)
            self.assertTrue(result.ok)
            self.assertEqual(result.target, launcher)
            self.assertEqual(result.arguments, '--ignored & calc.exe')
            self.assertEqual(result.architecture, 'x64')

    def test_unsupported_executable_and_steam_uri_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp))
            for path in (write_pe(root / 'other.exe'), 'steam://rungameid/123', root/'missing.lnk'):
                self.assertFalse(inspect_game_entry(path, running_probe=lambda: False).ok)

    def test_conflict_or_probe_error_blocks_without_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp))
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            for probe in (lambda: True, Mock(side_effect=OSError('probe unavailable'))):
                self.assertFalse(inspect_game_entry(root, running_probe=probe).ok)
            self.assertEqual(before, {p: p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_launch_rechecks_before_any_cache_or_secret_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp)/'game')
            vault = SSJJAccountVault(vault_dir=Path(tmp)/'vault', running_probe=lambda: False)
            (root/'MicroClient64'/'MicroClient.exe').write_bytes(b'broken')
            with patch.object(vault, 'list_accounts', side_effect=AssertionError('accounts read')), \
                    patch.object(vault, '_backup_active_cache_before_switch', side_effect=AssertionError('cache mutation')):
                with self.assertRaises((ValueError, RuntimeError)):
                    vault.launch_account('unused', root)

    def test_real_com_shortcut_read_only(self):
        import pythoncom
        from win32com.shell import shell
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp)/'game')
            target = write_pe(root/'WDlauncher.exe')
            source = Path(tmp)/'中文快捷方式.lnk'
            pythoncom.CoInitialize()
            try:
                link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
                link.SetPath(str(target))
                link.SetArguments('--read-only-test')
                link.SetWorkingDirectory(str(root))
                link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(source), 0)
            finally:
                pythoncom.CoUninitialize()
            before = source.read_bytes()
            self.assertEqual(read_shell_link(source), (str(target), '--read-only-test', str(root)))
            self.assertTrue(inspect_game_entry(source, running_probe=lambda: False).ok)
            self.assertEqual(before, source.read_bytes())

            result = []
            worker = threading.Thread(target=lambda: result.append(inspect_game_entry(source, running_probe=lambda: False)))
            worker.start()
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertTrue(result[0].ok)

    def test_malformed_shortcut_cleans_up_com_and_is_not_executed(self):
        import pythoncom
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'invalid.lnk'
            path.write_bytes(b'not a shell link')
            with patch('pythoncom.CoInitializeEx', wraps=pythoncom.CoInitializeEx) as initialize, \
                    patch('pythoncom.CoUninitialize', wraps=pythoncom.CoUninitialize) as cleanup:
                result = inspect_game_entry(path, running_probe=lambda: False)
            self.assertFalse(result.ok)
            initialize.assert_called_once()
            cleanup.assert_called_once()

    def test_save_only_publishes_after_confirmation_and_rolls_back_on_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            checked = inspect_game_entry(game_dir(Path(tmp)), running_probe=lambda: False)
            settings = {'ssjj_game_dir': 'old', 'other': 42}
            failing = Mock(side_effect=OSError('disk full'))
            with self.assertRaises(OSError):
                save_entry_settings(settings, checked, failing)
            self.assertEqual(settings, {'ssjj_game_dir': 'old', 'other': 42})
            saved = []
            save_entry_settings(settings, checked, lambda: saved.append(dict(settings)))
            self.assertEqual(saved, [{'ssjj_game_dir': str(checked.root), 'other': 42}])


class EntryUiTests(unittest.TestCase):
    def test_deleted_component_on_confirmation_cannot_save_old_green(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        with tempfile.TemporaryDirectory() as tmp:
            root = game_dir(Path(tmp))
            initial = inspect_game_entry(root, running_probe=lambda: False)
            self.assertTrue(initial.ok)
            initial.component.unlink()
            completed = Mock()
            token = object()
            page = SimpleNamespace(source=root, running_probe=lambda: False, _completed=completed,
                                   _request=token, _result=initial, fields={key:Mock() for key in ('source','target','root','component')},
                                   status=Mock(), checks=Mock(), use=Mock(), recheck=Mock(), on_apply=Mock())
            with patch('macroflow.ui.qt.game_entry.isValid', return_value=True):
                GameEntryDialog._run_check(page, token, True)
            GameEntryDialog._finish_check(page, *completed.emit.call_args.args)
            page.on_apply.assert_not_called()
            page.use.setEnabled.assert_called_once_with(False)

    def test_stale_result_cannot_update_or_save_closed_dialog(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        page = SimpleNamespace(_request=None, recheck=Mock(), use=Mock(), on_apply=Mock())
        GameEntryDialog._finish_check(page, object(), None, '', True)
        page.recheck.setEnabled.assert_not_called()
        page.use.setEnabled.assert_not_called()
        page.on_apply.assert_not_called()

    def test_confirm_rechecks_instead_of_using_old_green_report(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        page = SimpleNamespace(_request=None, _closed=False, recheck=Mock(), use=Mock(), status=Mock(),
                               _run_check=Mock(), _finish_check=Mock())
        with patch('macroflow.ui.qt.game_entry.threading.Thread') as thread:
            GameEntryDialog._start_check(page, apply=True)
            args = thread.call_args.kwargs['args']
            self.assertTrue(args[1])
            thread.return_value.start.assert_called_once()
            GameEntryDialog._start_check(page, apply=True)
            thread.return_value.start.assert_called_once()

    def test_success_error_and_save_error_restore_dialog_controls(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        with tempfile.TemporaryDirectory() as tmp:
            report = inspect_game_entry(game_dir(Path(tmp)), running_probe=lambda: False)
            for error, save_fails in (('', False), ('IO error', False), ('', True)):
                token = object()
                page = SimpleNamespace(_request=token, recheck=Mock(), use=Mock(), status=Mock(),
                                       fields={key: Mock() for key in ('source','target','root','component')},
                                       checks=Mock(), accept=Mock(), on_apply=Mock())
                if save_fails:page.on_apply.side_effect=OSError('disk full')
                GameEntryDialog._finish_check(page, token, report if not error else None, error, True)
                self.assertIsNone(page._request)
                page.recheck.setEnabled.assert_called_once_with(True)
                if error or save_fails:page.accept.assert_not_called()
                else:page.accept.assert_called_once()
                if error:page.on_apply.assert_not_called()

    def test_thread_start_failure_is_reported(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        page = SimpleNamespace(_request=None, _closed=False, recheck=Mock(), use=Mock(), status=Mock(),
                               _run_check=Mock(), _finish_check=Mock())
        with patch('macroflow.ui.qt.game_entry.threading.Thread') as thread:
            thread.return_value.start.side_effect=RuntimeError('thread unavailable')
            GameEntryDialog._start_check(page)
        self.assertEqual(page._finish_check.call_args.args[2], 'thread unavailable')

    def test_delayed_initial_check_does_not_restart_after_close(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.game_entry import GameEntryDialog
        page = SimpleNamespace(_request=None, _closed=True, recheck=Mock(), use=Mock(),
                               status=Mock(), _run_check=Mock())
        with patch('macroflow.ui.qt.game_entry.threading.Thread') as thread:
            GameEntryDialog._start_check(page)
        thread.assert_not_called()

    def test_native_picker_cancel_does_not_open_or_save(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.pages.ssjj_accounts import SSJJAccountsPage
        page = SimpleNamespace(_game_dir=lambda: None, _show_entry_check=Mock())
        with patch('macroflow.ui.qt.pages.ssjj_accounts.QFileDialog.getOpenFileName', return_value=('', '')) as picker:
            SSJJAccountsPage._choose_game_file(page)
        picker.assert_called_once()
        self.assertNotIn('options', picker.call_args.kwargs)
        page._show_entry_check.assert_not_called()
        with patch('macroflow.ui.qt.pages.ssjj_accounts.QFileDialog.getExistingDirectory', return_value='') as picker:
            SSJJAccountsPage._choose_game_dir(page)
        self.assertNotIn('options', picker.call_args.kwargs)
        page._show_entry_check.assert_not_called()

    def test_native_pickers_send_only_selected_paths_to_preflight(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.pages.ssjj_accounts import SSJJAccountsPage
        page = SimpleNamespace(_game_dir=lambda: None, _show_entry_check=Mock())
        with patch('macroflow.ui.qt.pages.ssjj_accounts.QFileDialog.getOpenFileName', return_value=('C:/pick/game.lnk', '')):
            SSJJAccountsPage._choose_game_file(page)
        page._show_entry_check.assert_called_once_with('C:/pick/game.lnk', importing=True)
        page._show_entry_check.reset_mock()
        with patch('macroflow.ui.qt.pages.ssjj_accounts.QFileDialog.getExistingDirectory', return_value='C:/pick/game'):
            SSJJAccountsPage._choose_game_dir(page)
        page._show_entry_check.assert_called_once_with('C:/pick/game', importing=True)
