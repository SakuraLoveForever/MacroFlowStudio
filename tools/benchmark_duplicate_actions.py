"""Five fresh-process pairs over complete duplicate/checkpoint operations.

The node plan is derived from retained route metadata, not a current user action
batch. Recordings are synthetic. No action, UI, process or game is executed.
"""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack
from copy import deepcopy
import hashlib
from itertools import count
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time
from types import FunctionType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    for folder in (ROOT / '.deps', ROOT / 'src'):
        sys.path.insert(0, str(folder))

import psutil
from macroflow import script_code
from macroflow.core import models
from macroflow.services import session as sessions
from macroflow.services.actions import validate_action

ROUTE = ROOT / 'scripts/python/ssjj_numbered_routes/玛雅5.json'
OWNER = 'src/macroflow/services/session.py'
REPEATS = 5


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def inputs():
    paths = {ROUTE, Path(__file__).resolve()}
    paths.update(Path(module.__file__) for name, module in sys.modules.items()
                 if name.startswith('macroflow') and getattr(module, '__file__', None)
                 and str(module.__file__).endswith('.py'))
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def workloads():
    plan = script_code.sequence(script_code.寻路到(2), script_code.红门攻击(3, 抬高=80),
                                script_code.寻路到(4), script_code.Boss战(加成=[['3', 200], ['E', 200]]), route=ROUTE.name)
    for index, row in enumerate(plan):
        row['action_id'] = f'old-{index}'
        row['meta'] = {'literal_id_text': 'new-0'}
    def recording(rows, steps):
        return [{'type': 'recorded_input', 'action_id': f'old-{row}', 'delay_ms': 0,
                 'meta': {'literal_id_text': 'new-0'},
                 'steps': [{'type': 'key', 'action_id': f'inner-{index}', 'vk': 65 + index % 10,
                            'down': bool(index % 2), 'recorded_at_ms': float(index * 20)}
                           for index in range(steps)]} for row in range(rows)]
    cases = {'derived_maya5_node_plan': plan,
             'synthetic_recording_1000_steps': recording(4, 250),
             'synthetic_recording_5000_steps': recording(10, 500)}
    for actions in cases.values():
        for action in actions:
            if validate_action(action):
                raise AssertionError(validate_action(action))
    return cases


def old_method(revision):
    source = subprocess.check_output(['git', 'show', f'{revision}:{OWNER}'], cwd=ROOT)
    owner = next(node for node in ast.parse(source).body if isinstance(node, ast.ClassDef) and node.name == 'ScriptSession')
    method = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == 'duplicate_indices')
    namespace = dict(vars(sessions))
    exec(compile(ast.Module(body=[method], type_ignores=[]), f'{revision}:{OWNER}', 'exec'), namespace)
    function = namespace['duplicate_indices']
    return FunctionType(function.__code__, vars(sessions), function.__name__, function.__defaults__), hashlib.sha256(source).hexdigest()


def mutable_ids(value):
    found = set()
    def visit(item):
        if isinstance(item, (dict, list)):
            if id(item) in found:
                return
            found.add(id(item))
            for child in item.values() if isinstance(item, dict) else item:
                visit(child)
    visit(value)
    return found


def verify_owners(session):
    owners = [mutable_ids(item) for item in (vars(session.script), *session.history._undo, *session.history._redo)]
    if any(first.intersection(second) for index, first in enumerate(owners) for second in owners[index + 1:]):
        raise AssertionError('mutable live/history ownership overlaps')


def canonical_duplicate(before, after, selected, inserted):
    """Validate complete output, then rename only new top IDs and their owned refs."""
    position = selected[-1] + 1
    if inserted != list(range(position, position + len(selected))):
        raise AssertionError('inserted indices differ')
    copies = [after['actions'][index] for index in inserted]
    new_ids = [row['action_id'] for row in copies]
    old_ids = {row['action_id'] for row in before['actions']}
    if len(new_ids) != len(set(new_ids)) or old_ids.intersection(new_ids):
        raise AssertionError('new top-level IDs are not fresh and unique')
    mapping = {before['actions'][index]['action_id']: copied['action_id'] for index, copied in zip(selected, copies)}
    expected = deepcopy(before)
    expected_copies = []
    for index in selected:
        row = deepcopy(before['actions'][index])
        row['action_id'] = mapping[row['action_id']]
        for field in models.JUMP_TARGET_KEYS:
            target = str(row.get(field, '')).strip()
            if target in mapping:
                row[field] = mapping[target]
        expected_copies.append(row)
    expected['actions'][position:position] = expected_copies
    if after != expected:
        raise AssertionError('complete duplicate output differs')
    canonical = deepcopy(after)
    canonical_ids = {before['actions'][index]['action_id']: f'copy-{rank}' for rank, index in enumerate(selected)}
    for index, copied_index in zip(selected, inserted):
        row = canonical['actions'][copied_index]
        row['action_id'] = canonical_ids[before['actions'][index]['action_id']]
        for field in models.JUMP_TARGET_KEYS:
            target = str(before['actions'][index].get(field, '')).strip()
            if target in canonical_ids:
                row[field] = canonical_ids[target]
    return canonical


