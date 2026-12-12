"""Real save/move pairing with fresh guarded processes; no GUI construction."""
from __future__ import annotations
from contextlib import ExitStack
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
from tools import benchmark_submit_paths as base
from tools import benchmark_submit_refresh as shared
ROOT = base.ROOT
EVIDENCE = ROOT / 'docs/performance/macro-reference-move-20261202'
WORKLOADS = ('normal', 'many_1000', 'large_10000')


def inputs():
    settings, files = base.inputs()
    files.update(base.hash_files([Path(__file__), EVIDENCE/'context.before.py', EVIDENCE/'scripts.before.py']))
    return settings, files


def load_before(name, file):
    spec = importlib.util.spec_from_file_location(name, EVIDENCE/file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sample():
    from PySide6.QtCore import QObject, QCoreApplication, QTimer, Qt, Signal, Slot
    from macroflow.core import storage
    from macroflow.services.library import discover_library
    from macroflow.services.autoroute_catalog import autoroute_catalog
    from macroflow.services.session import ScriptSession, WorkflowSession
    variant, workload = os.environ['MACRO_REFERENCE_VARIANT'], os.environ['MACRO_REFERENCE_WORKLOAD']
    root = Path(os.environ['MACRO_REFERENCE_SAMPLE'])
    root.mkdir(parents=True)
    if variant == 'before':
        module = load_before('macroflow.ui.qt.reference_before', 'context.before.py')
        page_module = load_before('macroflow.ui.qt.pages.reference_before', 'scripts.before.py')
    else:
        from macroflow.ui.qt import context as module
        from macroflow.ui.qt.pages import scripts as page_module
    settings, frozen = inputs()
    process = psutil.Process()
    app = QCoreApplication.instance()
    owned = app is None
    if owned: app = QCoreApplication([])
    slices, feedback = [], []
    start = 0
    class Host(module.AppContext):
        probe = Signal(object, str)
        def __init__(self, values, library):
            QObject.__init__(self)
            self.settings, self.library, self.autoroute_catalog = values, library, autoroute_catalog(library)
            self.script_session = self.workflow_session = None
            self.recording = SimpleNamespace(running=False)
            self.bound_window = None
            self.playback = SimpleNamespace(player=SimpleNamespace(), running=False)
            self.hotkey_playback = SimpleNamespace(player=SimpleNamespace())
            self.module_objects, self.hotkey_bindings = {}, []
            self._setup_library_refresh()
            self.probe.connect(self.receive_feedback, Qt.ConnectionType.QueuedConnection)
        @Slot(object, str)
        def receive_feedback(self, sent, label):
            now = time.perf_counter_ns()
            feedback.append(dict(label=label, sent_ns=sent-start, received_ns=now-start,
                                 latency_ns=now-sent,
                                 committing=variant=='current' and self.script_save_committing))
        @Slot(object, object, object)
        def _finish_reference_preparation(self, *args):
            t = time.perf_counter_ns()
            try: return super()._finish_reference_preparation(*args)
            finally: slices.append(dict(kind='prepare_finish', ns=time.perf_counter_ns()-t))
        @Slot()
        def _commit_reference_step(self):
            t = time.perf_counter_ns()
            try: return super()._commit_reference_step()
            finally:
                slices.append(dict(kind='commit_step', ns=time.perf_counter_ns()-t))
                self.probe.emit(time.perf_counter_ns(), 'between_commit_steps')
    host = None
    try:
        with base.sandbox(root, settings) as values, patch.multiple(storage,
                TEMPLATE_REGIONS_PATH=root/'template_regions.json', MODULE_SETTINGS_PATH=root/'module_settings.json'):
            import shutil
            shutil.copy2(ROOT/'template_regions.json', storage.TEMPLATE_REGIONS_PATH)
            source = storage.SCRIPTS_DIR/'关卡/reference_move_old.json'
            source.parent.mkdir(parents=True, exist_ok=True)
            session = ScriptSession.new('reference_move_old')
            session.script.settings['trigger'] = {}
            session.add_action({'type':'delay','ms':1,'action_id':'reference-move-action'})
            session.save(source)
            storage.WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
            count = 1000 if workload=='many_1000' else 1
            steps = 10000 if workload=='large_10000' else 1
            for index in range(count):
                data = {'name':f'ref {index}', 'steps':[
                    {'kind':'script','script':storage.display_path(source),'repeats':1,
                     'step_id':f'ref-{index}-{row}'} for row in range(steps)]}
                (storage.WORKFLOWS_DIR/f'controlled-ref-{index:04}.json').write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            host = Host(values, discover_library(values, studio_scripts=True))
            host.script_session = session
            workflow = WorkflowSession.new('controlled A')
            workflow.add_step({'kind':'script','script':storage.display_path(source),'repeats':1,'step_id':'controlled-A'})
            host.workflow_session = workflow
            host.save_workflow(storage.WORKFLOWS_DIR/'controlled_A.json')
            if not host.cancel_library_refresh(): raise AssertionError('expected cancellable index')
            shared.settle(host, app)
            if host.library_refresh_running or not host._library_needs_scan:
                raise AssertionError('expected idle worker with full-scan debt')
            host.workflow_session = WorkflowSession.new('current B')
            session.script.name = 'reference_move_renamed'
            page = SimpleNamespace(context=host,_session=lambda:session,_source_document=lambda _:False,
                _apply_name=lambda:None,_sync_saved_document=Mock(),banner=Mock())
            def discover(*args, **kw):
                host.probe.emit(time.perf_counter_ns(), 'discovery_enter')
                try: return discover_library(*args, **kw)
                finally: host.probe.emit(time.perf_counter_ns(), 'discovery_leave')
            cpu = process.cpu_times(); memory = process.memory_info()
            start = time.perf_counter_ns()
            host.probe.emit(start, 'initial_feedback')
            with patch.object(module, 'discover_library', discover):
                returned = page_module.ScriptsPage.save(page)
                owner_done = time.perf_counter_ns()
                shared.settle(host, app)
                done = time.perf_counter_ns()
            after_cpu, after_mem = process.cpu_times(), process.memory_info()
            if source.exists() or session.pending_move is not None: raise AssertionError('incomplete move')
            page._sync_saved_document.assert_called_once()
            if page.banner.show_message.call_args.args[:2] != ('脚本已保存。','success'):
                raise AssertionError('missing real success')
            expected = discover_library(values, studio_scripts=True)
            actual = base.describe(host.library,host.autoroute_catalog,root)
            base.equal(actual,base.describe(expected,autoroute_catalog(expected),root),'complete final index')
            output = dict(published=actual,disk=shared.disk_output(root),
                session=base.normalize(session.snapshot(),root),path=base.normalize(session.path,root),dirty=session.dirty)
            output_file = root.parent/(root.name+'-output.json')
            output_file.write_text(json.dumps(output,ensure_ascii=False),encoding='utf-8')
            row = dict(variant=variant,workload=workload,owner_ns=owner_done-start,total_ns=done-start,
                cpu_ns=int(((after_cpu.user+after_cpu.system)-(cpu.user+cpu.system))*1e9),
                rss_before=memory.rss,rss_after=after_mem.rss,peak_wset=after_mem.peak_wset,
                return_value=returned,slices=slices,feedback=feedback,
                longest_owner_slice_ns=max([owner_done-start]+[v['ns'] for v in slices]),
                commit_feedback=sum(v['committing'] for v in feedback),
                sandbox=str(root),output=str(output_file),output_sha256=base.digest(output),
                written=base.hash_files(path for path in root.rglob('*') if path.is_file()))
        base.equal(frozen,inputs()[1],'frozen source/data inputs')
        row['inputs']=frozen
        row['loaded']=base.hash_files(Path(file) for item in tuple(sys.modules.values())
            if (file:=getattr(item,'__file__',None)) and Path(file).is_file())
        (root.parent/(root.name+'-sample.json')).write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding='utf-8')
        print('REFERENCE_SAMPLE',variant,workload,'owner_ms',row['owner_ns']/1e6,
              'longest_ms',row['longest_owner_slice_ns']/1e6,'total_ms',row['total_ns']/1e6,flush=True)
    finally:
        if host is not None:
            if variant=='current' and getattr(host,'_reference_preparation',None) is not None:
                host._reference_preparation.close()
            host._library_refresh.close()
            from shiboken6 import delete
            delete(host)
        if owned: app.shutdown()


