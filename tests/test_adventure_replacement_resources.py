"""A pending battle detach blocks a replacement lobby or game restart."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests.test_adventure_rooms import catalog


class AdventureReplacementResourcesTests(unittest.TestCase):
    def setUp(self):
        policy = RoomPolicy(catalog())
        self.plugin = AdventureRoomPlugin(SimpleNamespace(), policy)
        self.candidate = RoomSession(policy)
        self.plugin.battle_exit.close = Mock(return_value=False)
        self.plugin.bridge.close = Mock()

    def test_unconfirmed_battle_detach_blocks_candidate_and_bridge_replacement(self):
        old_session, old_bridge = self.plugin.session, self.plugin.bridge
        with patch(
            'macroflow.execution.adventure_plugin.AdventureBridge',
            side_effect=AssertionError('旧战斗会话分离前不能创建替代大厅连接'),
        ) as create_bridge:
            with self.assertRaises(RuntimeError):
                self.plugin._activate(self.candidate, fresh=True)

        self.assertIs(self.plugin.session, old_session)
        self.assertIs(self.plugin.bridge, old_bridge)
        create_bridge.assert_not_called()
        old_bridge.close.assert_not_called()

    def test_unconfirmed_battle_detach_blocks_game_launch(self):
        self.plugin.restart_requested = self.candidate
        self.plugin.login_cache.configured_directory = Mock()
        self.plugin.recovery.configure = Mock()
        self.plugin.recovery.starting_clients = Mock(return_value=[])
        self.plugin.recovery.launch = Mock()
        with patch('macroflow.execution.adventure_plugin.game_processes', return_value=[]):
            with self.assertRaises(RuntimeError):
                self.plugin._begin_start(self.candidate)

        self.plugin.recovery.launch.assert_not_called()
        self.assertFalse(self.plugin.restarting)

    def test_unconfirmed_battle_detach_blocks_game_restart(self):
        old_session, old_bridge = self.plugin.session, self.plugin.bridge
        self.plugin.restart_requested = self.candidate
        self.plugin.recovery.process_summary = Mock(return_value='原游戏进程仍在运行')
        self.plugin.login_cache.preflight = Mock()
        self.plugin.recovery.restart = Mock(
            side_effect=AssertionError('旧战斗会话分离前不能关闭或启动游戏'),
        )
        with patch.object(self.plugin, '_activate') as activate:
            with self.assertRaises(RuntimeError):
                self.plugin._restart_game('切换区服', self.candidate)

        self.assertIs(self.plugin.session, old_session)
        self.assertIs(self.plugin.bridge, old_bridge)
        self.assertFalse(self.plugin.restarting)
        self.plugin.recovery.restart.assert_not_called()
        activate.assert_not_called()
