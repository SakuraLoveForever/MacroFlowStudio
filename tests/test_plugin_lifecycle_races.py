"""Deterministic plugin pause, shutdown, and module-cache regressions."""
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.memory_plugin import _PluginProxy
from macroflow.services.interval_plugins import IntervalPluginService, SETTINGS_KEY


class IntervalLifecycleRaceTests(unittest.TestCase):
    def make_service(self):
        self.now = 0.0
        self.perform = Mock(return_value=True)
        service = IntervalPluginService({SETTINGS_KEY: [{
            'id': 'p', 'name': 'check', 'enabled': True, 'interval_ms': 1000, 'recheck_ms': 1000,
            'condition': {'module_key': 'a'}, 'actions': [{'type': 'notice'}],
        }]}, save_settings=Mock(), recognize=lambda condition: True, perform=self.perform,
            busy=lambda: False, clock=lambda: self.now)
        self.now = 1.0
        return service, service.plugin('p')

    def test_ready_plugin_cannot_be_claimed_while_service_is_paused(self):
        service, plugin = self.make_service()
        plugin.check(lambda condition: True)
        service.pause()
        self.assertIsNone(service.claim_hit())
        service.resume()
        self.assertIsNotNone(service.claim_hit())

    def test_action_boundary_does_not_wait_for_idle_recognition(self):
        service, _ = self.make_service()
        checking = threading.Event()
        release_check = threading.Event()
        boundary_done = threading.Event()
        busy = threading.Event()
        hits = []

        def recognize(_condition):
            checking.set()
            return release_check.wait(5)

        def boundary():
            hits.append(service.claim_hit())
            boundary_done.set()

        service.recognize = recognize
        service.busy = busy.is_set
        monitor = threading.Thread(target=service._sweep)
        player = threading.Thread(target=boundary)
        monitor.start()
        try:
            self.assertTrue(checking.wait(2))
            busy.set()
            service.arm_all()
            player.start()
            self.assertTrue(boundary_done.wait(2), '动作边界仍在等空闲识别')
            self.assertEqual(hits, [None])
        finally:
            release_check.set()
            monitor.join(2)
            if player.ident is not None:
                player.join(2)

    def test_idle_recognition_keeps_its_hit_for_a_newly_busy_player(self):
        service, plugin = self.make_service()
        busy = threading.Event()
        service.busy = busy.is_set

        def recognize(_condition):
            busy.set()
            return True

        service.recognize = recognize
        with patch.object(service, '_spawn') as spawn:
            service._sweep()
        spawn.assert_not_called()
        self.assertTrue(plugin.ready)

        hit = service.claim_hit()
        self.assertIsNotNone(hit)
        self.assertTrue(hit['condition_result'])
        hit['_plugin_complete'](True)
        self.perform.assert_not_called()

    def test_claimed_worker_cannot_start_actions_after_service_pauses(self):
        service, plugin = self.make_service()
        plugin.check(lambda condition: True)
        claimed = plugin.claim()
        service.pause()
        service._execute(plugin, claimed)
        self.perform.assert_not_called()
        self.assertFalse(plugin.running)

    def test_plugin_claim_itself_rejects_a_paused_ready_result(self):
        _, plugin = self.make_service()
        plugin.check(lambda condition: True)
        plugin.pause()
        self.assertIsNone(plugin.claim())

    def test_a_recognition_result_completed_during_pause_is_not_reused(self):
        service, plugin = self.make_service()

        def recognize(condition):
            service.pause()
            self.now = 5.0
            return True

        service.recognize = recognize
        with patch.object(service, '_spawn') as spawn:
            service._sweep()
        spawn.assert_not_called()
        self.assertFalse(plugin.ready)

    def test_finishing_while_paused_counts_only_remaining_pause_after_completion(self):
        service, plugin = self.make_service()
        plugin.check(lambda condition: True)
        claimed = plugin.claim()
        service.pause()
        self.now = 5.0
        plugin.finish(claimed['generation'], True)
        self.now = 10.0
        service.resume()
        self.assertEqual(plugin.next_check, 11.0)

    def test_shutdown_keeps_a_still_exiting_monitor_from_being_restarted(self):
        service, _ = self.make_service()
        monitor = Mock()
        monitor.is_alive.return_value = True
        service._thread = monitor
        service.shutdown()
        with patch('macroflow.services.interval_plugins.threading.Thread') as thread:
            service.start()
        thread.assert_not_called()
        self.assertTrue(service._exit.is_set())
        self.assertIs(service._thread, monitor)


class MemoryPluginReloadTests(unittest.TestCase):
    def test_reload_waits_for_an_inflight_import_before_clearing_the_proxy(self):
        proxy = _PluginProxy()
        importing, finish_import, reload_started, reload_done = (threading.Event() for _ in range(4))
        module = types.ModuleType('macroflow_test_inflight_memory')

        def slow_import():
            importing.set()
            if not finish_import.wait(1):
                raise RuntimeError('test import was not released')
            return module

        def reload():
            reload_started.set()
            proxy.reload()
            reload_done.set()

        with patch('macroflow.execution.memory_plugin.import_plugin', side_effect=slow_import):
            loader = threading.Thread(target=proxy._load)
            reloader = threading.Thread(target=reload)
            loader.start()
            try:
                self.assertTrue(importing.wait(1))
                reloader.start()
                self.assertTrue(reload_started.wait(1))
                reload_done.wait(.05)
            finally:
                finish_import.set()
                loader.join(1)
                if reloader.ident is not None:
                    reloader.join(1)
        self.assertFalse(loader.is_alive())
        self.assertFalse(reloader.is_alive())
        self.assertIsNone(proxy._module)

    def test_reload_evicts_the_actual_manifest_module_and_its_children(self):
        proxy = _PluginProxy()
        name = 'macroflow_test_custom_memory'
        module = types.ModuleType(name)
        child = types.ModuleType(name + '.reader')
        with patch.dict(sys.modules, {name: module, name + '.reader': child}), \
             patch('macroflow.execution.memory_plugin.import_plugin', side_effect=lambda: sys.modules.get(name)):
            self.assertIs(proxy._load(), module)
            proxy.reload()
            self.assertFalse(name in sys.modules)
            self.assertFalse(name + '.reader' in sys.modules)