def validate_output(row):
    output = json.loads(Path(row['output']).read_text(encoding='utf-8'))
    base.equal(base.digest(output), row['output_sha256'], 'complete output digest')
    base.equal(base.hash_files(path for path in Path(row['sandbox']).rglob('*') if path.is_file()),
               row['written'], 'complete sandbox bytes')
    return output


def check_run(run):
    evidence = json.loads((Path(run)/'evidence.json').read_text(encoding='utf-8'))
    base.equal(base.hash_files(Path(path) for path in evidence['inputs']), evidence['inputs'], 'input bytes')
    samples=evidence['samples']
    for row in samples:
        base.equal(row['inputs'],evidence['inputs'],'sample frozen inputs')
        base.equal(base.hash_files(Path(path) for path in row['loaded']),row['loaded'],'loaded bytes')
        validate_output(row)
        base.equal(row['longest_owner_slice_ns'],max([row['owner_ns']]+[v['ns'] for v in row['slices']]),'slice maximum')
    for workload in evidence['workloads']:
        for variant in ('before','current'):
            rows=[row for row in samples if row['workload']==workload and row['variant']==variant]
            base.equal(len(rows),evidence['pairs'],'paired sample count')
        before=[row for row in samples if row['workload']==workload and row['variant']=='before']
        current=[row for row in samples if row['workload']==workload and row['variant']=='current']
        for old,new in zip(before,current):
            base.equal(validate_output(old),validate_output(new),'full paired fields/bytes')
    return dict(inputs=len(evidence['inputs']),samples=len(samples),
                files=sum(len(row['written']) for row in samples))


