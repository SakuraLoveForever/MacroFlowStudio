"""普通角斗场按真实大厅回包驱动；全部使用内存服务器，不接触游戏。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from hypothesis import example, given, settings, strategies as st

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_protocol import FrameStream, encode_rpc
from macroflow.execution.normal_arena_sweep import NormalArenaSweep
from macroflow.services.normal_arena import NormalArenaService


class NormalArenaLiveStateTests(unittest.TestCase):
    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(floor=34021, used=0, challenges=0, epoch_delta=1)
    @given(floor=st.sampled_from(list(range(34011, 34102, 10))), used=st.integers(0, 9),
           challenges=st.integers(0, 3), epoch_delta=st.integers(1, 5))
    def test_38e3f109_generation_revokes_cached_floor_and_send_context(
            self, floor, used, challenges, epoch_delta):
        client, state, receive = self.fixture(floor=floor, used=used, challenges=challenges)
        client.clock = lambda: 100.0
        client.refresh()
        context, scope, generation = client.mutation_context(), client._scope(), client.generation
        client.generation += epoch_delta
        self.assertNotEqual(client.mutation_context(), context)
        self.assertNotEqual(client._scope(), scope)
        self.assertIsNone(client.current_floor())
        with self.assertRaises(SendContextChanged):
            client._prepare_floor(context)
        # Positive remaining raid quota is a premise of this public stale-context check.
        with self.assertRaises(SendContextChanged):
            client.sweep(1, floor=floor, context=context, refresh=False)
        self.assertEqual(self.mutations(client), [])
        client.invalidate('connection generation changed')
        self.assertEqual(client.generation, generation + epoch_delta + 1)
        receive('callBackGetRpgArenaInfo', [dict(userId=7, raceType=18901,
                currentDifficultId=floor, challengeNum=challenges, perfect=True)])
        self.assertIsNone(client.current_floor())
        self.assertIsNone(client.arena)
        self.assertIsNone(client.user)

    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(floor=0, used=0, challenges=1, count=1)
    @example(floor=0, used=0, challenges=0, count=1)
    @example(floor=34021, used=0, challenges=1, count=1)
    @given(floor=st.sampled_from([0, *range(34011, 34102, 10)]), used=st.integers(0, 9),
           challenges=st.integers(0, 3), count=st.integers(1, 10))
    def test_38e3f109_prepare_resets_only_empty_with_quota_and_is_idempotent(
            self, floor, used, challenges, count):
        client, state, _ = self.fixture(floor=floor, used=used, challenges=challenges)
        client.clock = lambda: 100.0
        client.refresh()
        context = client.mutation_context()
        if floor == 0 and challenges == 0:
            with self.assertRaisesRegex(RuntimeError, '今日挑战次数已用完'):
                client._prepare_floor(context)
            with self.assertRaisesRegex(RuntimeError, '今日'):
                client.sweep_auto(count)
            self.assertEqual(self.mutations(client), [])
            return
        expected_floor = floor or 34011
        prepared = client._prepare_floor(context)
        self.assertEqual(prepared['id'], expected_floor)
        self.assertIs(client._prepare_floor(context), prepared)
        expected_resets = [('resetRpgArenaData', [18901])] if floor == 0 else []
        self.assertEqual(self.mutations(client), expected_resets)
        # The real caller requires remaining raids; used is deliberately 0..9, not 10.
        expected_count = min(count, 10 - used)
        self.assertEqual(client.sweep_auto(count), (expected_floor, expected_count))
        self.assertEqual(self.mutations(client), expected_resets + [
            ('raidRpgBattleField', [expected_floor, 1, expected_count])])
        self.assertEqual(state['used'], used + expected_count)
        self.assertFalse(client.unknown)

    @settings(max_examples=100, deadline=None, derandomize=True)
    @example(floor=34021, used=0, revised_used=0, challenges=0, scope_change='none')
    @example(floor=34021, used=0, revised_used=0, challenges=0, scope_change='account')
    @given(floor=st.sampled_from([0, *range(34011, 34102, 10)]),
           used=st.integers(0, 10), revised_used=st.integers(0, 10), challenges=st.integers(0, 3),
           scope_change=st.sampled_from(['none', 'account', 'day']))
    def test_38e3f109_server_floor_ignores_raid_quota_and_rejects_changed_scope(
            self, floor, used, revised_used, challenges, scope_change):
        client, state, _ = self.fixture(floor=floor, used=used, challenges=challenges)
        client.clock = lambda: 100.0
        client.refresh()
        observed = client.current_floor()
        self.assertEqual(None if observed is None else observed['id'], floor or None)
        client.user['raidNumRecord']['34012'] = revised_used
        self.assertIs(client.current_floor(), observed)
        if scope_change == 'account':
            client.user['uid'] += 1
        elif scope_change == 'day':
            client.server_ms += 86_400_000
        self.assertIs(client.current_floor(), observed if scope_change == 'none' else None)
        self.assertEqual(self.mutations(client), [])

    def fixture(self, *, floor=0, used=0, challenges=1):
        client = NormalArenaSweep(timeout=.001)
        client.bridge = SimpleNamespace(session=object(), pid=4321, master_socket='master', send=Mock())
        state = dict(floor=floor, used=used, challenges=challenges)

        def record():
            return dict(userId=7, raceType=18901, currentDifficultId=state['floor'],
                        challengeNum=state['challenges'], perfect=True)

        def receive(name, values):
            client.receive(dict(functionName=name, parameters=values))

        def send(role, name, params, stopped, **options):
            if options.get('before_post') is not None:
                options['before_post']()
            if name == 'syncServerTime':
                receive('callBackSyncServerTime', [1_000_000, 0])
            elif name == 'getClientRpgUserInfo':
                receive('callbackGetClientRpgUserInfo', [{
                    'rpgBean': dict(uid=7, lv=100, vipExpireTimestamp=0,
                                    challengeNumRecord={}, raidNumRecord={'34012': state['used']}),
                    'rpgCompletedGameDifficultyIdArray': list(range(34011, 34102, 10))}])
            elif name == 'getRpgArenaInfo':
                receive('callBackGetRpgArenaInfo', [record()])
            elif name == 'resetRpgArenaData':
                self.assertEqual(params, [18901])
                state.update(floor=34011, challenges=0)
                receive('callbackResetRpgArenaData', [1, record()])
            elif name == 'raidRpgBattleField':
                self.assertEqual(params, [state['floor'], 1, params[2]])
                state['used'] += params[2]
                state['floor'] = state['floor'] + 10 if state['floor'] < 34101 else 0
                # The current server pushes next-floor state before the reward receipt.
                receive('callBackGetRpgArenaInfo', [record()])
                receive('callbackRaidRpgBattleField', [34012, params[2], 0, 0, 0, 0, 0, 0, ['4-16600-1-0']])
            else:
                self.fail(f'unexpected RPC: {name}')

        client.bridge.send.side_effect = send
        return client, state, receive

    def mutations(self, client):
        return [(call.args[1], call.args[2]) for call in client.bridge.send.call_args_list
                if call.args[1] in ('resetRpgArenaData', 'raidRpgBattleField')]

    def test_arena_rpc_codec_and_master_routing_accept_native_response(self):
        for name, params in [('getRpgArenaInfo', []), ('resetRpgArenaData', [18901])]:
            message, = FrameStream().feed(encode_rpc(name, params))
            self.assertEqual(message['functionName'], name)
        client, state, receive = self.fixture(floor=34061)
        client.refresh()
        bridge = AdventureBridge(client, require_unity=False)
        bridge.master_socket = 'master'
        state['floor'] = 34091
        message = dict(functionName='callBackGetRpgArenaInfo', parameters=[
            dict(userId=7, raceType=18901, currentDifficultId=34091, challengeNum=0, perfect=True)])
        bridge.observe('other', 'in', message, 443)
        self.assertEqual(client.current_floor()['id'], 34061)
        bridge.observe('master', 'in', message, 443)
        self.assertEqual(client.current_floor()['id'], 34091)

    def test_current_floor_comes_from_server_not_daily_raid_count(self):
        client, state, _ = self.fixture(floor=34071, used=0, challenges=0)
        client.refresh()
        self.assertEqual(client.current_floor()['id'], 34071)
        self.assertEqual(client.sweep_auto(), (34071, 1))
        self.assertEqual(self.mutations(client), [('raidRpgBattleField', [34071, 1, 1])])
        self.assertEqual(client.current_floor()['id'], 34081)

    def test_zero_progress_initializes_once_then_uses_confirmed_current_floor(self):
        client, state, _ = self.fixture()
        self.assertEqual(client.sweep_auto(), (34011, 1))
        self.assertEqual(client.sweep_auto(), (34021, 1))
        self.assertEqual(self.mutations(client), [
            ('resetRpgArenaData', [18901]), ('raidRpgBattleField', [34011, 1, 1]),
            ('raidRpgBattleField', [34021, 1, 1])])
        self.assertEqual(client.used_raids(), 2)

    def test_unavailable_initialization_and_daily_quota_do_not_reset_or_raid(self):
        for used, challenges in [(0, 0), (10, 1)]:
            with self.subTest(used=used, challenges=challenges):
                client, state, _ = self.fixture(used=used, challenges=challenges)
                self.assertEqual(client.sweep_progress(), [])
                self.assertEqual(self.mutations(client), [])

    def test_progress_finishes_when_server_has_no_current_floor_or_challenge(self):
        client, state, _ = self.fixture(floor=34091, used=0, challenges=0)
        self.assertEqual(client.sweep_progress(), [(34091, 1), (34101, 1)])
        self.assertEqual(client.used_raids(), 2)
        self.assertEqual(client.remaining(), 0)
        self.assertEqual(len(self.mutations(client)), 2)

    def test_reset_timeout_keeps_unknown_and_never_sends_a_raid_or_reset_again(self):
        client, state, _ = self.fixture()
        original = client.bridge.send.side_effect
        client.bridge.send.side_effect = lambda role, name, *args, **kwargs: (
            None if name == 'resetRpgArenaData' else original(role, name, *args, **kwargs))
        with self.assertRaises(TimeoutError):
            client.sweep_auto()
        self.assertTrue(client.unknown)
        with self.assertRaisesRegex(RuntimeError, '上次扫荡结果未知'):
            client.sweep_auto()
        self.assertEqual(self.mutations(client), [('resetRpgArenaData', [18901])])

    def test_unmatched_reset_receipt_cannot_initialize_or_acknowledge(self):
        for changes in [dict(userId=8), dict(raceType=18902)]:
            with self.subTest(changes=changes):
                client, state, receive = self.fixture()
                original = client.bridge.send.side_effect
                def send(role, name, *args, **kwargs):
                    if name != 'resetRpgArenaData':
                        return original(role, name, *args, **kwargs)
                    record = dict(userId=7, raceType=18901, currentDifficultId=34011,
                                  challengeNum=0, perfect=True)
                    record.update(changes)
                    receive('callbackResetRpgArenaData', [1, record])
                client.bridge.send.side_effect = send
                with self.assertRaises(TimeoutError):
                    client.sweep_auto()
                self.assertTrue(client.unknown)
                self.assertEqual(self.mutations(client), [('resetRpgArenaData', [18901])])

    def test_reset_business_rejection_is_not_reported_as_a_success_or_raid(self):
        client, state, receive = self.fixture()
        original = client.bridge.send.side_effect
        def send(role, name, *args, **kwargs):
            if name == 'resetRpgArenaData':
                receive('callbackResetRpgArenaData', [-2, None])
            else:
                return original(role, name, *args, **kwargs)
        client.bridge.send.side_effect = send
        with self.assertRaisesRegex(RuntimeError, '挑战次数已用完'):
            client.sweep_auto()
        self.assertFalse(client.unknown)
        self.assertEqual(self.mutations(client), [('resetRpgArenaData', [18901])])

    def test_invalidation_discards_floor_and_old_account_records(self):
        client, state, receive = self.fixture(floor=34051)
        client.refresh()
        client.invalidate('account changed')
        self.assertIsNone(client.current_floor())
        receive('callBackGetRpgArenaInfo', [dict(userId=7, raceType=18901,
                currentDifficultId=34081, challengeNum=0, perfect=True)])
        self.assertIsNone(client.current_floor())
        self.assertEqual(self.mutations(client), [])

    def test_floor_change_at_send_boundary_rejects_stale_raid(self):
        client, state, receive = self.fixture(floor=34031, challenges=0)
        client.refresh()
        def send(role, name, params, stopped, **options):
            receive('callBackGetRpgArenaInfo', [dict(userId=7, raceType=18901,
                    currentDifficultId=34041, challengeNum=0, perfect=True)])
            options['before_post']()
            self.fail('stale raid crossed send boundary')
        client.bridge.send.side_effect = send
        with self.assertRaises(SendContextChanged):
            client.sweep(floor=34031, refresh=False)
        self.assertFalse(client.unknown)

    def test_stale_caller_context_cannot_initialize_a_new_account(self):
        client, state, receive = self.fixture()
        client.refresh()
        old_context = client.mutation_context()
        client.user['uid'] = 8
        client._snapshot = client._scope()
        receive('callBackGetRpgArenaInfo', [dict(userId=8, raceType=18901,
                currentDifficultId=0, challengeNum=1, perfect=True)])
        client.bridge.send = Mock()
        with self.assertRaises(SendContextChanged):
            client.sweep(floor=34011, context=old_context, refresh=False)
        client.bridge.send.assert_not_called()
        self.assertFalse(client.unknown)

    def test_stop_after_confirmed_initialization_does_not_send_a_raid(self):
        client, state, _ = self.fixture()
        original = client.bridge.send.side_effect
        def send(role, name, *args, **kwargs):
            result = original(role, name, *args, **kwargs)
            if name == 'resetRpgArenaData':
                client.stop()
            return result
        client.bridge.send.side_effect = send
        with self.assertRaises(InterruptedError):
            client.sweep_auto()
        self.assertFalse(client.unknown)
        self.assertEqual(self.mutations(client), [('resetRpgArenaData', [18901])])

    def test_day_or_account_change_discards_a_previous_current_floor(self):
        for change in ('day', 'account'):
            with self.subTest(change=change):
                client, state, _ = self.fixture(floor=34071, challenges=0)
                client.refresh()
                if change == 'day':
                    client.server_ms += 86_400_000
                else:
                    client.user['uid'] = 8
                self.assertIsNone(client.current_floor())
                client.bridge.send.reset_mock()
                with self.assertRaises(SendContextChanged):
                    client.sweep(floor=34071, refresh=False)
                client.bridge.send.assert_not_called()

    def test_invalid_count_does_not_initialize(self):
        for count in (0, 11):
            with self.subTest(count=count):
                client, state, _ = self.fixture()
                with self.assertRaises(ValueError):
                    client.sweep_auto(count)
                client.bridge.send.assert_not_called()

    def test_account_change_during_floor_preparation_never_initializes_the_new_account(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                client, state, receive = self.fixture()
                client.refresh()
                old_context = client.mutation_context()
                client.refresh = Mock()
                original_prepare = client._prepare_floor
                mutations = []
                def send(role, name, params, stopped, **options):
                    options['before_post']()
                    mutations.append((name, params, client.user['uid']))
                    receive('callbackResetRpgArenaData', [1, dict(userId=8, raceType=18901,
                            currentDifficultId=34011, challengeNum=0)])
                def switch_then_prepare(*args, **kwargs):
                    receive('callBackLoginSuccess', [])
                    receive('callbackGetClientRpgUserInfo', [dict(rpgBean=dict(uid=8, lv=100,
                            vipExpireTimestamp=0, challengeNumRecord={}, raidNumRecord={}),
                            rpgCompletedGameDifficultyIdArray=[])])
                    receive('callBackGetRpgArenaInfo', [dict(userId=8, raceType=18901,
                            currentDifficultId=0, challengeNum=1)])
                    client.bridge.send.side_effect = send
                    return original_prepare(*args, **kwargs)
                client._prepare_floor = switch_then_prepare
                with self.assertRaises(SendContextChanged):
                    if automatic:
                        client.sweep_auto()
                    else:
                        client.sweep(floor=34011, context=old_context, refresh=False)
                self.assertEqual(mutations, [])
                self.assertFalse(client.unknown)

    def test_reset_rechecks_the_original_context_at_the_send_boundary(self):
        client, state, receive = self.fixture()
        client.refresh()
        def send(role, name, params, stopped, **options):
            receive('callBackLoginSuccess', [])
            receive('callbackGetClientRpgUserInfo', [dict(rpgBean=dict(uid=8, lv=100,
                    vipExpireTimestamp=0, challengeNumRecord={}, raidNumRecord={}),
                    rpgCompletedGameDifficultyIdArray=[])])
            receive('callBackGetRpgArenaInfo', [dict(userId=8, raceType=18901,
                    currentDifficultId=0, challengeNum=1)])
            options['before_post']()
            self.fail('reset crossed the original account boundary')
        client.bridge.send.side_effect = send
        client.refresh = Mock()
        with self.assertRaises(SendContextChanged):
            client.sweep_auto()
        self.assertFalse(client.unknown)

    def test_unknown_last_floor_never_becomes_completed_when_retried(self):
        client, state, receive = self.fixture(floor=34101, used=0, challenges=0)
        original_send = client.bridge.send.side_effect
        def missing_receipt(role, name, params, stopped, **options):
            if name == 'raidRpgBattleField':
                options['before_post']()
                state.update(floor=0, used=1)
                receive('callBackGetRpgArenaInfo', [dict(userId=7, raceType=18901,
                        currentDifficultId=0, challengeNum=0)])
            else:
                return original_send(role, name, params, stopped, **options)
        client.bridge.send.side_effect = missing_receipt
        service = NormalArenaService()
        service.client = client
        service._run(1, None)
        self.assertEqual(service.outcome, 'error')
        self.assertTrue(client.unknown)
        service._run(1, None)
        self.assertEqual(service.outcome, 'error')
        self.assertTrue(client.unknown)
        self.assertEqual(service.result, '')
        self.assertIn('结果未知', service.status)
        for run in (client.sweep_auto, client.sweep_progress):
            with self.assertRaisesRegex(RuntimeError, '结果未知'):
                run()
        self.assertEqual(self.mutations(client), [('raidRpgBattleField', [34101, 1, 1])])


if __name__ == '__main__':
    unittest.main()
