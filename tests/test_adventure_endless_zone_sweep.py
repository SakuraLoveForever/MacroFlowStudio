import copy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_sweep import AdventureSweepClient
from macroflow.services.adventure_sweep import AdventureSweepService


class EndlessZoneSweepTests(unittest.TestCase):
    def setUp(self):
        self.stamp = 1_000_000
        self.bean = {'uid': 12, 'lv': 100, 'vipExpireTimestamp': 99999,
                     'challengeNumRecord': {}, 'raidNumRecord': {}}
        self.profile = {'rpgBean': self.bean, 'rpgCompletedGameDifficultyIdArray': [],
                        'rpgInfinityRecordMap': {'14000': {'maxRpgInfinityWave': 10},
                                                 '14500': {'maxRpgInfinityWave': 20}}}
        self.items = [{'id': '781', 'type': 3, 'tid': 6467, 'amount': 1}]
        self.stock_account = 12
        self.warehouse = SimpleNamespace(bridge=SimpleNamespace(pid=234), inventory=SimpleNamespace(
            snapshot=lambda: {'ready': True, 'account_uid': self.stock_account, 'items': self.items}))
        self.mutations = []
        self.log = []
        self.raid_replies = True
        self.update_counters = True
        self.activate = True
        self.make_service()

    def make_service(self, state=None):
        self.client = AdventureSweepClient(timeout=.001)
        self.client.bridge = SimpleNamespace(pid=234, session=object(), master_socket='master',
                                             send=Mock(side_effect=self.send))
        self.service = AdventureSweepService(client=self.client, warehouse=self.warehouse,
                                             state=state, persist_state=Mock(), clock=lambda: 0,
                                             on_log=self.log.append)
        self.service._attach = lambda: True

    def receive(self, function, args):
        self.client.receive({'functionName': function, 'parameters': args})

    def send(self, _role, function, args, _stopped, **kwargs):
        if function == 'syncServerTime':
            self.receive('callBackSyncServerTime', [self.stamp, 0])
            return
        if function == 'getClientRpgUserInfo':
            self.receive('callbackGetClientRpgUserInfo', [copy.deepcopy(self.profile)])
            return
        kwargs['before_post']()
        self.mutations.append((function, args))
        if function == 'useStorageItem':
            if self.activate:
                self.bean['vipExpireTimestamp'] = 99999
            self.receive('callbackUseStorageItem', [781])
        elif function == 'raidRpgBattleField' and self.raid_replies:
            difficulty, _, count = args
            quota_key, raid_key = ('14000', '30001') if difficulty == 30011 else ('14500', '30002')
            raids = self.bean['raidNumRecord']
            quota = self.bean['challengeNumRecord']
            if self.update_counters:
                raids[raid_key] = raids.get(raid_key, 0) + count
                quota[quota_key] = quota.get(quota_key, 0) + count
            self.receive('callbackRaidRpgBattleField', [int(raid_key), count, 0, 0, 0, 0, 0, 0, []])
            self.receive('onChangeRpgBeanPropertyValue', ['challengeNumRecord', dict(quota)])

    def start(self, *modes):
        self.service.start({}, endless_zone_modes=modes, listen=False)

    def tick(self):
        self.service.next_poll = 0
        self.service.tick()

    def finish(self):
        for _ in range(12):
            self.tick()
            if not self.service.running:
                return
        self.fail(self.service.status)

    def test_selected_modes_use_one_confirmed_native_sweep_at_a_time(self):
        self.bean['challengeNumRecord']['14500'] = 2
        self.bean['raidNumRecord']['30002'] = 2
        self.start('multi')
        self.finish()
        self.assertEqual(self.mutations, [('raidRpgBattleField', [30012, 1, 1])])
        self.assertEqual(self.service.snapshot()['rows'], [])

        self.start('solo')
        self.finish()
        self.assertEqual(self.mutations[1:], [('raidRpgBattleField', [30011, 1, 1])] * 3)
        self.assertNotIn('endless_zone_modes', self.service.state())

    def test_logs_selected_modes_and_every_confirmed_sweep_in_order(self):
        self.bean['challengeNumRecord'] = {'14000': 1, '14500': 2}
        self.bean['raidNumRecord'] = {'30001': 1, '30002': 2}
        self.start('solo', 'multi')
        self.finish()
        self.assertIn('开始扫荡：无尽战区单人挑战、无尽战区多人挑战', self.log[0])
        self.assertEqual([line for line in self.log if '次已确认' in line], [
            '[冒险火力扫荡] 无尽战区单人挑战：会员扫荡 1 次已确认（累计 2/3）',
            '[冒险火力扫荡] 无尽战区单人挑战：会员扫荡 1 次已确认（累计 3/3）',
            '[冒险火力扫荡] 无尽战区多人挑战：会员扫荡 1 次已确认（累计 3/3）',
        ])
        self.assertIn('无尽战区单人挑战：次数已用完', self.log[-1])
        self.assertIn('无尽战区多人挑战：次数已用完', self.log[-1])

    def test_waiting_status_is_logged_once_then_stop_is_logged_once(self):
        self.bean['vipExpireTimestamp'] = 0
        self.items.clear()
        self.start('solo')
        self.tick()
        self.tick()
        self.tick()
        self.service.stop()
        self.service.stop()
        self.assertEqual(len([line for line in self.log if '等待仓库同步' in line]), 1)
        self.assertEqual(len([line for line in self.log if '扫荡已停止' in line]), 1)
        self.assertEqual(self.mutations, [])

    def test_pending_result_is_logged_as_unconfirmed_until_later_reconciliation(self):
        self.update_counters = False
        self.start('solo')
        self.tick()
        self.tick()
        self.assertTrue(any('正在核对扫荡状态' in line for line in self.log))
        self.assertFalse(any('次已确认' in line for line in self.log))
        self.make_service(self.service.state())
        self.start('solo')
        self.finish()
        self.assertIn('未重复使用道具或扫荡', self.log[-1])

        self.bean['challengeNumRecord']['14000'] = 3
        self.bean['raidNumRecord']['30001'] = 3
        self.make_service(self.service.state())
        self.start('solo')
        self.finish()
        self.assertIn('[冒险火力扫荡] 已核实上次操作：无尽战区单人挑战累计扫荡 3/3 次', self.log)
        self.assertEqual(len(self.mutations), 1)

    def test_log_errors_never_abort_sweep_or_change_confirmed_progress(self):
        self.bean['challengeNumRecord']['14500'] = 2
        self.bean['raidNumRecord']['30002'] = 2
        self.service.on_log = Mock(side_effect=OSError('log file unavailable'))
        with patch('macroflow.services.adventure_sweep.report_background_failure') as report:
            self.start('multi')
            self.finish()
        self.assertEqual(len(self.mutations), 1)
        self.assertIsNone(self.service.progress[self.service.current_key]['pending'])
        self.assertTrue(report.called)

    def test_exhaustion_or_unverified_best_wave_never_buys_access(self):
        self.bean['vipExpireTimestamp'] = 0
        self.bean['challengeNumRecord'] = {'14000': 3, '14500': 3}
        self.bean['raidNumRecord'] = {'30001': 3, '30002': 3}
        self.start('solo', 'multi')
        self.finish()
        self.assertIn('无可扫荡', self.service.status)
        self.bean['challengeNumRecord'] = {}
        self.bean['raidNumRecord'] = {}
        for record in (None, {'14000': {'maxRpgInfinityWave': 0}},
                       {'14000': {'maxRpgInfinityWave': True}}, {'14100': {'maxRpgInfinityWave': 90}}):
            with self.subTest(record=record):
                self.profile['rpgInfinityRecordMap'] = record
                self.start('solo', 'multi')
                self.finish()
        self.assertEqual(self.mutations, [])

    def test_exact_one_day_stock_and_confirmed_membership_gate(self):
        self.bean['vipExpireTimestamp'] = 0
        self.items[0]['tid'] = 6468
        self.start('solo', 'multi')
        self.tick()
        self.assertEqual(self.mutations, [])
        self.assertIn('1天', self.service.status)

        self.items[0]['tid'] = 6467
        self.stock_account = 33
        self.tick()
        self.assertEqual(self.mutations, [])

        self.stock_account = 12
        self.activate = False
        self.finish()
        self.assertEqual(self.mutations, [('useStorageItem', ['781', 1])])
        self.bean['vipExpireTimestamp'] = 99999
        self.start('solo', 'multi')
        self.finish()
        self.assertEqual(sum(name == 'useStorageItem' for name, _ in self.mutations), 1)
        self.assertEqual(len(self.mutations), 7)

    def test_uncertain_sweep_blocks_replay_across_restart_and_server_date(self):
        self.raid_replies = False
        self.start('solo')
        self.finish()
        self.assertEqual(self.mutations, [('raidRpgBattleField', [30011, 1, 1])])
        self.raid_replies = True
        self.make_service(self.service.state())
        self.start('solo')
        self.finish()
        self.assertEqual(len(self.mutations), 1)
        self.stamp += 86_400_000
        self.bean['vipExpireTimestamp'] = 999999
        self.make_service(self.service.state())
        self.start('solo')
        self.finish()
        self.assertIn('未重复', self.service.status)
        self.assertEqual(len(self.mutations), 1)

    def test_receipt_alone_does_not_allow_the_next_sweep(self):
        self.update_counters = False
        self.start('solo')
        self.tick()
        self.tick()
        self.assertIsNotNone(self.service.progress[self.service.current_key]['pending'])
        self.assertEqual(self.mutations, [('raidRpgBattleField', [30011, 1, 1])])
        self.make_service(self.service.state())
        self.start('solo')
        self.finish()
        self.assertEqual(len(self.mutations), 1)

    def test_missing_or_malformed_counter_map_fails_without_spending(self):
        for value in (None, {'14000': '0'}):
            with self.subTest(value=value):
                self.bean['challengeNumRecord'] = value
                self.start('solo')
                self.tick()
                self.assertEqual(self.mutations, [])


if __name__ == '__main__':
    unittest.main()
