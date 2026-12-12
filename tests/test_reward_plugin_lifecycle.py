"""Pure callback lifecycle tests; no attachment, game traffic, or visible apps."""
import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.warehouse_bridge import WarehouseBridge
from macroflow.execution.warehouse_protocol import WarehouseInventory
from macroflow.execution import lobby_rewards
from macroflow.services import rewards, warehouse
from tests import test_unified_rewards as unified
from tests.test_warehouse_protocol import bean, rpc


class Script:
    def __init__(self, *, on_load=lambda: None, start_error=None):
        self.callbacks = {}
        self.on_load = on_load
        self.exports_sync = SimpleNamespace(start=Mock(side_effect=start_error))

    def on(self, event, callback):
        self.callbacks[event] = callback

    def load(self):
        self.on_load()


class Session:
    def __init__(self, script):
        self.script = script
        self.callbacks = {}

    def on(self, event, callback):
        self.callbacks[event] = callback

    def create_script(self, agent):
        return self.script

    def detach(self):
        pass  # Frida may dispatch the queued callback later.

    def deliver_detach(self):
        self.callbacks['detached']('process-terminated')


class WarehouseBridgeLifecycleTests(unittest.TestCase):
    def connect(self, bridge, session):
        with patch.dict('sys.modules', {'frida': SimpleNamespace(attach=lambda pid: session)}), \
                patch('psutil.Process', return_value=SimpleNamespace(
                    name=lambda: 'AirLobbyPreloader.exe')):
            bridge.connect(4321)

    def test_detach_during_script_load_cannot_restore_dead_session(self):
        bridge = WarehouseBridge(WarehouseInventory())
        session = Session(Script())
        session.script.on_load = session.deliver_detach
        with self.assertRaises(RuntimeError):
            self.connect(bridge, session)
        self.assertIsNone(bridge.session)
        self.assertIsNone(bridge.script)

    def test_failed_previous_session_callbacks_cannot_clear_reconnected_session(self):
        inventory = WarehouseInventory()
        bridge = WarehouseBridge(inventory)
        old = Session(Script(start_error=RuntimeError('start failed')))
        with self.assertRaisesRegex(RuntimeError, 'start failed'):
            self.connect(bridge, old)
        current = Session(Script())
        self.connect(bridge, current)
        bridge.socket = 'new-socket'
        inventory.ready = True
        old.deliver_detach()
        old.script.callbacks['message']({'type': 'error'}, None)
        self.assertIs(bridge.session, current)
        self.assertEqual(bridge.socket, 'new-socket')
        self.assertTrue(inventory.ready)

    def test_failed_send_from_previous_login_cannot_invalidate_current_stock(self):
        inventory = WarehouseInventory()
        bridge = WarehouseBridge(inventory)
        bridge.socket = 'master'
        inventory.receive(rpc('callBackLoginSuccess', {'storageMap': {}}))

        def fail(*_args):
            inventory.receive(rpc('callBackLoginSuccess', {
                'userId': 2, 'storageMap': {'1002': bean('1002')},
            }))
            raise RuntimeError('old send failed')

        bridge.script = SimpleNamespace(exports_sync=SimpleNamespace(send_packet=fail))
        with self.assertRaisesRegex(RuntimeError, '未重发'):
            bridge.send('useStoragePack', ['1001', 1])
        self.assertTrue(inventory.snapshot()['ready'])
        self.assertEqual(inventory.snapshot()['account_uid'], 2)


class RewardRetryTests(unittest.TestCase):
    def test_successful_manual_warehouse_retry_clears_previous_failure(self):
        service = unified.UnifiedBatchTests().service()
        service.stop_loop()
        service.set_selection(unified.only('warehouse'))
        service.warehouse.claim.side_effect = [RuntimeError('temporary failure'), 2]
        with self.assertRaisesRegex(RuntimeError, 'temporary failure'):
            service.claim()
        self.assertEqual(service.claim(), ['仓库礼包'])
        self.assertFalse(service.looping())
        self.assertEqual(service.stop_reason, 'completed')
        self.assertFalse(service._failed())


class RewardShutdownTests(unittest.TestCase):
    def test_close_detaches_bridge_without_later_listener_reattachment(self):
        service = rewards.RewardService(autostart=False)
        detached = threading.Event()
        service.rewards.bridge = SimpleNamespace(session=object(), close=detached.set)
        service.close()
        self.assertTrue(detached.wait(.5))
        with patch.object(lobby_rewards, 'AdventureBridge') as connect, \
                patch.object(lobby_rewards, 'lobby_pid', return_value=4321):
            service.rewards._attach_once()
        connect.assert_not_called()
        self.assertIsNone(service.rewards.bridge)

    def test_close_also_detaches_a_connection_finishing_after_shutdown(self):
        service = rewards.RewardService(autostart=False)
        connecting, release, detached = (threading.Event() for _ in range(3))

        def connect(pid):
            connecting.set()
            if not release.wait(1):
                raise TimeoutError('test did not release connection')

        bridge = SimpleNamespace(connect=connect, close=detached.set)
        with patch.object(lobby_rewards, 'AdventureBridge', return_value=bridge), \
                patch.object(lobby_rewards, 'lobby_pid', return_value=4321):
            worker = threading.Thread(target=service.rewards._attach_once)
            worker.start()
            try:
                self.assertTrue(connecting.wait(.5))
                service.close()
            finally:
                release.set()
                worker.join(1)
            self.assertTrue(detached.wait(.5))
        self.assertFalse(worker.is_alive())
        self.assertIsNone(service.rewards.bridge)


class LobbyProcessLookupTests(unittest.TestCase):
    def test_missing_info_and_vanished_process_do_not_break_lobby_lookup(self):
        import psutil
        vanished = SimpleNamespace(name=Mock(side_effect=psutil.NoSuchProcess(23)), pid=23, is_running=lambda: True)
        live = SimpleNamespace(name=lambda: 'AirLobbyPreloader.exe', pid=4321, is_running=lambda: True)
        for module in (lobby_rewards, warehouse):
            with self.subTest(module=module.__name__), \
                    patch('psutil.process_iter', return_value=[vanished, live]):
                self.assertEqual(module.lobby_pid(), 4321)
