"""Deterministic sweep protocol and scheduling checks; no game or UI actions."""
import copy
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_sweep import AdventureSweepClient, load_catalog
from macroflow.services.adventure_sweep import AdventureSweepService
from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_protocol import encode_rpc


def user():
    return {'uid': 1, 'lv': 100, 'vipExpireTimestamp': 0,
            'challengeNumRecord': {}, 'raidNumRecord': {}}


class SweepProtocolTests(unittest.TestCase):
    def client(self):
        client = AdventureSweepClient(timeout=.001)
        client.bridge = SimpleNamespace(session=object(), pid=4321, master_socket='master', send=Mock())
        client.user = user()
        return client

    def test_catalog_covers_both_groups_and_exactly_one_day_membership(self):
        catalog = load_catalog()
        self.assertEqual(catalog['membership_tid'], 6467)
        self.assertEqual({r['group'] for r in catalog['levels']}, {'trial', 'forbidden'})
        self.assertEqual(len(catalog['levels']), 19)
        self.assertTrue(all(r['options'] for r in catalog['levels']))
        self.assertTrue(all(r['sandglass_tid'] > 0 for r in catalog['levels'] if r['group'] == 'trial'))

    def test_raid_serializes_difficulty_multiplier_and_count_and_matches_ack(self):
        client = self.client()
        level = client.catalog['levels'][0]
        diff = level['options'][0]
        context = client.mutation_context()
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [diff['raid_type'], 3, 0, 0, 0, 0, 0, 0, []]})
        client.raid(diff, 3, context=context)
        self.assertEqual(client.bridge.send.call_args.args[:3],
                         ('master', 'raidRpgBattleField', [diff['id'], 1, 3]))
        self.assertFalse(client.unknown)

    def test_wrong_raid_count_does_not_acknowledge_or_replay(self):
        client = self.client()
        diff = client.catalog['levels'][0]['options'][0]
        context = client.mutation_context()
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackRaidRpgBattleField',
            'parameters': [diff['raid_type'], 2, 0, 0, 0, 0, 0, 0, []]})
        with self.assertRaises(TimeoutError):
            client.raid(diff, 3, context=context)
        self.assertTrue(client.unknown)
        with self.assertRaises(RuntimeError):
            client.raid(diff, 3, context=context)
        client.bridge.send.assert_called_once()

    def test_membership_uses_the_exact_item_instance(self):
        client = self.client()
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackUseStorageItem', 'parameters': [77]})
        client.use_item('77', 1, context=client.mutation_context())
        self.assertEqual(client.bridge.send.call_args.args[2], ['77', 1])

    def test_sandglass_waits_for_its_stage_quota_update_on_the_master_socket(self):
        client = self.client()
        bridge = AdventureBridge(client)
        bridge.session, bridge.script, bridge.master_socket = object(), Mock(), 'master'
        client.bridge = bridge
        client.user['challengeNumRecord'] = {'1001': 3, '1002': 3}

        def respond(*args, **kwargs):
            bridge.observe('master', 'in', {'functionName': 'callbackUseStorageItem', 'parameters': [77]}, 443)
            self.assertFalse(client.pending['done'])
            for socket, record in [('other', {'1001': 2, '1002': 3}),
                                   ('master', {'1001': 3, '1002': 2}),
                                   ('master', {'1001': 2, '1002': 2})]:
                self.assertFalse(client.pending['done'])
                bridge.observe(socket, 'in', {'functionName': 'onChangeRpgBeanPropertyValue',
                                             'parameters': ['challengeNumRecord', record]}, 443)

        bridge._send_packet = Mock(side_effect=respond)
        client.use_item('77', 1, context=client.mutation_context(), quota_type=1001)
        self.assertEqual(bridge._send_packet.call_args.args[1], encode_rpc('useStorageItem', ['77', 1]))
        self.assertEqual(client.user['challengeNumRecord']['1001'], 2)
        self.assertFalse(client.unknown)

    def test_query_timeout_does_not_mark_a_mutation_unknown(self):
        client = self.client()
        with self.assertRaises(TimeoutError):
            client.refresh()
        self.assertFalse(client.unknown)

    def test_other_item_instance_cannot_acknowledge_membership_use(self):
        client = self.client()
        client.bridge.send.side_effect = lambda *args, **kwargs: client.receive({
            'functionName': 'callbackUseStorageItem', 'parameters': [88]})
        with self.assertRaises(TimeoutError):
            client.use_item('77', 1, context=client.mutation_context())
        self.assertTrue(client.unknown)

    def test_account_change_cannot_acknowledge_old_raid(self):
        client = self.client()
        diff = client.catalog['levels'][0]['options'][0]
        context = client.mutation_context()
        def send(*args, **kwargs):
            client.invalidate('changed account')
            client.receive({'functionName': 'callbackRaidRpgBattleField',
                            'parameters': [diff['raid_type'], 3, 0, 0, 0, 0, 0, 0, []]})
        client.bridge.send.side_effect = send
        with self.assertRaises(InterruptedError):
            client.raid(diff, 3, context=context)
        self.assertTrue(client.unknown)

    def test_account_change_before_send_rejects_without_uncertain_outcome(self):
        client = self.client()
        diff = client.catalog['levels'][0]['options'][0]
        context = client.mutation_context()
        client.user['uid'] = 2
        with self.assertRaises(SendContextChanged):
            client.raid(diff, 3, context=context)
        client.bridge.send.assert_not_called()
        self.assertFalse(client.unknown)

    def test_bridge_rechecks_context_at_socket_selection(self):
        client = self.client()
        bridge = AdventureBridge(client)
        bridge.session, bridge.script, bridge.master_socket = object(), Mock(), 'master'
        client.bridge = bridge
        context = client.mutation_context()
        bridge._send_packet = Mock()
        original = bridge.send
        def changed_before_socket_selection(*args, **kwargs):
            client.invalidate('account changed before transmission')
            return original(*args, **kwargs)
        bridge.send = changed_before_socket_selection
        with self.assertRaises(SendContextChanged):
            client.raid(client.catalog['levels'][0]['options'][0], 3, context=context)
        bridge._send_packet.assert_not_called()
        self.assertFalse(client.unknown)

    def test_integral_numbers_are_normalized_before_account_and_quota_tracking(self):
        client = self.client()
        bean = user()
        bean.update(uid=77.0, lv=100.0, vipExpireTimestamp=99999.0,
                    challengeNumRecord={1001: 2.0})
        client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
            'rpgBean': bean, 'rpgCompletedGameDifficultyIdArray': []}]})
        self.assertIs(type(client.user['uid']), int)
        self.assertEqual(client.user['challengeNumRecord'], {'1001': 2})

    def test_missing_quota_push_queries_only_user_and_keeps_confirmed_raids(self):
        client = self.client()
        diff = client.catalog['levels'][0]['options'][0]
        quota, raid_type = str(diff['quota_type']), str(diff['raid_type'])
        server_user = user()
        server_user['raidNumRecord'][raid_type] = 4

        def send(role, name, params, *args, **kwargs):
            replies = {'syncServerTime': ('callBackSyncServerTime', [1_000_000, 0]),
                       'getClientRpgUserInfo': ('callbackGetClientRpgUserInfo', [{
                           'rpgBean': server_user, 'rpgCompletedGameDifficultyIdArray': []}]),
                       'raidRpgBattleField': ('callbackRaidRpgBattleField', [int(raid_type), 3, 0, 0, 0, 0, 0, 0, []])}
            function, values = replies[name]
            client.receive({'functionName': function, 'parameters': values})

        client.bridge.send.side_effect = send
        client.refresh()
        client.raid(diff, 3, context=client.mutation_context())
        with patch('macroflow.execution.adventure_sweep.QUOTA_PUSH_GRACE_SECONDS', 0):
            with self.assertRaisesRegex(RuntimeError, '更新本批挑战次数'):
                client.refresh(reuse=True)
            with self.assertRaises(SendContextChanged):
                client.use_item('77', 1, context=client.mutation_context(), quota_type=int(quota))
            server_user['challengeNumRecord'][quota] = 3
            client.refresh(reuse=True)

        self.assertFalse(client.unknown)
        self.assertEqual(client.user['raidNumRecord'][raid_type], 7)
        self.assertEqual([call.args[1] for call in client.bridge.send.call_args_list],
                         ['syncServerTime', 'getClientRpgUserInfo', 'raidRpgBattleField',
                          'getClientRpgUserInfo', 'getClientRpgUserInfo'])

    def test_cached_snapshot_requires_full_sync_on_new_day_or_connection(self):
        client = self.client()
        now = [0]
        client.clock = lambda: now[0]
        server_user = user()
        server_user['raidNumRecord']['10001'] = 43

        def send(role, name, params, *args, **kwargs):
            if name == 'syncServerTime':
                client.receive({'functionName': 'callBackSyncServerTime',
                                'parameters': [57_599_900 + int(now[0] * 1000), 0]})
            else:
                client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgBean': server_user, 'rpgCompletedGameDifficultyIdArray': []}]})

        client.bridge.send.side_effect = send
        client.refresh()
        client.refresh(reuse=True)
        self.assertEqual(client.bridge.send.call_count, 2)

        now[0] = .2  # Cross midnight UTC+8 while the sample is still fresh.
        with self.assertRaises(SendContextChanged):
            client.raid(client.catalog['levels'][0]['options'][0], 3, context=client.mutation_context())
        server_user['raidNumRecord'].clear()
        client.refresh(reuse=True)
        self.assertEqual(client.user['raidNumRecord'], {})
        client.bridge.session = object()
        client.refresh(reuse=True)
        self.assertEqual([call.args[1] for call in client.bridge.send.call_args_list],
                         ['syncServerTime', 'getClientRpgUserInfo'] * 3)

    def test_manual_raid_requires_a_fresh_read_before_the_next_sandglass(self):
        client = self.client()
        diff = client.catalog['levels'][0]['options'][0]
        quota, raid_type = str(diff['quota_type']), str(diff['raid_type'])
        server_user = user()
        server_user['challengeNumRecord'][quota] = 3
        server_user['raidNumRecord'][raid_type] = 99

        def send(role, name, params, *args, **kwargs):
            if name == 'syncServerTime':
                client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [1_000_000, 0]})
            else:
                self.assertEqual(name, 'getClientRpgUserInfo')
                client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{
                    'rpgBean': server_user, 'rpgCompletedGameDifficultyIdArray': []}]})

        client.bridge.send.side_effect = send
        client.refresh()
        server_user['raidNumRecord'][raid_type] = 100
        client.receive({'functionName': 'callbackRaidRpgBattleField',
                        'parameters': [int(raid_type), 1, 0, 0, 0, 0, 0, 0, []]})
        with self.assertRaises(SendContextChanged):
            client.use_item('77', 1, context=client.mutation_context(), quota_type=int(quota))
        client.refresh(reuse=True)

        self.assertEqual(client.user['raidNumRecord'][raid_type], 100)
        self.assertEqual([call.args[1] for call in client.bridge.send.call_args_list],
                         ['syncServerTime', 'getClientRpgUserInfo', 'getClientRpgUserInfo'])


