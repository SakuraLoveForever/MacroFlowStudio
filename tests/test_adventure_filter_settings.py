"""VIP preferences persist; excluded rooms belong only to one automation run."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin, current_adventure_config, load_selection, save_selection
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog, room


class AdventureFilterSettingsTests(unittest.TestCase):
    def test_vip_settings_default_to_enabled_seven_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'selection.json'
            self.assertEqual(load_selection([1], path)[9:11], (True, 7))
            save_selection([1], [1], path, peer_vip_enabled=True, min_peer_vip=18)
            self.assertEqual(load_selection([1], path)[9:11], (True, 18))
            with patch('macroflow.execution.adventure_plugin.selection_path', return_value=path):
                config = current_adventure_config()
            self.assertTrue(config['peer_vip_enabled'])
            self.assertEqual(config['min_peer_vip'], 18)

    def test_explicit_plugin_start_uses_fresh_exclusions_and_passes_vip_settings(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.skipped_rooms.add(plugin.session.room_key(room()))
        with patch('macroflow.execution.adventure_plugin.threading.Thread'):
            plugin.start([1], peer_vip_enabled=True, min_peer_vip=9)
        self.assertFalse(plugin.restart_requested.skipped_rooms)
        self.assertTrue(plugin.restart_requested.peer_vip_enabled)
        self.assertEqual(plugin.restart_requested.min_peer_vip, 9)

    def test_internal_game_recovery_preserves_run_exclusions_and_vip_settings(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([1], peer_vip_enabled=True, min_peer_vip=9)
        key = plugin.session.room_key(room())
        plugin.session.skipped_rooms.add(key)
        plugin.login_cache = Mock()
        plugin.recovery.restart = Mock()
        plugin._restart_game('recovery test')
        self.assertEqual(plugin.session.skipped_rooms, {key})
        self.assertTrue(plugin.session.peer_vip_enabled)
        self.assertEqual(plugin.session.min_peer_vip, 9)
