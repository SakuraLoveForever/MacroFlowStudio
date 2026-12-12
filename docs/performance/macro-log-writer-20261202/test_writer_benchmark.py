"""Real-file paired benchmark, run only inside tests/run_headless.py guards."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import sys
import time
import unittest
from datetime import datetime

import psutil

BASE = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
OUT = BASE / '.tmp/macro-log-writer/paired'
SOURCE = BASE / 'src/macroflow/services/log_store.py'
FIXTURE = HERE / 'inputs.json'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest():
    paths = [p for p in (BASE / 'src').rglob('*.py')]
    paths.extend((BASE / 'tests').rglob('*.py'))
    paths.extend(p for p in HERE.iterdir() if p.suffix in ('.py', '.json') and p.name != 'evidence.json')
    return {p.relative_to(BASE).as_posix(): sha(p) for p in sorted(paths)}


def load(path, name, fixed):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    class FixedDatetime:
        @staticmethod
        def now():
            return fixed
    module.datetime = FixedDatetime
    module.SessionLogStore._stamp = staticmethod(lambda: fixed.strftime('%H:%M:%S'))
    module.SessionLogStore._cursor_text = staticmethod(lambda: '[鼠标 12,34]')
    return module.SessionLogStore


class PairedWriterBenchmark(unittest.TestCase):
    def test_pair(self):
        pair = int(os.environ['LOG_WRITER_PAIR'])
        before_manifest = manifest()
        data = json.loads(FIXTURE.read_text(encoding='utf-8'))
        fixed = datetime.fromisoformat(data['now'])
        classes = {'old': load(HERE / 'before_log_store.py', 'old_writer', fixed),
                   'new': load(SOURCE, 'new_writer', fixed)}
        root = OUT / str(pair) / str(time.time_ns())
        root.mkdir(parents=True)
        process = psutil.Process()
        rows = []
        artifacts = {}
        order = ('old', 'new') if pair % 2 == 0 else ('new', 'old')
        for workload in ('construct', 'event', 'trace', 'global', 'duplicate', 'flush', 'mixed'):
            for variant in order:
                Store = classes[variant]
                directory = root / workload / variant
                directory.mkdir(parents=True)
                store = Store(directory, now=fixed, clock=lambda: data['clock'])
                results = []
                flush_stores = []
                if workload == 'flush':
                    # Distinct files with a real pending summary, created before timing.
                    for index in range(data['count']):
                        pending = Store(directory / str(index), now=fixed, clock=lambda: data['clock'])
                        pending.event(data['repeat'])
                        pending.event(data['repeat'])
                        flush_stores.append(pending)
                def work():
                    if workload == 'construct':
                        for _ in data['messages']:
                            results.append(Store(directory, now=fixed, clock=lambda: data['clock']))
                    elif workload == 'flush':
                        for pending in flush_stores:
                            results.append(pending.flush())
                    else:
                        for index, message in enumerate(data['messages']):
                            if workload in ('event', 'mixed'):
                                results.append(store.event(message))
                            if workload in ('trace', 'mixed'):
                                results.append(store.trace(message, module_detail=index % 2 == 0))
                            if workload in ('global', 'mixed'):
                                results.append(store.global_event('workflow' if index % 2 else 'script', message))
                            if workload == 'duplicate':
                                results.append(store.event(data['repeat']))
                        if workload == 'duplicate':
                            store.flush()
                rss_before = process.memory_info().rss
                cpu_before = time.process_time_ns()
                wall_before = time.perf_counter_ns()
                work()
                wall_ns = time.perf_counter_ns() - wall_before
                cpu_ns = time.process_time_ns() - cpu_before
                memory = process.memory_info()
                # Validation, hashes, artifact reads/writes are all outside timing.
                returned = ([dict(event=s.event_path.name, trace=s.trace_path.name, global_=s.global_path.name)
                             for s in results] if workload == 'construct' else results)
                return_bytes = json.dumps(returned, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                (directory / 'returns.json').write_bytes(return_bytes)
                files = {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob('*.log')}
                artifacts[workload, variant] = (return_bytes, files)
                rows.append(dict(pair=pair, workload=workload, variant=variant, wall_ns=wall_ns, cpu_ns=cpu_ns,
                                 rss_before=rss_before, rss_after=memory.rss, cumulative_peak_wset=memory.peak_wset,
                                 returns=dict(count=len(returned), sha256=hashlib.sha256(return_bytes).hexdigest(),
                                              path=(directory / 'returns.json').relative_to(BASE).as_posix()),
                                 files=[dict(path=(directory / p).relative_to(BASE).as_posix(), bytes=len(content),
                                             sha256=hashlib.sha256(content).hexdigest()) for p, content in sorted(files.items())]))
            old_returns, old_files = artifacts[workload, 'old']
            new_returns, new_files = artifacts[workload, 'new']
            self.assertEqual(old_returns, new_returns, workload + ' returned bytes')
            self.assertEqual(old_files, new_files, workload + ' complete file bytes')
        self.assertEqual(before_manifest, manifest(), 'source/input drift during sample')
        loaded = {}
        for module in tuple(sys.modules.values()):
            value = getattr(module, '__file__', None)
            if value:
                path = Path(value)
                if path.is_file():
                    loaded[str(path)] = sha(path)
        report = dict(pair=pair, order=order, rows=rows, source_manifest=before_manifest,
                      loaded_module_manifest=loaded, fixture_sha256=sha(FIXTURE),
                      python=sys.version, platform=platform.platform(), pid=os.getpid(),
                      byte_equality_all_workloads=True)
        (OUT / f'pair-{pair}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
