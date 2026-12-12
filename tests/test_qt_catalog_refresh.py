"""Paired library/catalog publication using QtCore only and real worker threads."""
from pathlib import Path
import ast
from queue import Queue
from threading import Event, get_ident
from types import SimpleNamespace
import time
import textwrap
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication, QObject

from macroflow.services.autoroute_catalog import AutorouteStage
from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.services.library import LibraryItem
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.workflows import WorkflowsPage


class CatalogContext(AppContext):
    def __init__(self, loader, builder):
        QObject.__init__(self)
        self.settings = {'root': 'before'}
        self.library = ['old']
        self.autoroute_catalog = ('old catalog',)
        with patch('macroflow.ui.qt.context.discover_library', loader), \
                patch('macroflow.ui.qt.context.autoroute_catalog', builder):
            self._setup_library_refresh()


class CatalogFixtureContracts(unittest.TestCase):
    def test_qtcore_fixture_releases_owned_application_and_preserves_existing_owner(self):
        previous = QCoreApplication.instance()
        case = QtCatalogRefreshTests('test_worker_builds_catalog_before_single_owner_publication')
        case.setUp()
        application = case.app
        try:
            case.doCleanups()
            self.assertIs(QCoreApplication.instance(), previous)
        finally:
            if previous is None and QCoreApplication.instance() is application:
                application.shutdown()
        if previous is None:
            previous = QCoreApplication([])
            self.addCleanup(previous.shutdown)
        case = QtCatalogRefreshTests('test_worker_builds_catalog_before_single_owner_publication')
        case.setUp()
        self.assertIs(case.app, previous)
        case.doCleanups()
        self.assertIs(QCoreApplication.instance(), previous)

    def test_actual_widget_fixture_setups_supply_published_catalog_without_constructing_widgets(self):
        from macroflow.ui.qt.pages import workflows
        from tests.test_qt_task_queue import QueueWidgetTests
        from tests.test_qt_python_workflow_page import PythonWorkflowPageTests
        for fixture, method in ((QueueWidgetTests, 'test_catalog_add_clear_and_undo_use_the_native_session'),
                                (PythonWorkflowPageTests, 'test_new_creates_and_selects_an_editable_empty_workflow')):
            with self.subTest(fixture=fixture.__name__):
                case = fixture(method)
                self.addCleanup(case.doCleanups)
                with patch.object(workflows, 'WorkflowsPage', return_value=Mock()):
                    case.setUp()
                self.assertEqual(case.context.autoroute_catalog, ())
                category = Mock()
                category.findData.return_value = -1
                page = SimpleNamespace(context=case.context, queue_category=category, _refresh_queue_filters=Mock())
                WorkflowsPage._refresh_queue_catalog(page)
                self.assertEqual(page._queue_autoroutes, {})
                page._refresh_queue_filters.assert_called_once()

    def test_actual_workflow_page_fixture_expressions_include_empty_published_catalog(self):
        # Parse the existing GUI snippets, but evaluate only the catalog literal.
        # No test body, app constructor, subprocess or QWidget executes here.
        files = ('test_qt_task_queue.py', 'test_qt_python_workflow_page.py',
                 'test_qt_champagne_workflow.py', 'test_qt_compact_layout.py',
                 'test_qt_compact_panels.py', 'test_qt_document_file_actions.py',
                 'test_qt_mojin_authoring.py', 'test_qt_settings_layout.py',
                 'test_qt_studio_dialog_feedback.py', 'test_qt_startup_imports.py',
                 'test_qt_technology_editor.py', 'test_qt_workflow_page_build.py')
        checked = []
        for filename in files:
            source = Path(__file__).with_name(filename).read_text(encoding='utf8')
            tree = ast.parse(source)
            trees = [tree]
            for literal in ast.walk(tree):
                if isinstance(literal, ast.Constant) and isinstance(literal.value, str) and 'WorkflowsPage(' in literal.value:
                    trees.append(ast.parse(textwrap.dedent(literal.value)))
            for parsed in trees:
                for call in ast.walk(parsed):
                    if not isinstance(call, ast.Call):
                        continue
                    name = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, 'attr', '')
                    if name != 'WorkflowsPage' or not call.args:
                        continue
                    fixture = call.args[0]
                    if not isinstance(fixture, ast.Call):
                        assignments = [node for node in ast.walk(parsed) if isinstance(node, ast.Assign)
                            and node.lineno < call.lineno and any(ast.unparse(target) == ast.unparse(fixture)
                                for target in node.targets)]
                        self.assertTrue(assignments, (filename, call.lineno))
                        fixture = max(assignments, key=lambda node: node.lineno).value
                    options = {option.arg: option.value for option in fixture.keywords}
                    with self.subTest(file=filename, line=call.lineno):
                        self.assertIn('autoroute_catalog', options)
                        self.assertEqual(ast.literal_eval(options['autoroute_catalog']), ())
                    checked.append((filename, call.lineno))
            # The startup loop dispatches cls.__init__, not a literal page call.
            if filename == 'test_qt_startup_imports.py':
                contexts = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name) and node.func.id == 'MagicMock'
                    and any(option.arg == 'library' for option in node.keywords)]
                self.assertEqual(len(contexts), 2)
                for context in contexts:
                    self.assertIn('autoroute_catalog', {option.arg for option in context.keywords})
        self.assertEqual(len(checked), 16)
        queue = ast.parse(Path(__file__).with_name('test_qt_task_queue.py').read_text(encoding='utf8'))
        self.assertFalse(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'object' and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name) and node.args[0].id == 'workflows'
            and isinstance(node.args[1], ast.Constant) and node.args[1].value == 'autoroute_catalog'
            for node in ast.walk(queue)), 'obsolete page-parser patches must be removed')


