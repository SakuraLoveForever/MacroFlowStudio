"""Service state, native directory scope, and persisted unknown results."""
import copy
import sys
import time
import threading
import unittest
from unittest.mock import patch
from tests import test_collection_client
from macroflow.services.collection_vouchers import CollectionVouchersService

class CollectionServiceTests(unittest.TestCase):
    def service(self, **options):
        client,*rest=test_collection_client.CollectionClientTests().client(**options)
        saved=[]
        service=CollectionVouchersService(warehouse=client.warehouse,client=client,persist_state=lambda state:saved.append(copy.deepcopy(state)))
        return service,rest,saved

    def wait(self, service):
        until=time.monotonic()+2
        while service.busy() and time.monotonic()<until:time.sleep(.005)
        self.assertFalse(service.busy())

    def test_refresh_and_directory_counts_match_native_tree(self):
        service,_,_=self.service(active={1,10});service.refresh()
        state=service.snapshot(directory=2)
        self.assertEqual((state['active_count'],state['total']),(2,4))
        self.assertEqual((state['scope_active'],state['scope_total']),(1,3))
        self.assertEqual(state['rows'][0][1],'1 / 2')
        self.assertEqual(state['rows'][1][1],'0 / 1')

    def test_unblocked_snapshot_skips_material_graph_and_keeps_native_statuses(self):
        service, _, _ = self.service(active={1, 10})
        service.refresh()
        with patch.object(service.client.catalog, 'dependencies', side_effect=AssertionError('unneeded material traversal')):
            self.assertEqual(service.snapshot(directory=2)['rows'], [
                ('专家', '1 / 2', '待处理'), ('猎手', '0 / 1', '待处理')])
            self.assertEqual(service.snapshot(directory=201)['rows'], [
                ('藏品1', '1 / 1', '已激活'), ('藏品2', '0 / 1', '等待材料与前阶核对')])

    def test_snapshot_recomputes_account_activation_blocking_and_catalog_changes(self):
        from macroflow.execution.collection_catalog import CollectionCatalog
        from tests.test_collection_catalog import tables
        service, _, _ = self.service(active={1, 10})
        service.refresh()
        client = service.client
        client.blocked = [dict(id='pending', account_uid=7, favorite_id=1,
                               target=[3, 101], inputs=[[3, 900, 5]])]
        state = service.snapshot(directory=2)
        self.assertEqual(state['rows'], [('专家', '1 / 2', '含待确认材料组'),
                                         ('猎手', '0 / 1', '含待确认材料组')])
        client.uid = 8
        client.active = {2}
        state = service.snapshot(directory=2)
        self.assertEqual(state['account'], 8)
        self.assertEqual((state['active_count'], state['scope_active']), (1, 1))
        self.assertEqual(state['rows'][0], ('专家', '1 / 2', '待处理'))
        data = tables()
        data['rpg_favorite']['2']['catalogId'] = 1801
        client.catalog = CollectionCatalog(data)
        state = service.snapshot(directory=2)
        self.assertEqual((state['scope_active'], state['scope_total']), (0, 2))
        self.assertEqual(state['rows'][0], ('专家', '0 / 1', '待处理'))

    def test_selected_directory_controls_actual_write_scope(self):
        service,rest,saved=self.service(stock={(3,900):10,(3,110):2})
        service.start(directory=1801,max_requests=1);self.wait(service)
        server=rest[0]
        self.assertEqual([r for r in server['requests'] if r[0]=='activeFavorite'],[('activeFavorite',[10])])
        self.assertEqual(service.snapshot()['outcome'],'completed')
        self.assertEqual(service.snapshot()['activated'],1)
        self.assertIsNone(saved[-1]['operation'])

    def test_no_materials_is_completed_without_any_mutation(self):
        service,rest,_=self.service(stock={(3,999):1})
        service.start();self.wait(service)
        self.assertEqual(service.snapshot()['outcome'],'completed')
        self.assertFalse(any(r[0] in ('activeFavorite','exchangeStorageItem') for r in rest[0]['requests']))

    def test_cancelled_run_does_not_restart_without_explicit_start(self):
        service,rest,_=self.service();service.stop();service.refresh()
        self.assertFalse(service.busy())
        self.assertFalse(any(r[0] in ('activeFavorite','exchangeStorageItem') for r in rest[0]['requests']))

    def test_f12_after_refresh_launch_before_worker_entry_is_not_cleared(self):
        service,rest,_=self.service()
        class Deferred:
            def __init__(self,**kw):self.target=kw['target']
            def start(self):pass
            def is_alive(self):return False
        service.thread_factory=Deferred
        service.request_refresh();service.stop();service.worker.target()
        self.assertEqual(rest[0]['requests'],[])

    def test_restored_service_journal_binds_injected_client_and_blocks_duplicate_write(self):
        old,rest,saved=self.service(stock={(3,900):5});client=old.client;original=client.bridge.send.side_effect
        def lost(role,name,*a,**kw):
            if name=='exchangeStorageItem':kw['before_post']();return
            return original(role,name,*a,**kw)
        client.bridge.send.side_effect=lost
        old.start(directory=2,max_requests=1);self.wait(old)
        state=saved[-1];self.assertIsNotNone(state['operation'])
        newer,server,*_=test_collection_client.CollectionClientTests().client(stock={(3,900):5})
        restored=CollectionVouchersService(warehouse=newer.warehouse,client=newer,state=state)
        restored.start(directory=2,max_requests=1);self.wait(restored)
        self.assertEqual(restored.outcome,'partial')
        self.assertEqual(len(restored.snapshot()['blocked']),1)
        self.assertFalse(any(n=='exchangeStorageItem' for n,_ in server['requests']))

    def test_unknown_ordinary_and_independent_voucher_are_preserved_across_restart(self):
        helper=test_collection_client.CollectionClientTests();c,s,*_=helper.unknown_ordinary();saved=[]
        service=CollectionVouchersService(warehouse=c.warehouse,client=c,persist_state=lambda state:saved.append(copy.deepcopy(state)))
        service.start(directory=2,max_requests=2);self.wait(service)
        self.assertEqual(service.outcome,'partial');self.assertEqual(len(saved[-1]['blocked']),1)
        newer,server,*_=helper.client(active={1},stock={(3,950):5});helper.ordinary_catalog(newer)
        restored=CollectionVouchersService(warehouse=newer.warehouse,client=newer,state=saved[-1])
        restored.start(directory=1801,max_requests=2);self.wait(restored)
        self.assertEqual(restored.outcome,'partial');self.assertEqual(len(restored.snapshot()['blocked']),1)
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in server['requests']))

    def test_unchanged_fresh_login_resolution_is_persisted_without_success_credit(self):
        helper=test_collection_client.CollectionClientTests()
        client,server,*_=helper.unknown_ordinary(); saved=[]
        service=CollectionVouchersService(warehouse=client.warehouse,client=client,
                                         persist_state=lambda state:saved.append(copy.deepcopy(state)))
        client.warehouse.inventory.login_stamp='login-two'
        service.refresh()
        self.assertEqual(service.outcome,'awaiting_restart')
        self.assertIsNone(saved[-1]['operation']); self.assertEqual(saved[-1]['blocked'],[])
        self.assertEqual((service.composed,service.activated),(0,0))
        self.assertIn('该笔未计成功',service.status); self.assertIn('再次明确开始',service.status)
        self.assertIn(client.catalog.by_id[10]['name'],service.status)
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in server['requests']))
        restored,_,_=self.service()
        restored=CollectionVouchersService(warehouse=restored.warehouse,client=restored.client,state=saved[-1])
        self.assertEqual(restored.client.pending_operations(),[])

    def test_start_resolving_old_compose_pauses_before_resuming_compose_and_activation(self):
        helper=test_collection_client.CollectionClientTests()
        client,server,*_=helper.unknown_ordinary()
        service=CollectionVouchersService(warehouse=client.warehouse,client=client,persist_state=lambda state:None)
        client.warehouse.inventory.login_stamp='login-two'
        service.start(directory=1801,max_requests=2); self.wait(service)
        self.assertEqual(service.outcome,'awaiting_restart')
        self.assertEqual((service.composed,service.activated),(0,0))
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in server['requests']))
        service.start(directory=1801,max_requests=2); self.wait(service)
        self.assertEqual((service.composed,service.activated),(1,1))
        self.assertEqual(server['active'],{10})

    def test_default_state_owner_is_an_atomic_file_independent_of_app_settings(self):
        import json,tempfile
        from pathlib import Path
        helper=test_collection_client.CollectionClientTests();client,server,*_=helper.client()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'collection-automation.json'
            service=CollectionVouchersService(warehouse=client.warehouse,client=client,state_path=path)
            service.start(directory=1801,max_requests=1);self.wait(service)
            self.assertTrue(path.exists());stored=json.loads(path.read_text('utf-8'))
            self.assertEqual(stored['activated'],1)
            newer,*_=helper.client(active={10})
            restored=CollectionVouchersService(warehouse=newer.warehouse,client=newer,state_path=path)
            self.assertEqual(restored.activated,1);self.assertEqual(restored.directory,1801)

    def test_late_persist_callback_cannot_restore_an_already_cleared_operation(self):
        service,_,saved=self.service();service.refresh()
        stale=dict(id='old',kind='compose')
        service.client.operation=None
        service._journal(stale)
        self.assertIsNone(service.state()['operation']);self.assertIsNone(saved[-1]['operation'])

    def test_readonly_refresh_reports_a_late_refusal_without_crediting_success(self):
        helper=test_collection_client.CollectionClientTests();c,s,j,done,receive,_=helper.unknown_ordinary()
        c.run(directory=1801,max_requests=1)
        service=CollectionVouchersService(warehouse=c.warehouse,client=c,persist_state=lambda state:None)
        receive('onExchangeStorageItem',[300010,-2,[],[]]);service.refresh()
        state=service.snapshot()
        self.assertEqual(state['blocked'],[]);self.assertEqual(state['composed'],0)
        self.assertEqual(state['outcome'],'error');self.assertIn('返回码 -2',state['status'])


