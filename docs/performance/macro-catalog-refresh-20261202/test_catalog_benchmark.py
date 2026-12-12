"""Guarded QtCore owner-publication benchmark. No widgets or full AppContext init."""
from copy import deepcopy
import cProfile
from dataclasses import asdict
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import pstats
import statistics
import sys
from threading import Event, get_ident
import time
from types import SimpleNamespace
import unittest

import psutil
from PySide6.QtCore import QCoreApplication, QObject, Slot
from macroflow.core import storage
from macroflow.services.library import discover_library
from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.workflows import WorkflowsPage

HERE = Path(__file__).resolve().parent
ROOT = storage.BASE_DIR


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode('utf8')).hexdigest()


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / 'baseline' / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


old_catalog = load('macroflow.services._catalog_baseline', 'autoroute_catalog.py')
old_refresh = load('macroflow.services._refresh_baseline', 'library_refresh.py')
old_context = load('macroflow.ui.qt._context_baseline', 'context.py')
old_page = load('macroflow.ui.qt.pages._workflows_baseline', 'workflows.py')
old_context.LibraryRefresh = old_refresh.LibraryRefresh
old_page.autoroute_catalog = old_catalog.autoroute_catalog


def manifest(settings):
    roots = [ROOT / 'src', storage.SCRIPTS_DIR, storage.WORKFLOWS_DIR, ROOT / 'imports', ROOT / 'plugins']
    roots += [storage.resolve_path(settings[key]) for _, key, _ in storage.SCRIPT_CATEGORY_DIRS
              if isinstance(settings.get(key), str) and settings[key].strip()]
    files = {storage.SETTINGS_PATH, ROOT / 'module_settings.json', ROOT / 'template_regions.json',
             ROOT / 'tests/run_headless.py', Path(__file__).resolve()}
    files.update((HERE / 'baseline').glob('*.py'))
    # Include every byte of every data file, not merely accepted library entries.
    for root in roots:
        files.update(path for path in root.rglob('*') if path.is_file() and '__pycache__' not in path.parts)
    return {str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path):
            hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(files) if path.is_file()}


class Category:
    def findData(self, value): return 0
    def blockSignals(self, value): return False
    def removeItem(self, value): pass


def context_class(base, method):
    class MeasuredContext(base):
        def __init__(self, settings):
            QObject.__init__(self)
            self.settings = deepcopy(settings)
            self.library = []
            self.autoroute_catalog = ()
            self.owner_slices = []
            self._setup_library_refresh()
            self.page = SimpleNamespace(context=self, queue_category=Category(), _refresh_queue_filters=lambda: None)
            self.libraryChanged.connect(lambda: method(self.page))

        @Slot(object, object, str)
        def _finish_library_refresh(self, *args):
            cpu, start = time.process_time_ns(), time.perf_counter_ns()
            base._finish_library_refresh(self, *args)
            self.owner_slices.append(dict(wall_ms=(time.perf_counter_ns()-start)/1e6,
                cpu_ms=(time.process_time_ns()-cpu)/1e6, thread=get_ident()))
    return MeasuredContext


OldContext = context_class(old_context.AppContext, old_page.WorkflowsPage._refresh_queue_catalog)
NewContext = context_class(AppContext, WorkflowsPage._refresh_queue_catalog)


