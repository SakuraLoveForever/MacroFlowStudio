"""Desktop ownership under CEF startup, unreadable threads, and process exit."""
from itertools import product
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil
import pywintypes

from macroflow.execution.adventure_desktop import BackgroundDesktop
from macroflow.execution import adventure_recovery


def process(pid, created=100, *, parents=()):
    value = Mock(pid=pid)
    value.create_time.return_value = created
    value.is_running.return_value = True
    value.parents.return_value = list(parents)
    return value


class PrivateDesktopStartupOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.thread_ids = self.enterContext(patch(
            'macroflow.execution.adventure_desktop.process_thread_ids', return_value=(1,)))
        self.desktop = object.__new__(BackgroundDesktop)
        with patch('win32service.GetUserObjectInformation', return_value='WinSta0'), \
                patch('win32service.GetProcessWindowStation'):
            self.desktop._initialize('MacroFlowWorkspace-fixture', True)
        self.desktop.handle = Mock()
        self.enterContext(patch('win32service.GetThreadDesktop',
                                side_effect=pywintypes.error(0, 'GetThreadDesktop', 'no GUI desktop')))
        self.enterContext(patch('win32service.GetUserObjectInformation', return_value=self.desktop.name))

    def start_root(self, root, exit_code=None):
        with patch('macroflow.execution.adventure_desktop._create',
                   return_value=SimpleNamespace(pid=root.pid, poll=lambda: exit_code)), \
                patch('psutil.Process', return_value=root):
            self.desktop.start(['fixture.exe'], cwd='fixture', env={})

    def test_no_gui_thread_information_is_unconfirmed_not_fatal(self):
        unknown = process(11)
        self.assertFalse(self.desktop.owns_process(unknown))
        root = process(20)
        self.start_root(root)
        self.assertTrue(self.desktop.owns_process(root))
        self.assertTrue(self.desktop.owns_process(process(21, parents=[root])))

    def test_explicit_other_desktop_overrides_launch_parentage(self):
        root = process(20)
        self.start_root(root)
        for name in ('Default', 'MacroFlowWorkspace-someone-else'):
            with self.subTest(name=name), \
                    patch('win32service.GetThreadDesktop', return_value=Mock()), \
                    patch('win32service.GetUserObjectInformation', return_value=name):
                self.assertFalse(self.desktop.owns_process(root))
                self.assertFalse(self.desktop.owns_process(process(21, parents=[root])))

    def test_denied_or_unknown_threads_never_prove_an_unrelated_process_owned(self):
        root = process(20)
        self.start_root(root)
        for code in (0, 5, 998):
            with self.subTest(code=code), patch('win32service.GetThreadDesktop',
                    side_effect=pywintypes.error(code, 'GetThreadDesktop', 'unreadable')):
                self.assertFalse(self.desktop.owns_process(process(99)))
                self.assertEqual(self.desktop.owns_process(root), code in (0, 5))

    def test_foreign_desktop_before_failed_thread_lookup_stays_rejected(self):
        root = process(20)
        self.thread_ids.return_value = (1, 2)
        self.start_root(root)
        with patch('win32service.GetThreadDesktop', side_effect=[
                Mock(), pywintypes.error(998, 'GetThreadDesktop', 'unreadable')]), \
                patch('win32service.GetUserObjectInformation', return_value='Default'):
            self.assertFalse(self.desktop.owns_process(root))

    def test_foreign_desktop_before_failed_object_lookup_stays_rejected(self):
        root = process(20)
        self.thread_ids.return_value = (1, 2)
        self.start_root(root)
        with patch('win32service.GetThreadDesktop', return_value=Mock()), \
                patch('win32service.GetUserObjectInformation', side_effect=[
                    'MacroFlowWorkspace-someone-else',
                    pywintypes.error(5, 'GetUserObjectInformation', 'denied')]):
            self.assertFalse(self.desktop.owns_process(root))

    def test_unexpected_error_after_own_desktop_is_fail_closed(self):
        root = process(20)
        self.thread_ids.return_value = (1, 2)
        self.start_root(root)
        with patch('win32service.GetThreadDesktop', side_effect=[
                Mock(), pywintypes.error(998, 'GetThreadDesktop', 'unreadable')]), \
                patch('win32service.GetUserObjectInformation', return_value=self.desktop.name):
            self.assertFalse(self.desktop.owns_process(root))

    def test_all_thread_evidence_orders_preserve_foreign_and_unexpected_failures(self):
        root = process(20)
        self.start_root(root)
        states = ('self', 'default', 'foreign', 'thread0', 'object0', 'thread5', 'object5', 'thread998', 'object998')
        for owned_source in (True, False):
            target = root if owned_source else process(99)
            for length in (1, 2, 3):
                for evidence in product(states, repeat=length):
                    thread_results, object_results = [], []
                    self.thread_ids.return_value = tuple(range(1, length + 1))
                    for state in evidence:
                        if state.startswith('thread'):
                            thread_results.append(pywintypes.error(int(state[6:]), 'GetThreadDesktop', 'unreadable'))
                        else:
                            thread_results.append(Mock())
                            if state.startswith('object'):
                                object_results.append(pywintypes.error(int(state[6:]), 'GetUserObjectInformation', 'unreadable'))
                            else:
                                object_results.append({'self': self.desktop.name, 'default': 'Default',
                                                       'foreign': 'MacroFlowWorkspace-other'}[state])
                    expected = ((owned_source or 'self' in evidence)
                                and not any(state in evidence for state in ('default', 'foreign', 'object0', 'thread998', 'object998')))
                    with self.subTest(source=owned_source, evidence=evidence), \
                            patch('win32service.GetThreadDesktop', side_effect=thread_results), \
                            patch('win32service.GetUserObjectInformation', side_effect=object_results):
                        self.assertEqual(self.desktop.owns_process(target), expected)

    def test_mixed_explicit_desktops_are_not_safe_to_own(self):
        root = process(20)
        self.thread_ids.return_value = (1, 2)
        self.start_root(root)
        with patch('win32service.GetThreadDesktop', return_value=Mock()), \
                patch('win32service.GetUserObjectInformation', side_effect=[self.desktop.name, 'Default']):
            self.assertFalse(self.desktop.owns_process(root))

    def test_pid_reuse_or_reused_parent_identity_never_inherits_ownership(self):
        root = process(20)
        self.start_root(root)
        reused = process(20, created=101)
        self.assertFalse(self.desktop.owns_process(reused))
        self.assertFalse(self.desktop.owns_process(process(21, parents=[reused])))

    def test_exited_native_launch_handle_cannot_register_a_recycled_pid(self):
        reused = process(20, created=101)
        self.start_root(reused, exit_code=0)
        self.assertFalse(self.desktop.owns_process(reused))

    def test_known_root_does_not_require_readable_parents(self):
        root = process(20)
        self.start_root(root)
        root.parents.side_effect = psutil.AccessDenied(20)
        self.assertTrue(self.desktop.owns_process(root))

    def test_process_exiting_during_threads_or_parent_lookup_is_skipped(self):
        root = process(20)
        self.start_root(root)
        exited_thread_scan = process(21, parents=[root])
        with patch('macroflow.execution.adventure_desktop.process_thread_ids', side_effect=psutil.NoSuchProcess(21)):
            self.assertFalse(self.desktop.owns_process(exited_thread_scan))
        exited_parent_scan = process(22)
        exited_parent_scan.parents.side_effect = psutil.NoSuchProcess(22)
        self.assertFalse(self.desktop.owns_process(exited_parent_scan))
        root.is_running.return_value = False
        self.assertFalse(self.desktop.owns_process(root))
        self.assertFalse(self.desktop.owns_process(process(23, parents=[root])))

    def test_exited_launch_identities_are_pruned(self):
        first = process(20)
        self.start_root(first)
        first.is_running.return_value = False
        second = process(30)
        self.start_root(second)
        self.assertEqual(set(self.desktop._launched_roots), {30})
        self.assertTrue(self.desktop.owns_process(second))

    def test_scoped_game_discovery_keeps_live_owned_root_and_lobby(self):
        root = process(20)
        self.start_root(root)
        launcher = process(21, parents=[root])
        lobby = process(22, parents=[launcher, root])
        exited = process(23)
        def thread_ids(pid):
            if pid == exited.pid:
                raise psutil.NoSuchProcess(pid)
            return (pid,)
        self.thread_ids.side_effect = thread_ids
        foreign = process(24)
        with patch.object(adventure_recovery, 'named_processes', return_value=iter([root, lobby, exited, foreign])), \
                patch.object(adventure_recovery, 'current_workspace', return_value=SimpleNamespace(desktop=self.desktop)):
            self.assertEqual(adventure_recovery.game_processes({'fixture.exe'}), [root, lobby])


if __name__ == '__main__':
    unittest.main()
