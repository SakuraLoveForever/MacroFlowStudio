"""Thread-ID-only metadata and desktop ownership failure boundaries, without UI."""
import ctypes
from ctypes import wintypes
import os
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import adventure_desktop
try:
    from macroflow.execution import process_threads
except ImportError:
    process_threads = None


class ProcessThreadIdsTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(process_threads, 'thread enumeration still collects CPU times while holding the GIL')

    def kernel(self, rows=((11, 100), (22, 200), (33, 100))):
        cursor = [0]
        def fill(pointer):
            entry = ctypes.cast(pointer, ctypes.POINTER(process_threads._THREADENTRY32)).contents
            self.assertEqual(entry.dwSize, ctypes.sizeof(process_threads._THREADENTRY32))
            if cursor[0] >= len(rows):
                return False
            entry.th32ThreadID, entry.th32OwnerProcessID = rows[cursor[0]]
            return True
        def first(snapshot, pointer):
            cursor[0] = 0
            return fill(pointer)
        def next_row(snapshot, pointer):
            cursor[0] += 1
            return fill(pointer)
        # Deliberately no OpenThread or GetThreadTimes capability.
        return SimpleNamespace(CreateToolhelp32Snapshot=Mock(return_value=123),
                               Thread32First=Mock(side_effect=first),
                               Thread32Next=Mock(side_effect=next_row), CloseHandle=Mock(return_value=True))

    def test_only_target_ids_fresh_snapshot_and_handle_closed(self):
        kernel = self.kernel()
        with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel) as load, \
                patch.object(process_threads.ctypes, 'get_last_error', return_value=18):
            self.assertEqual(process_threads.process_thread_ids(100), (11, 33))
            self.assertEqual(process_threads.process_thread_ids(200), (22,))
        self.assertEqual(load.call_count, 2)
        load.assert_called_with('kernel32', use_last_error=True)
        self.assertEqual(kernel.CreateToolhelp32Snapshot.call_count, 2)
        kernel.CreateToolhelp32Snapshot.assert_called_with(4, 0)
        self.assertEqual(kernel.CloseHandle.call_count, 2)
        kernel.CloseHandle.assert_called_with(123)

    def test_windows_structure_layout_and_full_width_handle_signatures(self):
        entry = process_threads._THREADENTRY32
        self.assertEqual(ctypes.sizeof(entry), 28)
        self.assertEqual([(name, kind, getattr(entry, name).offset) for name, kind in entry._fields_], [
            ('dwSize', wintypes.DWORD, 0), ('cntUsage', wintypes.DWORD, 4),
            ('th32ThreadID', wintypes.DWORD, 8), ('th32OwnerProcessID', wintypes.DWORD, 12),
            ('tpBasePri', wintypes.LONG, 16), ('tpDeltaPri', wintypes.LONG, 20),
            ('dwFlags', wintypes.DWORD, 24)])
        kernel = self.kernel()
        handle = 0x123456789 if ctypes.sizeof(wintypes.HANDLE) == 8 else 123
        kernel.CreateToolhelp32Snapshot.return_value = handle
        with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                patch.object(process_threads.ctypes, 'get_last_error', return_value=18):
            self.assertEqual(process_threads.process_thread_ids(100), (11, 33))
        self.assertEqual(kernel.CreateToolhelp32Snapshot.argtypes, [wintypes.DWORD, wintypes.DWORD])
        self.assertIs(kernel.CreateToolhelp32Snapshot.restype, wintypes.HANDLE)
        for function in (kernel.Thread32First, kernel.Thread32Next):
            self.assertEqual(function.argtypes, [wintypes.HANDLE, ctypes.POINTER(entry)])
            self.assertIs(function.restype, wintypes.BOOL)
        self.assertEqual(kernel.CloseHandle.argtypes, [wintypes.HANDLE])
        self.assertIs(kernel.CloseHandle.restype, wintypes.BOOL)
        self.assertEqual(ctypes.sizeof(wintypes.HANDLE), ctypes.sizeof(ctypes.c_void_p))
        kernel.Thread32First.assert_called_once()
        self.assertEqual(kernel.Thread32First.call_args.args[0], handle)
        kernel.CloseHandle.assert_called_once_with(handle)

    def test_empty_snapshot_and_no_target_rows_are_valid_empty_results(self):
        for rows in ((), ((11, 200),)):
            kernel = self.kernel(rows)
            with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                    patch.object(process_threads.ctypes, 'get_last_error', return_value=18):
                self.assertEqual(process_threads.process_thread_ids(100), ())
            kernel.CloseHandle.assert_called_once_with(123)

    def test_only_required_identity_fields_need_to_be_present_and_size_is_reset(self):
        kernel = self.kernel()
        original = kernel.Thread32First.side_effect
        def first(snapshot, pointer):
            result = original(snapshot, pointer)
            ctypes.cast(pointer, ctypes.POINTER(process_threads._THREADENTRY32)).contents.dwSize = 16
            return result
        kernel.Thread32First.side_effect = first
        with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                patch.object(process_threads.ctypes, 'get_last_error', return_value=18):
            self.assertEqual(process_threads.process_thread_ids(100), (11, 33))
        kernel.CloseHandle.assert_called_once_with(123)

    def test_truncated_identity_rejects_partial_results_and_launch_ownership(self):
        process = Mock(pid=100)
        process.is_running.return_value = True
        desktop = object.__new__(adventure_desktop.BackgroundDesktop)
        desktop.name = 'MacroFlowWorkspace-test'
        desktop._lock = threading.RLock()
        desktop._launched_roots = {process.pid: process}
        for stage in ('Thread32First', 'Thread32Next'):
            for size in (0, 12, 15):
                with self.subTest(stage=stage, size=size):
                    kernel = self.kernel()
                    original = getattr(kernel, stage).side_effect
                    def truncated(snapshot, pointer):
                        result = original(snapshot, pointer)
                        ctypes.cast(pointer, ctypes.POINTER(process_threads._THREADENTRY32)).contents.dwSize = size
                        return result
                    getattr(kernel, stage).side_effect = truncated
                    with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                            patch.object(process_threads.ctypes, 'get_last_error', return_value=18), \
                            self.assertRaises(OSError) as failure:
                        process_threads.process_thread_ids(100)
                    self.assertEqual(failure.exception.winerror, 13)
                    kernel.CloseHandle.assert_called_once_with(123)
                    kernel.CloseHandle.reset_mock()
                    with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                            patch.object(process_threads.ctypes, 'get_last_error', return_value=18), \
                            patch('win32service.GetThreadDesktop') as probe:
                        self.assertFalse(desktop.owns_process(process))
                    probe.assert_not_called()
                    kernel.CloseHandle.assert_called_once_with(123)
        process.parents.assert_not_called()

    def test_snapshot_failure_raises_without_closing_invalid_handle(self):
        kernel = self.kernel()
        kernel.CreateToolhelp32Snapshot.return_value = ctypes.c_void_p(-1).value
        with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                patch.object(process_threads.ctypes, 'get_last_error', return_value=5), \
                self.assertRaises(OSError) as raised:
            process_threads.process_thread_ids(100)
        self.assertEqual(raised.exception.winerror, 5)
        kernel.Thread32First.assert_not_called()
        kernel.CloseHandle.assert_not_called()

    def test_first_and_next_failures_raise_instead_of_returning_partial_ids(self):
        for stage in ('Thread32First', 'Thread32Next'):
            for code in (5, 6, 87, 998):
                with self.subTest(stage=stage, code=code):
                    kernel = self.kernel()
                    getattr(kernel, stage).side_effect = None
                    getattr(kernel, stage).return_value = False
                    with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                            patch.object(process_threads.ctypes, 'get_last_error', return_value=code), \
                            self.assertRaises(OSError) as raised:
                        process_threads.process_thread_ids(100)
                    self.assertEqual(raised.exception.winerror, code)
                    kernel.CloseHandle.assert_called_once_with(123)

    def test_current_process_ids_match_existing_metadata_without_touching_other_processes(self):
        stop, ready = threading.Event(), threading.Event()
        def own_worker():
            ready.set()
            stop.wait()
        worker = threading.Thread(target=own_worker, daemon=True)
        worker.start()
        self.assertTrue(ready.wait(2))
        try:
            expected = {thread.id for thread in psutil.Process(os.getpid()).threads()}
            actual = set(process_threads.process_thread_ids(os.getpid()))
            self.assertEqual(actual, expected)
            self.assertIn(threading.get_native_id(), actual)
            self.assertIn(worker.native_id, actual)
        finally:
            stop.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())