def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--pairs',type=int,default=5)
    parser.add_argument('--workloads',nargs='+',choices=WORKLOADS,default=WORKLOADS)
    args=parser.parse_args()
    run=ROOT/'.tmp/macro-reference-move'/('paired-'+str(time.time_ns()));run.mkdir(parents=True)
    _,frozen=inputs();rows=[]
    for workload in args.workloads:
        for number in range(args.pairs):
            pair=[]
            for variant in (('before','current') if number%2==0 else ('current','before')):
                root=run/f'{workload}-{number}-{variant}'
                env=os.environ.copy();env.update(MACRO_REFERENCE_VARIANT=variant,MACRO_REFERENCE_WORKLOAD=workload,
                                                MACRO_REFERENCE_SAMPLE=str(root))
                log=ROOT/'.tmp/test-logs'/f'reference-{run.name}-{workload}-{number}-{variant}.log'
                with log.open('w',encoding='utf-8') as out:
                    p=subprocess.run([sys.executable,'tests/run_headless.py',
                        'tests.test_reference_move_benchmark.ReferenceMoveSample.test_measure'],cwd=ROOT,env=env,
                        stdout=out,stderr=subprocess.STDOUT)
                if p.returncode: raise RuntimeError(f'worker failed: {log}')
                row=json.loads((run/(root.name+'-sample.json')).read_text(encoding='utf-8'))
                base.equal(row['inputs'],frozen,'sample input identity');pair.append(row);rows.append(row)
                print(workload,number,variant,row['owner_ns']/1e6,row['longest_owner_slice_ns']/1e6,flush=True)
            outputs=[json.loads(Path(row['output']).read_text(encoding='utf-8')) for row in pair]
            base.equal(outputs[0],outputs[1],'paired complete output bytes/fields')
    base.equal(frozen,inputs()[1],'final input identity')
    result=dict(pairs=args.pairs,workloads=list(args.workloads),head=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),inputs=frozen,
                samples=rows,limitations='QtCore/mocked widget hosts; no real GUI/frame timing; process CPU includes workers.')
    (run/'evidence.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('CHECK',check_run(run),flush=True)
    for workload in args.workloads:
        for variant in ('before','current'):
            items=[v for v in rows if v['workload']==workload and v['variant']==variant]
            print('MEDIAN',workload,variant,{k:statistics.median(v[k] for v in items)/1e6
                for k in ('owner_ns','longest_owner_slice_ns','total_ns','cpu_ns')})
    print('REFERENCE_EVIDENCE',run,flush=True)


if __name__=='__main__':main()
