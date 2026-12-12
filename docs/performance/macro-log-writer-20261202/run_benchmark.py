"""Five fresh guarded, alternating old/new pairs. No UI or application startup."""
from __future__ import annotations
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[2]
OUT = BASE / '.tmp/macro-log-writer/paired'
LOGS = BASE / '.tmp/test-logs'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    summary = OUT / 'summary.json'
    summary.unlink(missing_ok=True)
    reports = []
    for pair in range(5):
        raw = OUT / f'pair-{pair}.json'
        raw.unlink(missing_ok=True)
        env = {**os.environ, 'LOG_WRITER_PAIR': str(pair),
               'PYTHONPATH': ';'.join(map(str, (HERE, BASE / '.tmp/dev-deps', BASE / '.deps', BASE / 'src', BASE)))}
        with (LOGS / f'macro-log-writer-pair-{pair}.log').open('w', encoding='utf-8') as log:
            result = subprocess.run([sys.executable, str(BASE / 'tests/run_headless.py'),
                                     'test_writer_benchmark.PairedWriterBenchmark'], cwd=BASE, env=env,
                                    stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            return result.returncode
        reports.append(json.loads(raw.read_text(encoding='utf-8')))
    if any(r['source_manifest'] != reports[0]['source_manifest'] for r in reports):
        raise RuntimeError('source/input drift across pairs')
    stats = {}
    for workload in ('construct', 'event', 'trace', 'global', 'duplicate', 'flush', 'mixed'):
        old = [next(row for row in r['rows'] if row['workload'] == workload and row['variant'] == 'old') for r in reports]
        new = [next(row for row in r['rows'] if row['workload'] == workload and row['variant'] == 'new') for r in reports]
        stats[workload] = dict(old_wall_median_ms=statistics.median(r['wall_ns'] for r in old)/1e6,
                               new_wall_median_ms=statistics.median(r['wall_ns'] for r in new)/1e6,
                               paired_speedup_percent=[100*(a['wall_ns']-b['wall_ns'])/a['wall_ns'] for a,b in zip(old,new)],
                               old_cpu_median_ms=statistics.median(r['cpu_ns'] for r in old)/1e6,
                               new_cpu_median_ms=statistics.median(r['cpu_ns'] for r in new)/1e6)
    summary.write_text(json.dumps(dict(stats=stats, reports=reports), ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
