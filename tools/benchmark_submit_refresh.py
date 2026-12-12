"""Paired real submit latency and complete index settlement, without widgets."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

from tools import benchmark_submit_paths as baseline

ROOT = baseline.ROOT
BEFORE = ROOT / 'docs/performance/macro-submit-refresh-20261202/context.before.py'
WORKLOADS = baseline.WORKLOADS


def inputs():
    settings, files = baseline.inputs()
    files.update(baseline.hash_files([Path(__file__), BEFORE]))
    return settings, files


def before_module():
    name = 'macroflow.ui.qt.submit_refresh_before'
    spec = importlib.util.spec_from_file_location(name, BEFORE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_host(module, settings, items, catalog):
    from PySide6.QtCore import QObject
    class Host(module.AppContext):
        def __init__(self):
            QObject.__init__(self)
            self.settings, self.library, self.autoroute_catalog = settings, items, catalog
            self.script_session = self.workflow_session = None
            self.recording = SimpleNamespace(running=False)
            self.bound_window = None
            self.playback = SimpleNamespace(player=SimpleNamespace())
            self.hotkey_playback = SimpleNamespace(player=SimpleNamespace())
            self._setup_library_refresh()
    host = Host()
    return host


def settle(host, app):
    from PySide6.QtCore import QEventLoop, QTimer
    if host.library_refresh_running:
        loop, timeout = QEventLoop(), QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        def changed():
            if not host.library_refresh_running:
                loop.quit()
        host.libraryRefreshChanged.connect(changed)
        timeout.start(20000)  # Diagnostic deadline, never a progress delay.
        try:
            loop.exec()
        finally:
            timeout.stop()
            host.libraryRefreshChanged.disconnect(changed)
        if host.library_refresh_running:
            raise AssertionError('index settlement timeout')
    app.processEvents()


def disk_output(root):
    """Compare every document byte; only settings paths and random backup names differ."""
    files, backups = {}, {}
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if relative == Path('app_settings.json'):
            files[str(relative)] = baseline.normalize(json.loads(path.read_text(encoding='utf-8')), root)
        elif relative.parts[:2] == ('backups', 'overwritten'):
            # tempfile's random component and timestamp are not source content.
            # Its random name may itself contain underscores. Preserve every
            # backup byte and multiplicity per original source directory; raw
            # written-file manifests retain the exact generated filenames.
            key = str(relative.parent)
            backups.setdefault(key, []).append(path.read_bytes().hex())
        else:
            files[str(relative)] = path.read_bytes().hex()
    return dict(files=files, backups={key: sorted(value) for key, value in backups.items()})


def measure(name, variant, root, settings, reference, module, app):
    from macroflow.core import storage
    from macroflow.services.library import discover_library
    from macroflow.services.autoroute_catalog import autoroute_catalog
    from macroflow.services.session import ScriptSession, WorkflowSession
    from macroflow.ui.qt.pages import settings as settings_page
    with baseline.sandbox(root, settings) as values:
        items = discover_library(values, studio_scripts=True)
        catalog = autoroute_catalog(items)
        baseline.equal(reference, baseline.describe(items, catalog, root), 'copied input')
        host = make_host(module, values, items, catalog)
        events, notices, stages = [], [], baseline.Stages()
        host.libraryChanged.connect(lambda: events.append(('library', len(host.library))))
        host.noticeRequested.connect(lambda *args: notices.append(args[0]))
        host.scriptChanged.connect(lambda: events.append(('script',)))
        host.workflowChanged.connect(lambda: events.append(('workflow',)))
        host.save_settings = stages.wrap('persist_settings', host.save_settings)
        session = target = None
        expected_source = None
        if name == 'native_same_path':
            target = next(item.path for stage in catalog for item in stage.native_choices
                          if item.path.suffix.lower() == '.py')
            session = host.script_session = ScriptSession.load(target)
            session.source_buffer.text += '\n# submit-refresh paired saved comment\n'
            expected_source = session.source_buffer.encoded()
            work = host.save_script
        elif name == 'script_save_as':
            session = host.script_session = ScriptSession.new('submit_path_script')
            session.script.settings['trigger'] = {}
            session.add_action({'type': 'delay', 'ms': 1, 'action_id': 'submit-path-wait'})
            target = root / 'scripts/submit_path_script.json'
            work = lambda: host.save_script(target)
        elif name in ('workflow_new', 'workflow_existing', 'workflow_path_refresh'):
            session = host.workflow_session = WorkflowSession.new('submit_path_workflow')
            target = root / 'workflows/submit_path_workflow.json'
            if name != 'workflow_new':
                session.save(target)
                host.library = discover_library(values, studio_scripts=True)
                host.autoroute_catalog = autoroute_catalog(host.library)
            if name == 'workflow_path_refresh':
                work = lambda: host.refresh_library(workflow_path=target)
            else:
                session.checkpoint()
                session.workflow.name = 'submit_path_workflow_changed'
                work = lambda: host.save_workflow(target)
        else:
            key, default = storage.SCRIPT_CATEGORY_DIRS[0][1:]
            dialog = Mock()
            dialog.exec.return_value = settings_page.QDialog.Accepted
            dialog.values.return_value = {key: str(root / default)}
            page = SimpleNamespace(context=host, notice=SimpleNamespace(show_message=Mock()))
            work = lambda: settings_page.SettingsPage._configure_script_directories(page)
        process = psutil.Process()
        with ExitStack() as stack:
            # Both service and before context use these actual complete functions.
            stack.enter_context(patch.object(module, 'discover_library', stages.wrap('discover', discover_library)))
            stack.enter_context(patch.object(module, 'autoroute_catalog', stages.wrap('catalog', autoroute_catalog)))
            host._library_refresh.loader = stages.wrap('discover', discover_library)
            host._library_refresh.catalog_builder = stages.wrap('catalog', autoroute_catalog)
            if session is not None and name != 'workflow_path_refresh':
                stack.enter_context(patch.object(type(session), 'save', stages.wrap('document_save', type(session).save)))
            if name == 'directory_submit':
                stack.enter_context(patch.object(settings_page, 'ScriptDirectoriesDialog', return_value=dialog))
            memory = process.memory_info()
            cpu, start = time.process_time_ns(), time.perf_counter_ns()
            try:
                saved = work()
                returned = time.perf_counter_ns()
                owner_cpu = time.process_time_ns() - cpu
                pending_at_return = host.library_refresh_running
                settle(host, app)
                total, total_cpu = time.perf_counter_ns() - start, time.process_time_ns() - cpu
                after = process.memory_info()
            finally:
                host._library_refresh.close()
        expected = baseline.describe(discover_library(values, studio_scripts=True),
                    autoroute_catalog(discover_library(values, studio_scripts=True)), root)
        actual = baseline.describe(host.library, host.autoroute_catalog, root)
        if name == 'workflow_path_refresh':
            expected['library'].sort(key=lambda item: item['path'])
            actual['library'].sort(key=lambda item: item['path'])
        baseline.equal(expected, actual, 'settled complete snapshot')
        if session is not None:
            baseline.equal(False, session.dirty, 'saved dirty')
            baseline.equal(target, session.path, 'saved path')
            if name != 'workflow_path_refresh':
                baseline.equal(target, saved, 'saved return')
            if expected_source is not None:
                baseline.equal(expected_source, target.read_bytes(), 'complete source bytes')
            reloaded = (ScriptSession if name in ('native_same_path', 'script_save_as') else WorkflowSession).load(target)
            baseline.equal(session.snapshot(), reloaded.snapshot(), 'reloaded saved document')
        if name != 'workflow_path_refresh':
            baseline.equal(values, json.loads((root / 'app_settings.json').read_text(encoding='utf-8')), 'settings persisted')
        output = dict(published=actual, session=baseline.normalize(session.snapshot(), root) if session else None,
                      disk=disk_output(root))
        output_path = root.parent / (root.name + '-output.json')
        output_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding='utf-8')
        written = baseline.hash_files(path for path in root.rglob('*') if path.is_file())
        from shiboken6 import delete
        delete(host)
        return dict(workload=name, variant=variant, owner_ns=returned-start, total_ns=total,
                    owner_process_cpu_ns=owner_cpu, total_process_cpu_ns=total_cpu,
                    rss_before=memory.rss, rss_after=after.rss, peak_wset=after.peak_wset,
                    stages=dict(stages.rows), events=events, notices=notices,
                    pending_at_return=pending_at_return, output_sha256=baseline.digest(output),
                    output=str(output_path), written=written)


def worker():
    from PySide6.QtCore import QCoreApplication
    from macroflow.services.library import discover_library
    from macroflow.services.autoroute_catalog import autoroute_catalog
    from macroflow.ui.qt import context
    run = Path(os.environ['MACRO_SUBMIT_REFRESH_RUN'])
    number = int(os.environ['MACRO_SUBMIT_REFRESH_ROUND'])
    app = QCoreApplication.instance()
    owned = app is None
    if owned:
        app = QCoreApplication([])
    settings, frozen = inputs()
    reference = baseline.describe(discover_library(settings, studio_scripts=True),
                    autoroute_catalog(discover_library(settings, studio_scripts=True)), ROOT)
    before = before_module()
    rows = []
    try:
        for name in WORKLOADS:
            for variant in (('before', 'current') if number % 2 == 0 else ('current', 'before')):
                root = run / f'round-{number}' / name / variant
                root.mkdir(parents=True)
                rows.append(measure(name, variant, root, settings, reference,
                                    before if variant == 'before' else context, app))
            baseline.equal(rows[-2]['output_sha256'], rows[-1]['output_sha256'], 'paired full output')
            baseline.equal(json.loads(Path(rows[-2]['output']).read_text(encoding='utf-8')),
                           json.loads(Path(rows[-1]['output']).read_text(encoding='utf-8')),
                           'paired complete bytes and fields')
        baseline.equal(frozen, inputs()[1], 'worker input identity')
        report = dict(round=number, pid=os.getpid(), samples=rows,
            input_sha256=baseline.digest(frozen), reference=reference,
            loaded=baseline.hash_files(Path(file) for module in tuple(sys.modules.values())
                if (file := getattr(module, '__file__', None)) and Path(file).is_file()))
        (run / f'raw-{number}.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    finally:
        if owned:
            app.shutdown()


def aggregate(reports):
    baseline.equal(list(range(5)), [row['round'] for row in reports], 'five fresh pairs')
    expected = sorted((name, variant) for name in WORKLOADS for variant in ('before', 'current'))
    for row in reports:
        baseline.equal(expected, sorted((s['workload'], s['variant']) for s in row['samples']), 'complete paired workloads')
        baseline.equal(reports[0]['input_sha256'], row['input_sha256'], 'input identity')
        baseline.equal(reports[0]['loaded'], row['loaded'], 'loaded identity')
        for sample in row['samples']:
            if not 0 <= sample['owner_ns'] <= sample['total_ns']:
                raise AssertionError('invalid duration ordering')
    stats = {}
    for name in WORKLOADS:
        selected = [s for report in reports for s in report['samples'] if s['workload'] == name]
        baseline.equal(1, len({s['output_sha256'] for s in selected}), 'complete output identity')
        stats[name] = {variant: {key: statistics.median(s[key] for s in selected if s['variant'] == variant)
            for key in ('owner_ns', 'total_ns', 'owner_process_cpu_ns', 'total_process_cpu_ns')}
            for variant in ('before', 'current')}
    return stats


def main():
    _, frozen = inputs()
    run = ROOT / '.tmp/macro-submit-refresh' / str(time.time_ns())
    run.mkdir(parents=True)
    baseline.LOGS.mkdir(parents=True, exist_ok=True)
    (run / 'inputs.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding='utf-8')
    reports = []
    for number in range(5):
        env = {**os.environ, 'MACRO_SUBMIT_REFRESH_RUN': str(run), 'MACRO_SUBMIT_REFRESH_ROUND': str(number),
            'PYTHONPATH': os.pathsep.join(map(str, (ROOT/'.tmp/dev-deps', ROOT/'.deps', ROOT/'src', ROOT))),
            'PYTHONDONTWRITEBYTECODE': '1'}
        with (baseline.LOGS / f'submit-refresh-{run.name}-{number}.log').open('w', encoding='utf-8') as log:
            result = subprocess.run([sys.executable, str(ROOT/'tests/run_headless.py'),
                'tests.test_submit_refresh_benchmark.MeasurementWorker'], env=env, cwd=ROOT,
                stdout=log, stderr=subprocess.STDOUT, timeout=240)
        baseline.equal(0, result.returncode, f'worker {number}, see {log.name}')
        reports.append(json.loads((run / f'raw-{number}.json').read_text(encoding='utf-8')))
    baseline.equal(frozen, inputs()[1], 'run input identity')
    evidence = dict(head=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
                    run=str(run), inputs=frozen, reports=reports, stats=aggregate(reports))
    (run / 'evidence.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(run=str(run), stats=evidence['stats']), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
