"""Cached permanent avatars need a known account before consuming operations."""
import tempfile
import unittest
from pathlib import Path

from macroflow.execution.warehouse_protocol import WarehouseInventory, login_stamp, read_cache, write_cache


class WarehouseAccountCacheTests(unittest.TestCase):
    def test_owner_comes_only_from_the_full_login_user_id_and_mismatch_invalidates(self):
        state = WarehouseInventory()
        def uid(key):
            state.receive({'functionName': 'callbackGetClientRpgUserInfo',
                           'parameters': [{'rpgBean': {'uid': key}}]})
        uid(10)
        self.assertIsNone(state.snapshot()['account_uid'])
        item = {'id': '123', 'tid': 5001, 'type': 2, 'amount': 1, 'expiredTime': 0}
        state.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'storageMap': {'123': item}}]})
        uid(10)
        self.assertIsNone(state.snapshot()['account_uid'])
        state.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{
            'userId': 10, 'characterId': 20, 'storageMap': {'123': item}}]})
        self.assertEqual(state.snapshot()['account_uid'], 10)
        uid(20)
        self.assertFalse(state.snapshot()['ready'])
        state.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'storageMap': {}}]})
        self.assertIsNone(state.snapshot()['account_uid'])

    def test_roundtrip_retains_owner_and_expiry_and_never_invents_permanence(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'warehouse.json'
            item = {'id': '123', 'tid': 5001, 'type': 2, 'amount': 1, 'expiredTime': 0}
            write_cache([item], 'now', path, account_uid=10)
            data = read_cache(path)
            restored = WarehouseInventory()
            restored.load(data['items'], data['captured'], account_uid=data['account_uid'])
            self.assertEqual(restored.snapshot()['account_uid'], 10)
            self.assertEqual(restored.snapshot()['items'][0]['expiredTime'], 0)
            item.pop('expiredTime')
            write_cache([item], 'unknown', path)
            data = read_cache(path)
            self.assertIsNone(data['account_uid'])
            self.assertNotIn('expiredTime', data['items'][0])

    def test_login_stamp_is_order_independent_and_pushes_cannot_create_or_replace_it(self):
        a = {'id': '1', 'tid': 9, 'type': 3, 'amount': 1}
        b = dict(a, id='2')
        user = {'userId': 10, 'operatorId': 1, 'loginId': 2, 'storageMap': {'a': a, 'b': b}}
        stamp = login_stamp(user)
        self.assertEqual(stamp, login_stamp(dict(user, storageMap={'b': b, 'a': a})))
        self.assertNotEqual(stamp, login_stamp(dict(user, loginId=3)))
        state = WarehouseInventory()
        state.receive({'functionName': 'callBackLoginSuccess', 'parameters': [user]})
        state.receive({'functionName': 'onAddStorage', 'parameters': [dict(a, amount=3)]})
        self.assertEqual(state.snapshot()['login_stamp'], stamp)
        state.invalidate('closed')
        self.assertIsNone(state.snapshot()['login_stamp'])


if __name__ == '__main__':
    unittest.main()
