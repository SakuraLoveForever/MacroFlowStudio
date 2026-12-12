"""仓库协议单测：不连游戏、不开窗口、不发任何真实请求。"""
import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path

from macroflow.execution.warehouse_protocol import (
    FrameStream, WarehouseInventory, decode_rpc, encode_rpc, instance_id, read_cache, write_cache,
)


def bean(key='1001', amount=2, kind=4, tid=7745):
    return {'id': float(key), 'amount': amount, 'type': kind, 'tid': tid}


def rpc(name, *args):
    return {'functionName': name, 'parameters': list(args)}


class WarehouseInventoryTests(unittest.TestCase):
    def inventory(self, *items, persist=None):
        state = WarehouseInventory(persist=persist)
        state.receive(rpc('callBackGetUserDataByLogin', {
            'loginRet': 1, 'storageMap': {str(i): item for i, item in enumerate(items)},
        }))
        return state

    def test_login_snapshot_marks_ready_and_openable_types_are_packs(self):
        state = self.inventory(bean(), bean('1002', kind=21, tid=7), bean('1003', kind=3, amount=7486923))
        snap = state.snapshot()
        self.assertTrue(snap['ready'])
        self.assertIn('本次登录', snap['reason'])
        self.assertEqual([(i['id'], i['type']) for i in state.openable()], [('1001', 4), ('1002', 21)])
        self.assertEqual(len(snap['items']), 3)
        for bad in (True, 1.5, float('nan'), 2**53, 'x', '-1', '1e3'):
            with self.assertRaises(ValueError):
                instance_id(bad)

    def test_login_reply_without_storage_keeps_existing_snapshot(self):
        state = self.inventory(bean())
        state.receive(rpc('callBackGetUserDataByLogin', {'loginRet': 1, 'storageMap': None}))
        self.assertTrue(state.snapshot()['ready'])
        self.assertEqual(len(state.snapshot()['items']), 1)

    def test_empty_login_warehouse_clears_previous_account_snapshot(self):
        state = self.inventory(bean())
        state.receive(rpc('callBackGetUserDataByLogin', {'storageMap': {}}))
        self.assertTrue(state.snapshot()['ready'])
        self.assertEqual(state.snapshot()['items'], [])

    def test_push_before_snapshot_never_makes_inventory_ready(self):
        state = WarehouseInventory()
        state.receive(rpc('onAddStorage', bean()))
        self.assertFalse(state.snapshot()['ready'])
        with self.assertRaises(RuntimeError):
            state.open_all(lambda *a: self.fail('must not send'), threading.Event())

    def test_open_all_uses_full_stack_amount_and_confirms_every_row_change(self):
        state = self.inventory(bean(amount=3))
        calls = []
        def send(name, args):
            calls.append((name, args))
            if len(calls) == 1:
                state.receive(rpc('onAddStorage', bean(amount=3 - args[1])))
        self.assertEqual(state.open_all(send, threading.Event(), timeout=.1), 3)
        self.assertEqual(calls, [('useStoragePack', ['1001', 3])])
        self.assertEqual(state.snapshot()['items'], [])

    def test_rune_pack_uses_its_own_request_name(self):
        state = self.inventory(bean('2002', amount=2, kind=21, tid=7))
        calls = []
        def send(name, args):
            calls.append((name, args))
            state.receive(rpc('onAddStorage', bean('2002', amount=0, kind=21, tid=7)))
        self.assertEqual(state.open_all(send, threading.Event(), timeout=.1), 2)
        self.assertEqual(calls, [('useStorageRunePack', ['2002', 2])])

    def test_amounts_beyond_client_limit_are_split_into_confirmed_chunks(self):
        state = self.inventory(bean(amount=250))
        calls = []
        def send(name, args):
            calls.append(args[1])
            remaining = 250 - sum(calls)
            if remaining:
                state.receive(rpc('onAddStorage', bean(amount=remaining)))
            else:
                state.receive(rpc('onDeleteStorage', 1001.0))
        self.assertEqual(state.open_all(send, threading.Event(), timeout=.1), 250)
        self.assertEqual(calls, [100, 100, 50])

    def test_open_all_keeps_opening_packs_added_by_previous_pack(self):
        state = self.inventory(bean(amount=1))
        calls = []

        def send(name, args):
            calls.append(args[0])
            state.receive(rpc('onAddStorage', bean(args[0], amount=0)))
            if args[0] == '1001':
                state.receive(rpc('onAddStorage', bean('1002', amount=1, tid=91)))
            elif args[0] == '1002':
                state.receive(rpc('onAddStorage', bean('1003', amount=1, tid=92)))
            else:
                state.receive(rpc('onAddStorage', bean('1003', amount=0, tid=92)))

        self.assertEqual(state.open_all(send, threading.Event(), timeout=.1), 3)
        self.assertEqual(calls, ['1001', '1002', '1003'])
        self.assertEqual(state.openable(), [])

    def test_bulk_storage_push_confirms_stack_and_discovers_nested_gifts(self):
        state = self.inventory(bean(amount=1))
        calls = []

        def send(name, args):
            calls.append(args[0])
            updates = [bean(args[0], amount=0)]
            if args[0] == '1001':
                updates.append(bean('1002', amount=2, tid=91))
            state.receive(rpc('callbackUpdateStorages', 1, updates))

        self.assertEqual(state.open_all(send, threading.Event(), timeout=.01), 3)
        self.assertEqual(calls, ['1001', '1002'])
        self.assertEqual(state.openable(), [])

    def test_rejected_bulk_storage_push_cannot_confirm_open(self):
        state = self.inventory(bean(amount=1))
        state.receive(rpc('callbackUpdateStorages', 0, [bean(amount=0)]))
        self.assertEqual([item['id'] for item in state.openable()], ['1001'])

    def test_malformed_bulk_storage_push_does_not_partially_apply_rows(self):
        state = self.inventory(bean(amount=1))
        state.receive(rpc('callbackUpdateStorages', 1, [bean(amount=0), {}]))
        self.assertFalse(state.ready)
        self.assertIn('1001', state.items)

    def test_mismatched_remaining_quantity_aborts_without_retry(self):
        state = self.inventory(bean(amount=3))
        calls = []
        def send(name, args):
            calls.append(name)
            state.receive(rpc('onAddStorage', bean(amount=1)))
        with self.assertRaises(RuntimeError):
            state.open_all(send, threading.Event(), timeout=.01)
        self.assertEqual(calls, ['useStoragePack'])
        self.assertFalse(state.snapshot()['ready'])

    def test_timeout_skips_the_unconfirmed_item_and_never_resends(self):
        state = self.inventory(bean('1001', amount=1, tid=90), bean('1002', amount=1, tid=99))
        calls = []
        def send(name, args):
            calls.append(args[0])
            if args[0] == '1002':
                state.receive(rpc('onDeleteStorage', 1002.0))
        self.assertEqual(state.open_all(send, threading.Event(), timeout=.01), 1)
        self.assertEqual(calls, ['1001', '1002'])
        self.assertEqual([i['id'] for i in state.openable()], [])
        self.assertTrue(state.snapshot()['ready'])
        self.assertIn('超时', state.snapshot()['reason'])

    def test_two_consecutive_timeouts_stop_before_wasting_more_requests(self):
        state = self.inventory(bean('1001', amount=1, tid=90), bean('1002', amount=1, tid=91),
                               bean('1003', amount=1, tid=92))
        calls = []
        def send(name, args):
            calls.append(args[0])
        with self.assertRaises(RuntimeError):
            state.open_all(send, threading.Event(), timeout=.01)
        self.assertEqual(calls, ['1001', '1002'])
        self.assertFalse(state.snapshot()['ready'])
        self.assertIn('过期', state.snapshot()['reason'])

    def test_unrelated_storage_push_is_ignored(self):
        state = self.inventory(bean())
        state.receive(rpc('onAddStorage', {'id': 5.0, 'type': 1, 'amount': 1}))  # 缺 tid 的推送
        state.receive(rpc('onAddStorage', 'garbage'))
        state.receive(rpc('onDeleteStorage', 'garbage'))
        state.receive({'functionName': 'onAddStorage'})
        self.assertTrue(state.snapshot()['ready'])
        self.assertEqual([i['id'] for i in state.snapshot()['items']], ['1001'])

    def test_stop_while_waiting_prevents_the_next_request(self):
        state = self.inventory(bean(), bean('1002'))
        stopped = threading.Event()
        calls = []
        def send(name, args):
            calls.append(args[0])
            stopped.set()
        with self.assertRaises(InterruptedError):
            state.open_all(send, stopped)
        self.assertEqual(len(calls), 1)
        self.assertTrue(state.snapshot()['ready'])

    def test_disconnect_invalidates_pending_batch(self):
        state = self.inventory(bean())
        with self.assertRaises(RuntimeError):
            state.open_all(lambda *a: state.invalidate('连接已断开'), threading.Event())
        self.assertFalse(state.snapshot()['ready'])

    def test_new_login_cancels_pending_batch_without_invalidating_fresh_inventory(self):
        state = self.inventory(bean(amount=1))

        def send(*_args):
            state.receive(rpc('callBackLoginSuccess', {
                'userId': 2, 'storageMap': {'1001': bean(amount=2)},
            }))

        with self.assertRaisesRegex(RuntimeError, '仓库被重新同步'):
            state.open_all(send, threading.Event())
        self.assertTrue(state.snapshot()['ready'])
        self.assertEqual(state.snapshot()['account_uid'], 2)
        self.assertEqual(state.openable()[0]['amount'], 2)

    def test_new_login_push_does_not_conflict_with_previous_pending_amount(self):
        state = self.inventory(bean(amount=1))

        def send(*_args):
            state.receive(rpc('callBackLoginSuccess', {
                'userId': 2, 'storageMap': {'1001': bean(amount=2)},
            }))
            state.receive(rpc('onAddStorage', bean(amount=3)))

        with self.assertRaisesRegex(RuntimeError, '仓库被重新同步'):
            state.open_all(send, threading.Event())
        self.assertTrue(state.snapshot()['ready'])
        self.assertEqual(state.openable()[0]['amount'], 3)

    def test_restart_after_stop_never_resends_an_unconfirmed_request(self):
        state = self.inventory(bean(amount=250))
        stopped = threading.Event()
        calls = []

        def send(name, args):
            calls.append((name, args))
            if len(calls) == 1:
                stopped.set()

        with self.assertRaises(InterruptedError):
            state.open_all(send, stopped)
        stopped.clear()
        self.assertEqual(state.open_all(send, stopped, timeout=.01), 0)
        self.assertEqual(calls, [('useStoragePack', ['1001', 100])])

    def test_login_snapshot_is_persisted_after_every_confirmed_change(self):
        saved = []
        state = self.inventory(bean(amount=2), persist=lambda captured, items: saved.append((captured, items)))
        self.assertEqual(len(saved), 1)
        state.receive(rpc('onDeleteStorage', 1001.0))
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[-1][1], [])


