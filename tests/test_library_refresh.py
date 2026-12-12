"""Cooperative discovery and single-worker lifecycle, without GUI objects."""
from pathlib import Path
from queue import Queue
import glob
import os
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.services.library import discover_library, _import_roots
from macroflow.services.library_refresh import LibraryRefresh


class LibraryRefreshTests(unittest.TestCase):
    def test_request_returns_while_loader_waits_and_only_one_worker_owns_snapshot(self):
        entered, release = Event(), Event()
        finished = Queue()
        observed = []

        def load(settings, **options):
            observed.append(settings)
            entered.set()
            self.assertTrue(release.wait(2))
            return ['complete']

        refresh = LibraryRefresh(lambda *args: finished.put(args), loader=load, catalog_builder=lambda *_a, **_k: ())
        self.addCleanup(release.set)
        settings = {'nested': {'root': 'original'}}
        self.assertTrue(refresh.start(settings))
        self.assertTrue(entered.wait(2))
        settings['nested']['root'] = 'changed'
        self.assertFalse(refresh.start(settings))
        self.assertTrue(refresh.running)
        release.set()
        result = refresh.finish(*finished.get(timeout=2))
        self.assertEqual(observed, [{'nested': {'root': 'original'}}])
        self.assertEqual(result.snapshot.items, ['complete'])
        self.assertFalse(refresh.running)
        self.assertFalse(refresh.cancel())

    def test_cancel_during_scan_and_after_result_before_owner_finish(self):
        for cooperative in (True, False):
            with self.subTest(cooperative=cooperative):
                entered, release, finished = Event(), Event(), Queue()

                def load(_settings, *, cancelled, **_options):
                    entered.set()
                    self.assertTrue(release.wait(2))
                    if cooperative and cancelled():
                        raise InterruptedError('cancelled')
                    return ['not published']

                refresh = LibraryRefresh(lambda *args: finished.put(args), loader=load, catalog_builder=lambda *_a, **_k: ())
                self.addCleanup(release.set)
                refresh.start({})
                self.assertTrue(entered.wait(2))
                if cooperative:
                    self.assertTrue(refresh.cancel())
                release.set()
                callback = finished.get(timeout=2)
                if not cooperative:
                    self.assertTrue(refresh.cancel())
                self.assertFalse(refresh.cancel())
                self.assertTrue(refresh.cancelling)
                self.assertFalse(refresh.start({}))
                result = refresh.finish(*callback)
                self.assertTrue(result.cancelled)
                self.assertEqual(result.error, '')
                self.assertFalse(refresh.running)

    def test_cancel_before_worker_enters_loader(self):
        workers, finished = [], Queue()
        class DeferredThread:
            def __init__(self, *, target, **_kwargs):
                self.target = target
                workers.append(self)
            def start(self):
                pass
        calls = []
        refresh = LibraryRefresh(lambda *args: finished.put(args),
            loader=lambda *_args, **_kwargs: calls.append(1), thread_factory=DeferredThread)
        refresh.start({})
        refresh.cancel()
        workers[0].target()
        self.assertTrue(refresh.finish(*finished.get(timeout=2)).cancelled)
        self.assertEqual(calls, [])

    def test_errors_start_failure_and_close_do_not_leave_publishable_work(self):
        finished = Queue()
        def fail(*_args, **_kwargs):
            raise ValueError('original detail')
        refresh = LibraryRefresh(lambda *args: finished.put(args), loader=fail)
        refresh.start({})
        self.assertEqual(refresh.finish(*finished.get(timeout=2)).error, 'original detail')
        with patch('macroflow.services.library_refresh.threading.Thread.start', side_effect=RuntimeError('start failed')):
            with self.assertRaisesRegex(RuntimeError, 'start failed'):
                refresh.start({})
        self.assertFalse(refresh.running)
        refresh.start({})
        callback = finished.get(timeout=2)
        refresh.close()
        self.assertIsNone(refresh.finish(*callback))
        self.assertFalse(refresh.start({}))

    def test_invalidation_retains_worker_ownership_until_completion(self):
        entered, release, finished = Event(), Event(), Queue()
        def load(*_args, **_kwargs):
            entered.set()
            self.assertTrue(release.wait(2))
            return ['stale']
        refresh = LibraryRefresh(lambda *args: finished.put(args), loader=load, catalog_builder=lambda *_a, **_k: ())
        self.addCleanup(release.set)
        refresh.start({})
        self.assertTrue(entered.wait(2))
        refresh.invalidate()
        self.assertFalse(refresh.start({}))
        release.set()
        self.assertTrue(refresh.finish(*finished.get(timeout=2)).discarded)
        self.assertFalse(refresh.running)


