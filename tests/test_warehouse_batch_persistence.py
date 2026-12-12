"""Bulk inventory cache publication contracts; no game, network or UI access."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from macroflow.execution import warehouse_protocol as protocol
from macroflow.execution.warehouse_protocol import WarehouseInventory, read_cache, write_cache


def bean(key=1, amount=5, kind=4, tid=91):
    return {'id': str(key), 'amount': amount, 'type': kind, 'tid': tid}


def rpc(name, *args):
    return {'functionName': name, 'parameters': list(args)}


def pending(key=1):
    return {'id': str(key), 'before': 5, 'amount': 2, 'updated': False}


def bulk_cases():
    """Expected publication count is distinct from baseline's per-row count."""
    base = [bean(1), bean(2), bean(3)]
    yield 'normal', base, [bean(1, 4), bean(2, 4)], None, True, 1
    yield 'empty', base, [], None, True, 0
    yield 'noop', base, [bean(1), bean(2)], None, True, 1
    yield 'duplicate', base, [bean(1, 4), bean(1, 3)], None, True, 1
    yield 'malformed_later', base, [bean(1, 4), {}], None, True, 0
    yield 'unready', base, [bean(1, 4), bean(2, 4)], None, False, 0
    for position in range(3):
        updates = [bean(i, 4) for i in range(1, position + 1)]
        updates += [bean(position + 1, 4), bean(99)]
        yield f'failure_{position}', base, updates, pending(position + 1), True, int(position > 0)
    yield 'confirmed_then_contradiction', base, [bean(1, 3), bean(1, 4)], pending(), True, 1
    yield 'delete_then_contradiction', base, [bean(1, 0), bean(1, 4)], pending(), True, 1
    yield 'new_failed_id', base, [bean(1, 4), bean(99, 4)], pending(99), True, 1
    yield 'empty_prefix', [bean(1)], [bean(1, 0), bean(99, 4)], pending(99), True, 1
    yield 'nested_gift', [bean(1)], [bean(1, 3), bean(99, 2)], pending(), True, 1
    yield 'type3', [bean(1, kind=3), bean(2, kind=3)], [bean(1, 4, 3), bean(2, 3, 3)], None, True, 1
    yield 'type3_tid_change', [bean(1, kind=3)], [bean(1, 4, 3, 92), bean(2, 3, 3)], None, True, 1
    yield 'schema_order_expiry', [bean(2), bean(10)], [
        dict(bean(10, 4), expiredTime=2**40),
        {'id': 2.0, 'tid': 91.0, 'type': 4.0, 'amount': 4.0}], None, True, 1


def observable(state, reference):
    return copy.deepcopy({'snapshot': state.snapshot(include_stock_observations=True),
                          'items': state.items, 'seq': state.update_seq, 'revision': state.revision,
                          'pending': state.pending, 'old_pending': reference,
                          'uncertain': state.uncertain})