class QtCatalogRefreshTests(unittest.TestCase):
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

    def test_worker_builds_catalog_before_single_owner_publication(self):
        entered, release, sent = Event(), Event(), Event()
        threads, published = [], []
        def build(items, *, cancelled):
            threads.append(get_ident())
            self.assertEqual(items, ['new'])
            entered.set()
            self.assertTrue(release.wait(2))
            return ('new catalog',)
        context = CatalogContext(lambda *a, **k: ['new'], build)
        self.addCleanup(context._library_refresh.close)
        self.addCleanup(release.set)
        context.libraryChanged.connect(lambda: published.append(
            (get_ident(), context.library, context.autoroute_catalog)))
        original = context._library_refresh.finished
        def finished(*args):
            original(*args)
            sent.set()
        context._library_refresh.finished = finished
        self.assertTrue(context.start_library_refresh())
        self.assertTrue(entered.wait(2))
        self.assertFalse(context.start_library_refresh())
        self.assertEqual((context.library, context.autoroute_catalog), (['old'], ('old catalog',)))
        release.set()
        self.assertTrue(sent.wait(2))
        self.assertTrue(context.library_refresh_running)
        self.assertEqual(published, [])
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual(published, [(get_ident(), ['new'], ('new catalog',))])
        self.assertNotEqual(threads[0], get_ident())

    def test_catalog_cancel_failure_settings_invalidation_and_close_keep_pair(self):
        for outcome in ('cancel', 'error', 'settings', 'sync', 'save', 'close', 'destroy'):
            with self.subTest(outcome=outcome):
                entered, release, sent = Event(), Event(), Event()
                def build(*a, cancelled):
                    entered.set()
                    self.assertTrue(release.wait(2))
                    if outcome == 'error':
                        raise ValueError('catalog failure')
                    if cancelled():
                        raise InterruptedError()
                    return ('late catalog',)
                context = CatalogContext(lambda *a, **k: ['late'], build)
                service = context._library_refresh
                self.addCleanup(release.set)
                self.addCleanup(service.close)
                published, notices = [], []
                context.libraryChanged.connect(lambda: published.append(
                    (context.library, context.autoroute_catalog)))
                context.noticeRequested.connect(lambda *args: notices.append(args[0]))
                original = service.finished
                def finished(*args):
                    try:
                        original(*args)
                    finally:
                        sent.set()
                service.finished = finished
                context.start_library_refresh()
                self.assertTrue(entered.wait(2))
                if outcome == 'cancel':
                    context.cancel_library_refresh()
                elif outcome == 'settings':
                    from macroflow.core import storage
                    context.settings[storage.SCRIPT_CATEGORY_DIRS[0][1]] = 'changed'
                elif outcome == 'sync':
                    service.loader = lambda *_a, **_k: ['newer']
                    service.catalog_builder = lambda *_a, **_k: ('newer catalog',)
                    context.refresh_library()
                    self.assertTrue(service.running)
                elif outcome == 'save':
                    context.recording = SimpleNamespace(running=False)
                    context.script_session = object()
                    context.save_settings = Mock()
                    with patch('macroflow.ui.qt.context.save_script_document', return_value=Path('ordinary.py')):
                        context.save_script()
                    self.assertTrue(service.running)
                elif outcome == 'close':
                    service.close()
                elif outcome == 'destroy':
                    from shiboken6 import delete
                    delete(context)
                release.set()
                self.assertTrue(sent.wait(2))
                self.drain(lambda: not service.running)
                self.app.processEvents()
                self.assertEqual(published, [(['newer'], ('newer catalog',))] if outcome == 'sync' else [(['late'], ('late catalog',))] if outcome == 'settings' else [])
                if outcome != 'destroy':
                    self.assertEqual((context.library, context.autoroute_catalog),
                        (['newer'], ('newer catalog',)) if outcome == 'sync' else (['late'], ('late catalog',)) if outcome == 'settings' else (['old'], ('old catalog',)))
                if outcome == 'error':
                    self.assertIn('catalog failure', notices[-1])

    def test_failed_catalog_does_not_deliver_partial_snapshot_and_old_token_is_ignored(self):
        callbacks = Queue()
        def fail(*a, **k):
            raise ValueError('catalog failed')
        refresh = LibraryRefresh(lambda *args: callbacks.put(args),
            loader=lambda *a, **k: ['partial'], catalog_builder=fail)
        refresh.start({})
        callback = callbacks.get(timeout=2)
        result = refresh.finish(*callback)
        self.assertIsNone(result.snapshot)
        self.assertEqual(result.error, 'catalog failed')
        refresh.start({})
        self.assertIsNone(refresh.finish(*callback))
        self.assertTrue(refresh.running)
        refresh.finish(*callbacks.get(timeout=2))

    def test_async_catalog_failure_preserves_both_fields_and_reports_error(self):
        def fail(*_a, **_k):
            raise ValueError('bad catalog')
        context = CatalogContext(lambda *a, **k: ['partial'], fail)
        self.addCleanup(context._library_refresh.close)
        context.library = []
        notices = []
        context.noticeRequested.connect(lambda text, *_: notices.append(text))
        context.refresh_library()
        self.drain(lambda: not context.library_refresh_running)
        self.assertEqual((context.library, context.autoroute_catalog), ([], ('old catalog',)))
        self.assertIn('bad catalog', notices[-1])
        self.assertIn('已保存的文件不受影响', notices[-1])
        # A workflow-only entry does not change the script catalog or parse it.
        context.refresh_library(workflow_path=Path('test.json'))
        self.assertEqual(context.autoroute_catalog, ('old catalog',))
        self.assertEqual(context.library[0].path, Path('test.json').resolve())

    def test_pages_consume_published_catalog_without_reading_files(self):
        stage = AutorouteStage('chapter', 'stage', (), ())
        for _ in range(2):
            page = SimpleNamespace(context=SimpleNamespace(autoroute_catalog=(stage,)),
                queue_category=Mock(), _refresh_queue_filters=Mock())
            page.queue_category.findData.return_value = 0
            with patch.object(Path, 'is_file', side_effect=AssertionError('page must not stat')), \
                    patch.object(Path, 'glob', side_effect=AssertionError('page must not glob')):
                WorkflowsPage._refresh_queue_catalog(page)
            self.assertEqual(page._queue_autoroutes, {'chapter/stage': stage})

    def test_same_path_native_script_save_rebuilds_catalog_once_without_discovery(self):
        from tempfile import TemporaryDirectory
        from macroflow.core import storage
        from macroflow.services.session import ScriptSession
        scratch = Path('.tmp/macro-catalog-refresh')
        scratch.mkdir(parents=True, exist_ok=True)
        for suffix in ('.py', '.json'):
            with self.subTest(suffix=suffix), TemporaryDirectory(dir=scratch) as raw:
                root = Path(raw).resolve()
                scripts = root / 'scripts'
                archive = scripts / '自动跑图'
                original = archive / '原件/chapter/stage/original.lua'
                original.parent.mkdir(parents=True)
                original.write_text('original', encoding='utf8')
                path = archive / '原生/chapter/stage/route'
                path = path.with_suffix(suffix)
                path.parent.mkdir(parents=True)
                empty = 'from macroflow.script_code import sequence, wait\ndef build_script():\n    return sequence()\n'
                path.write_text(empty if suffix == '.py' else '{"name":"route","actions":[]}', encoding='utf8')
                with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts), patch.object(storage, 'ensure_dirs'):
                    entry = LibraryItem('script', path, 'route')
                    context = CatalogContext(lambda *a, **k: [entry], autoroute_catalog)
                    context.library = [entry]
                    context.autoroute_catalog = autoroute_catalog(context.library)
                    context.recording = SimpleNamespace(running=False)
                    context.script_session = ScriptSession.load(path)
                    context.save_settings = Mock()
                    changes = []
                    context.libraryChanged.connect(lambda: changes.append(context.autoroute_catalog))
                    self.assertEqual(context.autoroute_catalog[0].native_choices, ())
                    if suffix == '.py':
                        context.script_session.source_buffer.text = empty.replace('sequence()', 'sequence(wait(1))')
                    else:
                        context.script_session.add_action({'type': 'delay', 'ms': 1})
                    with patch('macroflow.ui.qt.context.discover_library', side_effect=AssertionError('no full scan')):
                        self.assertEqual(context.save_script(path), path)
                        self.drain(lambda: not context.library_refresh_running)
                    self.assertEqual(context.autoroute_catalog[0].native_choices, (entry,))
                    self.assertEqual(len(changes), 1)
                    self.assertEqual(context.autoroute_catalog, autoroute_catalog(context.library))
                    self.assertEqual(len(storage.load_script(path, strict=True).actions), 1)
                    # Save-as requests one full background snapshot;
                    # the context must not rebuild or emit a second time.
                    target = path.with_stem('copy')
                    copied = LibraryItem('script', target, 'copy')
                    changes.clear()
                    with patch.object(context._library_refresh, 'loader', return_value=[entry, copied]) as discover, \
                            patch.object(context._library_refresh, 'catalog_builder', wraps=autoroute_catalog) as build:
                        self.assertEqual(context.save_script(target), target)
                        self.drain(lambda: not context.library_refresh_running)
                    discover.assert_called_once()
                    build.assert_called_once()
                    self.assertEqual(len(changes), 1)
                    self.assertEqual(context.autoroute_catalog, autoroute_catalog(context.library))

    def test_ordinary_script_save_does_not_rebuild_catalog_and_failure_never_publishes(self):
        context = CatalogContext(lambda *a, **k: [], lambda *a, **k: ())
        context.recording = SimpleNamespace(running=False)
        context.script_session = object()
        context.save_settings = Mock()
        changes = []
        context.libraryChanged.connect(lambda: changes.append(1))
        for error in (None, ValueError('save failed')):
            with self.subTest(error=error), \
                    patch('macroflow.ui.qt.context.save_script_document', return_value=Path('ordinary.py'), side_effect=error), \
                    patch('macroflow.ui.qt.context.autoroute_catalog', side_effect=AssertionError('ordinary script')):
                if error:
                    with self.assertRaisesRegex(ValueError, 'save failed'):
                        context.save_script()
                else:
                    context.save_script()
                self.assertEqual(changes, [])
                self.assertEqual(context.autoroute_catalog, ('old catalog',))

    def test_same_metadata_json_workflow_steps_do_not_change_real_catalog(self):
        from tempfile import TemporaryDirectory
        from macroflow.core import storage
        from macroflow.services.session import WorkflowSession
        scratch = Path('.tmp/macro-catalog-refresh')
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            path = root / 'workflow.json'
            path.write_text('{"name":"workflow","steps":[]}', encoding='utf8')
            entry = LibraryItem('workflow', path, 'workflow', '', '.')
            scripts = root / 'scripts'
            original = scripts / '自动跑图/原件/chapter/stage/original.lua'
            original.parent.mkdir(parents=True)
            original.write_text('original', encoding='utf8')
            native = scripts / '自动跑图/原生/chapter/stage/native.py'
            native.parent.mkdir(parents=True)
            native.write_text('def main(ctx):\n    raise AssertionError("never execute")\n', encoding='utf8')
            installed = LibraryItem('script', native, 'native')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts):
                context = CatalogContext(lambda *a, **k: [entry, installed], autoroute_catalog)
                context.library = [entry, installed]
                context.autoroute_catalog = autoroute_catalog(context.library)
                before = context.autoroute_catalog
                self.assertEqual(before[0].native_choices, (installed,))
                context.workflow_session = WorkflowSession.load(path)
                context.workflow_session.add_step({'kind': 'script', 'action': {'type': 'delay', 'ms': 1}})
                context.save_settings = Mock()
                context._append_log = Mock()
                changed = []
                context.libraryChanged.connect(lambda: changed.append(1))
                with patch.object(storage, 'script_category_from_dir', return_value=''), \
                        patch('macroflow.ui.qt.context.autoroute_catalog', side_effect=AssertionError('workflow is not native script')):
                    context.save_workflow(path)
                self.assertEqual(context.autoroute_catalog, before)
                self.assertEqual(autoroute_catalog(context.library), before)
                self.assertEqual(changed, [])
                self.assertEqual(len(storage.load_workflow(path).steps), 1)

    def test_single_workflow_path_update_publishes_consistent_pair_without_discovery(self):
        from tempfile import TemporaryDirectory
        from macroflow.core import storage
        scratch = Path('.tmp/macro-catalog-refresh')
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            path = root / 'workflow.json'
            original = root / 'scripts/自动跑图/原件/chapter/stage/original.lua'
            original.parent.mkdir(parents=True)
            original.write_text('original', encoding='utf8')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts'):
                context = CatalogContext(lambda *a, **k: [], autoroute_catalog)
                context.library = []
                context.autoroute_catalog = autoroute_catalog(context.library)
                published = []
                context.libraryChanged.connect(lambda: published.append((context.library, context.autoroute_catalog)))
                with patch('macroflow.ui.qt.context.discover_library', side_effect=AssertionError('not a full scan')):
                    context.refresh_library(workflow_path=path)
                self.assertEqual(len(published), 1)
                self.assertEqual(context.library[0].kind, 'workflow')
                self.assertEqual(context.library[0].path, path)
                self.assertEqual(context.autoroute_catalog, autoroute_catalog(context.library))
                self.assertEqual(context.autoroute_catalog[0].originals, (original,))

    def test_same_path_logic_source_save_reparses_without_running_source(self):
        from tempfile import TemporaryDirectory
        from macroflow.core import storage
        from macroflow.services.session import ScriptSession
        scratch = Path('.tmp/macro-catalog-refresh')
        scratch.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=scratch) as raw:
            root = Path(raw).resolve()
            scripts = root / 'scripts'
            original = scripts / '自动跑图/原件/chapter/stage/original.lua'
            original.parent.mkdir(parents=True)
            original.write_text('original', encoding='utf8')
            path = scripts / '自动跑图/原生/chapter/stage/logic.py'
            path.parent.mkdir(parents=True)
            source = 'raise AssertionError("never execute")\ndef main(ctx):\n    return 1\n'
            path.write_text(source, encoding='utf8')
            entry = LibraryItem('script', path, 'logic')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts), patch.object(storage, 'ensure_dirs'):
                context = CatalogContext(lambda *a, **k: [entry], autoroute_catalog)
                context.library = [entry]
                context.autoroute_catalog = autoroute_catalog(context.library)
                context.script_session = ScriptSession.load(path)
                self.assertTrue(context.script_session.is_python_logic_source)
                context.script_session.source_buffer.text = source.replace('return 1', 'return 2')
                context.recording = SimpleNamespace(running=False)
                context.save_settings = Mock()
                published = []
                context.libraryChanged.connect(lambda: published.append(context.autoroute_catalog))
                with patch('macroflow.ui.qt.context.discover_library', side_effect=AssertionError('no full scan')), \
                        patch.object(context._library_refresh, 'catalog_builder', wraps=autoroute_catalog) as build:
                    self.assertEqual(context.save_script(), path)
                    self.drain(lambda: not context.library_refresh_running)
                self.assertEqual(path.read_text(encoding='utf8'), source.replace('return 1', 'return 2'))
                self.assertEqual(build.call_count, 1)
                self.assertEqual(build.call_args.args, (context.library,))
                self.assertTrue(callable(build.call_args.kwargs['cancelled']))
                self.assertEqual(context.autoroute_catalog[0].native_choices, (entry,))
                self.assertEqual(len(published), 1)
