"""Independent current-only actual page-save path after a cancelled index."""
import json, shutil, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PySide6.QtCore import QCoreApplication, QTimer
from macroflow.core import storage
from macroflow.services.library import discover_library
from macroflow.services.autoroute_catalog import autoroute_catalog
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt import context
from macroflow.ui.qt.pages.scripts import ScriptsPage
from tools import benchmark_submit_refresh as driver
from tools import benchmark_submit_paths as base

class AsyncReferenceMove(unittest.TestCase):
 def test_actual_page_save_owner_feedback(self):
  root=base.ROOT/'.tmp/macro-reference-move'/('cancelled-move-'+str(time.time_ns())); root.mkdir()
  settings=driver.inputs()[0]
  app=QCoreApplication.instance(); owned=app is None
  if owned: app=QCoreApplication([])
  host=None
  try:
   with base.sandbox(root,settings) as values, patch.multiple(storage,TEMPLATE_REGIONS_PATH=root/'template_regions.json',MODULE_SETTINGS_PATH=root/'module_settings.json'):
    shutil.copy2(base.ROOT/'template_regions.json',storage.TEMPLATE_REGIONS_PATH)
    source=storage.SCRIPTS_DIR/'关卡/review_old.json'; source.parent.mkdir(parents=True,exist_ok=True)
    session=ScriptSession.new('review_old'); session.script.settings['trigger']={}
    session.add_action({'type':'delay','ms':1,'action_id':'review-delay'}); session.save(source)
    items=discover_library(values,studio_scripts=True)
    host=driver.make_host(context,values,items,autoroute_catalog(items)); host.module_objects={}; host.hotkey_bindings=[]; host.script_session=session
    workflow=WorkflowSession.new('review_A'); workflow.add_step({'kind':'script','script':storage.display_path(source),'repeats':1,'step_id':'review-step'})
    host.workflow_session=workflow; a=storage.WORKFLOWS_DIR/'review_A.json'; host.save_workflow(a)
    self.assertTrue(host.cancel_library_refresh()); driver.settle(host,app)
    self.assertFalse(host.library_refresh_running); self.assertTrue(host._library_needs_scan)
    host.workflow_session=WorkflowSession.new('current B'); session.script.name='review_renamed'
    page=SimpleNamespace(context=host,_session=lambda:session,_source_document=lambda _:False,_apply_name=lambda:None,_sync_saved_document=Mock(),banner=Mock())
    row={'worker_running_at_save':host.library_refresh_running,'full_scan_owed':host._library_needs_scan}
    start=time.perf_counter_ns()
    def feedback():
     row['callback_ms']=(time.perf_counter_ns()-start)/1e6
     row['callback_after_return']='owner_ms' in row
    QTimer.singleShot(0,feedback)
    self.assertFalse(ScriptsPage.save(page))
    self.assertTrue(host.script_save_running)
    self.assertTrue(source.exists())
    page.banner.show_message.assert_not_called()
    row['owner_ms']=(time.perf_counter_ns()-start)/1e6
    row['callbacks_before_return']=int('callback_ms' in row)
    driver.settle(host,app)
    saved=session.path
    self.assertFalse(host.script_save_running)
    self.assertLess(row['callback_ms'], row.get('total_ms', 20000))
    self.assertFalse(source.exists()); self.assertEqual(WorkflowSession.load(a).steps[0]['script'],storage.display_path(saved))
    driver.settle(host,app)
    expected=discover_library(values,studio_scripts=True)
    self.assertEqual(base.describe(host.library,host.autoroute_catalog,root),base.describe(expected,autoroute_catalog(expected),root))
    self.assertEqual(row['callbacks_before_return'],0); self.assertTrue(row['callback_after_return'])
    (root/'owner-feedback.json').write_text(json.dumps(row,indent=2),encoding='utf-8')
    print('ASYNC_ACTUAL_PAGE',json.dumps(row),'ROOT',root,flush=True)
  finally:
   if host is not None:
    host._library_refresh.close()
    from shiboken6 import delete
    delete(host)
   if owned: app.shutdown()