class ThreadMetadataOwnershipTests(unittest.TestCase):
    def test_native_snapshot_first_and_next_errors_reject_valid_launch_root(self):
        self.assertIsNotNone(process_threads)
        process = Mock(pid=100)
        process.is_running.return_value = True
        desktop = object.__new__(adventure_desktop.BackgroundDesktop)
        desktop.name = 'MacroFlowWorkspace-test'
        desktop._lock = threading.RLock()
        desktop._launched_roots = {process.pid: process}
        for stage in ('CreateToolhelp32Snapshot', 'Thread32First', 'Thread32Next'):
            for code in (5, 6, 87, 998):
                with self.subTest(stage=stage, code=code):
                    kernel = ProcessThreadIdsTests().kernel()
                    function = getattr(kernel, stage)
                    function.side_effect = None
                    function.return_value = (ctypes.c_void_p(-1).value
                                             if stage == 'CreateToolhelp32Snapshot' else False)
                    with patch.object(process_threads.ctypes, 'WinDLL', return_value=kernel), \
                            patch.object(process_threads.ctypes, 'get_last_error', return_value=code), \
                            patch('win32service.GetThreadDesktop') as probe:
                        self.assertFalse(desktop.owns_process(process))
                    probe.assert_not_called()
                    if stage == 'CreateToolhelp32Snapshot':
                        kernel.CloseHandle.assert_not_called()
                    else:
                        kernel.CloseHandle.assert_called_once_with(123)
        process.parents.assert_not_called()

    def test_enumeration_failure_rejects_ownership_even_with_matching_launch_provenance(self):
        process = Mock(pid=100)
        process.is_running.return_value = True
        desktop = object.__new__(adventure_desktop.BackgroundDesktop)
        desktop.name = 'MacroFlowWorkspace-test'
        desktop._lock = threading.RLock()
        desktop._launched_roots = {process.pid: process}
        for code in (5, 6, 87, 998):
            with self.subTest(code=code), \
                    patch.object(adventure_desktop, 'process_thread_ids',
                                 side_effect=ctypes.WinError(code), create=True), \
                    patch('win32service.GetThreadDesktop') as probe:
                self.assertFalse(desktop.owns_process(process))
                probe.assert_not_called()
        process.parents.assert_not_called()


if __name__ == '__main__':
    unittest.main()
