"""Read-only integrity/semantic checks; never reruns measured workloads."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools import benchmark_submit_paths as driver

HERE = Path(__file__).resolve().parent


def main():
    evidence = json.loads((HERE / 'final-evidence.json').read_text(encoding='utf-8'))
    artifacts = json.loads((HERE / 'final-artifacts.json').read_text(encoding='utf-8'))
    outputs = json.loads((HERE / 'final-complete-output.json').read_text(encoding='utf-8'))
    profile = json.loads((HERE / 'final-profile-evidence.json').read_text(encoding='utf-8'))
    for filename, identity in artifacts.items():
        data = Path(filename).read_bytes()
        driver.equal(identity, dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest()), filename)
    driver.equal(evidence['inputs'], driver.hash_files(map(Path,evidence['inputs'])), 'current frozen inputs')
    driver.equal(evidence['stats'], driver.aggregate(evidence['reports']), 'recomputed aggregate')
    driver.equal(sorted(driver.WORKLOADS), sorted(outputs), 'complete output workloads')
    driver.equal(sorted(driver.WORKLOADS), sorted(s['workload'] for s in profile['samples']), 'profile workloads')
    for report in [*evidence['reports'], profile]:
        raw = Path(evidence['run']) / f"raw-{report['round']}.json"
        driver.equal(report, json.loads(raw.read_text(encoding='utf-8')), 'embedded report equals raw')
    driver.equal(evidence['reports'][0]['loaded_module_manifest'], profile['loaded_module_manifest'], 'profile loaded files')
    driver.equal(driver.digest(evidence['inputs']), profile['input_sha256'], 'profile input identity')
    for name in driver.WORKLOADS:
        semantic_hash = driver.digest(outputs[name])
        for report in [*evidence['reports'],profile]:
            sample = next(s for s in report['samples'] if s['workload']==name)
            driver.equal(semantic_hash, sample['output_sha256'], 'all complete outputs '+name)
            root = Path(evidence['run']) / f"round-{report['round']}" / name
            stored = json.loads((root/'complete-output.json').read_text(encoding='utf-8'))
            driver.equal(outputs[name], stored, 'raw complete output '+name)
            for filename, expected in sample['written'].items():
                path = Path(filename)
                path.relative_to(root)
                driver.equal(expected, hashlib.sha256(path.read_bytes()).hexdigest(), 'sandbox artifact')
    loaded = evidence['reports'][0]['loaded_module_manifest']
    driver.equal(loaded, driver.hash_files(map(Path,loaded)), 'loaded files now')
    print(f"CHECK OK: {len(evidence['inputs'])} inputs; {len(loaded)} loaded files; "
          f"{len(artifacts)} raw artifacts; 30 timing samples + 6 separate profiled samples")


if __name__ == '__main__':
    main()
