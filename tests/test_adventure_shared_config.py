"""Shared adventure settings contracts, without creating application windows."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution.adventure_plugin import AdventureRoomPlugin, save_selection
from macroflow.ui.qt.workflow_editor import AdventureRoomFields
from tests.test_qt_workflow_steps import _FakeAdventurePlugin, _FakePlayback


class SharedAdventureConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'adventure.json'
        patcher = patch('macroflow.execution.adventure_plugin.selection_path', return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        save_selection([9, 1, 2], [9, 2], stay_minutes=8, min_peer_level=75,
                       stall_seconds=40, server_id=12, private_desktop=True)

    def test_chapter_list_stays_ascending_with_descending_execution_priority(self):
        from tests.test_adventure_tree_selection import Item, Tree
        tree = Tree()
        fields = SimpleNamespace(chapter_list=tree,
                                 chapter_sort_combo=SimpleNamespace(currentData=lambda: 'desc'))
        with patch('macroflow.ui.qt.workflow_editor.QTreeWidgetItem', Item):
            AdventureRoomFields._fill_chapters(fields, [9, 10, 11])
        items = tree.children
        from PySide6.QtCore import Qt
        keys = [int(item.data(0, Qt.UserRole)) for item in items]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual([key for key, item in zip(keys, items) if item.checkState(0) == Qt.Checked],
                         [9, 10, 11])

    def test_old_workflow_snapshot_aligns_on_load(self):
        workflow = Workflow.from_dict({'steps': [{'kind': 'plugin', 'plugin': 'adventure_rooms',
                                                'config': {'chapters': [1], 'stall_seconds': 20}}]})
        self.assertNotIn('config', workflow.steps[0])

    def test_runtime_resolves_latest_settings_again_after_workflow_load(self):
        from macroflow.services.workflow import _run_adventure_rooms
        loaded = Workflow.from_dict({'steps': [{'kind': 'plugin', 'plugin': 'adventure_rooms',
                                               'config': {'chapters': [1], 'stall_seconds': 20}}]})
        self.assertNotIn('config', loaded.steps[0])
        stale = {'chapters': [1], 'stall_seconds': 20}
        save_selection([9, 1, 2], [9, 2], stall_seconds=60, server_id=12, private_desktop=True)
        _FakeAdventurePlugin.instances.clear()
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', _FakeAdventurePlugin):
            with self.assertRaisesRegex(RuntimeError, '未确认 4399 平台'):
                _run_adventure_rooms(_FakePlayback(), stale, lambda *args, **kwargs: None)
        config = _FakeAdventurePlugin.instances[-1].start_kwargs
        self.assertEqual(config['chapters'], [9, 2])
        self.assertEqual(config['stall_seconds'], 60)
        self.assertEqual(stale['stall_seconds'], 20)
        self.assertEqual(config['server_id'], 12)
        self.assertTrue(config['private_desktop'])

    def test_workflow_editor_save_updates_shared_fields_and_preserves_advanced_settings(self):
        from macroflow.execution.adventure_plugin import (
            current_adventure_config, save_adventure_workflow_config,
        )
        saved = save_adventure_workflow_config({'chapters': [1], 'stay_minutes': 9,
                                               'min_peer_level': 80})
        self.assertEqual(saved, current_adventure_config())
        self.assertEqual(saved['chapters'], [1])
        self.assertEqual(saved['stall_seconds'], 40)
        self.assertEqual(saved['server_id'], 12)

    def test_workflow_recovery_uses_configured_timeout_for_both_stall_paths(self):
        for kind in ('channel', 'client'):
            with self.subTest(kind=kind):
                plugin = AdventureRoomPlugin(SimpleNamespace())
                plugin.room_only, plugin.stall_seconds = True, 40
                plugin._restart_game = Mock()
                if kind == 'channel':
                    plugin.channel_waiting_since = 100
                    recover = plugin._recover_missing_adventure_channel
                else:
                    plugin.recovery.page_since = 100
                    recover = plugin._recover_stalled_workflow_client
                recover(139)
                plugin._restart_game.assert_not_called()
                recover(140)
                plugin._restart_game.assert_called_once()
