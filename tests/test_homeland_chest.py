import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.adventure_protocol import encode_rpc, FrameStream
from macroflow.execution.homeland import HomelandClient
from tests.test_homeland_crafting import Clock, Lobby


class ChestTests(unittest.TestCase):
    def test_wire_encodes_nested_string_storage_ids_and_rejects_bad_slots(self):
        message = FrameStream().feed(encode_rpc('searchHomelandBox', [['900', '900', '901']]))[0]
        self.assertEqual(list(message['parameters'][0]), ['900', '900', '901'])
        for ids in ([], ['1'] * 6, [7184], ['abc'], ['0'], ['01'], [True]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                encode_rpc('searchHomelandBox', [ids])

    def test_chest_resolves_repeated_slots_and_checks_inventory_session(self):
        from macroflow.execution.homeland_chest import resolve_slots
        rows = [{'type': 3, 'tid': 7184, 'id': '900', 'amount': 2},
                {'type': 3, 'tid': 6498, 'id': '901', 'amount': 1}]
        self.assertEqual(resolve_slots([7184, None, 7184, 6498, None], rows), ['900', '900', '901'])
        with self.assertRaisesRegex(ValueError, '不足'):
            resolve_slots([7184] * 5, rows)
        with self.assertRaises(ValueError):
            resolve_slots([99999, None, None, None, None], rows)

    def test_chest_uses_authoritative_state_not_workbench_ack(self):
        from macroflow.execution.homeland_chest import HomelandChestClient
        clock = Clock()
        client = HomelandChestClient(clock=clock, timeout=.01)
        lobby = Lobby(client, clock)
        client.refresh()
        self.assertEqual(client.box_id, 0)
        def send(name, values):
            if name == 'searchHomelandBox':
                lobby.receive('onGameCoolDownChanged', [5, {'tid': 5, 'dateline': lobby.server_time()}])
                lobby.receive('callbackGetHomelandBuildData', [{'formulaIds': [], 'makingFormulaIds': [], 'boxId': 123}])
                lobby.reply = False
        lobby.on_send = send
        client.search_chest(['900'])
        self.assertEqual(client.chest_due_at(), clock.now + 86400)
        self.assertFalse(client.unknown)
        client.close()

    def test_unknown_chest_start_never_retries(self):
        from macroflow.execution.homeland_chest import HomelandChestClient
        clock = Clock()
        client = HomelandChestClient(clock=clock, timeout=.01)
        lobby = Lobby(client, clock)
        client.refresh()
        lobby.on_send = lambda name, values: setattr(lobby, 'reply', name != 'searchHomelandBox')
        with self.assertRaises(TimeoutError):
            client.search_chest(['900'])
        self.assertTrue(client.unknown)
        with self.assertRaises(RuntimeError):
            client.search_chest(['900'])
        self.assertEqual(sum(name == 'searchHomelandBox' for name, *_ in lobby.requests), 1)
        client.close()

    def test_send_failure_retains_original_session_and_blocks_same_game_reattach(self):
        from macroflow.execution.homeland_chest import HomelandChestClient
        clock = Clock()
        client = HomelandChestClient(clock=clock, timeout=.01)
        lobby = Lobby(client, clock)
        client.refresh()
        original_session = lobby.bridge.session
        def fail(name, values):
            if name == 'searchHomelandBox':
                lobby.bridge.session = None
                raise OSError('connection dropped during send')
        lobby.on_send = fail
        with self.assertRaisesRegex(RuntimeError, '结果未知'):
            client.search_chest(['900'])
        self.assertIs(client.unknown_session, original_session)
        lobby.bridge.session = SimpleNamespace(detach=lambda: None)
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            client.refresh()
        self.assertTrue(client.unknown)
        client.close()

    def test_rejected_claim_does_not_count_as_success(self):
        from macroflow.execution.homeland_chest import HomelandChestClient
        clock = Clock()
        client = HomelandChestClient(clock=clock, timeout=.01)
        lobby = Lobby(client, clock)
        lobby.cooldowns[5] = {'tid': 5, 'dateline': lobby.server_time() - 86400000}
        client.refresh()
        client.box_id = 123
        def reject(name, values):
            if name == 'onGameCoolDownCompleted':
                lobby.receive('callbackAcquireHomelandBox', [0, []])
                lobby.reply = False
        lobby.on_send = reject
        with self.assertRaisesRegex(ValueError, '拒绝'):
            client.claim_chest()
        self.assertFalse(client.unknown)
        client.close()

class ChestServiceTests(unittest.TestCase):
    def setUp(self):
        from macroflow.services.homeland import HomelandService
        from macroflow.execution.homeland_chest import HomelandChestClient
        self.clock = Clock()
        self.client = HomelandChestClient(clock=self.clock, timeout=.01)
        self.lobby = Lobby(self.client, self.clock)
        self.saved = {}
        self.warehouse = SimpleNamespace(bridge=SimpleNamespace(pid=123, socket='master', session=object()))
        self.warehouse.inventory = SimpleNamespace(snapshot=lambda: {
            'ready': True, 'live': True, 'items': [{'type': 3, 'tid': 7184, 'id': '900', 'amount': 20}]})
        self.service = HomelandService(clock=self.clock, chest_client=self.client, warehouse=self.warehouse,
                                     persist_state=lambda state: self.saved.update(state))
        self.addCleanup(self.service.close)
        self.box = 0
        self.clear_box_on_claim = True
        self.profile_uid = 42
        original_send = self.lobby.send
        def chest_send(socket, packet, token):
            message = FrameStream().feed(bytes(packet))[0]
            name = message['functionName']
            values = [] if message['parameters'] is None else list(message['parameters'])
            if name == 'getClientRpgUserInfo':
                self.lobby.requests.append((name, values, self.clock()))
                if self.profile_uid is not None:
                    self.lobby.receive('callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': self.profile_uid}}])
                return len(packet)
            if name == 'searchHomelandBox':
                self.lobby.requests.append((name, values, self.clock()))
                self.box = 123
                bean = {'tid': 5, 'dateline': self.lobby.server_time()}
                self.lobby.cooldowns[5] = bean
                self.lobby.receive('onGameCoolDownChanged', [5, bean])
                return len(packet)
            if name == 'getHomelandBuildData':
                self.lobby.requests.append((name, values, self.clock()))
                self.lobby.receive('callbackGetHomelandBuildData', [{'formulaIds': [113], 'makingFormulaIds': [], 'boxId': self.box}])
                return len(packet)
            if name == 'onGameCoolDownCompleted' and values == [2]:
                self.lobby.requests.append((name, values, self.clock()))
                if self.clear_box_on_claim:
                    self.box = 0
                self.lobby.cooldowns.pop(5)
                self.lobby.receive('onGameCoolDownChanged', [5, None])
                self.lobby.receive('callbackAcquireHomelandBox', [1, []])
                return len(packet)
            return original_send(socket, packet, token)
        self.lobby.wire.side_effect = chest_send

    def start(self):
        with patch.object(self.service, 'start_listening'):
            self.service.start_chest([7184, 7184, None, None, None])
        self.service.tick()

    def test_standalone_chest_claims_and_remakes_saved_slots_at_24_hours(self):
        self.start()
        self.assertEqual(self.service.snapshot()['chest']['next_action_in'], 86400)
        self.clock.now += 86400
        self.service.tick()
        mutations = [(name, values) for name, values, _ in self.lobby.requests if name in ('searchHomelandBox', 'onGameCoolDownCompleted')]
        self.assertEqual(mutations, [('searchHomelandBox', [['900', '900']]), ('onGameCoolDownCompleted', [2]), ('searchHomelandBox', [['900', '900']])])
        self.assertEqual(self.saved['chest']['slots'], [7184, 7184, None, None, None])
        self.assertEqual(self.service.snapshot()['chest']['cycles'], 1)
        self.assertFalse(self.service.running)

    def test_confirmed_chest_history_and_server_timestamps_survive_restart(self):
        from macroflow.services.homeland import HomelandService
        self.start()
        first = self.service.snapshot()['chest']
        self.assertEqual(first['phase'], 'making')
        self.assertEqual(first['ready_at'] - first['started_at'], 86400)
        self.clock.now += 86400
        with patch('macroflow.services.homeland_chest.time.time', return_value=1800000000):
            self.service.tick()
        saved = dict(self.saved)
        restored = HomelandService(clock=self.clock, resume_state=saved)
        self.addCleanup(restored.close)
        state = restored.snapshot()['chest']
        self.assertEqual(state['last_claimed_at'], 1800000000)
        self.assertEqual(state['cycles'], 1)
        self.assertEqual([row['kind'] for row in state['history']], ['started', 'claimed', 'started'])
        self.assertEqual(state['history'][1]['slots'], [7184, 7184, None, None, None])

    def test_live_chest_cooldown_update_replaces_original_deadline(self):
        self.start()
        bean = {**self.lobby.cooldowns[5], 'dateline': self.lobby.server_time() - 86400000}
        self.lobby.cooldowns[5] = bean
        self.lobby.receive('onGameCoolDownChanged', [5, bean])
        self.service.tick()
        self.assertEqual(self.service.snapshot()['chest']['cycles'], 1)
        mutations = [(name, values) for name, values, _ in self.lobby.requests
                     if name in ('searchHomelandBox', 'onGameCoolDownCompleted')]
        self.assertEqual(mutations[-2:], [('onGameCoolDownCompleted', [2]),
                                         ('searchHomelandBox', [['900', '900']])])

    def assert_split_chest_reconciles(self):
        try:
            state = self.service.snapshot()['chest']
        except RuntimeError as exc:
            self.fail(f'Snapshot rejected an in-progress server update: {exc}')
        self.assertEqual(state['phase'], 'waiting')
        self.assertFalse(state['ready'])
        self.assertIsNone(state['ready_at'])
        self.assertIsNone(state['next_action_in'])
        previous_requests = len(self.lobby.requests)
        self.service.tick()
        self.assertEqual([name for name, *_ in self.lobby.requests[previous_requests:]],
                         ['syncServerTime', 'getHomelandBuildData', 'getGameCoolDownInfo'])
        self.assertTrue(self.service.chest.running)
        self.assertTrue(self.saved['chest']['enabled'])
        self.assertEqual(self.service.chest.retry_at, self.clock.now + 5)
        self.assertEqual([event['kind'] for event in self.saved['chest']['history']], ['started'])
        previous_requests = len(self.lobby.requests)
        self.clock.now += 4
        self.service.tick()
        self.assertEqual(len(self.lobby.requests), previous_requests)
        self.box = 0
        self.lobby.cooldowns.pop(5, None)
        self.clock.now += 1
        self.service.tick()
        mutations = [(name, values) for name, values, _ in self.lobby.requests
                     if name in ('searchHomelandBox', 'onGameCoolDownCompleted')]
        self.assertEqual(mutations, [('searchHomelandBox', [['900', '900']])] * 2)
        self.assertEqual(self.saved['chest']['slots'], [7184, 7184, None, None, None])
        self.assertEqual(self.service.snapshot()['chest']['next_action_in'], 86400)

    def test_cooldown_clear_before_box_clear_refreshes_and_resumes(self):
        self.start()
        self.lobby.cooldowns.pop(5)
        self.lobby.receive('onGameCoolDownChanged', [5, None])
        self.assert_split_chest_reconciles()

    def test_box_clear_before_cooldown_clear_refreshes_and_resumes(self):
        self.start()
        self.box = 0
        self.lobby.receive('callbackGetHomelandBuildData', [
            {'formulaIds': [113], 'makingFormulaIds': [], 'boxId': 0}])
        self.assert_split_chest_reconciles()

    def test_confirmed_claim_waits_for_split_state_to_clear_before_remaking(self):
        self.start()
        self.clear_box_on_claim = False
        self.clock.now += 86400
        self.service.tick()
        self.assertTrue(self.service.chest.running)
        self.assertEqual([event['kind'] for event in self.saved['chest']['history']],
                         ['started', 'claimed'])
        self.box = 0
        self.clock.now += 5
        self.service.tick()
        mutations = [(name, values) for name, values, _ in self.lobby.requests
                     if name in ('searchHomelandBox', 'onGameCoolDownCompleted')]
        self.assertEqual(mutations, [('searchHomelandBox', [['900', '900']]),
                                     ('onGameCoolDownCompleted', [2]),
                                     ('searchHomelandBox', [['900', '900']])])
        self.assertEqual(self.service.snapshot()['chest']['cycles'], 1)

    def test_confirmed_claim_does_not_repeat_when_old_state_returns_after_split(self):
        self.start()
        old_cooldown = self.lobby.cooldowns[5]
        self.clear_box_on_claim = False
        self.clock.now += 86400
        self.service.tick()
        self.assertTrue(self.service.chest.running)
        self.lobby.cooldowns[5] = old_cooldown
        self.clock.now += 5
        self.service.tick()
        state = self.service.snapshot()['chest']
        self.assertFalse(state['running'])
        self.assertIn('领取已确认但宝箱状态尚未清除', state['status'])
        self.assertEqual([name for name, *_ in self.lobby.requests
                          if name in ('searchHomelandBox', 'onGameCoolDownCompleted')],
                         ['searchHomelandBox', 'onGameCoolDownCompleted'])

    def test_new_active_chest_after_reconnect_is_not_blocked_by_old_claim(self):
        self.start()
        self.clear_box_on_claim = False
        self.clock.now += 86400
        self.service.tick()
        self.assertTrue(self.service.chest.running)
        self.client.invalidate('大厅已重新连接')
        self.lobby.bridge.session = SimpleNamespace(detach=lambda: None)
        self.lobby.bridge.pid = 456
        self.box = 456
        self.lobby.cooldowns[5] = {'tid': 5, 'dateline': self.lobby.server_time()}
        self.clock.now += 5
        previous_requests = len(self.lobby.requests)
        self.service.tick()
        state = self.service.snapshot()['chest']
        self.assertTrue(state['running'], state['status'])
        self.assertTrue(self.saved['chest']['enabled'])
        self.assertEqual(state['next_action_in'], 86395)
        self.assertEqual([name for name, *_ in self.lobby.requests[previous_requests:]],
                         ['syncServerTime', 'getHomelandBuildData', 'getGameCoolDownInfo'])

    def test_claim_refresh_schedules_a_new_cycle_with_the_same_box_id(self):
        self.start()
        self.clear_box_on_claim = False
        send = self.lobby.wire.side_effect

        def start_new_cycle_after_claim(socket, packet, token):
            result = send(socket, packet, token)
            if self.lobby.requests[-1][0] == 'onGameCoolDownCompleted':
                self.lobby.cooldowns[5] = {'tid': 5, 'dateline': self.lobby.server_time()}
            return result

        self.lobby.wire.side_effect = start_new_cycle_after_claim
        self.clock.now += 86400
        self.service.tick()
        state = self.service.snapshot()['chest']
        self.assertTrue(state['running'], state['status'])
        self.assertEqual(state['next_action_in'], 86400)
        self.assertEqual([name for name, *_ in self.lobby.requests
                          if name in ('searchHomelandBox', 'onGameCoolDownCompleted')],
                         ['searchHomelandBox', 'onGameCoolDownCompleted'])

    def test_resume_state_save_failure_does_not_interrupt_confirmed_chest_continuation(self):
        self.start()
        bridge = self.client.bridge
        self.clock.now += 86400
        with patch.object(self.service, 'persist_state', side_effect=OSError('settings disk unavailable')):
            self.service.tick()
        self.assertIs(self.client.bridge, bridge)
        state = self.service.snapshot()
        self.assertTrue(state['chest']['running'], state['chest']['status'])
        self.assertEqual(state['chest']['cycles'], 1)
        self.assertEqual(state['chest']['next_action_in'], 86400)
        self.assertIn('settings disk unavailable', state['status'])
        mutations = [name for name, *_ in self.lobby.requests
                     if name in ('searchHomelandBox', 'onGameCoolDownCompleted')]
        self.assertEqual(mutations, ['searchHomelandBox', 'onGameCoolDownCompleted', 'searchHomelandBox'])

    def test_mismatched_or_cached_inventory_cannot_consume(self):
        self.warehouse.bridge.pid = 999
        self.start()
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))
        self.assertIn('库存', self.service.snapshot()['chest']['status'])

    def cache_materials(self, *, account_uid=42, amount=20):
        from macroflow.execution.warehouse_protocol import WarehouseInventory

        inventory = WarehouseInventory()
        inventory.load([{'type': 3, 'tid': 7184, 'id': '900', 'amount': amount}],
                       '2026-11-11 23:26', account_uid=account_uid)
        self.warehouse.inventory = inventory
        return inventory

    def test_late_start_uses_cache_only_after_current_account_profile(self):
        inventory = self.cache_materials()
        self.assertFalse(self.service.snapshot()['chest']['inventory_ready'])
        self.assertEqual(self.lobby.requests, [])
        self.start()
        requests = [name for name, *_ in self.lobby.requests]
        self.assertIn('getClientRpgUserInfo', requests)
        self.assertIn('searchHomelandBox', requests)
        self.assertLess(requests.index('getClientRpgUserInfo'), requests.index('searchHomelandBox'))
        self.assertTrue(self.service.snapshot()['chest']['inventory_ready'])
        self.assertEqual(self.service.snapshot()['chest']['next_action_in'], 86400)
        self.assertEqual([event['kind'] for event in self.saved['chest']['history']], ['started'])
        self.assertFalse(inventory.snapshot()['live'])

    def test_cache_with_different_or_missing_verified_account_never_spends(self):
        for profile_uid, cache_uid in ((77, 42), (42, None), (None, 42)):
            with self.subTest(profile_uid=profile_uid, cache_uid=cache_uid):
                self.client.invalidate('测试切换账号')
                self.profile_uid = profile_uid
                self.cache_materials(account_uid=cache_uid)
                previous_requests = len(self.lobby.requests)
                self.start()
                requests = [name for name, *_ in self.lobby.requests[previous_requests:]]
                self.assertEqual('getClientRpgUserInfo' in requests, cache_uid is not None)
                self.assertFalse(self.service.snapshot()['chest']['inventory_ready'])
                self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))
                self.assertTrue(self.service.chest.running)
                self.clock.now += 5

    def test_late_start_profile_also_binds_unobserved_warehouse_socket(self):
        from macroflow.execution.warehouse_bridge import WarehouseBridge
        from tests.test_warehouse_late_attach import packet

        inventory = self.cache_materials()
        bridge = WarehouseBridge(inventory)
        bridge.pid, bridge.session = self.lobby.bridge.pid, object()
        self.warehouse.bridge = bridge
        receive = self.lobby.receive

        def deliver_to_both(name, values):
            receive(name, values)
            if name == 'callbackGetClientRpgUserInfo':
                bridge._message({'type': 'send', 'payload': {'kind': 'bytes', 'socket': 'master',
                    'direction': 'in'}}, packet(name, values))

        with patch.object(self.lobby, 'receive', side_effect=deliver_to_both):
            self.start()
        self.assertEqual(bridge.socket, 'master')
        self.assertEqual(self.service.snapshot()['chest']['phase'], 'making')

    def test_verified_cache_with_insufficient_selected_stock_waits(self):
        self.cache_materials(amount=1)
        self.start()
        self.assertTrue(self.service.snapshot()['chest']['inventory_ready'])
        self.assertIn('材料不足', self.service.snapshot()['chest']['status'])
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))

    def test_cache_material_change_at_native_post_defers_without_unknown_result(self):
        inventory = self.cache_materials()
        send = self.lobby.bridge._send_packet

        def remove_material(*args, **kwargs):
            if kwargs.get('operation') == 'searchHomelandBox':
                inventory.receive({'functionName': 'onDeleteStorage', 'parameters': ['900']})
            return send(*args, **kwargs)

        with patch.object(self.lobby.bridge, '_send_packet', side_effect=remove_material):
            self.start()
        self.assertTrue(self.service.chest.running)
        self.assertFalse(self.client.unknown)
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))
        self.assertNotIn('started', [row['kind'] for row in self.saved['chest']['history']])

    def test_cache_account_change_at_native_post_defers_without_unknown_result(self):
        self.cache_materials()
        send = self.lobby.bridge._send_packet

        def change_account(*args, **kwargs):
            if kwargs.get('operation') == 'searchHomelandBox':
                self.lobby.receive('callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 77}}])
            return send(*args, **kwargs)

        with patch.object(self.lobby.bridge, '_send_packet', side_effect=change_account):
            self.start()
        self.assertTrue(self.service.chest.running)
        self.assertFalse(self.client.unknown)
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))

    def test_cache_native_socket_reuse_at_post_defers_without_unknown_result(self):
        self.cache_materials()
        send = self.lobby.bridge._send_packet

        def replace_socket_token(*args, **kwargs):
            if kwargs.get('operation') == 'searchHomelandBox':
                self.lobby.bridge.socket_tokens['master'] = 'new connection'
            return send(*args, **kwargs)

        with patch.object(self.lobby.bridge, '_send_packet', side_effect=replace_socket_token):
            self.start()
        self.assertTrue(self.service.chest.running)
        self.assertFalse(self.client.unknown)
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))

    def test_cache_search_without_server_confirmation_is_never_repeated(self):
        self.cache_materials()
        reply = self.lobby.wire.side_effect

        def drop_search_response(socket, packet, token):
            name = FrameStream().feed(bytes(packet))[0]['functionName']
            if name == 'searchHomelandBox':
                self.lobby.requests.append((name, [], self.clock()))
                return len(packet)
            return reply(socket, packet, token)

        self.lobby.wire.side_effect = drop_search_response
        self.start()
        self.assertTrue(self.client.unknown)
        self.assertFalse(self.service.chest.running)
        self.clock.now += 10
        self.service.tick()
        self.assertEqual(sum(name == 'searchHomelandBox' for name, *_ in self.lobby.requests), 1)

    def test_insufficient_materials_wait_without_replacement_and_resume_on_restock(self):
        amount = [1]
        self.warehouse.inventory.snapshot = lambda: {
            'ready': True, 'live': True,
            'items': [{'type': 3, 'tid': 7184, 'id': '900', 'amount': amount[0]}]}
        self.start()
        self.assertTrue(self.service.snapshot()['chest']['running'])
        self.assertTrue(self.saved['chest']['enabled'])
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))
        amount[0] = 10
        self.clock.now += 5
        self.service.tick()
        self.assertEqual([(name, values) for name, values, _ in self.lobby.requests
                          if name == 'searchHomelandBox'], [('searchHomelandBox', [['900', '900']])])

    def test_stop_during_inventory_resolution_never_starts_exploration(self):
        snapshot = self.warehouse.inventory.snapshot
        def stop_and_read():
            self.service.stop_chest()
            return snapshot()
        self.warehouse.inventory.snapshot = stop_and_read
        self.start()
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))

    def test_readonly_refresh_retries_when_lobby_appears(self):
        self.client.bridge = None
        with patch.object(self.service, 'start_listening'), \
                patch('macroflow.services.homeland_chest.lobby_pid', return_value=None), \
                patch('macroflow.services.homeland.lobby_pid', return_value=None):
            self.service.request_refresh()
            self.service.tick()
        self.assertFalse(self.service.snapshot()['chest']['running'])
        self.assertTrue(self.service.chest.refresh_requested)

    def test_readonly_send_failure_preserves_chest_loop_and_schedules_reconnect(self):
        self.lobby.fail_send = True
        self.start()
        state = self.service.snapshot()['chest']
        self.assertTrue(state['running'], state['status'])
        self.assertTrue(state['resume_enabled'])
        self.assertFalse(state['unknown'])
        self.assertEqual(self.service.chest.retry_at, 105)
        self.assertIsNone(self.client.bridge)

    def test_failed_connection_cleanup_does_not_escape_or_stop_resident_chest(self):
        with patch.object(self.client, 'refresh', side_effect=TimeoutError('read timeout')), \
                patch.object(self.lobby.bridge, 'close', side_effect=OSError('detach failed')):
            self.start()
        state = self.service.snapshot()['chest']
        self.assertTrue(state['running'], state['status'])
        self.assertFalse(state['ready'])
        self.assertIn('detach failed', state['status'])
        self.assertEqual(self.service.chest.retry_at, 105)

    def test_application_close_during_refresh_preserves_saved_chest_loop(self):
        self.lobby.on_send = lambda name, values: self.service.close() if name == 'syncServerTime' else None
        self.start()
        self.assertTrue(self.saved['chest']['enabled'])
        self.assertFalse(any(name == 'searchHomelandBox' for name, *_ in self.lobby.requests))

    def test_stop_workbench_preserves_chest_and_global_stop_stops_both(self):
        self.start()
        self.service.stop_workbench()
        self.assertTrue(self.service.snapshot()['chest']['running'])
        self.service.stop()
        self.assertFalse(self.service.snapshot()['chest']['running'])
        self.assertFalse(self.saved['chest']['enabled'])

    def test_chest_saved_enabled_state_resumes_without_workbench_recipe(self):
        from macroflow.services.homeland import HomelandService
        other = HomelandService(clock=self.clock, chest_client=self.client, warehouse=self.warehouse,
            resume_state={'chest': {'enabled': True, 'slots': [7184, None, None, None, None]}})
        with patch.object(other, 'start_listening'):
            self.assertTrue(other.resume())
        self.assertTrue(other.snapshot()['chest']['running'])
        other.close()

class InventoryProvenanceTests(unittest.TestCase):
    def test_cached_inventory_never_counts_as_this_login(self):
        from macroflow.execution.warehouse_protocol import WarehouseInventory
        inventory = WarehouseInventory()
        row = {'id': '900', 'type': 3, 'tid': 7184, 'amount': 20}
        inventory.load([row], 'yesterday')
        self.assertFalse(inventory.snapshot()['live'])
        inventory.receive({'functionName': 'callBackGetUserDataByLogin', 'parameters': [{'storageMap': {'900': row}}]})
        self.assertTrue(inventory.snapshot()['live'])
        inventory.invalidate('connection changed')
        self.assertFalse(inventory.snapshot()['live'])

    def test_chest_own_inventory_retains_live_login_after_account_reset(self):
        from macroflow.execution.homeland_chest import HomelandChestClient
        client = HomelandChestClient()
        row = {'id': '900', 'type': 3, 'tid': 7184, 'amount': 20}
        client.receive({'functionName': 'callBackGetUserDataByLogin', 'parameters': [{'storageMap': {'900': row}}]})
        self.assertTrue(client.inventory.snapshot()['live'])
        self.assertEqual(client.inventory.snapshot()['items'], [row])
