import unittest
from threading import Event, RLock, Thread
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.adventure_protocol import encode_rpc
from macroflow.execution.core_upgrade import CoreState, CoreUpgradeClient, plan_upgrade
from macroflow.execution.warehouse_protocol import WarehouseInventory


def item(instance, tid, amount=100, kind=3):
    return {'id': str(instance), 'type': kind, 'tid': tid, 'amount': amount}


def bean(core_id, level=306, exp=983993):
    return {'coreId': core_id, 'coreLv': level, 'reconstructLv': exp // 200, 'reconstructExp': exp}


def message(name, *args):
    return {'functionName': name, 'parameters': list(args)}


class CoreUpgradeTests(unittest.TestCase):
    def test_plan_uses_live_category_rows_and_caps_material_amount(self):
        cores = {21: CoreState(420, 0, 0), 24: CoreState(306, 1144, 983993),
                 25: CoreState(21, 168, 33680), 31: CoreState(419, 2872, 574462)}
        stock = [item(1, 7211), item(2, 5079), item(3, 7213), item(4, 5006, kind=2),
                 item(5, 5006), item(6, 5098)]

        plan = plan_upgrade(3, 108, cores, stock)

        self.assertEqual((plan.core_id, plan.instance, plan.tid, plan.count), (24, '5', 5006, 4))
        self.assertIsNone(plan_upgrade(3, 108, cores, stock[:4]))
        self.assertIsNone(plan_upgrade(3, 40, cores, stock))

    def test_codec_accepts_core_queries_and_refuses_invalid_mutations(self):
        self.assertTrue(encode_rpc('getRpgCoreSystemInfo', []))
        self.assertTrue(encode_rpc('strengthCoreLv', [24, '123', 1]))
        for params in ([26, '123', 1], [24, '0123', 1], [24, '123', 0], [24, '１２３', 1]):
            with self.subTest(params=params), self.assertRaises(ValueError):
                encode_rpc('strengthCoreLv', params)

    def test_bridge_requires_inventory_validation_and_account_channel(self):
        client = CoreUpgradeClient(None)
        bridge = AdventureBridge(client)
        with self.assertRaisesRegex(ValueError, '验证实时材料'):
            bridge.send('master', 'strengthCoreLv', [24, '5', 1], client.stopped)
        with self.assertRaisesRegex(ValueError, '账号连接'):
            bridge.send('rpg', 'getRpgCoreSystemInfo', [], client.stopped)


class CoreUpgradeRunTests(unittest.TestCase):
    def setUp(self):
        self.stock = WarehouseInventory()
        self.stock.receive(message('callBackGetUserDataByLogin', {
            'userId': 7, 'storageMap': {'1': item(1, 5006), '2': item(2, 5079)},
        }))
        warehouse = SimpleNamespace(inventory=self.stock, bridge=SimpleNamespace(
            session=object(), socket='socket', pid=19, _socket_verified=True, lock=RLock()))
        self.client = CoreUpgradeClient(warehouse, timeout=.02)
        self.sent = []
        self.replacement_tid = None
        self.receipt_core_id = 24
        self.deduct = True
        self.wait_before_receipt = None

    def bridge(self, receiver, *, require_unity):
        def send(role, name, params, stopped, *, before_post, post_scope):
            self.assertEqual(role, 'master')
            with bridge.lock:
                if post_scope is None:
                    before_post()
                else:
                    with post_scope:
                        if name == 'strengthCoreLv' and self.replacement_tid is not None:
                            self.stock.items['1']['tid'] = self.replacement_tid
                        before_post()
            self.sent.append((name, params))
            if name == 'getClientRpgUserInfo':
                receiver.receive(message('callbackGetClientRpgUserInfo', {'rpgBean': {'uid': 7, 'lv': 108}}))
            elif name == 'getRpgCoreSystemInfo':
                receiver.receive(message('callbackGetRpgCoreSystemInfo', {'24': bean(24)}))
            elif name == 'strengthCoreLv':
                if self.wait_before_receipt is not None:
                    self.wait_before_receipt()
                receiver.receive(message('callbackStrengthCoreLv', 1, bean(self.receipt_core_id, exp=983995)))
                if self.deduct:
                    self.stock.receive(message('callbackUpdateStorages', 1, [item(1, 5006, 99)]))

        bridge = SimpleNamespace(lock=RLock(), pid=19, master_socket='socket', session=object(),
                                 socket_tokens={'socket': 3}, connect=lambda pid: None,
                                 send=send, close=lambda: None)
        return bridge

    def test_confirms_exact_stock_deduction_and_core_progress(self):
        confirmed = []
        with patch('macroflow.execution.core_upgrade.AdventureBridge', side_effect=self.bridge):
            count = self.client.run(3, max_requests=1, count_limit=1, progress=confirmed.append)
        self.assertEqual(count, 1)
        self.assertEqual(self.sent[-1], ('strengthCoreLv', [24, '1', 1]))
        self.assertEqual((confirmed[0].before.exp, confirmed[0].after.exp), (983993, 983995))
        self.assertEqual(self.stock.items['2']['amount'], 100)

    def test_rejects_changed_or_protected_material_at_post(self):
        for tid in (7211, 7213, 5079):
            with self.subTest(tid=tid), patch(
                'macroflow.execution.core_upgrade.AdventureBridge', side_effect=self.bridge,
            ):
                self.setUp()
                self.replacement_tid = tid
                with self.assertRaisesRegex(InterruptedError, '本次请求未发送'):
                    self.client.run(3)
                self.assertEqual([name for name, _ in self.sent], [
                    'getClientRpgUserInfo', 'getRpgCoreSystemInfo',
                ])

    def test_stop_before_run_does_not_attach(self):
        self.client.stop()
        with patch('macroflow.execution.core_upgrade.AdventureBridge') as attach:
            with self.assertRaisesRegex(InterruptedError, '已停止核心升级'):
                self.client.run(3)
        attach.assert_not_called()

    def test_explicit_start_cannot_switch_to_a_new_login_before_run(self):
        login = self.client.login_context()
        self.stock.receive(message('callBackGetUserDataByLogin', {
            'userId': 7, 'storageMap': {'1': item(1, 5006)},
        }))

        with patch('macroflow.execution.core_upgrade.AdventureBridge') as attach:
            with self.assertRaisesRegex(InterruptedError, '大厅登录已变化'):
                self.client.run(3, expected_login=login)
        attach.assert_not_called()

    def test_wrong_receipt_or_missing_deduction_blocks_second_run(self):
        for bad_core, deduct in ((25, True), (24, False)):
            with self.subTest(bad_core=bad_core), patch(
                'macroflow.execution.core_upgrade.AdventureBridge', side_effect=self.bridge,
            ):
                self.setUp()
                self.receipt_core_id, self.deduct = bad_core, deduct
                with self.assertRaisesRegex(RuntimeError, '本次升级结果待确认'):
                    self.client.run(3)
                other = CoreUpgradeClient(self.client.warehouse, timeout=.02)
                with self.assertRaisesRegex(RuntimeError, '上次升级结果待确认'):
                    other.run(3)
                self.assertEqual(sum(name == 'strengthCoreLv' for name, _ in self.sent), 1)

                self.stock.receive(message('callBackGetUserDataByLogin', {
                    'userId': 7, 'storageMap': {'1': item(1, 5006), '2': item(2, 5079)},
                }))
                self.receipt_core_id, self.deduct = 24, True
                self.assertEqual(other.run(3, max_requests=1, count_limit=1), 1)

    def test_concurrent_clients_sharing_warehouse_cannot_both_send(self):
        entered, resume = Event(), Event()
        completed = []

        def hold_receipt():
            entered.set()
            self.assertTrue(resume.wait(2), 'test did not release pending upgrade')

        self.wait_before_receipt = hold_receipt
        other = CoreUpgradeClient(self.client.warehouse, timeout=.02)
        with patch('macroflow.execution.core_upgrade.AdventureBridge', side_effect=self.bridge):
            worker = Thread(target=lambda: completed.append(self.client.run(3, max_requests=1, count_limit=1)))
            worker.start()
            try:
                self.assertTrue(entered.wait(2), 'first client did not send')
                with self.assertRaisesRegex(RuntimeError, '核心升级正在执行'):
                    other.run(3, max_requests=1, count_limit=1)
            finally:
                resume.set()
                worker.join(2)

        self.assertEqual(completed, [1])
        self.assertEqual(sum(name == 'strengthCoreLv' for name, _ in self.sent), 1)

    def test_cache_never_opens_an_upgrade_connection(self):
        self.stock.live = False
        with patch('macroflow.execution.core_upgrade.AdventureBridge') as attach:
            with self.assertRaisesRegex(RuntimeError, '缓存不能用于核心升级'):
                self.client.run(3)
        attach.assert_not_called()