class CatalogBenchmark(unittest.TestCase):
    def test_real_library_pairs(self):
        from PySide6 import QtWidgets
        self.assertTrue(hasattr(QtWidgets.QWidget.__init__, 'side_effect'), 'run guarded')
        app = QCoreApplication.instance() or QCoreApplication([])
        self.assertIs(type(app), QCoreApplication)
        settings = storage.load_app_settings()
        inputs = manifest(settings)
        library = discover_library(settings, studio_scripts=True)
        self.assertEqual(len(library), 258)
        reference = dict(library=[asdict(item) for item in library],
                         catalog=[asdict(stage) for stage in old_catalog.autoroute_catalog(library)])
        self.assertGreater(len(reference['catalog']), 0)
        originals = [path for stage in reference['catalog'] for path in stage['originals']]
        self.assertTrue(all(str(path.relative_to(ROOT)) in inputs for path in originals))
        self.assertTrue(all(str(item.path.relative_to(ROOT)) in inputs for item in library))
        samples = []
        process = psutil.Process()
        # Raw output gets flushed after every sample, including failed/noisy batches.
        output = HERE / ('profile.json' if os.environ.get('CATALOG_PROFILE') else 'results.json')
        data = dict(inputs=inputs, input_sha256=digest(inputs), reference=reference,
            library_sha256=digest(reference['library']), catalog_sha256=digest(reference['catalog']),
            original_count=len(originals), library_count=len(library), catalog_count=len(reference['catalog']),
            python=sys.executable, version=sys.version, platform=platform.platform(), samples=samples)
        def save():
            output.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf8')
        save()
        if os.environ.get('CATALOG_PROFILE'):
            profiles = {}
            for name, builder in (('old', old_catalog.autoroute_catalog), ('new', autoroute_catalog)):
                profile = cProfile.Profile()
                value = profile.runcall(builder, library)
                self.assertEqual(digest([asdict(stage) for stage in value]), data['catalog_sha256'])
                stats = pstats.Stats(profile)
                profiles[name] = [dict(file=f, line=line, function=fn, calls=nc, own_seconds=tt, cumulative_seconds=ct)
                    for (f, line, fn), (cc, nc, tt, ct, callers) in stats.stats.items()]
            data['profiles'] = profiles
        else:
            for pair in range(5):
                for variant in (('old', 'new') if pair % 2 == 0 else ('new', 'old')):
                    context = (OldContext if variant == 'old' else NewContext)(settings)
                    sent = Event()
                    original = context._library_refresh.finished
                    def finished(*args):
                        original(*args)
                        sent.set()
                    context._library_refresh.finished = finished
                    before = process.memory_info()
                    cpu, started = time.process_time_ns(), time.perf_counter_ns()
                    self.assertTrue(context.start_library_refresh())
                    returned = time.perf_counter_ns()
                    self.assertTrue(sent.wait(30))
                    queued = time.perf_counter_ns()
                    self.assertTrue(context.library_refresh_running)
                    app.processEvents()
                    ended, used = time.perf_counter_ns(), time.process_time_ns()-cpu
                    after = process.memory_info()
                    self.assertFalse(context.library_refresh_running)
                    self.assertEqual(len(context.owner_slices), 1)
                    self.assertEqual(context.owner_slices[0]['thread'], get_ident())
                    catalog = list(context.page._queue_autoroutes.values())
                    result = dict(library=[asdict(item) for item in context.library], catalog=[asdict(stage) for stage in catalog])
                    self.assertEqual(result, reference)
                    sample = dict(pair=pair, variant=variant, request_return_ms=(returned-started)/1e6,
                        total_wall_ms=(ended-started)/1e6, total_cpu_ms=used/1e6,
                        worker_to_queued_ms=(queued-started)/1e6, owner_wall_ms=context.owner_slices[0]['wall_ms'],
                        owner_cpu_ms=context.owner_slices[0]['cpu_ms'], rss_before=before.rss, rss_after=after.rss,
                        rss_delta=after.rss-before.rss, cumulative_peak_wset=after.peak_wset,
                        library_sha256=digest(result['library']), catalog_sha256=digest(result['catalog']))
                    samples.append(sample)
                    save()
                    self.assertEqual(manifest(settings), inputs, 'input drift invalidates batch')
                    context._library_refresh.close()
                    context.deleteLater()
                    app.processEvents()
            data['summary'] = {v: {key: dict(median=statistics.median(s[key] for s in samples if s['variant']==v),
                minimum=min(s[key] for s in samples if s['variant']==v), maximum=max(s[key] for s in samples if s['variant']==v))
                for key in ('request_return_ms', 'total_wall_ms', 'total_cpu_ms', 'owner_wall_ms', 'owner_cpu_ms', 'rss_delta')}
                for v in ('old', 'new')}
        self.assertEqual(manifest(settings), inputs)
        data['fixture_verified'] = True
        save()
        print(json.dumps({key: data[key] for key in ('summary', 'library_count', 'catalog_count', 'original_count',
            'library_sha256', 'catalog_sha256', 'input_sha256') if key in data}, indent=2))
