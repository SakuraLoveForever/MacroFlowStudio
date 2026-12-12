"""Pure log limits, safe retention and headless subprocess policy."""
import os
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.log_cleanup import LogCleanupService
from macroflow.services.log_store import SessionLogStore
from macroflow.core.log_preferences import log_preferences, log_cleanup_due


class HeadlessSubprocessTests(unittest.TestCase):
    def test_gui_snippets_are_blocked_but_pure_workers_are_allowed(self):
        from tests.run_headless import gui_subprocess_requested
        for code in ('from PySide6.QtWidgets import QApplication; app=QApplication([])',
                     'from PySide6.QtGui import QGuiApplication as App; App([])',
                     'import tkinter as tk; root=tk.Tk()',
                     'from macroflow.ui.app.main import MacroFlowApp',
                     'from PySide6.QtWidgets import QWidget; QWidget()'):
            with self.subTest(code=code):
                self.assertTrue(gui_subprocess_requested(['python.exe', '-X', 'utf8', '-c', code]))
        for code in ('print(123)', 'import multiprocessing; print(multiprocessing.cpu_count())',
                     'from PySide6.QtCore import QCoreApplication; QCoreApplication([])'):
            self.assertFalse(gui_subprocess_requested(['python.exe', '-c', code]))


class LogPreferenceTests(unittest.TestCase):
    def test_preference_options_and_cleanup_cadence_are_bounded(self):
        self.assertEqual(log_preferences({}), {'limit': 100, 'cleanup_days': 3, 'autoscroll': True})
        for value in (0, -1, 4000, 'all', 100.0):
            self.assertEqual(log_preferences({'log_display_limit': value})['limit'], 100)
        self.assertFalse(log_cleanup_due({'log_last_cleanup_at': 100}, now=100 + 2 * 86400))
        self.assertTrue(log_cleanup_due({'log_last_cleanup_at': 100}, now=100 + 3 * 86400))
        self.assertTrue(log_cleanup_due({'log_last_cleanup_at': 100, 'log_cleanup_days': 1},
                                        now=100 + 86400))

    def test_cleanup_deletes_only_old_logs_and_protects_current_session(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = SessionLogStore(root, now=datetime(2026, 10, 1))
            old = root / 'old' / 'old.log'
            old.parent.mkdir()
            recovery = old.with_suffix('.json')
            recovery.write_text('recovery')
            old.write_text('old')
            fresh = root / 'fresh.log'
            fresh.write_text('fresh')
            store.event_path.parent.mkdir(parents=True)
            store.event_path.write_text('current session')
            for path in (old, recovery, store.event_path):
                os.utime(path, (0, 0))
            removed = store.cleanup_old_logs(3)
            self.assertEqual(removed, [old])
            self.assertTrue(recovery.exists())
            self.assertTrue(fresh.exists())
            self.assertTrue(store.event_path.exists())

    def test_cleanup_skips_symbolic_files_and_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'logs'
            root.mkdir()
            outside = Path(temp) / 'outside'
            outside.mkdir()
            protected = outside / 'old.log'
            protected.write_text('outside')
            os.utime(protected, (0, 0))
            try:
                (root / 'linked.log').symlink_to(protected)
                (root / 'linked-folder').symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest('symbolic link creation is unavailable')
            store = SessionLogStore(root)
            self.assertEqual(store.cleanup_old_logs(3), [])
            self.assertTrue(protected.exists())
            self.assertTrue((root / 'linked.log').is_symlink())

    def test_cancelled_cleanup_never_deletes_a_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / 'old.log'
            old.write_text('keep')
            os.utime(old, (0, 0))
            stop = threading.Event()
            stop.set()
            self.assertEqual(SessionLogStore(root).cleanup_old_logs(3, stop_event=stop), [])
            self.assertTrue(old.exists())

    def test_cleanup_rechecks_cancellation_immediately_before_unlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old = root / 'old.log'
            old.write_text('keep')
            os.utime(old, (0, 0))
            stop = Mock()
            stop.is_set.side_effect = [False, True]
            self.assertEqual(SessionLogStore(root).cleanup_old_logs(3, stop_event=stop), [])
            self.assertTrue(old.exists())
            self.assertEqual(stop.is_set.call_count, 2)

    def test_shutdown_cancels_cleanup_and_worker_does_not_emit(self):
        from macroflow.ui.qt.context import AppContext
        context = SimpleNamespace(settings={}, _log_cleanup_timer=Mock(),
                                  log_store=Mock(), logCleanupFinished=Mock())
        context._log_cleanup = LogCleanupService(
            context.settings, context.log_store, finished=context.logCleanupFinished.emit,
            save_settings=Mock(), report_error=Mock(),
        )
        with patch('macroflow.core.log_cleanup.threading.Thread') as thread:
            AppContext._check_log_cleanup(context)
            target = thread.call_args.kwargs['target']
            AppContext._stop_log_cleanup(context)
            target()
        self.assertTrue(context._log_cleanup.stop_event.is_set())
        context._log_cleanup_timer.stop.assert_called_once()
        thread.return_value.join.assert_called_once_with(timeout=2)
        context.log_store.cleanup_old_logs.assert_not_called()
        context.logCleanupFinished.emit.assert_not_called()

    def test_filtered_event_eviction_removes_visible_old_match_without_rebuild(self):
        from tests.test_qt_logs_clear import FIXTURE, run_offscreen
        result = run_offscreen(FIXTURE + '''
for i in range(99):
    page._on_event(f'noise {i}')
page._flush_pending()
page.search.setText('工作流完成')
model = page.table.model()
assert model.rowCount() == 1
resets = []
model.modelReset.connect(lambda: resets.append(True))
page._on_event('ignored')
page._flush_pending()
assert model.rowCount() == 0 and not resets
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_context_preferences_persist_and_reject_unbounded_values_atomically(self):
        from macroflow.ui.qt.context import AppContext
        context = SimpleNamespace(settings={}, save_settings=Mock(),
                                  logPreferencesChanged=Mock(), _check_log_cleanup=Mock())
        AppContext.set_log_preferences(context, limit=500, cleanup_days=7, autoscroll=False)
        self.assertEqual(log_preferences(context.settings),
                         {'limit': 500, 'cleanup_days': 7, 'autoscroll': False})
        context.save_settings.assert_called_once()
        context._check_log_cleanup.assert_called_once()
        with self.assertRaises(ValueError):
            AppContext.set_log_preferences(context, limit=1000, cleanup_days=2)
        self.assertEqual(context.settings['log_display_limit'], 500)

    def test_background_cleanup_checks_cadence_and_persists_success(self):
        from macroflow.ui.qt.context import AppContext
        context = SimpleNamespace(settings={},
                                  log_store=Mock(), logCleanupFinished=Mock(), save_settings=Mock())
        context._log_cleanup = LogCleanupService(
            context.settings, context.log_store, finished=context.logCleanupFinished.emit,
            save_settings=context.save_settings, report_error=Mock(),
        )
        with patch('macroflow.core.log_cleanup.threading.Thread') as thread:
            AppContext._check_log_cleanup(context)
            target = thread.call_args.kwargs['target']
            target()
        context.log_store.cleanup_old_logs.assert_called_once_with(3, stop_event=context._log_cleanup.stop_event)
        context.logCleanupFinished.emit.assert_called_once()
        finished_at, error = context.logCleanupFinished.emit.call_args.args
        AppContext._finish_log_cleanup(context, finished_at, error)
        self.assertEqual(context.settings['log_last_cleanup_at'], finished_at)
        context.save_settings.assert_called_once()

    def test_failed_cleanup_does_not_advance_persisted_timestamp(self):
        from macroflow.ui.qt.context import AppContext
        context = SimpleNamespace(settings={},
                                  _append_log=Mock(), save_settings=Mock())
        context._log_cleanup = LogCleanupService(
            context.settings, Mock(), finished=Mock(),
            save_settings=context.save_settings, report_error=context._append_log,
        )
        AppContext._finish_log_cleanup(context, 12345.0, 'permission denied')
        self.assertNotIn('log_last_cleanup_at', context.settings)
        context.save_settings.assert_not_called()
        context._append_log.assert_called_once()

    def test_logs_page_appends_without_rebuilding_and_follows_latest(self):
        from tests.test_qt_logs_clear import FIXTURE, run_offscreen
        result = run_offscreen(FIXTURE + '''
view = page.table
view.resize(400, 100)
view.doItemsLayout()
model = view.model()
resets = []
model.modelReset.connect(lambda: resets.append(True))
for i in range(25):
    page._on_trace(f'action {i}')
page._on_event('latest')
page._flush_pending()
bar = view.verticalScrollBar()
assert bar.maximum() > 0 and bar.value() == bar.maximum()
assert model.index(model.rowCount() - 1, 2).data() == 'latest'
assert not resets
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
