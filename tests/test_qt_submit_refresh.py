"""Submit-triggered refresh contracts using QtCore and controlled workers only."""
from pathlib import Path
from queue import Queue
from threading import Event, get_ident
from tempfile import TemporaryDirectory
import time
import json
import zipfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject

from macroflow.core import storage
from macroflow.services.library import LibraryItem
from macroflow.services.library_refresh import LibraryRefresh, LibrarySnapshot
from macroflow.ui.qt.context import AppContext


class DeferredThread:
    workers = None

    def __init__(self, *, target, **_):
        self.target = target
        self.workers.append(self)

    def start(self):
        pass


class RequiredRefreshTests(unittest.TestCase):
    def make_refresh(self):
        self.workers, self.calls, self.completed = [], [], Queue()
        DeferredThread.workers = self.workers
        def load(settings, **_):
            self.calls.append(('load', settings))
            return [settings['root']]
        def catalog(items, **_):
            self.calls.append(('catalog', list(items)))
            return tuple(items)
        refresh = LibraryRefresh(lambda *args: self.completed.put(args), loader=load,
                                 catalog_builder=catalog, thread_factory=DeferredThread)
        self.addCleanup(refresh.close)
        return refresh

    def finish(self, refresh, index):
        self.workers[index].target()
        return refresh.finish(*self.completed.get_nowait())

    def test_required_requests_coalesce_and_do_not_start_second_worker_before_finish(self):
        refresh = self.make_refresh()
        refresh.request({'root': 'first'})
        refresh.request({'root': 'second'})
        refresh.request({'root': 'latest'})
        self.assertFalse(refresh.cancelling, 'A queued rebuild remains cancellable from the existing button')
        self.assertEqual(len(self.workers), 1)
        self.assertTrue(self.finish(refresh, 0).discarded)
        self.assertEqual(len(self.workers), 2)
        result = self.finish(refresh, 1)
        self.assertEqual(result.snapshot, LibrarySnapshot(['latest'], ('latest',)))
        self.assertEqual(self.calls, [('load', {'root': 'latest'}), ('catalog', ['latest'])])

    def test_catalog_only_uses_snapshot_but_active_full_request_keeps_full_strength(self):
        refresh = self.make_refresh()
        refresh.request({'root': 'first'}, items=['native'])
        self.assertEqual(self.finish(refresh, 0).snapshot.items, ['native'])
        self.assertEqual(self.calls, [('catalog', ['native'])])
        refresh.start({'root': 'manual full'})
        refresh.request({'root': 'newest'}, items=['stale list'])
        previous = self.finish(refresh, 1)
        self.assertFalse(previous.required, 'Read the completed manual job, not its already-started required successor')
        latest = self.finish(refresh, 2)
        self.assertTrue(latest.required)
        self.assertEqual(latest.snapshot.items, ['newest'])

    def test_failed_save_invalidation_preserves_preceding_required_full_request(self):
        refresh = self.make_refresh()
        refresh.request({'root': 'saved earlier'})
        refresh.invalidate()
        self.assertTrue(self.finish(refresh, 0).discarded)
        self.assertTrue(refresh.running)
        self.assertEqual(self.finish(refresh, 1).snapshot.items, ['saved earlier'])

    def test_pending_full_is_not_downgraded_by_catalog_only_and_settings_are_copied(self):
        refresh = self.make_refresh()
        settings = {'root': 'initial'}
        refresh.request(settings, items=['native'])
        refresh.request({'root': 'full'})
        settings = {'root': 'latest'}
        refresh.request(settings, items=['stale'])
        settings['root'] = 'mutated'
        self.finish(refresh, 0)
        self.assertEqual(self.finish(refresh, 1).snapshot.items, ['latest'])

    def test_user_cancel_clears_pending_and_new_submit_can_restart(self):
        refresh = self.make_refresh()
        refresh.request({'root': 'first'})
        refresh.request({'root': 'pending'})
        self.assertTrue(refresh.cancel())
        result = self.finish(refresh, 0)
        self.assertTrue(result.cancelled)
        self.assertFalse(result.discarded, 'Explicit cancellation must remain visible to the owner')
        self.assertFalse(refresh.running)
        self.assertEqual(len(self.workers), 1)
        refresh.request({'root': 'after cancel'})
        self.assertEqual(self.finish(refresh, 1).snapshot.items, ['after cancel'])

    def test_restart_start_failure_is_reported_and_close_discards_pending(self):
        refresh = self.make_refresh()
        refresh.request({'root': 'first'})
        refresh.request({'root': 'pending'})
        with patch.object(DeferredThread, 'start', side_effect=RuntimeError('cannot start worker')):
            result = self.finish(refresh, 0)
        self.assertIn('cannot start worker', result.error)
        self.assertFalse(result.discarded)
        self.assertFalse(refresh.running)
        refresh.request({'root': 'again'})
        refresh.request({'root': 'never'})
        refresh.close()
        self.workers[-1].target()
        self.assertIsNone(refresh.finish(*self.completed.get_nowait()))
        self.assertFalse(refresh.request({'root': 'closed'}))


class SubmitContext(AppContext):
    def __init__(self, loader, builder):
        QObject.__init__(self)
        self.settings = {}
        self.library = []
        self.autoroute_catalog = ()
        self.recording = Mock(running=False)
        self.script_session = Mock()
        self.save_settings = Mock()
        self._append_log = Mock()
        with patch('macroflow.ui.qt.context.discover_library', loader), \
                patch('macroflow.ui.qt.context.autoroute_catalog', builder):
            self._setup_library_refresh()


