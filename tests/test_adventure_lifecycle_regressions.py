import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from tests import test_adventure_plugin

class AdventureLifecycleRegressions(unittest.TestCase):
    def plugin(self):
        return test_adventure_plugin.AdventurePluginTests().loading_plugin()

    def test_solo_exit_requires_more_than_ten_continuously_observed_seconds(self):
        session = self.plugin().session
        for now in range(10, 21):
            session.update_peer_levels([], now, activity=0)
            self.assertIsNone(session.next_request(now))
        session.update_peer_levels([], 20.01, activity=0)
        self.assertEqual(session.next_request(20.01), ('battle', 'return_to_lobby', []))
        self.assertIn('10', session.status)

    def test_process_cache_missing_pid_does_not_break_observer(self):
        lobby = Mock(pid=1)
        lobby.parent.return_value = None
        lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        battle = SimpleNamespace(pid=22, info={'name':'SSJJ_BattleClient_Unity.exe',
            'exe':'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'})
        battle.name = lambda: 'SSJJ_BattleClient_Unity.exe'
        battle.exe = lambda: 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'
        battle.parents = lambda: [lobby]
        battle.info = {}
        with patch('psutil.Process', return_value=lobby), patch('psutil.process_iter', return_value=[battle]):
            self.assertEqual(AdventureBattleExit.find_battle(1), 22)

    def test_workflow_recovery_yields_to_first_row_without_restarting_inside_plugin(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.recovery.restart = Mock()
        plugin._restart_game('connection stalled')
        self.assertEqual(plugin.workflow_restart_reason, 'connection stalled')
        plugin.recovery.restart.assert_not_called()
        self.assertFalse(plugin.entry_after_restart)

    def test_standalone_client_restart_discards_old_failure_and_navigation_state(self):
        plugin = self.plugin()
        old_entry = plugin.entry
        plugin.battle_disconnects = 3
        plugin.battle_tcp_identity, plugin.battle_tcp_seen = (22, 100.0), True
        plugin.startup_battle_since = 10
        plugin.disconnected_since = 11
        plugin.tick_error_since = 12
        plugin.network_popup_since = 13
        plugin.last_roster_probe = 500
        with patch.object(plugin.recovery, 'restart'):
            plugin._restart_game('old client disconnected')
        self.assertEqual(plugin.battle_disconnects, 0)
        self.assertIsNone(plugin.battle_tcp_identity)
        self.assertFalse(plugin.battle_tcp_seen)
        for field in ('startup_battle_since', 'disconnected_since', 'tick_error_since', 'network_popup_since'):
            self.assertIsNone(getattr(plugin, field), field)
        self.assertLess(plugin.last_roster_probe, 0)
        self.assertIsNot(plugin.entry, old_entry)
        self.assertTrue(plugin.entry_after_restart)
        self.assertTrue(plugin.bridge.after_restart)
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.connected.return_value = True
        self.assertFalse(plugin._battle_disconnected(598))
        plugin.battle_exit.connected.return_value = False
        with patch.object(plugin, '_restart_game') as restart:
            self.assertFalse(plugin._battle_disconnected(600))
            self.assertFalse(plugin._battle_disconnected(602))
            restart.assert_not_called()
            self.assertTrue(plugin._battle_disconnected(604))
            restart.assert_called_once()

    def test_loaded_battle_disappearing_without_bound_observer_stops_waiting_for_settlement(self):
        plugin = self.plugin()
        plugin.session.battle_loaded = plugin.session.battle_started = True
        plugin.tick(10)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])

    def test_exit_without_battle_confirms_process_and_preserves_team(self):
        plugin = self.plugin()
        team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        plugin.session.team = team
        plugin.session._begin_exit(10, 'test')
        plugin.session.returned = True
        plugin._advance_exit(11)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertIs(plugin.session.team, team)
        self.assertIsNone(plugin.session.pending)

    def test_channel_loss_while_occupied_has_bounded_workflow_recovery(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.bridge.rpg_socket = None
        plugin.tick(10)
        plugin.tick(31)
        self.assertIsNotNone(plugin.workflow_restart_reason)

    def test_settlement_with_live_battle_requests_normal_return(self):
        plugin = self.plugin()
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.watch.return_value = 22
        plugin.session.ended = True
        plugin.tick(10)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.battle_exit.request.assert_called_once()

    def test_workflow_restart_discards_inflight_exit_instead_of_waiting_for_old_step(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.session._begin_exit(10, 'old exit')
        plugin.restore_pending = True
        plugin._restart_game('restart first row')
        plugin.stop_without_return()
        self.assertFalse(plugin.restore_pending)
        self.assertFalse(plugin.session.running)

    def test_disconnected_battle_is_bounded_even_if_process_stays_alive(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.bridge.master_socket = 'master'
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.poll.return_value = False
        plugin.battle_exit.connected.return_value = True
        plugin.tick(8)
        plugin.battle_exit.connected.return_value = False
        for now in (10, 12):
            plugin.tick(now)
            self.assertIsNone(plugin.workflow_restart_reason)
        plugin.tick(14)
        self.assertIn('TCP', plugin.workflow_restart_reason)

    def test_battle_ending_after_two_network_misses_does_not_restart_workflow(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.bridge.master_socket = 'master'
        plugin.session.battle_loaded = True
        plugin.battle_disconnects = 2
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.process.is_running.return_value = False
        plugin.battle_exit.poll.return_value = True
        plugin.battle_exit.connected.return_value = False
        plugin.tick(10)
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])
        self.assertEqual(plugin.battle_disconnects, 0)
        plugin.battle_exit.connected.assert_not_called()

    def test_process_ending_during_third_tcp_probe_does_not_trigger_recovery(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.connected.return_value = True
        plugin._battle_disconnected(8)
        plugin.battle_disconnects = 2
        plugin.battle_exit.process.is_running.side_effect = [True, False]
        plugin.battle_exit.connected.return_value = False
        self.assertFalse(plugin._battle_disconnected(10))
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertEqual(plugin.battle_disconnects, 0)

    def test_closed_battle_with_stale_observer_error_allows_continuation(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.bridge.master_socket = 'master'
        plugin.session.battle_loaded = True
        plugin.battle_exit = AdventureBattleExit()
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.process.is_running.return_value = False
        plugin.battle_exit.error = 'old observer error'
        with patch.object(plugin.battle_exit, 'find_battle', return_value=None):
            plugin.tick(10)
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])
        self.assertIsNone(plugin.battle_exit.process)

    def test_multiple_battles_selects_only_descendant_of_current_microclient(self):
        lobby = Mock(pid=1)
        lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        parent = Mock(pid=5)
        parent.name.return_value = 'MicroClient.exe'
        parent.parent.return_value = None
        parent.exe.return_value = 'E:/Game/MicroClient64/MicroClient.exe'
        lobby.parent.return_value = parent
        own, stale = Mock(pid=22), Mock(pid=23)
        for process in (own, stale):
            process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
            process.exe.return_value = 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'
        own.parents.return_value = [parent]
        stale.parents.return_value = []
        with patch('psutil.Process', return_value=lobby), patch('psutil.process_iter', return_value=[stale, own]):
            self.assertEqual(AdventureBattleExit.find_battle(1), 22)

    def test_multiple_unrelated_battles_are_never_selected_arbitrarily(self):
        lobby = Mock(pid=1)
        lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        lobby.parent.return_value = None
        candidates = [Mock(pid=22), Mock(pid=23)]
        for process in candidates:
            process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
            process.exe.return_value = 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'
            process.parents.return_value = []
        with patch('psutil.Process', return_value=lobby), patch('psutil.process_iter', return_value=candidates):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_unexpected_polling_error_has_bounded_retry(self):
        plugin = self.plugin()
        plugin.room_only = True
        with patch('macroflow.execution.adventure_plugin.tick_error_path') as path:
            path.return_value = Mock()
            with patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10):
                plugin._note_tick_error(KeyError('pid'))
            self.assertIsNone(plugin.workflow_restart_reason)
            with patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=31):
                plugin._note_tick_error(KeyError('pid'))
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertTrue(plugin.stop_event.is_set())
            self.assertIn('KeyError', plugin.session.status)
            self.assertIn('pid', plugin.session.status)

    def test_startup_battle_disconnect_does_not_hide_behind_idle_wait(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.bridge.master_socket = 'master'
        plugin.session.phase = 'idle'
        plugin.recovery.page = 'battle'
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.process = Mock()
        plugin.battle_exit.connected.return_value = True
        plugin.tick(8)
        plugin.battle_exit.connected.return_value = False
        for now in (10, 12, 14):
            plugin.tick(now)
        self.assertIsNotNone(plugin.workflow_restart_reason)

    def test_quota_callback_cannot_erase_pending_native_return_after_settlement(self):
        from tests.test_adventure_rooms import player
        plugin = self.plugin()
        plugin.session.battle_started = True
        plugin.battle_exit.find_battle.return_value = 22
        plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': player()}]})
        self.assertIsNone(plugin.session.quota_wait_started)
        plugin.tick(10)
        self.assertEqual(plugin.session.phase, 'exiting')
        self.assertTrue(plugin.session.returned)
        plugin.battle_exit.find_battle.return_value = None
        plugin._advance_exit(11)
        self.assertEqual(plugin.session.phase, 'idle')

    def test_network_permission_failure_is_unknown_instead_of_a_disconnect(self):
        import psutil
        observer = AdventureBattleExit()
        observer.process = Mock()
        observer.process.net_connections.side_effect = psutil.AccessDenied(22)
        self.assertIsNone(observer.connected())

    def test_server_battle_start_without_prior_join_arms_loading_deadline(self):
        plugin = self.plugin()
        plugin.session.entered_at = None
        plugin.session.clock = Mock(return_value=10)
        plugin.session.receive({'functionName': 'callBackStartRpgGame', 'parameters': []})
        self.assertEqual(plugin.session.entered_at, 10)
        self.assertTrue(plugin.session.loading_expired(31))

    def test_transient_channel_invalidation_is_not_reported_as_terminal_workflow_failure(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin.session.pending = ('joinRpgRoom', 100)
        plugin.bridge.connection_lost = True
        plugin.session.invalidate('connection lost')
        self.assertTrue(plugin.snapshot()['running'])
        plugin.tick(10)
        self.assertIsNotNone(plugin.workflow_restart_reason)

if __name__ == '__main__':
    unittest.main()