def operation(method, actions, *, count_clones=False):
    raw = models.MacroScript(name='representative-duplication', actions=deepcopy(actions)).to_dict()
    session = sessions.ScriptSession(models.MacroScript.from_dict(raw))
    before = session.snapshot()
    identifiers = count()
    clone_calls = []
    original_clone = sessions.clone_actions_with_new_ids
    def cloned(rows):
        clone_calls.append(len(rows))
        return original_clone(rows)
    process = psutil.Process()
    with ExitStack() as stack:
        stack.enter_context(patch.object(models, 'new_action_id', lambda: f'new-{next(identifiers)}'))
        if count_clones:
            stack.enter_context(patch.object(sessions, 'clone_actions_with_new_ids', cloned))
        memory_before = process.memory_info().rss
        cpu = time.process_time_ns()
        started = time.perf_counter_ns()
        inserted = method(session, range(len(actions)))
        wall = time.perf_counter_ns() - started
        cpu = time.process_time_ns() - cpu
        memory = process.memory_info()
        after = session.snapshot()
        canonical = canonical_duplicate(before, after, list(range(len(actions))), inserted)
        verify_owners(session)
        if not session.undo() or session.snapshot() != before:
            raise AssertionError('raw undo snapshot differs')
        verify_owners(session)
        if not session.redo() or session.snapshot() != after:
            raise AssertionError('raw redo snapshot differs')
        verify_owners(session)
    return {'wall_ns': wall, 'cpu_ns': cpu, 'rss_before': memory_before, 'rss_after': memory.rss,
            'process_peak_wset': memory.peak_wset, 'raw_before_sha256': digest(before),
            'raw_after_sha256': digest(after), 'canonical_output_sha256': digest(canonical),
            'clone_calls': clone_calls}, canonical


def pair(revision, index):
    cases = workloads()
    frozen = inputs()
    previous, old_sha = old_method(revision)
    order = ['before', 'current'] if index % 2 == 0 else ['current', 'before']
    result = {'pair': index, 'pid': psutil.Process().pid, 'order': order, 'input_sha256': frozen,
              'before_owner_sha256': old_sha, 'measurements': {}, 'outputs': {}}
    for name, actions in cases.items():
        modes = {}
        expected = None
        for mode in order:
            method = previous if mode == 'before' else sessions.ScriptSession.duplicate_indices
            warmup, output = operation(method, actions, count_clones=True)
            samples = []
            for _ in range(REPEATS):
                sample, actual = operation(method, actions)
                if actual != output:
                    raise AssertionError('complete output changed within mode')
                samples.append(sample)
            if expected is not None and output != expected:
                raise AssertionError('complete canonical before/current outputs differ')
            expected = output
            modes[mode] = {'warmup_clone_calls': warmup['clone_calls'], 'samples': samples}
        result['measurements'][name] = modes
        result['outputs'][name] = expected
    if inputs() != frozen:
        raise AssertionError('source/input drift during pair')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before-rev', default='c5297184')
    parser.add_argument('--output', type=Path, default=ROOT / '.tmp/all-scope/model-identities/duplicate-paired.json')
    parser.add_argument('--pair', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.pair is not None:
        print(json.dumps(pair(args.before_rev, args.pair), ensure_ascii=False))
        return
    workloads()
    frozen = inputs()
    pairs, outputs = [], None
    for index in range(5):
        raw = subprocess.check_output([sys.executable, str(Path(__file__).resolve()),
                                       '--before-rev', args.before_rev, '--pair', str(index)], cwd=ROOT)
        result = json.loads(raw.decode('utf-8'))
        if result['input_sha256'] != frozen:
            raise AssertionError('source/input drift between processes')
        actual = result.pop('outputs')
        if outputs is not None and actual != outputs:
            raise AssertionError('complete outputs differ between processes')
        outputs = actual
        pairs.append(result)
    if inputs() != frozen:
        raise AssertionError('source/input drift before summary')
    summary = {}
    for case in outputs:
        values = {mode: statistics.median(sample['wall_ns'] / 1e6 for item in pairs
                  for sample in item['measurements'][case][mode]['samples']) for mode in ('before', 'current')}
        summary[case] = {'milliseconds_per_operation': values, 'speedup': values['before'] / values['current']}
    evidence = {'python': sys.version, 'psutil': psutil.__version__, 'before_revision': args.before_rev,
                'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip(),
                'input_sha256': frozen, 'summary': summary, 'complete_canonical_outputs': outputs, 'pairs': pairs,
                'limits': ['complete duplicate/checkpoint timed; setup, validation of results, undo/redo outside timer',
                           'warmup alone counts clones; timed samples have no clone spy',
                           'only NEW TOP-LEVEL identities and their owned references canonically renamed',
                           'derived node plan is not a current user action batch; recordings are synthetic',
                           'RSS boundary reads and cumulative process peak do not establish memory savings']}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f'evidence={args.output}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
