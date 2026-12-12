import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog, room


class StopReturnTests(unittest.TestCase):
    def plugin(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.bridge = Mock(pid=17, rpg_socket='rpg')
        plugin.battle_exit = Mock(process=None)
        plugin.battle_exit.find_battle.return_value = None
        plugin.recovery.client = SimpleNamespace(pid=18)
        return plugin

    def test_f12_waits_for_the_old_observer_then_requests_normal_return(self):
        plugin = self.plugin()
        observer = plugin.battle_exit = AdventureBattleExit()
        old_session, old_process = Mock(), Mock(pid=21)
        observer.session, observer.process = old_session, old_process
        retirement = Mock()
        retirement.wait.side_effect = [False, True]
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.session.target = room()

        with (patch.object(observer, 'find_battle', return_value=22),
              patch.object(observer.background, 'protect'),
              patch('macroflow.execution.adventure_battle_exit.BattleSessionDetach', return_value=retirement) as detach,
              patch('macroflow.execution.adventure_battle_exit.wait_battle_agent', return_value=True),
              patch('psutil.Process', return_value=Mock(pid=22)),
              patch('frida.attach') as attach):
            plugin.stop()
            attach.assert_not_called()

            plugin._restore_lobby(100)
            self.assertTrue(plugin.restore_pending)
            self.assertIsNone(plugin.restore_stage)
            self.assertEqual(plugin.restore_deadline, 120)
            self.assertIn('旧战斗观察器尚未分离', plugin.session.status)
            detach.assert_called_once_with(old_session, old_process)
            attach.assert_not_called()
            plugin.bridge.send.assert_not_called()

            plugin._restore_lobby(101)
            plugin._restore_lobby(102)
            self.assertTrue(plugin.restore_pending)
            self.assertEqual(plugin.restore_stage, 'battle')
            self.assertEqual(retirement.wait.call_count, 2)
            attach.assert_called_once_with(22)
            attach.return_value.create_script.return_value.post.assert_called_once_with({'type': 'return_to_lobby'})
            plugin.bridge.send.assert_not_called()

    def test_stopping_between_settlement_and_hall_refresh_finishes_returning(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.target = room()
        plugin.session.phase = 'occupied'
        plugin.session.battle_started = True
        plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        self.assertEqual(plugin.session.phase, 'idle')
        plugin.stop()
        self.assertTrue(plugin.restore_pending)
        self.assertFalse(plugin.running)
        with patch('macroflow.input.wininput.user32.ShowWindowAsync',
                   side_effect=AssertionError('background cleanup must not reveal game')) as restore:
            plugin._restore_lobby(100)
            self.assertEqual(plugin.bridge.send.call_args.args[:3], ('rpg', 'leaveRpgTeam', []))
            self.assertTrue(plugin.restore_pending)
            plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
            plugin._restore_lobby(101)
        restore.assert_not_called()
        self.assertFalse(plugin.restore_pending)
        self.assertFalse(plugin.session.running)
        self.assertEqual(plugin.bridge.send.call_count, 1)
        plugin.battle_exit.request.assert_not_called()

    def test_stopping_after_the_battle_process_ends_still_restores_the_hall(self):
        plugin = self.plugin()
        plugin.session.target = room()
        plugin.session.phase = 'idle'
        plugin.recovery.page = 'returning'
        plugin.stop()
        self.assertTrue(plugin.restore_pending)

    def test_f12_after_settlement_keeps_the_pending_hall_return(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.target = room()
        plugin.session.phase = 'occupied'
        plugin.session.battle_started = True
        plugin.session.receive({'functionName': 'callbackRpgUserChangeInGameServer', 'parameters': [False]})
        plugin.session.receive({'functionName': 'callBackBattleEnd', 'parameters': [{}]})
        plugin.stop_without_return()
        self.assertTrue(plugin.restore_pending)
        plugin.battle_exit.cancel.assert_not_called()

    def test_stopping_an_unused_plugin_does_not_exit_an_unowned_battle(self):
        plugin = self.plugin()
        plugin.recovery.page = 'battle'
        plugin.stop()
        self.assertFalse(plugin.restore_pending)
        plugin.battle_exit.request.assert_not_called()

    def test_timeout_never_reveals_the_hall_or_repeats_leave_or_restarts(self):
        plugin = self.plugin()
        plugin.restore_pending = True
        plugin.restore_stage = 'team'
        plugin.restore_deadline = 100
        plugin.recovery.restart = Mock()
        with patch('macroflow.input.wininput.user32.ShowWindowAsync', return_value=True) as restore:
            plugin._restore_lobby(100)
        restore.assert_not_called()
        plugin.bridge.send.assert_not_called()
        plugin.recovery.restart.assert_not_called()
        self.assertFalse(plugin.restore_pending)
        self.assertNotIn('已返回冒险大厅', plugin.session.status)

    def test_closed_bound_lobby_stops_all_return_waits_without_using_old_pid(self):
        for stage in ('join', 'loading', 'battle', 'team', None):
            with self.subTest(stage=stage):
                plugin = self.plugin()
                plugin.session.start([1])
                plugin.session.phase = 'occupied'
                plugin.session.target = room()
                plugin.stop()
                plugin.restore_stage = stage
                plugin.session.pending = ('joinRpgRoom', 120)
                plugin.recovery.lobby = Mock(pid=17)
                plugin.recovery.lobby.is_running.return_value = False
                # Detach may already have cleared the bridge PID and sockets.
                plugin.bridge.pid = plugin.bridge.rpg_socket = None
                with patch('macroflow.input.wininput.user32.ShowWindowAsync') as restore:
                    plugin._restore_lobby(100)
                self.assertFalse(plugin.restore_pending)
                self.assertIsNone(plugin.restore_stage)
                self.assertIsNone(plugin.restore_deadline)
                self.assertFalse(plugin.session.running)
                self.assertIn('大厅已关闭', plugin.session.status)
                self.assertNotIn('已返回冒险大厅', plugin.session.status)
                plugin.battle_exit.set_paused.assert_not_called()
                plugin.battle_exit.find_battle.assert_not_called()
                plugin.battle_exit.request.assert_not_called()
                plugin.battle_exit.cancel.assert_called_once()
                plugin.bridge.send.assert_not_called()
                restore.assert_not_called()

    def test_live_lobby_with_inflight_join_keeps_waiting_for_its_confirmation(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.pending = ('joinRpgRoom', 120)
        plugin.stop()
        plugin.recovery.lobby = Mock(pid=17)
        plugin.recovery.lobby.is_running.return_value = True
        plugin._restore_lobby(100)
        self.assertTrue(plugin.restore_pending)
        self.assertEqual(plugin.restore_stage, 'join')
        self.assertIn('在途进房请求确认', plugin.session.status)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.cancel.assert_not_called()

    def test_failed_return_cleanup_cancels_the_armed_native_request(self):
        plugin = self.plugin()
        plugin.restore_pending = True
        plugin.restore_stage = 'battle'
        plugin.restore_deadline = 120
        plugin.bridge.send.side_effect = RuntimeError('team leave send failed')
        plugin._restore_lobby(100)
        self.assertFalse(plugin.restore_pending)
        self.assertIsNone(plugin.restore_stage)
        self.assertIsNone(plugin.restore_deadline)
        plugin.battle_exit.cancel.assert_called_once()
        plugin.bridge.send.assert_called_once()
        self.assertIn('team leave send failed', plugin.session.status)

    def test_f12_waits_for_backend_process_absence_before_trying_team_leave(self):
        plugin = self.plugin()
        plugin.restore_pending = True
        plugin.restore_stage = 'battle'
        plugin.restore_deadline = 120
        plugin._battle_absence_confirmed = Mock(side_effect=[False, True])

        plugin._restore_lobby(100)
        self.assertEqual(plugin.restore_stage, 'battle')
        plugin.battle_exit.close.assert_not_called()
        plugin.bridge.send.assert_not_called()

        plugin._restore_lobby(101)
        self.assertEqual(plugin.restore_stage, 'team')
        plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], plugin.abandon_event)

    def test_definitely_unsent_guarded_f12_leave_keeps_previous_room_state(self):
        plugin = self.plugin()
        plugin.restore_pending = True
        plugin.restore_stage = 'battle'
        plugin.restore_deadline = 120
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 110)
        guard = Mock(side_effect=[False, True])
        plugin._restore_leave_guard = Mock(return_value=guard)

        def send(_role, _name, _params, _stop, *, before_post=None):
            return None if before_post is None or before_post() else False

        plugin.bridge.send.side_effect = send

        plugin._restore_lobby(100)
        self.assertEqual(plugin.restore_stage, 'battle')
        self.assertEqual(plugin.session.phase, 'exiting')
        self.assertEqual(plugin.session.pending, ('return_to_lobby', 110))
        guard.assert_called_once_with()

        plugin._restore_lobby(101)
        self.assertEqual(plugin.restore_stage, 'team')
        self.assertEqual(plugin.session.pending, ('leaveRpgTeam', 120))
        self.assertEqual(guard.call_count, 2)

    def test_return_timeout_uses_backend_recovery_policy(self):
        plugin = self.plugin()
        plugin.session.phase = 'exiting'
        plugin.session.pending = ('return_to_lobby', 100)
        plugin.battle_exit.find_battle.return_value = 22
        plugin.battle_exit.close_process = None
        plugin._recover_stuck_battle_return = Mock(return_value='等待已隔离的战斗端自然退出')

        plugin._advance_exit(101)

        plugin._recover_stuck_battle_return.assert_called_once_with(17, 101)
        plugin.battle_exit.recover_stuck_return.assert_not_called()
        self.assertEqual(plugin.session.status, '等待已隔离的战斗端自然退出')

    def test_default_timeout_passes_backend_desktop_to_normal_recovery(self):
        plugin = self.plugin()
        desktop = object()
        plugin._battle_recovery_desktop = Mock(return_value=desktop)

        plugin._recover_stuck_battle_return(17, 101)

        plugin.battle_exit.recover_stuck_return.assert_called_once_with(17, plugin.stop_event, 101, desktop)

    def test_normal_team_leave_uses_the_same_guard_and_retries_only_when_unsent(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.phase = 'leaving_team'
        guard = Mock(side_effect=[False, True])
        plugin._restore_leave_guard = Mock(return_value=guard)

        def send(_role, _name, _params, _stop, *, before_post=None):
            return None if before_post is None or before_post() else False

        plugin.bridge.send.side_effect = send
        plugin._send(*plugin.session.next_request(100))
        self.assertIsNone(plugin.session.pending)
        self.assertEqual(plugin.session.phase, 'leaving_team')
        guard.assert_called_once_with()

        plugin._send(*plugin.session.next_request(101))
        self.assertEqual(plugin.session.pending[0], 'leaveRpgTeam')
        self.assertEqual(guard.call_count, 2)
        plugin.bridge.send.assert_called_with('rpg', 'leaveRpgTeam', [], plugin.stop_event, before_post=guard)

    def test_default_normal_team_leave_keeps_the_original_bridge_call(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.phase = 'leaving_team'

        plugin._send(*plugin.session.next_request(100))

        plugin.bridge.send.assert_called_once_with('rpg', 'leaveRpgTeam', [], plugin.stop_event)


if __name__ == '__main__':
    unittest.main()
