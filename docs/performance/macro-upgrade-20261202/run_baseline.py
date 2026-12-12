"""Five fresh guarded test processes; only owned .tmp files are written."""
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / 'AGENTS.md').is_file())
SCRIPTS = Path(__file__).resolve().parent
OUT = ROOT / '.tmp' / 'macro-upgrade-20261202' / 'pure-timing'
OUT.mkdir(parents=True, exist_ok=True)
LOGS = ROOT / '.tmp' / 'test-logs'
LOGS.mkdir(parents=True, exist_ok=True)
(OUT / 'summary.json').unlink(missing_ok=True)
os.chdir(ROOT)
env = dict(os.environ, PYTHONPATH=';'.join(str(path) for path in
           (SCRIPTS, ROOT/'.tmp/dev-deps', ROOT/'.deps', ROOT/'src', ROOT)),
           MACROFLOW_DISABLE_FEISHU='1', PYTHONIOENCODING='utf-8')
paths = sorted(path for root in (ROOT/'src', ROOT/'scripts', ROOT/'workflows')
               for path in root.rglob('*') if path.is_file() and path.suffix in ('.py', '.json', '.txt'))
paths += [ROOT/name for name in ('app_settings.json', 'template_regions.json', 'requirements-qt.txt')]
manifest = {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
(OUT/'source-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
processes = []
for round_ in range(1, 6):
    raw = OUT / f'raw-round-{round_}.json'
    raw.unlink(missing_ok=True)
    start = time.perf_counter()
    command = [sys.executable, 'tests/run_headless.py', 'test_macro_baseline.Baseline']
    result = subprocess.run(command, env=dict(env, BASELINE_ROUND=str(round_)), capture_output=True, timeout=180)
    elapsed = time.perf_counter()-start
    (LOGS/f'macro-upgrade-baseline-pure-{round_}.log').write_bytes(result.stdout+result.stderr)
    processes.append(dict(round=round_, command=command, exit=result.returncode, wall_seconds=elapsed))
    print(round_, result.returncode, round(elapsed, 3), flush=True)
    if result.returncode:
        print(result.stderr.decode('utf-8', errors='replace')[-3000:])
        raise SystemExit(result.returncode)
groups = {}
for proc in processes:
    file = OUT/f'raw-round-{proc["round"]}.json'
    for row in json.loads(file.read_text(encoding='utf-8'))['results']:
        groups.setdefault(row['name'], []).append(row)
summary = {}
for name, rows in groups.items():
    summary[name] = dict(samples=len(rows), wall_median_ms=statistics.median(row['wall_ms'] for row in rows),
                         wall_min_ms=min(row['wall_ms'] for row in rows), wall_max_ms=max(row['wall_ms'] for row in rows),
                         cpu_median_ms=statistics.median(row['cpu_ms'] for row in rows),
                         rss_delta_median=statistics.median(row['rss_delta'] for row in rows),
                         peak_wset_max=max(row['peak_wset'] for row in rows), results=[row['result'] for row in rows])
changed = [path for path, sha in manifest.items() if hashlib.sha256((ROOT/path).read_bytes()).hexdigest() != sha]
report = dict(python=sys.version, platform=platform.platform(), executable=sys.executable,
              source_sha256=fingerprint, source_count=len(manifest), changed_during_measurement=changed,
              head=subprocess.check_output(['git', 'rev-parse', 'HEAD']).decode().strip(),
              processes=processes, summary=summary)
(OUT/'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({name: {k: v for k, v in values.items() if k != 'results'} for name, values in summary.items()}, indent=2))
if changed:
    print('Source changed during measurement: ' + ', '.join(changed), file=sys.stderr)
    raise SystemExit(1)
