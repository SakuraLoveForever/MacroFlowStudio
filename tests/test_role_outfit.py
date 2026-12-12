import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.warehouse_bridge import WarehouseBridge
from macroflow.execution.warehouse_protocol import (
    FrameStream, WarehouseInventory, arguments, encode_outfit,
)
from macroflow.services.role_outfit import PRESET, RoleOutfitService
from macroflow.services.warehouse import WarehouseService


def rpc(name, *values):
    return {'functionName': name, 'parameters': list(values)}


def part(tid, instance):
    return {'avatarPartId': tid, 'avatarPartStorageId': instance}


def role(rid, parts=None, **fields):
    return {'rootAvatarId': rid, 'expiredTime': 0, 'avatarPartDataMap': parts or {}, **fields}


def login(account=3, roles=None):
    storage = {}
    for tid, instance in [(221, '9001'), (1100, '9002'), (30058, '9003'), (217, '9004')]:
        storage[instance] = {'type': 16, 'tid': tid, 'id': instance, 'amount': 1, 'expiredTime': 0}
    return rpc('callBackGetUserDataByLogin', {
        'userId': account, 'storageMap': storage,
        'rootAvatarDataHashMap': roles if roles is not None else {
            '139': role(139, {'2': part(1100, 9002)}, propertyWingStorageId=9004),
            '261': role(261, propertyWingStorageId=0),
        },
    })


class FakeBridge:
    def __init__(self, inventory):
        self.inventory = inventory
        self.session = object()
        self.script = object()
        self.socket = 'actual'
        self._socket_verified = True
        self._outfit_socket_token = 1
        self.outfit_authorized = True
        self.lock = threading.RLock()
        self.calls = []
        self.callback = lambda *_: None

    def send_outfit(self, role_id, instance, *, wing, facade, expected_revision, before_send):
        with self.lock, self.inventory.condition:
            if not before_send():
                return False
        self.calls.append((role_id, instance, wing, facade))
        self.callback(role_id, instance, wing, facade)
        return True