class WarehouseCacheTests(unittest.TestCase):
    def test_roundtrip_and_corrupt_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache' / 'warehouse.json'
            write_cache([bean(), bean('1002', kind=21, tid=7)], '2026-10-24 01:00', path)
            loaded = read_cache(path)
            self.assertEqual([(i['id'], i['type']) for i in loaded['items']], [('1001', 4), ('1002', 21)])
            self.assertEqual(loaded['captured'], '2026-10-24 01:00')
            path.write_text('{not json', 'utf-8')
            self.assertIsNone(read_cache(path))
            self.assertIsNone(read_cache(Path(folder) / 'missing.json'))


@unittest.skipUnless(importlib.util.find_spec('pyamf'), 'optional warehouse dependencies not installed')
class WarehouseCodecTests(unittest.TestCase):
    def test_real_shape_roundtrip_split_and_concatenated_frames(self):
        packet = encode_rpc('useStoragePack', ['1001', 7])
        self.assertEqual(decode_rpc(packet[5:])['parameters'], ['1001', 7])
        stream = FrameStream()
        self.assertEqual(stream.feed(packet[:8]), [])
        self.assertEqual([r['functionName'] for r in stream.feed(packet[8:] + packet)], ['useStoragePack'] * 2)

    def test_rune_pack_frame_roundtrip(self):
        packet = encode_rpc('useStorageRunePack', ['9', 1])
        self.assertEqual(decode_rpc(packet[5:])['functionName'], 'useStorageRunePack')

    def test_compressed_reply_and_midstream_attachment(self):
        import pyamf
        import zlib
        body = pyamf.encode(rpc('onUseStoragePack', 7745, ['3-6404-276-0']), encoding=pyamf.AMF3).getvalue()
        body = zlib.compress(body)
        packet = (len(body) + 1).to_bytes(4, 'big') + b'\1' + body
        stream = FrameStream()
        self.assertEqual(stream.feed(b'partial-old-frame' + packet)[0]['parameters'][0], 7745)

    def test_only_verified_use_requests_can_be_encoded(self):
        for name, args in [('exchangeStorageItem', [1]), ('getUserDataByLogin', []),
                           ('useStoragePack', ['1001']), ('useStoragePack', ['x', 1]),
                           ('useStoragePack', ['1001', 0]), ('useStoragePack', ['1001', 101])]:
            with self.assertRaises(ValueError):
                encode_rpc(name, args)

    def test_synchronized_stream_rejects_corruption_instead_of_guessing(self):
        stream = FrameStream()
        stream.feed(encode_rpc('useStoragePack', ['1001', 1]))
        with self.assertRaises(ValueError):
            stream.feed(b'\xff' * 10)
