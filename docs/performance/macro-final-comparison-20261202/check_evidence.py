"""Verify retained final evidence and all raw artifacts without resampling."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'AGENTS.md').is_file())
sys.path.insert(0, str(ROOT))
from tools import benchmark_macro_final as benchmark


def main():
    here = Path(__file__).resolve().parent
    evidence = json.loads((here / 'final-evidence.json').read_text(encoding='utf-8'))
    complete = json.loads((here / 'final-complete-output.json').read_text(encoding='utf-8'))
    artifacts = json.loads((here / 'final-artifacts.json').read_text(encoding='utf-8'))
    benchmark.assert_equal(evidence['inputs'], benchmark.inputs()[1], 'current source/input identity')
    benchmark.assert_equal(evidence['input_sha256'], benchmark.digest(evidence['inputs']), 'input aggregate')
    benchmark.assert_equal(evidence['stats'], benchmark.aggregate(evidence['reports']), 'all statistics')
    run = Path(evidence['run'])
    for entry in artifacts:
        path = run / entry['path']
        benchmark.assert_equal(entry['bytes'], path.stat().st_size, 'raw bytes')
        benchmark.assert_equal(entry['sha256'], hashlib.sha256(path.read_bytes()).hexdigest(), 'raw hash')
    for report in evidence['reports']:
        benchmark.assert_equal(evidence['reports'][0]['loaded_module_manifest'],
                               report['loaded_module_manifest'], 'loaded modules across pairs')
        benchmark.assert_equal(report['input_sha256'], evidence['input_sha256'], 'worker input')
        library = json.loads((run / report['library_output']).read_text(encoding='utf-8'))
        benchmark.assert_equal(complete['library'], library, 'complete ordered library fields')
        benchmark.assert_equal(report['library_output_sha256'], benchmark.digest(library), 'library hash')
        for row in report['rows']:
            if row['workload'] == 'library':
                benchmark.assert_equal(row['count'], len(library), 'library count')
                benchmark.assert_equal(row['output_sha256'], benchmark.digest(library), 'library sample')
                continue
            directory = run / f"pair-{report['pair']}" / row['workload'] / row['variant']
            canonical = complete['writer'][row['workload']]
            returned = (directory / 'returns.json').read_bytes()
            benchmark.assert_equal(canonical['returns'].encode(), returned, 'full returned bytes')
            benchmark.assert_equal(row['returns_sha256'], hashlib.sha256(returned).hexdigest(), 'return hash')
            benchmark.assert_equal(row['count'], len(json.loads(returned)), 'return count')
            files = {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob('*.log')}
            benchmark.assert_equal(sorted(s.encode() for s in canonical['files'].values()),
                                   sorted(files.values()), 'canonical full file bytes')
            benchmark.assert_equal(row['files'], {name: dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                                                  for name, data in files.items()}, 'all file identities')
            streams = {('trace' if 'MacroFlow_trace_' in name else 'global' if 'MacroFlow_global_' in name else 'event'):
                       hashlib.sha256(data).hexdigest() for name, data in files.items()}
            benchmark.assert_equal(row['stream_sha256'], streams, 'stream identities')
            benchmark.assert_equal(row['output_sha256'], benchmark.digest([hashlib.sha256(returned).hexdigest(), streams]),
                                   'complete writer sample')
    for path, expected in evidence['reports'][0]['loaded_module_manifest'].items():
        benchmark.assert_equal(expected, hashlib.sha256(Path(path).read_bytes()).hexdigest(), 'loaded source')
    print(f"PASS: {len(evidence['inputs'])} inputs, {len(artifacts)} raw artifacts, 50 samples, "
          f"{len(evidence['reports'][0]['loaded_module_manifest'])} loaded files")


if __name__ == '__main__':
    main()