class PreparationLifecycle(unittest.TestCase):
 def setUp(self):
  from tempfile import TemporaryDirectory
  from PySide6.QtCore import Qt
  from macroflow.services.script_reference_prepare import ReferencePreparation
  self.folder=self.enterContext(TemporaryDirectory(dir='.tmp/macro-reference-move'))
  root=self.root=Path(self.folder).resolve()
  self.enterContext(patch.multiple(storage,BASE_DIR=root,SCRIPTS_DIR=root/'scripts',WORKFLOWS_DIR=root/'workflows',
   IMAGES_DIR=root/'images',SETTINGS_PATH=root/'app_settings.json',OVERWRITTEN_BACKUPS_DIR=root/'backups',
   TEMPLATE_REGIONS_PATH=root/'modules.json',MODULE_SETTINGS_PATH=root/'module_settings.json'))
  self.app=QCoreApplication.instance();self.owned=self.app is None
  if self.owned:self.app=QCoreApplication([])
  self.source=storage.SCRIPTS_DIR/'关卡/old.json';self.source.parent.mkdir(parents=True)
  self.session=ScriptSession.new('old');self.session.save(self.source)
  self.host=driver.make_host(context,{},discover_library({},studio_scripts=True),())
  self.host.module_objects={};self.host.hotkey_bindings=[];self.host._script_editor_windows=[]
  self.host.script_session=self.session;self.jobs=[]
  class Deferred:
   def __init__(worker,*,target,**kw):self.jobs.append(target)
   def start(worker):pass
  service=self.host._reference_preparation=ReferencePreparation(self.host._referencePrepared.emit,thread_factory=Deferred)
  self.host._referencePrepared.connect(self.host._finish_reference_preparation,Qt.ConnectionType.QueuedConnection)
  self.host._referenceCommitStep.connect(self.host._commit_reference_step,Qt.ConnectionType.QueuedConnection)
  self.host.destroyed.connect(service.close)
  self.session.script.name='renamed';self.completed=Mock();self.failed=Mock()
 def tearDown(self):
  from shiboken6 import delete,isValid
  if isValid(self.host):
   self.host._reference_preparation.close();self.host._library_refresh.close();delete(self.host)
  if self.owned:self.app.shutdown()
 def request(self,**kw):
  return self.host.request_save_script(completed=self.completed,failed=self.failed,**kw)
 def finish(self):
  self.jobs.pop(0)();driver.settle(self.host,self.app)
 def test_cancel_and_duplicate_have_no_write_or_success(self):
  self.assertIsNone(self.request());other=Mock()
  self.assertFalse(self.host.request_save_script(completed=Mock(),failed=other))
  other.assert_not_called();self.assertTrue(self.host.cancel_library_refresh())
  self.assertTrue(self.host.library_refresh_cancelling);self.finish()
  self.completed.assert_not_called();self.failed.assert_not_called();self.assertTrue(self.source.exists())
  self.assertEqual(self.session.path,self.source)
 def test_changed_session_terminates_without_retry(self):
  self.request();self.session.script.name='edited while pending';self.finish()
  self.completed.assert_not_called();self.failed.assert_called_once();self.assertFalse(self.jobs)
  self.assertTrue(self.source.exists());self.assertEqual(self.session.path,self.source)
 def test_library_generation_change_terminates(self):
  self.request();self.host._invalidate_library_refresh();self.finish()
  self.completed.assert_not_called();self.failed.assert_called_once();self.assertTrue(self.source.exists())
 def test_dead_receiver_has_no_commit_or_callback(self):
  from PySide6.QtCore import QObject
  from shiboken6 import delete
  receiver=QObject();self.request(receiver=receiver);delete(receiver);self.finish()
  self.completed.assert_not_called();self.failed.assert_not_called();self.assertTrue(self.source.exists())
 def test_closed_context_has_no_callback(self):
  self.request();self.host._reference_preparation.close();self.jobs.pop(0)();self.app.processEvents()
  self.completed.assert_not_called();self.failed.assert_not_called();self.assertTrue(self.source.exists())
 def test_preparation_error_retains_original_partial_save_semantics(self):
  with patch('macroflow.services.script_reference_prepare.prepare_reference_remap',side_effect=OSError('fixture read failure')):
   self.request();self.finish()
  self.completed.assert_not_called();self.failed.assert_called_once()
  self.assertIn('已保存到新位置',str(self.failed.call_args.args[0]))
  self.assertTrue(self.source.exists());self.assertTrue(self.session.path.exists())
  self.assertNotEqual(self.session.path,self.source);self.assertIsNotNone(self.session.pending_move)
 def test_execution_is_refused_while_preparing(self):
  self.request();status=Mock();self.host.statusChanged.connect(status)
  self.assertFalse(self.host.start_script());self.assertFalse(self.host.start_workflow())
  self.assertFalse(self.host.run_referenced_script(self.source,1))
  self.assertEqual(status.call_count,3);self.host.cancel_library_refresh();self.finish()
 def test_source_property_pending_does_not_rollback_requested_buffer(self):
  from macroflow.ui.qt.script_editor_window import ScriptEditorWindow
  buffer=SimpleNamespace(text='before')
  editor=SimpleNamespace(context=SimpleNamespace(reject_script_reference_commit=lambda:False, reject_pending_script_save=lambda:False),
   session=SimpleNamespace(source_buffer=buffer),python_editor=Mock(),save=Mock(return_value=None))
  with patch('macroflow.ui.qt.script_editor_window.update_script_properties',return_value='requested'):
   self.assertFalse(ScriptEditorWindow._apply_properties(editor,{}))
  self.assertEqual(buffer.text,'requested')

 def test_pending_move_then_new_dirty_move_finishes_both(self):
  from threading import Thread
  first=self.source.with_name('first.json')
  self.session.script.name='first';self.session.save(first)
  self.session.pending_move=(self.source,first)
  self.session.checkpoint();self.session.script.name='second'
  workflow=WorkflowSession.new('refers to original')
  workflow.add_step({'kind':'script','script':str(self.source),'repeats':1,'step_id':'two-moves'})
  path=storage.WORKFLOWS_DIR/'two.json';workflow.save(path)
  self.host.library=discover_library({},studio_scripts=True)
  self.request();self.host._reference_preparation.thread_factory=Thread;self.finish()
  self.failed.assert_not_called();self.completed.assert_called_once_with(self.session.path)
  self.assertIsNone(self.session.pending_move)
  self.assertFalse(self.source.exists());self.assertFalse(first.exists())
  self.assertEqual(WorkflowSession.load(path).steps[0]['script'],storage.display_path(self.session.path))

 def test_source_sync_category_is_frozen_before_selecting_target(self):
  workflow=WorkflowSession.new('category reference')
  workflow.add_step({'kind':'script','script':str(self.source),'repeats':1,'step_id':'category-ref'})
  path=storage.WORKFLOWS_DIR/'category.json';workflow.save(path)
  self.session.source_buffer.text += '\n# changed buffer\n'
  original=ScriptSession.synchronize_source
  def synchronize(session):
   plan=original(session);session.script.settings['category']='challenge';return plan
  with patch.object(ScriptSession,'synchronize_source',synchronize):
   self.request();self.finish()
  self.failed.assert_not_called();self.completed.assert_called_once_with(self.session.path)
  self.assertEqual(storage.script_category_from_dir(self.session.path,{}),'challenge')
  self.assertEqual(WorkflowSession.load(path).steps[0]['script'],storage.display_path(self.session.path))
  self.assertIsNone(self.session.pending_move)

 def test_commit_slices_reject_conflicting_entrypoints_and_keep_event_feedback(self):
  from PySide6.QtCore import Qt
  from macroflow.ui.qt.app import MainWindow
  from macroflow.ui.qt.runner import RunnerWindow
  from macroflow.ui.qt.pages.settings import SettingsPage
  from macroflow.ui.qt.pages.workflows import WorkflowsPage
  from macroflow.ui.qt.script_editor_window import ScriptEditorWindow
  self.host.playback.running=False
  for index in range(4):
   path=storage.WORKFLOWS_DIR/f'ref-{index}.json';path.parent.mkdir(parents=True,exist_ok=True)
   path.write_text(json.dumps({'steps':[{'kind':'script','script':storage.display_path(self.source)}]}),encoding='utf-8')
  service=self.host._reference_preparation
  feedback=[];calls=[]
  original=self.host._commit_reference_step
  def step():
   self.assertTrue(self.host.script_save_committing)
   if not calls:
    self.assertFalse(self.host.cancel_library_refresh())
    self.assertTrue(self.host.library_refresh_cancelling)
    with self.assertRaises(ValueError):self.host.save_script()
    with self.assertRaises(ValueError):self.host.save_workflow()
    with patch('macroflow.ui.qt.pages.scripts.QFileDialog.getOpenFileName') as choose:
     ScriptsPage.import_bundle(SimpleNamespace(context=self.host))
     choose.assert_not_called()
    with patch('macroflow.ui.qt.pages.workflows.QFileDialog.getOpenFileName') as choose:
     WorkflowsPage.import_bundle(SimpleNamespace(context=self.host))
     choose.assert_not_called()
    with patch('macroflow.ui.qt.runner.QFileDialog.getOpenFileName') as choose:
     RunnerWindow.import_bundle(SimpleNamespace(context=self.host))
     choose.assert_not_called()
    with patch('macroflow.ui.qt.pages.settings.ScriptDirectoriesDialog') as dialog:
     SettingsPage._configure_script_directories(SimpleNamespace(context=self.host));dialog.assert_not_called()
    self.assertFalse(ScriptEditorWindow.confirm_close(SimpleNamespace(context=self.host)))
    self.assertIsNone(ScriptEditorWindow._apply_properties(SimpleNamespace(context=self.host),{}))
    self.assertFalse(ScriptsPage._confirm_discard(SimpleNamespace(context=self.host)))
    self.assertFalse(ScriptsPage.export_bundle(SimpleNamespace(context=self.host)))
    for window in (MainWindow,RunnerWindow):
     event=Mock();window.closeEvent(SimpleNamespace(context=self.host),event)
     event.ignore.assert_called_once();event.accept.assert_not_called()
   calls.append(True);original()
   QTimer.singleShot(0,lambda:feedback.append(self.host.script_save_committing))
  self.host._referenceCommitStep.disconnect(self.host._commit_reference_step)
  self.host._referenceCommitStep.connect(step,Qt.ConnectionType.QueuedConnection)
  self.request();self.finish()
  self.failed.assert_not_called();self.completed.assert_called_once()
  self.assertGreater(len(calls),4);self.assertGreater(sum(feedback),0)
  self.assertFalse(self.host.script_save_committing);self.assertFalse(self.host.script_save_running)

 def test_pending_page_navigation_export_and_external_edit_do_not_continue(self):
  from macroflow.ui.qt.script_editor_window import ScriptEditorWindow
  self.host.playback.running=False;self.request()
  page=SimpleNamespace(context=self.host,_session=lambda:self.session,_closed_stack=[],banner=Mock())
  page._confirm_discard=lambda:ScriptsPage._confirm_discard(page)
  with patch('macroflow.ui.qt.pages.scripts.QMessageBox.question') as question:
   ScriptsPage.close_script(page)
   self.assertFalse(ScriptsPage.open_path(page,self.source))
   self.assertFalse(ScriptsPage.export_bundle(page))
   question.assert_not_called()
  self.assertIs(self.host.script_session,self.session);self.assertEqual(page._closed_stack,[])
  editor=SimpleNamespace(context=self.host,session=self.session,banner=Mock())
  with patch('macroflow.execution.python_editor.open_python_editor') as open_editor:
   ScriptEditorWindow.open_in_code(editor);open_editor.assert_not_called()
  self.host.cancel_library_refresh();self.finish()

 def test_validation_failure_keeps_prior_required_full_rebuild(self):
  jobs=[]
  class IndexThread:
   def __init__(worker,*,target,**kw):jobs.append(target)
   def start(worker):pass
  self.host._library_refresh.thread_factory=IndexThread
  self.host.refresh_library()
  self.session.script.actions=[{'type':'invalid-action-fixture','action_id':'bad'}]
  self.request();self.jobs.pop(0)();self.app.processEvents()
  self.completed.assert_not_called();self.failed.assert_called_once()
  self.assertIsNotNone(self.host._library_refresh._pending)
  jobs.pop(0)();self.app.processEvents()
  self.assertTrue(jobs);jobs.pop(0)();driver.settle(self.host,self.app)
  self.assertFalse(self.host._library_needs_scan)

 def test_nested_import_selection_cannot_enter_commit_transaction(self):
  from macroflow.ui.qt.pages import scripts,workflows
  from macroflow.ui.qt import runner
  from PySide6.QtWidgets import QDialog
  from macroflow.ui.qt.pages import settings
  self.host.playback.running=False
  service=self.host._reference_preparation
  def chosen(*args,**kwargs):
   service.committing=True;return 'fixture.zip',''
  for module,cls,page in [
   (scripts,ScriptsPage,SimpleNamespace(context=self.host,_session=lambda:None)),
   (workflows,workflows.WorkflowsPage,SimpleNamespace(context=self.host,_can_edit=lambda:True,session=None)),
   (runner,runner.RunnerWindow,SimpleNamespace(context=self.host))]:
   service.committing=False
   with patch.object(module.QFileDialog,'getOpenFileName',side_effect=chosen),patch.object(module,'import_bundle') as write:
    cls.import_bundle(page);write.assert_not_called()
  service.committing=False
  dialog=Mock()
  def accepted():service.committing=True;return QDialog.Accepted
  dialog.exec.side_effect=accepted
  with patch.object(settings,'ScriptDirectoriesDialog',return_value=dialog):
   settings.SettingsPage._configure_script_directories(SimpleNamespace(context=self.host))
  dialog.values.assert_not_called();service.committing=False
 def test_module_document_batches_guard_commit_and_invalidate_preparation(self):
  from macroflow.ui.qt.pages.modules import ModulesPage,ModuleReferencesDialog
  service=self.host._reference_preparation
  self.host.module_objects={'k':{'name':'Module','category':'switch'}}
  service.committing=True
  with patch('macroflow.ui.qt.pages.modules.module_library.remove_module_references') as remove:
   ModuleReferencesDialog._delete(SimpleNamespace(context=self.host),[{'path':str(self.source)}])
   remove.assert_not_called()
  for method in (ModulesPage._batch_add,ModulesPage._batch_remove):
   method(SimpleNamespace(context=self.host))
  service.committing=False;self.request();generation=service.generation
  page=SimpleNamespace(context=self.host,_current_key=lambda:'k',_pick_scripts=lambda *_a,**_k:[self.source],banner=Mock())
  def write(*args):
   self.assertGreater(service.generation,generation)
   return 1,[],[]
  with patch('macroflow.ui.qt.pages.modules.module_library.prepend_module_to_scripts',side_effect=write):
   ModulesPage._batch_add(page)
  self.finish();self.failed.assert_called_once();self.completed.assert_not_called()

 def test_original_business_disabled_state_survives_commit_completion(self):
  from tests.test_macro_console_shell import ShellIntegrationTests
  fixture=ShellIntegrationTests();fixture.setUp();window=fixture.window
  window.context.playback.running=True
  window.context.script_save_committing=True
  window.context.script_save_running=True
  window.context.library_refresh_running=True
  window.context.library_refresh_cancelling=True
  window._update_controls()
  window.scripts_page.setEnabled.assert_called_with(False)
  window.context.script_save_committing=False
  window.context.script_save_running=False
  window.context.library_refresh_cancelling=False
  window._update_controls()
  window.scripts_page.setEnabled.assert_called_with(True)
  window.script_save_button.setEnabled.assert_called_with(False)
  window.task_run_button.setEnabled.assert_called_with(False)

 def test_closed_preparation_rejects_new_request_without_pending_or_callbacks(self):
  self.host._reference_preparation.close()
  self.assertIs(self.request(),False)
  self.assertFalse(self.jobs);self.failed.assert_not_called();self.completed.assert_not_called()

 def test_close_retry_after_real_save_completion_preserves_saved_document(self):
  self.host.playback.running=False;self.host.log=Mock()
  page=SimpleNamespace(context=self.host,_session=lambda:self.host.script_session,_closed_stack=[],
   _show_session=Mock(),_update_undo_open=Mock(),banner=Mock())
  page._confirm_discard=lambda:ScriptsPage._confirm_discard(page)
  self.request();ScriptsPage.close_script(page)
  self.assertIs(self.host.script_session,self.session)
  self.finish();self.failed.assert_not_called()
  saved=self.session.path;self.assertTrue(saved.exists())
  ScriptsPage.close_script(page)
  self.assertIsNone(self.host.script_session)
  self.assertEqual(page._closed_stack,[self.session]);self.assertTrue(saved.exists())


