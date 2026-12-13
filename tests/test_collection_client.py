"""Collection execution uses fake bridge and confirmed, live warehouse only."""
import copy
import dis
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st
from macroflow.execution.collection_vouchers import CollectionVouchersClient
from macroflow.execution.collection_catalog import CollectionCatalog
from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.warehouse_protocol import WarehouseInventory
from tests.test_collection_catalog import tables
from macroflow.execution import collection_vouchers as collection_module


class CatalogPublicationProperties(unittest.TestCase):
    @settings(max_examples=50, deadline=None)
    @example(stage='stop_return', amount=5, stock=5)
    @given(stage=st.sampled_from(('stable', 'stop_before', 'stop_enter', 'stop_return',
                                 'login', 'connection')),
           amount=st.integers(1, 20), stock=st.integers(1, 100))
    def test_81735f4e_reload_publishes_only_in_live_uncancelled_context(self, stage, amount, stock):
        client, server, *_ = CollectionClientTests().client(stock={(3, 900): stock})
        rows = tables()
        rows['storage_exchange']['1']['inputItems'][0]['amount'] = amount
        candidate = CollectionCatalog(rows)
        client.catalog = None
        calls = []

        # Both historical and current APIs accept this declared optional keyword.
        def load(*, pid, stopped=None):
            calls.append((pid, stopped))
            if stage == 'stop_enter':
                client.stop()
            elif stage == 'login':
                client.warehouse.inventory.login_stamp = 'replacement-login'
                client.warehouse.inventory.revision += 1
            elif stage == 'connection':
                client.bridge.session = object()
            if stage == 'stop_return':
                client.stop()
            return candidate

        if stage == 'stop_before':
            client.stop()
        error = None
        with (patch.object(collection_module, 'load_catalog', side_effect=load),
              patch.object(collection_module, 'lobby_pid', side_effect=AssertionError('host discovery')),
              patch.object(client, 'bridge_factory', side_effect=AssertionError('real bridge'))):
            try:
                client.refresh()
            except (InterruptedError, SendContextChanged) as caught:
                error = caught
        expected_error = (None if stage == 'stable' else
                          SendContextChanged if stage in ('login', 'connection') else InterruptedError)
        self.assertEqual((type(error) if error else None, client.ready, client.catalog is candidate),
                         (expected_error, stage == 'stable', stage == 'stable'))
        if stage != 'stable':
            self.assertIsNone(client.catalog)
        self.assertEqual(len(calls), 0 if stage == 'stop_before' else 1)
        if calls:
            self.assertEqual(calls, [(123, client.stopped)])
        if stage == 'stop_before':
            self.assertEqual(server['requests'], [])
        self.assertFalse(any(name in ('activeFavorite', 'exchangeStorageItem')
                             for name, _params in server['requests']))

    @settings(max_examples=30, deadline=None)
    @given(cancel=st.booleans(), stock=st.integers(1, 100))
    def test_81735f4e_injected_catalog_never_loads_and_stop_beats_ready(self, cancel, stock):
        client, server, *_ = CollectionClientTests().client(stock={(3, 900): stock})
        candidate = client.catalog
        send = client.bridge.send.side_effect

        def reply(role, name, *args, **kwargs):
            result = send(role, name, *args, **kwargs)
            if cancel and name == 'getFavoriteBean':
                client.stop()
            return result

        client.bridge.send.side_effect = reply
        with (patch.object(collection_module, 'load_catalog', side_effect=AssertionError('injected reload')),
              patch.object(collection_module, 'lobby_pid', side_effect=AssertionError('host discovery'))):
            if cancel:
                with self.assertRaises(InterruptedError):
                    client.refresh()
            else:
                client.refresh()
        self.assertIs(client.catalog, candidate)
        self.assertEqual(client.ready, not cancel)
        self.assertFalse(any(name in ('activeFavorite', 'exchangeStorageItem')
                             for name, _params in server['requests']))


def trace_after_attribute_read(code, attribute, checkpoint, resume):
    """Pause after the first value is loaded, independent of later read count."""
    instructions = list(dis.get_instructions(code))
    index = next(index for index, instruction in enumerate(instructions)
                 if instruction.opname == 'LOAD_ATTR' and instruction.argval == attribute)
    after_read = instructions[index + 1].offset
    def trace(frame, event, arg):
        if frame.f_code is code:
            frame.f_trace_opcodes = True
            if event == 'opcode' and frame.f_lasti == after_read and not checkpoint.is_set():
                checkpoint.set()
                if not resume.wait(3):
                    raise AssertionError('attribute snapshot schedule timed out')
        return trace
    return trace

