"""Five interleaved real-library pairs; run only through tests/run_headless.py.

Copy this module into a .tmp directory before running: results are written next
to the module, leaving committed measurement attachments untouched.
"""
import hashlib
import json
from pathlib import Path
import platform
from queue import Queue
import statistics
import sys
import time
import unittest

import psutil

from macroflow.core import storage
from macroflow.services.library import discover_library
from macroflow.services.library_refresh import LibraryRefresh

OUT = Path(__file__).resolve().parent


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def describe(items):
    return [(item.kind, str(item.path), item.name, item.category, item.detail) for item in items]


def manifest(settings):
    roots = [storage.BASE_DIR / 'src', storage.SCRIPTS_DIR, storage.WORKFLOWS_DIR, storage.BASE_DIR / 'imports']
    roots.extend(storage.resolve_path(settings[key]) for _, key, _ in storage.SCRIPT_CATEGORY_DIRS
                 if isinstance(settings.get(key), str) and settings[key].strip())
    files = {storage.SETTINGS_PATH}
    for root in roots:
        files.update(path for path in root.rglob('*')
                     if path.suffix.lower() in {'.json', '.py', '.txt'} and path.is_file())
    return [(str(path), hashlib.sha256(path.read_bytes()).hexdigest()) for path in sorted(files) if path.is_file()]


class LibraryRefreshBenchmark(unittest.TestCase):
    def test_five_interleaved_pairs(self):
        settings = storage.load_app_settings()
        inputs = manifest(settings)
        process, samples, reference = psutil.Process(), [], None
        for pair in range(5):
            for variant in (('sync', 'async') if pair % 2 == 0 else ('async', 'sync')):
                # Construct service before timing, as AppContext does at startup.
                finished = Queue()
                refresh = LibraryRefresh(lambda *args: finished.put(args))
                before = process.memory_info()
                cpu, start = time.process_time_ns(), time.perf_counter_ns()
                if variant == 'sync':
                    items = discover_library(settings, studio_scripts=True)
                    returned = time.perf_counter_ns()
                else:
                    self.assertTrue(refresh.start(settings))
                    returned = time.perf_counter_ns()
                    callback = finished.get(timeout=30)
                    result = refresh.finish(*callback)
                    self.assertFalse(result.error or result.cancelled or result.discarded)
                    items = result.items
                ended, cpu_end = time.perf_counter_ns(), time.process_time_ns()
                after = process.memory_info()
                output = describe(items)
                if reference is None:
                    reference = output
                self.assertEqual(output, reference)
                samples.append(dict(pair=pair, variant=variant, count=len(items), output_sha256=digest(output),
                    request_return_ms=(returned-start)/1e6, completion_wall_ms=(ended-start)/1e6,
                    completion_cpu_ms=(cpu_end-cpu)/1e6, rss_before=before.rss, rss_after=after.rss,
                    rss_delta=after.rss-before.rss, cumulative_peak_wset=after.peak_wset))
        self.assertEqual(manifest(settings), inputs)
        summary = {variant: {key: statistics.median(sample[key] for sample in samples if sample['variant'] == variant)
                            for key in ('request_return_ms', 'completion_wall_ms', 'completion_cpu_ms', 'rss_delta')}
                   for variant in ('sync', 'async')}
        source_files = ('src/macroflow/services/library.py', 'src/macroflow/services/library_refresh.py',
                        'src/macroflow/ui/qt/context.py', 'src/macroflow/ui/qt/app.py',
                        'src/macroflow/ui/qt/task_workbench.py')
        result = dict(python=sys.executable, version=sys.version, platform=platform.platform(),
                      input_sha256=digest(inputs), inputs=inputs, samples=samples, summary=summary,
                      output_sha256=digest(reference), output=reference,
                      source_sha256={path: hashlib.sha256((storage.BASE_DIR / path).read_bytes()).hexdigest()
                                     for path in source_files})
        (OUT / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(dict(summary=summary, input_sha256=result['input_sha256'], count=len(reference),
                              output_sha256=result['output_sha256']), indent=2))