class RecordingSaveGuards(unittest.TestCase):
 setUp = PreparationLifecycle.setUp
 tearDown = PreparationLifecycle.tearDown
 request = PreparationLifecycle.request
 finish = PreparationLifecycle.finish
 def configure_recording(self):
  from unittest.mock import PropertyMock
  h=self.host
  h.playback.running=False;h.hotkey_playback=Mock(running=False)
  h.recording=SimpleNamespace(running=False,start=Mock())
  h._recording_mode='auto';h._recording_timer=Mock();h._sound=Mock();h._append_log=Mock()
  h._hotkey_pressed=set();h._capture_coordinate_hotkey=Mock(return_value=False)
  h.stop_recording=Mock();h.toggle_pause=Mock()
  for name,value in [('bound_hwnd',None),('hotkey_filter_vks',set())]:
   self.enterContext(patch.object(type(h),name,new_callable=PropertyMock,return_value=value))
  self.enterContext(patch.object(context.AppContext,'_rift_owns_input',return_value=False))
  for name,value in [('get_monitor_rect_for_window',(0,0,100,100)),('force_english_input',True),('get_foreground_window_info',None)]:
   self.enterContext(patch.object(context,name,return_value=value))
 def check_starts_rejected(self):
  h=self.host;before=self.session.snapshot()
  for route in ('start','toggle','F8','focus_F8'):
   with self.subTest(route=route):
    h._hotkey_pressed.clear()
    if route=='start': self.assertFalse(h.start_recording())
    elif route=='toggle':self.assertFalse(h.toggle_recording())
    elif route=='F8':h._on_hotkey_pressed(context.VK_F8)
    else:h._on_focus_hotkey(context.VK_F8)
    h.recording.start.assert_not_called()
    self.assertEqual(self.session.snapshot(),before)
    h._recording_timer.start.assert_not_called()
    h._sound.assert_not_called()
 def test_prepare_rejects_recording_start_from_all_real_routes(self):
  self.configure_recording();self.request();self.check_starts_rejected()
  self.assertTrue(self.host.cancel_library_refresh());self.finish()
 def test_queued_commit_rejects_recording_start_from_all_real_routes(self):
  from PySide6.QtCore import Qt
  self.configure_recording();h=self.host;original=h._commit_reference_step;observed=[]
  def step():
   if not observed:
    self.assertTrue(h.script_save_committing);self.check_starts_rejected();observed.append(True)
   original()
  h._referenceCommitStep.disconnect(h._commit_reference_step)
  h._referenceCommitStep.connect(step,Qt.ConnectionType.QueuedConnection)
  self.request();self.finish();self.assertEqual(observed,[True]);self.completed.assert_called_once()
 def test_existing_recording_stop_routes_remain_available_during_save(self):
  self.configure_recording();self.request();h=self.host;h.recording.running=True
  for route in ('toggle','F8','focus_F8'):
   h._hotkey_pressed.clear()
   if route=='toggle':self.assertFalse(h.toggle_recording())
   elif route=='F8':h._on_hotkey_pressed(context.VK_F8)
   else:h._on_focus_hotkey(context.VK_F8)
  self.assertEqual(h.stop_recording.call_count,3)
  h.recording.start.assert_not_called()
  self.assertTrue(h.cancel_library_refresh());self.finish()