class CollectionClientTests(unittest.TestCase):
    def client(self, *, active=(), stock=None, pending=None):
        inv=WarehouseInventory();inv.load([], 'fixture',account_uid=7)
        inv.live=True;inv.login_stamp='login-one';inv.full_login_serial=1
        stock=stock or {(3,900):50,(3,110):2}
        inv.items={str(i):dict(id=str(i),type=k[0],tid=k[1],amount=v) for i,(k,v) in enumerate(stock.items(),1)}
        source=SimpleNamespace(session=object(),pid=123,socket='sock',_socket_verified=True,lock=threading.RLock())
        warehouse=SimpleNamespace(inventory=inv,bridge=source,busy=lambda:inv.busy)
        journals=[];confirmed=[]
        client=CollectionVouchersClient(warehouse,catalog=CollectionCatalog(tables()),timeout=.003,operation=pending,
            persist_operation=lambda op:journals.append(copy.deepcopy(op)),on_confirm=lambda op:confirmed.append(copy.deepcopy(op)))
        client.bridge=SimpleNamespace(session=object(),pid=123,master_socket='sock',socket_tokens={'sock':4},lock=threading.RLock(),send=Mock(),close=Mock())
        server={'active':set(active),'requests':[]}
        def receive(name,values):client.receive({'functionName':name,'parameters':values})
        def stock_change(kind,tid,delta):
            row=next((r for r in inv.items.values() if (r['type'],r['tid'])==(kind,tid)),None)
            if row is None:
                row=dict(id=str(len(inv.items)+1),type=kind,tid=tid,amount=0);inv.items[row['id']]=row
            row['amount']+=delta;inv.update_seq+=1
        def send(role,name,params,stopped,**kw):
            if kw.get('before_post'):kw['before_post']()
            server['requests'].append((name,params))
            if name=='syncServerTime':receive('callBackSyncServerTime',[1800000000000,0])
            elif name=='getClientRpgUserInfo':receive('callbackGetClientRpgUserInfo',[{'rpgBean':{'uid':7}}])
            elif name=='getFavoriteBean':receive('callbackGetFavoriteBean',[dict(activedFavoriteList=list(server['active']),activatedTempFavoriteList=[])])
            elif name=='exchangeStorageItem':
                row=next(r for r in client.catalog.favorites if r['recipe'] and r['recipe']['id']==params[0])
                for kind,tid,n in row['recipe']['inputs']:stock_change(kind,tid,-n)
                stock_change(row['type'],row['tid'],row['recipe']['output'])
                receive('onExchangeStorageItem',[params[0],1,[],[]])
            elif name=='activeFavorite':
                row=client.catalog.by_id[params[0]];stock_change(3,row['activation_tid'],-row['required']);server['active'].add(params[0]);receive('callbackActiveFavorite',[1,params[0]])
        client.bridge.send.side_effect=send
        return client,server,journals,confirmed,receive,stock_change

    def test_compose_then_activate_then_next_low_tier(self):
        c,s,j,done,_,_=self.client(stock={(3,900):10})
        self.assertEqual(c.run(directory=2,max_requests=4),4)
        writes=[r for r in s['requests'] if r[0] in ('exchangeStorageItem','activeFavorite')]
        self.assertEqual(writes,[('exchangeStorageItem',[300001,1,'']),('activeFavorite',[1]),('exchangeStorageItem',[300002,1,'']),('activeFavorite',[2])])
        self.assertEqual(s['active'],{1,2});self.assertEqual(len(done),4);self.assertIsNone(c.operation)
        self.assertTrue(any(op and op.get('attempted') for op in j))

    def test_existing_regular_collection_activates_with_ability_quantity(self):
        c,s,*_=self.client();self.assertEqual(c.run(classification=1,max_requests=1),1)
        self.assertIn(('activeFavorite',[10]),s['requests'])

    def test_cache_is_not_live_and_does_not_authorize_writes(self):
        c,s,*_=self.client();c.warehouse.inventory.live=False
        with self.assertRaisesRegex(RuntimeError,'实时'):c.run(max_requests=1)
        self.assertFalse(any(n in ('activeFavorite','exchangeStorageItem') for n,_ in s['requests']))

    def test_timeout_keeps_journal_and_read_refresh_does_not_repeat(self):
        c,s,j,done,receive,_=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        c.bridge.send.side_effect=lambda role,name,*a,**kw: None if name=='exchangeStorageItem' else original(role,name,*a,**kw)
        with self.assertRaises(TimeoutError):c.run(directory=2,max_requests=1)
        self.assertIsNotNone(c.operation);self.assertFalse(done)
        c.bridge.send.side_effect=original;c.refresh()
        self.assertIsNotNone(c.operation)
        self.assertEqual(c.run(directory=2,max_requests=1),0)
        self.assertEqual(len(c.blocked),1)

    def test_late_matching_ack_and_stock_reconcile_exactly_once(self):
        c,s,j,done,receive,change=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        def lost(role,name,*a,**kw):
            if name=='exchangeStorageItem':
                kw['before_post']();return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=lost
        with self.assertRaises(TimeoutError):c.run(directory=2,max_requests=1)
        change(3,900,-5);change(3,101,1);receive('onExchangeStorageItem',[300001,1,[],[]]);c.bridge.send.side_effect=original
        c.refresh();c.refresh()
        self.assertIsNone(c.operation);self.assertEqual(len(done),1)

    def test_wrong_id_never_confirms_a_mutation(self):
        c,s,j,done,receive,_=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        def wrong(role,name,*a,**kw):
            if name=='exchangeStorageItem':
                kw['before_post']();receive('onExchangeStorageItem',[999,1,[],[]]);return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=wrong
        with self.assertRaises(TimeoutError):c.run(directory=2,max_requests=1)
        self.assertFalse(done);self.assertIsNotNone(c.operation)

    def test_stop_or_account_change_at_send_boundary_prevents_write(self):
        for change in ('stop','uid','session','socket','revision'):
            with self.subTest(change=change):
                c,s,j,done,*_=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
                def switch(role,name,*a,**kw):
                    if name=='exchangeStorageItem':
                        if change=='stop':c.stop()
                        elif change=='uid':c.warehouse.inventory.account_uid=8
                        elif change=='session':c.bridge.session=object()
                        elif change=='socket':c.bridge.master_socket='other'
                        else:c.warehouse.inventory.revision+=1
                    return original(role,name,*a,**kw)
                c.bridge.send.side_effect=switch
                with self.assertRaises((SendContextChanged,InterruptedError)):c.run(directory=2,max_requests=1)
                self.assertFalse(any(n=='exchangeStorageItem' for n,_ in s['requests']));self.assertIsNone(c.operation)

    def test_active_lower_collection_can_be_composed_as_higher_material(self):
        c,s,*_=self.client(active={1,2},stock={(3,900):5})
        self.assertEqual(c.run(directory=2,max_requests=1),1)
        self.assertIn(('exchangeStorageItem',[300001,1,'']),s['requests'])
        self.assertNotIn(('activeFavorite',[1]),s['requests'])

    def test_explicit_stop_before_run_sends_no_queries(self):
        c,s,*_=self.client();c.stop()
        with self.assertRaises(InterruptedError):c.run()
        self.assertEqual(s['requests'],[])

    def test_cached_or_other_account_stock_never_reconciles_an_unknown_operation(self):
        c,s,j,done,receive,change=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        def lost(role,name,*a,**kw):
            if name=='exchangeStorageItem':kw['before_post']();return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=lost
        with self.assertRaises(TimeoutError):c.run(directory=2,max_requests=1)
        change(3,900,-5);change(3,101,1)
        c.warehouse.inventory.live=False;c.reconcile();self.assertIsNotNone(c.operation)
        c.warehouse.inventory.live=True;c.warehouse.inventory.account_uid=8
        c.reconcile();self.assertIsNotNone(c.operation);self.assertEqual(done,[])

    def test_restored_unknown_can_be_proven_by_fresh_login_inventory_without_resend(self):
        c,s,j,done,*_=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        def lost(role,name,*a,**kw):
            if name=='exchangeStorageItem':kw['before_post']();return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=lost
        with self.assertRaises(TimeoutError):c.run(directory=2,max_requests=1)
        restored=c.operation
        newer,server,journals,confirmed,*_=self.client(stock={(3,101):1},pending=restored)
        newer.refresh()
        self.assertIsNone(newer.operation);self.assertEqual(len(confirmed),1)
        self.assertFalse(any(n=='exchangeStorageItem' for n,_ in server['requests']))

    def test_activation_timeout_can_be_proven_by_fresh_server_active_list(self):
        c,s,j,done,receive,change=self.client();original=c.bridge.send.side_effect
        def lost(role,name,*a,**kw):
            if name=='activeFavorite':kw['before_post']();s['active'].add(10);return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=lost
        with self.assertRaises(TimeoutError):c.run(directory=1801,max_requests=1)
        c.bridge.send.side_effect=original;c.refresh()
        self.assertIsNotNone(c.operation)
        change(3,110,-2);c.refresh()
        self.assertIsNone(c.operation);self.assertEqual(len(done),1)

    def test_definite_refusal_does_not_remain_unknown(self):
        c,s,j,done,receive,_=self.client();original=c.bridge.send.side_effect
        def refusal(role,name,*a,**kw):
            if name=='activeFavorite':kw['before_post']();receive('callbackActiveFavorite',[-2,10]);return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=refusal
        with self.assertRaisesRegex(RuntimeError,'返回码 -2'):c.run(directory=1801,max_requests=1)
        self.assertIsNone(c.operation);self.assertFalse(done)

    def test_warehouse_operation_at_send_boundary_blocks_collection_write(self):
        c,s,j,done,*_=self.client();original=c.bridge.send.side_effect
        def busy(role,name,*a,**kw):
            if name=='activeFavorite':c.warehouse.inventory.busy=True
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=busy
        with self.assertRaises(SendContextChanged):c.run(directory=1801,max_requests=1)
        self.assertIsNone(c.operation)

    def test_stop_after_send_boundary_before_transport_returns_keeps_unknown_intent(self):
        c,s,j,done,*_=self.client();original=c.bridge.send.side_effect
        def interrupted(role,name,*a,**kw):
            if name=='activeFavorite':
                kw['before_post']();c.stop();raise InterruptedError('transport stopped after dispatch')
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=interrupted
        with self.assertRaises(InterruptedError):c.run(directory=1801,max_requests=1)
        self.assertIsNotNone(c.operation);self.assertTrue(c.operation['attempted']);self.assertTrue(c.operation['unknown'])
        self.assertIsNotNone(j[-1]);self.assertFalse(done)

    def test_observed_secondary_verification_is_explicit_and_preserves_uncertain_intent(self):
        from macroflow.execution.collection_vouchers import CollectionVerificationRequired
        c,s,j,done,receive,_=self.client(stock={(3,900):5});original=c.bridge.send.side_effect
        def gate(role,name,*a,**kw):
            if name=='exchangeStorageItem':
                kw['before_post']();receive('callbackValidateSecPsw',[-102,2,'FormulaItemBase']);return
            return original(role,name,*a,**kw)
        c.bridge.send.side_effect=gate
        with self.assertRaises(CollectionVerificationRequired):c.run(directory=2,max_requests=1)
        self.assertIsNotNone(c.operation);self.assertTrue(c.operation['unknown']);self.assertIsNone(c.operation['ack'])
        self.assertTrue(c.verification['required']);self.assertFalse(done)
        receive('callbackValidateSecPsw',[1,2,'FormulaItemBase'])
        self.assertFalse(c.verification['required']);self.assertIsNotNone(c.operation)
        c.bridge.send.side_effect=original;c.refresh()
        self.assertIsNotNone(c.operation);self.assertFalse(done)

    def test_unrelated_verification_scope_is_not_a_collection_receipt(self):
        c,s,j,done,receive,_=self.client();c.refresh()
        receive('callbackValidateSecPsw',[-102,2,'unrelatedFeature'])
        self.assertFalse(c.verification['required']);self.assertEqual(done,[])

    def ordinary_catalog(self, client):
        t=tables();t['rpg_favorite']['10']['syntheticLine']=10
        t['storage_exchange']['10']=dict(id=300010,favoriteLine=10,packId=10,packType=22,type=305,favoriteRate='100%',startTime='2017-01-01 00:00:00',endTime='2121-01-01 00:00:00',inputItems=[dict(type=3,tid=950,amount=5)])
        t['shop_compositePackItem']['10']=dict(id=10,packId=10,type=3,tid=110,num=2,resultType=1,rate=100000)
        client.catalog=CollectionCatalog(t)

    def unknown_ordinary(self):
        c,s,j,done,receive,change=self.client(stock={(3,950):5,(3,900):5});self.ordinary_catalog(c)
        original=c.bridge.send.side_effect
        def lost(role,name,params,*a,**kw):
            if name=='exchangeStorageItem' and params[0]==300010:kw['before_post']();return
            return original(role,name,params,*a,**kw)
        c.bridge.send.side_effect=lost
        with self.assertRaises(TimeoutError):c.run(directory=1801,max_requests=1)
        c.bridge.send.side_effect=original
        return c,s,j,done,receive,change

    def test_unknown_ordinary_does_not_block_independent_explicit_voucher_scope(self):
        c,s,j,done,*_=self.unknown_ordinary();old=copy.deepcopy(c.operation)
        self.assertEqual(c.run(directory=2,max_requests=2),2)
        self.assertIsNone(c.operation);self.assertEqual([p['id'] for p in c.blocked],[old['id']])
        self.assertEqual([(n,p) for n,p in s['requests'] if n in ('exchangeStorageItem','activeFavorite')],[('exchangeStorageItem',[300001,1,'']),('activeFavorite',[1])])
        self.assertEqual(len(done),2)

    def test_overlapping_scope_keeps_unknown_and_sends_no_mutation(self):
        c,s,j,done,*_=self.unknown_ordinary();old=copy.deepcopy(c.operation)
        self.assertEqual(c.run(directory=1801,max_requests=2),0)
        self.assertEqual([p['id'] for p in c.blocked],[old['id']]);self.assertFalse(done)
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in s['requests']))

    def test_new_live_login_resolves_unchanged_compose_without_credit_or_write(self):
        c,s,j,done,*_=self.unknown_ordinary()
        old=copy.deepcopy(c.operation); events=[]; c.on_unapplied=events.append
        c.warehouse.inventory.login_stamp='login-two'
        c.refresh()
        self.assertEqual(c.pending_operations(),[])
        self.assertEqual(c.unapplied_seq,1)
        self.assertEqual([e['id'] for e in events],[old['id']])
        self.assertIsNone(events[0]['ack']); self.assertFalse(done)
        self.assertIsNone(c.last_rejection); self.assertEqual(c.rejection_seq,0)
        self.assertIsNone(j[-1])
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in s['requests']))
        c.refresh(); self.assertEqual(c.unapplied_seq,1)

    def test_resolution_during_start_needs_another_explicit_start_then_activates(self):
        c,s,j,done,*_=self.unknown_ordinary()
        c.warehouse.inventory.login_stamp='login-two'
        with self.assertRaisesRegex(collection_module.CollectionRestartRequired,'再次明确开始'):
            c.run(directory=1801,max_requests=2)
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in s['requests']))
        self.assertEqual(c.run(directory=1801,max_requests=2),2)
        self.assertEqual([(n,p) for n,p in s['requests'] if n in ('exchangeStorageItem','activeFavorite')],
                         [('exchangeStorageItem',[300010,1,'']),('activeFavorite',[10])])
        self.assertEqual(s['active'],{10}); self.assertEqual(len(done),2)

    def test_unchanged_resolution_requires_complete_new_login_and_no_verification(self):
        for case in ('same-login','no-login','no-old-login','not-live','wrong-account',
                     'no-full-login','unattempted','acknowledged','verification',
                     'partial-input','partial-output','missing-evidence','activation'):
            with self.subTest(case=case):
                c,s,j,done,receive,change=self.unknown_ordinary()
                inv=c.warehouse.inventory; inv.login_stamp='login-two'
                old=c.operation
                if case=='same-login': inv.login_stamp=old['login_stamp']
                elif case=='no-login': inv.login_stamp=None
                elif case=='no-old-login': old['login_stamp']=None
                elif case=='not-live': inv.live=False
                elif case=='wrong-account': inv.account_uid=8
                elif case=='no-full-login': inv.full_login_serial=0
                elif case=='unattempted': old['attempted']=False
                elif case=='acknowledged': old['ack']=1
                elif case=='verification': c.verification['required']=True
                elif case=='partial-input': change(3,950,-1)
                elif case=='partial-output': change(3,110,1)
                elif case=='missing-evidence': old['before'].pop('3:110')
                elif case=='activation': old['kind']='activate'
                c.reconcile()
                self.assertIs(c.operation,old); self.assertEqual(c.unapplied_seq,0)
                self.assertFalse(done); self.assertEqual(c.rejection_seq,0)

    def test_old_late_receipt_cannot_acknowledge_independent_current_operation(self):
        c,s,j,done,receive,_=self.unknown_ordinary();original=c.bridge.send.side_effect
        def late(role,name,params,*a,**kw):
            if name=='exchangeStorageItem' and params[0]==300001:
                receive('onExchangeStorageItem',[300010,1,[],[]])
                self.assertIsNone(c.operation['ack'])
            return original(role,name,params,*a,**kw)
        c.bridge.send.side_effect=late
        self.assertEqual(c.run(directory=2,max_requests=2),2)
        self.assertEqual(len(done),2);self.assertEqual(c.blocked[0]['ack'],1)

    def test_login_change_during_catalog_download_stops_before_any_mutation(self):
        from unittest.mock import patch
        c,s,j,done,receive,_=self.client();catalog=c.catalog;c.catalog=None
        def changed(**kw):
            receive('callBackLoginSuccess',[])
            c.warehouse.inventory.account_uid=8;c.warehouse.inventory.revision+=1
            receive('callbackGetClientRpgUserInfo',[{'rpgBean':{'uid':8}}])
            return catalog
        with patch('macroflow.execution.collection_vouchers.load_catalog',side_effect=changed):
            with self.assertRaises(SendContextChanged):c.run(directory=1801,max_requests=1)
        self.assertFalse(any(n in ('exchangeStorageItem','activeFavorite') for n,_ in s['requests']))

    def test_activation_receipt_and_active_list_do_not_precede_material_confirmation(self):
        c,s,j,done,receive,change=self.client();c.timeout=.2;original=c.bridge.send.side_effect
        timer=[];stocks=[];c.on_confirm=lambda operation:stocks.append(c._stock().get((3,110),0))
        def delayed(role,name,params,*a,**kw):
            if name=='activeFavorite':
                kw['before_post']();s['active'].add(10);receive('callbackActiveFavorite',[1,10])
                thread=threading.Timer(.025,lambda:change(3,110,-2));timer.append(thread);thread.start();return
            return original(role,name,params,*a,**kw)
        c.bridge.send.side_effect=delayed
        try:self.assertEqual(c.run(directory=1801,max_requests=1),1)
        finally:
            for thread in timer:thread.join()
        self.assertEqual(stocks,[0])

    def test_late_definite_rejection_resolves_only_its_blocked_intent_without_credit(self):
        c,s,j,done,receive,_=self.unknown_ordinary();old=c.operation['id']
        c.run(directory=2,max_requests=2)
        receive('onExchangeStorageItem',[300010,-2,[],[]])
        c.refresh()
        self.assertEqual(c.pending_operations(),[]);self.assertEqual(len(done),2)
        self.assertEqual(c.last_rejection['id'],old);self.assertEqual(c.last_rejection['ack'],-2)

    def test_run_stops_on_newly_reconciled_rejection_instead_of_retrying_it(self):
        c,s,j,done,receive,_=self.unknown_ordinary()
        c.run(directory=1801,max_requests=1)
        receive('onExchangeStorageItem',[300010,-2,[],[]])
        with self.assertRaisesRegex(RuntimeError,'返回码 -2'):c.run(directory=1801,max_requests=2)
        self.assertEqual(c.pending_operations(),[]);self.assertFalse(done)
        self.assertFalse(any(n=='exchangeStorageItem' for n,_ in s['requests']))

    def test_wrong_or_cross_context_late_rejection_does_not_clear_pending(self):
        c,s,j,done,receive,_=self.unknown_ordinary();old=c.operation['id']
        c.run(directory=1801,max_requests=1)
        receive('onExchangeStorageItem',[999,-2,[],[]]);c.refresh()
        self.assertEqual(c.blocked[0]['id'],old);self.assertIsNone(c.blocked[0]['ack'])
        c.invalidate('new context');c.refresh()
        receive('onExchangeStorageItem',[300010,-2,[],[]]);c.refresh()
        self.assertEqual(c.blocked[0]['id'],old);self.assertIsNone(c.blocked[0]['ack']);self.assertFalse(done)

    def test_production_catalog_revalidates_replacement_lobby_and_updated_cost(self):
        from unittest.mock import patch
        c,*_=self.client();c.catalog=None
        first=CollectionCatalog(tables());changed=tables();changed['storage_exchange']['1']['inputItems'][0]['amount']=9
        second=CollectionCatalog(changed)
        with patch('macroflow.execution.collection_vouchers.load_catalog',side_effect=[first,second]) as loader:
            c.refresh();c.invalidate('lobby replacement')
            self.assertIsNone(c.catalog)
            c.bridge.pid=124;c.bridge.session=object();c.warehouse.bridge.pid=124;c.warehouse.bridge.session=object()
            c.warehouse.inventory.login_stamp='login-two';c.warehouse.inventory.revision+=1
            c.refresh()
            self.assertEqual(loader.call_count,2);self.assertEqual(c.catalog.by_id[1]['recipe']['inputs'][0][2],9)

    def test_production_catalog_reload_does_not_require_an_explicit_invalidate_call(self):
        from unittest.mock import patch
        c,*_=self.client();c.catalog=None
        with patch('macroflow.execution.collection_vouchers.load_catalog',side_effect=[CollectionCatalog(tables()),CollectionCatalog(tables())]) as loader:
            c.refresh()
            c.bridge.pid=124;c.bridge.session=object();c.warehouse.bridge.pid=124;c.warehouse.bridge.session=object()
            c.warehouse.inventory.login_stamp='login-two';c.warehouse.inventory.revision+=1
            c.refresh();self.assertEqual(loader.call_count,2)

    def test_resource_result_is_not_published_after_source_login_changes_during_load(self):
        from unittest.mock import patch
        c,*_=self.client();c.catalog=None
        def changed(**kwargs):
            c.warehouse.inventory.revision+=1;c.warehouse.inventory.login_stamp='login-two'
            return CollectionCatalog(tables())
        with patch('macroflow.execution.collection_vouchers.load_catalog',side_effect=changed):
            with self.assertRaises(SendContextChanged):c.refresh()
        self.assertFalse(c.ready);self.assertIsNone(c.catalog)

    def test_resource_result_is_not_published_after_stop_during_load(self):
        from unittest.mock import patch
        c, server, *_ = self.client()
        catalog, c.catalog = c.catalog, None
        def stopped(**kwargs):
            c.stop()
            return catalog
        with patch('macroflow.execution.collection_vouchers.load_catalog', side_effect=stopped):
            with self.assertRaises(InterruptedError):
                c.refresh()
        self.assertFalse(c.ready)
        self.assertIsNone(c.catalog)
        self.assertFalse(any(name in ('activeFavorite', 'exchangeStorageItem') for name, _ in server['requests']))

    def test_explicit_catalog_fixture_keeps_its_injection_semantics(self):
        from unittest.mock import patch
        c,*_=self.client();catalog=c.catalog
        with patch('macroflow.execution.collection_vouchers.load_catalog') as loader:
            c.refresh();c.invalidate('new login');c.warehouse.inventory.revision+=1;c.refresh()
        self.assertIs(c.catalog,catalog);loader.assert_not_called()