class CollectionRealtimeLogTests(unittest.TestCase):
    service = CollectionServiceTests.service
    wait = CollectionServiceTests.wait
    def confirmed_lines(self, service):
        return [row['text'] for row in service.snapshot()['logs'] if '已确认：' in row['text']]

    def test_confirmations_include_native_path_and_time_in_operation_order(self):
        service, _, saved = self.service(stock={(3,900):5})
        with patch('macroflow.services.collection_vouchers.datetime') as clock:
            clock.now.return_value.strftime.return_value = '10:10:01'
            service.start(directory=2, max_requests=2); self.wait(service)
        self.assertEqual(self.confirmed_lines(service), [
            '[10:10:01] 合成已确认：工业区 / 专家 / 藏品1 ×1',
            '[10:10:01] 激活已确认：工业区 / 专家 / 藏品1 ×1'])
        self.assertNotIn('logs', saved[-1])
        self.assertEqual(service._operation_labels,{})

    def test_ordinary_collection_uses_its_catalog_not_selected_scope(self):
        service, _, _ = self.service()
        service.start(directory=0, max_requests=1); self.wait(service)
        self.assertIn('激活已确认：首领目录 / 藏品10 ×1', self.confirmed_lines(service)[0])

    def test_memory_log_is_bounded_copied_single_line_and_preserves_callback(self):
        service, _, _ = self.service()
        seen=[]; service.on_log=seen.append
        for index in range(505):
            service._log(f'事件{index}\r\n续行\v\f\x85\u2028\u2029末尾')
        snapshot=service.snapshot(); rows=snapshot['logs']
        self.assertEqual(len(rows),500)
        self.assertEqual([r['sequence'] for r in rows],list(range(6,506)))
        self.assertEqual(len(seen),505)
        self.assertTrue(seen[-1].startswith('[藏品大全] 事件504'))
        self.assertEqual(len(rows[-1]['text'].splitlines()),1)
        rows[-1]['text']='tampered'; rows.clear()
        self.assertEqual(len(service.snapshot()['logs']),500)
        self.assertIn('事件504',service.snapshot()['logs'][-1]['text'])

    def test_timeout_logs_same_operation_without_credit_and_late_confirm_once(self):
        service, rest, _=self.service(stock={(3,900):5})
        original=service.client.bridge.send.side_effect
        def lost(role,name,*args,**kw):
            if name=='exchangeStorageItem': kw['before_post'](); return
            return original(role,name,*args,**kw)
        service.client.bridge.send.side_effect=lost
        service.start(directory=2,max_requests=1); self.wait(service)
        self.assertEqual(self.confirmed_lines(service),[])
        self.assertEqual(service.composed,0)
        self.assertTrue(any('工业区 / 专家 / 藏品1' in r['text'] and '超时' in r['text']
                            for r in service.snapshot()['logs']))
        rest[4](3,900,-5); rest[4](3,101,1)
        rest[3]('onExchangeStorageItem',[300001,1,[],[]])
        service.client.bridge.send.side_effect=original
        service.refresh(); service.refresh()
        self.assertEqual(len(self.confirmed_lines(service)),1)
        self.assertEqual(service.composed,1)

    def test_rejection_logs_native_path_code_and_never_success(self):
        service, rest, _=self.service(); original=service.client.bridge.send.side_effect
        def reject(role,name,*args,**kw):
            if name=='activeFavorite':
                kw['before_post'](); rest[3]('callbackActiveFavorite',[-2,10]); return
            return original(role,name,*args,**kw)
        service.client.bridge.send.side_effect=reject
        service.start(directory=1801,max_requests=1); self.wait(service)
        self.assertEqual(self.confirmed_lines(service),[])
        self.assertEqual(service.activated,0)
        self.assertEqual(service._operation_labels,{})
        self.assertTrue(any('激活失败：首领目录 / 藏品10' in r['text'] and '返回码 -2' in r['text']
                            for r in service.snapshot()['logs']))

    def test_verification_and_stop_log_pending_operation_without_credit(self):
        service, rest, _=self.service(stock={(3,900):5}); original=service.client.bridge.send.side_effect
        def verify(role,name,*args,**kw):
            if name=='exchangeStorageItem':
                kw['before_post'](); rest[3]('callbackValidateSecPsw',[-102,2,'FormulaItemBase']); return
            return original(role,name,*args,**kw)
        service.client.bridge.send.side_effect=verify
        service.start(directory=2,max_requests=1); self.wait(service); service.stop()
        self.assertEqual(self.confirmed_lines(service),[])
        for text in ('二级密码','已请求停止'):
            self.assertTrue(any('工业区 / 专家 / 藏品1' in r['text'] and text in r['text']
                                for r in service.snapshot()['logs']))
        self.assertEqual((service.composed,service.activated),(0,0))

    def test_late_refusal_logs_original_path_not_new_selected_directory(self):
        helper=test_collection_client.CollectionClientTests()
        client, _, _, _, receive, _=helper.unknown_ordinary()
        client.run(directory=1801,max_requests=1)
        service=CollectionVouchersService(warehouse=client.warehouse,client=client,
            state=dict(operation=client.operation,blocked=client.blocked))
        receive('onExchangeStorageItem',[300010,-2,[],[]])
        service.refresh()
        self.assertEqual(self.confirmed_lines(service),[])
        self.assertTrue(any('首领目录 / 藏品10' in r['text'] and '返回码 -2' in r['text']
                            for r in service.snapshot()['logs']))


    def test_connection_change_keeps_original_native_path_in_failure_log(self):
        service, _, _=self.service(stock={(3,900):5})
        original=service.client.bridge.send.side_effect
        def changed(role,name,*args,**kw):
            if name=='exchangeStorageItem':
                kw['before_post']()
                service.client._catalog_injected=False
                service.client.invalidate('fixture connection replaced')
                return
            return original(role,name,*args,**kw)
        service.client.bridge.send.side_effect=changed
        service.start(directory=2,max_requests=1); self.wait(service)
        self.assertIsNone(service.client.catalog)
        self.assertEqual(self.confirmed_lines(service),[])
        self.assertTrue(any('工业区 / 专家 / 藏品1' in r['text'] and '未确认' in r['text']
                            for r in service.snapshot()['logs']))


    def test_each_independent_delayed_rejection_logs_one_result_without_repeating(self):
        helper=test_collection_client.CollectionClientTests()
        client, _, _, _, receive, _=helper.client(stock={(3,950):5,(3,900):5})
        helper.ordinary_catalog(client)
        service=CollectionVouchersService(warehouse=client.warehouse,client=client,state={})
        original=client.bridge.send.side_effect
        def lost(role,name,*args,**kwargs):
            if name=='exchangeStorageItem':
                kwargs['before_post'](); return
            return original(role,name,*args,**kwargs)
        client.bridge.send.side_effect=lost
        for directory in (1801,2):
            service.start(directory=directory,max_requests=1); self.wait(service)
        self.assertEqual(len(client.pending_operations()),2)
        receive('onExchangeStorageItem',[300010,-2,[],[]])
        receive('onExchangeStorageItem',[300001,-3,[],[]])
        service.refresh()
        failures=[row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']]
        self.assertEqual(len(failures),2)
        self.assertTrue(any('合成失败：工业区 / 专家 / 藏品1 ×1' in line and '返回码 -3' in line
                            for line in failures))
        self.assertTrue(any('合成失败：首领目录 / 藏品10 ×1' in line and '返回码 -2' in line
                            for line in failures))
        self.assertEqual((client.rejection_seq,len(client.pending_operations())),(2,0))
        self.assertEqual((service.composed,service.activated),(0,0))
        self.assertEqual(service._operation_labels,{})
        self.assertEqual(self.confirmed_lines(service),[])
        service.refresh(); service.refresh()
        self.assertEqual([row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']],failures)

    def test_immediate_rejection_is_logged_once_by_result_event(self):
        service, rest, _=self.service(); original=service.client.bridge.send.side_effect
        def reject(role,name,*args,**kwargs):
            if name=='activeFavorite':
                kwargs['before_post'](); rest[3]('callbackActiveFavorite',[-2,10]); return
            return original(role,name,*args,**kwargs)
        service.client.bridge.send.side_effect=reject
        service.start(directory=1801,max_requests=1); self.wait(service)
        failures=[row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']]
        self.assertEqual(len(failures),1)
        service.refresh()
        self.assertEqual([row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']],failures)


    def test_result_callback_owns_path_until_confirmation_or_rejection_is_published(self):
        for terminal in ('confirm','reject','restored_confirm'):
            with self.subTest(terminal=terminal):
                service, rest, _=self.service(stock={(3,900):5})
                client=service.client; original=client.bridge.send.side_effect
                def lost(role,name,*args,**kwargs):
                    if name=='exchangeStorageItem': kwargs['before_post'](); return
                    return original(role,name,*args,**kwargs)
                client.bridge.send.side_effect=lost
                service.start(directory=2,max_requests=1); self.wait(service)
                if terminal=='restored_confirm':
                    state=service.state()
                    state['operation']['unknown']=False
                    newer,*_=test_collection_client.CollectionClientTests().client(stock={(3,101):1})
                    newer.warehouse.inventory.login_stamp='fresh-restored-login'
                    service=CollectionVouchersService(warehouse=newer.warehouse,client=newer,state=state)
                    client=newer
                if terminal=='confirm':
                    rest[4](3,900,-5); rest[4](3,101,1)
                    # Fresh inventory can prove a restored dispatched intent without any ACK.
                    client.operation['unknown']=False
                    self.assertIsNone(client.operation['ack'])
                elif terminal=='reject':
                    rest[3]('onExchangeStorageItem',[300001,-3,[],[]])
                discarded=threading.Event(); resume=threading.Event(); errors=[]
                original_discard=client._discard_operation
                def discard(operation):
                    original_discard(operation)
                    discarded.set()
                    if not resume.wait(2): raise AssertionError('result publication schedule timed out')
                client._discard_operation=discard
                def refresh():
                    try: service.refresh()
                    except BaseException as exc: errors.append(exc)
                worker=threading.Thread(target=refresh)
                worker.start()
                try:
                    self.assertTrue(discarded.wait(2))
                    client._catalog_injected=False
                    client.invalidate('fixture invalidated before terminal publication')
                    service.stop()
                    self.assertEqual(client.pending_operations(),[])
                finally:
                    resume.set(); worker.join(3)
                self.assertFalse(worker.is_alive()); self.assertEqual(errors,[])
                marker='合成失败：' if terminal=='reject' else '合成已确认：'
                results=[row['text'] for row in service.snapshot()['logs'] if marker in row['text']]
                self.assertEqual(len(results),1)
                self.assertIn('工业区 / 专家 / 藏品1 ×1',results[0])
                if terminal=='reject': self.assertIn('返回码 -3',results[0])
                self.assertEqual(service.composed,0 if terminal=='reject' else 1)
                self.assertEqual(service._operation_labels,{})

    def test_cancelled_before_send_releases_path_without_waiting_for_result_callback(self):
        service, rest, _=self.service(stock={(3,900):5})
        client=service.client; original=client.bridge.send.side_effect
        def cancel(role,name,*args,**kwargs):
            if name=='exchangeStorageItem': client.stop()
            return original(role,name,*args,**kwargs)
        client.bridge.send.side_effect=cancel
        for _ in range(30):
            service.start(directory=2,max_requests=1); self.wait(service)
            self.assertEqual(client.pending_operations(),[])
            self.assertEqual(service._operation_labels,{})
        self.assertFalse(any(name=='exchangeStorageItem' for name,_ in rest[0]['requests']))
        self.assertEqual((service.composed,service.activated),(0,0))
        self.assertEqual(self.confirmed_lines(service),[])
        self.assertFalse(any('失败：' in row['text'] for row in service.snapshot()['logs']))


    def test_cancelled_after_validation_before_post_releases_path_without_callback(self):
        from macroflow.execution.adventure_bridge import SendContextChanged
        service, rest, _=self.service(stock={(3,900):5})
        client=service.client; original=client.bridge.send.side_effect
        attempted=[]
        def cancel(role,name,*args,**kwargs):
            if name=='exchangeStorageItem':
                kwargs['before_post']()
                attempted.append(client.operation['attempted'])
                raise SendContextChanged('fixture stopped after validation before posting')
            return original(role,name,*args,**kwargs)
        client.bridge.send.side_effect=cancel
        for _ in range(30):
            service.start(directory=2,max_requests=1); self.wait(service)
            self.assertEqual(client.pending_operations(),[])
            self.assertEqual(service._operation_labels,{})
        self.assertEqual(attempted,[True]*30)
        self.assertFalse(any(name=='exchangeStorageItem' for name,_ in rest[0]['requests']))
        self.assertEqual((service.composed,service.activated),(0,0))
        self.assertEqual(self.confirmed_lines(service),[])


    def test_empty_terminal_event_path_keeps_already_known_native_classification(self):
        service, rest, _=self.service(stock={(3,900):5})
        client=service.client; original=client.bridge.send.side_effect
        def lost(role,name,*args,**kwargs):
            if name=='exchangeStorageItem': kwargs['before_post'](); return
            return original(role,name,*args,**kwargs)
        client.bridge.send.side_effect=lost
        service.start(directory=2,max_requests=1); self.wait(service)
        self.assertEqual(service._operation_labels[client.operation['id']],'工业区 / 专家 / 藏品1')
        rest[3]('onExchangeStorageItem',[300001,-3,[],[]])
        client.catalog=None
        client._reject_operation(client.operation)
        failures=[row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']]
        self.assertEqual(len(failures),1)
        self.assertIn('合成失败：工业区 / 专家 / 藏品1 ×1',failures[0])
        self.assertIn('返回码 -3',failures[0])
        self.assertEqual(service._operation_labels,{})
        self.assertEqual((service.composed,service.activated),(0,0))


class CollectionOperationSnapshotTests(unittest.TestCase):
    """Schedule invalidation before event capture, not merely before publication."""
    service = CollectionServiceTests.service
    wait = CollectionServiceTests.wait

    def test_journal_snapshot_keeps_both_rejections_when_catalog_is_invalidated(self):
        helper = test_collection_client.CollectionClientTests()
        client, _, _, _, receive, _ = helper.client(stock={(3, 950): 5, (3, 900): 5})
        helper.ordinary_catalog(client)
        service = CollectionVouchersService(warehouse=client.warehouse, client=client, state={})
        original_send = client.bridge.send.side_effect
        def lost(role, name, *args, **kwargs):
            if name == 'exchangeStorageItem':
                kwargs['before_post']()
                return
            return original_send(role, name, *args, **kwargs)
        client.bridge.send.side_effect = lost
        for directory in (1801, 2):
            service.start(directory=directory, max_requests=1)
            self.wait(service)
        receive('onExchangeStorageItem', [300001, -3, [], []])
        receive('onExchangeStorageItem', [300010, -2, [], []])
        self.assertEqual(len(client.pending_operations()), 2)
        # The journal must format from its own catalog snapshot even without UI labels.
        service._operation_labels.clear()
        catalog = client.catalog
        checkpoint, invalidated, resume = threading.Event(), threading.Event(), threading.Event()
        errors = []
        trace = test_collection_client.trace_after_attribute_read(
            service._journal.__code__, 'catalog', checkpoint, resume)
        original_save = client._save
        def save():
            if threading.current_thread().name == 'fixture-journal-invalidator':
                invalidated.set()
            return original_save()
        client._save = save
        def refresh():
            sys.settrace(trace)
            try:
                service.refresh()
            except BaseException as error:
                errors.append(error)
            finally:
                sys.settrace(None)
        def invalidate():
            try:
                client.invalidate('fixture invalidated after journal read its catalog')
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=refresh)
        receiver = threading.Thread(target=invalidate, name='fixture-journal-invalidator')
        worker.start()
        try:
            self.assertTrue(checkpoint.wait(3))
            client._catalog_injected = False
            receiver.start()
            self.assertTrue(invalidated.wait(3))
            self.assertIsNone(client.catalog)
        finally:
            resume.set()
            worker.join(4)
            if receiver.ident is not None:
                receiver.join(4)
        self.assertFalse(worker.is_alive())
        self.assertFalse(receiver.is_alive())
        self.assertEqual(errors, [])
        with patch('macroflow.execution.collection_vouchers.load_catalog', return_value=catalog):
            service.refresh()
            service.refresh()
        failures = [row['text'] for row in service.snapshot()['logs'] if '失败：' in row['text']]
        self.assertEqual(len(failures), 2)
        self.assertTrue(any('工业区 / 专家 / 藏品1 ×1' in line and '返回码 -3' in line for line in failures))
        self.assertTrue(any('首领目录 / 藏品10 ×1' in line and '返回码 -2' in line for line in failures))
        self.assertEqual((client.rejection_seq, client.pending_operations()), (2, []))
        self.assertEqual((service.composed, service.activated), (0, 0))
        self.assertEqual(service._operation_labels, {})
        self.assertEqual(client._operation_paths, {})
        self.assertTrue(all(len(line.splitlines()) == 1 for line in failures))

    def test_terminal_events_keep_path_before_capture_and_after_pending_cleanup(self):
        for terminal in ('confirm', 'reject'):
            for restored in (False, True):
                for stop_at in ('before_invalidate', 'after_invalidate', 'after_discard'):
                    with self.subTest(terminal=terminal, restored=restored, stop_at=stop_at):
                        service, rest, _ = self.service(stock={(3, 900): 5})
                        client = service.client
                        original_send = client.bridge.send.side_effect
                        def lost(role, name, *args, **kwargs):
                            if name == 'exchangeStorageItem':
                                kwargs['before_post']()
                                return
                            return original_send(role, name, *args, **kwargs)
                        client.bridge.send.side_effect = lost
                        service.start(directory=2, max_requests=1)
                        self.wait(service)
                        if terminal == 'reject':
                            rest[3]('onExchangeStorageItem', [300001, -3, [], []])
                        else:
                            rest[4](3, 900, -5)
                            rest[4](3, 101, 1)
                            client.operation['unknown'] = False
                            self.assertIsNone(client.operation['ack'])
                        if restored:
                            state = service.state()
                            stock = {(3, 101): 1} if terminal == 'confirm' else {(3, 900): 5}
                            client, *_ = test_collection_client.CollectionClientTests().client(stock=stock)
                            client.warehouse.inventory.login_stamp = 'restored-login'
                            service = CollectionVouchersService(warehouse=client.warehouse, client=client, state=state)
                            self.assertEqual(service._operation_labels, {})
                        catalog = client.catalog
                        # Restored pending must bind the freshly verified candidate inside refresh.
                        client._catalog_injected = False
                        client.catalog = None
                        capturing, resume_capture = threading.Event(), threading.Event()
                        discarded, resume_publish = threading.Event(), threading.Event()
                        errors, captured = [], []
                        original_event, original_discard = client._result_event, client._discard_operation
                        def event(operation):
                            capturing.set()
                            if not resume_capture.wait(3):
                                raise AssertionError('event capture schedule timed out')
                            result = original_event(operation)
                            captured.append(copy.deepcopy(result))
                            return result
                        def discard(operation):
                            original_discard(operation)
                            discarded.set()
                            if not resume_publish.wait(3):
                                raise AssertionError('event publication schedule timed out')
                        client._result_event, client._discard_operation = event, discard
                        def refresh():
                            try:
                                service.refresh()
                            except BaseException as error:
                                errors.append(error)
                        worker = threading.Thread(target=refresh)
                        with patch('macroflow.execution.collection_vouchers.load_catalog', return_value=catalog):
                            worker.start()
                            try:
                                self.assertTrue(capturing.wait(3))
                                if stop_at == 'before_invalidate':
                                    service.stop()
                                client.invalidate('fixture invalidated before event snapshot')
                                self.assertIsNone(client.catalog)
                                if stop_at == 'after_invalidate':
                                    service.stop()
                                resume_capture.set()
                                self.assertTrue(discarded.wait(3))
                                if stop_at == 'after_discard':
                                    service.stop()
                                self.assertEqual(client.pending_operations(), [])
                                if stop_at == 'after_discard':
                                    self.assertEqual(service._operation_labels, {})
                            finally:
                                resume_capture.set()
                                resume_publish.set()
                                worker.join(4)
                            self.assertFalse(worker.is_alive())
                            self.assertEqual(errors, [])
                            self.assertEqual(captured[0]['directory_path'], '工业区 / 专家')
                            marker = '合成失败：' if terminal == 'reject' else '合成已确认：'
                            results = [row['text'] for row in service.snapshot()['logs'] if marker in row['text']]
                            self.assertEqual(len(results), 1)
                            self.assertIn('工业区 / 专家 / 藏品1 ×1', results[0])
                            if terminal == 'reject':
                                self.assertIn('返回码 -3', results[0])
                            self.assertEqual(service.composed, 0 if terminal == 'reject' else 1)
                            self.assertEqual(service._operation_labels, {})
                            self.assertEqual(client._operation_paths, {})
                            service.refresh()
                            service.refresh()
                            self.assertEqual([row['text'] for row in service.snapshot()['logs'] if marker in row['text']], results)

    def test_four_log_writers_preserve_unique_sequence_and_bound(self):
        service, _, _ = self.service()
        errors = []
        def write(worker):
            try:
                for index in range(300):
                    service._log(f'线程{worker} 事件{index}\n续行')
                    rows = service.snapshot()['logs']
                    self.assertLessEqual(len(rows), 500)
                    self.assertEqual(len({row['sequence'] for row in rows}), len(rows))
            except BaseException as error:
                errors.append(error)
        workers = [threading.Thread(target=write, args=(index,)) for index in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        rows = service.snapshot()['logs']
        self.assertEqual([row['sequence'] for row in rows], list(range(701, 1201)))
        self.assertTrue(all(len(row['text'].splitlines()) == 1 for row in rows))
