"""Five guarded child processes, fail closed on errors or changing input files."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
HERE = Path(__file__).resolve().parent
OUT = ROOT / '.tmp' / 'macro-page-paths'
LOGS = ROOT / '.tmp' / 'test-logs'


def snapshot():
    files = set()
    for folder in ('src', 'scripts', 'workflows', 'plugins'):
        files.update(p for p in (ROOT / folder).rglob('*')
                     if p.is_file() and '__pycache__' not in p.parts
                     and p.suffix.lower() in ('.py', '.json', '.lua', '.txt', '.toml'))
    files.update((ROOT / name) for name in ('app_settings.json', 'module_settings.json',
                                           'template_regions.json',
                                           'tests/run_headless.py') if (ROOT / name).is_file())
    files.update(HERE.glob('*.py'))
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    summary = OUT / 'evidence.json'
    summary.unlink(missing_ok=True)
    frozen = snapshot()
    rounds = []
    profile_data = None
    fixture = None
    for number in (1, 2, 3, 4, 5, 'profile'):
        raw = OUT / f'raw-{number}.json'
        raw.unlink(missing_ok=True)
        env = {**os.environ, 'PAGE_PATH_ROUND': str(number),
               'PAGE_PATH_PROFILE': '1' if number == 'profile' else '0',
               'PYTHONDONTWRITEBYTECODE': '1',
               'PYTHONPATH': ';'.join(map(str, (HERE, ROOT / '.tmp/dev-deps', ROOT / '.deps', ROOT / 'src', ROOT)))}
        command = [sys.executable, str(ROOT / 'tests/run_headless.py'),
                   'test_page_paths.PagePaths']
        with (LOGS / f'macro-page-paths-round-{number}.log').open('w', encoding='utf-8') as log:
            result = subprocess.run(command, cwd=ROOT, env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=120)
        if result.returncode:
            return result.returncode
        data = json.loads(raw.read_text(encoding='utf-8'))
        if snapshot() != frozen:
            raise RuntimeError('Input changed during measurement; reject this sample batch')
        if fixture is None:
            fixture = data['fixture']
        elif data['fixture'] != fixture:
            raise RuntimeError('Fixture changed during measurement; reject this sample batch')
        if number == 'profile':
            profile_data = data
        else:
            rounds.append(data)
        print(f'round {number}: {len(data["results"])} measured slices; guarded tests exit 0', flush=True)
    aggregate = {}
    for name in [r['name'] for r in rounds[0]['results']]:
        samples = [next(r for r in data['results'] if r['name'] == name) for data in rounds]
        if len({sample['sha256'] for sample in samples}) != 1:
            raise RuntimeError(f'Non-identical semantic outputs for {name}')
        aggregate[name] = dict(samples=len(samples),
            wall_ms_median=statistics.median(s['wall_ms'] for s in samples),
            wall_ms_min=min(s['wall_ms'] for s in samples),
            wall_ms_max=max(s['wall_ms'] for s in samples),
            cpu_ms_median=statistics.median(s['cpu_ms'] for s in samples),
            rss_delta_median=statistics.median(s['rss_delta'] for s in samples),
            sha256=samples[0]['sha256'])
    evidence = dict(head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    python=sys.version, executable=sys.executable,
                    inputs=frozen, rounds=rounds, profile=profile_data, aggregate=aggregate)
    summary.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(aggregate, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
