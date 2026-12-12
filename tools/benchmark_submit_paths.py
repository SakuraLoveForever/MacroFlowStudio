"""Controlled owner submit paths over a content-identical temporary data tree."""
from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import cProfile
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import pstats
import shutil
import statistics
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
WORKLOADS = ('native_same_path', 'script_save_as', 'workflow_new',
             'workflow_existing', 'workflow_path_refresh', 'directory_submit')
LOGS = ROOT / '.tmp/test-logs'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def equal(expected, actual, label):
    if expected != actual:
        raise AssertionError(f'{label}: values differ')


def hash_files(paths):
    return {str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(set(paths)) if path.is_file()}


def relative_input(path):
    return path.resolve().relative_to(ROOT)


def normalize(value, root):
    if isinstance(value, Path):
        value = str(value)
    if isinstance(value, str):
        prefix = str(root)
        return (value.replace(prefix, '<DATA>', 1).replace('\\', '/')
                if value == prefix or value.startswith(prefix + os.sep) else value)
    if isinstance(value, dict):
        return {key: normalize(item, root) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item, root) for item in value]
    return value


def describe(items, catalog, root):
    return normalize(dict(library=[asdict(item) for item in items],
                          catalog=[asdict(stage) for stage in catalog]), root)


def inputs():
    from macroflow.core import storage
    settings = storage.load_app_settings()
    roots = [ROOT / name for name in ('src', 'tests', 'scripts', 'workflows', 'imports', 'plugins')]
    for _, key, _ in storage.SCRIPT_CATEGORY_DIRS:
        if settings.get(key):
            path = storage.resolve_path(settings[key])
            relative_input(path)  # This diagnostic has no external-root mapping.
            roots.append(path)
    files = {Path(__file__), storage.SETTINGS_PATH, ROOT / 'template_regions.json',
             ROOT / 'module_settings.json', ROOT / 'requirements-qt.txt'}
    for root in roots:
        files.update(path for path in root.rglob('*') if path.is_file()
                     and '__pycache__' not in path.parts
                     and path.suffix.lower() in {'.py', '.json', '.txt', '.lua', '.toml'})
    return settings, hash_files(files)


@contextmanager
def sandbox(root, settings):
    from macroflow.core import storage
    # Copy all documents, companions and archived Lua read by discovery/catalog.
    for name in ('scripts', 'workflows', 'imports'):
        for source in (ROOT / name).rglob('*'):
            if source.is_file() and '__pycache__' not in source.parts and source.suffix.lower() in {
                    '.py', '.json', '.txt', '.lua', '.toml'}:
                target = root / source.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    values = deepcopy(settings)
    for _, key, _ in storage.SCRIPT_CATEGORY_DIRS:
        if values.get(key):
            values[key] = str(root / relative_input(storage.resolve_path(values[key])))
    with ExitStack() as stack:
        for key, value in dict(BASE_DIR=root, SCRIPTS_DIR=root / 'scripts',
                WORKFLOWS_DIR=root / 'workflows', IMAGES_DIR=root / 'images',
                SETTINGS_PATH=root / 'app_settings.json',
                OVERWRITTEN_BACKUPS_DIR=root / 'backups/overwritten').items():
            stack.enter_context(patch.object(storage, key, value))
        yield values


class Stages:
    def __init__(self):
        self.rows = defaultdict(lambda: dict(calls=0, wall_ns=0))
        self.events = []

    def wrap(self, name, work):
        def measured(*args, **kwargs):
            self.events.append(name)
            start = time.perf_counter_ns()
            try:
                return work(*args, **kwargs)
            finally:
                self.rows[name]['calls'] += 1
                self.rows[name]['wall_ns'] += time.perf_counter_ns() - start
        return measured


def make_host(settings, library, catalog, stages):
    from macroflow.ui.qt.context import AppContext
    from macroflow.services.library_refresh import LibraryRefresh
    host = SimpleNamespace(settings=settings, library=library, autoroute_catalog=catalog,
        script_session=None, workflow_session=None, recording=SimpleNamespace(running=False),
        _library_refresh=LibraryRefresh(Mock()), bound_window=None,
        playback=SimpleNamespace(player=SimpleNamespace()),
        hotkey_playback=SimpleNamespace(player=SimpleNamespace()))
    def signal(name):
        return SimpleNamespace(emit=stages.wrap(name, lambda *args: None))
    host.libraryChanged = signal('library_signal')
    host.libraryRefreshChanged = signal('refresh_signal')
    host.scriptChanged = signal('script_signal')
    host.workflowChanged = signal('workflow_signal')
    host.save_settings = stages.wrap('persist_settings', lambda: AppContext.save_settings(host))
    host.refresh_library = lambda **kwargs: AppContext.refresh_library(host, **kwargs)
    host._finish_script_move = lambda session: AppContext._finish_script_move(host, session)
    host._append_log = stages.wrap('log_signal', lambda *args: None)
    return host


