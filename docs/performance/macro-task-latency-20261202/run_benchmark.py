"""Five fresh guarded processes; timing and cProfile run separately."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / '.tmp/macro-task-latency'
WORKLOADS = ('background_complete', 'script_adapter_complete', 'workflow_adapter_complete',
             'background_cancel', 'background_pause_resume', 'background_pause_cancel',
             'background_fail', 'context_stop_idle', 'context_stop_recovery_snapshot')
SOURCES = (
    'src/macroflow/services/playback.py', 'src/macroflow/services/recovery.py',
    'src/macroflow/services/guards.py', 'src/macroflow/services/interval_plugins.py',
    'src/macroflow/services/forever_land.py', 'src/macroflow/services/warehouse.py',
    'src/macroflow/services/rewards.py', 'src/macroflow/services/adventure_sweep.py',
    'src/macroflow/services/collection_vouchers.py', 'src/macroflow/services/workshop.py',
    'src/macroflow/services/rift_dispatch.py', 'src/macroflow/services/workflow.py',
    'src/macroflow/services/session.py', 'src/macroflow/execution/player/core.py',
    'src/macroflow/execution/player/__init__.py', 'src/macroflow/execution/private_execution.py',
    'src/macroflow/execution/background_policy.py', 'src/macroflow/execution/interval_plugin.py',
    'src/macroflow/execution/recovery.py', 'src/macroflow/execution/adventure_plugin.py',
    'src/macroflow/core/run_diagnostics.py', 'src/macroflow/core/models.py',
    'src/macroflow/ui/qt/context.py', 'src/macroflow/ui/qt/workflow_run_state.py',
    'tests/run_headless.py', 'workflows/20261116_001542.json',
    'docs/performance/macro-task-latency-20261202/run_benchmark.py',
    'docs/performance/macro-task-latency-20261202/test_task_latency.py',
    'docs/performance/macro-task-latency-20261202/test_driver_contract.py',
)


def manifest():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def collect(output, launch, fingerprint, count=5):
    output.mkdir(parents=True, exist_ok=True)
    summary = output / 'summary.json'
    summary.unlink(missing_ok=True)
    original = fingerprint()
    reports = []
    for index in range(count):
        raw = output / f'round-{index}.json'
        raw.unlink(missing_ok=True)
        nonce = uuid.uuid4().hex
        code = launch(raw, nonce, index)
        if code:
            return code
        report = json.loads(raw.read_text(encoding='utf-8'))
        if (report['nonce'] != nonce or report['index'] != index
                or report['source_manifest'] != original or fingerprint() != original):
            raise ValueError('stale raw or source/input drift')
        if [row['workload'] for row in report['rows']] != list(WORKLOADS):
            raise ValueError('missing or reordered workloads')
        reports.append(report)
    summary.write_text(json.dumps({'source_manifest': original, 'reports': reports},
                                 ensure_ascii=False, indent=2), encoding='utf-8')
    print(summary)
    return 0


def main():
    mode = 'profile' if '--profile' in sys.argv else 'timing'
    logs = ROOT / '.tmp/test-logs'
    logs.mkdir(parents=True, exist_ok=True)
    def launch(raw, nonce, index):
        env = {**os.environ, 'TASK_LATENCY_RAW': str(raw), 'TASK_LATENCY_NONCE': nonce,
               'TASK_LATENCY_INDEX': str(index), 'TASK_LATENCY_MODE': mode,
               'PYTHONPATH': ';'.join(map(str, (HERE, ROOT / '.tmp/dev-deps', ROOT / '.deps', ROOT / 'src', ROOT)))}
        with (logs / f'macro-task-latency-{mode}-{index}.log').open('w', encoding='utf-8') as log:
            return subprocess.run([sys.executable, str(ROOT / 'tests/run_headless.py'),
                'test_task_latency.Measurement'], cwd=ROOT, env=env,
                stdout=log, stderr=subprocess.STDOUT).returncode
    return collect(OUT / mode, launch, manifest, 1 if mode == 'profile' else 5)


if __name__ == '__main__':
    raise SystemExit(main())
