"""Missing TCP proves loss only after a healthy sample of this battle identity."""
import unittest
from unittest.mock import Mock

from tests import test_adventure_plugin


class AdventureTcpBaselineTests(unittest.TestCase):
    def plugin(self):
        plugin = test_adventure_plugin.AdventurePluginTests().loading_plugin()
        plugin.room_only = True
        process = Mock(pid=22)
        process.create_time.return_value = 100.0
        plugin.battle_exit.process = process
        plugin._restart_game = Mock()
        return plugin

    def test_no_tcp_ever_observed_does_not_restart_loading_or_udp_battle(self):
        plugin = self.plugin()
        plugin.battle_exit.connected.return_value = False
        for now in (0, 2, 4, 60, 120, 600):
            self.assertFalse(plugin._battle_disconnected(now))
        plugin._restart_game.assert_not_called()
        self.assertTrue(plugin.session.running)

    def test_three_missing_samples_after_healthy_tcp_restart_same_battle(self):
        plugin = self.plugin()
        plugin.battle_exit.connected.side_effect = [True, False, False, False]
        for now in (0, 2, 4):
            self.assertFalse(plugin._battle_disconnected(now))
        self.assertTrue(plugin._battle_disconnected(6))
        plugin._restart_game.assert_called_once()

    def test_settlement_arriving_during_tcp_loss_uses_the_local_return(self):
        plugin = self.plugin()
        session = plugin.session
        session.battle_loaded = session.battle_started = True
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.connected.side_effect = [True, False, False]
        for now in (0, 2, 4):
            self.assertFalse(plugin._battle_disconnected(now))

        def settle_then_report_loss():
            session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
            return False

        plugin.battle_exit.connected.side_effect = settle_then_report_loss
        self.assertFalse(plugin._battle_disconnected(6))
        plugin._restart_game.assert_not_called()
        self.assertTrue(plugin._finish_battle_return(6))
        self.assertEqual(session.phase, 'exiting')
        plugin.battle_exit.request.assert_called_once_with(plugin.bridge.pid, plugin.stop_event)

    def test_reused_pid_cannot_inherit_the_previous_battles_tcp_baseline(self):
        plugin = self.plugin()
        plugin.battle_exit.connected.return_value = True
        plugin._battle_disconnected(0)
        replacement = Mock(pid=22)
        replacement.create_time.return_value = 200.0
        plugin.battle_exit.process = replacement
        plugin.battle_exit.connected.return_value = False
        for now in (2, 4, 6, 8):
            self.assertFalse(plugin._battle_disconnected(now))
        plugin._restart_game.assert_not_called()

    def test_unknown_sample_breaks_consecutive_loss_without_forgetting_healthy_tcp(self):
        plugin = self.plugin()
        plugin.battle_exit.connected.side_effect = [True, False, False, None, False, False, False]
        for now in (0, 2, 4, 6, 8, 10):
            self.assertFalse(plugin._battle_disconnected(now))
        self.assertTrue(plugin._battle_disconnected(12))


if __name__ == '__main__':
    unittest.main()
