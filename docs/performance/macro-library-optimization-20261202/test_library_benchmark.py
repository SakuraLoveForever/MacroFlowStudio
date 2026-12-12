"""Paired complete-discovery measurement; invoke only via tests/run_headless.py."""
import cProfile
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import pstats
import statistics
import sys
import time
import unittest
from unittest.mock import patch

import psutil

from macroflow.core import storage

OUT = Path(__file__).resolve().parent
ROOT = storage.BASE_DIR


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, OUT / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def describe(items):
    return [(item.kind, str(item.path), item.name, item.category, item.detail) for item in items]


def manifest(settings):
    roots = [ROOT / 'src', storage.SCRIPTS_DIR, storage.WORKFLOWS_DIR, ROOT / 'imports']
    roots.extend(storage.resolve_path(settings[key]) for _, key, _ in storage.SCRIPT_CATEGORY_DIRS
                 if isinstance(settings.get(key), str) and settings[key].strip())
    files = {storage.SETTINGS_PATH}
    for root in roots:
        files.update(path for path in root.rglob('*') if path.suffix.lower() in {'.json', '.py', '.txt'} and path.is_file())
    return [(str(path), hashlib.sha256(path.read_bytes()).hexdigest()) for path in sorted(files) if path.is_file()]


class PairedDiscoveryBenchmark(unittest.TestCase):
    def test_paired_complete_discovery(self):
        variants = {}
        for variant in ('before', 'after'):
            paths = load(f'library_opt_paths_{variant}', f'script_paths.{variant}.py')
            library = load(f'library_opt_{variant}', f'library.{variant}.py')
            variants[variant] = library.discover_library, paths.ScriptCategoryIndex
        settings = storage.load_app_settings()
        inputs = manifest(settings)
        process = psutil.Process()
        samples = []
        reference = None
        for pair in range(5):
            for variant in (('before', 'after') if pair % 2 == 0 else ('after', 'before')):
                discover, category_type = variants[variant]
                with patch.object(storage, 'ScriptCategoryIndex', category_type):
                    memory_before = process.memory_info()
                    cpu = time.process_time_ns()
                    start = time.perf_counter_ns()
                    items = discover(settings, studio_scripts=True)
                    wall = time.perf_counter_ns() - start
                    cpu_used = time.process_time_ns() - cpu
                    memory_after = process.memory_info()
                output = describe(items)
                if reference is None:
                    reference = output
                self.assertEqual(output, reference)
                samples.append(dict(pair=pair, variant=variant, count=len(output),
                                    output_sha256=digest(output), wall_ms=wall/1e6, cpu_ms=cpu_used/1e6,
                                    rss_before=memory_before.rss, rss_after=memory_after.rss,
                                    rss_delta=memory_after.rss-memory_before.rss,
                                    cumulative_peak_wset=memory_after.peak_wset))
        inputs_after = manifest(settings)
        self.assertEqual(inputs_after, inputs)
        summary = {variant: dict(wall_median_ms=statistics.median(s['wall_ms'] for s in samples if s['variant'] == variant),
                                cpu_median_ms=statistics.median(s['cpu_ms'] for s in samples if s['variant'] == variant))
                   for variant in variants}
        result = dict(python=sys.executable, version=sys.version, platform=platform.platform(),
                      inputs=inputs, input_sha256=digest(inputs), samples=samples, summary=summary,
                      source_sha256={path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                     for path in OUT.glob('*.before.py')}, output=reference)
        result['source_sha256'].update({path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                      for path in OUT.glob('*.after.py')})
        (OUT / 'paired-results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(dict(summary=summary, input_sha256=result['input_sha256'], count=len(reference)), indent=2))

    def test_profile(self):
        settings = storage.load_app_settings()
        for variant in ('before', 'after'):
            paths = load(f'library_opt_profile_paths_{variant}', f'script_paths.{variant}.py')
            library = load(f'library_opt_profile_{variant}', f'library.{variant}.py')
            profile = cProfile.Profile()
            with patch.object(storage, 'ScriptCategoryIndex', paths.ScriptCategoryIndex):
                items = profile.runcall(library.discover_library, settings, studio_scripts=True)
            profile.dump_stats(str(OUT / f'profile-{variant}.prof'))
            with (OUT / f'profile-{variant}.txt').open('w', encoding='utf-8') as stream:
                stream.write(f'count={len(items)}\n')
                pstats.Stats(profile, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(45)