class CollectionRejectionEventTests(unittest.TestCase):
    def test_definite_rejection_emits_one_independent_result_after_intent_removed(self):
        helper=CollectionClientTests()
        client, _, _, confirmed, receive, _=helper.client()
        rejected=[]; pending_at_event=[]
        def reject_event(operation):
            rejected.append(copy.deepcopy(operation))
            pending_at_event.append(copy.deepcopy(client.pending_operations()))
            operation['name']='callback mutation'
        client.on_reject=reject_event
        original=client.bridge.send.side_effect
        def reject(role,name,*args,**kwargs):
            if name=='activeFavorite':
                kwargs['before_post'](); receive('callbackActiveFavorite',[-2,10]); return
            return original(role,name,*args,**kwargs)
        client.bridge.send.side_effect=reject
        with self.assertRaisesRegex(RuntimeError,'返回码 -2'):
            client.run(directory=1801,max_requests=1)
        self.assertEqual([(op['kind'],op['favorite_id'],op['ack']) for op in rejected],[('activate',10,-2)])
        self.assertEqual(pending_at_event,[[]])
        self.assertEqual(rejected[0]['directory_path'],'首领目录')
        self.assertNotIn('directory_path',client.last_rejection)
        self.assertEqual(client.last_rejection['name'],'藏品10')
        self.assertEqual(client.rejection_seq,1)
        self.assertEqual(confirmed,[])
        client.refresh(); client.refresh()
        self.assertEqual(len(rejected),1)


    def test_confirm_event_carries_native_path_without_changing_persisted_intent(self):
        client, _, journals, confirmed, _, _=CollectionClientTests().client(stock={(3,900):5})
        self.assertEqual(client.run(directory=2,max_requests=1),1)
        self.assertEqual(confirmed[0]['directory_path'],'工业区 / 专家')
        for operation in journals:
            if operation is not None:
                self.assertNotIn('directory_path',operation)