class SweepServiceTests(unittest.TestCase):
    def service(self, *, state=None, vip=False, full=False):
        client = Mock(unknown=False)
        catalog = copy.deepcopy(load_catalog())
        if not full:
            catalog['levels'] = [next(r for r in catalog['levels'] if r['group'] == group)
                                 for group in ('trial', 'forbidden')]
        client.catalog, client.user, client.completed = catalog, user(), set()
        client.user['vipExpireTimestamp'] = 99999 if vip else 0
        for level in catalog['levels']:
            client.completed.add(level['options'][0]['id'])
        client.server_now.return_value = 1_000_000
        client.bridge = SimpleNamespace(pid=4321, session=object(), master_socket='master')
        client.stopped = threading.Event()
        client.sent_mutations = []
        client.mutation_context.side_effect = lambda: (0, client.user['uid'],
                                                     client.bridge.session, client.bridge.master_socket)
        items = [{'id': '77', 'type': 3, 'tid': 6467, 'amount': 1}]
        for index, level in enumerate(catalog['levels'], 100):
            items.append({'id': str(index), 'type': 3, 'tid': level['sandglass_tid'], 'amount': 100})
        warehouse = SimpleNamespace(bridge=SimpleNamespace(pid=4321),
            inventory=SimpleNamespace(snapshot=lambda: {'ready': True, 'live': True, 'items': items}))

        def raid(diff, count, *, context):
            if context != client.mutation_context():
                raise SendContextChanged('account changed')
            client.sent_mutations.append(('raid', diff['id'], count))
            q = client.user['challengeNumRecord']
            q[str(diff['quota_type'])] = q.get(str(diff['quota_type']), 0) + count
            raids = client.user['raidNumRecord']
            raids[str(diff['raid_type'])] = raids.get(str(diff['raid_type']), 0) + count
        client.raid.side_effect = raid

        def use(instance, count, *, context, quota_type=None):
            if context != client.mutation_context():
                raise SendContextChanged('account changed')
            client.sent_mutations.append(('item', instance, count))
            row = next(r for r in items if r['id'] == instance)
            row['amount'] -= count
            if quota_type is None:
                client.user['vipExpireTimestamp'] = 99999
            else:
                q = str(quota_type)
                client.user['challengeNumRecord'][q] = max(0, client.user['challengeNumRecord'].get(q, 0) - count)
        client.use_item.side_effect = use
        service = AdventureSweepService(client=client, warehouse=warehouse,
            state=state, persist_state=Mock(), clock=lambda: 0)
        service._attach = lambda: True
        return service, client, items

    def drain(self, service):
        for _ in range(1500):
            service.next_poll = 0
            service.tick()
            if not service.running:
                return
        self.fail('sweep failed to finish')

    def test_all_levels_get_three_free_and_only_trials_get_ninety_seven_quick(self):
        service, client, _ = self.service()
        logs = []
        service.on_log = logs.append
        service.start({'trial': True, 'forbidden': True}, listen=False)
        self.drain(service)
        self.assertIn('开始扫荡：勇者试炼、禁区', logs[0])
        self.assertTrue(any('已确认 1 天冒险会员生效' in line for line in logs))
        self.assertEqual(sum('会员免费扫荡 3 次已确认' in line for line in logs), 2)
        self.assertTrue(any('快速扫荡' in line and '次已确认' in line for line in logs))
        self.assertIn('扫荡完成', logs[-1])
        self.assertEqual(client.use_item.call_args_list[0].args, ('77', 1))
        for row in service.snapshot()['rows']:
            self.assertEqual((row['free'], row['quick']), (3, 97 if row['group'] == 'trial' else 0))
        self.assertEqual(sum(c.args[1] for c in client.raid.call_args_list), 103)
        previous = client.raid.call_count
        service.start({'trial': True, 'forbidden': True}, listen=False)
        self.drain(service)
        self.assertEqual(client.raid.call_count, previous)

    def test_existing_membership_never_consumes_a_membership_card(self):
        service, client, _ = self.service(vip=True)
        service.start({'trial': True}, listen=False)
        self.drain(service)
        self.assertTrue(all(c.kwargs.get('quota_type') for c in client.use_item.call_args_list))

    def test_no_one_day_card_waits_and_never_uses_another_duration(self):
        service, client, items = self.service()
        items[0].update(tid=5106, amount=10)
        service.start({'trial': True}, listen=False)
        service.tick()
        client.use_item.assert_not_called()
        client.raid.assert_not_called()
        self.assertIn('1天', service.status)

    def test_saved_confirmations_survive_service_recreation(self):
        service, _, _ = self.service(vip=True)
        service.start({'trial': True}, listen=False)
        self.drain(service)
        restored, client, _ = self.service(state=service.state(), vip=True)
        restored.start({'trial': True}, listen=False)
        self.drain(restored)
        client.raid.assert_not_called()

    def test_saved_quick_batch_reconciles_against_server_total_and_continues(self):
        service, client, _ = self.service(vip=True, full=True)
        level = next(level for level in client.catalog['levels'] if level['id'] == 1002)
        client.catalog['levels'] = [level]
        diff = level['options'][0]
        root = service._root()
        root['rows'][str(level['id'])] = {'free': 3, 'quick': 48, 'free_closed': False}
        root['pending'] = '堕落废墟 quick × 3'
        client.user['raidNumRecord'][str(diff['raid_type'])] = 54

        service.start({'trial': True}, listen=False)
        self.drain(service)

        checkpoints = [call.args[0]['progress'][service.current_key]
                       for call in service.persist_state.call_args_list]
        self.assertTrue(any(checkpoint['pending'] is None
                            and checkpoint['rows'][str(level['id'])]['quick'] == 51
                            for checkpoint in checkpoints))
        self.assertEqual(sum(call.args[1] for call in client.raid.call_args_list), 46)
        self.assertEqual(root['rows'][str(level['id'])]['quick'], 97)

    def test_uncertain_raid_defers_only_its_stage_without_replay(self):
        service, client, _ = self.service(vip=True)
        trial, forbidden = client.catalog['levels']
        trial_diff, forbidden_diff = trial['options'][0], forbidden['options'][0]
        trial_raid_type = str(trial_diff['raid_type'])
        client.user['raidNumRecord'][trial_raid_type] = 10
        raid = client.raid.side_effect

        def timeout_trial(diff, count, *, context):
            if diff == trial_diff:
                client.unknown = True
                raise TimeoutError('unconfirmed')
            raid(diff, count, context=context)

        client.raid.side_effect = timeout_trial
        service.start({'trial': True, 'forbidden': True}, listen=False)
        service.tick()
        self.assertTrue(service.running)
        client.raid.assert_called_once()
        self.drain(service)
        self.assertEqual(client.sent_mutations, [('raid', forbidden_diff['id'], 3)])
        self.assertIn(trial['name'], service.status)
        self.assertIn('跳过', service.status)

        restored, later, _ = self.service(state=service.state(), vip=True)
        later.user['raidNumRecord'][trial_raid_type] = 10
        restored.start({'trial': True}, listen=False)
        self.drain(restored)
        later.raid.assert_not_called()
        later.use_item.assert_not_called()

        later.user['raidNumRecord'][trial_raid_type] = 13
        restored.start({'trial': True}, listen=False)
        self.drain(restored)
        self.assertEqual(sum(call.args[1] for call in later.raid.call_args_list), 87)
        self.assertEqual(restored.rows[0]['free'], 3)

    def test_pending_membership_waits_without_using_a_second_card(self):
        service, client, _ = self.service()
        root = service._root()
        root['pending'] = '使用1天会员卡'
        service.start({'forbidden': True}, listen=False)
        service.tick()

        self.assertFalse(service.running)
        client.use_item.assert_not_called()
        client.raid.assert_not_called()

        client.user['vipExpireTimestamp'] = 99999
        service.start({'forbidden': True}, listen=False)
        self.drain(service)
        self.assertIsNone(root['pending'])
        client.use_item.assert_not_called()
        self.assertEqual(len(client.sent_mutations), 1)

    def test_pending_sandglass_uses_confirmed_quota_without_spending_it_again(self):
        for restored_quota in (0, 3):
            with self.subTest(restored_quota=restored_quota):
                service, client, items = self.service(vip=True)
                service.start({'trial': True}, listen=False)
                service.tick()
                service.stop()
                level = client.catalog['levels'][0]
                diff = level['options'][0]
                root = service.progress[service.current_key]
                root['pending'] = '恢复 ' + level['name'] + ' 挑战次数'
                client.user['challengeNumRecord'][str(diff['quota_type'])] = 3 - restored_quota
                client.unknown = True
                items[1]['amount'] = 0

                service.start({'trial': True}, listen=False)
                self.drain(service)

                client.use_item.assert_not_called()
                self.assertEqual(root['rows'][str(level['id'])]['quick'], restored_quota)
                self.assertIsNone(root['pending'])
                self.assertEqual(str(level['id']) in root.get('deferred', {}), not restored_quota)

    def test_timed_out_sandglass_reconciles_quota_and_caps_stale_inventory(self):
        service, client, items = self.service(vip=True)
        level = client.catalog['levels'][0]
        diff = level['options'][0]
        items[1]['amount'] = 3

        def timeout_after_restoring_quota(*_args, **_kwargs):
            client.user['challengeNumRecord'][str(diff['quota_type'])] = 0
            client.unknown = True
            raise TimeoutError('unconfirmed')

        client.use_item.side_effect = timeout_after_restoring_quota
        service.start({'trial': True}, listen=False)
        self.drain(service)

        client.use_item.assert_called_once()
        self.assertEqual(service.rows[0]['quick'], 3)
        self.assertIsNone(service.progress[service.current_key]['pending'])

    def test_stop_after_raid_ack_saves_progress_and_allows_same_day_restart(self):
        service, fixture, _ = self.service(vip=True)
        client = service.client = AdventureSweepClient(clock=lambda: 0)
        client.catalog, client.user, client.completed = fixture.catalog, fixture.user, fixture.completed
        client.server_ms = 1_000_000
        client.refresh = Mock()
        client.bridge = fixture.bridge
        level = client.catalog['levels'][0]
        diff = level['options'][0]

        def acknowledge_and_stop(*_args, **_kwargs):
            client.receive({'functionName': 'callbackRaidRpgBattleField',
                            'parameters': [diff['raid_type'], 3, 0, 0, 0, 0, 0, 0, []]})
            service.stop()

        client.bridge.send = Mock(side_effect=acknowledge_and_stop)
        service.start({'trial': True}, listen=False)
        service.tick()
        saved = service.persist_state.call_args.args[0]
        root = next(iter(saved['progress'].values()))
        self.assertFalse(service.running)
        self.assertFalse(client.unknown)
        self.assertIsNone(root['pending'])
        self.assertEqual(root['rows'][str(level['id'])]['free'], 3)

        restored, later, _ = self.service(state=saved, vip=True)
        restored.start({'trial': True}, listen=False)
        self.drain(restored)
        self.assertEqual(sum(call.args[1] for call in later.raid.call_args_list), 97)

    def test_failed_progress_write_prevents_consuming_requests(self):
        service, client, _ = self.service(vip=True)
        service.start({'trial': True}, listen=False)
        service.persist_state.side_effect = OSError('disk unavailable')
        service.tick()
        client.raid.assert_not_called()
        client.use_item.assert_not_called()
        self.assertFalse(service.running)

    def test_failed_pending_reconciliation_write_stops_before_other_stages(self):
        service, client, _ = self.service(vip=True)
        trial = client.catalog['levels'][0]
        root = service._root()
        root['pending'] = f"{trial['name']} free × 3"
        service.start({'trial': True, 'forbidden': True}, listen=False)
        service.persist_state.side_effect = OSError('disk unavailable')
        service.tick()

        self.assertFalse(service.running)
        self.assertIn('保存扫荡进度失败', service.status)
        client.raid.assert_not_called()
        client.use_item.assert_not_called()

    def test_idle_refresh_queries_but_does_not_consume_items_or_sweep(self):
        service, client, _ = self.service(vip=True)
        service.start_listening = Mock()
        service.request_refresh()
        service.tick()
        client.refresh.assert_called_once()
        client.raid.assert_not_called()
        client.use_item.assert_not_called()

    def test_cached_instances_allow_verified_sweeping_after_late_application_start(self):
        service, client, items = self.service()
        service.warehouse.inventory.snapshot = lambda: {'ready': True, 'live': False, 'items': items}
        service.start({'trial': True}, listen=False)
        self.drain(service)
        self.assertEqual(client.use_item.call_args_list[0].args, ('77', 1))
        self.assertEqual(service.snapshot()['rows'][0]['quick'], 97)

    def test_quick_target_reserves_free_raids_before_capping_by_stock(self):
        for stock in (0, 1, 2, 50, 97, 100):
            with self.subTest(stock=stock):
                service, client, items = self.service(vip=True)
                items[1]['amount'] = stock
                service.start({'trial': True}, listen=False)
                self.drain(service)
                row = service.snapshot()['rows'][0]
                self.assertEqual(row['free'], 3)
                self.assertEqual(row['quick'], min(97, stock))
                self.assertEqual(row['quick_target'], min(97, stock))
                self.assertEqual(row['target'], 3 + min(97, stock))
                self.assertFalse(service.running)

    def test_quick_target_can_fill_server_limit_when_free_challenges_were_used_without_raids(self):
        for stock in (98, 110):
            with self.subTest(stock=stock):
                service, client, items = self.service(vip=True)
                diff = client.catalog['levels'][0]['options'][0]
                client.user['challengeNumRecord'][str(diff['quota_type'])] = 3
                items[1]['amount'] = stock
                service.start({'trial': True}, listen=False)
                self.drain(service)

                expected = min(100, stock)
                row = service.snapshot()['rows'][0]
                self.assertEqual((row['free'], row['quick'], row['target']), (0, expected, expected))
                self.assertEqual(sum(call.args[1] for call in client.use_item.call_args_list), expected)

    def test_confirmed_quick_batches_continue_without_waiting_for_next_poll(self):
        service, client, _ = self.service(vip=True)
        service.start({'trial': True}, listen=False)

        for _ in range(5):
            self.assertTrue(service.tick())

        self.assertEqual([(kind, count) for kind, _, count in client.sent_mutations],
                         [('raid', 3), ('item', 3), ('raid', 3), ('item', 3), ('raid', 3)])

    def test_quick_sweep_uses_pushes_instead_of_querying_between_batches(self):
        service, fixture, items = self.service(vip=True)
        client = service.client = AdventureSweepClient(timeout=.01, clock=lambda: 0)
        client.catalog, client.bridge = fixture.catalog, fixture.bridge
        diff = client.catalog['levels'][0]['options'][0]
        quota, raid_type = str(diff['quota_type']), str(diff['raid_type'])
        server_user = copy.deepcopy(fixture.user)
        requests = []

        def reply(name, params):
            client.receive({'functionName': name, 'parameters': params})

        def push_quota():
            reply('onChangeRpgBeanPropertyValue', ['challengeNumRecord', server_user['challengeNumRecord']])

        def send(role, name, params, *args, **kwargs):
            requests.append(name)
            if name == 'syncServerTime':
                reply('callBackSyncServerTime', [1_000_000, 0])
            elif name == 'getClientRpgUserInfo':
                reply('callbackGetClientRpgUserInfo', [{'rpgBean': server_user,
                      'rpgCompletedGameDifficultyIdArray': [diff['id']]}])
            elif name == 'useStorageItem':
                self.assertEqual(params[0], items[1]['id'])
                items[1]['amount'] -= params[1]
                server_user['challengeNumRecord'][quota] -= params[1]
                push_quota()
            elif name == 'raidRpgBattleField':
                count = params[2]
                used = server_user['challengeNumRecord'].get(quota, 0) + count
                self.assertLessEqual(used, 3)
                server_user['challengeNumRecord'][quota] = used
                total = server_user['raidNumRecord'].get(raid_type, 0) + count
                server_user['raidNumRecord'][raid_type] = total
                if total % 2:
                    push_quota()
                reply('callbackRaidRpgBattleField', [int(raid_type), count, 0, 0, 0, 0, 0, 0, []])
                if not total % 2:
                    push_quota()

        client.bridge.send = Mock(side_effect=send)
        service.start({'trial': True}, listen=False)
        self.drain(service)

        self.assertEqual(service.snapshot()['rows'][0]['quick'], 97)
        self.assertEqual(requests, ['syncServerTime', 'getClientRpgUserInfo', 'raidRpgBattleField']
                         + ['useStorageItem', 'raidRpgBattleField'] * 33)

    def test_max_is_selected_after_this_stages_free_raids_are_confirmed(self):
        service, client, items = self.service(vip=True)
        diff = client.catalog['levels'][0]['options'][0]
        client.user['raidNumRecord'][str(diff['raid_type'])] = 31
        items[1]['amount'] = 1
        service.start({'trial': True}, listen=False)
        service.tick()
        self.assertEqual(client.sent_mutations, [('raid', diff['id'], 3)])

        items[1]['amount'] = 178
        self.drain(service)

        row = service.snapshot()['rows'][0]
        self.assertEqual((row['free'], row['quick'], row['quick_target']), (3, 66, 66))
        self.assertEqual(sum(call.args[1] for call in client.use_item.call_args_list), 66)

    def test_next_stage_waits_for_current_stages_max_sweep(self):
        service, client, items = self.service(vip=True)
        first, next_stage = (level['options'][0]['id'] for level in client.catalog['levels'])
        items[1]['amount'] = 2
        service.warehouse.inventory.snapshot = lambda: {'ready': False}
        service.start({'trial': True, 'forbidden': True}, listen=False)
        service.tick()
        service.tick()

        self.assertEqual(client.sent_mutations, [('raid', first, 3)])
        service.warehouse.inventory.snapshot = lambda: {'ready': True, 'items': items}
        self.drain(service)
        self.assertEqual(client.sent_mutations, [
            ('raid', first, 3), ('item', '100', 2), ('raid', first, 2), ('raid', next_stage, 3)])

    def test_max_uses_available_quota_after_free_phase_even_without_sandglasses(self):
        service, client, items = self.service(vip=True)
        diff = client.catalog['levels'][0]['options'][0]
        items[1]['amount'] = 0
        service.start({'trial': True}, listen=False)
        service.tick()
        client.user['challengeNumRecord'][str(diff['quota_type'])] = 1

        self.drain(service)

        client.use_item.assert_not_called()
        self.assertEqual(client.sent_mutations, [('raid', diff['id'], 3), ('raid', diff['id'], 2)])

    def test_exhausted_free_phase_stays_closed_while_max_waits_for_inventory(self):
        service, client, items = self.service(vip=True)
        diff = client.catalog['levels'][0]['options'][0]
        quota = str(diff['quota_type'])
        client.user['challengeNumRecord'][quota] = 3
        items[1]['amount'] = 0
        service.warehouse.inventory.snapshot = lambda: {'ready': False}
        service.start({'trial': True}, listen=False)
        service.tick()

        client.user['challengeNumRecord'][quota] = 1
        service.warehouse.inventory.snapshot = lambda: {'ready': True, 'items': items}
        self.drain(service)

        row = service.snapshot()['rows'][0]
        self.assertEqual((row['free'], row['quick']), (0, 2))
        client.use_item.assert_not_called()

    def test_continuous_quick_sweep_skips_a_depleted_stack_before_warehouse_update(self):
        service, client, items = self.service(vip=True)
        items[1]['amount'] = 3
        items.append({**items[1], 'id': '999'})
        stale_items = copy.deepcopy(items)
        service.warehouse.inventory.snapshot = lambda: {'ready': True, 'items': stale_items}
        service.start({'trial': True}, listen=False)

        self.drain(service)

        self.assertEqual([call.args for call in client.use_item.call_args_list], [('100', 3), ('999', 3)])
        self.assertEqual(service.snapshot()['rows'][0]['quick'], 6)

    def test_manual_quick_raid_reduces_remaining_server_limit_before_spending(self):
        service, client, _ = self.service(vip=True)
        diff = client.catalog['levels'][0]['options'][0]
        client.user['challengeNumRecord'][str(diff['quota_type'])] = 3
        client.user['raidNumRecord'][str(diff['raid_type'])] = 4

        service.start({'trial': True}, listen=False)
        self.drain(service)

        self.assertEqual(service.snapshot()['rows'][0]['quick'], 96)
        self.assertEqual(sum(call.args[1] for call in client.use_item.call_args_list), 96)
        self.assertEqual(client.user['raidNumRecord'][str(diff['raid_type'])], 100)

    def test_server_cap_still_applies_when_warehouse_sync_is_interrupted(self):
        service, client, _ = self.service(vip=True)
        diff = client.catalog['levels'][0]['options'][0]
        service.start({'trial': True}, listen=False)
        service.tick()  # Free raids.
        service.tick()  # Select MAX, then restore the first batch.
        self.assertEqual(client.use_item.call_count, 1)
        client.use_item.reset_mock()
        client.raid.reset_mock()

        service.warehouse.inventory.snapshot = lambda: {'ready': False}
        client.user['raidNumRecord'][str(diff['raid_type'])] = 99
        self.drain(service)

        client.use_item.assert_not_called()
        self.assertEqual(sum(call.args[1] for call in client.raid.call_args_list), 1)

    def test_reserved_restore_quota_is_not_lost_when_remaining_items_are_consumed_elsewhere(self):
        service, client, items = self.service(vip=True)
        items[1]['amount'] = 50
        service.start({'trial': True}, listen=False)
        service.tick()  # Free 3.
        service.next_poll = 0
        service.tick()  # Restore 3; those credits are already owned even if other items disappear.
        items[1]['amount'] = 0
        self.drain(service)
        row = service.snapshot()['rows'][0]
        self.assertEqual(row['quick'], 3)
        self.assertEqual(row['quick_target'], 3)

    def test_spent_reserved_quota_is_reconciled_before_restart_with_zero_items(self):
        service, client, items = self.service(vip=True)
        items[1]['amount'] = 3
        service.start({'trial': True}, listen=False)
        service.tick()
        service.next_poll = 0
        service.tick()
        service.stop()
        diff = client.catalog['levels'][0]['options'][0]
        client.user['challengeNumRecord'][str(diff['quota_type'])] = diff['quota_max']
        service.start({'trial': True}, listen=False)
        self.drain(service)
        row = service.snapshot()['rows'][0]
        self.assertEqual(row['quick_target'], 0)
        self.assertEqual(row['quick'], 0)
        self.assertFalse(service.running)

    def test_all_nineteen_unlocked_levels_are_drained_with_the_final_group_limits(self):
        service, client, _ = self.service(vip=True, full=True)
        service.start({'trial': True, 'forbidden': True}, listen=False)
        self.drain(service)
        rows = service.snapshot()['rows']
        self.assertEqual(len(rows), 19)
        self.assertTrue(all(r['free'] == 3 and r['quick'] == (97 if r['group'] == 'trial' else 0) for r in rows))
        self.assertEqual(sum(c.args[1] for c in client.raid.call_args_list), 12 * 100 + 7 * 3)

    def test_switching_account_during_progress_save_cannot_spend_on_replacement_account(self):
        service, client, _ = self.service(vip=True)
        def switch_during_save(state):
            if any(root['pending'] for root in state['progress'].values()):
                client.user = user()
                client.user['uid'] = 2
        service.persist_state.side_effect = switch_during_save
        service.start({'trial': True}, listen=False)
        service.tick()
        self.assertEqual(client.sent_mutations, [])
        root = next(iter(service.progress.values()))
        self.assertIsNone(root['pending'])
        self.assertEqual(root['rows']['1001']['free'], 0)


