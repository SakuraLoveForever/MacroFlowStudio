"""Final before/current pure-business pairs; workers run under run_headless.py."""
from __future__ import annotations

from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
LIBRARY_BASE = ROOT / 'docs/performance/macro-library-optimization-20261202'
WRITER_BASE = ROOT / 'docs/performance/macro-log-writer-20261202'
LOGS = ROOT / '.tmp/test-logs'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def hash_files(paths):
    return {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}


def assert_equal(expected, actual, label):
    if expected != actual:
        raise AssertionError(f'{label}: complete output or input differs')


def inputs():
    from macroflow.core import storage
    settings = storage.load_app_settings()
    roots = [ROOT / 'src', ROOT / 'tests', storage.SCRIPTS_DIR, storage.WORKFLOWS_DIR,
             ROOT / 'imports', ROOT / 'plugins']
    roots.extend(storage.resolve_path(settings[key]) for _, key, _ in storage.SCRIPT_CATEGORY_DIRS
                 if isinstance(settings.get(key), str) and settings[key].strip())
    files = {Path(__file__), LIBRARY_BASE / 'library.before.py',
             LIBRARY_BASE / 'script_paths.before.py', WRITER_BASE / 'before_log_store.py',
             WRITER_BASE / 'inputs.json', storage.SETTINGS_PATH, ROOT / 'template_regions.json',
             ROOT / 'module_settings.json', ROOT / 'requirements-qt.txt'}
    for root in roots:
        files.update(p for p in root.rglob('*') if p.is_file() and '__pycache__' not in p.parts
                     and p.suffix.lower() in {'.py', '.json', '.txt', '.lua', '.toml'})
    return settings, hash_files(p for p in files if p.is_file())