class CollectionOperationPathTests(unittest.TestCase):
    def test_pending_snapshot_does_not_return_none_when_operation_is_discarded(self):
        client, *_ = CollectionClientTests().unknown_ordinary()
        operation = client.operation
        checkpoint, resume = threading.Event(), threading.Event()
        trace = trace_after_attribute_read(client.pending_operations.__code__, 'operation', checkpoint, resume)
        results, errors = [], []
        def read():
            sys.settrace(trace)
            try:
                results.append(client.pending_operations())
            except BaseException as error:
                errors.append(error)
            finally:
                sys.settrace(None)
        worker = threading.Thread(target=read)
        worker.start()
        try:
            self.assertTrue(checkpoint.wait(3))
            client._discard_operation(operation)
        finally:
            resume.set()
            worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(all(isinstance(row, dict) for row in results[0]))
        self.assertEqual(client.pending_operations(), [])

    def test_blocked_dependencies_use_one_catalog_when_invalidation_clears_current(self):
        client, *_ = CollectionClientTests().unknown_ordinary()
        client._suspend_unconfirmed()
        catalog = client.catalog
        expected = catalog.dependencies(catalog.by_id[10])
        checkpoint, resume = threading.Event(), threading.Event()
        trace = trace_after_attribute_read(client.blocked_items.__code__, 'catalog', checkpoint, resume)
        results, errors = [], []
        def read():
            sys.settrace(trace)
            try:
                results.append(client.blocked_items())
            except BaseException as error:
                errors.append(error)
            finally:
                sys.settrace(None)
        worker = threading.Thread(target=read)
        worker.start()
        try:
            self.assertTrue(checkpoint.wait(3))
            client._catalog_injected = False
            client.invalidate('fixture catalog lost while reading blocked dependencies')
            self.assertIsNone(client.catalog)
        finally:
            resume.set()
            worker.join(4)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [expected])

    def test_planned_row_survives_catalog_loss_without_a_second_send(self):
        client, server, journals, confirmed, receive, change = CollectionClientTests().client(stock={(3, 900): 5})
        client.refresh()
        action = client.catalog.next_action(client.active, client._stock(), now=client._now(), directory=2)
        context = client.mutation_context()
        self.assertEqual(action['favorite']['directory_path'], '工业区 / 专家')
        client.catalog = None
        sends = []
        def lost(role, name, *args, **kwargs):
            sends.append(name)
            kwargs['before_post']()
        client.bridge.send.side_effect = lost
        with self.assertRaises(TimeoutError):
            client._execute(action, context)
        operation = client.operation
        self.assertEqual(client._operation_paths, {operation['id']: '工业区 / 专家'})
        client.invalidate('fixture invalidated after dispatch')
        self.assertEqual(client._result_event(operation)['directory_path'], '工业区 / 专家')
        self.assertEqual(sends, ['exchangeStorageItem'])
        self.assertEqual(confirmed, [])
        for entry in journals:
            if entry is not None:
                self.assertNotIn('directory_path', entry)

    def test_unposted_cancellation_releases_context_before_and_after_validation(self):
        for stage in ('before', 'after'):
            with self.subTest(stage=stage):
                client, server, _, confirmed, _, _ = CollectionClientTests().client(stock={(3, 900): 5})
                original = client.bridge.send.side_effect
                def cancel(role, name, *args, **kwargs):
                    if name == 'exchangeStorageItem':
                        self.assertEqual(len(client._operation_paths), 1)
                        if stage == 'after':
                            kwargs['before_post']()
                        raise SendContextChanged('fixture cancelled without post')
                    return original(role, name, *args, **kwargs)
                client.bridge.send.side_effect = cancel
                for _ in range(30):
                    with self.assertRaises(SendContextChanged):
                        client.run(directory=2, max_requests=1)
                    self.assertEqual(client.pending_operations(), [])
                    self.assertEqual(client._operation_paths, {})
                self.assertEqual(confirmed, [])
                self.assertFalse(any(name == 'exchangeStorageItem' for name, _ in server['requests']))

    def test_refresh_binds_only_same_account_and_never_replaces_original_path(self):
        helper = CollectionClientTests()
        client, _, _, _, receive, _ = helper.unknown_ordinary()
        pending = client.operation
        self.assertEqual(client._operation_paths[pending['id']], '首领目录')
        changed = tables()
        changed['rpg_favorite_catalog']['1801']['name'] = '新版目录'
        client.catalog = CollectionCatalog(changed)
        client.refresh()
        self.assertEqual(client._result_event(pending)['directory_path'], '首领目录')
        restored, *_ = helper.client(pending=copy.deepcopy(pending), stock={(3, 950): 5})
        restored.operation['account_uid'] = 8
        restored.refresh()
        self.assertEqual(restored._operation_paths, {})
        self.assertEqual(restored._result_event(restored.operation)['directory_path'], '')
        restored.operation['account_uid'] = 7
        restored.refresh()
        self.assertEqual(restored._result_event(restored.operation)['directory_path'], '首领目录')

    def test_result_copy_and_multiple_pending_cleanup_leave_journal_unchanged(self):
        helper = CollectionClientTests()
        client, _, journals, confirmed, receive, _ = helper.unknown_ordinary()
        original = client.bridge.send.side_effect
        def lost(role, name, *args, **kwargs):
            if name == 'exchangeStorageItem':
                kwargs['before_post']()
                return
            return original(role, name, *args, **kwargs)
        client.bridge.send.side_effect = lost
        with self.assertRaises(TimeoutError):
            client.run(directory=2, max_requests=1)
        pending = client.pending_operations()
        self.assertEqual(len(client._operation_paths), 2)
        events = []
        client.on_reject = events.append
        receive('onExchangeStorageItem', [300010, -2, [], []])
        receive('onExchangeStorageItem', [300001, -3, [], []])
        client.refresh()
        self.assertEqual({event['directory_path'] for event in events}, {'首领目录', '工业区 / 专家'})
        self.assertEqual(client._operation_paths, {})
        self.assertEqual(client.pending_operations(), [])
        self.assertEqual(client.rejection_seq, 2)
        events[0]['inputs'][0][2] = 999
        events[0]['name'] = 'mutated callback'
        for operation in [*pending, client.last_rejection, *[entry for entry in journals if entry is not None]]:
            self.assertNotIn('directory_path', operation)
            self.assertNotEqual(operation['name'], 'mutated callback')
            self.assertTrue(all(count != 999 for _, _, count in operation['inputs']))
        self.assertEqual(confirmed, [])

    def test_late_ack_save_serializes_with_new_operation_path_publication(self):
        helper = CollectionClientTests()
        client, _, _, _, receive, _ = helper.unknown_ordinary()
        # The first operation is retained while an independent material group starts.
        original_send = client.bridge.send.side_effect
        def lost(role, name, *args, **kwargs):
            if name == 'exchangeStorageItem':
                kwargs['before_post']()
                return
            return original_send(role, name, *args, **kwargs)
        client.bridge.send.side_effect = lost
        publishing, resume, receiver_started = threading.Event(), threading.Event(), threading.Event()
        errors, lock_observed = [], []
        class ScheduledPaths(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if value == '工业区 / 专家':
                    publishing.set()
                    if not resume.wait(3):
                        raise AssertionError('path publication schedule timed out')
        client._operation_paths = ScheduledPaths(client._operation_paths)
        def run():
            try:
                client.run(directory=2, max_requests=1)
            except TimeoutError:
                pass
            except BaseException as error:
                errors.append(error)
        def late_ack():
            try:
                acquired = client.condition.acquire(blocking=False)
                lock_observed.append(acquired)
                if acquired:
                    client.condition.release()
                receiver_started.set()
                receive('onExchangeStorageItem', [300010, 1, [], []])
            except BaseException as error:
                errors.append(error)
        worker = threading.Thread(target=run)
        receiver = threading.Thread(target=late_ack)
        worker.start()
        try:
            self.assertTrue(publishing.wait(3))
            receiver.start()
            self.assertTrue(receiver_started.wait(3))
        finally:
            resume.set()
            worker.join(4)
            if receiver.ident is not None:
                receiver.join(4)
        self.assertFalse(worker.is_alive())
        self.assertFalse(receiver.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(lock_observed, [False])
        self.assertEqual(client.blocked[0]['ack'], 1)
        self.assertEqual(client._operation_paths[client.operation['id']], '工业区 / 专家')
        self.assertEqual(client._operation_paths[client.blocked[0]['id']], '首领目录')


class _VolatilePendingClient(CollectionVouchersClient):
    """Script one clear/replace immediately after an operation attribute load."""
    def __init__(self, operation, after_read, blocked):
        self._next_operation = operation
        self._after_read = after_read
        self.reads = 0
        self.blocked = list(blocked)

    @property
    def operation(self):
        value = self._next_operation
        self._next_operation = self._after_read
        self.reads += 1
        return value


class CollectionPendingSnapshotProperties(unittest.TestCase):
    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(present=True, transition='clear', blocked_ids=[])
    @given(present=st.booleans(), transition=st.sampled_from(['clear', 'replace', 'unchanged']),
           blocked_ids=st.lists(st.integers(0, 100), unique=True, max_size=8))
    def test_aa98fc41_pending_snapshot_reads_operation_once_before_clear_or_replace(
            self, present, transition, blocked_ids):
        # The captured dict itself is not mutated; only the owner's field changes.
        captured = {'id': 'active'} if present else None
        after_read = {'id': 'replacement'} if transition == 'replace' else (
            captured if transition == 'unchanged' else None)
        blocked = [{'id': f'blocked-{key}'} for key in blocked_ids]
        client = _VolatilePendingClient(captured, after_read, blocked)
        actual = client.pending_operations()
        expected = ([captured] if captured is not None else []) + blocked
        self.assertEqual((actual, client.reads), (expected, 1))
        self.assertIsNot(actual, client.blocked)
        self.assertEqual(client.blocked, blocked)
        for operation, original in zip(actual, expected):
            self.assertIs(operation, original)
