"""An unrelated process race must not erase verified battle ownership."""
import unittest
from unittest.mock import Mock, patch

import psutil

from macroflow.execution.adventure_battle_exit import AdventureBattleExit


class BattleProcessDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.lobby = Mock(pid=1)
        self.lobby.exe.return_value = 'E:/Game/Lobby/AirLobbyPreloader.exe'
        self.parent = Mock(pid=10)
        self.parent.name.return_value = 'MicroClient.exe'
        self.parent.exe.return_value = 'E:/Game/MicroClient/MicroClient.exe'
        self.parent.parent.return_value = None
        self.lobby.parent.return_value = self.parent

    def battle(self, pid, ancestors):
        process = Mock(pid=pid)
        process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        process.exe.return_value = 'E:/Game/battle/1_64/SSJJ_BattleClient_Unity.exe'
        process.parents.return_value = ancestors
        return process

    def test_unreadable_foreign_ancestry_cannot_erase_verified_battle(self):
        own = self.battle(22, [self.parent])
        foreign = self.battle(23, [])
        for error in (psutil.NoSuchProcess(23), psutil.AccessDenied(23)):
            for candidates in ([own, foreign], [foreign, own]):
                with self.subTest(error=type(error).__name__, order=[p.pid for p in candidates]):
                    foreign.parents.side_effect = error
                    with patch('psutil.Process', return_value=self.lobby), \
                            patch('psutil.process_iter', return_value=candidates):
                        self.assertEqual(AdventureBattleExit.find_battle(1), 22)

    def test_unreadable_lobby_parent_preserves_direct_child_ownership(self):
        own, foreign = self.battle(22, [self.lobby]), self.battle(23, [])
        for error in (psutil.NoSuchProcess(10), psutil.AccessDenied(10)):
            with self.subTest(error=type(error).__name__):
                self.lobby.parent.side_effect = error
                with patch('psutil.Process', return_value=self.lobby), \
                        patch('psutil.process_iter', return_value=[own, foreign]):
                    self.assertEqual(AdventureBattleExit.find_battle(1), 22)

    def test_unknown_candidates_cannot_authorize_a_return_request(self):
        candidates = [self.battle(22, []), self.battle(23, [])]
        candidates[1].parents.side_effect = psutil.AccessDenied(23)
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=candidates):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_two_verified_candidates_remain_ambiguous(self):
        candidates = [self.battle(22, [self.parent]), self.battle(23, [self.parent])]
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=candidates):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_single_foreign_battle_cannot_be_adopted_by_installation_alone(self):
        candidate = self.battle(23, [Mock(pid=90)])
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[candidate]):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_single_unknown_battle_cannot_be_adopted(self):
        candidate = self.battle(23, [])
        candidate.parents.side_effect = psutil.AccessDenied(23)
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[candidate]):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_battle_ending_during_ancestry_check_is_not_a_foreign_client(self):
        candidate = self.battle(22, [])
        candidate.parents.side_effect = psutil.NoSuchProcess(22)
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[candidate]):
            self.assertIsNone(AdventureBattleExit.find_battle(1))

    def test_vanished_candidate_cannot_hide_an_unverifiable_one(self):
        ended, unknown = self.battle(22, []), self.battle(23, [Mock(pid=90)])
        ended.parents.side_effect = psutil.NoSuchProcess(22)
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[ended, unknown]):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_battle_can_share_microclient_above_the_lobby_launcher(self):
        launcher = Mock(pid=11)
        launcher.name.return_value = 'WDlauncher.exe'
        launcher.exe.return_value = 'E:/Game/Lobby/WDlauncher.exe'
        launcher.parent.return_value = self.parent
        self.lobby.parent.return_value = launcher
        own, foreign = self.battle(22, [self.parent]), self.battle(23, [Mock(pid=90)])
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[own, foreign]):
            self.assertEqual(AdventureBattleExit.find_battle(1), 22)

    def test_ancestor_outside_installation_cannot_authorize_battle(self):
        self.parent.exe.return_value = 'E:/Other/MicroClient.exe'
        candidate = self.battle(23, [self.parent])
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[candidate]):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)

    def test_shared_launcher_above_current_microclient_cannot_authorize_another_client(self):
        shared = Mock(pid=90)
        shared.name.return_value = 'WDlauncher.exe'
        shared.exe.return_value = 'E:/Game/WDlauncher.exe'
        shared.parent.return_value = None
        self.parent.parent.return_value = shared
        candidate = self.battle(23, [Mock(pid=91), shared])
        with patch('psutil.Process', return_value=self.lobby), \
                patch('psutil.process_iter', return_value=[candidate]):
            with self.assertRaisesRegex(RuntimeError, '未退出任何房间'):
                AdventureBattleExit.find_battle(1)


if __name__ == '__main__':
    unittest.main()
