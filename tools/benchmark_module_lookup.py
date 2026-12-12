"""Compare module-name lookups and real workflow previews in five fresh processes.

No handlers, source builders, plugins, input, UI or game operations are executed.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
import hashlib
from itertools import count
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    for folder in (ROOT / '.deps', ROOT / 'src'):
        sys.path.insert(0, str(folder))

import psutil
from macroflow.core import models, modules, storage
from macroflow.workflow_preview import load_workflow_preview

SOURCE = ROOT / 'workflows/20261116_001542.py'
OWNER = 'src/macroflow/core/modules.py'
REPEATS = 20


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inputs():
    paths = {SOURCE, SOURCE.with_suffix('.py.meta'), storage.TEMPLATE_REGIONS_PATH, Path(__file__).resolve()}
    paths.update(Path(module.__file__) for name, module in sys.modules.items()
                 if name.startswith('macroflow') and getattr(module, '__file__', None)
                 and str(module.__file__).endswith('.py'))
    return {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in sorted(paths)}


def old_module(revision):
    source = subprocess.check_output(['git', 'show', f'{revision}:{OWNER}'], cwd=ROOT)
    previous = ModuleType('module_lookup_before')
    exec(compile(source, f'{revision}:{OWNER}', 'exec'), previous.__dict__)
    return previous, sha(source)


def workload(case, implementation, objects, selectors):
    with ExitStack() as stack:
        for name in ('action_module_key_for_name', 'action_module_name_for_key'):
            stack.enter_context(patch.object(modules, name, getattr(implementation, name)))
        if case == 'lookup':
            values = []
            for name in selectors:
                try:
                    values.append(['ok', modules.action_module_key_for_name(name, objects)])
                except ValueError as error:
                    values.append(['error', str(error)])
            return values
        identifiers = count()
        stack.enter_context(patch.object(models, 'new_action_id', lambda: f'measurement-id-{next(identifiers)}'))
        preview, warning = load_workflow_preview(SOURCE, objects, library=[])
        return [preview.to_dict() if preview else None, warning]


def measure(case, implementation, objects, selectors):
    expected = workload(case, implementation, objects, selectors)
    process = psutil.Process()
    rss_before = process.memory_info().rss
    cpu = time.process_time_ns()
    started = time.perf_counter_ns()
    for _ in range(REPEATS):
        actual = workload(case, implementation, objects, selectors)
        if actual != expected:
            raise AssertionError(f'{case}: repeated complete output differs')
    wall = time.perf_counter_ns() - started
    cpu = time.process_time_ns() - cpu
    memory = process.memory_info()
    return {'wall_ns': wall, 'cpu_ns': cpu, 'repeats': REPEATS,
            'rss_before': rss_before, 'rss_after': memory.rss,
            'process_peak_wset': memory.peak_wset, 'output': expected}


def prepare():
    objects = storage.load_module_objects()
    selectors = [call.args[0].value for call in ast.walk(ast.parse(SOURCE.read_bytes()))
                 if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                 and call.func.id in ('module', 'global_module') and call.args
                 and isinstance(call.args[0], ast.Constant)]
    workload('preview', modules, objects, selectors)
    return objects, selectors


def pair(revision, index):
    objects, selectors = prepare()
    before_inputs = inputs()
    previous, old_sha = old_module(revision)
    current = ModuleType('module_lookup_current')
    for name in ('action_module_key_for_name', 'action_module_name_for_key'):
        setattr(current, name, getattr(modules, name))
    order = ['before', 'current'] if index % 2 == 0 else ['current', 'before']
    result = {'pair': index, 'order': order, 'pid': psutil.Process().pid,
              'input_sha256': before_inputs, 'before_owner_sha256': old_sha,
              'modules': len(objects), 'actions': sum(item.get('module_kind') == 'action' for item in objects.values()),
              'selectors': selectors, 'measurements': {}}
    for case in ('lookup', 'preview'):
        values = {mode: measure(case, previous if mode == 'before' else current, objects, selectors)
                  for mode in order}
        if values['before']['output'] != values['current']['output']:
            raise AssertionError(f'{case}: before/current complete output differs')
        result['measurements'][case] = values
    if inputs() != before_inputs:
        raise AssertionError('source or input changed during pair')
    for name in ('action_module_key_for_name', 'action_module_name_for_key'):
        if getattr(modules, name) is not getattr(current, name):
            raise AssertionError('runtime lookup patch was not restored')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before-rev', default='5f594722')
    parser.add_argument('--output', type=Path, default=ROOT / '.tmp/all-scope/module-name-profile/paired.json')
    parser.add_argument('--pair', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.pair is not None:
        print(json.dumps(pair(args.before_rev, args.pair), ensure_ascii=False))
        return
    prepare()
    frozen = inputs()
    pairs, outputs = [], {}
    for index in range(5):
        raw = subprocess.check_output([sys.executable, str(Path(__file__).resolve()),
                                       '--before-rev', args.before_rev, '--pair', str(index)], cwd=ROOT)
        result = json.loads(raw.decode('utf-8'))
        if result['input_sha256'] != frozen:
            raise AssertionError('source or input changed between fresh processes')
        for case, modes in result['measurements'].items():
            for sample in modes.values():
                output = sample.pop('output')
                if case in outputs and output != outputs[case]:
                    raise AssertionError('complete output changed between pairs')
                outputs[case] = output
                sample['output_sha256'] = sha(json.dumps(output, ensure_ascii=False, sort_keys=True).encode())
        pairs.append(result)
    if inputs() != frozen:
        raise AssertionError('source or input changed before summary')
    summary = {}
    for case in ('lookup', 'preview'):
        values = {mode: statistics.median(item['measurements'][case][mode]['wall_ns'] / REPEATS / 1e6 for item in pairs)
                  for mode in ('before', 'current')}
        summary[case] = {'milliseconds_per_operation': values, 'speedup': values['before'] / values['current']}
    evidence = {'python': sys.version, 'psutil': psutil.__version__, 'before_revision': args.before_rev,
                'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip(),
                'input_sha256': frozen, 'summary': summary, 'complete_outputs': outputs, 'pairs': pairs,
                'limits': ['repeated-operation throughput, not UI latency',
                           'preview IDs injected deterministically; library snapshot is explicitly empty',
                           'RSS is a process boundary reading; peak is cumulative process working set',
                           'existing missing-module/script warnings are preserved, not ignored']}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f'evidence={args.output}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
