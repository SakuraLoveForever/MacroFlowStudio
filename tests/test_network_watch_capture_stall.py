"""Process death must remain observable while native frame capture is stalled."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import psutil

from macroflow.execution.game_network_watch import GameNetworkWatch
from macroflow.execution.player import MacroPlayer, PlaybackStopped


class NetworkWatchCaptureStallTests(unittest.TestCase):
    def setUp(self):
        self.player = MacroPlayer()
        self.player.on_restart_workflow_request = Mock(return_value=True)
        self.watch = GameNetworkWatch(
            self.player, lifecycle_lock=threading.RLock(), stop_generation=lambda: 0)
        self.recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None)
        self.recovery.client.children.return_value = []
        self.recovery.lobby.net_connections.return_value = []
        self.watch.bind(self.recovery)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.watch.close)
        self.addCleanup(self.release.set)

        def capture(*_):
            self.entered.set()
            if not self.release.wait(5):
                raise AssertionError('test did not release its simulated capture')
            return None

        self.watch.entry._capture = capture
        self.watch._capture_client = Mock(return_value=None)
        self.watch.thread.start()
        self.assertTrue(self.entered.wait(2), 'network thread did not enter capture')

    def test_closed_lobby_restarts_while_capture_has_not_returned(self):
        self.recovery.lobby.is_running.return_value = False
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.assertFalse(self.release.is_set())
        action = self.player.on_restart_workflow_request.call_args.args[0]
        self.assertEqual(action['restart_workflow_target_row'], 1)
        self.assertTrue(action['restart_workflow_restore_repeats'])
        self.assertIn('大厅进程已关闭', action['trigger_reason'])

    def test_query_error_does_not_restart_but_later_confirmed_death_does(self):
        self.recovery.client.is_running.side_effect = psutil.AccessDenied(2)
        self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()
        self.recovery.client.is_running.side_effect = None
        self.recovery.client.is_running.return_value = False
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.assertIn('微端进程已关闭',
                      self.player.on_restart_workflow_request.call_args.args[0]['trigger_reason'])

    def test_rebind_discards_old_process_death(self):
        self.recovery.lobby.is_running.return_value = False
        replacement = SimpleNamespace(client=Mock(pid=4), lobby=Mock(pid=5), desktop=None)
        replacement.client.children.return_value = []
        replacement.lobby.net_connections.return_value = []
        self.watch.bind(replacement)
        self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()

    def test_emergency_stop_keeps_priority_over_closed_process(self):
        self.recovery.lobby.is_running.return_value = False
        self.player.stop_event.set()
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()

    def test_paused_workflow_defers_restart_until_resume(self):
        self.recovery.lobby.is_running.return_value = False
        self.player.pause()
        self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()
        self.player.resume()
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()

    def test_unreadable_lobby_does_not_mask_confirmed_client_death(self):
        self.recovery.lobby.is_running.side_effect = psutil.AccessDenied(3)
        self.recovery.client.is_running.return_value = False
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.assertIn('微端进程已关闭',
                      self.player.on_restart_workflow_request.call_args.args[0]['trigger_reason'])

    def test_f12_arriving_during_process_query_prevents_restart(self):
        def query():
            self.player.stop_event.set()
            return False

        self.recovery.lobby.is_running.side_effect = query
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()

    def test_pause_arriving_during_process_query_defers_restart(self):
        def query():
            self.player.pause()
            return False

        self.recovery.lobby.is_running.side_effect = query
        self.watch.checkpoint()
        self.player.on_restart_workflow_request.assert_not_called()
        self.player.resume()
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
