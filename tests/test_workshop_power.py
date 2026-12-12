import unittest
from threading import RLock
from unittest.mock import Mock, patch

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_protocol import encode_rpc
from macroflow.execution.workshop_power import (
    PendingPower, PowerState, PowerUnavailable, PowerUncertain, WorkshopPowerClient,
)


def packet(name, *parameters):
    return {'functionName': name, 'parameters': list(parameters)}


def profile(**changes):
    return {'uid': 1, 'lv': 108, 'sup_slv': 9, 'sup_lv': 2,
            'sup_lv_exp': 0, 'silver': 10000.0, **changes}


class FakeBridge:
    def __init__(self, client, *, require_unity):
        self.client = client
        self.lock = RLock()
        self.session = object()
        self.pid = None
        self.process_identity = (19, 100.0)
        self.master_socket = 'master'
        self.socket_tokens = {'master': 7}
        self.profiles = [profile(), profile(sup_lv_exp=100, silver=5000.0)]
        self.receipt = packet('onUpdateRpgBody', 'lv', 1, False)
        self.before_mutation = lambda: None
        self.sent = []

    def connect(self, pid):
        self.pid = pid

    def send(self, role, name, params, stopped, *, before_post, expected_context):
        with self.lock:
            if name == 'updateRpgBody':
                self.before_mutation()
            if expected_context is not None and self.client.mutation_context() != expected_context:
                raise SendContextChanged('大厅连接变化')
            self.assert_before_post(before_post)
            self.sent.append((role, name, params))
            if name == 'getClientRpgUserInfo':
                self.client.receive(packet('callbackGetClientRpgUserInfo', {'rpgBean': self.profiles.pop(0)}))
            elif self.receipt is not None:
                self.client.receive(self.receipt)

    @staticmethod
    def assert_before_post(before_post):
        if before_post is None or not before_post():
            raise AssertionError('power requests require a pre-post boundary')

    def close(self):
        self.session = None


class PowerUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.client = WorkshopPowerClient(timeout=.02)
        self.bridge = FakeBridge(self.client, require_unity=False)
        lobby_pid = patch('macroflow.execution.workshop_power.lobby_pid', return_value=19)
        bridge = patch('macroflow.execution.workshop_power.AdventureBridge', return_value=self.bridge)
        lobby_pid.start()
        bridge.start()
        self.addCleanup(lobby_pid.stop)
        self.addCleanup(bridge.stop)
        self.addCleanup(self.client.close)

    def test_runs_one_normal_action_with_matching_receipt_and_fresh_profile(self):
        result = self.client.run_one()
        self.assertEqual((result.before.exp, result.after.exp, result.critical), (0, 100, False))
        self.assertEqual([name for _, name, _ in self.bridge.sent], [
            'getClientRpgUserInfo', 'updateRpgBody', 'getClientRpgUserInfo',
        ])
        self.assertEqual(self.bridge.sent[1], ('master', 'updateRpgBody', ['lv']))

    def test_validates_cost_level_and_cap_before_posting(self):
        for changes in ({'silver': 4999.0}, {'lv': 92}, {'sup_lv': 10}, {'sup_slv': 10}):
            with self.subTest(changes=changes):
                self.bridge.profiles = [profile(**changes)]
                self.bridge.sent.clear()
                with self.assertRaises(PowerUnavailable):
                    self.client.run_one()
                self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo'])

    def test_socket_change_or_observed_balance_change_prevents_post(self):
        def change_socket():
            self.bridge.socket_tokens['master'] += 1

        def change_balance():
            self.client.receive(packet('onChangeRpgBeanPropertyValue', 'silver', 4999.0))

        for change in (change_balance, change_socket):
            with self.subTest(change=change.__name__):
                self.bridge.profiles = [profile()]
                self.bridge.sent.clear()
                self.bridge.before_mutation = change
                with self.assertRaises(InterruptedError):
                    self.client.run_one()
                self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo'])

    def test_false_or_unrelated_receipt_never_counts_as_success(self):
        self.bridge.receipt = packet('onUpdateRpgBody', 'slv', 1, False)
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo', 'updateRpgBody'])

    def test_matching_callback_does_not_confirm_a_mismatched_debit(self):
        self.bridge.profiles[1] = profile(sup_lv_exp=100, silver=5001.0)
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        self.assertEqual(sum(name == 'updateRpgBody' for _, name, _ in self.bridge.sent), 1)

    def test_success_receipt_rechecks_one_stale_profile_without_resending(self):
        self.bridge.profiles.insert(1, profile())
        with patch('macroflow.execution.workshop_power.PROFILE_REFRESH_DELAY', 0):
            result = self.client.run_one()
        self.assertEqual(result.after.exp, 100)
        self.assertEqual([name for _, name, _ in self.bridge.sent], [
            'getClientRpgUserInfo', 'updateRpgBody', 'getClientRpgUserInfo', 'getClientRpgUserInfo',
        ])

    def test_unchanged_confirmation_is_bounded_and_retains_pending_write(self):
        self.bridge.profiles = [profile()] * 3
        with patch('macroflow.execution.workshop_power.PROFILE_REFRESH_DELAY', 0):
            with self.assertRaises(PowerUncertain) as raised:
                self.client.run_one()
        self.assertIsNotNone(raised.exception.pending)
        self.assertEqual(len(self.bridge.sent), 4)
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        self.assertEqual(len(self.bridge.sent), 4)

    def test_final_stage_reports_fully_maxed(self):
        self.bridge.profiles = [profile(sup_lv=10)]
        with self.assertRaisesRegex(PowerUnavailable, '^超能强化已满级$'):
            self.client.run_one()
        self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo'])

    def test_reconciliation_only_reads_and_rejects_wrong_account_or_delta(self):
        pending = PendingPower(PowerState(1, 108, 9, 2, 0, 10000), 5000, None)
        for changes in ({'uid': 2, 'sup_lv_exp': 100, 'silver': 5000.0},
                        {'sup_lv_exp': 50, 'silver': 5000.0},
                        {'sup_lv_exp': 100, 'silver': 5001.0}):
            with self.subTest(changes=changes):
                self.bridge.profiles = [profile(**changes)]
                self.client._profile = None
                with self.assertRaises(PowerUncertain):
                    self.client.reconcile(pending)
        self.bridge.profiles = [profile(sup_lv_exp=100, silver=5000.0)]
        self.client.reconcile(pending)
        self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo'] * 4)

    def test_changed_account_after_post_leaves_result_uncertain(self):
        self.bridge.profiles[1] = profile(uid=2, sup_lv_exp=100, silver=5000.0)
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        with self.assertRaises(PowerUncertain):
            self.client.run_one()
        self.assertEqual(sum(name == 'updateRpgBody' for _, name, _ in self.bridge.sent), 1)

    def test_refused_request_ends_without_confirmation_query(self):
        self.bridge.receipt = packet('onUpdateRpgBody', 'lv', -1, False)
        with self.assertRaisesRegex(PowerUnavailable, '服务器拒绝'):
            self.client.run_one()
        self.assertEqual([name for _, name, _ in self.bridge.sent], ['getClientRpgUserInfo', 'updateRpgBody'])

    def test_noncritical_confirmation_requires_one_unit_of_progress(self):
        self.bridge.profiles[1] = profile(sup_lv_exp=200, silver=5000.0)
        with self.assertRaises(PowerUncertain):
            self.client.run_one()

    def test_confirmation_accepts_exp_rollover_at_one_level_up(self):
        self.bridge.profiles = [
            profile(sup_lv_exp=900),
            profile(sup_lv=3, sup_lv_exp=0, silver=5000.0),
        ]
        self.assertEqual(self.client.run_one().after.level, 3)

    def test_confirmation_rejects_inexact_exp_rollover(self):
        self.bridge.profiles = [
            profile(sup_lv_exp=900),
            profile(sup_lv=3, sup_lv_exp=50, silver=5000.0),
        ]
        with self.assertRaises(PowerUncertain):
            self.client.run_one()

    def test_receipt_can_only_come_from_master_connection(self):
        listener = Mock()
        bridge = AdventureBridge(listener)
        bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
        receipt = packet('onUpdateRpgBody', 'lv', 1, False)
        bridge.observe('rpg', 'in', receipt, 1234)
        listener.receive.assert_not_called()
        bridge.observe('master', 'in', receipt, 1234)
        listener.receive.assert_called_once_with(receipt)

    def test_codec_and_bridge_exclude_breakthrough_and_unbound_writes(self):
        self.assertTrue(encode_rpc('updateRpgBody', ['lv']))
        with self.assertRaises(ValueError):
            encode_rpc('updateRpgBody', ['slv'])
        bridge = AdventureBridge(self.client)
        with self.assertRaisesRegex(ValueError, '账号连接'):
            bridge.send('rpg', 'updateRpgBody', ['lv'], self.client.stopped)
        with self.assertRaisesRegex(ValueError, '验证'):
            bridge.send('master', 'updateRpgBody', ['lv'], self.client.stopped)