class CancellableDiscoveryTests(unittest.TestCase):
    def test_import_permission_failure_skips_only_bad_bundle_like_synchronous_discovery(self):
        scratch = Path('.tmp/macro-library-refresh/rework')
        scratch.mkdir(parents=True, exist_ok=True)
        for name in ('scripts', 'workflows'):
            for failed_check in ('is_dir', 'exists'):
                with self.subTest(name=name, failed_check=failed_check), tempfile.TemporaryDirectory(dir=scratch) as directory:
                    root = Path(directory).resolve()
                    imports = root / 'imports'
                    bad, good = imports / 'a_bad', imports / 'b_good'
                    (bad / name).mkdir(parents=True)
                    (good / name).mkdir(parents=True)
                    (good / name / 'entry.json').write_text('{}', encoding='utf-8')
                    denied_path = bad if failed_check == 'is_dir' else bad / name
                    native_stat, native_lstat, native_iterdir = os.stat, os.lstat, Path.iterdir
                    def denied(original):
                        def stat(path, *args, **kwargs):
                            if Path(path) == denied_path:
                                raise PermissionError('denied bundle fixture')
                            return original(path, *args, **kwargs)
                        return stat
                    def ordered(path):
                        return iter([bad, good]) if path == imports else native_iterdir(path)
                    with (patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                                         WORKFLOWS_DIR=root / 'workflows'),
                          patch('os.stat', denied(native_stat)), patch('os.lstat', denied(native_lstat)),
                          patch.object(glob._StringGlobber, 'lstat', staticmethod(denied(native_lstat))),
                          patch.object(Path, 'iterdir', ordered)):
                        synchronous = discover_library({}, studio_scripts=True)
                        asynchronous = discover_library({}, studio_scripts=True, cancelled=lambda: False)
                    self.assertEqual(len(synchronous), 1)
                    self.assertEqual(synchronous[0].path, good / name / 'entry.json')
                    self.assertEqual(asynchronous, synchronous)

    def test_import_enumeration_failure_retains_collected_roots_and_interruption_propagates(self):
        imports = Path('imports')
        good = imports / 'good'
        def entries():
            yield good
            raise PermissionError('imports enumeration failed')
        with (patch.object(Path, 'iterdir', side_effect=entries),
              patch.object(Path, 'is_dir', return_value=True), patch.object(Path, 'exists', return_value=True)):
            self.assertEqual(_import_roots(imports, 'scripts', lambda: False), [good / 'scripts'])
        with patch.object(Path, 'iterdir', side_effect=PermissionError('imports inaccessible')):
            self.assertEqual(_import_roots(imports, 'scripts', lambda: False), [])
        for failed_check in ('is_dir', 'exists'):
            with self.subTest(failed_check=failed_check), patch.object(Path, 'iterdir', return_value=iter([good])):
                with (patch.object(Path, 'is_dir', side_effect=InterruptedError('stop') if failed_check == 'is_dir' else None,
                                   return_value=True),
                      patch.object(Path, 'exists', side_effect=InterruptedError('stop') if failed_check == 'exists' else None,
                                   return_value=True)):
                    with self.assertRaises(InterruptedError):
                        _import_roots(imports, 'scripts', lambda: False)

    def test_imported_workflows_local_python_and_changed_settings_match_synchronous_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts, workflows = root / 'scripts', root / 'workflows'
            imported = root / 'imports' / 'bundle'
            external = root / 'external'
            for folder in (scripts / 'python', workflows, imported / 'scripts', imported / 'workflows', external):
                folder.mkdir(parents=True)
            (scripts / 'python' / 'entry.py').write_text('def main(ctx): pass\n', encoding='utf-8')
            (imported / 'scripts' / 'imported.json').write_text('{}', encoding='utf-8')
            source = workflows / 'generated.py'
            source.write_text('def build_workflow(): return None\n', encoding='utf-8')
            (imported / 'workflows' / 'other.JSON').write_text('{}', encoding='utf-8')
            changed = external / 'extra.json'
            changed.write_text('{}', encoding='utf-8')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=scripts, WORKFLOWS_DIR=workflows):
                settings = {}
                for mutation in ('initial', 'new-root', 'invalid-python', 'rename', 'delete'):
                    if mutation == 'new-root':
                        settings[storage.SCRIPT_CATEGORY_DIRS[0][1]] = str(external)
                    elif mutation == 'invalid-python':
                        source.write_text('def broken(:\n', encoding='utf-8')
                    elif mutation == 'rename':
                        changed = changed.rename(external / 'renamed.json')
                    elif mutation == 'delete':
                        changed.unlink()
                    with self.subTest(mutation=mutation):
                        self.assertEqual(discover_library(settings, studio_scripts=True, cancelled=lambda: False),
                                         discover_library(settings, studio_scripts=True))

    def test_cancellation_during_validation_is_not_swallowed_as_an_oserror(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'entry.py').write_text('def main(ctx): pass\n', encoding='utf-8')
            stop = Event()
            original = storage.read_python_entry
            def read(path):
                result = original(path)
                stop.set()
                return result
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root, WORKFLOWS_DIR=root / 'workflows'):
                with patch.object(storage, 'read_python_entry', side_effect=read):
                    with self.assertRaises(InterruptedError):
                        discover_library({}, studio_scripts=True, cancelled=stop.is_set)

    def test_cancel_before_filesystem_and_during_candidate_collection(self):
        with patch.object(Path, 'walk', side_effect=AssertionError('must not enumerate')):
            with self.assertRaises(InterruptedError):
                discover_library({}, studio_scripts=True, cancelled=lambda: True)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(20):
                (root / f'{index}.json').write_text('{}', encoding='utf-8')
            calls = 0
            def cancelled():
                nonlocal calls
                calls += 1
                return calls >= 12
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root, WORKFLOWS_DIR=root / 'workflows'):
                with self.assertRaises(InterruptedError):
                    discover_library({}, studio_scripts=True, cancelled=cancelled)
            self.assertEqual(calls, 12)

    def test_cancel_checks_empty_directory_traversal_and_results_match_sync(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(20):
                (root / str(index)).mkdir()
            (root / 'sample.json').write_text('{}', encoding='utf-8')
            with patch.multiple(storage, BASE_DIR=root, SCRIPTS_DIR=root, WORKFLOWS_DIR=root / 'workflows'):
                sync = discover_library({}, studio_scripts=True)
                self.assertEqual(discover_library({}, studio_scripts=True, cancelled=lambda: False), sync)
                calls = 0
                def cancelled():
                    nonlocal calls
                    calls += 1
                    return calls >= 18
                with self.assertRaises(InterruptedError):
                    discover_library({}, studio_scripts=True, cancelled=cancelled)
                self.assertEqual(calls, 18)
