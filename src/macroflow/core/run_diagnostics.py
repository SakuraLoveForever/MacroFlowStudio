"""Trace a local execution step and save the context of a failed playback."""
from __future__ import annotations

from collections import deque
from contextlib import suppress
import json
import math
from pathlib import Path
from time import perf_counter
from traceback import extract_tb
from uuid import uuid4


EXECUTION_FAILURE_FORMAT = 'execution-failure'
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ACTION_EVENTS = {'action_started', 'action_trace'}


def error_details(exc):
    """Find the deepest project frame for the error, including a chained cause."""
    trace = []
    while True:
        trace.append((exc, extract_tb(exc.__traceback__)))
        if exc.__cause__ is None or exc.__cause__.__traceback__ is None:
            break
        exc = exc.__cause__
    for cause, frames in reversed(trace):
        remote = getattr(cause, '_macroflow_source', {})
        if 'file' in remote:
            return {**remote, 'error': str(cause)}
        for frame in reversed(frames):
            path = Path(frame.filename)
            if path.is_relative_to(_PROJECT_ROOT) and '.deps' not in path.parts:
                return {'error_type': remote.get('error_type', type(cause).__name__), 'error': str(cause),
                        'file': frame.filename, 'line': frame.lineno, 'function': frame.name}
    details = {'error_type': type(exc).__name__, 'error': str(exc)}
    if trace[-1][1]:
        frame = trace[-1][1][-1]
        details.update(file=frame.filename, line=frame.lineno, function=frame.name)
    return details


def run_step(on_step, step, action, *args, **kwargs):
    """Call a step and optionally report elapsed time and failure source."""
    if on_step is None:
        return action(*args, **kwargs)
    started = perf_counter()
    try:
        result = action(*args, **kwargs)
    except Exception as exc:
        with suppress(Exception):
            on_step({'step': step, 'ok': False, 'elapsed_ms': round((perf_counter() - started) * 1000, 3),
                     **error_details(exc)})
        raise
    with suppress(Exception):
        on_step({'step': step, 'ok': True, 'elapsed_ms': round((perf_counter() - started) * 1000, 3)})
    return result


class PlaybackDiagnostics:
    """Keep the last action and workflow boundaries, with no user payloads."""

    def __init__(self, execution_kind, action_types):
        self.execution_kind = execution_kind
        self.action_types = action_types
        self.started = perf_counter()
        self.events = deque(maxlen=128)
        self._saved_recoveries = set()

    def observe(self, kind, payload):
        if kind == 'workflow_step':
            row = payload.get('row')
            if type(row) is not int or row < 1:
                return
            event = {'kind': kind, 'row': row}
        elif kind in _ACTION_EVENTS:
            index = payload.get('index')
            if type(index) is not int or index < 0:
                return
            event = {'kind': kind, 'row': index + 1}
            action = payload.get('action')
            action_type = action.get('type') if isinstance(action, dict) else None
            if type(action_type) is str and action_type in self.action_types:
                event['action_type'] = action_type
            if kind == 'action_trace':
                for field in ('elapsed_ms', 'waited_ms'):
                    value = payload.get(field)
                    if type(value) is int or (type(value) is float and math.isfinite(value)):
                        event[field] = value
        else:
            return
        self.events.append(event)

    def save(self, exc, *, elapsed, workflow_row, recovering=False):
        failure = error_details(exc) if exc is not None else {'error_type': 'reported_failure'}
        failure.pop('error', None)
        failure.update(elapsed_ms=round(elapsed * 1000, 3), workflow_row=workflow_row)
        if recovering:
            source = tuple(failure.get(field) for field in ('workflow_row', 'file', 'line', 'function'))
            if source in self._saved_recoveries:
                return {}
            failure['phase'] = 'recovering'
        saved = save_execution_failure(self.execution_kind, list(self.events), failure)
        if recovering and saved:
            self._saved_recoveries.add(source)
        return saved


def save_execution_failure(execution_kind, events, failure):
    """Atomically save a report containing only the caller's allowlisted fields."""
    from macroflow.core import storage

    run_id = uuid4().hex
    directory = storage.BASE_DIR / 'logs' / 'execution-failures'
    try:
        path = (directory / f'{run_id}.json').resolve()
        directory.mkdir(parents=True, exist_ok=True)
        storage._write_json(path, {
            'format': EXECUTION_FAILURE_FORMAT, 'run_id': run_id,
            'execution_kind': execution_kind, 'events': events, 'failure': failure,
        })
    except OSError:
        return {}
    return {'diagnostic_id': run_id, 'diagnostic_path': str(path)}


def read_execution_failure(path) -> dict:
    """Read a playback report locally without running any captured action."""
    report = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(report, dict) or report.get('format') != EXECUTION_FAILURE_FORMAT:
        raise ValueError('不是有效的执行故障记录')
    return report
