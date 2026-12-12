"""Same-session real dedup/flush cycles, supplemental to independent-file flush."""
import json
import os
from pathlib import Path
import time
import unittest
from datetime import datetime
import psutil
from test_writer_benchmark import BASE, HERE, FIXTURE, SOURCE, sha, manifest, load

OUT = BASE / '.tmp/macro-log-writer/flush-cycles'

class FlushCycleBenchmark(unittest.TestCase):
    def test_pair(self):
        frozen = manifest()
        data = json.loads(FIXTURE.read_text(encoding='utf-8'))
        pair = int(os.environ['LOG_WRITER_PAIR'])
        fixed = datetime.fromisoformat(data['now'])
        order = ('old', 'new') if pair % 2 == 0 else ('new', 'old')
        rows = []
        outputs = []
        root = OUT / str(pair) / str(time.time_ns())
        root.mkdir(parents=True)
        process = psutil.Process()
        for variant in order:
            Store = load(HERE / 'before_log_store.py' if variant == 'old' else SOURCE, variant + '_cycle', fixed)
            store = Store(root / variant, now=fixed, clock=lambda: data['clock'])
            # Warm existing file outside timing; both variants start from identical state.
            store.event('warmup')
            results = []
            rss = process.memory_info().rss
            cpu = time.process_time_ns()
            wall = time.perf_counter_ns()
            for _ in range(data['count']):
                results.append(store.event(data['repeat']))
                results.append(store.event(data['repeat']))
                results.append(store.flush())
            wall = time.perf_counter_ns() - wall
            cpu = time.process_time_ns() - cpu
            memory = process.memory_info()
            contents = store.event_path.read_bytes()
            returned = json.dumps(results, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            (root / variant / 'returns.json').write_bytes(returned)
            outputs.append((contents, returned))
            rows.append(dict(variant=variant, pair=pair, wall_ns=wall, cpu_ns=cpu,
                             rss_before=rss, rss_after=memory.rss, cumulative_peak_wset=memory.peak_wset,
                             file=dict(path=store.event_path.relative_to(BASE).as_posix(), bytes=len(contents), sha256=sha(store.event_path)),
                             returns=dict(count=len(results), sha256=__import__('hashlib').sha256(returned).hexdigest())))
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(frozen, manifest())
        (OUT / f'pair-{pair}.json').write_text(json.dumps(dict(pair=pair, rows=rows, source_manifest=frozen,
            fixture_sha256=sha(FIXTURE), byte_equality=True), ensure_ascii=False, indent=2), encoding='utf-8')
