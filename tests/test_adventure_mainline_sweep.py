"""Headless classic expert-card MAX scheduling and protocol tests."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.execution.adventure_sweep import AdventureSweepClient, load_catalog
from macroflow.execution.warehouse_protocol import WarehouseInventory
from macroflow.services.adventure_mainline_selection import MainlineSelection
from macroflow.services.adventure_sweep import AdventureSweepService


EXPERT_TICKET = 8999


class MainlineSweepTests(unittest.TestCase):
    def setUp(self):
        self.client = AdventureSweepClient(timeout=.001)
        self.client.user = {'uid': 1, 'lv': 100, 'vipExpireTimestamp': 0,
                            'challengeNumRecord': {}, 'raidNumRecord': {}, 'normalActionPoint': 5000}
        self.client.server_ms = 1_000_000
        self.client.server_at = self.client.clock()
        self.client.bridge = SimpleNamespace(pid=4321, session=object(), master_socket='master', send=Mock())
        self.inventory = [{'id': '1', 'type': 3, 'tid': EXPERT_TICKET, 'amount': 115},
                          {'id': '2', 'type': 3, 'tid': 5104, 'amount': 1000}]
        self.owner = 1
        self.ready = True
        self.warehouse = SimpleNamespace(bridge=SimpleNamespace(pid=4321), inventory=SimpleNamespace(
            snapshot=lambda **kwargs: {'ready': self.ready, 'account_uid': self.owner,
                                       'items': self.inventory, 'login_stamp': None, 'live': False}))
        self.service = self.make_service()
        self.client.completed = {1016, 1026, 1036, 1116}
        self.client.bridge.send.side_effect = self.reply

    def make_service(self, state=None):
        service = AdventureSweepService(client=self.client, warehouse=self.warehouse,
                                        state=state, clock=lambda: 0, persist_state=Mock())
        service._attach = lambda: True
        return service

    def reply(self, role, name, params, stopped, **kwargs):
        if name == 'syncServerTime':
            self.client.receive({'functionName': 'callBackSyncServerTime', 'parameters': [1_000_000, 0]})
        elif name == 'getClientRpgUserInfo':
            self.client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [
                {'rpgBean': self.client.user.copy(), 'rpgCompletedGameDifficultyIdArray': list(self.client.completed)}]})
        elif name == 'raidRpgBattleField':
            kwargs['before_post']()
            difficulty_id, _, count = params
            diff = next((level['options'][0] for level in self.client.catalog['levels']
                         if level['options'][0]['id'] == difficulty_id), None)
            raid_type = diff['raid_type'] if diff is not None else difficulty_id
            self.client.receive({'functionName': 'callbackRaidRpgBattleField',
                                 'parameters': [raid_type, count, 0, 0, 0, 0, 0, 0, []]})
            if diff is not None:
                self.client.receive({'functionName': 'onChangeRpgBeanPropertyValue',
                                     'parameters': ['challengeNumRecord', {str(diff['quota_type']): count}]})
        else:
            self.fail(f'unexpected operation {name}')

    def mutations(self):
        return [(name, params) for call in self.client.bridge.send.call_args_list
                for _, name, params, _ in (call.args,) if name not in ('syncServerTime', 'getClientRpgUserInfo')]

    def run_stages(self, *level_ids):
        self.service.start({}, mainline_level_ids=level_ids, listen=False)
        for _ in range(12):
            self.service.next_poll = 0
            self.service.tick()
            if not self.service.running:
                return
        self.fail(f'sweep did not finish: {self.service.status}')

    def test_catalog_has_every_classic_expert_selection_and_its_unique_ticket(self):
        levels = load_catalog()['mainline']
        expected = {s.id: s.difficulty_id for chapter in MainlineSelection().chapters for s in chapter.stages}
        self.assertEqual({stage['id']: stage['options'][0]['id'] for stage in levels}, expected)
        self.assertEqual({stage['options'][0]['ticket_tid'] for stage in levels}, {EXPERT_TICKET})
        self.assertTrue(all(stage['options'][0]['multiplier'] > 1 for stage in levels))

    def test_selected_order_and_remaining_card_stock_set_each_max_without_membership(self):
        self.client.user['raidNumRecord']['1026'] = 5
        logs = []
        self.service.on_log = logs.append
        self.run_stages(2, 1, 3)

        self.assertIn('开始扫荡：主线（3 关）', logs[0])
        self.assertTrue(any('专家扫荡 MAX 95 次已确认' in line for line in logs))
        self.assertTrue(any('专家扫荡 MAX 20 次已确认' in line for line in logs))
        self.assertEqual(self.mutations(), [
            ('raidRpgBattleField', [1026, 102601, 95]),
            ('raidRpgBattleField', [1016, 101601, 20]),
        ])
        self.assertEqual([row['id'] for row in self.service.rows], [2, 1, 3])
        self.assertEqual([row['quick'] for row in self.service.rows], [100, 20, 0])
        self.assertIn('专家', self.service.rows[-1]['status'])
        sends = [(c.args[1], c.args[2]) for c in self.client.bridge.send.call_args_list]
        first_raid = sends.index(('raidRpgBattleField', [1026, 102601, 95]))
        second_raid = sends.index(('raidRpgBattleField', [1016, 101601, 20]))
        self.assertIn(('getClientRpgUserInfo', []), sends[first_raid + 1: second_raid])

    def test_action_points_and_elite_card_also_limit_max_and_require_expert_completion(self):
        self.client.user['normalActionPoint'] = 69
        self.client.completed.remove(1016)
        self.client.completed.add(1011)
        self.inventory.append({'id': '3', 'type': 3, 'tid': 5054, 'amount': 4})
        logs = []
        self.service.on_log = logs.append
        self.run_stages(1, 11)
        self.assertEqual(self.mutations(), [('raidRpgBattleField', [1116, 111601, 4])])
        self.assertIn('未通关', self.service.rows[0]['status'])
        self.assertTrue(any('主线跳过' in line and '未通关' in line for line in logs))

    def test_shows_server_progress_when_stage_was_already_filled(self):
        self.client.user['raidNumRecord']['1016'] = 100
        self.run_stages(1)
        self.assertEqual(self.mutations(), [])
        row = self.service.rows[0]
        self.assertEqual((row['quick'], row['quick_target'], row['complete']), (100, 100, True))

    def test_mismatched_or_unbound_warehouse_does_not_spend(self):
        for owner in (None, 2):
            with self.subTest(owner=owner):
                self.owner = owner
                self.service.start({}, mainline_level_ids=(1,), listen=False)
                self.service.tick()
                self.assertEqual(self.mutations(), [])
                self.assertIn('库存', self.service.status)

    def test_timeout_keeps_receipt_checkpoint_and_never_replays_or_spends_shared_stock(self):
        self.client.bridge.send.side_effect = (
            lambda role, name, params, stopped, **kwargs:
            None if name == 'raidRpgBattleField' else self.reply(role, name, params, stopped, **kwargs))
        self.run_stages(1, 2)
        self.assertEqual(self.mutations(), [('raidRpgBattleField', [1016, 101601, 100])])
        self.assertIn('未确认', self.service.status)

        self.client.user['raidNumRecord']['1016'] = 100
        self.client.bridge.send.side_effect = self.reply
        self.service = self.make_service(self.service.state())
        self.run_stages(1, 2)
        self.assertEqual(self.mutations(), [
            ('raidRpgBattleField', [1016, 101601, 100]),
            ('raidRpgBattleField', [1026, 102601, 15]),
        ])

    def test_replans_from_fresh_profile_after_mixed_scope(self):
        level = next(level for level in self.client.catalog['levels'] if level['group'] == 'forbidden')
        forbidden = level['options'][0]
        self.client.catalog['levels'] = [level]
        self.client.completed.add(forbidden['id'])
        self.client.user.update(vipExpireTimestamp=99999, normalActionPoint=0)
        ids = []

        def send(role, name, params, stopped, **kwargs):
            if name == 'getClientRpgUserInfo' and ids:
                self.client.user['normalActionPoint'] = 109
            self.reply(role, name, params, stopped, **kwargs)
            if name == 'raidRpgBattleField':
                ids.append(params[0])

        self.client.bridge.send.side_effect = send
        self.service.start({'forbidden': True}, mainline_level_ids=(1,), listen=False)
        for _ in range(12):
            self.service.next_poll = 0
            self.service.tick()
            if not self.service.running:
                break
        self.assertEqual(self.mutations(), [
            ('raidRpgBattleField', [forbidden['id'], 1, 3]),
            ('raidRpgBattleField', [1016, 101601, 10]),
        ])

    def test_inventory_change_before_post_replans_without_leaving_pending_or_sending(self):
        sent = []

        def send(role, name, params, stopped, **kwargs):
            if name == 'raidRpgBattleField':
                self.inventory[0]['amount'] = 40
                kwargs['before_post']()
                sent.append(params)
            return self.reply(role, name, params, stopped, **kwargs)

        self.client.bridge.send.side_effect = send
        self.run_stages(1)
        self.assertEqual(sent, [[1016, 101601, 40]])
        checkpoint = self.service.state()['progress'][self.service.current_key]
        self.assertIsNone(checkpoint['pending'])
        self.assertEqual(checkpoint['mainline_stock_caps']['8999'][0], 0)

    def test_cached_lower_stock_does_not_clear_confirmed_debit_cap(self):
        self.run_stages(1)
        self.assertEqual(self.mutations(), [('raidRpgBattleField', [1016, 101601, 100])])
        self.inventory[0]['amount'] = 12
        root = self.service.progress[self.service.current_key]
        self.assertEqual(self.service._mainline_stock(root, settle=True)['8999'], 12)
        self.inventory[0]['amount'] = 115
        self.assertEqual(self.service._mainline_stock(root, settle=True)['8999'], 15)

    def test_cached_warehouse_observes_debit_and_restock_between_stage_ticks(self):
        inventory = WarehouseInventory()
        inventory.load(self.inventory, 'cached', account_uid=1)
        self.warehouse.inventory = inventory
        self.service.start({}, mainline_level_ids=(1, 2), listen=False)
        self.service.tick()
        for amount in (15, 215):
            inventory.receive({'functionName': 'onAddStorage',
                               'parameters': [{**self.inventory[0], 'amount': amount}]})
        self.service.next_poll = 0
        self.service.tick()
        self.assertFalse(inventory.snapshot()['live'])
        self.assertEqual(self.mutations(), [
            ('raidRpgBattleField', [1016, 101601, 100]),
            ('raidRpgBattleField', [1026, 102601, 100]),
        ])