def load_snapshot(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def pair_order(pair):
    return ['before', 'current'] if pair % 2 == 0 else ['current', 'before']


def timed(work):
    process = psutil.Process()
    memory_before = process.memory_info()
    cpu_before = time.process_time_ns()
    start = time.perf_counter_ns()
    result = work()
    wall = time.perf_counter_ns() - start
    cpu = time.process_time_ns() - cpu_before
    memory_after = process.memory_info()
    return result, dict(wall_ns=wall, cpu_ns=cpu, rss_before=memory_before.rss,
                        rss_after=memory_after.rss, cumulative_peak_wset=memory_after.peak_wset)


def measure_pair():
    from macroflow.core import storage
    from macroflow.services import library, log_store
    run = Path(os.environ['MACRO_FINAL_RUN'])
    pair = int(os.environ['MACRO_FINAL_PAIR'])
    frozen = json.loads((run / 'inputs.json').read_text(encoding='utf-8'))
    settings, current = inputs()
    assert_equal(frozen, current, 'inputs before pair')
    old_library = load_snapshot(LIBRARY_BASE / 'library.before.py', 'final_old_library')
    old_paths = load_snapshot(LIBRARY_BASE / 'script_paths.before.py', 'final_old_paths')
    old_writer = load_snapshot(WRITER_BASE / 'before_log_store.py', 'final_old_writer')
    fixture = json.loads((WRITER_BASE / 'inputs.json').read_text(encoding='utf-8'))
    fixed = datetime.fromisoformat(fixture['now'])
    class FixedDatetime:
        @staticmethod
        def now():
            return fixed
    rows, outputs = [], {}
    root = run / f'pair-{pair}'
    root.mkdir()
    for variant in pair_order(pair):
        discover = old_library.discover_library if variant == 'before' else library.discover_library
        category = old_paths.ScriptCategoryIndex if variant == 'before' else storage.ScriptCategoryIndex
        with patch.object(storage, 'ScriptCategoryIndex', category):
            items, metrics = timed(lambda: discover(settings, studio_scripts=True))
        complete = [(item.kind, str(item.path), item.name, item.category, item.detail) for item in items]
        outputs[variant] = complete
        rows.append(dict(workload='library', variant=variant, count=len(complete),
                         output_sha256=digest(complete), **metrics))
    assert_equal(outputs['before'], outputs['current'], 'library ordered fields')
    library_output = root / 'library-output.json'
    library_output.write_text(json.dumps(outputs['current'], ensure_ascii=False, indent=2), encoding='utf-8')
    for workload in ('event', 'trace', 'global', 'mixed'):
        artifacts = {}
        for variant in pair_order(pair):
            Store = old_writer.SessionLogStore if variant == 'before' else log_store.SessionLogStore
            directory = root / workload / variant
            directory.mkdir(parents=True)
            writer = old_writer if variant == 'before' else log_store
            with patch.object(writer, 'datetime', FixedDatetime), \
                 patch.object(Store, '_stamp', staticmethod(lambda: fixed.strftime('%H:%M:%S'))), \
                 patch.object(Store, '_cursor_text', staticmethod(lambda: '[鼠标 12,34]')):
                store = Store(directory, now=fixed, clock=lambda: fixture['clock'])
                returned = []

                def work():
                    for index, message in enumerate(fixture['messages']):
                        if workload in ('event', 'mixed'):
                            returned.append(store.event(message))
                        if workload in ('trace', 'mixed'):
                            returned.append(store.trace(message, module_detail=index % 2 == 0))
                        if workload in ('global', 'mixed'):
                            returned.append(store.global_event('workflow' if index % 2 else 'script', message))

                _, metrics = timed(work)
            return_bytes = json.dumps(returned, ensure_ascii=False, separators=(',', ':')).encode()
            (directory / 'returns.json').write_bytes(return_bytes)
            files = {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob('*.log')}
            artifacts[variant] = return_bytes, files
            streams = {kind: hashlib.sha256(path.read_bytes()).hexdigest()
                       for kind, path in (('event', store.event_path), ('trace', store.trace_path),
                                          ('global', store.global_path)) if path.is_file()}
            rows.append(dict(workload=workload, variant=variant, count=len(returned),
                             output_sha256=digest([hashlib.sha256(return_bytes).hexdigest(),
                                                   streams]),
                             stream_sha256=streams,
                             returns_sha256=hashlib.sha256(return_bytes).hexdigest(),
                             files={p: dict(bytes=len(b), sha256=hashlib.sha256(b).hexdigest()) for p, b in files.items()},
                             **metrics))
        assert_equal(artifacts['before'], artifacts['current'], workload + ' returns and complete file bytes')
    assert_equal(frozen, inputs()[1], 'inputs after pair')
    loaded = hash_files(Path(value) for module in tuple(sys.modules.values())
                        if (value := getattr(module, '__file__', None)) and Path(value).is_file())
    report = dict(pair=pair, order=pair_order(pair), rows=rows,
                  library_output=str(library_output.relative_to(run)), library_output_sha256=digest(outputs['current']),
                  input_sha256=digest(frozen), loaded_module_manifest=loaded,
                  pid=os.getpid(), python=sys.version, executable=sys.executable, platform=platform.platform())
    (run / f'raw-{pair}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


def aggregate(reports):
    assert_equal(list(range(5)), [r['pair'] for r in reports], 'five ordered pairs')
    for report in reports:
        assert_equal(pair_order(report['pair']), report['order'], 'alternating order')
        assert_equal(sorted(('library', 'event', 'trace', 'global', 'mixed')),
                     sorted({row['workload'] for row in report['rows']}), 'complete workload set')
    workloads = ('library', 'event', 'trace', 'global', 'mixed')
    stats = {}
    for workload in workloads:
        stats[workload] = {}
        if len({row['output_sha256'] for r in reports for row in r['rows'] if row['workload'] == workload}) != 1:
            raise AssertionError('semantic output differs across variants or pairs')
        for variant in ('before', 'current'):
            samples = [[row for row in r['rows'] if row['workload'] == workload and row['variant'] == variant]
                       for r in reports]
            assert_equal([1] * 5, [len(s) for s in samples], 'one sample per variant')
            samples = [s[0] for s in samples]
            if len({s['output_sha256'] for s in samples}) != 1:
                raise AssertionError('semantic output drift across pairs')
            stats[workload][variant] = dict(
                wall_median_ms=statistics.median(s['wall_ns'] for s in samples) / 1e6,
                wall_min_ms=min(s['wall_ns'] for s in samples) / 1e6,
                wall_max_ms=max(s['wall_ns'] for s in samples) / 1e6,
                cpu_median_ms=statistics.median(s['cpu_ns'] for s in samples) / 1e6,
                rss_delta_median=statistics.median(s['rss_after'] - s['rss_before'] for s in samples),
                peak_working_set_max=max(s['cumulative_peak_wset'] for s in samples))
        stats[workload]['wall_reduction_percent'] = 100 * (1 - stats[workload]['current']['wall_median_ms'] /
                                                           stats[workload]['before']['wall_median_ms'])
    return stats


def run_children(run, frozen, *, launch=subprocess.run):
    LOGS.mkdir(parents=True, exist_ok=True)
    reports = []
    for pair in range(5):
        env = {**os.environ, 'MACRO_FINAL_RUN': str(run), 'MACRO_FINAL_PAIR': str(pair),
               'PYTHONPATH': os.pathsep.join(map(str, (ROOT / '.tmp/dev-deps', ROOT / '.deps', ROOT / 'src', ROOT))),
               'PYTHONDONTWRITEBYTECODE': '1'}
        with (LOGS / f'macro-final-comparison-{run.name}-pair-{pair}.log').open('w', encoding='utf-8') as log:
            result = launch([sys.executable, str(ROOT / 'tests/run_headless.py'),
                             'tests.test_macro_final_benchmark.FinalBenchmarkMeasurement'],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=180)
        if result.returncode:
            raise RuntimeError(f'guarded pair {pair}: exit {result.returncode}')
        report = json.loads((run / f'raw-{pair}.json').read_text(encoding='utf-8'))
        assert_equal(digest(frozen), report['input_sha256'], 'worker input identity')
        reports.append(report)
    return reports


def main():
    _, frozen = inputs()
    run = ROOT / '.tmp/macro-final-comparison' / str(time.time_ns())
    run.mkdir(parents=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    (run / 'inputs.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding='utf-8')
    reports = run_children(run, frozen)
    assert_equal(frozen, inputs()[1], 'inputs across run')
    for report in reports[1:]:
        assert_equal(reports[0]['loaded_module_manifest'], report['loaded_module_manifest'], 'loaded modules across run')
    evidence = dict(head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    run=str(run), inputs=frozen, input_sha256=digest(frozen), reports=reports,
                    stats=aggregate(reports))
    (run / 'evidence.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(run=str(run), stats=evidence['stats']), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
