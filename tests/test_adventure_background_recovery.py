"""A changing battle-process list must not terminate the workflow."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.adventure_battle_exit import AdventureBattleExit
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog


class AdventureBackgroundRecoveryTests(unittest.TestCase):
    def run_ambiguous_battles(self, *, persistent, paused=False):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.room_only = True
        plugin.bridge.session = Mock()
        plugin.bridge.close = Mock()
        plugin.bridge.send = Mock()
        plugin.battle_exit.close = Mock()
        plugin.recovery.close = Mock()
        lobby = Mock(pid=1)
        lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        lobby.parent.return_value = None
        battles = [Mock(pid=22), Mock(pid=23)]
        for battle in battles:
            battle.name.return_value = 'SSJJ_BattleClient_Unity.exe'
            battle.exe.return_value = 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'
            battle.parents.return_value = [lobby]
        rounds, clock = [], [10.0]

        def tick(now):
            rounds.append(now)
            if len(rounds) > (2 if persistent else 1):
                if not persistent:
                    battles.pop()
                    self.assertEqual(AdventureBattleExit.find_battle(1), 22)
                plugin.closed.set()
                return
            clock[0] = 10 if len(rounds) == 1 else 31
            AdventureBattleExit.find_battle(1)

        plugin.tick = Mock(side_effect=tick)
        with patch('psutil.Process', return_value=lobby), \
                patch('psutil.process_iter', return_value=battles), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=lambda: clock[0]), \
                patch('macroflow.execution.adventure_plugin.tick_error_path', return_value=Mock()), \
                patch.object(plugin.closed, 'wait', return_value=False):
            plugin.set_paused(paused)
            plugin.run()
        return plugin, rounds

    def test_owned_battle_overlap_keeps_workflow_running_without_choosing_a_process(self):
        plugin, rounds = self.run_ambiguous_battles(persistent=False)
        self.assertEqual(len(rounds), 2)
        self.assertTrue(plugin.session.running)
        self.assertFalse(plugin.stop_event.is_set())
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertIn('继续等待', plugin.session.status)
        plugin.bridge.send.assert_not_called()

    def test_persistent_battle_overlap_requests_workflow_restart_instead_of_failure(self):
        plugin, _ = self.run_ambiguous_battles(persistent=True)
        self.assertIsNotNone(plugin.workflow_restart_reason)
        self.assertFalse(plugin.stop_event.is_set())
        plugin.bridge.send.assert_not_called()

    def test_persistent_battle_overlap_does_not_restart_while_paused(self):
        plugin, rounds = self.run_ambiguous_battles(persistent=True, paused=True)
        self.assertEqual(len(rounds), 3)
        self.assertIsNone(plugin.workflow_restart_reason)
        plugin.bridge.send.assert_not_called()

    def test_persistent_unity_guard_attach_timeout_requests_workflow_restart(self):
        from frida import OperationCancelledError

        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1])
        plugin.room_only = True
        plugin.bridge.pid, plugin.bridge.session = 1, Mock()
        plugin.bridge.close = Mock()
        plugin.bridge.send = Mock()
        plugin.recovery.close = Mock()
        clock = [10.0]
        attempts = []

        def tick(now):
            attempts.append(now)
            if len(attempts) > 2:
                plugin.closed.set()
                return
            if len(attempts) == 2:
                clock[0] += plugin.stall_seconds + 1
            plugin._observe_battle(plugin.battle_exit.protect)

        plugin.tick = tick
        with patch.object(plugin.battle_exit, 'find_battle', return_value=22), \
                patch('psutil.Process', return_value=Mock(pid=22)), \
                patch('frida.attach', side_effect=OperationCancelledError('operation was cancelled')) as attach, \
                patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=lambda: clock[0]), \
                patch('macroflow.execution.adventure_plugin.tick_error_path', return_value=Mock()), \
                patch.object(plugin.closed, 'wait', return_value=False):
            plugin.run()

        self.assertEqual(len(attempts), 2)
        self.assertEqual(attach.call_count, 2)
        self.assertIsNone(plugin.workflow_terminal_failure)
        self.assertIn('战斗端原生操作超时', plugin.workflow_restart_reason or '')
        plugin.bridge.send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
