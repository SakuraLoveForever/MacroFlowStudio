"""Saving resume preferences must not interrupt stopping or confirmed crafting."""
import unittest
import threading
import time
from unittest.mock import Mock

from macroflow.execution.homeland import HomelandClient
from macroflow.services.homeland import HomelandService
from tests.test_homeland_crafting import Clock, Lobby


class HomelandPersistenceBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.client = HomelandClient(clock=self.clock, timeout=.02)
        self.lobby = Lobby(self.client, self.clock)
        self.persist = Mock()
        self.service = HomelandService(client=self.client, clock=self.clock,
                                       persist_state=self.persist)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.persist.side_effect = None
        self.service.close()

    def fail_saves(self):
        self.persist.side_effect = OSError('settings disk unavailable')

    def test_failed_save_does_not_prevent_emergency_stop_of_both_loops(self):
        self.service.start(113)
        self.service.chest.running = self.service.chest.enabled = True
        self.service.chest.client.stopped.clear()
        self.fail_saves()

        self.service.stop()

        self.assertFalse(self.service.running)
        self.assertFalse(self.service.chest.running)
        self.assertFalse(self.service.resume_enabled)
        self.assertFalse(self.service.chest.enabled)
        self.assertTrue(self.client.stopped.is_set())
        self.assertTrue(self.service.chest.client.stopped.is_set())
        self.assertIn('settings disk unavailable', self.service.snapshot()['status'])
        self.assertIn('settings disk unavailable', self.service.snapshot().get('persistence_error', ''))

    def test_failed_save_does_not_prevent_close_and_connection_cleanup(self):
        bridge = self.client.bridge
        self.service.start(113)
        self.service.chest.running = True
        self.fail_saves()

        self.service.close()

        self.assertTrue(self.service.closed.is_set())
        self.assertTrue(self.service.chest.closed)
        self.assertFalse(self.service.running)
        self.assertFalse(self.service.chest.running)
        self.assertIsNone(self.client.bridge)
        self.assertTrue(self.service.close_done.wait(1))
        self.assertTrue(bridge.closed)

    def test_close_does_not_wait_for_native_detach_and_prevents_new_ticks(self):
        entered, release = threading.Event(), threading.Event()
        bridge = self.client.bridge
        def blocked_close():
            entered.set()
            release.wait(2)
        self.service.start(113)
        with unittest.mock.patch.object(bridge, 'close', side_effect=blocked_close):
            started = time.monotonic()
            self.service.close()
            elapsed = time.monotonic()-started
            try:
                self.assertLess(elapsed,.2)
                self.assertTrue(entered.wait(1))
                self.service.tick()
                self.assertEqual(self.lobby.mutations(),[])
            finally:
                release.set()
                self.service.close_done.wait(1)

    def test_confirmed_claim_continues_without_reconnecting_for_a_save_failure(self):
        self.service.start(113)
        self.service.tick()
        bridge = self.client.bridge
        self.fail_saves()
        self.clock.now += 3600

        self.service.tick()

        self.assertIs(self.client.bridge, bridge)
        self.assertTrue(self.service.running)
        self.assertEqual(self.service.cycles, 1)
        self.assertEqual([row[0] for row in self.lobby.mutations()], [
            'makeHomelandFormula', 'onGameCoolDownCompleted', 'makeHomelandFormula'])
        self.assertEqual(self.service.snapshot()['next_action_in'], 3600)
        self.assertIn('settings disk unavailable', self.service.snapshot()['status'])

        self.persist.side_effect = None
        self.service._persist()
        self.assertNotIn('settings disk unavailable', self.service.snapshot()['status'])
