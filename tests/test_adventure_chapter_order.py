"""Shared chapter execution direction and live policy without creating widgets."""
import tempfile
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from macroflow.execution.adventure_plugin import (
    AdventureRoomPlugin, current_adventure_config, load_selection,
    save_adventure_workflow_config, save_selection,
)
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog, room


class ChapterOrderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rooms.json'
        for target, value in [('selection_path', self.path), ('load_catalog', catalog())]:
            patcher = patch('macroflow.execution.adventure_plugin.' + target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_default_descending_replaces_arbitrary_saved_order(self):
        save_selection([1, 2], [1, 2])
        config = current_adventure_config()
        self.assertEqual(config['chapters'], [2, 1])
        self.assertEqual(config['chapter_sort'], 'desc')
        self.assertEqual(load_selection([1, 2])[0], [2, 1])
        self.assertNotIn('order', json.loads(self.path.read_text('utf-8')))

    def test_invalid_saved_object_uses_defaults_without_overwriting_it(self):
        self.path.write_text('[]', encoding='utf-8')
        self.assertEqual(load_selection([1, 2])[:2], ([2, 1], []))
        self.assertEqual(self.path.read_text('utf-8'), '[]')

    def test_workflow_roundtrip_ascending_and_invalid_direction_is_atomic(self):
        config = save_adventure_workflow_config({'chapters': [2, 1], 'chapter_sort': 'asc'})
        self.assertEqual(config['chapters'], [1, 2])
        self.assertEqual(config['chapter_sort'], 'asc')
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            save_selection([1, 2], [1], chapter_sort='random')
        self.assertEqual(self.path.read_bytes(), before)

    def test_running_room_keeps_target_while_next_selection_changes_order(self):
        save_selection([1, 2], [1, 2])
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        plugin.session.start([2, 1])
        target = room()
        plugin.session.target = target
        plugin.session.phase = 'occupied'
        save_selection([1, 2], [1, 2], chapter_sort='asc')
        plugin._refresh_config()
        self.assertEqual(plugin.session.chapters, [1, 2])
        self.assertIs(plugin.session.target, target)
        self.assertEqual(plugin.session.phase, 'occupied')

    def test_start_uses_explicit_direction_for_next_room(self):
        plugin = AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))
        with patch('macroflow.execution.adventure_plugin.threading.Thread'):
            plugin.start([2, 1], chapter_sort='asc')
        self.assertEqual(plugin.restart_requested.chapters, [1, 2])

    def test_workflow_passes_the_shared_direction_to_plugin_start(self):
        from macroflow.services.workflow import _run_adventure_rooms
        from tests.test_qt_workflow_steps import _FakeAdventurePlugin, _FakePlayback
        save_adventure_workflow_config({'chapters': [1, 2], 'chapter_sort': 'asc'})
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', _FakeAdventurePlugin):
            with self.assertRaisesRegex(RuntimeError, '未确认 4399 平台'):
                _run_adventure_rooms(_FakePlayback(), {}, lambda _message, **_options: None)
        actual = _FakeAdventurePlugin.instances[-1].start_kwargs
        self.assertEqual(actual.get('chapter_sort'), 'asc')
        self.assertEqual(actual['chapters'], [1, 2])

if __name__ == '__main__':
    unittest.main()
