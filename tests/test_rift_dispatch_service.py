import copy
import hashlib
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

from macroflow.core import storage
from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.warehouse_protocol import WarehouseInventory
from macroflow.services.rift_dispatch import RiftDispatchService
from macroflow.ui.qt.context import AppContext
from tests import test_rift_dispatch_client as client_tests
from tests.test_rift_dispatch import task


class DispatchServiceTests(unittest.TestCase):
    def setUp(self):
        fixture = client_tests.DispatchClientTests()
        fixture.setUp()
        self.fixture, self.client = fixture, fixture.client
        self.client.catalog['gunSpiritAvatars'] = {'5001': {'id': 5001, 'type': 6, 'xlv': 4}}
        self.client.catalog['gunSpiritProperties'] = {'5001': {'group': 1, 'elementType': 1}}
        inventory = WarehouseInventory()
        inventory.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'userId': 99, 'storageMap': {
            '123456789': {'id': '123456789', 'tid': 5001, 'type': 2, 'amount': 1, 'expiredTime': 0}}}]})
        self.warehouse = SimpleNamespace(inventory=inventory,
            bridge=SimpleNamespace(pid=7, socket='master', session=object(), lock=threading.RLock()))
        self.saved = {}
        self.service = RiftDispatchService(client=self.client, warehouse=self.warehouse,
            persist_state=lambda state: self.saved.update(copy.deepcopy(state)))
        self.service._attach = Mock(return_value=True)

    def test_fill_then_restore_saved_finish_without_duplicate_dispatch(self):
        self.service.start(listen=False)
        self.service.tick()
        self.assertEqual(sum(name == 'expediteTask' for name, _ in self.fixture.sent), 1)
        self.assertEqual(self.service.snapshot()['rows'][0]['count'], 100)
        state = copy.deepcopy(self.saved)
        restored = RiftDispatchService(client=self.client, warehouse=self.warehouse, state=state)
        self.assertEqual(restored.snapshot()['rows'][0]['count'], 100)
        self.assertGreater(restored.snapshot()['rows'][0]['finish_at'], 1000)
        self.service.next_poll = 0
        self.service.tick()
        self.assertEqual(sum(name == 'expediteTask' for name, _ in self.fixture.sent), 1)

    def test_stock_removed_during_condition_query_is_replanned_on_the_next_tick(self):
        query = self.client.query_conditions

        def remove_after_query(ids):
            query(ids)
            self.warehouse.inventory.receive({'functionName': 'onDeleteStorage', 'parameters': ['123456789']})

        self.client.query_conditions = remove_after_query
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))
        self.assertIsNone(self.service.snapshot()['pending'])

        self.client.query_conditions = query
        self.warehouse.inventory.receive({'functionName': 'onAddStorage', 'parameters': [
            {'id': '123456790', 'tid': 5001, 'type': 2, 'amount': 1, 'expiredTime': 0}]})
        self.service.next_poll = 0
        self.service.tick()
        self.assertIn(('expediteTask', [1, 100, ['123456790']]), self.fixture.sent)

    def test_stock_removed_after_intent_save_cancels_the_proven_unsent_dispatch(self):
        save = self.service.persist_state

        def remove_after_intent(state):
            save(state)
            account = state['accounts'][state['last_account']]
            if account['pending']:
                self.warehouse.inventory.receive({'functionName': 'onDeleteStorage', 'parameters': ['123456789']})

        self.service.persist_state = remove_after_intent
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))
        self.assertIsNone(self.service.snapshot()['pending'])
        self.assertIsNone(self.saved['accounts'][self.saved['last_account']]['pending'])
        self.assertFalse(self.client.unknown)

    def test_claim_completed_then_schedule_next_without_manual_start(self):
        self.fixture.running['1'] = {'startTime': 1, 'count': 1, 'gunSpiritIds': ['5001']}
        self.client.catalog['tasks'][0]['time'] = 1
        self.service.tick()
        self.assertIn(('acquireExpeditionReward', [1]), self.fixture.sent)
        self.service.next_poll = 0
        self.service.tick()
        self.assertEqual(sum(name == 'expediteTask' for name, _ in self.fixture.sent), 1)

    def test_previous_stop_does_not_disable_the_next_app_session(self):
        previous = RiftDispatchService(client=self.client, warehouse=self.warehouse,
            state={'enabled': False}, persist_state=lambda state: self.saved.update(state))
        previous.stop()
        previous._attach = Mock(return_value=True)
        previous.tick()
        self.assertFalse(self.fixture.sent)

        restarted = RiftDispatchService(client=self.client, warehouse=self.warehouse,
            state={'enabled': False, **self.saved}, persist_state=lambda state: self.saved.update(state))
        restarted._attach = Mock(return_value=True)
        restarted.tick()
        self.assertIn(('expediteTask', [1, 100, ['123456789']]), self.fixture.sent)

    def test_fenced_link_is_retired_before_dispatch_intent_is_reconciled(self):
        replacement = self.client.bridge
        replacement.connect = Mock()
        old = AdventureBridge(self.client, require_unity=False)
        old.session, old.pid, old.master_socket = SimpleNamespace(detach=Mock()), 7, 'master'
        old._uncertain_script = old.script = object()
        self.client.bridge = old
        self.client.unknown = True
        self.service.current_account = account_key = hashlib.sha256(b'99').hexdigest()
        pending = {'kind': 'dispatch', 'rpc': 'expediteTask', 'id': 1, 'pid': 7, 'count': 100,
                   'members': ['123456789']}
        self.service.accounts[account_key] = {'rows': [], 'pending': pending, 'history': []}
        del self.service._attach  # Use the resident listener's real lifecycle.

        with patch('macroflow.services.rift_dispatch.lobby_pid', return_value=7), patch(
                'macroflow.services.rift_dispatch.AdventureBridge', return_value=replacement):
            self.service.tick()
            self.assertIsNone(self.client.bridge)
            self.assertTrue(self.client.unknown)
            self.assertEqual(self.service.snapshot()['pending'], pending)
            self.assertFalse(self.fixture.sent)
            self.service.next_poll = 0
            self.service.tick()
        replacement.connect.assert_called_once_with(7)
        self.assertIn(('getExpeditionTaskBeans', []), self.fixture.sent)
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))
        self.assertEqual(self.service.snapshot()['pending'], pending)

    def test_unknown_start_is_reconciled_by_server_task_before_any_new_write(self):
        self.service.start(listen=False)
        send = self.fixture.send
        def lose_ack(role, name, params, stopped, **kwargs):
            if name == 'expediteTask':
                self.fixture.sent.append((name, params))
                self.fixture.running[str(params[0])] = {'startTime': 1000, 'count': params[1], 'gunSpiritIds': ['5001']}
            else:
                send(role, name, params, stopped, **kwargs)
        self.client.bridge.send = lose_ack
        self.service.tick()
        self.assertTrue(self.client.unknown)
        self.assertTrue(self.service.snapshot()['pending'])
        self.warehouse.inventory.live = False  # Reconcile a saved intent before another full login.
        self.service.next_poll = 0
        self.service.tick()
        self.assertFalse(self.client.unknown)
        self.assertIsNone(self.service.snapshot()['pending'])
        self.assertEqual(sum(name == 'expediteTask' for name, _ in self.fixture.sent), 1)

    def test_restarted_listener_matches_fresh_team_without_an_inventory_cache(self):
        def lose_ack(role, name, params, stopped, **kwargs):
            if name == 'expediteTask':
                self.fixture.sent.append((name, params))
            else:
                self.fixture.send(role, name, params, stopped, **kwargs)

        self.client.bridge.send = lose_ack
        self.service.tick()
        self.assertIsNotNone(self.service.snapshot()['pending'])

        fresh = client_tests.DispatchClientTests()
        fresh.setUp()
        restored = RiftDispatchService(client=fresh.client, state=copy.deepcopy(self.saved),
                                       persist_state=lambda state: self.saved.update(copy.deepcopy(state)))
        restored._attach = Mock(return_value=True)
        for wrong in ({'startTime': 999, 'gunSpiritIds': ['5001']},
                      {'startTime': 1000, 'gunSpiritIds': ['5002']}):
            fresh.running['1'] = {'count': 100, **wrong}
            restored.next_poll = 0
            restored.tick()
            self.assertIsNotNone(restored.snapshot()['pending'])

        fresh.running['1'] = {'startTime': 1000, 'count': 100, 'gunSpiritIds': ['5001']}
        restored.next_poll = 0
        restored.tick()
        self.assertIsNone(restored.snapshot()['pending'])
        self.assertFalse(fresh.client.unknown)
        self.assertEqual(sum(name == 'expediteTask' for name, _ in self.fixture.sent), 1)
        self.assertNotIn('expediteTask', [name for name, _ in fresh.sent])

    def test_journal_save_failure_and_unknown_permanence_never_consume(self):
        self.service.start(listen=False)
        self.service.persist_state = Mock(side_effect=OSError('disk'))
        self.service.tick()
        self.assertFalse(any(name in ('expediteTask', 'acquireExpeditionReward') for name, _ in self.fixture.sent))
        self.service.persist_state = None
        self.warehouse.inventory.items['123456789'].pop('expiredTime')
        self.service.next_poll = 0
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))

    def test_failed_intent_does_not_reappear_after_another_settings_save(self):
        context = SimpleNamespace(settings={})

        def persist(state):
            AppContext._persist_rift_dispatch_state(context, state)

        self.service.persist_state = persist
        with TemporaryDirectory() as folder, patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
            with patch.object(storage, '_write_json', wraps=storage._write_json,
                              side_effect=[DEFAULT, OSError('派遣意图写入失败')]):
                self.service.tick()
            self.assertIsNone(self.service.snapshot()['pending'])
            self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))

            context.settings['sound_enabled'] = False
            storage.save_app_settings(context.settings)
            settings = storage.load_app_settings()
            restarted = RiftDispatchService(client=self.client, warehouse=self.warehouse,
                                           state=settings['rift_dispatch'], persist_state=persist)
            self.assertIsNone(restarted.snapshot()['pending'])
            restarted._attach = Mock(return_value=True)
            restarted.tick()
            self.assertIn(('expediteTask', [1, 100, ['123456789']]), self.fixture.sent)

    def test_cached_inventory_without_account_identity_cannot_dispatch(self):
        self.warehouse.inventory.live = False
        self.warehouse.inventory.account_uid = None
        self.service.start(listen=False)
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))

    def test_cached_matching_uid_and_new_same_uid_login_race_cannot_authorize_dispatch(self):
        self.warehouse.inventory.live = False
        self.service.start(listen=False)
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))
        self.warehouse.inventory.live = True
        self.client.login_stamp = 'different-new-full-login'
        self.service.next_poll = 0
        self.service.tick()
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))

    def test_late_success_with_stale_empty_query_waits_before_any_second_dispatch(self):
        self.service.start(listen=False)
        send = self.fixture.send
        lost = []
        def transport(role, name, params, stopped, **kwargs):
            if name == 'expediteTask':
                lost.append(params)
                self.fixture.sent.append((name, params))
            elif name == 'getExpeditionTaskBeans' and lost:
                self.client.receive({'functionName': 'callbackExpediteTask', 'parameters': [1, 1,
                    {'startTime': 1000, 'count': 100, 'gunSpiritIds': ['5001']}]})
                self.client.receive({'functionName': 'callbackGetExpeditionTaskBeans', 'parameters': [{}]})
            else:
                send(role, name, params, stopped, **kwargs)
        self.client.bridge.send = transport
        self.service.tick()
        self.service.next_poll = 0
        self.service.tick()
        self.assertEqual(len(lost), 1)
        self.assertTrue(self.service.snapshot()['pending'])

    def test_explicit_rejection_skips_the_same_plan_and_tries_earlier_task(self):
        self.client.catalog['tasks'].append(task(2))
        send = self.fixture.send
        def transport(role, name, params, stopped, **kwargs):
            if name == 'expediteTask' and params[0] == 2:
                self.fixture.sent.append((name, params))
                self.client.receive({'functionName': 'callbackExpediteTask', 'parameters': [-12, 2, None]})
            else:
                send(role, name, params, stopped, **kwargs)
            if name == 'getClientRpgUserInfo':
                self.client.user['completed'].add(2)
        self.client.bridge.send = transport
        self.service.start(listen=False)
        self.service.tick()
        self.service.tick()
        self.assertEqual([params[0] for name, params in self.fixture.sent if name == 'expediteTask'], [2, 1])

    def test_stop_and_quick_restart_during_refresh_cannot_send_old_tick_plan(self):
        self.service.start(listen=False)
        refresh = self.client.refresh
        def restart():
            refresh()
            self.service.stop()
            self.service.start(listen=False)
        self.client.refresh = restart
        self.service.tick()
        self.assertTrue(self.service.running)
        self.assertFalse(any(name == 'expediteTask' for name, _ in self.fixture.sent))


if __name__ == '__main__':
    unittest.main()
