"""Session writer contract and the measured redundant-mkdir regression."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from macroflow.services.log_store import (
    EVENT_LOG_HEADER, GLOBAL_LOG_HEADER, TRACE_LOG_HEADER, SessionLogStore,
)


class LogWriterTests(unittest.TestCase):
    def setUp(self):
        work = Path('.tmp/macro-log-writer/tests')
        work.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work))) / 'logs'
        self.store = SessionLogStore(self.root, now=datetime(2026, 12, 2, 10, 20, 30, 456000),
                                     clock=lambda: 100.0)
        self.enterContext(patch.object(SessionLogStore, '_stamp', return_value='10:20:30'))
        self.enterContext(patch.object(SessionLogStore, '_cursor_text', return_value='[鼠标 12,34]'))

    def test_existing_file_appends_without_recreating_directory(self):
        self.store.event('first')
        original = Path.mkdir
        calls = []
        def mkdir(path, *args, **kwargs):
            calls.append(path)
            return original(path, *args, **kwargs)
        with patch.object(Path, 'mkdir', mkdir):
            line = self.store.event('second')
        self.assertEqual(calls, [])
        self.assertTrue(self.store.event_path.read_text(encoding='utf-8').endswith(line))

    def test_missing_streams_create_headers_and_are_immediately_readable(self):
        line = self.store.event(' 事件\n多行 ')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + line)
        trace = self.store.trace('  action\n第二行 ', module_detail=True)
        self.assertEqual(self.store.trace_path.read_text(encoding='utf-8'), TRACE_LOG_HEADER + trace + '\n')
        global_line = self.store.global_event('workflow', ' 全局 ')
        self.assertEqual(self.store.global_path.read_text(encoding='utf-8'),
                         GLOBAL_LOG_HEADER + '[workflow] ' + global_line + '\n')
        self.assertEqual(self.store.event('  '), '')
        self.assertEqual(self.store.trace('\n'), '')

    def test_deleted_file_and_directory_are_recreated_on_next_write(self):
        self.store.event('first')
        self.store.event_path.unlink()
        second = self.store.event('second')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + second)
        self.store.event_path.unlink()
        self.store.directory.rmdir()
        self.root.rmdir()
        third = self.store.event('third')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + third)

    def test_existing_empty_file_does_not_gain_a_header(self):
        self.store.directory.mkdir(parents=True)
        self.store.event_path.touch()
        line = self.store.event('empty')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), line)

    def test_external_rewrite_and_rename_use_current_path_not_an_old_handle(self):
        self.store.event('first')
        self.store.event_path.write_text('external\n', encoding='utf-8')
        second = self.store.event('second')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), 'external\n' + second)
        moved = self.store.event_path.with_suffix('.moved')
        self.store.event_path.rename(moved)
        third = self.store.event('third')
        self.assertEqual(moved.read_text(encoding='utf-8'), 'external\n' + second)
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + third)

    def test_directory_failure_keeps_existing_error_behavior_and_recovers(self):
        self.root.parent.mkdir(parents=True, exist_ok=True)
        self.root.write_text('not a directory', encoding='utf-8')
        self.assertIn('first', self.store.event('first'))
        self.assertFalse(self.store.event_path.exists())
        self.root.unlink()
        line = self.store.event('second')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + line)

    def test_only_oserror_is_suppressed_and_next_write_can_recover(self):
        with patch.object(Path, 'open', side_effect=PermissionError('denied')):
            self.assertIn('first', self.store.event('first'))
        second = self.store.event('second')
        self.assertEqual(self.store.event_path.read_text(encoding='utf-8'), EVENT_LOG_HEADER + second)
        with patch.object(Path, 'open', side_effect=ValueError('unexpected')):
            with self.assertRaisesRegex(ValueError, 'unexpected'):
                self.store.trace('visible error')

    def test_dedup_exact_boundary_and_flush_summary_once(self):
        clock = [100.0]
        self.store._clock = lambda: clock[0]
        first = self.store.event('same')
        clock[0] = 129.999
        self.assertEqual(self.store.event('same'), '')
        clock[0] = 130.0
        line = self.store.event('same')
        self.assertIn('重复 1 次', line)
        self.assertTrue(line.endswith(first))
        self.assertEqual(self.store.event('same'), '')
        self.store.flush()
        after = self.store.event_path.read_bytes()
        self.assertEqual(after.decode('utf-8').count('已合并'), 2)
        self.store.flush()
        self.assertEqual(self.store.event_path.read_bytes(), after)

    def test_cleanup_protects_all_current_streams_and_keeps_them_writable(self):
        self.store.event('first')
        self.store.trace('trace')
        self.store.global_event('script', 'global')
        paths = (self.store.event_path, self.store.trace_path, self.store.global_path)
        old = self.store.directory / 'old.log'
        old.write_text('old', encoding='utf-8')
        for path in (*paths, old):
            os.utime(path, (0, 0))
        self.assertEqual(self.store.cleanup_old_logs(3, now=1_000_000), [old.resolve()])
        self.assertTrue(all(p.exists() for p in paths))
        self.assertIn('second', self.store.event('second'))

    def test_concurrent_writers_use_the_same_lock_and_preserve_complete_lines(self):
        first_inside = threading.Event()
        second_attempted = threading.Event()
        release = threading.Event()
        second_done = threading.Event()
        lock = threading.Lock()
        errors = []
        records = {}
        returned = {'first': [], 'second': []}
        store = self.store
        original = store._append
        class ObservedLock:
            def __enter__(self):
                if threading.current_thread().name == 'second':
                    second_attempted.set()
                lock.acquire()
            def __exit__(self, *exc):
                lock.release()
        store._lock = ObservedLock()
        def append(path, header, text):
            if threading.current_thread().name == 'first':
                first_inside.set()
                if not release.wait(5):
                    raise AssertionError('writer release timed out')
            original(path, header, text)
            records.setdefault(path, [header, []])[1].append(text)
        store._append = append
        def write(name):
            try:
                for i in range(30):
                    returned[name].append(store.event(f'{name} event {i}'))
                    returned[name].append(store.trace(f'{name} trace {i}'))
                    returned[name].append(store.global_event('workflow', f'{name} global {i}'))
                if name == 'second':
                    second_done.set()
            except BaseException as error:
                errors.append(error)
        first = threading.Thread(target=write, args=('first',), name='first')
        second = threading.Thread(target=write, args=('second',), name='second')
        first.start()
        try:
            self.assertTrue(first_inside.wait(5))
            second.start()
            self.assertTrue(second_attempted.wait(5))
            self.assertFalse(second_done.is_set())
        finally:
            release.set()
            first.join(5)
            if second.ident is not None:
                second.join(5)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        for name, lines in returned.items():
            self.assertEqual(len(lines), 90)
            for index in range(30):
                self.assertEqual(lines[index * 3], f'[10:20:30] [鼠标 12,34] {name} event {index}\n')
                self.assertEqual(lines[index * 3 + 1], f'[10:20:30] {name} trace {index}')
                self.assertTrue(lines[index * 3 + 2].endswith(f' | {name} global {index}'))
        for path, (header, lines) in records.items():
            self.assertEqual(len(lines), 60)
            self.assertEqual(path.read_text(encoding='utf-8'), header + ''.join(lines))

    def test_concurrent_repeats_return_one_line_and_flush_the_complete_count(self):
        start = threading.Barrier(3)
        returned = [[], []]
        errors = []
        def write(index):
            try:
                start.wait(timeout=5)
                returned[index].extend(self.store.event('same') for _ in range(100))
            except BaseException as error:
                errors.append(error)
        threads = [threading.Thread(target=write, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        start.wait(timeout=5)
        for thread in threads:
            thread.join(5)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        lines = [line for batch in returned for line in batch]
        self.assertEqual(len(lines), 200)
        self.assertEqual(sum(bool(line) for line in lines), 1)
        self.store.flush()
        text = self.store.event_path.read_text(encoding='utf-8')
        self.assertEqual(text.count('重复 199 次，已合并'), 1)
        self.assertEqual(text.count('[10:20:30] [鼠标 12,34] same'), 2)
