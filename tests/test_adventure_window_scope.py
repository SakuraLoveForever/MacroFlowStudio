"""Game window operations must stay inside the bound instance."""
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.execution.adventure_recovery import minimize_game_windows


class AdventureWindowScopeTests(unittest.TestCase):
    def test_minimization_ignores_foreign_instances_and_unrelated_children(self):
        root, battle, foreign, helper = [Mock(pid=pid) for pid in (1, 2, 3, 4)]
        directory = Path('E:/Game').resolve()
        for process, name, path in (
            (root, 'MicroClient.exe', directory / 'MicroClient64/MicroClient.exe'),
            (battle, 'SSJJ_BattleClient_Unity.exe', directory / 'battle/client.exe'),
            (foreign, 'MicroClient.exe', Path('E:/Other/MicroClient.exe').resolve()),
            (helper, 'notes.exe', directory / 'notes.exe'),
        ):
            process.name.return_value = name
            process.exe.return_value = str(path)
            process.is_running.return_value = True
        root.children.return_value = [battle, foreign, helper]
        with patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 1, 12: 2}) as windows, \
                patch('macroflow.input.wininput.user32') as user32, \
                patch('psutil.process_iter', side_effect=AssertionError('global scan must not authorize window operations')):
            user32.GetAncestor.side_effect = lambda hwnd, flag: hwnd
            user32.IsWindowVisible.return_value = True
            user32.IsIconic.return_value = False
            minimize_game_windows(root, directory)
        windows.assert_called_once_with({1, 2})
        self.assertEqual({call.args[0] for call in user32.ShowWindowAsync.call_args_list}, {11, 12})

    def test_missing_bound_root_never_falls_back_to_global_process_names(self):
        with patch('macroflow.execution.adventure_recovery._windows_for') as windows:
            minimize_game_windows(None, Path('E:/Game'))
        windows.assert_not_called()

    def test_point_clip_is_released_before_minimizing_owned_foreground_only(self):
        directory = Path('E:/Game').resolve()
        root = Mock(pid=1)
        root.name.return_value = 'MicroClient.exe'
        root.exe.return_value = str(directory / 'MicroClient64/MicroClient.exe')
        root.children.return_value = []
        for foreground in (11, 99):
            with self.subTest(foreground=foreground), \
                    patch('macroflow.execution.adventure_recovery._windows_for', return_value={11: 1}), \
                    patch('macroflow.input.wininput.user32') as user32:
                user32.GetAncestor.return_value = 11
                user32.GetForegroundWindow.return_value = foreground
                user32.GetClipCursor.return_value = True  # Zero-area rectangle.
                user32.IsWindowVisible.return_value = True
                user32.IsIconic.return_value = False
                minimize_game_windows(root, directory)
                operations = [call[0] for call in user32.mock_calls if call[0] in ('ClipCursor', 'ShowWindowAsync')]
                self.assertEqual(operations, ['ClipCursor', 'ShowWindowAsync'] if foreground == 11 else ['ShowWindowAsync'])
