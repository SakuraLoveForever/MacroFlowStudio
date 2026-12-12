"""Late nested gifts must be drained without waiting for another reward cycle."""
import threading
import unittest
from unittest.mock import patch

from macroflow.execution.warehouse_protocol import WarehouseInventory
from macroflow.services.warehouse import WarehouseService
from tests.test_warehouse_protocol import bean, rpc


class RecursiveWarehouseTests(unittest.TestCase):
    def inventory(self):
        state = WarehouseInventory()
        state.receive(rpc('callBackLoginSuccess', {'storageMap': {
            '1001': bean('1001', amount=1)}}))
        return state

    def test_deduction_arrives_before_the_new_gift(self):
        state = self.inventory()
        sent, timers = [], []

        def send(name, args):
            sent.append(args[0])
            state.receive(rpc('onDeleteStorage', args[0]))
            if args[0] == '1001':
                timer = threading.Timer(.02, lambda: state.receive(rpc(
                    'onAddStorage', bean('1002', amount=2, tid=999999))))
                timers.append(timer)
                timer.start()

        try:
            with patch('macroflow.execution.warehouse_protocol.EMPTY_SETTLE_SECONDS', .08, create=True):
                total = state.open_all(send, threading.Event(), timeout=.1)
        finally:
            for timer in timers:
                timer.join()
        self.assertEqual(total, 3)
        self.assertEqual(sent, ['1001', '1002'])
        self.assertEqual(state.openable(), [])

    def test_stop_during_empty_settle_does_not_finish_or_send_again(self):
        state, stopped, sent = self.inventory(), threading.Event(), []
        timers = []

        def send(name, args):
            sent.append(args[0])
            state.receive(rpc('onDeleteStorage', args[0]))
            timer = threading.Timer(.02, stopped.set)
            timers.append(timer)
            timer.start()

        try:
            with patch('macroflow.execution.warehouse_protocol.EMPTY_SETTLE_SECONDS', .1, create=True):
                with self.assertRaises(InterruptedError):
                    state.open_all(send, stopped, timeout=.1)
        finally:
            for timer in timers:
                timer.join()
        self.assertEqual(sent, ['1001'])
        self.assertFalse(state.uncertain)

    def test_gifts_received_while_finalizing_are_opened_before_completion(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False)
        service.inventory = self.inventory()
        service.bridge.pid = 1234
        sent, cleanup = [], []

        def send(name, args, **_kwargs):
            sent.append(args[0])
            service.inventory.receive(rpc('onDeleteStorage', args[0]))

        def finalize(*args, **kwargs):
            cleanup.append(True)
            if len(cleanup) == 1:
                service.inventory.receive(rpc('onAddStorage', bean('1002', amount=2)))

        with patch.object(service.bridge, 'send', side_effect=send), \
                patch('macroflow.execution.warehouse_protocol.EMPTY_SETTLE_SECONDS', .01, create=True), \
                patch('macroflow.services.warehouse.close_reward_popups', side_effect=finalize):
            self.assertEqual(service._execute_batch(1234, service.inventory.revision), 3)
        self.assertEqual(sent, ['1001', '1002'])
        self.assertEqual(len(cleanup), 2)
        self.assertEqual(service.drain_messages()[-1], '完成：共开启 3 个礼包')

    def test_new_login_during_popup_cleanup_cannot_continue_old_batch(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False)
        service.inventory = self.inventory()
        service.bridge.session = object()
        service.bridge.socket = 'master'
        service.bridge.pid = 1234
        sent = []

        def send(name, args, **_kwargs):
            sent.append(args[0])
            service.inventory.receive(rpc('onDeleteStorage', args[0]))

        def finalize(*args, **kwargs):
            if sent == ['1001']:
                service.inventory.receive(rpc('callBackLoginSuccess', {
                    'userId': 2, 'storageMap': {'1002': bean('1002', amount=1)},
                }))

        with patch.object(service.bridge, 'send', side_effect=send), \
                patch('macroflow.execution.warehouse_protocol.EMPTY_SETTLE_SECONDS', 0), \
                patch('macroflow.services.warehouse.close_reward_popups', side_effect=finalize):
            with self.assertRaisesRegex(RuntimeError, '仓库被重新同步'):
                service.claim()
        self.assertEqual(sent, ['1001'])
        self.assertTrue(service.inventory.snapshot()['ready'])
        self.assertEqual([item['id'] for item in service.inventory.openable()], ['1002'])
        self.assertFalse(service.claim_busy.is_set())

    def test_new_login_between_item_selection_and_send_does_not_use_old_item_id(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            service = WarehouseService(autostart=False)
        service.inventory.persist = None
        service.inventory.receive(rpc('callBackLoginSuccess', {'storageMap': {'1001': bean()}}))
        service.bridge.session = object()
        service.bridge.socket = 'master'
        send = service.bridge.send

        def relogin_then_send(*args, **kwargs):
            service.inventory.receive(rpc('callBackLoginSuccess', {
                'userId': 2, 'storageMap': {'1002': bean('1002')},
            }))
            return send(*args, **kwargs)

        with patch.object(service.bridge, 'script') as script, \
                patch.object(service.bridge, 'send', side_effect=relogin_then_send):
            with self.assertRaises(RuntimeError):
                service.claim()
        script.exports_sync.send_packet.assert_not_called()
        self.assertTrue(service.inventory.snapshot()['ready'])


if __name__ == '__main__':
    unittest.main()