class WarehouseBatchPersistenceTests(unittest.TestCase):
    def test_bulk_boundaries_write_real_cache_once_or_preserve_previous_cache(self):
        for name, base, updates, request, ready, count in bulk_cases():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'warehouse.json'
                write_cache(base, '固定快照', path, account_uid=7)
                before = path.read_bytes()
                writes = []

                def persist(captured, rows):
                    writes.append(copy.deepcopy(rows))
                    write_cache(rows, captured, path, account_uid=state.account_uid)

                state = WarehouseInventory(persist)
                state.load(base, '固定快照', account_uid=7)
                state.ready = ready
                state.live = ready
                state.pending = copy.deepcopy(request)
                reference = state.pending
                with patch.object(protocol.time, 'time_ns', return_value=42):
                    state.receive(rpc('callbackUpdateStorages', 1, updates))
                self.assertEqual(len(writes), count)
                if not count:
                    self.assertEqual(path.read_bytes(), before)
                else:
                    cache = json.loads(path.read_text('utf-8'))
                    self.assertEqual(set(cache), {'version', 'captured', 'account_uid', 'items'})
                    self.assertEqual(cache['version'], 1)
                    self.assertEqual(cache['captured'], '固定快照')
                    self.assertIn('固定快照'.encode(), path.read_bytes())
                    self.assertEqual(cache['items'], sorted(writes[-1], key=lambda row: row['id']))
                    self.assertEqual(read_cache(path)['account_uid'], 7)
                    for row in cache['items']:
                        self.assertIs(type(row['id']), str)
                        for key in ('tid', 'type', 'amount'):
                            self.assertIs(type(row[key]), int)
                        if 'expiredTime' in row:
                            self.assertIs(type(row['expiredTime']), int)
                    if name == 'schema_order_expiry':
                        self.assertEqual([row['id'] for row in cache['items']], ['10', '2'])
                        self.assertEqual(cache['items'][0]['expiredTime'], 2**40)
                if name == 'malformed_later':
                    self.assertEqual(state.items, {row['id']: row for row in base})
                    self.assertEqual(state.update_seq, 0)
                    self.assertFalse(state.ready)
                if 'failure_' in name or 'contradiction' in name or name in ('new_failed_id', 'empty_prefix'):
                    self.assertFalse(state.ready)
                    self.assertFalse(state.live)
                    self.assertIsNone(state.pending)
                    self.assertIsNone(state.login_stamp)
                    self.assertEqual(state.account_uid, 7)
                    self.assertEqual(state.revision, 2)
                    self.assertEqual(state.stock_observations, {})
                    self.assertEqual(state.stock_snapshot_at, 0)
                    self.assertEqual(reference['updated'], 'confirmed_then' in name)
                    self.assertEqual(state.items[request['id']]['amount'], 4)
                if name == 'nested_gift':
                    self.assertTrue(reference['updated'])
                    self.assertEqual([row['id'] for row in state.openable()], ['1', '99'])
                if name == 'type3':
                    self.assertEqual(tuple(state.stock_observations[91]), ((42, 7),))
                if name == 'type3_tid_change':
                    self.assertEqual(tuple(state.stock_observations[91]), ((42, 3),))
                    self.assertEqual(tuple(state.stock_observations[92]), ((42, 4),))

    def test_single_entry_points_still_publish_immediately(self):
        for message in (rpc('onAddStorage', bean(1, 4)), rpc('onAddStorage', bean()),
                        rpc('onDeleteStorage', '1'), rpc('onDeleteStorage', '99'),
                        rpc('callBackLoginSuccess', {'userId': 7, 'storageMap': {'1': bean()}})):
            with self.subTest(name=message['functionName'], args=message['parameters']):
                writes = []
                state = WarehouseInventory(lambda captured, rows: writes.append(rows))
                state.load([bean()], '固定快照', account_uid=7)
                state.receive(message)
                self.assertEqual(len(writes), 1)

    def test_callback_owns_rows_and_cannot_mutate_live_inventory(self):
        def persist(captured, rows):
            rows[0]['amount'] = 999
            rows.clear()

        state = WarehouseInventory(persist)
        state.load([bean()], '固定快照')
        state.receive(rpc('callbackUpdateStorages', 1, [bean(1, 4), bean(2)]))
        self.assertEqual(state.items, {'1': bean(1, 4), '2': bean(2)})

    def test_oserror_is_best_effort_and_other_callback_errors_keep_receive_policy(self):
        for error in (OSError, RuntimeError, ValueError, KeyError, TypeError):
            with self.subTest(error=error.__name__):
                calls = []

                def persist(captured, rows):
                    calls.append(rows)
                    raise error('callback failure')

                state = WarehouseInventory(persist)
                state.load([bean(1), bean(2)], '固定快照')
                message = rpc('callbackUpdateStorages', 1, [bean(1, 4), bean(2, 4)])
                if error is RuntimeError:
                    with self.assertRaisesRegex(RuntimeError, 'callback failure'):
                        state.receive(message)
                else:
                    state.receive(message)
                self.assertEqual(len(calls), 1)
                self.assertEqual(state.items, {'1': bean(1, 4), '2': bean(2, 4)})
                self.assertEqual(state.update_seq, 2)
                self.assertEqual(state.ready, error in (OSError, RuntimeError))

    def test_bulk_confirmation_opens_nested_gift_with_only_synthetic_send(self):
        writes = []
        state = WarehouseInventory(lambda captured, rows: writes.append(rows))
        state.load([bean(1, 1)], '固定快照')
        sent = []

        def send(name, args):
            sent.append((name, args))
            rows = [bean(args[0], 0)]
            if args[0] == '1':
                rows.append(bean(2, 2))
            state.receive(rpc('callbackUpdateStorages', 1, rows))

        with patch.object(protocol, 'EMPTY_SETTLE_SECONDS', 0):
            self.assertEqual(state.open_all(send, threading.Event(), timeout=.01), 3)
        self.assertEqual(sent, [('useStoragePack', ['1', 1]), ('useStoragePack', ['2', 2])])
        self.assertEqual(len(writes), 2)
        self.assertEqual(state.items, {})

    def test_pending_failure_publishes_valid_prefix_not_failed_live_row(self):
        writes = []
        state = WarehouseInventory(lambda captured, rows: writes.append(rows))
        state.load([bean(1), bean(2)], '固定快照', account_uid=7)
        state.pending = {'id': '2', 'before': 5, 'amount': 5, 'updated': False}
        state.receive(rpc('callbackUpdateStorages', 1, [bean(1, 0), bean(2, 4)]))
        self.assertEqual(writes, [[bean(2)]])
        self.assertEqual(state.items, {'2': bean(2, 4)})
        self.assertEqual(state.update_seq, 2)
        self.assertFalse(state.ready)

    def test_valid_empty_prefix_is_not_replaced_with_failed_live_items(self):
        writes = []
        state = WarehouseInventory(lambda captured, rows: writes.append(rows))
        state.load([bean(1)], '固定快照')
        state.pending = {'id': '2', 'before': 5, 'amount': 5, 'updated': False}
        state.receive(rpc('callbackUpdateStorages', 1, [bean(1, 0), bean(2, 4)]))
        self.assertEqual(writes, [[]])
        self.assertEqual(state.items, {'2': bean(2, 4)})

    def test_bulk_publishes_one_owned_inventory_for_two_and_eight_rows(self):
        for count in (2, 8):
            with self.subTest(rows=count):
                writes = []
                state = WarehouseInventory(lambda captured, rows: writes.append(rows))
                state.load([bean(key) for key in range(1, count + 1)], '固定快照', account_uid=7)
                updates = [bean(key, amount=4) for key in range(1, count + 1)]
                state.receive(rpc('callbackUpdateStorages', 1, updates))
                self.assertEqual(len(writes), 1)
                self.assertEqual(writes[0], updates)
                self.assertEqual(state.update_seq, count)
                state.items['1']['amount'] = 99
                self.assertEqual(writes[0][0]['amount'], 4)


if __name__ == '__main__':
    unittest.main()