class SweepPanelTests(unittest.TestCase):
    def test_panel_starts_both_legacy_groups_without_mainline(self):
        from macroflow.ui.qt.adventure_sweep_dialog import AdventureSweepWindow
        service = Mock()
        service.snapshot.return_value = {'running': False, 'busy': False}
        panel = SimpleNamespace(service=service, checks={
            'trial': Mock(isChecked=Mock(return_value=True)),
            'forbidden': Mock(isChecked=Mock(return_value=True)),
            'mainline': Mock(isChecked=Mock(return_value=False)),
            'normal_arena': Mock(isChecked=Mock(return_value=False))},
            status_label=Mock(), refresh=Mock())
        AdventureSweepWindow.toggle(panel)
        service.start.assert_called_once_with({'trial': True, 'forbidden': True})

    def test_f12_and_app_shutdown_stop_and_close_sweep(self):
        from macroflow.ui.qt.context import AppContext
        service = Mock()
        context = SimpleNamespace(adventure_sweep_service=service, _append_log=Mock(),
            recovery=Mock(), playback=Mock(), interval_plugins=Mock())
        AppContext.stop(context)
        service.stop.assert_called_once()
        AppContext.close_adventure_sweep(context)
        service.close.assert_called_once()
        self.assertIsNone(context.adventure_sweep_service)
