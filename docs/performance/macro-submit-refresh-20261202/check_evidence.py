"""Read-only complete paired evidence check; never performs a measurement."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools import benchmark_submit_refresh as driver
from tools import benchmark_submit_paths as base


def summarize(output):
    """Keep every semantic field and file/backup byte identity, not source copies."""
    files = {}
    for name, value in output['disk']['files'].items():
        if name == 'app_settings.json':
            files[name] = value
        else:
            data = bytes.fromhex(value)
            files[name] = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    backups = {}
    for name, values in output['disk']['backups'].items():
        backups[name] = [dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                         for value in values for data in [bytes.fromhex(value)]]
    return {**output, 'disk': dict(files=files, backups=backups)}


def main():
    here = Path(__file__).resolve().parent
    evidence = json.loads((here / 'final-evidence.json').read_text(encoding='utf-8'))
    canonical = json.loads((here / 'final-output-summary.json').read_text(encoding='utf-8'))
    base.equal(sorted(driver.WORKLOADS), sorted(canonical), 'complete canonical workload set')
    base.equal(evidence['stats'], driver.aggregate(evidence['reports']), 'recomputed statistics')
    base.equal(evidence['inputs'], driver.inputs()[1], 'current frozen input files')
    before = subprocess.check_output(['git', 'show', '8f3b201b:src/macroflow/ui/qt/context.py'], cwd=ROOT)
    base.equal(before, driver.BEFORE.read_bytes(), 'exact before context snapshot')
    base.equal(5, len({row['pid'] for row in evidence['reports']}), 'fresh process identities')
    run = Path(evidence['run']).resolve()
    run.relative_to(ROOT / '.tmp/macro-submit-refresh')
    seen_outputs = set()
    seen_written = set()
    settings_files = []
    for report in evidence['reports']:
        raw = run / f'raw-{report["round"]}.json'
        base.equal(report, json.loads(raw.read_text(encoding='utf-8')), 'raw report equality')
        for name in driver.WORKLOADS:
            variants = [sample for sample in report['samples'] if sample['workload'] == name]
            expected_order = ['before', 'current'] if report['round'] % 2 == 0 else ['current', 'before']
            base.equal(expected_order, [sample['variant'] for sample in variants], 'alternating order')
            outputs = []
            for sample in variants:
                output_path = Path(sample['output']).resolve()
                root = run / f'round-{report["round"]}' / name / sample['variant']
                base.equal(output_path, root.parent / (root.name + '-output.json'), 'owned output path')
                output = json.loads(output_path.read_text(encoding='utf-8'))
                base.equal(canonical[name], summarize(output), 'committed complete output field/byte summary')
                base.equal(sample['output_sha256'], base.digest(output), 'complete output digest')
                base.equal(output['disk'], driver.disk_output(root), 'all current document and backup bytes')
                for filename, digest in sample['written'].items():
                    path = Path(filename).resolve()
                    path.relative_to(root)
                    base.equal(digest, hashlib.sha256(path.read_bytes()).hexdigest(), 'written file hash')
                    seen_written.add(str(path))
                    if path.name == 'app_settings.json':
                        settings_files.append(dict(round=report['round'], workload=name, variant=sample['variant'],
                                                   path=filename, sha256=digest, bytes=path.stat().st_size))
                for stage in ('discover', 'catalog'):
                    expected_calls = (0 if name in ('workflow_existing', 'workflow_path_refresh') else
                                      0 if stage == 'discover' and name == 'native_same_path' else 1)
                    if name == 'workflow_path_refresh' and sample['variant'] == 'before' and stage == 'catalog':
                        expected_calls = 1
                    base.equal(expected_calls, sample['stages'].get(stage, {}).get('calls', 0),
                               f'{name}/{sample["variant"]}/{stage} calls')
                base.equal(name not in ('workflow_existing', 'workflow_path_refresh') and sample['variant'] == 'current',
                           sample['pending_at_return'], 'real pending state at return')
                outputs.append(output)
                seen_outputs.add(output_path)
            base.equal(outputs[0], outputs[1], 'paired complete fields and bytes')
    artifacts = json.loads((here / 'final-artifacts.json').read_text(encoding='utf-8'))
    actual_artifacts = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in sorted(seen_outputs | {run / f'raw-{i}.json' for i in range(5)} | {run / 'inputs.json'})}
    base.equal(artifacts, actual_artifacts, 'complete raw artifact set')
    base.equal(json.loads((here / 'settings-file-identities.json').read_text(encoding='utf-8')),
               settings_files, 'all original settings file identities and lengths')
    base.equal(artifacts[str(run / 'inputs.json')], hashlib.sha256((run / 'inputs.json').read_bytes()).hexdigest(), 'input manifest bytes')
    for filename, digest in evidence['reports'][0]['loaded'].items():
        base.equal(digest, hashlib.sha256(Path(filename).read_bytes()).hexdigest(), 'loaded module identity')
    remap = json.loads((here / 'remap-evidence.json').read_text(encoding='utf-8'))
    remap_summary = json.loads((here / 'remap-output-summary.json').read_text(encoding='utf-8'))
    remap_outputs = []
    for filename, digest in remap['inputs'].items():
        base.equal(digest, hashlib.sha256(Path(filename).read_bytes()).hexdigest(), 'remap input identity')
    original_remap = next(Path(name) for name in remap['inputs'] if name.endswith('remap_sequence.py'))
    base.equal(original_remap.read_bytes(), (here / 'remap_sequence.py').read_bytes(), 'exact measured sequence source')
    base.equal(['before', 'current'], [sample['variant'] for sample in remap['samples']], 'single sequence variants')
    for sample in remap['samples']:
        remap_output = json.loads(Path(sample['output']).read_text(encoding='utf-8'))
        remap_outputs.append(remap_output)
        base.equal(remap_summary, summarize(remap_output), 'complete remap field/byte summary')
        base.equal(sample['output_sha256'], base.digest(remap_output), 'remap output digest')
        for filename, digest in sample['written'].items():
            Path(filename).resolve().relative_to(ROOT / '.tmp/macro-submit-refresh')
            base.equal(digest, hashlib.sha256(Path(filename).read_bytes()).hexdigest(), 'remap written file hash')
    base.equal(remap_outputs[0], remap_outputs[1], 'direct complete remap raw fields and bytes')
    print(f'CHECK OK: {len(evidence["inputs"])} inputs; {len(evidence["reports"][0]["loaded"])} loaded; '
          f'{len(artifacts)} raw artifacts; 60 samples; {len(seen_written)} sandbox files')


if __name__ == '__main__':
    main()
