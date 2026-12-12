"""Log cleanup lifecycle without constructing the application context or Qt objects."""
import threading
import unittest
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.core.log_cleanup import LogCleanupService


class LogCleanupTests(unittest.TestCase):
    def test_standalone_import_does_not_load_application_dependencies(self):
        source = str(Path(__file__).resolve().parents[1] / 'src')
        code = f'''
import sys
sys.path.insert(0, {source!r})
from macroflow.core.log_cleanup import LogCleanupService
for prefix in ('PySide6', 'tkinter', 'PIL', 'numpy', 'macroflow.services',
               'macroflow.ui', 'macroflow.input', 'macroflow.execution'):
    assert not any(name == prefix or name.startswith(prefix + '.') for name in sys.modules), prefix
print('stdlib-only log cleanup import: OK')
'''
        result = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), 'stdlib-only log cleanup import: OK')

    def setUp(self):
        self.settings = {'log_last_cleanup_at': 100, 'log_cleanup_days': 3}
        self.store = Mock()
        self.finished = []
        self.saved = []
        self.errors = []
        self.service = LogCleanupService(
            self.settings, self.store,
            finished=lambda at, error: self.finished.append((at, error)),
            save_settings=lambda: self.saved.append(dict(self.settings)),
            report_error=self.errors.append,
        )

    def test_not_due_does_not_start_cleanup(self):
        self.service.check(now=100 + 2 * 86400)
        self.assertIsNone(self.service.thread)
        self.assertEqual(self.finished, [])

    def test_due_cleanup_keeps_timestamp_until_main_thread_completion(self):
        with patch('macroflow.core.log_cleanup.time.time', return_value=300000):
            self.service.check(now=100 + 3 * 86400)
            self.service.thread.join(timeout=2)
        self.assertFalse(self.service.thread.is_alive())
        self.store.cleanup_old_logs.assert_called_once_with(3, stop_event=self.service.stop_event)
        self.assertEqual(self.finished, [(300000, '')])
        self.assertEqual(self.settings['log_last_cleanup_at'], 100)
        self.service.finish(*self.finished[0])
        self.assertEqual(self.settings['log_last_cleanup_at'], 300000)
        self.assertEqual(self.saved, [self.settings])

    def test_failure_reports_error_without_persisting_timestamp(self):
        self.store.cleanup_old_logs.side_effect = OSError('permission denied')
        self.service.check(now=100 + 3 * 86400)
        self.service.thread.join(timeout=2)
        self.assertEqual(self.finished[0][1], 'permission denied')
        self.service.finish(*self.finished[0])
        self.assertEqual(self.settings['log_last_cleanup_at'], 100)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.errors, ['日志自动清理失败：permission denied'])

    def test_in_flight_cleanup_is_not_started_twice(self):
        started, release = threading.Event(), threading.Event()

        def cleanup(*args, **kwargs):
            started.set()
            release.wait(timeout=2)

        self.store.cleanup_old_logs.side_effect = cleanup
        self.service.check(now=100 + 3 * 86400)
        try:
            self.assertTrue(started.wait(timeout=2))
            first = self.service.thread
            self.service.check(now=100 + 3 * 86400)
            self.assertIs(self.service.thread, first)
        finally:
            release.set()
            self.service.stop()
        self.assertEqual(self.store.cleanup_old_logs.call_count, 1)

    def test_shutdown_cancels_running_cleanup_and_discards_completion(self):
        started = threading.Event()

        def cleanup(days, *, stop_event):
            started.set()
            stop_event.wait(timeout=2)

        self.store.cleanup_old_logs.side_effect = cleanup
        self.service.check(now=100 + 3 * 86400)
        self.assertTrue(started.wait(timeout=2))
        self.service.stop()
        self.assertTrue(self.service.stop_event.is_set())
        self.assertFalse(self.service.thread.is_alive())
        self.assertEqual(self.finished, [])
        self.service.finish(300000, '')
        self.service.check(now=100 + 3 * 86400)
        self.assertEqual(self.settings['log_last_cleanup_at'], 100)
        self.assertEqual(self.saved, [])
        self.assertEqual(self.store.cleanup_old_logs.call_count, 1)

    def test_shutdown_before_worker_starts_never_cleans_or_emits(self):
        with patch('macroflow.core.log_cleanup.threading.Thread') as thread:
            self.service.check(now=100 + 3 * 86400)
            worker = thread.call_args.kwargs['target']
            self.service.stop()
            worker()
        self.store.cleanup_old_logs.assert_not_called()
        self.assertEqual(self.finished, [])

    def test_destroyed_signal_receiver_does_not_crash_cleanup_worker(self):
        self.service.finished = Mock(side_effect=RuntimeError('receiver deleted'))
        with patch('macroflow.core.log_cleanup.threading.Thread') as thread:
            self.service.check(now=100 + 3 * 86400)
            thread.call_args.kwargs['target']()
        self.assertEqual(self.settings['log_last_cleanup_at'], 100)
        self.assertEqual(self.saved, [])
