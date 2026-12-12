"""Exercise adventure settings methods with plain objects, without Qt widgets."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import current_adventure_config, save_selection
from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow
from macroflow.ui.qt.adventure_settings import AdventureRoomRules


class AdventureVipUiContractTests(unittest.TestCase):
    def fields(self):
        return SimpleNamespace(stay_minutes_spin=SimpleNamespace(value=lambda: 7),
                               peer_level_spin=SimpleNamespace(value=lambda: 60),
                               peer_level_enabled=SimpleNamespace(isChecked=lambda: True),
                               peer_vip_enabled=SimpleNamespace(isChecked=lambda: True),
                               peer_vip_spin=SimpleNamespace(value=lambda: 12))

    def test_shared_fields_include_the_opt_in_and_vip_threshold(self):
        config = AdventureRoomRules.config(self.fields())
        self.assertIs(config['peer_vip_enabled'], True)
        self.assertIs(config['peer_level_enabled'], True)
        self.assertEqual(config['min_peer_vip'], 12)

    def test_standalone_persistence_keeps_shared_vip_fields(self):
        config = {'chapters': [1], 'chapter_sort': 'asc', 'difficulty_ids': [1016]}
        fields = SimpleNamespace(config=lambda: dict(config))
        room_config = {'stay_minutes': 7, 'min_peer_level': 60, 'peer_level_enabled': True,
                       'peer_vip_enabled': False, 'min_peer_vip': 7}
        rules = SimpleNamespace(config=lambda: dict(room_config))
        window = SimpleNamespace(fields=fields, room_rules=rules, auto_restart=Mock(), stall_seconds=Mock(),
                                 desktop_fields=SimpleNamespace(config=lambda: {}))
        window._form_config = MethodType(AdventureRoomWindow._form_config, window)
        window._saved_form = window._form_config()
        room_config.update(peer_level_enabled=False, peer_vip_enabled=True, min_peer_vip=12)
        with TemporaryDirectory() as folder, patch('macroflow.execution.adventure_plugin.selection_path',
                                                  return_value=Path(folder) / 'adventure.json'):
            save_selection([1], [1], chapter_sort='asc', difficulty_ids=[1016], peer_vip_enabled=False)
            AdventureRoomWindow._persist(window)
            saved = current_adventure_config(strict=True)
        self.assertTrue(saved['peer_vip_enabled'])
        self.assertFalse(saved['peer_level_enabled'])
        self.assertEqual(saved['min_peer_vip'], 12)
        self.assertEqual(saved['chapter_sort'], 'asc')
