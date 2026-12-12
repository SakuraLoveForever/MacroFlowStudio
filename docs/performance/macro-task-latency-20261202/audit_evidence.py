"""Derive stage summaries from frozen raw, without rerunning a measurement."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from run_benchmark import WORKLOADS, manifest

STOP_WORKLOADS = ('background_cancel', 'background_pause_cancel',
                  'context_stop_idle', 'context_stop_recovery_snapshot')


def stamp(row, name):
    values = [event['at_ns'] for event in row['events'] if event['name'] == name]
    if len(values) != 1:
        raise ValueError(f'expected one boundary: {name}')
    return values[0]


def stats(values):
    return dict(samples=values, median=median(values), minimum=min(values), maximum=max(values))


def summarize_stop(rows):
    request_return, request_settle, return_settle, cleared_before_return = [], [], [], []
    for row in rows:
        if any(key not in row['metrics'] for key in ('stop_return_ns', 'stop_settled_ns')):
            raise ValueError('missing required stop metric')
        requested, returned, settled, cleared = (stamp(row, name) for name in
            ('stop_request', 'stop_return', 'worker_settled', 'guard_cleared'))
        if not requested <= returned <= settled:
            raise ValueError('invalid stop stage chronology')
        if (row['metrics']['stop_return_ns'] != returned - requested
                or row['metrics']['stop_settled_ns'] != settled - requested):
            raise ValueError('recorded metric disagrees with raw boundaries')
        request_return.append(returned - requested)
        request_settle.append(settled - requested)
        # Subtract per sample, not median(settled-request)-median(return-request).
        return_settle.append(settled - returned)
        cleared_before_return.append(cleared < returned)
    return dict(stop_request_to_return_ns=stats(request_return),
                stop_request_to_external_settle_ns=stats(request_settle),
                stop_return_to_external_settle_ns=stats(return_settle),
                guard_cleared_before_stop_return=cleared_before_return)


def summarize(data):
    reports = data['reports']
    if len(reports) != 5:
        raise ValueError('expected five frozen timing rounds')
    for index, report in enumerate(reports):
        if (report['index'] != index or report['mode'] != 'timing'
                or report['source_manifest'] != data['source_manifest']
                or [row['workload'] for row in report['rows']] != list(WORKLOADS)):
            raise ValueError('round identity or source/input drift')
        for row in report['rows']:
            sequence = [{key: value for key, value in event.items() if key != 'at_ns'}
                        for event in row['events']]
            digest = hashlib.sha256(json.dumps(sequence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            if digest != row['sequence_sha256']:
                raise ValueError('recorded event sequence hash mismatch')
    workloads = {}
    for name in WORKLOADS:
        rows = [next(row for row in report['rows'] if row['workload'] == name) for report in reports]
        summary = dict(wall_ns=stats([row['wall_ns'] for row in rows]),
                       cpu_ns=stats([row['cpu_ns'] for row in rows]))
        if name in STOP_WORKLOADS:
            summary.update(summarize_stop(rows))
        workloads[name] = summary
    return dict(sample_count=45, workloads=workloads)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path(__file__).with_name('evidence.json'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.input.read_bytes()
    data = json.loads(raw)
    if manifest() != data['source_manifest']:
        raise ValueError('current measured source/input differs from frozen identity')
    result = summarize(data)
    result.update(input_sha256=hashlib.sha256(raw).hexdigest(),
                  audit_script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  measured_source_files_matching=len(data['source_manifest']),
                  measured_source_manifest=data['source_manifest'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
    for name, summary in result['workloads'].items():
        if 'stop_return_to_external_settle_ns' in summary:
            print(name, summary['stop_return_to_external_settle_ns']['median'] / 1e6, 'ms')


if __name__ == '__main__':
    main()
