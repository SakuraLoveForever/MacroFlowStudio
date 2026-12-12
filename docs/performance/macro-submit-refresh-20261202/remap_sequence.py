"""One controlled real save-A/switch-B/move sequence per variant; no GUI."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import json, os, time, unittest, shutil, hashlib
from PySide6.QtCore import QCoreApplication
from macroflow.core import storage
from macroflow.services.library import discover_library
from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt import context
from tools import benchmark_submit_refresh as driver
from tools import benchmark_submit_paths as base

class RemapSequence(unittest.TestCase):
    def test_real_sequence(self):
        settings, frozen = driver.inputs()
        frozen[str(Path(__file__).resolve())] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        run = base.ROOT / '.tmp/macro-submit-refresh' / ('remap-' + str(time.time_ns()))
        run.mkdir(parents=True)
        app = QCoreApplication.instance()
        owned = app is None
        if owned: app = QCoreApplication([])
        reports=[]
        try:
            for variant,module in [('before',driver.before_module()),('current',context)]:
                root=run/variant
                root.mkdir()
                with base.sandbox(root,settings) as values, patch.multiple(storage,
                    TEMPLATE_REGIONS_PATH=root/'template_regions.json', MODULE_SETTINGS_PATH=root/'module_settings.json'):
                    shutil.copy2(base.ROOT/'template_regions.json',storage.TEMPLATE_REGIONS_PATH)
                    source=storage.SCRIPTS_DIR/'关卡/submit_sequence_old.json'
                    source.parent.mkdir(parents=True,exist_ok=True)
                    session=ScriptSession.new('submit_sequence_old')
                    session.script.settings['trigger']={}
                    session.add_action({'type':'delay','ms':1,'action_id':'submit-sequence-action'})
                    session.save(source)
                    items=discover_library(values,studio_scripts=True)
                    catalog=autoroute_catalog(items)
                    host=driver.make_host(module,values,items,catalog)
                    host.module_objects={}; host.hotkey_bindings=[]
                    host.script_session=session
                    stages=base.Stages()
                    entered,release=Event(),Event()
                    def load(settings,**options):
                        if not entered.is_set():
                            entered.set()
                            if not release.wait(15): raise AssertionError('controlled interleaving deadline')
                        return discover_library(settings,**options)
                    if variant=='current': host._library_refresh.loader=load
                    host._remap_moved_script=stages.wrap('remap',host._remap_moved_script)
                    workflow=WorkflowSession.new('submit_sequence_A')
                    workflow.add_step({'kind':'script','script':storage.display_path(source),'repeats':1,'step_id':'submit-sequence-A-step'})
                    host.workflow_session=workflow
                    a=storage.WORKFLOWS_DIR/'submit_sequence_A.json'
                    start=time.perf_counter_ns()
                    try:
                        host.save_workflow(a)
                        workflow_return=time.perf_counter_ns()
                        if variant=='current': self.assertTrue(entered.wait(3))
                        host.workflow_session=WorkflowSession.new('unsaved current B')
                        session.script.name='submit_sequence_renamed'
                        move_start=time.perf_counter_ns()
                        with patch.object(module,'discover_library',stages.wrap('owner_discover',discover_library)):
                            saved=host.save_script()
                        move_return=time.perf_counter_ns()
                        self.assertFalse(source.exists())
                        self.assertEqual(WorkflowSession.load(a).steps[0]['script'],storage.display_path(saved))
                        release.set()
                        driver.settle(host,app)
                        done=time.perf_counter_ns()
                        expected=base.describe(discover_library(values,studio_scripts=True),autoroute_catalog(discover_library(values,studio_scripts=True)),root)
                        actual=base.describe(host.library,host.autoroute_catalog,root)
                        self.assertEqual(expected,actual)
                        output=dict(published=actual,disk=driver.disk_output(root))
                        file=run/(variant+'-output.json')
                        file.write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
                        reports.append(dict(variant=variant,workflow_owner_ns=workflow_return-start,
                            move_owner_ns=move_return-move_start,sequence_owner_ns=move_return-start,
                            sequence_total_ns=done-start,stages=dict(stages.rows),output=str(file),
                            output_sha256=base.digest(output),written=base.hash_files(p for p in root.rglob('*') if p.is_file())))
                    finally:
                        release.set(); host._library_refresh.close()
                        from shiboken6 import delete
                        delete(host)
            self.assertEqual(reports[0]['output_sha256'],reports[1]['output_sha256'])
            current=driver.inputs()[1]
            current[str(Path(__file__).resolve())]=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            self.assertEqual(frozen,current)
            result=dict(head=os.popen('git rev-parse HEAD').read().strip(),inputs=frozen,samples=reports,
                note='One controlled sequence per variant, not five pairs or an application benchmark; current first worker is gated until owner move returns to force the real pending-index interleaving.')
            (run/'evidence.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            print('REMAP_EVIDENCE',run,flush=True)
        finally:
            if owned: app.shutdown()
