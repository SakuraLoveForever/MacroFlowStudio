import unittest
import threading
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc
from tests.helpers.adventure_transport import mock_packet_send


class HomelandWireTests(unittest.TestCase):
    def test_partition_recipes_puts_only_unlocked_rows_in_crafting_group(self):
        from macroflow.execution.homeland import partition_recipes
        rows = [
            {'id': 1, 'unlocked': False},
            {'id': 2, 'unlocked': True},
            {'id': 3, 'unlocked': None},
        ]
        unlocked, locked = partition_recipes(rows)
        self.assertEqual([row['id'] for row in unlocked], [2])
        self.assertEqual([row['id'] for row in locked], [1, 3])
        unlocked, locked = partition_recipes(rows, last_unlocked={1, 3})
        self.assertEqual([row['id'] for row in unlocked], [2, 3])
        self.assertEqual([row['id'] for row in locked], [1])

    def test_queries_use_null_and_mutations_use_selected_ids(self):
        for name in ('getHomelandBuildData', 'getGameCoolDownInfo', 'syncServerTime'):
            with self.subTest(name=name):
                message = FrameStream().feed(encode_rpc(name, []))[0]
                self.assertIsNone(message['parameters'])
        for name, value in (('makeHomelandFormula', 113), ('onGameCoolDownCompleted', 113)):
            message = FrameStream().feed(encode_rpc(name, [value]))[0]
            self.assertEqual(list(message['parameters']), [113])
            for invalid in (True, 0, -1, '113'):
                with self.subTest(name=name, invalid=invalid), self.assertRaises(ValueError):
                    encode_rpc(name, [invalid])

    def test_bridge_delivers_homeland_callbacks_on_master_only(self):
        messages = []
        receiver = SimpleNamespace(receive=messages.append)
        bridge = AdventureBridge(receiver)
        bridge.master_socket = 'master'
        for name in ('callbackGetHomelandBuildData', 'callbackGetGameCoolDownInfo',
                     'onGameCoolDownChanged', 'callbackMakeHomelandFormula',
                     'callbackAcquireHomelandFormula', 'callBackSyncServerTime'):
            message = {'functionName': name, 'parameters': []}
            bridge.observe('other', 'in', message, 9999)
            bridge.observe('master', 'out', message, 9999)
            bridge.observe('master', 'in', message, 9999)
        self.assertEqual(len(messages), 6)


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Lobby:
    def __init__(self, client, clock):
        self.client, self.clock = client, clock
        self.requests = []
        self.cooldowns = {}
        self.unlocked = [112, 113, 114, 9]
        self.making = []
        self.code = 1
        self.reply = True
        self.fail_send = False
        self.on_send = None
        self.bridge = AdventureBridge(client)
        self.bridge.master_socket = 'master'
        self.bridge.session = SimpleNamespace(detach=lambda: None)
        self.bridge.pid = 123
        self.bridge.script = SimpleNamespace(unload=lambda: None, exports_sync=SimpleNamespace(
            dispose=lambda: None))
        self.wire = mock_packet_send(self.bridge, self.send)
        client.bridge = self.bridge

    def receive(self, name, values):
        self.bridge.observe('master', 'in', {'functionName': name, 'parameters': values}, 2001)

    def server_time(self):
        return 1800000000000 + self.clock() * 1000

    def send(self, socket, packet, _token):
        message = FrameStream().feed(bytes(packet))[0]
        name = message['functionName']
        params = message['parameters']
        values = [] if params is None else list(params)
        self.requests.append((name, values, self.clock()))
        if self.on_send:
            self.on_send(name, values)
        if self.fail_send:
            raise OSError('incomplete send')
        if not self.reply:
            return len(packet)
        if name == 'syncServerTime':
            self.receive('callBackSyncServerTime', [self.server_time(), 28800000])
        elif name == 'getHomelandBuildData':
            self.receive('callbackGetHomelandBuildData', [{'formulaIds': self.unlocked[:],
                'makingFormulaIds': self.making[:], 'boxId': 0}])
        elif name == 'getGameCoolDownInfo':
            self.receive('callbackGetGameCoolDownInfo', [list(self.cooldowns.values())])
        elif name == 'makeHomelandFormula':
            recipe_id = values[0]
            if self.code == 1:
                recipe = self.client.catalog[recipe_id]
                bean = {'tid': recipe['cooldown_id'], 'dateline': self.server_time(), 'status': 0, 'param': None}
                self.cooldowns[bean['tid']] = bean
                self.making.append(recipe_id)
                self.receive('onGameCoolDownChanged', [bean['tid'], bean])
            self.receive('callbackMakeHomelandFormula', [self.code, recipe_id])
        elif name == 'onGameCoolDownCompleted':
            recipe = next(value for value in self.client.catalog.values() if value['cooldown_group'] == values[0])
            if self.code == 1:
                self.cooldowns.pop(recipe['cooldown_id'], None)
                self.making.remove(recipe['id'])
                self.receive('onGameCoolDownChanged', [recipe['cooldown_id'], None])
            self.receive('callbackAcquireHomelandFormula', [self.code, [], recipe['id']])
        else:
            raise AssertionError(name)
        return len(packet)

    def mutations(self):
        return [(name, values, when) for name, values, when in self.requests
                if name in ('makeHomelandFormula', 'onGameCoolDownCompleted')]


class HomelandCraftingTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution.homeland import HomelandClient
        from macroflow.services.homeland import HomelandService
        self.clock = Clock()
        self.client = HomelandClient(clock=self.clock, timeout=.02)
        self.lobby = Lobby(self.client, self.clock)
        self.service = HomelandService(client=self.client, clock=self.clock, autostart=False)
        self.addCleanup(self.service.close)

    def start(self, recipe_id=113):
        self.service.start(recipe_id)
        self.service.tick()

    def test_refresh_request_is_safe_while_loop_is_running(self):
        self.service.start(112)
        self.service.request_refresh()
        self.assertTrue(self.service.snapshot()['running'])

    def test_persists_resume_intent_and_restores_due_claim_on_restart(self):
        from macroflow.services.homeland import HomelandService
        saved = {}
        service = HomelandService(client=self.client, clock=self.clock,
                                  persist_state=lambda state: saved.update(state))
        service.start(112)
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['recipe_ids'], [112])
        service.close()
        self.assertTrue(saved['enabled'])

        from macroflow.execution.homeland import HomelandClient
        resumed_client = HomelandClient(clock=self.clock, timeout=.02)
        resumed_lobby = Lobby(resumed_client, self.clock)
        resumed_lobby.cooldowns[113] = {
            'tid': 113, 'dateline': resumed_lobby.server_time() - 3660000,
            'status': 0, 'param': None,
        }
        resumed_lobby.making = [113]
        resumed_service = HomelandService(client=resumed_client, clock=self.clock,
                                          resume_state=saved)
        with patch.object(resumed_service, 'start_listening'):
            resumed_service.resume()
        resumed_service.tick()
        self.assertEqual([row[:2] for row in resumed_lobby.mutations()], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [112])])
        self.assertEqual(resumed_service.snapshot()['cycles'], 1)
        resumed_service.close()

    def test_extracts_forty_recipes_and_differentiates_materials(self):
        self.client.refresh()
        rows = self.service.snapshot()['recipes']
        self.assertEqual(len(rows), 40)
        selected = next(row for row in rows if row['id'] == 113)
        self.assertEqual(selected['duration_ms'], 3600000)
        self.assertTrue(selected['unlocked'])
        self.assertEqual(selected['materials'][1]['amount'], 300000)
        self.assertFalse(next(row for row in rows if row['id'] == 115)['unlocked'])
        self.assertEqual(self.lobby.mutations(), [])

    def test_hour_recipe_claims_at_sixty_minutes_and_restarts_immediately(self):
        self.start()
        self.assertEqual(self.lobby.mutations(), [('makeHomelandFormula', [113], 100.0)])
        self.assertEqual(self.service.snapshot()['next_action_in'], 3600)
        self.clock.now = 3699.9
        self.service.tick()
        self.assertEqual(len(self.lobby.mutations()), 1)
        self.clock.now = 3700
        self.service.tick()
        self.assertEqual(self.lobby.mutations()[-2:], [
            ('onGameCoolDownCompleted', [113], 3700), ('makeHomelandFormula', [113], 3700)])
        self.assertEqual(self.service.snapshot()['next_action_in'], 3600)
        self.clock.now = 7300
        self.service.tick()
        self.assertEqual(self.service.snapshot()['cycles'], 2)

    def test_live_cooldown_update_replaces_old_wait_before_claim_and_remake(self):
        self.start()
        bean = {**self.lobby.cooldowns[113], 'dateline': self.lobby.server_time() - 3600000}
        self.lobby.cooldowns[113] = bean
        self.lobby.receive('onGameCoolDownChanged', [113, bean])
        self.service.tick()
        self.assertEqual(self.service.snapshot()['cycles'], 1)
        self.assertEqual(self.lobby.mutations()[-2:], [
            ('onGameCoolDownCompleted', [113], 100.0), ('makeHomelandFormula', [113], 100.0)])

    def test_claims_another_due_recipe_before_starting_selected_recipe(self):
        self.lobby.cooldowns[114] = {'tid': 114, 'dateline': self.lobby.server_time() - 3660000,
                                     'status': 0, 'param': None}
        self.lobby.making = [114]
        self.start(112)
        self.assertEqual(self.lobby.mutations(), [
            ('onGameCoolDownCompleted', [114], 100.0), ('makeHomelandFormula', [112], 100.0)])
        self.assertEqual(self.service.snapshot()['cycles'], 1)

    def test_empty_cooldown_after_claim_does_not_block_immediate_selected_make(self):
        self.lobby.cooldowns[113] = {'tid': 113, 'dateline': self.lobby.server_time() - 3660000,
                                     'status': 0, 'param': None}
        self.lobby.making = [113]

        def add_empty_cooldown(name, values):
            if name == 'onGameCoolDownCompleted':
                self.lobby.cooldowns[0] = {'tid': 0, 'dateline': 0.0, 'status': 0, 'param': None}

        self.lobby.on_send = add_empty_cooldown
        self.start(112)
        self.assertTrue(self.service.snapshot()['running'], self.service.snapshot()['status'])
        self.assertEqual(self.lobby.mutations(), [
            ('onGameCoolDownCompleted', [113], 100.0), ('makeHomelandFormula', [112], 100.0)])
        self.assertEqual(self.lobby.making, [112])

    def test_waits_for_earliest_other_recipe_while_selected_recipe_is_making(self):
        self.lobby.cooldowns = {
            113: {'tid': 113, 'dateline': self.lobby.server_time() - 3500000},
            114: {'tid': 114, 'dateline': self.lobby.server_time() - 3560000},
        }
        self.lobby.making = [113, 114]
        self.start(113)
        self.assertEqual(self.service.snapshot()['next_action_in'], 40)
        self.clock.now += 40
        self.service.tick()
        self.assertEqual(self.lobby.mutations(), [('onGameCoolDownCompleted', [114], 140.0)])
        self.assertEqual(self.service.snapshot()['next_action_in'], 60)

    def test_rescans_for_recipe_due_during_claim_before_selected_make(self):
        self.lobby.cooldowns[114] = {'tid': 114, 'dateline': self.lobby.server_time() - 3660000,
                                     'status': 0, 'param': None}
        self.lobby.making = [114]

        def make_another_recipe_due(name, values):
            if name == 'onGameCoolDownCompleted' and 113 not in self.lobby.cooldowns:
                self.lobby.cooldowns[113] = {
                    'tid': 113, 'dateline': self.lobby.server_time() - 3660000,
                    'status': 0, 'param': None,
                }
                self.lobby.making.append(113)

        self.lobby.on_send = make_another_recipe_due
        self.start(112)
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('onGameCoolDownCompleted', [114]), ('onGameCoolDownCompleted', [113]),
            ('makeHomelandFormula', [112])])

    def test_existing_recipe_uses_server_start_even_with_different_local_clock(self):
        self.lobby.cooldowns[113] = {'tid': 113, 'dateline': self.lobby.server_time() - 3500000,
                                     'status': 0, 'param': None}
        self.lobby.making = [113]
        self.start()
        self.assertEqual(self.lobby.mutations(), [])
        self.assertEqual(self.service.snapshot()['next_action_in'], 100)
        self.clock.now += 100
        self.service.tick()
        self.assertEqual(self.lobby.mutations()[0][:2], ('onGameCoolDownCompleted', [113]))

    def test_delayed_tick_never_catches_up_by_sending_multiple_claims(self):
        self.start(9)
        self.clock.now += 10000
        self.service.tick()
        self.assertEqual([row[0] for row in self.lobby.mutations()], [
            'makeHomelandFormula', 'onGameCoolDownCompleted', 'makeHomelandFormula'])
        self.assertEqual(self.service.snapshot()['next_action_in'], 60)

    def test_locked_recipe_and_invalid_ids_do_not_consume(self):
        for value in (True, '113', 0, 99999):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.service.start(value)
        self.start(115)
        self.assertFalse(self.service.snapshot()['running'])
        self.assertIn('解锁', self.service.snapshot()['status'])
        self.assertEqual(self.lobby.mutations(), [])

    def test_refused_make_stops_without_retry(self):
        self.lobby.code = 5
        self.start()
        self.service.tick()
        self.assertFalse(self.service.snapshot()['running'])
        self.assertIn('5', self.service.snapshot()['status'])
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_refused_claim_does_not_make_again(self):
        self.start()
        self.lobby.code = 3
        self.clock.now += 3600
        self.service.tick()
        self.service.tick()
        self.assertEqual([row[0] for row in self.lobby.mutations()], [
            'makeHomelandFormula', 'onGameCoolDownCompleted'])
        self.assertFalse(self.service.snapshot()['running'])

    def test_confirmed_claim_with_stale_cooldown_is_not_claimed_again(self):
        self.start()
        self.clock.now += 3600
        original_send = self.lobby.send
        claim_count = 0
        def stale_claim_reply(socket, packet, token):
            nonlocal claim_count
            message = FrameStream().feed(bytes(packet))[0]
            if message['functionName'] == 'onGameCoolDownCompleted':
                claim_count += 1
                self.lobby.receive('callbackAcquireHomelandFormula', [1 if claim_count == 1 else 3, [], 113])
                return len(packet)
            return original_send(socket, packet, token)
        self.lobby.wire.side_effect = stale_claim_reply
        self.service.tick()
        self.assertEqual(claim_count, 1)
        self.assertFalse(self.service.snapshot()['running'])
        self.assertEqual(self.lobby.mutations(), [('makeHomelandFormula', [113], 100.0)])

    def test_edit_then_resume_after_timeout_reconciles_on_new_bridge_before_mutating(self):
        def make_without_ack(name, values):
            if name == 'makeHomelandFormula':
                self.lobby.cooldowns[113] = {'tid': 113, 'dateline': self.lobby.server_time()}
                self.lobby.making = [113]
                self.lobby.reply = False
        self.lobby.on_send = make_without_ack
        self.start()
        self.assertTrue(self.service.snapshot()['unknown'])
        self.service.set_recipes([112])
        self.service.tick()
        self.assertFalse(self.service.snapshot()['running'])
        self.assertTrue(self.service.snapshot()['unknown'])
        self.assertEqual(self.service.snapshot()['selected_recipe_ids'], [112])
        self.service.start()
        self.service.start()
        self.assertFalse(self.lobby.bridge.closed)

        def new_bridge():
            self.assertTrue(self.lobby.bridge.closed)
            resumed = Lobby(self.client, self.clock)
            resumed.cooldowns = dict(self.lobby.cooldowns)
            resumed.making = list(self.lobby.making)
            self.resumed_lobby = resumed
            return True

        with patch.object(self.service, '_attach', side_effect=new_bridge):
            self.service.tick()
        self.assertEqual(len(self.lobby.mutations()), 1)
        self.assertFalse(self.service.snapshot()['unknown'])
        self.assertEqual([row[0] for row in self.resumed_lobby.requests[:3]], [
            'syncServerTime', 'getHomelandBuildData', 'getGameCoolDownInfo'])
        self.assertEqual(self.resumed_lobby.mutations(), [])
        self.clock.now += 3600
        self.service.tick()
        self.assertEqual([row[:2] for row in self.resumed_lobby.mutations()], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [112])])

    def test_resume_during_read_only_refresh_waits_for_next_worker_tick_and_stop_cancels(self):
        def queue_resume(name, values):
            if name == 'getHomelandBuildData':
                self.service.set_recipes([112])
                self.service.start()
        self.lobby.on_send = queue_resume
        with patch.object(self.service, 'start_listening'), patch.object(self.service.chest, 'request_refresh'):
            self.service.request_refresh()
        self.service.tick()
        self.assertEqual(self.lobby.mutations(), [])
        self.service.stop_workbench()
        self.service.tick()
        self.assertEqual(self.lobby.mutations(), [])
        self.assertEqual(self.service.snapshot()['selected_recipe_ids'], [112])

    def test_new_uncertain_make_during_resume_requires_another_explicit_resume(self):
        def lose_make_ack(lobby, name):
            if name == 'makeHomelandFormula':
                lobby.reply = False

        self.lobby.on_send = lambda name, _: lose_make_ack(self.lobby, name)
        self.start()
        self.assertTrue(self.service.snapshot()['unknown'])
        resumed_lobby = Lobby(self.client, self.clock)
        resumed_lobby.on_send = lambda name, _: lose_make_ack(resumed_lobby, name)
        self.service.start()
        self.service.tick()

        self.assertTrue(self.service.snapshot()['unknown'])
        self.assertFalse(self.service.snapshot()['running'])
        self.assertIs(self.client.bridge, resumed_lobby.bridge)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual([row[:2] for row in resumed_lobby.mutations()], [('makeHomelandFormula', [113])])

    def test_invalidation_preserves_known_choices_for_display_only(self):
        self.client.refresh()
        self.client.invalidate('重新登录')
        state = self.service.snapshot()
        self.assertEqual(set(state['last_unlocked']), {9, 112, 113, 114})
        self.assertTrue(all(recipe['unlocked'] is None for recipe in state['recipes']))
        self.assertFalse(self.client.unlocked)
        with self.assertRaisesRegex(RuntimeError, '同步'):
            self.client.make(113)
        self.assertEqual(self.lobby.mutations(), [])

    def test_partial_send_blocks_resume(self):
        self.lobby.on_send = lambda name, values: setattr(self.lobby, 'fail_send', name == 'makeHomelandFormula')
        self.start()
        self.assertTrue(self.service.snapshot()['unknown'])
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_wrong_recipe_ack_does_not_confirm_selected_recipe(self):
        def wrong_reply(name, values):
            if name == 'makeHomelandFormula':
                self.lobby.receive('callbackMakeHomelandFormula', [1, 114])
                self.lobby.reply = False
        self.lobby.on_send = wrong_reply
        self.start()
        self.assertTrue(self.service.snapshot()['unknown'])
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_stop_during_send_never_starts_next_round(self):
        self.lobby.on_send = lambda name, values: self.service.stop() if name == 'makeHomelandFormula' else None
        self.start()
        self.clock.now += 3600
        self.service.tick()
        self.assertFalse(self.service.snapshot()['running'])
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_application_close_during_refresh_preserves_resume_intent(self):
        saved = {}
        self.service.persist_state = lambda state: saved.update(state)
        self.lobby.on_send = lambda name, values: self.service.close() if name == 'syncServerTime' else None
        self.start()
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['recipe_ids'], [113])
        self.assertEqual(self.lobby.mutations(), [])

    def test_interrupted_status_refresh_does_not_block_recovery(self):
        self.lobby.on_send = lambda name, values: self.client.stop() if name == 'syncServerTime' else None
        with self.assertRaises(InterruptedError):
            self.client.refresh()
        self.assertFalse(self.client.unknown)

    def test_disconnect_waits_and_resumes_from_fresh_account_state(self):
        self.start()
        self.client.invalidate('大厅连接已断开')
        self.service.tick()
        self.assertTrue(self.service.snapshot()['running'])
        self.assertTrue(self.service.snapshot()['resume_enabled'])
        self.assertFalse(self.service.snapshot()['ready'])
        self.assertEqual(len(self.lobby.mutations()), 1)
        resumed_lobby = Lobby(self.client, self.clock)
        resumed_lobby.cooldowns = dict(self.lobby.cooldowns)
        resumed_lobby.making = self.lobby.making[:]
        self.clock.now += 5
        self.service.tick()
        self.assertTrue(self.service.snapshot()['ready'])
        self.assertEqual(resumed_lobby.mutations(), [])
        self.assertEqual(self.service.snapshot()['next_action_in'], 3595)

    def test_missing_lobby_is_polled_until_saved_recipe_can_resume(self):
        self.client.bridge = None
        self.service.start(113)
        with patch('macroflow.services.homeland.lobby_pid', return_value=None):
            self.service.tick()
        self.assertTrue(self.service.snapshot()['running'])
        resumed_lobby = Lobby(self.client, self.clock)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_attach_failure_retries_without_disabling_saved_recipe(self):
        self.service.start(113)
        with patch.object(self.service, '_attach', side_effect=OSError('connection unavailable')) as attach:
            self.service.tick()
            self.service.tick()
        self.assertEqual(attach.call_count, 1)
        self.assertTrue(self.service.snapshot()['running'])
        self.assertTrue(self.service.snapshot()['resume_enabled'])
        self.assertEqual(self.lobby.mutations(), [])
        resumed_lobby = Lobby(self.client, self.clock)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_failed_connection_cleanup_still_invalidates_and_schedules_retry(self):
        self.service.start(113)
        with patch.object(self.service, '_attach', side_effect=ConnectionError('connection unavailable')), \
                patch.object(self.lobby.bridge, 'close', side_effect=OSError('detach unavailable')):
            self.service.tick()
        self.assertTrue(self.service.snapshot()['running'])
        self.assertFalse(self.service.snapshot()['ready'])
        self.assertIn('connection unavailable', self.service.snapshot()['status'])
        self.assertIn('detach unavailable', self.service.snapshot()['status'])
        self.assertEqual(self.lobby.mutations(), [])
        resumed_lobby = Lobby(self.client, self.clock)
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [])
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_readonly_refresh_timeout_reconnects_without_replaying_mutations(self):
        self.lobby.reply = False
        self.start()
        self.assertTrue(self.service.snapshot()['running'])
        self.assertFalse(self.service.snapshot()['unknown'])
        self.assertEqual(self.lobby.mutations(), [])
        resumed_lobby = Lobby(self.client, self.clock)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_readonly_send_failure_retries_after_the_broken_connection_is_released(self):
        self.lobby.fail_send = True
        self.start()
        self.assertTrue(self.service.snapshot()['running'])
        self.assertFalse(self.service.snapshot()['unknown'])
        self.assertEqual(self.lobby.mutations(), [])
        resumed_lobby = Lobby(self.client, self.clock)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_no_saved_enabled_recipe_never_resumes_or_consumes(self):
        self.assertFalse(self.service.resume())
        self.service.tick()
        self.assertFalse(self.service.snapshot()['running'])
        self.assertEqual(self.lobby.requests, [])

    def test_saved_recipe_without_loop_state_claims_and_continues_without_start(self):
        from macroflow.services.homeland import HomelandService
        self.lobby.cooldowns[113] = {
            'tid': 113, 'dateline': self.lobby.server_time() - 3660000,
        }
        self.lobby.making = [113]
        service = HomelandService(client=self.client, clock=self.clock, selected_recipe_ids=[113])
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.resume())
        service.tick()
        self.assertEqual([row[:2] for row in self.lobby.mutations()], [
            ('onGameCoolDownCompleted', [113]), ('makeHomelandFormula', [113])])
        self.clock.now += 3600
        service.tick()
        self.assertEqual(service.snapshot()['cycles'], 2)
        self.assertEqual(service.snapshot()['next_action_in'], 3600)
        service.close()

    def test_new_application_resumes_saved_selection_even_after_previous_stop(self):
        from macroflow.services.homeland import HomelandService
        service = HomelandService(client=self.client, clock=self.clock, selected_recipe_ids=[113],
                                  resume_state={'enabled': False, 'recipe_ids': [113]})
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.resume())
        service.tick()
        self.assertEqual(self.lobby.mutations(), [('makeHomelandFormula', [113], 100.0)])
        service.close()

    def test_explicit_stop_keeps_saved_selection_stopped_during_current_application(self):
        from macroflow.services.homeland import HomelandService
        service = HomelandService(client=self.client, clock=self.clock, selected_recipe_ids=[113])
        with patch.object(service, 'start_listening'):
            service.resume()
        service.stop_workbench()
        self.assertFalse(service.resume())
        service.tick()
        self.assertEqual(self.lobby.requests, [])
        service.close()

    def test_login_change_during_first_refresh_waits_for_fresh_connection(self):
        def login_changed(name, values):
            if name == 'syncServerTime':
                self.lobby.receive('callBackLoginSuccess', [])
        self.lobby.on_send = login_changed
        self.start()
        self.assertTrue(self.service.snapshot()['running'])
        self.assertTrue(self.service.snapshot()['resume_enabled'])
        self.assertEqual(self.lobby.mutations(), [])
        resumed_lobby = Lobby(self.client, self.clock)
        self.clock.now += 5
        self.service.tick()
        self.assertEqual(resumed_lobby.mutations(), [('makeHomelandFormula', [113], 105)])

    def test_application_owned_listener_resumes_saved_recipe_and_closes_cleanly(self):
        from macroflow.services.homeland import HomelandService
        attached = threading.Event()
        saved = {}
        with patch.object(HomelandService, '_attach', side_effect=lambda: attached.set() or False):
            service = HomelandService(client=self.client, clock=self.clock, autostart=True,
                resume_state={'enabled': True, 'recipe_ids': [113]},
                persist_state=lambda state: saved.update(state))
            try:
                self.assertTrue(service.resume())
                self.assertTrue(attached.wait(2), 'resident listener did not check the connection')
            finally:
                service.close()
        self.assertFalse(service.listener.is_alive())
        self.assertTrue(saved['enabled'])
        self.assertEqual(saved['recipe_ids'], [113])
        self.assertEqual(self.lobby.mutations(), [])

    def test_snapshot_failure_is_reported_without_crashing_the_resident_tick(self):
        self.service.start(113)
        with patch.object(self.client, 'snapshot', side_effect=RuntimeError('snapshot unavailable')):
            self.service.tick()
        self.assertFalse(self.service.snapshot()['running'])
        self.assertIn('snapshot unavailable', self.service.snapshot()['status'])
        self.assertEqual(self.lobby.mutations(), [])

    def test_malformed_cooldown_cannot_enable_crafting(self):
        self.client.refresh()
        self.lobby.receive('callbackGetGameCoolDownInfo', [[{'tid': 113, 'dateline': float('nan')} ]])
        self.assertFalse(self.service.snapshot()['ready'])

    def test_malformed_server_timezone_cannot_enable_crafting(self):
        self.client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [1800000000000, 'bad']})
        self.assertFalse(self.client.ready)

    def test_readonly_refresh_does_not_clear_unknown_outcome(self):
        self.lobby.on_send = lambda name, values: setattr(self.lobby, 'reply', name != 'makeHomelandFormula')
        self.start()
        self.lobby.on_send = None
        self.lobby.reply = True
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.client.refresh()
        self.assertTrue(self.service.snapshot()['unknown'])
        self.assertEqual(len(self.lobby.mutations()), 1)

    def test_new_connection_and_fresh_state_can_resolve_unknown_outcome(self):
        self.lobby.on_send = lambda name, values: setattr(self.lobby, 'reply', name != 'makeHomelandFormula')
        self.start()
        self.assertTrue(self.service.snapshot()['unknown'])
        self.client.invalidate('大厅连接已断开')
        self.client.stopped.clear()
        self.lobby.on_send = None
        self.lobby.reply = True
        self.lobby.bridge.session = SimpleNamespace(detach=lambda: None)
        self.client.refresh()
        self.assertFalse(self.service.snapshot()['unknown'])

    def test_nonmatching_cooldown_id_is_used_for_claim_group(self):
        self.start(9)
        self.assertEqual(self.lobby.mutations()[0][:2], ('makeHomelandFormula', [9]))
        self.clock.now += 60
        self.service.tick()
        self.assertEqual(self.lobby.mutations()[1][:2], ('onGameCoolDownCompleted', [117]))


if __name__ == '__main__':
    unittest.main()