class QtSubmitRefreshTests(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance()
        if self.app is None:
            self.app = QCoreApplication([])
            self.addCleanup(self.app.shutdown)

    def drain(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
        self.assertTrue(predicate())

    def test_refresh_returns_before_loader_and_publication_is_atomic_on_owner(self):
        entered, release = Event(), Event()
        owner, builders, published = get_ident(), [], []
        def load(*_, **__):
            entered.set()
            self.assertTrue(release.wait(3))
            return ['fresh']
        def catalog(items, **_):
            builders.append(get_ident())
            return ('complete catalog',)
        context = SubmitContext(load, catalog)
        self.addCleanup(context._library_refresh.close)
        self.addCleanup(release.set)
        context.libraryChanged.connect(lambda: published.append((get_ident(), context.library, context.autoroute_catalog)))
        context.refresh_library()
        self.assertTrue(entered.wait(3))
        self.assertEqual(context.library, [])
        self.assertTrue(context.library_refresh_running)
        context.settings['last_script_path'] = 'opened after submit.py'
        release.set()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(published, [(owner, ['fresh'], ('complete catalog',))])
        self.assertNotEqual(builders, [owner])

    def test_workflow_entry_avoids_catalog_and_survives_older_scan_but_not_later_full(self):
        workers = []
        DeferredThread.workers = workers
        loader, builder = Mock(return_value=[]), Mock(return_value=())
        context = SubmitContext(loader, builder)
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        path = storage.BASE_DIR / '.tmp/macro-submit-refresh/outside/workflow.py'
        context.refresh_library()
        context.refresh_library(workflow_path=path)
        self.assertEqual([item.path for item in context.library], [path.resolve()])
        builder.assert_not_called()
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual([item.path for item in context.library], [path.resolve()])
        context.refresh_library()
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, [])

    def test_native_save_uses_catalog_worker_and_save_failure_does_not_fake_success(self):
        entered, release = Event(), Event()
        def catalog(items, **_):
            entered.set()
            self.assertTrue(release.wait(3))
            return ('updated',)
        loader = Mock(side_effect=AssertionError('native save must not discover'))
        context = SubmitContext(loader, catalog)
        self.addCleanup(context._library_refresh.close)
        self.addCleanup(release.set)
        path = (storage.SCRIPTS_DIR / '自动跑图/原生/chapter/stage/native.py').resolve()
        with patch('macroflow.ui.qt.context.save_script_document', return_value=path):
            self.assertEqual(context.save_script(), path)
        self.assertTrue(entered.wait(3))
        self.assertEqual(context.autoroute_catalog, ())
        release.set()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.autoroute_catalog, ('updated',))
        with patch('macroflow.ui.qt.context.save_script_document', side_effect=OSError('write failed')):
            with self.assertRaisesRegex(OSError, 'write failed'):
                context.save_script()

    def test_directory_identity_restarts_but_unrelated_settings_do_not(self):
        workers = []
        DeferredThread.workers = workers
        seen = []
        def load(settings, **_):
            seen.append(settings.copy())
            return []
        context = SubmitContext(load, lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        context.refresh_library()
        key = storage.SCRIPT_CATEGORY_DIRS[0][1]
        context.settings[key] = 'changed-directory'
        workers[0].target()
        self.app.processEvents()
        self.assertEqual(len(workers), 2)
        context.settings['last_script_path'] = 'unrelated.py'
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(seen[-1][key], 'changed-directory')
        self.assertEqual(len(workers), 2)

    def test_workflow_overlay_during_old_full_is_kept_for_catalog_only_but_later_full_drops_it(self):
        for subsequent in ('catalog', 'full', 'changed-directory'):
            with self.subTest(subsequent=subsequent):
                workers = []
                DeferredThread.workers = workers
                context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                context._library_refresh.thread_factory = DeferredThread
                path = storage.BASE_DIR / '.tmp/macro-submit-refresh/outside/B.py'
                context.refresh_library()
                context.refresh_library(workflow_path=path)
                if subsequent == 'catalog':
                    context._request_library_rebuild(catalog_only=True)
                elif subsequent == 'full':
                    context.refresh_library()
                else:
                    context.settings[storage.SCRIPT_CATEGORY_DIRS[0][1]] = 'new-directory'
                workers[0].target()
                self.app.processEvents()
                self.assertEqual(len(workers), 2)
                workers[1].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual([item.path for item in context.library],
                                 [path.resolve()] if subsequent == 'catalog' else [])

    def test_explicit_cancel_of_coalesced_submit_is_visible_and_keeps_saved_state(self):
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: ['new'], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        notices = []
        context.noticeRequested.connect(lambda text, *_: notices.append(text))
        context.refresh_library()
        context.refresh_library()
        self.assertTrue(context.cancel_library_refresh())
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, [])
        self.assertEqual(notices, ['资料库刷新已取消。'])

    def test_submit_thread_start_failure_returns_without_relabeling_document_save(self):
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        notices = []
        context.noticeRequested.connect(lambda text, *_: notices.append(text))
        with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=OSError('thread refused')):
            context.refresh_library()
        self.assertFalse(context.library_refresh_running)
        self.assertEqual(context.library, [])
        self.app.processEvents()
        self.assertIn('thread refused', notices[-1])
        self.assertIn('已保存的文件不受影响', notices[-1])

    def test_earlier_successful_submit_is_rebuilt_after_following_save_validation_error(self):
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: ['earlier saved file'], lambda *_a, **_k: ('catalog',))
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        context.refresh_library()
        with patch('macroflow.ui.qt.context.save_script_document', side_effect=ValueError('invalid later document')):
            with self.assertRaisesRegex(ValueError, 'invalid later document'):
                context.save_script()
        workers[0].target()
        self.app.processEvents()
        self.assertEqual(len(workers), 2)
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, ['earlier saved file'])
        self.assertEqual(context.autoroute_catalog, ('catalog',))

    def test_move_remaps_newly_saved_noncurrent_workflow_while_index_is_pending(self):
        from macroflow.services.library import discover_library
        from macroflow.services.session import ScriptSession, WorkflowSession
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            scripts, workflows = root / 'scripts', root / 'workflows'
            scripts.mkdir()
            workflows.mkdir()
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                WORKFLOWS_DIR=workflows, MODULE_SETTINGS_PATH=root / 'modules.json'):
                source, target = scripts / 'old.json', scripts / 'new.json'
                document = ScriptSession.new('old')
                document.save(source)
                target.write_bytes(source.read_bytes())
                context = SubmitContext(discover_library, lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                DeferredThread.workers = []
                context._library_refresh.thread_factory = DeferredThread
                context.script_session = document
                context.module_objects = {}
                context.hotkey_bindings = []
                first = WorkflowSession.new('newly saved A')
                first.add_step({'kind': 'script', 'script': storage.display_path(source), 'repeats': 1})
                context.workflow_session = first
                first_path = context.save_workflow(workflows / 'A.json')
                self.assertEqual(context.library, [])
                context.workflow_session = WorkflowSession.new('current B')
                with patch('macroflow.ui.qt.context.discover_library', wraps=discover_library) as scan:
                    context._remap_moved_script(source, target)
                self.assertEqual(WorkflowSession.load(first_path).steps[0]['script'], storage.display_path(target))
                scan.assert_called_once_with(context.settings, studio_scripts=True)

    def test_move_after_cancelled_or_failed_saved_workflow_index_still_finds_new_reference(self):
        from macroflow.services.library import discover_library
        from macroflow.services.session import ScriptSession, WorkflowSession
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for outcome in ('cancel', 'worker-error', 'start-error'):
            with self.subTest(outcome=outcome), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                scripts, workflows = root / 'scripts', root / 'workflows'
                scripts.mkdir()
                workflows.mkdir()
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts,
                                    WORKFLOWS_DIR=workflows, MODULE_SETTINGS_PATH=root / 'modules.json'):
                    source, target = scripts / 'old.json', scripts / 'new.json'
                    document = ScriptSession.new('old')
                    document.save(source)
                    target.write_bytes(source.read_bytes())
                    loader = Mock(side_effect=OSError('index read failed')) if outcome == 'worker-error' else discover_library
                    context = SubmitContext(loader, lambda *_a, **_k: ())
                    self.addCleanup(context._library_refresh.close)
                    workers = []
                    DeferredThread.workers = workers
                    context._library_refresh.thread_factory = DeferredThread
                    context.script_session = document
                    context.module_objects = {}
                    context.hotkey_bindings = []
                    first = WorkflowSession.new('saved A')
                    first.add_step({'kind': 'script', 'script': storage.display_path(source), 'repeats': 1})
                    context.workflow_session = first
                    with patch.object(DeferredThread, 'start', side_effect=OSError('start failed') if outcome == 'start-error' else None):
                        first_path = context.save_workflow(workflows / 'A.json')
                    if outcome != 'start-error':
                        if outcome == 'cancel':
                            context.cancel_library_refresh()
                        workers[0].target()
                        self.drain(lambda: not context.library_refresh_running)
                    self.assertEqual(context.library, [])
                    context.workflow_session = WorkflowSession.new('current B')
                    context._remap_moved_script(source, target)
                    self.assertEqual(WorkflowSession.load(first_path).steps[0]['script'], storage.display_path(target))

    def test_cancelled_full_submit_is_not_forgotten_by_later_catalog_only_submit(self):
        workers = []
        DeferredThread.workers = workers
        loader = Mock(return_value=['previously saved new file'])
        context = SubmitContext(loader, lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        context.refresh_library()
        context.cancel_library_refresh()
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        context._request_library_rebuild(catalog_only=True)
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, ['previously saved new file'])
        self.assertEqual(loader.call_count, 1)

    def test_external_workflow_added_after_cancel_is_kept_when_native_retries_owed_full_scan(self):
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        context.refresh_library()
        context.cancel_library_refresh()
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        path = storage.BASE_DIR / '.tmp/macro-submit-refresh/external-after-cancel.py'
        context.refresh_library(workflow_path=path)
        context._request_library_rebuild(catalog_only=True)
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual([item.path for item in context.library], [path.resolve()])

    def test_existing_workflow_overlay_is_kept_across_cancel_or_error_until_full_debt_is_paid(self):
        for outcome in ('cancel', 'error'):
            with self.subTest(outcome=outcome):
                workers = []
                DeferredThread.workers = workers
                builder = Mock(side_effect=OSError('catalog failed')) if outcome == 'error' else Mock(return_value=())
                context = SubmitContext(lambda *_a, **_k: [], builder)
                self.addCleanup(context._library_refresh.close)
                context._library_refresh.thread_factory = DeferredThread
                context.refresh_library()
                path = storage.BASE_DIR / '.tmp/macro-submit-refresh/overlay-before-finish.py'
                context.refresh_library(workflow_path=path)
                if outcome == 'cancel':
                    context.cancel_library_refresh()
                workers[0].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertTrue(context._library_needs_scan)
                self.assertEqual(list(context._library_workflow_updates), [path.resolve()])
                context._library_refresh.catalog_builder = lambda *_a, **_k: ()
                context._request_library_rebuild(catalog_only=True)
                workers[1].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual([item.path for item in context.library], [path.resolve()])
                self.assertFalse(context._library_needs_scan)
                self.assertEqual(context._library_workflow_updates, {})

    def test_queued_required_work_remains_cancellable_in_existing_toolbar(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.app import MainWindow
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        button = Mock()
        window = SimpleNamespace(workflows_page=Mock(), scripts_page=Mock(), context=context, refresh_tasks_button=button,
                                 _can_change_task=lambda: True)
        context.refresh_library()
        context.refresh_library()
        MainWindow._update_library_refresh_controls(window)
        button.setText.assert_called_with('取消刷新')
        button.setEnabled.assert_called_with(True)
        context.cancel_library_refresh()
        MainWindow._update_library_refresh_controls(window)
        button.setText.assert_called_with('取消中…')
        button.setEnabled.assert_called_with(False)

    def test_scan_failure_does_not_undo_real_saved_document_or_switch_current_session(self):
        from macroflow.services.session import ScriptSession
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'):
                context = SubmitContext(Mock(side_effect=OSError('bad index input')), lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                current = context.script_session
                detached = ScriptSession.new('separate document')
                detached.script.settings['trigger'] = {}
                detached.add_action({'type': 'delay', 'ms': 1})
                notices = []
                context.noticeRequested.connect(lambda text, *_: notices.append(text))
                target = root / 'scripts/separate.json'
                self.assertEqual(context.save_script(target, document=detached), target)
                self.assertFalse(detached.dirty)
                self.assertIs(context.script_session, current)
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual(ScriptSession.load(target).snapshot(), detached.snapshot())
                self.assertEqual(context.library, [])
                self.assertTrue(context._library_needs_scan)
                self.assertIn('bad index input', notices[-1])
                self.assertIn('已保存的文件不受影响', notices[-1])

    def test_real_save_handler_success_does_not_cover_queued_index_start_failure(self):
        from types import SimpleNamespace
        from macroflow.services.session import ScriptSession
        from macroflow.ui.qt.app import MainWindow
        from macroflow.ui.qt.pages.scripts import ScriptsPage
        from macroflow.ui.qt.widgets.dock_notice import NoticeReporter, NoticeState
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                                WORKFLOWS_DIR=root / 'workflows'), patch.object(storage, 'ensure_dirs'):
                context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                session = context.script_session = ScriptSession.new('save then report index failure')
                session.add_action({'type': 'delay', 'ms': 1})
                context.log = Mock()
                state = NoticeState()
                context.dockNoticeRequested.connect(state.show_notice)
                reporter = NoticeReporter(context)
                window = SimpleNamespace(banner=reporter, _auto_minimized=False, tray=None)
                context.noticeRequested.connect(lambda *args: MainWindow._show_notice(window, *args))
                page = SimpleNamespace(context=context, _session=lambda: session,
                    _source_document=lambda _session: False, _apply_name=Mock(),
                    _sync_saved_document=Mock(), banner=reporter)
                with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=OSError('worker start failed')):
                    self.assertTrue(ScriptsPage.save(page))
                self.assertFalse(session.dirty)
                self.assertTrue(session.path.is_file())
                self.assertIn('脚本已保存', state.text)
                self.app.processEvents()
                self.assertIn('worker start failed', state.text)
                self.assertIn('已保存的文件不受影响', state.text)

    def test_queued_start_failure_survives_new_request_but_not_closed_or_destroyed_context(self):
        from shiboken6 import delete
        for outcome in ('new-request', 'close', 'destroy'):
            with self.subTest(outcome=outcome):
                context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
                service = context._library_refresh
                self.addCleanup(service.close)
                notices = []
                context.noticeRequested.connect(lambda text, *_: notices.append(text))
                with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=OSError('prior start failure')):
                    context.refresh_library()
                self.assertEqual(notices, [])
                if outcome == 'new-request':
                    workers = []
                    DeferredThread.workers = workers
                    service.thread_factory = DeferredThread
                    context.refresh_library()
                elif outcome == 'close':
                    service.close()
                else:
                    delete(context)
                self.app.processEvents()
                if outcome == 'new-request':
                    self.assertIn('prior start failure', notices[-1])
                    self.assertTrue(service.running)
                    workers[0].target()
                    self.drain(lambda: not service.running)
                else:
                    self.assertEqual(notices, [])

    def import_fixture(self, root):
        from macroflow.ui.qt.pages import scripts, workflows
        from macroflow.ui.qt.runner import RunnerWindow
        bundle = root / 'fixture.zip'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('manifest.json', json.dumps(dict(format='macroflow-bundle', version=1,
                kind='script', entry='scripts/a.json')))
            archive.writestr('modules.json', '{}')
            archive.writestr('scripts/a.json', json.dumps(dict(name='a', actions=[{'type':'delay', 'ms':1}])))
        return bundle, (scripts.ScriptsPage.import_bundle, workflows.WorkflowsPage.import_bundle,
                        RunnerWindow.import_bundle)

    def import_page(self, context):
        from types import SimpleNamespace
        from macroflow.ui.qt.app import MainWindow
        from macroflow.ui.qt.widgets.dock_notice import NoticeReporter, NoticeState
        context.playback = SimpleNamespace(running=False)
        context.log = Mock()
        context.open_script = Mock()
        context.open_workflow = Mock()
        state = NoticeState()
        reporter = NoticeReporter(context)
        window = SimpleNamespace(banner=reporter, _auto_minimized=False, tray=None)
        context.dockNoticeRequested.connect(state.show_notice)
        context.noticeRequested.connect(lambda *args: MainWindow._show_notice(window, *args))
        page = SimpleNamespace(context=context, banner=reporter, _session=lambda: None, session=None,
            _can_edit=lambda: True, open_path=Mock(), refresh_library=Mock())
        return page, state

    def test_all_import_entrypoints_invalidate_before_actual_bundle_rollback(self):
        from macroflow.services.library import discover_library
        from macroflow.services.autoroute_catalog import autoroute_catalog
        from macroflow.ui.qt.pages import scripts
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for entry_index in range(3):
            with self.subTest(entry=entry_index), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                bundle, entries = self.import_fixture(root)
                entered, ready, sent = Event(), Event(), Event()
                def load(settings, **options):
                    entered.set()
                    self.assertTrue(ready.wait(3))
                    return discover_library(settings, **options)
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts',
                    WORKFLOWS_DIR=root/'workflows', TEMPLATE_REGIONS_PATH=root/'modules.json'):
                    context = SubmitContext(load, autoroute_catalog)
                    self.addCleanup(context._library_refresh.close)
                    self.addCleanup(ready.set)
                    original = context._library_refresh.finished
                    def done(*args):
                        original(*args)
                        sent.set()
                    context._library_refresh.finished = done
                    page, state = self.import_page(context)
                    context.refresh_library()
                    self.assertTrue(entered.wait(3))
                    def module_save(_modules):
                        ready.set()
                        self.assertTrue(sent.wait(3))
                        raise OSError('module commit failed')
                    with patch.object(scripts.QFileDialog, 'getOpenFileName', return_value=(str(bundle), '')), \
                            patch.object(storage, 'load_module_objects', return_value={}), \
                            patch.object(storage, 'save_module_objects', side_effect=module_save):
                        entries[entry_index](page)
                    self.drain(lambda: not context.library_refresh_running)
                    self.assertEqual(list((root/'imports').iterdir()), [], 'Real importer rollback removed its temporary tree')
                    self.assertEqual(context.library, [], 'Never publish entries removed by the real rollback')
                    self.assertIn('导入失败', state.text)
                    self.assertIn('module commit failed', state.text)

    def test_automatic_success_does_not_replace_business_notice_but_manual_success_does(self):
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        _page, state = self.import_page(context)
        context.refresh_library()
        context.report_notice('导入失败：保留业务错误', 'error', 5000)
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertIn('保留业务错误', state.text)
        self.assertTrue(context.start_library_refresh())
        workers[1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertIn('脚本库刷新完成', state.text)

    def test_import_cancel_and_success_keep_original_transaction_and_single_refresh(self):
        from macroflow.services.library import discover_library
        from macroflow.services.autoroute_catalog import autoroute_catalog
        from macroflow.ui.qt.pages import scripts
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for entry_index in range(3):
            with self.subTest(entry=entry_index), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                bundle, entries = self.import_fixture(root)
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts',
                    WORKFLOWS_DIR=root/'workflows', TEMPLATE_REGIONS_PATH=root/'modules.json'):
                    context = SubmitContext(discover_library, autoroute_catalog)
                    self.addCleanup(context._library_refresh.close)
                    page, state = self.import_page(context)
                    context.refresh_library = Mock(wraps=context.refresh_library)
                    context._invalidate_library_refresh = Mock(wraps=context._invalidate_library_refresh)
                    with patch.object(scripts.QFileDialog, 'getOpenFileName', return_value=('', '')):
                        entries[entry_index](page)
                    context._invalidate_library_refresh.assert_not_called()
                    context.refresh_library.assert_not_called()
                    with patch.object(scripts.QFileDialog, 'getOpenFileName', return_value=(str(bundle), '')), \
                            patch.object(storage, 'load_module_objects', return_value={}):
                        entries[entry_index](page)
                    self.drain(lambda: not context.library_refresh_running)
                    context._invalidate_library_refresh.assert_called_once_with()
                    context.refresh_library.assert_called_once_with()
                    self.assertEqual(len(context.library), 1)
                    self.assertTrue(context.library[0].path.is_file())
                    self.assertIn('导入完成', state.text)

    def test_python_workflow_written_before_open_failure_still_requests_one_index_update(self):
        from types import SimpleNamespace
        from macroflow.services.session import WorkflowSession
        from macroflow.ui.qt.pages import workflows
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for fail_open in (True, False):
            with self.subTest(fail_open=fail_open), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                folder = root/'workflows'
                folder.mkdir()
                target = folder/'new_source.py'
                original = WorkflowSession.new('original document')
                events = []
                loaded = object()
                def open_workflow(path):
                    events.append(('open', path.is_file()))
                    if fail_open:
                        raise OSError('open failed after source saved')
                    return loaded
                context = SimpleNamespace(workflow_session=original, open_workflow=Mock(side_effect=open_workflow),
                    refresh_library=Mock(side_effect=lambda: events.append(('refresh', target.is_file()))),
                    _invalidate_library_refresh=Mock(side_effect=lambda: events.append(('invalidate', target.exists()))))
                page = SimpleNamespace(context=context, session=original, _can_edit=lambda: True,
                                       banner=Mock(), _bind_session=Mock())
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=folder), \
                        patch.object(workflows.QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
                    result = workflows.WorkflowsPage._save_python_source(page, 'new workflow')
                self.assertEqual(result, not fail_open)
                self.assertEqual(target.read_bytes(), workflows.PYTHON_WORKFLOW_TEMPLATE)
                self.assertEqual(events, [('invalidate', False), ('refresh', True), ('open', True)])
                context.refresh_library.assert_called_once_with()
                self.assertIs(page.session, original)
                if fail_open:
                    self.assertIn('已保存', page.banner.show_message.call_args.args[0])
                    self.assertIn('打开失败', page.banner.show_message.call_args.args[0])
                    page._bind_session.assert_not_called()
                else:
                    page._bind_session.assert_called_once_with(loaded, warn=False)

    def test_workflow_copy_requests_index_before_open_and_keeps_original_on_failure(self):
        from types import SimpleNamespace
        from macroflow.services.session import WorkflowSession
        from macroflow.services import workflow as service
        from macroflow.ui.qt.pages import workflows
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for fail_open in (True, False):
            with self.subTest(fail_open=fail_open), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                folder = root/'workflows'
                folder.mkdir()
                original = WorkflowSession.new('original')
                original.add_step({'kind':'script', 'action':{'type':'delay', 'ms':1}})
                snapshot = original.snapshot()
                target = folder/'copy.json'
                events = []
                def open_workflow(path):
                    events.append(('open', path.is_file()))
                    if fail_open:
                        raise OSError('open copy failed')
                context = SimpleNamespace(workflow_session=original, open_workflow=Mock(side_effect=open_workflow),
                    refresh_library=Mock(side_effect=lambda: events.append(('refresh', target.is_file()))))
                page = SimpleNamespace(context=context, session=original, banner=Mock())
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=folder), \
                        patch.object(service, 'WORKFLOWS_DIR', folder), patch.object(storage, 'ensure_dirs'), \
                        patch.object(workflows.QInputDialog, 'getText', return_value=('copy', True)):
                    if fail_open:
                        with self.assertRaisesRegex(OSError, 'open copy failed'):
                            workflows.WorkflowsPage._duplicate_workflow(page)
                    else:
                        workflows.WorkflowsPage._duplicate_workflow(page)
                self.assertTrue(target.is_file())
                self.assertEqual(WorkflowSession.load(target).workflow.name, 'copy')
                self.assertEqual(original.snapshot(), snapshot)
                self.assertIs(context.workflow_session, original)
                self.assertEqual(events, [('refresh', True), ('open', True)])
                context.refresh_library.assert_called_once_with()

    def runner_receiver(self, context):
        import ast
        import inspect
        import textwrap
        from shiboken6 import delete, isValid
        from macroflow.ui.qt.runner import RunnerWindow
        class Receiver(QObject):
            _show_notice = RunnerWindow._show_notice
            def __init__(self):
                QObject.__init__(self)
                self.context = context
                self.banner = Mock()
        receiver = Receiver()
        self.addCleanup(lambda: delete(receiver) if isValid(receiver) else None)
        tree = ast.parse(textwrap.dedent(inspect.getsource(RunnerWindow.__init__)))
        wiring = [node for node in ast.walk(tree) if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == 'connect'
            and ast.unparse(node.value.func.value) == 'self.context.noticeRequested']
        self.assertEqual(len(wiring), 1, 'The real runner constructor must connect its bound receiver exactly once')
        exec(compile(ast.Module(body=wiring, type_ignores=[]), '<actual runner notice wiring>', 'exec'), {'self': receiver})
        return receiver

    def test_runner_actual_wiring_delivers_index_errors_and_cancel_to_existing_banner(self):
        context = SubmitContext(Mock(side_effect=OSError('runner index failed')), lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        receiver = self.runner_receiver(context)
        context.refresh_library()
        self.drain(lambda: not context.library_refresh_running)
        self.assertIn('runner index failed', receiver.banner.show_message.call_args.args[0])
        self.assertIn('已保存的文件不受影响', receiver.banner.show_message.call_args.args[0])
        workers = []
        DeferredThread.workers = workers
        context._library_refresh.thread_factory = DeferredThread
        context.refresh_library()
        context.cancel_library_refresh()
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertIn('取消', receiver.banner.show_message.call_args.args[0])

    def test_runner_destroyed_receiver_is_not_called_by_queued_index_failure(self):
        from shiboken6 import delete
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        receiver = self.runner_receiver(context)
        banner = receiver.banner
        with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=OSError('late runner failure')):
            context.refresh_library()
        delete(receiver)
        self.app.processEvents()
        banner.show_message.assert_not_called()

    def test_atomic_json_save_staging_is_never_discovered_on_success_or_replace_failure(self):
        from macroflow.services.library import discover_library
        from macroflow.services.autoroute_catalog import autoroute_catalog
        from macroflow.services.session import WorkflowSession
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        for fail_replace in (False, True):
            with self.subTest(fail_replace=fail_replace), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                folder = root/'workflows'
                folder.mkdir()
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=folder), \
                        patch.object(storage, 'ensure_dirs'):
                    target = folder/'existing.json'
                    session = WorkflowSession.new('existing')
                    session.save(target)
                    original_bytes = target.read_bytes()
                    entered, ready, sent = Event(), Event(), Event()
                    def load(settings, **options):
                        entered.set()
                        self.assertTrue(ready.wait(3))
                        return discover_library(settings, **options)
                    context = SubmitContext(load, autoroute_catalog)
                    context.library = discover_library({}, studio_scripts=True)
                    context.workflow_session = session
                    self.addCleanup(context._library_refresh.close)
                    self.addCleanup(ready.set)
                    finished = context._library_refresh.finished
                    def done(*args):
                        finished(*args)
                        sent.set()
                    context._library_refresh.finished = done
                    context.start_library_refresh()
                    self.assertTrue(entered.wait(3))
                    replace = storage.os.replace
                    temporary_paths = []
                    def commit(source, destination):
                        if Path(destination) == target:
                            temporary_paths.append(Path(source))
                            ready.set()
                            self.assertTrue(sent.wait(3))
                            if fail_replace:
                                raise OSError('replace failed')
                        return replace(source, destination)
                    session.add_step({'kind':'script', 'action':{'type':'delay', 'ms':1}})
                    with patch.object(storage.os, 'replace', side_effect=commit):
                        if fail_replace:
                            with self.assertRaisesRegex(OSError, 'replace failed'):
                                context.save_workflow(target)
                        else:
                            self.assertEqual(context.save_workflow(target), target)
                    self.drain(lambda: not context.library_refresh_running)
                    self.assertEqual([item.path for item in context.library], [target],
                                     'Atomic staging files never become successful library entries')
                    self.assertEqual([path.suffix for path in temporary_paths], ['.tmp'])
                    self.assertTrue(all(not path.exists() for path in temporary_paths))
                    if fail_replace:
                        self.assertEqual(target.read_bytes(), original_bytes)
                        self.assertTrue(session.dirty)
                    else:
                        self.assertEqual(len(WorkflowSession.load(target).steps), 1)
                        self.assertFalse(session.dirty)

    def test_python_source_write_rollback_discards_older_scan_and_keeps_original_document(self):
        from types import SimpleNamespace
        from macroflow.services.library import discover_library
        from macroflow.services.autoroute_catalog import autoroute_catalog
        from macroflow.services.session import WorkflowSession
        from macroflow.ui.qt.pages import workflows
        scratch = storage.BASE_DIR / '.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            folder = root/'workflows'
            folder.mkdir()
            target = folder/'rollback.py'
            entered, ready, sent = Event(), Event(), Event()
            def load(settings, **options):
                entered.set()
                self.assertTrue(ready.wait(3))
                return discover_library(settings, **options)
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=folder):
                context = SubmitContext(load, autoroute_catalog)
                self.addCleanup(context._library_refresh.close)
                self.addCleanup(ready.set)
                original = WorkflowSession.new('original unsaved')
                context.workflow_session = original
                page, state = self.import_page(context)
                page.session = original
                page._bind_session = Mock()
                finished = context._library_refresh.finished
                def done(*args):
                    finished(*args)
                    sent.set()
                context._library_refresh.finished = done
                context.refresh_library()
                self.assertTrue(entered.wait(3))
                native_open = Path.open
                case = self
                class FailingWriter:
                    def __init__(self, handle):
                        self.handle = handle
                    def __enter__(self):
                        return self
                    def write(self, content):
                        self.handle.write(content)
                        self.handle.flush()
                        ready.set()
                        case.assertTrue(sent.wait(3))
                        raise OSError('source write failed')
                    def __exit__(self, *args):
                        return self.handle.__exit__(*args)
                def opened(path, *args, **kwargs):
                    handle = native_open(path, *args, **kwargs)
                    return FailingWriter(handle) if path == target and args and args[0] == 'xb' else handle
                with patch.object(workflows.QFileDialog, 'getSaveFileName', return_value=(str(target), '')), \
                        patch.object(Path, 'open', opened):
                    self.assertFalse(workflows.WorkflowsPage._save_python_source(page, '新建工作流'))
                self.drain(lambda: not context.library_refresh_running)
                self.assertFalse(target.exists(), 'The actual source writer rolled back its created file')
                self.assertEqual(context.library, [])
                self.assertIs(context.workflow_session, original)
                context.open_workflow.assert_not_called()
                page._bind_session.assert_not_called()
                self.assertIn('source write failed', state.text)

    def test_successful_manual_full_clears_owed_overlay_but_rejected_or_failed_start_does_not(self):
        from types import SimpleNamespace
        from macroflow.ui.qt.app import MainWindow
        workers = []
        DeferredThread.workers = workers
        context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
        self.addCleanup(context._library_refresh.close)
        context._library_refresh.thread_factory = DeferredThread
        path = storage.BASE_DIR / '.tmp/macro-submit-refresh/manual-full-overlay.py'
        context.refresh_library()
        context.refresh_library(workflow_path=path)
        self.assertFalse(context.start_library_refresh())
        self.assertEqual(list(context._library_workflow_updates), [path.resolve()])
        context.cancel_library_refresh()
        workers[0].target()
        self.drain(lambda: not context.library_refresh_running)
        with patch.object(DeferredThread, 'start', side_effect=OSError('manual start failed')):
            self.assertFalse(context.start_library_refresh())
        self.assertEqual(list(context._library_workflow_updates), [path.resolve()])
        MainWindow._toggle_library_refresh(SimpleNamespace(context=context))
        workers[-1].target()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(context.library, [], 'An accepted explicit full refresh must remove an outside entry')
        self.assertFalse(context._library_needs_scan)
        self.assertEqual(context._library_workflow_updates, {})

    def test_manual_required_full_catalog_identity_state_matrix(self):
        for initial in ('manual', 'required'):
            for next_request in ('full', 'catalog', 'manual-duplicate', 'settings'):
                with self.subTest(initial=initial, next_request=next_request):
                    workers = []
                    DeferredThread.workers = workers
                    context = SubmitContext(lambda *_a, **_k: [], lambda *_a, **_k: ())
                    self.addCleanup(context._library_refresh.close)
                    context._library_refresh.thread_factory = DeferredThread
                    if initial == 'manual':
                        self.assertTrue(context.start_library_refresh())
                    else:
                        context.refresh_library()
                    path = storage.BASE_DIR / '.tmp/macro-submit-refresh/state-matrix-outside.py'
                    context.refresh_library(workflow_path=path)
                    if next_request == 'full':
                        context.refresh_library()
                    elif next_request == 'catalog':
                        context._request_library_rebuild(catalog_only=True)
                    elif next_request == 'manual-duplicate':
                        self.assertFalse(context.start_library_refresh())
                    else:
                        context.settings[storage.SCRIPT_CATEGORY_DIRS[0][1]] = 'new-directory'
                    workers[0].target()
                    self.app.processEvents()
                    if next_request != 'manual-duplicate':
                        self.assertEqual(len(workers), 2)
                        workers[1].target()
                    self.drain(lambda: not context.library_refresh_running)
                    self.assertEqual([item.path for item in context.library],
                        [path.resolve()] if next_request in ('catalog', 'manual-duplicate') else [])
                    self.assertFalse(context._library_needs_scan)
                    self.assertEqual(context._library_workflow_updates, {})

    def submit_directory_then_create_external_workflow(self, context, root):
        from types import SimpleNamespace
        from macroflow.ui.qt.pages import settings, workflows
        dialog = Mock()
        dialog.exec.return_value = settings.QDialog.Accepted
        dialog.values.return_value = {storage.SCRIPT_CATEGORY_DIRS[0][1]: str(root/'category-B')}
        page = SimpleNamespace(context=context, notice=Mock())
        with patch.object(settings, 'ScriptDirectoriesDialog', return_value=dialog):
            settings.SettingsPage._configure_script_directories(page)
        target = root/'external/new.json'
        page = SimpleNamespace(context=context, _can_edit=lambda: True,
                               confirm_discard=lambda: True, banner=Mock())
        with patch.object(workflows.QFileDialog, 'getSaveFileName', return_value=(str(target), '')):
            self.assertTrue(workflows.WorkflowsPage._new(page))
        self.assertTrue(target.is_file())
        self.assertIn(target, context._library_workflow_updates)
        return target

    def test_old_directory_callback_preserves_workflow_after_accepted_pending_full(self):
        from macroflow.services.library import discover_library
        scratch = storage.BASE_DIR/'.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            for name in ('scripts', 'workflows', 'external'):
                (root/name).mkdir()
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=root/'workflows'):
                workers = []
                DeferredThread.workers = workers
                context = SubmitContext(discover_library, lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                context._library_refresh.thread_factory = DeferredThread
                context.open_workflow = Mock()
                context.refresh_library()  # A remains active until its queued callback.
                target = self.submit_directory_then_create_external_workflow(context, root)
                workers[0].target()
                self.app.processEvents()
                self.assertEqual(len(workers), 2)
                self.assertIn(target, context._library_workflow_updates,
                              'A must not clear updates created after already-accepted full B')
                workers[1].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual([item.path for item in context.library], [target])
                context.refresh_library()  # A genuinely later explicit full removes the outside entry.
                workers[2].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual(context.library, [])

    def test_real_directory_submit_then_new_workflow_survives_old_thread_callback(self):
        from macroflow.services.library import discover_library
        scratch = storage.BASE_DIR/'.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            for name in ('scripts', 'workflows', 'external'):
                (root/name).mkdir()
            entered, release, sent = Event(), Event(), Event()
            first = [True]
            def load(values, **options):
                if first[0]:
                    first[0] = False
                    entered.set()
                    self.assertTrue(release.wait(3), 'Controlled first scan must be released')
                return discover_library(values, **options)
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=root/'workflows'):
                context = SubmitContext(load, lambda *_a, **_k: ())
                context.open_workflow = Mock()
                finished = context._library_refresh.finished
                def done(*args):
                    finished(*args)
                    sent.set()
                context._library_refresh.finished = done
                try:
                    context.refresh_library()
                    self.assertTrue(entered.wait(3))
                    target = self.submit_directory_then_create_external_workflow(context, root)
                    release.set()
                    self.drain(lambda: not context.library_refresh_running)
                    self.assertTrue(target.is_file())
                    self.assertEqual([item.path for item in context.library], [target])
                    self.assertFalse(context._library_needs_scan)
                finally:
                    release.set()
                    context._library_refresh.close()
                    self.assertTrue(sent.wait(3))
                    self.app.processEvents()

    def test_unsubmitted_directory_change_replaces_pending_settings_and_clears_older_overlay(self):
        from macroflow.services.library import discover_library
        scratch = storage.BASE_DIR/'.tmp/macro-submit-refresh'
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            for name in ('scripts', 'workflows', 'external'):
                (root/name).mkdir()
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root/'scripts', WORKFLOWS_DIR=root/'workflows'):
                calls, workers = [], []
                DeferredThread.workers = workers
                def load(values, **options):
                    calls.append(values)
                    return discover_library(values, **options)
                context = SubmitContext(load, lambda *_a, **_k: ())
                self.addCleanup(context._library_refresh.close)
                context._library_refresh.thread_factory = DeferredThread
                context.open_workflow = Mock()
                context.refresh_library()
                target = self.submit_directory_then_create_external_workflow(context, root)
                key = storage.SCRIPT_CATEGORY_DIRS[0][1]
                context.settings[key] = str(root/'category-C')  # Not absorbed by an explicit request.
                workers[0].target()
                self.app.processEvents()
                self.assertEqual(len(workers), 2)
                self.assertEqual(context._library_workflow_updates, {})
                workers[1].target()
                self.drain(lambda: not context.library_refresh_running)
                self.assertEqual([values[key] for values in calls], [str(root/'category-C')])
                self.assertEqual(context.library, [])
                self.assertTrue(target.is_file(), 'Index semantics never delete the saved outside file')


if __name__ == '__main__':
    unittest.main()
