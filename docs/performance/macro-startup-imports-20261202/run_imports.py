"""Fresh guarded import samples; profile is separate from uninstrumented timing."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import uuid

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
SCRIPTS = Path(__file__).resolve().parent
OUT = ROOT/'.tmp/macro-startup-imports'
LOGS = ROOT/'.tmp/test-logs'


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else 'timing'
    targets = sys.argv[2:] or ['macroflow.ui.qt.app', 'macroflow.ui.qt.runner']
    if mode not in ('timing', 'profile'):
        raise ValueError(mode)
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    summary_path = OUT/f'{mode}-{"-".join(targets)}-summary.json'
    summary_path.unlink(missing_ok=True)
    env = dict(os.environ, PYTHONPATH=';'.join(map(str, (SCRIPTS, ROOT/'.tmp/dev-deps', ROOT/'.deps', ROOT/'src', ROOT))),
               MACROFLOW_DISABLE_FEISHU='1', PYTHONIOENCODING='utf-8')
    samples = []
    manifests = {}
    for target in targets:
        for round_ in range(1, 2 if mode == 'profile' else 6):
            label = f'{mode}-{target}-{round_}'
            raw = OUT/f'{label}.json'
            raw.unlink(missing_ok=True)
            token = uuid.uuid4().hex
            command = [sys.executable] + (['-X', 'importtime'] if mode == 'profile' else [])
            command += ['tests/run_headless.py', 'test_startup_imports.ImportProbe']
            start = time.perf_counter()
            result = subprocess.run(command, cwd=ROOT, env=dict(env, STARTUP_IMPORT_TARGET=target,
                                    STARTUP_IMPORT_RAW=str(raw), STARTUP_IMPORT_TOKEN=token),
                                    capture_output=True, timeout=90)
            process_seconds = time.perf_counter()-start
            log = LOGS/f'macro-startup-imports-{label}.log'
            log.write_bytes(result.stdout + result.stderr)
            print(label, 'exit', result.returncode, f'{process_seconds:.3f}s', flush=True)
            if result.returncode:
                return result.returncode
            row = json.loads(raw.read_text(encoding='utf-8'))
            if row['token'] != token or row['target'] != target:
                raise AssertionError('raw token/target mismatch')
            for filename, digest in row['sources'].items():
                if hashlib.sha256((ROOT/filename).read_bytes()).hexdigest() != digest:
                    raise AssertionError('source changed: ' + filename)
                if filename in manifests and manifests[filename] != digest:
                    raise AssertionError('source drift between samples: ' + filename)
                manifests[filename] = digest
            identity = {key: row[key] for key in ('before_modules', 'after_modules', 'public')}
            identity_path = OUT/f'{target}-identity.json'
            if round_ == 1:
                identity_path.write_text(json.dumps(identity, ensure_ascii=False), encoding='utf-8')
            elif json.loads(identity_path.read_text(encoding='utf-8')) != identity:
                raise AssertionError('module/public-entry inventory drift')
            row = {key: value for key, value in row.items() if key not in ('before_modules', 'after_modules', 'public', 'sources')}
            row.update(round=round_, process_seconds=process_seconds, command=command, log=str(log.relative_to(ROOT)))
            samples.append(row)
    for filename, digest in manifests.items():
        if hashlib.sha256((ROOT/filename).read_bytes()).hexdigest() != digest:
            raise AssertionError('source changed at finish: ' + filename)
    summary = {}
    for target in targets:
        group = [row for row in samples if row['target'] == target]
        summary[target] = {key: dict(median=statistics.median(row[key] for row in group),
                                    min=min(row[key] for row in group), max=max(row[key] for row in group))
                           for key in ('wall_ms', 'cpu_ms', 'rss_delta', 'peak_wset', 'cached_import_ms')}
    report = dict(mode=mode, python=sys.version, executable=sys.executable,
                  head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip(),
                  sources=manifests, samples=samples, summary=summary)
    summary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
