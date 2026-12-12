"""Process closing tolerates concurrent process exit and absent iterator caches."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import process_close
from macroflow.execution import workspace_instance


class ProcessCloseScanTests(unittest.TestCase):
    def workspace_process(self, pid, name='game.exe'):
        process = Mock(pid=pid)
        process.name.return_value = name
        process.is_running.return_value = True
        process.children.return_value = []
        return process

    def test_workspace_collection_excludes_same_named_foreign_roots_and_descendants(self):
        owned = self.workspace_process(10)
        foreign = self.workspace_process(20)
        owned_child = self.workspace_process(11, 'helper.exe')
        foreign_child = self.workspace_process(21, 'helper.exe')
        owned.children.return_value = [owned_child, foreign_child]
        desktop = Mock()
        desktop.owns_process.side_effect = lambda process: process.pid in (10, 11)
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(psutil, 'process_iter', return_value=[owned, foreign]):
            self.assertEqual(process_close.close_targets(['game.exe']), [owned, owned_child])
        foreign.children.assert_not_called()

    def test_workspace_only_foreign_matches_are_a_noop(self):
        foreign = self.workspace_process(20)
        desktop = Mock(**{'owns_process.return_value': False})
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(psutil, 'process_iter', return_value=[foreign]), \
                patch.object(psutil, 'wait_procs') as wait:
            self.assertEqual(process_close.close_targets(['game.exe']), [])
            self.assertEqual(process_close.terminate_named_processes('game.exe'), 0)
        foreign.terminate.assert_not_called()
        wait.assert_not_called()

    def test_workspace_force_close_rechecks_ownership_before_taskkill(self):
        process = self.workspace_process(10)
        desktop = Mock(**{'owns_process.return_value': False})
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(process_close.subprocess, 'run') as taskkill:
            self.assertEqual(process_close.kill_targets([process], force=True), (0, ''))
        taskkill.assert_not_called()

    def test_workspace_exact_termination_rechecks_after_selection(self):
        process = self.workspace_process(10)
        desktop = Mock(**{'owns_process.return_value': False})
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(process_close, 'named_processes', return_value=[process]), \
                patch.object(psutil, 'wait_procs') as wait:
            self.assertEqual(process_close.terminate_named_processes('game.exe'), 0)
        process.terminate.assert_not_called()
        wait.assert_not_called()

    def test_workspace_exact_termination_closes_only_the_owned_match(self):
        owned = self.workspace_process(10)
        foreign = self.workspace_process(20)
        desktop = Mock()
        desktop.owns_process.side_effect = lambda process: process.pid == 10
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(psutil, 'process_iter', return_value=[owned, foreign]), \
                patch.object(psutil, 'wait_procs', return_value=([owned], [])) as wait:
            self.assertEqual(list(process_close.named_processes({'game.exe'})), [owned, foreign])
            self.assertEqual(process_close.terminate_named_processes('game.exe'), 1)
        owned.terminate.assert_called_once_with()
        foreign.terminate.assert_not_called()
        wait.assert_called_once_with([owned], timeout=3)

    def test_workspace_direct_elevation_request_stops_before_shell_launch(self):
        owned = self.workspace_process(10)
        desktop = Mock(**{'owns_process.return_value': True})
        with patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)), \
                patch.object(process_close.ctypes.windll.shell32, 'ShellExecuteW') as elevate, \
                patch.object(process_close.subprocess, 'run') as taskkill:
            code, error = process_close.kill_targets([owned], elevated=True)
        self.assertEqual(code, -1)
        self.assertIn('私有桌面', error)
        elevate.assert_not_called()
        taskkill.assert_not_called()

    def test_reused_game_pid_never_terminates_its_unrelated_new_owner(self):
        stale = psutil.Process(os.getpid())
        stale._name = 'MicroClient.exe'
        stale._ident = (stale.pid, stale.create_time() - 1)
        with patch.object(psutil, 'process_iter', return_value=[stale]), \
                patch.object(psutil.Process, 'terminate') as terminate, \
                patch.object(psutil, 'wait_procs', return_value=([stale], [])):
            self.assertEqual(process_close.terminate_named_processes('MicroClient.exe'), 0)
        terminate.assert_not_called()

    def test_reused_pid_with_new_game_name_is_included_in_close_targets(self):
        stale = Mock(pid=23)
        stale.name.return_value = 'python.exe'
        stale.is_running.return_value = False
        current = Mock(pid=23)
        current.name.return_value = 'MicroClient.exe'
        current.children.return_value = []
        current.is_running.return_value = True
        with patch.object(psutil, 'process_iter', return_value=[stale]), \
                patch.object(psutil, 'Process', return_value=current):
            self.assertEqual(process_close.close_targets(['MicroClient.exe']), [current])

    def processes(self):
        gone = SimpleNamespace(pid=1, name=Mock(side_effect=psutil.NoSuchProcess(1)),
                               is_running=Mock(side_effect=psutil.NoSuchProcess(1)))
        denied = SimpleNamespace(pid=2, name=Mock(side_effect=psutil.AccessDenied(2)),
                                 is_running=Mock(side_effect=psutil.AccessDenied(2)))
        target = SimpleNamespace(pid=3, name=lambda: 'GAME.EXE', terminate=Mock(),
                                 children=Mock(return_value=[]), is_running=lambda: True)
        return [gone, denied, target]

    def test_exact_termination_skips_processes_that_cannot_be_identified(self):
        processes = self.processes()
        with patch.object(psutil, 'process_iter', return_value=processes), \
                patch.object(psutil, 'wait_procs', return_value=([processes[-1]], [])):
            self.assertEqual(process_close.terminate_named_processes('game.exe'), 1)
        processes[-1].terminate.assert_called_once_with()

    def test_group_collection_uses_current_process_names(self):
        processes = self.processes()
        with patch.object(psutil, 'process_iter', return_value=processes):
            self.assertEqual(process_close.close_targets(['game.exe']), [processes[-1]])
