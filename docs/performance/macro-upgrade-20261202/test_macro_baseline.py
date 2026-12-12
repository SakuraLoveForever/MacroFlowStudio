"""Bounded non-UI baseline, loaded only through tests/run_headless.py."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

import psutil

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / 'AGENTS.md').is_file())
OUT = ROOT / '.tmp' / 'macro-upgrade-20261202' / 'pure-timing'
OUT.mkdir(parents=True, exist_ok=True)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str).encode('utf-8')).hexdigest()


class Baseline(unittest.TestCase):
    def test_bounded_workloads(self):
        process = psutil.Process()
        results = []

        def measure(name, action, describe=lambda value: value):
            before = process.memory_info()
            cpu = time.process_time_ns()
            start = time.perf_counter_ns()
            value = action()
            wall = time.perf_counter_ns() - start
            used = time.process_time_ns() - cpu
            after = process.memory_info()
            results.append(dict(name=name, wall_ms=wall / 1e6, cpu_ms=used / 1e6,
                                rss_before=before.rss, rss_after=after.rss,
                                rss_delta=after.rss-before.rss,
                                peak_wset=after.peak_wset, result=describe(value)))
            return value

        # The headless runner has already imported Qt and guard dependencies.
        # This is the remaining shell import, not process-to-first-frame startup.
        measure('guard_warm_shell_import', lambda: bool(importlib.import_module('macroflow.ui.qt.app').MainWindow))
        from macroflow.core import storage
        from macroflow.services.library import discover_library
        from macroflow.services.log_store import SessionLogStore
        from macroflow.ui.qt.pages.logs import _LogEntry, _LogModel
        from macroflow.ui.qt.workflow_run_state import WorkflowRunState

        settings = storage.load_app_settings()
        library_results = []
        for index in range(5):
            measure('settings_load', storage.load_app_settings, digest)
            measure('modules_load', storage.load_module_objects,
                    lambda value: dict(count=len(value), sha256=digest(value)))
            def library():
                entries = discover_library(settings, studio_scripts=True)
                library_results[:] = entries
                return entries
            def describe_library(entries):
                return dict(count=len(entries), kinds={kind: sum(item.kind == kind for item in entries)
                            for kind in ('script', 'workflow')}, sha256=digest([
                                (item.kind, str(item.path.relative_to(ROOT)) if item.path.is_relative_to(ROOT)
                                 else str(item.path), item.name, item.category, item.detail) for item in entries]))
            measure('library_discovery', library, describe_library)

        workflows = [item.path for item in library_results
                     if item.kind == 'workflow' and item.path.suffix.lower() == '.json']
        for index in range(5):
            def load_workflows():
                loaded = [storage.load_workflow(path) for path in workflows]
                return loaded
            measure('workflow_json_load', load_workflows,
                    lambda loaded: dict(count=len(loaded), steps=[len(item.steps or []) for item in loaded],
                                        sha256=digest([repr(item) for item in loaded])))

            def state_cycles():
                state = WorkflowRunState()
                for run in range(1, 1001):
                    assert state.apply(dict(kind='started', workflow_id=1, workflow_run=run), 1)
                    assert state.apply(dict(kind='workflow_stopping', workflow_id=1, workflow_run=run), 1)
                    assert not state.settle(True)
                    assert state.settle(False)
                assert state.phase == 'stopped' and state.run == 1000
                return dict(cycles=1000, phase=state.phase, run=state.run)
            measure('state_start_stop_1000', state_cycles)

            def log_write(unique):
                folder = OUT / 'log-fixtures' / os.environ['BASELINE_ROUND'] / str(index) / ('unique' if unique else 'dedup')
                store = SessionLogStore(folder)
                # No real cursor inspection; real timestamp, lock and disk append remain.
                with patch.object(store, '_cursor_text', new=lambda: '[鼠标 0,0]'):
                    shown = [store.event('基线事件 ' + str(row if unique else 0)) for row in range(1000)]
                    store.flush()
                data = store.event_path.read_text(encoding='utf-8')
                assert sum(bool(item) for item in shown) == (1000 if unique else 1)
                assert ('重复 999 次' in data) if not unique else ('基线事件 999' in data)
                return dict(events=1000, visible_returns=sum(bool(item) for item in shown),
                            bytes=store.event_path.stat().st_size, disk_lines=len(data.splitlines()))
            measure('log_unique_1000', lambda: log_write(True))
            measure('log_dedup_1000', lambda: log_write(False))

            def log_model():
                entries = [_LogEntry.parse('event', f'[12:30:00] [鼠标 0,0] 基线事件 {row}') for row in range(1000)]
                model = _LogModel()
                model.extend(entries)
                self.assertEqual(model.rowCount(), 1000)
                self.assertEqual(model.data(model.index(999, 2)), '基线事件 999')
                model.remove_first(200)
                self.assertEqual(model.rowCount(), 800)
                return dict(parsed=1000, remaining=model.rowCount(), first=model.data(model.index(0, 2)))
            measure('log_parse_model_1000', log_model)

        output = OUT / f'raw-round-{os.environ["BASELINE_ROUND"]}.json'
        output.write_text(json.dumps(dict(results=results), ensure_ascii=False, indent=2), encoding='utf-8')


class ProfileBaseline(unittest.TestCase):
    def test_profile_discovery(self):
        import cProfile
        import pstats
        from macroflow.core import storage
        from macroflow.services.library import discover_library
        settings = storage.load_app_settings()
        profile = cProfile.Profile()
        entries = profile.runcall(discover_library, settings, studio_scripts=True)
        profile.dump_stats(str(OUT / 'library-discovery.prof'))
        with (OUT / 'library-discovery-profile.txt').open('w', encoding='utf-8') as stream:
            stream.write(f'entries={len(entries)}\n')
            pstats.Stats(profile, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(35)

