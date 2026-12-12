"""Fake RPC transport; no game requests, processes or GUI objects."""
from contextlib import nullcontext
import unittest
from types import SimpleNamespace

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.rift_dispatch_client import RiftDispatchClient
from tests.test_rift_dispatch import task


class DispatchClientTests(unittest.TestCase):
    def setUp(self):
        self.client = RiftDispatchClient(timeout=.01)
        self.client.catalog = {'tasks': [task(1)], 'conditions': {
            '10': {'id': 10, 'group': 1, 'gunSpiritConditions': []}},
            'upgrades': {'1': {'expLine': 61000, 'level': 0,
                'outputs': [{'teamNum': 1, 'slotNum': 2, 'unlockTaskLv': 1, 'accRate': 0}]}},
            'monthlyCardInfo': {'1': {'reduceExpeditionTime': 300}}}
        self.sent = []
        self.reply = True
        self.running = {}
        self.client.bridge = SimpleNamespace(session=object(), master_socket='master', pid=7, send=self.send)

    def receive(self, name, *values):
        self.client.receive({'functionName': name, 'parameters': list(values)})

    @staticmethod
    def profile(uid):
        return {'rpgBean': {'uid': uid, 'silver': 100000, 'normalActionPoint': 5000,
                            'challengeNumRecord': {}}, 'rpgCompletedGameDifficultyIdArray': [1],
                'monthlyCardBean': {'timeExpired': 2000000}}

    def send(self, role, name, params, stopped, *, before_post=None, post_scope=None, **kwargs):
        with post_scope if post_scope is not None else nullcontext():
            if before_post is not None and not before_post():
                return False
            self.sent.append((name, params))
        if not self.reply:
            return
        if name == 'syncServerTime':
            self.receive('callBackSyncServerTime', 1000000, 0)
        elif name == 'getClientRpgUserInfo':
            self.receive('callbackGetClientRpgUserInfo', self.profile(99))
        elif name == 'getExpeditionTaskBeans':
            self.receive('callbackGetExpeditionTaskBeans', self.running)
        elif name == 'getUpgradeInfo':
            self.receive('callbackGetUpgradeInfo', params[0], [])
        elif name == 'queryExpeditionConditions':
            self.receive('callbackQueryExpeditionConditions', {str(key): 10 for key in params[0]})
        elif name == 'expediteTask':
            bean = {'startTime': 1000, 'count': params[1], 'gunSpiritIds': [5001]}
            self.running[str(params[0])] = bean
            self.receive('callbackExpediteTask', 1, params[0], bean)
        elif name == 'acquireExpeditionReward':
            self.running.pop(str(params[0]), None)
            self.receive('callbackAcquireExpeditionReward', 1, params[0], [])
        else:
            self.fail(name)

    def test_exact_queries_start_and_completed_claim(self):
        self.client.refresh()
        self.client.query_conditions([1])
        self.assertEqual(self.client.upgrade['teamNum'], 1)
        self.assertEqual(self.client.monthly_rate(), .7)
        context = self.client.mutation_context()
        self.client.dispatch(1, 100, ['123456789'], member_templates=['5001'], context=context)
        self.assertEqual(self.client.tasks[1]['gunSpiritIds'], ['5001'])
        self.client.claim(1, context=context)
        self.assertEqual(self.client.tasks, {})
        self.assertIn(('expediteTask', [1, 100, ['123456789']]), self.sent)
        self.assertIn(('acquireExpeditionReward', [1]), self.sent)

    def test_wrong_task_or_template_cannot_ack_and_unknown_mutation_does_not_block_reads(self):
        self.client.refresh()
        original = self.client.bridge.send
        def wrong(role, name, params, stopped, **kwargs):
            if name == 'expediteTask':
                self.receive('callbackExpediteTask', 1, 999,
                             {'startTime': 1000, 'count': 100, 'gunSpiritIds': ['5001']})
                self.receive('callbackExpediteTask', 1, 1,
                             {'startTime': 1000, 'count': 100, 'gunSpiritIds': ['5002']})
            else:
                original(role, name, params, stopped, **kwargs)
        self.client.bridge.send = wrong
        with self.assertRaises(TimeoutError):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=self.client.mutation_context())
        self.assertTrue(self.client.unknown)
        self.client.refresh()
        self.assertTrue(self.client.unknown)
        with self.assertRaises(RuntimeError):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=self.client.mutation_context())

    def test_upgrade_response_must_match_system_and_condition_response_must_cover_requested_ids(self):
        self.client.refresh()
        def unrelated(role, name, params, stopped, **kwargs):
            if name == 'getUpgradeInfo':
                self.receive('callbackGetUpgradeInfo', 'otherSystem', [])
            elif name == 'queryExpeditionConditions':
                self.receive('callbackQueryExpeditionConditions', {})
        self.client.bridge.send = unrelated
        with self.assertRaises(TimeoutError):
            self.client.query_conditions([1])
        self.assertFalse(self.client.unknown)

    def test_account_change_before_send_is_not_a_consumption(self):
        from macroflow.execution.adventure_bridge import SendContextChanged
        self.client.refresh()
        context = self.client.mutation_context()
        self.client.user['uid'] = 100
        before = len(self.sent)
        with self.assertRaises(SendContextChanged):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=context)
        self.assertEqual(len(self.sent), before)
        self.assertFalse(self.client.unknown)

    def test_verified_new_master_profile_clears_only_the_previous_accounts_login_stamp(self):
        bridge = self.client.bridge = AdventureBridge(self.client, require_unity=False)
        bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
        login = {'functionName': 'callBackLoginSuccess', 'parameters': [
            {'userId': 99, 'loginId': 1, 'storageMap': {}}]}
        bridge.observe('master', 'in', login, 2001)
        self.receive('callbackGetClientRpgUserInfo', self.profile(99))
        first_stamp = self.client.login_stamp
        self.assertIsNotNone(first_stamp)

        bridge.socket_closed('rpg')
        self.assertIsNone(self.client.user)
        self.assertEqual(self.client.login_stamp, first_stamp)
        profile = {'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [self.profile(100)]}
        bridge.observe('other', 'in', profile, 2002)
        self.assertIsNone(self.client.user)
        self.assertEqual(self.client.login_stamp, first_stamp)

        bridge.observe('master', 'in', profile, 2001)
        self.assertEqual(self.client.user['uid'], 100)
        self.assertIsNone(self.client.login_stamp)

    def test_same_uid_relogin_keeps_the_new_login_stamp_through_profile_sync(self):
        self.receive('callBackLoginSuccess', {'userId': 99, 'loginId': 1, 'storageMap': {}})
        self.receive('callbackGetClientRpgUserInfo', self.profile(99))
        previous = self.client.login_stamp

        self.receive('callBackLoginSuccess', {'userId': 99, 'loginId': 2, 'storageMap': {}})
        current = self.client.login_stamp
        self.assertIsNotNone(current)
        self.assertNotEqual(previous, current)
        self.receive('callbackGetClientRpgUserInfo', self.profile(100))
        self.assertIsNone(self.client.user)
        self.assertEqual(self.client.login_stamp, current)
        self.receive('callbackGetClientRpgUserInfo', self.profile(99))
        self.assertEqual(self.client.user['uid'], 99)
        self.assertEqual(self.client.login_stamp, current)

    def test_invalidation_before_bridge_send_does_not_leave_unsent_unknown(self):
        from macroflow.execution.adventure_bridge import SendContextChanged
        self.client.refresh()
        def changed(*args, **kwargs):
            self.client.invalidate('changed')
            raise SendContextChanged('not sent')
        self.client.bridge.send = changed
        with self.assertRaises(SendContextChanged):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=self.client.mutation_context())
        self.assertFalse(self.client.unknown)

    def test_account_change_while_waiting_to_post_aborts_without_consumption(self):
        self.client.refresh()
        context = self.client.mutation_context()
        send = self.client.bridge.send

        def changed(role, name, params, stopped, *, before_post=None, **kwargs):
            self.client.invalidate('changed')
            if before_post is not None and not before_post():
                return False
            return send(role, name, params, stopped, **kwargs)

        self.client.bridge.send = changed
        with self.assertRaises(InterruptedError):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=context)
        self.assertFalse(self.running)
        self.assertFalse(self.client.unknown)

    def test_late_success_receipt_is_retained_while_readonly_refresh_is_allowed(self):
        self.client.refresh()
        self.reply = False
        with self.assertRaises(TimeoutError):
            self.client.dispatch(1, 100, ['123'], member_templates=['5001'], context=self.client.mutation_context())
        self.receive('callbackExpediteTask', 1, 1, {'startTime': 1000, 'count': 100, 'gunSpiritIds': ['5001']})
        self.assertEqual(self.client.unresolved['code'], 1)
        self.assertEqual(self.client.tasks[1]['count'], 100)


if __name__ == '__main__':
    unittest.main()
