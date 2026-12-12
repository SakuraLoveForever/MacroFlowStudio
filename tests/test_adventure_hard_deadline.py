"""Battle deadlines and cleanup must not depend on visual or stale state."""
import unittest
from unittest.mock import Mock, patch

from tests import test_adventure_plugin
from tests.test_adventure_rooms import player, room


class AdventureHardDeadlineTests(unittest.TestCase):
    def plugin(self):
        plugin = test_adventure_plugin.AdventurePluginTests().loading_plugin()
        plugin.session.battle_started = plugin.session.battle_loaded = True
        plugin.session.stay_seconds = 60
        plugin.battle_exit.find_battle.return_value = 22
        return plugin

    def test_deadline_precedes_network_popup_wait(self):
        plugin = self.plugin()
        plugin._network_failure = Mock(return_value=True)
        plugin.tick(60)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.battle_exit.request.assert_called_once()
        plugin._network_failure.assert_not_called()

    def test_deadline_precedes_roster_observer_failure(self):
        plugin = self.plugin()
        plugin.battle_exit.watch.side_effect = RuntimeError('roster unavailable')
        plugin.tick(60)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.battle_exit.request.assert_called_once()

    def test_disappeared_battle_can_retain_team_without_obsolete_return_callback(self):
        plugin = self.plugin()
        plugin.session._begin_exit(60, 'deadline')
        plugin.battle_exit.find_battle.return_value = None
        plugin._advance_exit(61)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertIsNone(plugin.session.next_request(61))
        self.assertFalse(plugin.session.returned)

    def test_process_end_is_consumed_before_exit_confirmation_timeout(self):
        plugin = self.plugin()
        plugin.session._begin_exit(60, 'deadline')
        plugin.battle_exit.find_battle.return_value = None
        plugin._advance_exit(90)
        self.assertTrue(plugin.session.running)
        self.assertEqual(plugin.session.phase, 'idle')

    def test_timed_exit_reuses_team_after_quota_refresh(self):
        plugin = self.plugin()
        plugin.session.team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        plugin.session.team_known = True
        plugin.session.clock = Mock(return_value=61)
        plugin.bridge.master_socket = 'master'
        plugin.tick(60)
        plugin.battle_exit.find_battle.return_value = None
        plugin.tick(61)
        self.assertEqual(plugin.session.phase, 'idle')
        plugin.bridge.send.assert_any_call('master', 'getClientRpgUserInfo', [], plugin.activity_stop)
        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': player()}]})
        plugin.room_only = True
        plugin.bridge.master_socket = 'master'
        plugin.session.guild = ''
        plugin.session.rooms, plugin.session.rooms_ready = {'1': room()}, True
        plugin.tick(65)
        join = plugin.bridge.send.call_args
        self.assertEqual(join.args, ('rpg', 'joinRpgRoom', ['1', ''], plugin.activity_stop))
        self.assertTrue(callable(join.kwargs['before_post']))
        self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])

    def test_exit_timeout_recovers_only_the_battle_while_lobby_surface_is_unavailable(self):
        plugin = self.plugin()
        plugin.room_only = True
        plugin._restart_game = Mock()
        plugin.session.clock = Mock(return_value=94)
        plugin.bridge.master_socket = 'master'
        team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
        plugin.session.team, plugin.session.team_known = team, True
        plugin.tick(60)
        plugin.tick(90)
        plugin.battle_exit.recover_stuck_return.assert_called_once_with(17, plugin.stop_event, 90,
                                                                       plugin.recovery.desktop)
        self.assertEqual(plugin.session.phase, 'exiting')
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.find_battle.return_value = None
        plugin.tick(94)
        self.assertEqual(plugin.session.phase, 'idle')
        self.assertIs(plugin.session.team, team)
        plugin.bridge.send.assert_any_call('master', 'getClientRpgUserInfo', [], plugin.activity_stop)
        plugin._restart_game.assert_not_called()

    def test_next_room_reuses_team_after_unity_ends_even_if_lobby_picture_is_loading(self):
        for native_return in (False, True):
            for previous_difficulty in (16, 17):
                with self.subTest(native_return=native_return, previous_difficulty=previous_difficulty):
                    plugin = self.plugin()
                    plugin.room_only = True
                    plugin._refresh_config = Mock()
                    plugin.recovery.page = 'client_loading'
                    plugin.bridge.master_socket = 'master'
                    plugin.session.clock = Mock(return_value=10)
                    plugin.session.team = {'rpgGameDifficultyId': previous_difficulty, 'multipleId': 2}
                    plugin.session.team_known = True
                    plugin.session.guild = ''
                    plugin.session.rooms, plugin.session.rooms_ready = {'1': room()}, True
                    plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
                    if native_return:
                        plugin.tick(9)
                        plugin.battle_exit.request.assert_called_once()
                    plugin.battle_exit.find_battle.return_value = None
                    plugin.network_entry._capture.return_value = (object(),)
                    with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=False), \
                            patch('macroflow.execution.adventure_plugin.loading_shell_visible', return_value=True):
                        plugin.tick(10)
                        self.assertEqual([call.args[1] for call in plugin.bridge.send.call_args_list],
                                         ['getClientRpgUserInfo', 'getTeamInfo', 'getRpgRoomList'])
                        plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                                'parameters': [{'rpgBean': player()}]})
                        plugin.tick(11)
                        if previous_difficulty != 16:
                            self.assertEqual(plugin.bridge.send.call_args.args[1:3], ('changeMultipleRpgTeam', [16, 2]))
                            plugin.session.receive({'functionName': 'callbackChangeRpgTeam', 'parameters': [0, 16, 2]})
                            plugin.tick(12)
                    self.assertEqual(plugin.bridge.send.call_args.args[1:3], ('joinRpgRoom', ['1', '']))
                    self.assertNotIn('leaveRpgTeam', [call.args[1] for call in plugin.bridge.send.call_args_list])

    def test_paused_worker_finishes_a_settled_battle_and_never_joins_again(self):
        for returned_before_exit in (False, True):
            with self.subTest(returned_before_exit=returned_before_exit):
                plugin = self.plugin()
                plugin.room_only = True
                plugin._refresh_config = Mock()
                plugin._network_failure = Mock(return_value=False)
                plugin._restart_game = Mock()
                plugin.bridge.close = Mock()
                plugin.recovery.close = Mock()
                plugin.battle_exit.request.return_value = 22
                team = {'rpgGameDifficultyId': 16, 'multipleId': 2}
                plugin.session.team, plugin.session.team_known = team, True
                plugin.set_paused(True)
                plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
                if returned_before_exit:
                    plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer',
                                            'parameters': [False]})

                def battle_closed(_):
                    plugin.battle_exit.find_battle.return_value = None

                def quota_refreshed(_):
                    plugin.session.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                            'parameters': [{'rpgBean': player()}]})
                    plugin.session.guild = ''
                    plugin.session.rooms, plugin.session.rooms_ready = {'1': room()}, True

                actions = iter([battle_closed, quota_refreshed])
                with patch.object(plugin.closed, 'wait',
                                  side_effect=lambda timeout: next(actions, lambda _: plugin.closed.set())(timeout)):
                    plugin.run()

                plugin.battle_exit.request.assert_called_once_with(17, plugin.stop_event)
                plugin.bridge.send.assert_not_called()
                self.assertIs(plugin.session.team, team)
                self.assertEqual(plugin.session.phase, 'idle')
                self.assertTrue(plugin.paused)
                plugin._network_failure.assert_not_called()
                plugin._restart_game.assert_not_called()

    def test_paused_battle_without_settlement_is_not_abandoned_at_the_stay_limit(self):
        plugin = self.plugin()
        plugin._refresh_config = Mock()
        plugin.set_paused(True)
        plugin.tick(120)
        self.assertEqual(plugin.session.phase, 'occupied')
        plugin.battle_exit.request.assert_not_called()
        plugin.bridge.send.assert_not_called()

    def test_f12_finishes_an_exit_that_was_waiting_for_the_battle_hook(self):
        plugin = self.plugin()
        plugin.battle_exit.return_requested = False
        plugin.battle_exit.request.return_value = None
        plugin.tick(60)
        plugin.battle_exit.request.reset_mock()
        plugin.battle_exit.request.return_value = 22
        plugin.stop()

        plugin._restore_lobby(61)
        plugin._restore_lobby(62)
        plugin.battle_exit.request.assert_called_once_with(plugin.bridge.pid, plugin.abandon_event)

        plugin.battle_exit.find_battle.return_value = None
        plugin._restore_lobby(63)
        plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], plugin.abandon_event)
        plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
        plugin._restore_lobby(64)
        self.assertFalse(plugin.restore_pending)

    def test_f12_lobby_return_never_unminimizes_or_restacks_game(self):
        plugin = self.plugin()
        plugin.stop()
        plugin.battle_exit.find_battle.return_value = None
        with patch('macroflow.input.wininput.user32.ShowWindowAsync') as restore:
            plugin._restore_lobby(100)
            plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
            plugin._restore_lobby(101)
        self.assertFalse(plugin.restore_pending)
        self.assertIn('已返回冒险大厅', plugin.session.status)
        restore.assert_not_called()


if __name__ == '__main__':
    unittest.main()
