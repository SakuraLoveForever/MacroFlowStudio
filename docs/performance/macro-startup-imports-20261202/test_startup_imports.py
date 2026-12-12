"""Import-only probe. Execute exclusively through tests/run_headless.py."""
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import sys
import time
import unittest

import psutil

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())


def module_state():
    return {name: getattr(module, '__file__', None) for name, module in sorted(sys.modules.copy().items())}


class ImportProbe(unittest.TestCase):
    def test_import_only(self):
        target = os.environ['STARTUP_IMPORT_TARGET']
        self.assertNotIn(target, sys.modules)
        if os.environ.get('STARTUP_IMPORT_VARIANT') == 'before':
            import macroflow.services
            macroflow.services.__path__.insert(0, str(ROOT/'.tmp/macro-startup-imports/before'))
        process = psutil.Process()
        before_modules = module_state()
        before = process.memory_info()
        print('STARTUP_IMPORT_BEGIN ' + target, file=sys.stderr, flush=True)
        cpu = time.process_time_ns()
        start = time.perf_counter_ns()
        module = importlib.import_module(target)
        elapsed = time.perf_counter_ns() - start
        used = time.process_time_ns() - cpu
        print('STARTUP_IMPORT_END ' + target, file=sys.stderr, flush=True)
        after = process.memory_info()
        after_modules = module_state()
        start = time.perf_counter_ns()
        self.assertIs(importlib.import_module(target), module)
        cached_ms = (time.perf_counter_ns() - start) / 1e6
        public = {}
        for name, value in vars(module).items():
            if not name.startswith('_') and (inspect.isclass(value) or inspect.isfunction(value)):
                public[name] = dict(module=getattr(value, '__module__', None),
                                    qualname=getattr(value, '__qualname__', None))
        if target.endswith('.app'):
            self.assertTrue(callable(module.run))
            self.assertTrue(inspect.isclass(module.MainWindow))
            self.assertEqual(str(inspect.signature(module.run)), '(argv: \'list[str] | None\' = None, *, startup=None) -> \'int\'')
        elif target.endswith('.runner'):
            self.assertTrue(callable(module.run))
            self.assertTrue(inspect.isclass(module.RunnerWindow))
        sources = {}
        for name, filename in after_modules.items():
            if filename and (path := Path(filename)).is_file() and (
                    path.is_relative_to(ROOT / 'src') or name == 'macroflow.services.module_library'):
                sources[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
        sources['tests/run_headless.py'] = hashlib.sha256((ROOT/'tests/run_headless.py').read_bytes()).hexdigest()
        payload = dict(token=os.environ['STARTUP_IMPORT_TOKEN'], target=target,
                       wall_ms=elapsed/1e6, cpu_ms=used/1e6,
                       rss_before=before.rss, rss_after=after.rss,
                       rss_delta=after.rss-before.rss, peak_wset=after.peak_wset,
                       cached_import_ms=cached_ms, before_modules=before_modules,
                       after_modules=after_modules, public=public, sources=sources)
        if os.environ.get('STARTUP_IMPORT_BATCH') == '1':
            from macroflow.core import storage
            from macroflow.services import module_library
            signatures = {'run': str(inspect.signature(module.run)),
                          'MainWindow': str(inspect.signature(module.MainWindow))}
            settings = storage.load_app_settings()
            batches = []
            for label in ('first', 'cached'):
                had_pinyin = 'pypinyin' in sys.modules
                memory = process.memory_info()
                cpu = time.process_time_ns()
                start = time.perf_counter_ns()
                paths = module_library.configured_script_files(settings)
                wall = time.perf_counter_ns() - start
                used = time.process_time_ns() - cpu
                memory_after = process.memory_info()
                batches.append(dict(label=label, wall_ms=wall/1e6, cpu_ms=used/1e6,
                                    rss_delta=memory_after.rss-memory.rss,
                                    had_pinyin=had_pinyin, has_pinyin='pypinyin' in sys.modules,
                                    paths=[str(path) for path in paths]))
            self.assertEqual(batches[0]['paths'], batches[1]['paths'])
            payload.update(batches=batches, entry_signatures=signatures,
                           final_modules=module_state())
        Path(os.environ['STARTUP_IMPORT_RAW']).write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
