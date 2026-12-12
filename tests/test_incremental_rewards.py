"""New rewards in the same login must become eligible without replaying uncertain claims."""
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.lobby_rewards import LobbyRewards
from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.warehouse_protocol import WarehouseInventory
from macroflow.services.warehouse import WarehouseService
from tests.test_lobby_rewards import FakeBridge
from tests.test_rewards import make_service


def message(name, *values):
    return {'functionName': name, 'parameters': list(values)}


class IncrementalRewardTests(unittest.TestCase):
    def test_account_bridge_delivers_verified_log_recovery_push(self):
        receiver = Mock()
        bridge = AdventureBridge(receiver)
        bridge.master_socket = 'master'
        push = message('callbackRecoverRpgAdventureEvent', [{'eventId': 90}], 2)
        bridge.observe('master', 'in', push, 2000)
        receiver.receive.assert_called_once_with(push)

    def test_log_recovery_push_replaces_a_previously_empty_list(self):
        rewards = LobbyRewards()
        rewards.receive(message('callbackGetRpgAdventureEvent', {
            'bean': {'eventList': [], 'eventCount': 0}}))
        sequence = rewards.event_seq
        rewards.receive(message('callbackRecoverRpgAdventureEvent', [{'eventId': 90}], 2))
        self.assertEqual(rewards.event_count, 3)
        self.assertEqual(rewards.events[0]['id'], 90)
        self.assertGreater(rewards.event_seq, sequence)
        self.assertEqual(rewards.fetch_seq, 0)  # A push does not acknowledge a claim.

    def test_invalid_log_recovery_does_not_replace_known_snapshot(self):
        rewards = LobbyRewards()
        rewards.receive(message('callbackGetRpgAdventureEvent', {
            'bean': {'eventList': [{'eventId': 90}], 'eventCount': 0}}))
        for values in ((None, 1), ([], -1), ([], True), ([],), ([], 1, 'extra')):
            with self.subTest(values=values):
                rewards.receive(message('callbackRecoverRpgAdventureEvent', *values))
                self.assertEqual(rewards.event_count, 1)

    def test_confirmed_empty_month_card_can_become_claimable_in_same_day(self):
        rewards = LobbyRewards()
        rewards.ready = True
        bridge = rewards.bridge = FakeBridge(rewards)
        replies = iter(([], [{'itemId': 1}]))
        def send(role, name, params, stopped):
            bridge.sent.append((role, name, params))
            rewards.receive(message('callbackClaimMonthlyCardPack', 1, next(replies)))
        bridge.send = send
        self.assertFalse(rewards.claim_month_card(timeout=.1)['done'])
        self.assertTrue(rewards.claim_month_card(timeout=.1)['done'])
        self.assertFalse(rewards.claim_month_card(timeout=.1)['done'])
        self.assertEqual(len(bridge.sent), 2)  # Confirmed success remains cached.

    def test_unknown_result_still_blocks_future_automatic_cycles(self):
        service = make_service(session=object())
        service.rewards.unknown = True
        with patch.object(service, '_run_batch') as batch:
            service._claim_after_login()
        batch.assert_not_called()
        self.assertFalse(service.looping())


class IncrementalWarehouseTests(unittest.TestCase):
    def service(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False, auto_claim=True)
        service.inventory.persist = None
        self.addCleanup(service.close)
        service.bridge.session = object()
        service.bridge.socket = object()
        service.start = Mock()
        service.inventory.receive(message('callBackLoginSuccess', {'storageMap': {}}))
        service._claim_after_login()
        service.start.reset_mock()
        return service

    def test_new_storage_push_triggers_another_batch_without_new_login(self):
        service = self.service()
        revision = service.inventory.revision
        service.inventory.receive(message('onAddStorage', {
            'id': '1001', 'type': 4, 'tid': 100, 'amount': 1}))
        self.assertEqual(service.inventory.revision, revision)  # Active requests remain valid.
        service._claim_after_login()
        service.start.assert_called_once_with()
        service.start.reset_mock()
        service._claim_after_login()
        service.start.assert_not_called()

    def test_explicit_stop_suppresses_new_pushes_until_another_login(self):
        service = self.service()
        service.stop()
        service.inventory.receive(message('onAddStorage', {
            'id': '1001', 'type': 4, 'tid': 100, 'amount': 1}))
        service._claim_after_login()
        service.start.assert_not_called()

    def test_push_during_worker_start_is_not_marked_as_already_processed(self):
        service = self.service()
        def add_pack():
            service.inventory.receive(message('onAddStorage', {
                'id': '1002', 'type': 4, 'tid': 100, 'amount': 1}))
        service.inventory.receive(message('onAddStorage', {
            'id': '1001', 'type': 4, 'tid': 100, 'amount': 1}))
        service.start.side_effect = add_pack
        service._claim_after_login()
        service.start.side_effect = None
        service.start.reset_mock()
        service._claim_after_login()
        service.start.assert_called_once_with()

    def test_bulk_storage_update_discovers_new_packs_without_invalidating_active_batch(self):
        service = self.service()
        revision = service.inventory.revision
        service.inventory.receive(message('callbackUpdateStorages', 1, [
            {'id': '1001', 'type': 4, 'tid': 100, 'amount': 1}]))
        service._claim_after_login()
        service.start.assert_called_once_with()
        self.assertEqual(service.inventory.revision, revision)

    def test_later_new_pack_does_not_retry_a_previous_uncertain_instance(self):
        inventory = WarehouseInventory()
        inventory.receive(message('callBackLoginSuccess', {'storageMap': {
            '1001': {'id': '1001', 'type': 4, 'tid': 100, 'amount': 1}}}))
        first = Mock()
        self.assertEqual(inventory.open_all(first, threading.Event(), timeout=.001), 0)
        self.assertEqual(inventory.uncertain, {'1001'})
        inventory.receive(message('onAddStorage', {
            'id': '1002', 'type': 4, 'tid': 101, 'amount': 1}))
        sent = []
        def confirm(name, params):
            sent.append(params[0])
            inventory.receive(message('onDeleteStorage', params[0]))
        self.assertEqual(inventory.open_all(confirm, threading.Event(), timeout=.1), 1)
        self.assertEqual(sent, ['1002'])

    def test_new_packs_created_during_opening_are_drained_in_same_batch(self):
        inventory = WarehouseInventory()
        inventory.receive(message('callBackLoginSuccess', {'storageMap': {
            '1002': {'id': '1002', 'type': 4, 'tid': 100, 'amount': 1}}}))
        sent = []
        def send(name, params):
            sent.append(params[0])
            if params[0] == '1002':
                inventory.receive(message('onAddStorage', {
                    'id': '1003', 'type': 4, 'tid': 101, 'amount': 1}))
            inventory.receive(message('onDeleteStorage', params[0]))
        self.assertEqual(inventory.open_all(send, threading.Event(), timeout=.1), 2)
        self.assertEqual(sent, ['1002', '1003'])
