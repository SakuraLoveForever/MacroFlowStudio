"""Read-only process/TCP recovery evidence; no game or windows are created."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import game_network_watch as network
from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from macroflow.execution.game_network_watch import GameNetworkWatch
from macroflow.execution.player import MacroPlayer, PlaybackStopped


def socket(port=2000, ip='203.0.113.1', status=psutil.CONN_ESTABLISHED):
    return SimpleNamespace(status=status, raddr=SimpleNamespace(ip=ip, port=port))


class GameWatchProcessHealthTests(unittest.TestCase):
    def setUp(self):
        self.player = MacroPlayer()
        self.player.on_restart_workflow_request = Mock(return_value=True)
        self.watch = GameNetworkWatch(self.player, lifecycle_lock=threading.RLock(),
                                      stop_generation=lambda: 0)
        self.addCleanup(self.watch.close)
        self.client, self.lobby = Mock(pid=2), Mock(pid=3)
        self.client.children.return_value = []
        self.lobby.net_connections.return_value = []
        self.recovery = SimpleNamespace(client=self.client, lobby=self.lobby, desktop=None)
        self.watch.bind(self.recovery)
        self.watch.entry._capture = Mock(return_value=None)
        battle_patch = patch.object(AdventureBattleExit, 'find_battle', return_value=None)
        self.find_battle = battle_patch.start()
        self.addCleanup(battle_patch.stop)

    def renderer(self, kind='ppapi'):
        child = Mock(pid=4)
        child.cmdline.return_value = ['MicroClient.exe', '--type=' + kind]
        return child

    def test_previously_observed_flash_process_loss_requests_fresh_workflow(self):
        self.client.children.return_value = [self.renderer()]
        self.watch.tick(0)
        self.client.children.return_value = []
        self.watch.tick(1)
        self.watch.tick(3.9)
        self.assertFalse(self.watch.failure)
        self.watch.tick(4)
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        action = self.player.on_restart_workflow_request.call_args.args[0]
        self.assertIn('Flash', action['trigger_reason'])
        self.assertEqual(action['restart_workflow_target_row'], 1)

    def test_replacement_renderer_within_grace_does_not_restart(self):
        self.client.children.return_value = [self.renderer('renderer')]
        self.watch.tick(0)
        self.client.children.return_value = []
        self.watch.tick(1)
        self.client.children.return_value = [self.renderer('renderer')]
        self.watch.tick(3)
        self.watch.tick(8)
        self.assertFalse(self.watch.failure)

    def test_never_observed_flash_child_or_tcp_is_not_failure(self):
        for now in (0, 3, 60, 120):
            self.watch.tick(now)
        self.assertFalse(self.watch.failure)

    def test_web_or_loopback_connection_does_not_mask_lost_game_tcp(self):
        self.lobby.net_connections.return_value = [socket()]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = [socket(443), socket(80), socket(2000, '127.0.0.1')]
        self.watch.tick(1)
        self.watch.tick(4)
        self.assertFalse(self.watch.failure)
        self.watch.tick(8.4)
        self.assertFalse(self.watch.failure)
        self.watch.tick(9)
        self.assertIn('TCP 连接全部断开持续 8 秒', self.watch.failure)
        self.lobby.kill.assert_not_called()
        self.client.kill.assert_not_called()

    def test_lobby_tcp_loss_waits_until_the_owned_unity_battle_ends(self):
        self.lobby.net_connections.return_value = [socket()]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = []
        self.find_battle.return_value = 42
        self.watch.tick(1)
        self.watch.tick(4)
        self.watch.tick(8)
        self.assertFalse(self.watch.failure)
        self.find_battle.assert_called_with(self.lobby.pid)
        self.find_battle.return_value = None
        self.watch.tick(9)
        self.watch.tick(16.4)
        self.assertFalse(self.watch.failure)
        self.watch.tick(17)
        self.assertIn('TCP', self.watch.failure)

    def test_permission_error_breaks_tcp_failure_continuity(self):
        self.lobby.net_connections.return_value = [socket()]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = []
        self.watch.tick(1)
        self.lobby.net_connections.side_effect = psutil.AccessDenied(3)
        self.watch.tick(3)
        self.lobby.net_connections.side_effect = None
        self.watch.tick(4)
        self.watch.tick(11.4)
        self.assertFalse(self.watch.failure)
        self.watch.tick(12)
        self.assertIn('TCP', self.watch.failure)

    def test_checkpoint_can_detect_loss_without_waiting_for_capture(self):
        self.client.children.return_value = [self.renderer()]
        with patch('macroflow.execution.game_network_watch.time.monotonic', return_value=0):
            self.watch.checkpoint()
        self.client.children.return_value = []
        with patch('macroflow.execution.game_network_watch.time.monotonic', return_value=1):
            self.watch.checkpoint()
        with patch('macroflow.execution.game_network_watch.time.monotonic', return_value=4):
            with self.assertRaises(PlaybackStopped):
                self.watch.checkpoint()

    def test_pause_does_not_age_failure_evidence(self):
        self.lobby.net_connections.return_value = [socket()]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = []
        self.watch.tick(1)
        self.player.pause()
        self.watch.tick(100)
        self.player.resume()
        self.watch.tick(101)
        self.assertFalse(self.watch.failure)
        self.watch.tick(109)
        self.assertIn('TCP', self.watch.failure)

    def test_protocol_confirmed_port_eighty_is_game_evidence_and_browser_tls_cannot_mask_loss(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        channel = network.game_channel_callback(3)
        channel(80)
        self.lobby.net_connections.return_value = [socket(80), socket(443)]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = [socket(443)]
        self.watch.tick(1)
        self.watch.tick(9)
        self.assertIn('TCP', self.watch.failure)

    def test_stale_protocol_evidence_cannot_reclassify_new_binding(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        stale = network.game_channel_callback(3)
        self.watch.reset()
        self.watch.bind(self.recovery)
        stale(443)
        self.lobby.net_connections.return_value = [socket(443)]
        self.watch.tick(0)
        self.lobby.net_connections.return_value = []
        self.watch.tick(1)
        self.watch.tick(4)
        self.assertFalse(self.watch.failure)


if __name__ == '__main__':
    unittest.main()
