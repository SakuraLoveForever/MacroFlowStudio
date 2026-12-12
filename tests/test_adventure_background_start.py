import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog


class AdventureBackgroundStartTests(unittest.TestCase):
    def setUp(self):
        bridge = patch('macroflow.execution.adventure_plugin.AdventureBridge',
                       side_effect=lambda *a, **kw: Mock(after_restart=kw.get('after_restart', False)))
        bridge.start()
        self.addCleanup(bridge.stop)

    def plugin(self, *, room_only=False, **options):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('threading.Thread'):
            plugin.start([1], room_only=room_only, **options)
        plugin.recovery = Mock(server_id=1, target_server_id=plugin.recovery.target_server_id, platform_supported=True,
                               desktop=None, launched=None)
        plugin.recovery.in_background.return_value = False
        plugin.login_cache = Mock()
        plugin.battle_exit = Mock()
        plugin.bridge = Mock()
        plugin._resume_note = Mock(return_value="existing lobby")
        return plugin

    def test_current_region_wins_over_the_separate_cold_start_setting(self):
        plugin = self.plugin(prefer_current_server=True)
        plugin.recovery.server_id = 12
        with patch('macroflow.execution.adventure_plugin.game_processes',
                   return_value=[SimpleNamespace(pid=17)]):
            plugin._begin_start(plugin.restart_requested)
        self.assertEqual(plugin.recovery.target_server_id, 12)
        plugin.recovery.restart.assert_not_called()
        plugin.bridge.connect.assert_called_once_with(17)

    def test_current_region_is_checked_before_rejecting_a_cold_private_server(self):
        plugin = self.plugin(prefer_current_server=True, server_id=12, private_desktop=True)
        with patch('macroflow.execution.adventure_plugin.game_processes',
                   return_value=[SimpleNamespace(pid=17)]):
            plugin._begin_start(plugin.restart_requested)
        self.assertEqual(plugin.recovery.target_server_id, 1)
        plugin.bridge.connect.assert_called_once_with(17)

    def test_cold_start_uses_independent_server_when_no_client_exists(self):
        plugin = self.plugin(prefer_current_server=True, server_id=12)
        plugin.recovery.starting_clients.return_value = []
        plugin._close_battle_session = Mock()
        with patch('macroflow.execution.adventure_plugin.game_processes', return_value=[]):
            plugin._begin_start(plugin.restart_requested)
        plugin.recovery.configure.assert_called_once_with(plugin.login_cache.configured_directory.return_value, 12)
        plugin.recovery.launch.assert_called_once()
        plugin.bridge.connect.assert_not_called()

    def test_restart_after_current_region_is_known_does_not_use_cold_region(self):
        plugin = self.plugin(prefer_current_server=True)
        plugin.recovery.server_id = 12
        plugin._close_battle_session = Mock()
        plugin._close_private_battle = Mock()
        plugin._restart_game('测试重启', plugin.restart_requested)
        self.assertEqual(plugin.recovery.target_server_id, 12)
        plugin.recovery.restart.assert_called_once()

    def test_restart_with_unknown_external_region_never_closes_game(self):
        plugin = self.plugin(prefer_current_server=True)
        plugin.recovery.server_id = None
        plugin._stop_private_battle = Mock()
        plugin._restart_game('测试重启', plugin.restart_requested)
        plugin._stop_private_battle.assert_called_once()
        plugin.recovery.restart.assert_not_called()

    def test_normal_desktop_lobby_is_reused_without_restarting_in_both_modes(self):
        for room_only in (False, True):
            with self.subTest(room_only=room_only):
                plugin = self.plugin(room_only=room_only)
                candidate = plugin.restart_requested
                with patch('macroflow.execution.adventure_plugin.game_processes',
                           return_value=[SimpleNamespace(pid=17)]):
                    plugin._begin_start(candidate)
                plugin.recovery.bind.assert_called_once_with(17)
                plugin.recovery.restart.assert_not_called()
                self.assertIs(plugin.session, candidate)
                self.assertFalse(plugin.entry_after_restart)
                plugin.bridge.connect.assert_called_once_with(17)
                self.assertIsNone(plugin.workflow_restart_reason)
                self.assertIsNone(plugin.restart_requested)

    def test_starting_client_is_preserved_while_waiting_for_lobby(self):
        plugin = self.plugin()
        candidate = plugin.restart_requested
        client = Mock(pid=18)
        client.name.return_value = 'MicroClient.exe'
        plugin.recovery.starting_clients.return_value = [client]
        with patch('macroflow.execution.adventure_plugin.game_processes', return_value=[]):
            plugin._begin_start(candidate)
        plugin.recovery.bind_starting_client.assert_called_once_with(client)
        plugin.recovery.restart.assert_not_called()
        self.assertFalse(plugin.entry_after_restart)
        self.assertIsNone(plugin.workflow_restart_reason)

    def test_start_preserves_existing_desktop_setting(self):
        plugin = self.plugin()
        self.assertFalse(plugin.private_desktop)

    def test_private_game_windows_are_not_minimized_before_background_capture(self):
        plugin = self.plugin()
        plugin.private_desktop = True
        plugin.entry.ready = True
        plugin.recovery.desktop = Mock()
        plugin.recovery.page = 'battle_loading'
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin._keep_game_minimized(100)
        minimize.assert_not_called()

    def test_cancellation_before_attach_never_resumes_room_session(self):
        plugin = self.plugin(room_only=True)
        candidate = plugin.restart_requested
        plugin.recovery.bind.side_effect = lambda *a, **kw: plugin.stop_event.set()
        with patch('macroflow.execution.adventure_plugin.game_processes',
                   return_value=[SimpleNamespace(pid=17)]), self.assertRaises(InterruptedError):
            plugin._begin_start(candidate)
        plugin.bridge.connect.assert_not_called()
        self.assertFalse(plugin.restarting)


if __name__ == '__main__':
    unittest.main()
