"""仓库服务后台行为测试：不启动界面、不连游戏。"""
from __future__ import annotations

import time
import threading
import unittest
from unittest import mock

from macroflow.services import warehouse
from macroflow.services.warehouse import WarehouseService


def _item(item_id="a1", amount=3, kind=4):
    return {"id": item_id, "tid": 1001, "type": kind, "amount": amount, "key": "k1"}


class FakeBridge:
    def __init__(self, inventory):
        self.inventory = inventory
        self.session = None
        self.socket = None
        self.pid = 1234
        self.sent = []
        self.closed = False

    def send(self, name, params, *, expected_revision=None):
        self.sent.append((name, params))

    def close(self):
        self.closed = True


class WarehouseServiceTests(unittest.TestCase):
    def setUp(self):
        cleanup = mock.patch.object(warehouse, 'close_reward_popups', return_value=0)
        self.close_popups = cleanup.start()
        self.addCleanup(cleanup.stop)

    def make(self, **kwargs):
        kwargs.setdefault("auto_claim", True)
        with mock.patch.object(warehouse, "read_cache", return_value=None),              mock.patch.object(warehouse, "WarehouseBridge", FakeBridge):
            service = WarehouseService(autostart=False, **kwargs)
        return service

    def test_auto_claim_defaults_off(self):
        with mock.patch.object(warehouse, "read_cache", return_value=None), \
                mock.patch.object(warehouse, "WarehouseBridge", FakeBridge):
            service = WarehouseService(autostart=False)
        self.assertFalse(service.auto_claim)

    def test_busy_provider_blocks_start(self):
        service = self.make(busy_provider=lambda: True)
        service.bridge.session = object()
        service.bridge.socket = object()
        self.assertTrue(service.busy())
        with self.assertRaisesRegex(RuntimeError, "请先停止"):
            service.start()
        self.assertIsNone(service.worker)

    def test_start_requires_attached_session(self):
        service = self.make()
        with self.assertRaisesRegex(RuntimeError, "尚未挂接游戏大厅"):
            service.start()

    def test_start_requires_known_inventory(self):
        service = self.make()
        service.bridge.session = object()
        service.bridge.socket = object()
        with self.assertRaisesRegex(RuntimeError, "登录数据"):
            service.start()

    def test_start_opens_items_and_reports_messages(self):
        service = self.make()
        service.inventory.load([_item(amount=2)], "2026-10-26")
        service.bridge.session = object()
        service.bridge.socket = object()

        class FakeInventory:
            revision = 0

            def snapshot(self):
                return {"ready": True, "reason": "", "busy": False}

            def openable(self):
                return []

            def require_revision(self, revision):
                pass

            def open_all(self, send, stop, progress=None, *, expected_revision=None):
                send("useStoragePack", ["k1", 2])
                if progress:
                    progress(2)
                return 2

        service.inventory = FakeInventory()
        service.start()
        service.worker.join(2)
        self.assertFalse(service.worker.is_alive())
        self.assertEqual(service.bridge.sent, [("useStoragePack", ["k1", 2])])
        messages = service.drain_messages()
        self.assertEqual(len(messages), 3)
        self.assertIn("正在开启", messages[0])
        self.assertIn("已确认开启 2 个", messages[1])
        self.assertIn("共开启 2 个", messages[2])

    def test_messages_are_drained_in_order(self):
        seen = []
        service = self.make(on_message=seen.append)
        service._emit("一")
        service._emit("二")
        self.assertEqual(service.drain_messages(), ["一", "二"])
        self.assertEqual(seen, ["一", "二"])
        self.assertEqual(service.drain_messages(), [])

    def test_pack_names_use_protocol_type_and_actual_game_tables(self):
        service = self.make()
        self.assertEqual(service.item_name({"type": 21, "tid": 2}), "D01级符文包")
        self.assertEqual(service.item_name({"type": 4, "tid": 300000114}), "永恒之境554层通关礼包")
        # The same tid lives in different game tables, never in a global item map.
        self.assertNotEqual(service.item_name({"type": 4, "tid": 2}), service.item_name({"type": 21, "tid": 2}))
        self.assertIn("未收录", service.item_name({"type": 4, "tid": 2147483647}))

    def test_missing_catalog_does_not_break_application_startup(self):
        with mock.patch.object(warehouse.gzip, "open", side_effect=FileNotFoundError):
            service = self.make()
        self.assertIn("未收录", service.item_name({"type": 21, "tid": 2}))
        self.assertIn("目录读取失败", service.drain_messages()[0])

    def test_unattended_listener_keeps_a_bounded_message_history(self):
        service = self.make()
        for index in range(100):
            service._emit(str(index))
        self.assertEqual(service.drain_messages(), [str(index) for index in range(80, 100)])
        service._emit("99")
        self.assertEqual(service.drain_messages(), [])

    def test_application_listener_captures_login_without_a_dialog(self):
        service = self.make()
        captured = threading.Event()

        def connect(pid):
            service.bridge.session = object()
            service.inventory.receive({"functionName": "callBackGetUserDataByLogin", "parameters": [{
                "storageMap": {"1001": {"id": 1001, "tid": 2, "type": 21, "amount": 3}},
            }]})
            captured.set()

        service.bridge.connect = connect
        with mock.patch.object(warehouse, "lobby_pid", return_value=123), mock.patch.object(service, "_persist"):
            # Rebind persistence so this test never changes the user's cached warehouse.
            service.inventory.persist = service._persist
            service.start_listening()
            listener = service.listener
            service.start_listening()
            self.assertIs(service.listener, listener)
            self.assertTrue(captured.wait(2))
            self.assertEqual(service.inventory.openable()[0]["tid"], 2)
            service.stop()
            self.assertFalse(service._listener_stop.is_set())
            self.assertTrue(listener.is_alive())
            service.close()
            listener.join(2)
            self.assertFalse(listener.is_alive())

    def test_login_opens_packs_without_any_button(self):
        service = self.make()
        service.bridge.session = object()
        service.bridge.socket = object()

        class FakeInventory:
            revision = 0
            update_seq = 0

            def snapshot(self):
                return {"ready": True, "reason": "", "busy": False}

            def openable(self):
                return []

            def require_revision(self, revision):
                pass

            def open_all(self, send, stop, progress=None, *, expected_revision=None):
                send("useStoragePack", ["k1", 1])
                if progress:
                    progress(1)
                return 1

        inventory = FakeInventory()
        service.inventory = inventory
        seen = []
        service.on_message = seen.append
        # 监听线程里登录后 revision 前进一格，下一轮就该直接开箱。
        inventory.revision = 1
        service._claim_after_login()
        service.worker.join(2)
        self.assertEqual(service.bridge.sent, [("useStoragePack", ["k1", 1])])
        self.assertEqual(service.claimed_revision, 1)
        # 同一份登录快照不会重复领取。
        service._claim_after_login()
        self.assertEqual(service.bridge.sent, [("useStoragePack", ["k1", 1])])
        self.assertTrue(any("共开启 1 个礼包" in text for text in seen))
        # 重新登录（revision 再前进）会再领一次。
        service.inventory.revision = 2
        service._claim_after_login()
        service.worker.join(2)
        self.assertEqual(len(service.bridge.sent), 2)

    def test_auto_claim_waits_for_attach_instead_of_looping(self):
        service = self.make()
        service.inventory.revision = 1
        service._claim_after_login()
        self.assertEqual(service.claimed_revision, 0)
        self.assertGreater(service._claim_retry_at, 0)
        self.assertIn("尚未挂接游戏大厅", service.drain_messages()[0])

    def test_auto_claim_can_be_disabled(self):
        service = self.make(auto_claim=False)
        service.bridge.session = object()
        service.bridge.socket = object()
        service.inventory.revision = 1
        service._claim_after_login()
        self.assertIsNone(service.worker)

    def test_stop_cancels_pending_auto_claim_retry_but_manual_start_still_works(self):
        service = self.make()
        service.inventory.revision = 1
        service._claim_after_login()  # No lobby yet; an automatic retry is pending.
        service.stop()
        service._claim_retry_at = 0
        with mock.patch.object(service, 'start') as start:
            service._claim_after_login()
            start.assert_not_called()
        self.assertTrue(service.stop_event.is_set())
        service.bridge.session = service.bridge.socket = object()
        service.inventory.ready = True
        service.start()
        service.worker.join(2)
        self.assertFalse(service.stop_event.is_set())

    def test_stop_preserves_auto_claim_for_a_new_login(self):
        service = self.make()
        service.inventory.revision = 1
        service.stop()
        service.inventory.revision = 2
        with mock.patch.object(service, 'start') as start:
            service._claim_after_login()
        start.assert_called_once_with()

    def test_close_is_idempotent_and_disconnects(self):
        service = self.make()
        service.close()
        service.close()
        self.assertTrue(service.closed)
        self.assertTrue(service.stop_event.is_set())
        deadline = time.time() + 2
        while not service.bridge.closed and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(service.bridge.closed)


if __name__ == "__main__":
    unittest.main()