class RoleOutfitTests(unittest.TestCase):
    def setUp(self):
        self.inventory = WarehouseInventory()
        self.bridge = FakeBridge(self.inventory)
        self.warehouse = SimpleNamespace(inventory=self.inventory, bridge=self.bridge,
                                         _claim_lock=threading.RLock(), busy=lambda: False,
                                         busy_provider=lambda: False, closed=False)
        self.service = RoleOutfitService(self.warehouse, receipt_timeout=.03, send_interval=0)

    def receive(self, message):
        with self.bridge.lock, self.inventory.condition:
            self.inventory.receive(message)
            self.service.observe(message)

    def run_plan(self, selection):
        self.service.start(self.service.preview(selection))
        self.service.worker.join(timeout=2)
        self.assertFalse(self.service.busy())
        return self.service.snapshot()['result']['rows']

    def test_presets_apply_only_eligible_slots_and_show_replaced_items(self):
        self.receive(login())
        preview = self.service.preview(PRESET)
        self.assertEqual(preview.counts, {'wing_property': 2, 'back': 1, 'feet': 2})
        self.assertEqual(preview.role_count, 2)
        data = {(r['role_id'], r['slot']): r for r in preview.rows}
        self.assertEqual(data[139, 'back']['status'], 'already')
        self.assertEqual(data[139, 'wing_property']['current_name'], '领主之翼Lv1')
        self.assertEqual(data[261, 'back']['status'], 'unsupported')
        self.assertEqual(data[261, 'feet']['status'], 'queued')

    def test_cached_inventory_cannot_authorize_changes(self):
        self.inventory.load([], 'yesterday', account_uid=3)
        preview = self.service.preview(PRESET)
        self.assertFalse(self.service.snapshot()['ready'])
        with self.assertRaises(RuntimeError):
            self.service.start(preview)
        self.assertEqual(self.bridge.calls, [])

    def test_account_switch_and_changed_preview_reject_submission(self):
        self.receive(login())
        stale = self.service.preview(PRESET)
        self.receive(rpc('onUpdateRootAvatarData', role(139, {'2': part(1100, 9002)}, propertyWingStorageId=0)))
        with self.assertRaises(RuntimeError):
            self.service.start(stale)
        stale = self.service.preview(PRESET)
        self.receive(login(account=8))
        with self.assertRaises(RuntimeError):
            self.service.start(stale)
        self.assertEqual(self.bridge.calls, [])

    def test_exact_confirmed_callbacks_update_current_state_by_slot(self):
        self.receive(login(roles={'139': role(139)}))
        def respond(rid, instance, wing, facade):
            if wing:
                self.receive(rpc('callbackEquipPropertyWing', 1, rid, float(instance)))
            else:
                self.receive(rpc('callBackEquipRootAvatarInfo', 1, rid, float(instance), facade))
        self.bridge.callback = respond
        rows = self.run_plan(dict(PRESET, wing_appearance=217))
        self.assertEqual([(r['slot'], r['status']) for r in rows],
                         [('wing_property', 'success'), ('back', 'success'), ('feet', 'success'),
                          ('wing_appearance', 'success')])
        self.assertEqual(self.bridge.calls, [(139, '9001', True, 0), (139, '9002', False, 0),
                                             (139, '9003', False, 0), (139, '9004', False, 217)])
        self.assertEqual(self.service.preview(dict(PRESET, wing_appearance=217)).role_count, 0)

    def test_wing_appearance_can_use_a_later_wing_from_its_catalog_group(self):
        self.receive(login(roles={'139': role(139)}))
        self.receive(rpc('onDeleteStorage', '9004'))
        self.bridge.callback = lambda rid, key, _wing, facade: self.receive(
            rpc('callBackEquipRootAvatarInfo', 1, rid, float(key), facade))
        self.assertEqual(self.run_plan({'wing_appearance': 217})[0]['status'], 'success')
        self.assertEqual(self.bridge.calls, [(139, '9001', False, 217)])

    def test_missing_reply_does_not_consume_unrelated_ack_or_repeat_write(self):
        self.receive(login(roles={'139': role(139)}))
        self.bridge.callback = lambda rid, *_: self.receive(rpc('callBackEquipRootAvatarInfo', 1, rid, 9001, 221))
        rows = self.run_plan({'back': 1100})
        self.assertEqual(rows[0]['status'], 'unknown')
        self.assertEqual(self.service.preview({'back': 1100}).rows[0]['status'], 'unknown')
        with self.assertRaises(RuntimeError):
            self.service.start(self.service.preview({'back': 1100}))
        self.assertEqual(len(self.bridge.calls), 1)
        self.receive(rpc('callBackEquipRootAvatarInfo', 1, 139, 9002, 0))
        self.assertEqual(self.service.snapshot()['result']['rows'][0]['status'], 'success')

    def test_fresh_login_reconciles_unknown_using_real_equipment_state(self):
        self.receive(login(roles={'139': role(139)}))
        self.assertEqual(self.run_plan({'back': 1100})[0]['status'], 'unknown')
        self.receive(login(roles={'139': role(139, {'2': part(1100, 9002)})}))
        self.service.recheck()
        self.assertEqual(self.service.snapshot()['result']['rows'][0]['status'], 'success')

    def test_fresh_login_not_applied_can_be_retried_only_through_a_new_preview(self):
        old_login = login(roles={'139': role(139)})
        self.receive(old_login)
        self.assertEqual(self.run_plan({'back': 1100})[0]['status'], 'unknown')
        self.receive(old_login)
        self.assertEqual(self.service.snapshot()['result']['rows'][0]['status'], 'unchanged')
        self.assertEqual(self.service.preview({'back': 1100}).role_count, 1)
        self.assertEqual(len(self.bridge.calls), 1)

    def test_malformed_role_equipment_does_not_authorize_overwriting(self):
        self.receive(login(roles={'139': role(139, ['malformed'])}))
        self.assertTrue(self.inventory.live)
        self.assertFalse(self.service.snapshot()['ready'])
        with self.assertRaises(RuntimeError):
            self.service.start(self.service.preview({'back': 1100}))
        self.assertEqual(self.bridge.calls, [])

    def test_wing_appearance_waits_for_matching_facade_and_recheck_stays_slot_specific(self):
        self.receive(login(roles={'139': role(139)}))
        self.receive(rpc('onDeleteStorage', '9004'))
        def other_wing_change(rid, key, _wing, _facade):
            self.receive(rpc('callbackEquipPropertyWing', 1, rid, float(key)))
            self.receive(rpc('callBackEquipRootAvatarInfo', 1, rid, float(key), 221))
        self.bridge.callback = other_wing_change
        rows = self.run_plan({'wing_appearance': 217})
        self.assertEqual(rows[0]['status'], 'unknown')
        self.assertEqual(self.service.preview({'wing_property': 221}).rows[0]['status'], 'already')
        self.assertEqual(self.service.preview({'wing_appearance': 221}).rows[0]['status'], 'already')
        self.receive(rpc('callBackEquipRootAvatarInfo', 1, 139, 9001, 217))
        self.assertEqual(self.service.snapshot()['result']['rows'][0]['status'], 'success')

    def test_callback_for_other_socket_does_not_enter_observer(self):
        observer = []
        candidate = WarehouseBridge(self.inventory)
        candidate.outfit_observer = lambda message, **_: observer.append(message)
        frame = login()
        def receive(sock, token, message):
            with patch('macroflow.execution.warehouse_bridge.FrameStream') as stream:
                stream.return_value.feed.return_value = [message]
                candidate._message({'type': 'send', 'payload': {
                    'kind': 'bytes', 'socket': sock, 'direction': 'in', 'token': token,
                }}, b'frame')
        receive('master', 1, frame)
        receive('other', 2, rpc('callBackEquipRootAvatarInfo', 1, 139, 9002, 0))
        self.assertEqual(observer, [frame])
        self.assertTrue(self.inventory.live)

    def test_role_observer_failure_does_not_revoke_warehouse(self):
        candidate = WarehouseBridge(self.inventory)
        candidate.outfit_observer = lambda message, **_: (_ for _ in ()).throw(KeyError('broken role field'))
        msg = {'type': 'send', 'payload': {'kind': 'bytes', 'socket': 'master', 'direction': 'in', 'token': 1}}
        with patch('macroflow.execution.warehouse_bridge.FrameStream') as stream:
            stream.return_value.feed.return_value = [login()]
            candidate._message(msg, b'frame')
        self.assertTrue(self.inventory.live)
        self.assertEqual(candidate.socket, 'master')

    def test_internal_outfit_requires_explicit_backend_opt_in(self):
        with patch('macroflow.services.warehouse.read_cache', return_value=None):
            default = WarehouseService(autostart=False)
            internal = WarehouseService(autostart=False, enable_outfit=True)
        self.assertIsNone(default.outfit)
        self.assertIsNone(default.bridge.outfit_observer)
        self.assertIsInstance(internal.outfit, RoleOutfitService)
        self.assertIsNotNone(internal.bridge.outfit_observer)

    def test_new_login_for_different_account_does_not_reconcile_old_results(self):
        self.receive(login(roles={'139': role(139)}))
        self.assertEqual(self.run_plan({'back': 1100})[0]['status'], 'unknown')
        self.receive(login(account=17, roles={'139': role(139, {'2': part(1100, 9002)})}))
        self.assertIsNone(self.service.snapshot()['result'])

    def test_slot_does_not_send_item_if_inventory_changes_mid_batch(self):
        self.receive(login(roles={'139': role(139), '225': role(225)}))
        def remove_after_first(rid, *_):
            self.receive(rpc('callBackEquipRootAvatarInfo', 1, rid, 9002, 0))
            self.receive(rpc('onDeleteStorage', '9002'))
        self.bridge.callback = remove_after_first
        self.assertEqual([r['status'] for r in self.run_plan({'back': 1100})], ['success', 'not_sent'])
        self.assertEqual(len(self.bridge.calls), 1)

    def test_equipment_wire_types_and_constraints(self):
        for wing, facade, name, parameters in (
            (True, 0, 'equipPropertyWing', [139, '9001']),
            (False, 0, 'equipRootAvatarInfo', [139, '9001', 0]),
            (False, 221, 'equipRootAvatarInfo', [139, '9001', 221]),
        ):
            decoded, = FrameStream().feed(encode_outfit(139, '9001', wing=wing, facade=facade))
            self.assertEqual((decoded['functionName'], arguments(decoded)), (name, parameters))
        with self.assertRaises(ValueError):
            encode_outfit(139, '9001', wing=True, facade=221)
        with self.assertRaises(ValueError):
            encode_outfit(0, '9001', wing=False, facade=0)


if __name__ == '__main__':
    unittest.main()
