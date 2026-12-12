"""Five interleaved fresh before/after guarded app imports and read-only batches."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import uuid

ROOT = next(p for p in Path(__file__).resolve().parents if (p/'AGENTS.md').is_file())
SCRIPTS = Path(__file__).resolve().parent
OUT = ROOT/'.tmp/macro-startup-imports'
LOGS = ROOT/'.tmp/test-logs'
SCAN_SOURCES = ('src/macroflow/core/action_migration.py',
                'src/macroflow/core/text_script.py',
                'src/macroflow/script_sidecar.py')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_loaded_sources(modules, frozen):
    for filename in set(modules.values()):
        if filename and (Path(filename).is_relative_to(ROOT/'src')
                         or Path(filename) == OUT/'before/module_library.py'):
            assert filename in frozen, 'unfrozen loaded source: ' + filename
            assert sha(Path(filename)) == frozen[filename], 'loaded source drift: ' + filename


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    summary = OUT/'paired-summary.json'
    summary.unlink(missing_ok=True)
    before = OUT/'before/module_library.py'
    if not before.is_file():
        # The only product baseline file: frozen eager import, not a source-tree copy.
        old = subprocess.check_output(['git', 'show', '198ff533:src/macroflow/services/module_library.py'], cwd=ROOT)
        before.parent.mkdir(parents=True, exist_ok=True)
        before.write_bytes(old)
    measured = json.loads((SCRIPTS/'baseline-evidence.json').read_text(encoding='utf-8'))
    assert sha(before) == measured['sources']['src\\macroflow\\services\\module_library.py']
    paths = {ROOT/name for name in ('app_settings.json', 'module_settings.json', 'template_regions.json') if (ROOT/name).is_file()}
    for folder in (ROOT/'scripts', ROOT/'workflows'):
        paths.update(p for p in folder.rglob('*') if p.is_file() and p.suffix in ('.py', '.txt', '.json', '.meta'))
    settings = json.loads((ROOT/'app_settings.json').read_text(encoding='utf-8'))
    for key, value in settings.items():
        if key.endswith('_scripts_dir') and isinstance(value, str) and value.strip():
            folder = Path(value.strip().strip('"'))
            folder = folder if folder.is_absolute() else ROOT/folder
            paths.update(p for p in folder.rglob('*') if p.is_file() and p.suffix in ('.py', '.txt', '.json', '.meta'))
    inputs = {str(p): sha(p) for p in sorted(paths)}
    sources = {str(ROOT/name): sha(ROOT/name) for name in (*measured['sources'], *SCAN_SOURCES)}
    sources[str(before)] = sha(before)
    env = dict(os.environ, PYTHONPATH=';'.join(map(str, (SCRIPTS, ROOT/'.tmp/dev-deps', ROOT/'.deps', ROOT/'src', ROOT))),
               MACROFLOW_DISABLE_FEISHU='1', PYTHONIOENCODING='utf-8')
    samples = []
    identities = {}
    batch_paths = None
    entries = None
    for pair in range(1, 6):
        for variant in (('before', 'after') if pair % 2 else ('after', 'before')):
            label = f'pair-{pair}-{variant}'
            raw = OUT/f'{label}.json'
            raw.unlink(missing_ok=True)
            token = uuid.uuid4().hex
            command = [sys.executable, 'tests/run_headless.py', 'test_startup_imports.ImportProbe']
            result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=90,
                                    env=dict(env, STARTUP_IMPORT_TARGET='macroflow.ui.qt.app',
                                             STARTUP_IMPORT_VARIANT=variant, STARTUP_IMPORT_BATCH='1',
                                             STARTUP_IMPORT_RAW=str(raw), STARTUP_IMPORT_TOKEN=token))
            (LOGS/f'macro-startup-imports-{label}.log').write_bytes(result.stdout+result.stderr)
            print(label, 'exit', result.returncode, flush=True)
            if result.returncode:
                return result.returncode
            row = json.loads(raw.read_text(encoding='utf-8'))
            assert row['token'] == token and row['target'] == 'macroflow.ui.qt.app'
            verify_loaded_sources(row['final_modules'], sources)
            identity = {k: row[k] for k in ('before_modules', 'after_modules', 'public', 'entry_signatures', 'final_modules')}
            if variant not in identities:
                identities[variant] = identity
            assert identities[variant] == identity, 'inventory/public-entry drift'
            if batch_paths is None:
                batch_paths = row['batches'][0]['paths']
                entries = row['entry_signatures']
            assert all(batch['paths'] == batch_paths for batch in row['batches']), 'batch ordered-output changed'
            assert row['entry_signatures'] == entries, 'public entry signature changed'
            assert ('pypinyin' in row['after_modules']) == (variant == 'before')
            assert all(batch['has_pinyin'] for batch in row['batches'])
            assert row['batches'][0]['had_pinyin'] == (variant == 'before')
            samples.append(dict(pair=pair, variant=variant, **{k: row[k] for k in
                           ('wall_ms', 'cpu_ms', 'rss_before', 'rss_after', 'rss_delta', 'peak_wset', 'cached_import_ms', 'batches')}))
    for path, expected in {**inputs, **sources}.items():
        assert sha(Path(path)) == expected, 'measured input/source drift: ' + path
    def normalize(modules):
        return {n: str(ROOT/'src/macroflow/services/module_library.py') if n == 'macroflow.services.module_library' else p
                for n, p in modules.items()}
    assert identities['before']['public'] == identities['after']['public']
    assert normalize(identities['before']['final_modules']) == normalize(identities['after']['final_modules'])
    removed = set(identities['before']['after_modules']) - set(identities['after']['after_modules'])
    added = set(identities['after']['after_modules']) - set(identities['before']['after_modules'])
    assert not added
    report = dict(samples=samples, identities=identities, sources=sources, inputs=inputs,
                  batch_paths=batch_paths, removed_at_import=sorted(removed), added_at_import=sorted(added))
    summary.write_text(json.dumps(report, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    for variant in ('before', 'after'):
        rows = [r for r in samples if r['variant'] == variant]
        print(variant, 'app median ms', statistics.median(r['wall_ms'] for r in rows),
              'first batch median ms', statistics.median(r['batches'][0]['wall_ms'] for r in rows),
              'second batch median ms', statistics.median(r['batches'][1]['wall_ms'] for r in rows))
    print('ordered batch count', len(batch_paths), 'removed import modules', len(removed))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
