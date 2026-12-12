"""Real QtCore/business slices; execute only inside tests/run_headless.py."""
from collections import deque
import cProfile
import hashlib
import json
import os
from pathlib import Path
import pstats
import time
from types import SimpleNamespace
import unittest

import psutil
from PySide6.QtCore import (QCoreApplication, QItemSelectionModel, QModelIndex,
                           QPersistentModelIndex, QSortFilterProxyModel, Qt, QTimer)

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
OUT = ROOT / '.tmp' / 'macro-page-paths'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str).encode('utf-8')).hexdigest()


class PagePaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fail if someone imports this tool without the repository's active guard.
        from PySide6 import QtWidgets
        cls.guard = QtWidgets.QWidget.__init__
        if not hasattr(cls.guard, 'side_effect'):
            raise RuntimeError('Run via tests/run_headless.py, not directly')
        cls.app = QCoreApplication.instance() or QCoreApplication([])
        if type(cls.app) is not QCoreApplication:
            raise RuntimeError('Only QCoreApplication is permitted')

    def test_model_contracts(self):
        from macroflow.core import storage
        from macroflow.ui.qt.models import ModuleTableModel
        from macroflow.ui.qt.pages.logs import _LogEntry, _LogModel

        objects = storage.load_module_objects()
        self.assertEqual(len(objects), 242)
        model = ModuleTableModel(objects)
        selection = QItemSelectionModel(model)
        selection.setCurrentIndex(model.index(0, 0), QItemSelectionModel.ClearAndSelect)
        anchor = QPersistentModelIndex(model.index(0, 0))
        actions = {key for key, obj in objects.items() if obj.get('module_kind') == 'action'}
        model.set_checked_keys(actions)
        model.set_test_result(model.key_at(0), True, 'diagnostic only')
        model.set_objects(objects)
        self.assertFalse(anchor.isValid())
        self.assertFalse(selection.currentIndex().isValid())
        self.assertEqual(selection.selectedIndexes(), [])
        self.assertEqual(model.checked_keys(), actions)
        self.assertEqual(model._tests, {})

        logs = _LogModel()
        entries = [_LogEntry.parse('event', f'[12:30:00] message {row}') for row in range(5)]
        for row, entry in enumerate(entries, 1):
            entry.order = row
        logs.extend(entries)
        proxy = QSortFilterProxyModel()
        proxy.setSourceModel(logs)
        selection = QItemSelectionModel(proxy)
        selection.setCurrentIndex(proxy.index(3, 0), QItemSelectionModel.ClearAndSelect)
        anchor = QPersistentModelIndex(proxy.index(3, 0))
        logs.remove_expired({'event': 3})
        logs.extend([_LogEntry.parse('event', '[12:30:00] appended')])
        self.assertTrue(anchor.isValid())
        self.assertEqual(anchor.row(), 1)
        self.assertEqual(selection.currentIndex().row(), 1)
        self.assertEqual(proxy.data(proxy.index(anchor.row(), 2)), 'message 3')
        logs.replace(logs.entries[:])
        self.assertFalse(anchor.isValid())
        self.assertFalse(selection.currentIndex().isValid())

    def test_bounded_workloads(self):
        from macroflow.core import storage
        from macroflow.core.external_plugins import discover_plugins, PLUGINS_DIR
        from macroflow.core.log_preferences import LOG_LINE_LIMITS
        from macroflow.services.autoroute_catalog import autoroute_catalog
        from macroflow.services.library import discover_library
        from macroflow.ui.qt.models import (MODULE_TIME_COLUMN, ModuleFilterProxy,
                                            ModuleTableModel, WorkflowSectionProxy,
                                            WorkflowTableModel)
        from macroflow.ui.qt.pages.logs import LogsPage, _LogEntry, _LogModel, _SEARCH_ROLE
        from macroflow.ui.qt.script_picker import chapter_choices, script_choices
        from macroflow.workflow_preview import load_workflow_preview

        settings = storage.load_app_settings()
        objects = storage.load_module_objects()
        library = discover_library(settings, studio_scripts=True)
        self.assertEqual(len(library), 258)
        self.assertEqual(len(objects), 242)
        self.assertTrue(PLUGINS_DIR.is_dir())  # Existing folder only; no plugin seeding.
        process = psutil.Process()
        results = []
        profiles = {}

        def measure(name, action, validate, prepare=None):
            if prepare is not None:
                prepare()
            before = process.memory_info()
            cpu, start = time.process_time_ns(), time.perf_counter_ns()
            value = action()
            wall = time.perf_counter_ns() - start
            used = time.process_time_ns() - cpu
            after = process.memory_info()
            validate(value)
            results.append(dict(name=name, wall_ms=wall / 1e6, cpu_ms=used / 1e6,
                                rss_before=before.rss, rss_after=after.rss,
                                rss_delta=after.rss - before.rss,
                                peak_wset=after.peak_wset, sha256=digest(value)))
            if os.environ.get('PAGE_PATH_PROFILE') == '1':
                if prepare is not None:
                    prepare()
                profile = cProfile.Profile()
                profiled = profile.runcall(action)
                self.assertEqual(digest(profiled), digest(value))
                stats = pstats.Stats(profile)
                profiles[name] = dict(total_calls=stats.total_calls,
                                     primitive_calls=stats.prim_calls,
                                     functions=[dict(file=f, line=line, function=fn,
                                                     primitive_calls=cc, calls=nc,
                                                     own_seconds=tt, cumulative_seconds=ct)
                                                for (f, line, fn), (cc, nc, tt, ct, _) in stats.stats.items()])

        def describe_library(entries):
            return [(i.kind, str(i.path), i.name, i.category, i.detail) for i in entries]

        measure('library_discover_258',
                lambda: describe_library(discover_library(settings, studio_scripts=True)),
                lambda rows: self.assertEqual(rows, describe_library(library)))

        # These are actual picker business functions, not a fabricated Qt list model.
        measure('library_script_choices_258', lambda: dict(
            choices=script_choices(library, ''), chapters=chapter_choices(library, 'mainline')),
            lambda value: self.assertEqual(len(value['choices']), sum(i.kind == 'script' for i in library)))

        def catalog():
            return [dict(chapter=s.chapter, name=s.name, originals=list(s.originals),
                         native=[(i.path, i.name, i.category) for i in s.native_choices])
                    for s in autoroute_catalog(library)]

        measure('library_autoroute_catalog_258', catalog,
                lambda rows: self.assertGreater(len(rows), 0))

        def plugins():
            return [dict(path=p.path, name=p.name, description=p.description, kind=p.kind,
                         entry=p.entry, settings=p.settings, resident=p.resident)
                    for p in discover_plugins(folder=PLUGINS_DIR)]

        measure('plugins_explicit_folder_readonly', plugins,
                lambda rows: self.assertGreater(len(rows), 0))

        workflow_sources = [i.path for i in library if i.kind == 'workflow' and i.path.suffix.lower() == '.py']
        def previews():
            values = []
            for path in workflow_sources:
                preview, note = load_workflow_preview(path, objects, library=library)
                values.append((str(path), preview.to_dict() if preview else None, note))
            return values
        measure('workflow_literal_previews', previews,
                lambda rows: self.assertEqual(len(rows), len(workflow_sources)))

        model = ModuleTableModel(objects)
        proxies = [ModuleFilterProxy(), ModuleFilterProxy()]
        for proxy, kind in zip(proxies, ('recognition', 'action')):
            proxy.setSourceModel(model)
            proxy.set_kind(kind)
            proxy.sort(MODULE_TIME_COLUMN, Qt.DescendingOrder)
            proxy.rowCount()
        def reset_modules():
            model.set_objects(objects)
            return [[model.key_at(p.mapToSource(p.index(row, 0)).row())
                     for row in range(p.rowCount())] for p in proxies]
        measure('module_reset_two_sorted_proxies_242', reset_modules,
                lambda rows: self.assertEqual(sum(map(len, rows)), 242))
        measure('module_displayrole_sweep_242x9',
                lambda: [[model.data(model.index(row, col)) for col in range(model.columnCount())]
                         for row in range(model.rowCount())],
                lambda rows: self.assertEqual(len(rows), 242))

        json_paths = [i.path for i in library if i.kind == 'workflow' and i.path.suffix.lower() == '.json']
        def workflows():
            values = []
            for path in json_paths:
                workflow = storage.load_workflow(path)
                workflow_model = WorkflowTableModel(module_objects=objects)
                workflow_model.set_steps(workflow.steps)
                sections = [WorkflowSectionProxy(False), WorkflowSectionProxy(True)]
                for proxy in sections:
                    proxy.setSourceModel(workflow_model)
                values.append(dict(path=str(path), steps=workflow.steps,
                                   counts=[p.rowCount() for p in sections]))
            return values
        measure('workflow_json_load_model_sections', workflows,
                lambda rows: self.assertEqual(len(rows), len(json_paths)))

        sources = ('event', 'trace', 'workflow', 'script')
        def log_fixture(fill):
            host = SimpleNamespace(_history={s: deque(maxlen=max(LOG_LINE_LIMITS)) for s in sources},
                                   _pending=[], _sequence=0, _flush_timer=QTimer())
            host._flush_timer.setSingleShot(True)
            host._flush_timer.setInterval(60)
            logs = _LogModel()
            proxy = QSortFilterProxyModel()
            proxy.setSourceModel(logs)
            proxy.setFilterRole(_SEARCH_ROLE)
            proxy.setFilterCaseSensitivity(Qt.CaseInsensitive)
            if fill:
                for row in range(4000):
                    LogsPage._receive(host, sources[row % 4], f'[12:30:00] retained {row}')
                logs.extend(host._pending)
                host._pending.clear()
            return host, logs, proxy

        def log_slice(fill, batch_size):
            host, logs, proxy = log_fixture(fill)
            for start in range(0, 1000, batch_size):
                for row in range(start, start + batch_size):
                    LogsPage._receive(host, sources[row % 4], f'[12:30:01] incoming {row}')
                # Exact model-update slice in LogsPage._flush_pending, excluding widget geometry.
                pending, host._pending = host._pending, []
                host._flush_timer.stop()
                cutoffs = {source: entries[-min(1000, len(entries))].order
                           for source, entries in host._history.items() if entries}
                logs.remove_expired(cutoffs)
                logs.extend([entry for entry in pending if entry.order >= cutoffs[entry.source]])
                proxy.rowCount()
            proxy.setFilterFixedString('incoming')
            return dict(rows=logs.rowCount(), filtered=proxy.rowCount(), sequence=host._sequence,
                        entries=[(e.source, e.raw, e.time, e.message, e.level, e.order) for e in logs.entries])

        measure('log_receive_model_burst_1000', lambda: log_slice(False, 1000),
                lambda value: self.assertEqual((value['rows'], value['filtered']), (1000, 1000)))
        measure('log_retention_4000_setup_plus_1000_in_10_batches', lambda: log_slice(True, 100),
                lambda value: self.assertEqual((value['rows'], value['filtered'], value['sequence']), (4000, 1000, 5000)))

        # A second timed path excludes the 4000-row setup: real steady-state update only.
        host = logs = proxy = None
        def prepare_steady():
            nonlocal host, logs, proxy
            host, logs, proxy = log_fixture(True)
        def steady_update():
            start = host._sequence
            for row in range(1000):
                LogsPage._receive(host, sources[row % 4], f'[12:30:01] steady {start + row}')
            pending, host._pending = host._pending, []
            host._flush_timer.stop()
            cutoffs = {s: entries[-1000].order for s, entries in host._history.items()}
            logs.remove_expired(cutoffs)
            logs.extend([e for e in pending if e.order >= cutoffs[e.source]])
            return dict(rows=logs.rowCount(), proxy_rows=proxy.rowCount(),
                        source_counts={s: sum(e.source == s for e in logs.entries) for s in sources},
                        entries=[(e.source, e.raw, e.time, e.message, e.level, e.order) for e in logs.entries])
        def check_steady(value):
            self.assertEqual((value['rows'], value['proxy_rows']), (4000, 4000))
            self.assertEqual(value['source_counts'], {s: 1000 for s in sources})
            self.assertEqual([e[-1] for e in value['entries']], list(range(1001, 5001)))
            self.assertEqual(value['entries'][-1][3], 'steady 4999')
        measure('log_retention_4000_steady_plus_1000_one_batch', steady_update,
                check_steady, prepare_steady)

        OUT.mkdir(parents=True, exist_ok=True)
        output = dict(results=results, profiles=profiles, fixture=dict(
            library=258, modules=242, workflow_sources=len(workflow_sources),
            workflow_json=len(json_paths), max_per_source=max(LOG_LINE_LIMITS),
            library_sha256=digest(describe_library(library)), modules_sha256=digest(objects)))
        (OUT / f'raw-{os.environ["PAGE_PATH_ROUND"]}.json').write_text(
            json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
