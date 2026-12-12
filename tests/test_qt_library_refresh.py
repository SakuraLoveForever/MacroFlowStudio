"""QtCore-only bridge harness: no AppContext business initialization or windows."""
from pathlib import Path
from threading import Event, get_ident
import time
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject

from macroflow.ui.qt.context import AppContext


class RefreshContext(AppContext):
    def __init__(self, loader):
        QObject.__init__(self)
        self.settings = {'root': 'before'}
        self.library = ['old']
        self.autoroute_catalog = ()
        self.script_session = object()
        self.workflow_session = object()
        self._append_log = Mock()
        with patch('macroflow.ui.qt.context.discover_library', loader), \
                patch('macroflow.ui.qt.context.autoroute_catalog', return_value=()):
            self._setup_library_refresh()


class QtLibraryRefreshTests(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance()
        if self.app is None:
            self.app = QCoreApplication([])
            self.addCleanup(self.app.shutdown)

    def finish_events(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
        self.assertTrue(predicate())

    def test_owner_publishes_complete_result_only_after_queued_delivery_and_keeps_documents(self):
        worker_threads, published, statuses = [], [], []
        entered, release, sent = Event(), Event(), Event()
        def load(*_args, **_kwargs):
            worker_threads.append(get_ident())
            entered.set()
            self.assertTrue(release.wait(2))
            return ['complete', 'snapshot']
        context = RefreshContext(load)
        self.addCleanup(context._library_refresh.close)
        self.addCleanup(release.set)
        sessions = context.script_session, context.workflow_session
        context.libraryChanged.connect(lambda: published.append((get_ident(), list(context.library))))
        context.statusChanged.connect(statuses.append)
        original = context._library_refresh.finished
        def finished(*args):
            original(*args)
            sent.set()
        context._library_refresh.finished = finished
        self.assertTrue(context.start_library_refresh())
        self.assertTrue(entered.wait(2))
        self.assertEqual(context.library, ['old'])
        release.set()
        self.assertTrue(sent.wait(2))
        self.assertEqual(published, [])
        self.finish_events(lambda: not context.library_refresh_running)
        self.assertEqual(published, [(get_ident(), ['complete', 'snapshot'])])
        self.assertNotEqual(worker_threads[0], get_ident())
        self.assertEqual((context.script_session, context.workflow_session), sessions)
        self.assertEqual(statuses, [])

    def test_cancel_error_settings_change_sync_refresh_and_close_keep_old_or_newer_list(self):
        for outcome in ('cancel', 'error', 'settings', 'sync', 'close'):
            with self.subTest(outcome=outcome):
                entered, release, sent = Event(), Event(), Event()
                def load(*_args, **_kwargs):
                    entered.set()
                    self.assertTrue(release.wait(2))
                    if outcome == 'error':
                        raise ValueError('original scan detail')
                    return ['stale']
                context = RefreshContext(load)
                notices, statuses = [], []
                context.noticeRequested.connect(lambda text, *_: notices.append(text))
                context.statusChanged.connect(statuses.append)
                original = context._library_refresh.finished
                def finished(*args):
                    original(*args)
                    sent.set()
                context._library_refresh.finished = finished
                self.addCleanup(context._library_refresh.close)
                self.addCleanup(release.set)
                context.start_library_refresh()
                self.assertTrue(entered.wait(2))
                if outcome == 'cancel':
                    self.assertTrue(context.cancel_library_refresh())
                elif outcome == 'settings':
                    from macroflow.core import storage
                    context.settings[storage.SCRIPT_CATEGORY_DIRS[0][1]] = 'after'
                elif outcome == 'sync':
                    context._library_refresh.loader = lambda *_a, **_k: ['newer']
                    context.refresh_library()
                elif outcome == 'close':
                    context._library_refresh.close()
                release.set()
                self.assertTrue(sent.wait(2))
                self.finish_events(lambda: not context.library_refresh_running)
                self.app.processEvents()
                self.assertEqual(context.library, ['newer'] if outcome == 'sync' else ['stale'] if outcome == 'settings' else ['old'])
                self.assertEqual(statuses, [])
                if outcome == 'error':
                    self.assertIn('original scan detail', notices[-1])
                if outcome == 'cancel':
                    self.assertIn('取消', notices[-1])
                if outcome in ('sync', 'settings'):
                    self.assertEqual(notices, [])  # Automatic rebuild must not overwrite submit feedback.
                if outcome == 'close':
                    self.assertEqual(notices, [])

    def test_thread_start_failure_reports_original_error_and_idle(self):
        context = RefreshContext(lambda *_args, **_kwargs: [])
        notices, states = [], []
        context.noticeRequested.connect(lambda text, *_: notices.append(text))
        context.libraryRefreshChanged.connect(lambda: states.append(context.library_refresh_running))
        with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=RuntimeError('thread detail')):
            self.assertFalse(context.start_library_refresh())
        self.assertFalse(context.library_refresh_running)
        self.assertIn('thread detail', notices[-1])
        self.assertEqual(context.library, ['old'])
        self.assertEqual(states, [False])

    def test_empty_exception_is_still_failure_not_a_none_library(self):
        sent = Event()
        def load(*_args, **_kwargs):
            raise ValueError()
        context = RefreshContext(load)
        notices = []
        context.noticeRequested.connect(lambda text, *_: notices.append(text))
        original = context._library_refresh.finished
        def finished(*args):
            original(*args)
            sent.set()
        context._library_refresh.finished = finished
        context.start_library_refresh()
        self.assertTrue(sent.wait(2))
        self.finish_events(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, ['old'])
        self.assertIn('ValueError', notices[-1])

    def test_same_path_python_save_invalidates_scan_even_when_save_skips_library_refresh(self):
        for fails in (False, True):
            with self.subTest(fails=fails):
                entered, release, sent = Event(), Event(), Event()
                def load(*_args, **_kwargs):
                    entered.set()
                    self.assertTrue(release.wait(2))
                    return ['stale python metadata']
                context = RefreshContext(load)
                context.recording = Mock(running=False)
                context.save_settings = Mock()
                context.refresh_library = Mock()
                original = context._library_refresh.finished
                def finished(*args):
                    original(*args)
                    sent.set()
                context._library_refresh.finished = finished
                self.addCleanup(release.set)
                context.start_library_refresh()
                self.assertTrue(entered.wait(2))
                with patch('macroflow.ui.qt.context.autoroute_catalog', return_value=()), \
                        patch('macroflow.ui.qt.context.save_script_document',
                           side_effect=ValueError('save failed') if fails else None,
                           return_value=Path('existing.py')):
                    if fails:
                        with self.assertRaisesRegex(ValueError, 'save failed'):
                            context.save_script()
                    else:
                        context.save_script()
                context.refresh_library.assert_not_called()
                release.set()
                self.assertTrue(sent.wait(2))
                self.finish_events(lambda: not context.library_refresh_running)
                self.assertEqual(context.library, ['old'])

    def test_destroying_qobject_closes_service_without_waiting_for_blocked_worker(self):
        from shiboken6 import delete
        entered, release, sent = Event(), Event(), Event()
        def load(*_args, **_kwargs):
            entered.set()
            self.assertTrue(release.wait(2))
            return ['late']
        context = RefreshContext(load)
        refresh = context._library_refresh
        original = refresh.finished
        def finished(*args):
            try:
                original(*args)
            finally:
                sent.set()
        refresh.finished = finished
        self.addCleanup(release.set)
        context.start_library_refresh()
        self.assertTrue(entered.wait(2))
        delete(context)
        self.assertFalse(release.is_set())
        self.assertFalse(refresh.running)
        self.assertFalse(refresh.start({}))
        release.set()
        self.assertTrue(sent.wait(2))

    def test_same_metadata_workflow_save_during_scan_keeps_edited_session(self):
        # JSON workflow catalog does not index steps, so unchanged metadata needs
        # no scan invalidation or altered synchronous save callback contract.
        import tempfile
        from macroflow.core import storage
        from macroflow.services.library import LibraryItem
        from macroflow.services.session import WorkflowSession
        entered, release, sent = Event(), Event(), Event()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'saved.json'
            path.write_text('{"name":"saved","steps":[]}', encoding='utf-8')
            entry = LibraryItem('workflow', path, 'saved', '', str(path.parent))
            def load(*_args, **_kwargs):
                entered.set()
                self.assertTrue(release.wait(2))
                return [entry]
            context = RefreshContext(load)
            context.library = [entry]
            context.workflow_session = WorkflowSession.load(path)
            session = context.workflow_session
            session.workflow.name = 'edited document title'
            context.save_settings = Mock()
            context.refresh_library = Mock()
            original = context._library_refresh.finished
            def finished(*args):
                original(*args)
                sent.set()
            context._library_refresh.finished = finished
            self.addCleanup(release.set)
            context.start_library_refresh()
            self.assertTrue(entered.wait(2))
            with patch.object(storage, 'script_category_from_dir', return_value=''):
                context.save_workflow(path)
            context.refresh_library.assert_not_called()
            release.set()
            self.assertTrue(sent.wait(2))
            self.finish_events(lambda: not context.library_refresh_running)
            self.assertIs(context.workflow_session, session)
            self.assertEqual(session.workflow.name, 'edited document title')
            self.assertEqual(context.library, [entry])
