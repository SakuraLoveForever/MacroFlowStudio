"""A cached empty bag and attachment in the middle of a frame are not live zero stock."""
import unittest

import pyamf

from macroflow.execution.warehouse_protocol import FrameStream, WarehouseInventory
from macroflow.execution.warehouse_bridge import WarehouseBridge
from macroflow.ui.qt.rewards_dialog import reward_status_text
from tests.test_qt_reward_status import snapshot


def packet(name, values):
    body = pyamf.encode({'functionName': name, 'parameters': values}, encoding=pyamf.AMF3).getvalue()
    return (len(body) + 1).to_bytes(4, 'big') + b'\0' + body


class WarehouseLateAttachTests(unittest.TestCase):
    def test_false_incomplete_header_cannot_hide_a_later_complete_push(self):
        stream = FrameStream()
        junk = (1_000_000).to_bytes(4, 'big') + b'\0old-frame-tail'
        rows = stream.feed(junk + packet('onAddStorage', [{'id': '7', 'type': 4, 'tid': 1, 'amount': 52}]))
        self.assertEqual([row['functionName'] for row in rows], ['onAddStorage'])

    def test_heartbeat_on_another_channel_cannot_capture_the_account_socket(self):
        inventory = WarehouseInventory()
        inventory.load([], '02:29')
        bridge = WarehouseBridge(inventory)
        def feed(socket, name, values, direction='in'):
            bridge._message({'type': 'send', 'payload': {'kind': 'bytes', 'socket': socket,
                'direction': direction}}, packet(name, values))
        feed('rpg', 'heartBeat', [], 'out')
        self.assertIsNone(bridge.socket)
        feed('master', 'callbackGetClientRpgUserInfo', [{}])
        self.assertEqual(bridge.socket, 'master')
        feed('master', 'onAddStorage', [{'id': '7', 'type': 4, 'tid': 1, 'amount': 52}])
        self.assertEqual(sum(row['amount'] for row in inventory.openable()), 52)

    def test_full_login_supersedes_a_provisional_socket_only_when_verified(self):
        inventory = WarehouseInventory()
        inventory.load([], '02:29')
        bridge = WarehouseBridge(inventory)
        def feed(socket, name, values):
            bridge._message({'type': 'send', 'payload': {'kind': 'bytes', 'socket': socket,
                'direction': 'in'}}, packet(name, values))

        item = {'id': '7', 'type': 4, 'tid': 1, 'amount': 52}
        login = {'userId': 17, 'storageMap': {'a': item}}
        duplicate_rows = {'userId': 17, 'storageMap': {'a': item, 'b': dict(item, id=7)}}

        feed('other', 'callBackGetUserDataByLogin', [1])
        self.assertIsNone(bridge.socket)
        feed('provisional', 'callbackGetClientRpgUserInfo', [{}])
        feed('other', 'callBackGetUserDataByLogin', [1])
        feed('other', 'callBackGetUserDataByLogin', [{'userId': 17, 'storageMap': None}])
        feed('other', 'callBackLoginSuccess', [duplicate_rows])
        self.assertEqual(bridge.socket, 'provisional')
        self.assertTrue(inventory.snapshot()['ready'])
        self.assertFalse(inventory.snapshot()['live'])

        feed('master', 'callBackLoginSuccess', [login])
        self.assertEqual(bridge.socket, 'master')
        confirmed = inventory.snapshot()
        self.assertTrue(confirmed['live'])
        self.assertEqual(confirmed['account_uid'], 17)
        self.assertEqual(confirmed['items'], [item])

        feed('other', 'callBackGetUserDataByLogin', [login])
        feed('provisional', 'onAddStorage', [dict(item, amount=100)])
        self.assertEqual(bridge.socket, 'master')
        self.assertEqual(inventory.snapshot(), confirmed)

    def test_cached_zero_is_presented_as_unsynchronized_instead_of_current_zero(self):
        state = snapshot()
        state['warehouse'] = {'ready': True, 'live': False, 'packs': 0, 'captured': '02:29'}
        text = reward_status_text(state)
        self.assertIn('库存待同步', text)
        self.assertNotIn('可开启 0 个', text)

    def test_partial_pushes_can_show_known_packs_without_claiming_full_synchronization(self):
        state = snapshot()
        state['warehouse'] = {'ready': True, 'live': False, 'packs': 55}
        text = reward_status_text(state)
        self.assertIn('55', text)
        self.assertIn('未完整同步', text)
