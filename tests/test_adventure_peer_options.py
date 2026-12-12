import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import (
    AdventureRoomPlugin, current_adventure_config, save_adventure_workflow_config, save_selection,
)
from macroflow.execution.adventure_rooms import RoomPolicy, RoomSession
from tests.test_adventure_rooms import catalog, room


class AdventurePeerOptionsTests(unittest.TestCase):
    def test_new_settings_enable_both_filters_at_level_sixty_and_vip_seven(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'selection.json'
            with patch('macroflow.execution.adventure_plugin.selection_path', return_value=path):
                config = current_adventure_config()
        self.assertTrue(config['peer_level_enabled'])
        self.assertTrue(config['peer_vip_enabled'])
        self.assertEqual(config['min_peer_level'], 60)
        self.assertEqual(config['min_peer_vip'], 7)

    def test_unchecked_filters_and_their_thresholds_survive_save_and_workflow_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'selection.json'
            with patch('macroflow.execution.adventure_plugin.selection_path', return_value=path):
                save_selection([1], [1], peer_level_enabled=False, min_peer_level=75,
                               peer_vip_enabled=False, min_peer_vip=12)
                config = save_adventure_workflow_config({'stay_minutes': 5})
        self.assertFalse(config['peer_level_enabled'])
        self.assertFalse(config['peer_vip_enabled'])
        self.assertEqual(config['min_peer_level'], 75)
        self.assertEqual(config['min_peer_vip'], 12)

    def test_level_and_vip_filters_can_be_disabled_independently(self):
        for level_enabled, vip_enabled, should_exit in (
                (False, False, False), (True, False, True), (False, True, True)):
            with self.subTest(level=level_enabled, vip=vip_enabled):
                session = RoomSession(RoomPolicy(catalog()))
                session.start([1], peer_level_enabled=level_enabled, peer_vip_enabled=vip_enabled)
                session.target = room()
                session.phase, session.entered_at = 'occupied', 0
                session.update_peer_levels([40], 10, vips=[2])
                self.assertEqual(session.next_request(10) is not None, should_exit)

    def test_level_switch_survives_plugin_start_and_internal_game_recovery(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('macroflow.execution.adventure_plugin.threading.Thread'):
            plugin.start([1], peer_level_enabled=False, min_peer_level=75)
        self.assertFalse(plugin.restart_requested.peer_level_enabled)
        plugin.session = plugin.restart_requested
        plugin.restart_requested = None
        plugin.login_cache = Mock()
        plugin.recovery.restart = Mock()
        plugin._restart_game('test')
        self.assertFalse(plugin.session.peer_level_enabled)
        self.assertEqual(plugin.session.min_peer_level, 75)