def measure_workload(name, root, original_settings, reference):
    from macroflow.core import storage
    from macroflow.services.library import discover_library
    from macroflow.services.autoroute_catalog import autoroute_catalog
    from macroflow.services.session import ScriptSession, WorkflowSession
    from macroflow.ui.qt import context
    from macroflow.ui.qt.pages import settings as settings_page
    with sandbox(root, original_settings) as values:
        library = discover_library(values, studio_scripts=True)
        catalog = autoroute_catalog(library)
        equal(reference, describe(library, catalog, root), 'copied full workload')
        stages = Stages()
        host = make_host(values, library, catalog, stages)
        target, session = None, None
        if name == 'native_same_path':
            target = next(item.path for stage in catalog for item in stage.native_choices
                          if item.path.suffix.lower() == '.py')
            session = host.script_session = ScriptSession.load(target)
            session.source_buffer.text += '\n# submit-path diagnostic saved comment\n'
            equal(True, session.dirty, 'source dirty before save')
            expected_source = session.source_buffer.encoded()
            work = lambda: context.AppContext.save_script(host)
        elif name == 'script_save_as':
            session = host.script_session = ScriptSession.new('submit_path_script')
            session.script.settings['trigger'] = {}
            session.add_action({'type': 'delay', 'ms': 1, 'action_id': 'submit-path-wait'})
            target = root / 'scripts/submit_path_script.json'
            work = lambda: context.AppContext.save_script(host, target)
        elif name in ('workflow_new', 'workflow_existing', 'workflow_path_refresh'):
            session = host.workflow_session = WorkflowSession.new('submit_path_workflow')
            target = root / 'workflows/submit_path_workflow.json'
            if name != 'workflow_new':
                session.save(target)
                library = host.library = discover_library(values, studio_scripts=True)
                host.autoroute_catalog = autoroute_catalog(library)
            if name == 'workflow_path_refresh':
                # Existing API is measured independently, not claimed as save_workflow's callback.
                work = lambda: context.AppContext.refresh_library(host, workflow_path=target)
            else:
                session.checkpoint()
                session.workflow.name = 'submit_path_workflow_changed'
                work = lambda: context.AppContext.save_workflow(host, target)
        else:
            key, default = storage.SCRIPT_CATEGORY_DIRS[0][1:]
            directory = root / default
            dialog = Mock()
            dialog.exec.return_value = settings_page.QDialog.Accepted
            dialog.values.return_value = {key: str(directory)}
            page = SimpleNamespace(context=host, notice=SimpleNamespace(
                show_message=stages.wrap('notice_signal', lambda *args: None)))
            work = lambda: settings_page.SettingsPage._configure_script_directories(page)
        with ExitStack() as stack:
            if session is not None and name != 'workflow_path_refresh':
                stack.enter_context(patch.object(type(session), 'save',
                    stages.wrap('document_save', type(session).save)))
            stack.enter_context(patch.object(context, 'discover_library', stages.wrap('discover', discover_library)))
            stack.enter_context(patch.object(context, 'autoroute_catalog', stages.wrap('catalog', autoroute_catalog)))
            if name == 'directory_submit':
                stack.enter_context(patch.object(settings_page, 'ScriptDirectoriesDialog', return_value=dialog))
            process = psutil.Process()
            memory = process.memory_info()
            cpu, start = time.process_time_ns(), time.perf_counter_ns()
            saved = work()
            wall, cpu = time.perf_counter_ns() - start, time.process_time_ns() - cpu
            after = process.memory_info()
        actual = describe(host.library, host.autoroute_catalog, root)
        expected = describe(discover_library(values, studio_scripts=True),
                            autoroute_catalog(discover_library(values, studio_scripts=True)), root)
        # Full refresh has scan order; workflow_path explicitly appends its entry.
        if name == 'workflow_path_refresh':
            equal(sorted(expected['library'], key=lambda x:x['path']),
                  sorted(actual['library'], key=lambda x:x['path']), 'incremental complete fields')
            equal(expected['catalog'], actual['catalog'], 'incremental complete catalog')
        else:
            equal(expected, actual, 'published complete output')
        if session is not None:
            equal(False, session.dirty, 'saved session dirty')
            equal(target, session.path, 'saved session path')
            if name != 'workflow_path_refresh':
                equal(target, saved, 'return saved path')
            if name == 'native_same_path':
                equal(expected_source, target.read_bytes(), 'complete edited source bytes')
            reloaded = (ScriptSession if name in ('native_same_path', 'script_save_as')
                        else WorkflowSession).load(target)
            equal(session.snapshot(), reloaded.snapshot(), 'complete saved document')
        if name != 'workflow_path_refresh':
            equal(values, json.loads((root / 'app_settings.json').read_text(encoding='utf-8')),
                  'settings bytes decoded')
        written = hash_files(path for path in root.rglob('*') if path.is_file())
        # All outputs including archive and sidecar are in this new sandbox.
        for path in written:
            Path(path).relative_to(root)
        output = dict(published=actual, target=normalize(target, root),
                      session=None if session is None else normalize(session.snapshot(), root),
                      events=stages.events)
        (root / 'complete-output.json').write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
        return dict(workload=name, wall_ns=wall, cpu_ns=cpu, rss_before=memory.rss,
            rss_after=after.rss, peak_wset=after.peak_wset, stages=dict(stages.rows),
            events=stages.events, output_sha256=digest(output), library_count=len(actual['library']),
            catalog_count=len(actual['catalog']), written=normalize(written, root))


