"""Atomic JSON replacement must tolerate short Windows reader/delete-share conflicts."""
import ctypes
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from macroflow.core import storage


def windows_error(code):
    error = PermissionError('temporary Windows replace conflict')
    error.winerror = code
    return error


class AtomicJsonWriteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / 'app_settings.json'
        self.path.write_text('{"old": true}', encoding='utf-8')

    def test_transient_windows_errors_retry_same_complete_document(self):
        original_replace = os.replace
        for code in (5, 32, 33):
            with self.subTest(winerror=code):
                error = windows_error(code)
                sources = []
                def conflict_then_replace(source, target):
                    sources.append(source)
                    self.assertEqual(json.loads(Path(source).read_text('utf-8')), {'progress': 3})
                    if len(sources) < 3:
                        raise error
                    original_replace(source, target)
                with patch.object(storage.os, 'replace', side_effect=conflict_then_replace), \
                     patch.object(storage.time, 'sleep') as sleep:
                    storage._write_json(self.path, {'progress': 3})
                self.assertEqual(sources, [sources[0]] * 3)
                self.assertEqual(sleep.call_count, 2)
                self.assertEqual(json.loads(self.path.read_text('utf-8')), {'progress': 3})
                self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_permanent_windows_conflict_is_bounded_and_keeps_old_document(self):
        error = windows_error(5)
        with patch.object(storage.os, 'replace', side_effect=error) as replace, \
             patch.object(storage.time, 'sleep') as sleep:
            with self.assertRaises(PermissionError) as raised:
                storage._write_json(self.path, {'progress': 3})
        self.assertIs(raised.exception, error)
        self.assertEqual(replace.call_count, 6)
        self.assertEqual(sleep.call_count, 5)
        self.assertAlmostEqual(sum(call.args[0] for call in sleep.call_args_list), .31)
        self.assertEqual(json.loads(self.path.read_text('utf-8')), {'old': True})
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_other_os_errors_propagate_without_retry_or_temporary_leak(self):
        for error in (OSError('disk full'), windows_error(87), PermissionError('not Windows')):
            with self.subTest(error=str(error)):
                with patch.object(storage.os, 'replace', side_effect=error) as replace, \
                     patch.object(storage.time, 'sleep') as sleep:
                    with self.assertRaises(OSError) as raised:
                        storage._write_json(self.path, {'progress': 3})
                self.assertIs(raised.exception, error)
                replace.assert_called_once()
                sleep.assert_not_called()
                self.assertEqual(json.loads(self.path.read_text('utf-8')), {'old': True})
                self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_serialization_failure_preserves_old_file_and_cleans_temporary(self):
        with self.assertRaises(TypeError):
            storage._write_json(self.path, {'invalid': object()})
        self.assertEqual(json.loads(self.path.read_text('utf-8')), {'old': True})
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_settings_publish_only_after_replacement_succeeds(self):
        settings = {'old': True}
        error = windows_error(5)
        original_replace = os.replace
        calls = []
        def replace(source, target):
            self.assertEqual(settings, {'old': True})
            calls.append(source)
            if len(calls) == 1:
                raise error
            original_replace(source, target)
        with patch.object(storage, 'SETTINGS_PATH', self.path), \
             patch.object(storage.os, 'replace', side_effect=replace), \
             patch.object(storage.time, 'sleep'):
            storage.update_app_settings(settings, {'progress': 3})
        self.assertEqual(settings, {'old': True, 'progress': 3})
        with patch.object(storage, 'SETTINGS_PATH', self.path), \
             patch.object(storage.os, 'replace', side_effect=error), \
             patch.object(storage.time, 'sleep'):
            with self.assertRaises(PermissionError):
                storage.update_app_settings(settings, {'progress': 4})
        self.assertEqual(settings, {'old': True, 'progress': 3})
        self.assertEqual(json.loads(self.path.read_text('utf-8')), settings)
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    @unittest.skipUnless(os.name == 'nt', 'Windows delete-sharing semantics')
    def test_real_reader_without_delete_sharing_released_during_save(self):
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(self.path), 0x80000000, 1 | 2, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        closed = threading.Event()
        def release():
            kernel.CloseHandle(handle)
            closed.set()
        original_replace = os.replace
        conflicts, timer = [], None
        def replace(source, target):
            nonlocal timer
            try:
                original_replace(source, target)
            except OSError as error:
                conflicts.append(error.winerror)
                if timer is None:
                    timer = threading.Timer(.02, release)
                    timer.start()
                raise
        try:
            with patch.object(storage.os, 'replace', side_effect=replace):
                storage._write_json(self.path, {'progress': 3})
        finally:
            if timer is not None:
                timer.join()
            else:
                release()
        self.assertTrue(closed.is_set())
        self.assertEqual(conflicts[0], 5)
        self.assertEqual(json.loads(self.path.read_text('utf-8')), {'progress': 3})
        self.assertEqual(list(self.folder.iterdir()), [self.path])


if __name__ == '__main__':
    unittest.main()