def measure_worker():
    from macroflow.services.library import discover_library
    from macroflow.services.autoroute_catalog import autoroute_catalog
    run = Path(os.environ['MACRO_SUBMIT_RUN'])
    number = os.environ['MACRO_SUBMIT_ROUND']
    frozen = json.loads((run / 'inputs.json').read_text(encoding='utf-8'))
    settings, current = inputs()
    equal(frozen, current, 'input before worker')
    original = discover_library(settings, studio_scripts=True)
    reference = describe(original, autoroute_catalog(original), ROOT)
    rows = []
    folder = run / f'round-{number}'
    folder.mkdir()
    profiler = cProfile.Profile() if number == 'profile' else None
    if profiler:
        profiler.enable()
    for name in WORKLOADS:
        rows.append(measure_workload(name, folder / name, settings, reference))
    if profiler:
        profiler.disable()
        with (folder / 'profile.txt').open('w', encoding='utf-8') as file:
            pstats.Stats(profiler, stream=file).strip_dirs().sort_stats('cumulative').print_stats(80)
    equal(frozen, inputs()[1], 'input after worker')
    loaded = hash_files(Path(file) for module in tuple(sys.modules.values())
        if (file := getattr(module, '__file__', None)) and Path(file).is_file())
    report = dict(round=number if number == 'profile' else int(number), samples=rows,
        input_sha256=digest(frozen), loaded_module_manifest=loaded,
        reference=reference, pid=os.getpid(), python=sys.version, executable=sys.executable)
    (run / f'raw-{number}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


def aggregate(reports):
    equal(list(range(5)), [row['round'] for row in reports], 'five fresh rounds')
    for row in reports:
        equal(sorted(WORKLOADS), sorted(s['workload'] for s in row['samples']), 'complete workloads')
        equal(reports[0]['input_sha256'], row['input_sha256'], 'input identity')
        equal(reports[0]['loaded_module_manifest'], row['loaded_module_manifest'], 'loaded identity')
    result = {}
    for name in WORKLOADS:
        samples = [next(s for s in r['samples'] if s['workload'] == name) for r in reports]
        equal(1, len({s['output_sha256'] for s in samples}), 'complete output identity')
        result[name] = dict(wall_median_ms=statistics.median(s['wall_ns'] for s in samples)/1e6,
            wall_range_ms=[min(s['wall_ns'] for s in samples)/1e6,max(s['wall_ns'] for s in samples)/1e6],
            cpu_median_ms=statistics.median(s['cpu_ns'] for s in samples)/1e6,
            rss_delta_median=statistics.median(s['rss_after']-s['rss_before'] for s in samples),
            cumulative_peak_wset_max=max(s['peak_wset'] for s in samples),
            stages={stage:dict(calls=[s['stages'].get(stage,{}).get('calls',0) for s in samples],
                wall_median_ms=statistics.median(s['stages'].get(stage,{}).get('wall_ns',0) for s in samples)/1e6)
                for stage in sorted({stage for s in samples for stage in s['stages']})})
    return result


def main():
    _, frozen = inputs()
    run = ROOT / '.tmp/macro-submit-paths' / str(time.time_ns())
    run.mkdir(parents=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    (run / 'inputs.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding='utf-8')
    reports = []
    for number in (*range(5), 'profile'):
        env = {**os.environ, 'MACRO_SUBMIT_RUN':str(run), 'MACRO_SUBMIT_ROUND':str(number),
            'PYTHONPATH':os.pathsep.join(map(str,(ROOT/'.tmp/dev-deps',ROOT/'.deps',ROOT/'src',ROOT))),
            'PYTHONDONTWRITEBYTECODE':'1'}
        with (LOGS / f'submit-path-{run.name}-{number}.log').open('w',encoding='utf-8') as log:
            process = subprocess.run([sys.executable, str(ROOT/'tests/run_headless.py'),
                'tests.test_submit_path_baseline.SubmitPathMeasurement'],cwd=ROOT,env=env,
                stdout=log,stderr=subprocess.STDOUT,timeout=180)
        if process.returncode:
            raise RuntimeError(f'round {number} exit {process.returncode}; see {log.name}')
        data = json.loads((run/f'raw-{number}.json').read_text(encoding='utf-8'))
        equal(digest(frozen), data['input_sha256'], 'worker inputs')
        if number != 'profile':
            reports.append(data)
    equal(frozen, inputs()[1], 'inputs across run')
    evidence=dict(head=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        run=str(run), inputs=frozen, reports=reports, stats=aggregate(reports))
    (run/'evidence.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(run=str(run),stats=evidence['stats']),ensure_ascii=False,indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

