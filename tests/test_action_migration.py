import json
import tempfile
import unittest
from pathlib import Path

from macroflow.core import storage
from macroflow.core.action_migration import (
    migrate_runtime_action, migrate_structure,
)
from macroflow.services import actions


class LegacyActionMigrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def load(self, actions_list):
        path = self.root / 'script.json'
        path.write_text(json.dumps({'name': '旧脚本', 'actions': actions_list}, ensure_ascii=False),
                        encoding='utf-8')
        return storage.load_script(path)

    def test_saved_rows_become_the_merged_actions_and_stop_is_dropped(self):
        script = self.load([
            {'type': 'ssjj_mojin_aim_start', 'id': 'a', 'delay_ms': 5},
            {'type': 'ssjj_mojin_aim_stop', 'id': 'b', 'delay_ms': 0},
            {'type': 'ssjj_challenge_aim', 'id': 'c', 'delay_ms': 0,
             'seconds': 13, 'target_point': 'center', 'use_weapon_skill': False},
            {'type': 'close_process', 'id': 'd', 'delay_ms': 0, 'process_name': 'recog.exe'},
        ])
        self.assertEqual([action['type'] for action in script.actions],
                         ['ssjj_aim', 'ssjj_aim', 'close_app'])
        first, second, close = script.actions
        self.assertEqual((first['id'], first['delay_ms'], first['fire_mode'], first['target_point']),
                         ('a', 5, 'hold', 'feet'))
        self.assertEqual((second['id'], second['seconds'], second['target_point'],
                          second['use_weapon_skill']), ('c', 13, 'center', False))
        self.assertEqual((close['id'], close['name']), ('d', 'recog.exe'))

    def test_nested_action_lists_are_migrated(self):
        data = {'steps': [{'actions': [
            {'type': 'ssjj_mojin_aim_start'},
            {'type': 'ssjj_mojin_aim_stop'},
            {'type': 'close_process', 'process_name': 'x.exe'},
        ]}]}
        migrated = migrate_structure(data)
        kinds = [row['type'] for row in migrated['steps'][0]['actions']]
        self.assertEqual(kinds, ['ssjj_aim', 'close_app'])

    def test_runtime_migration_keeps_the_internal_challenge_aim_entry(self):
        legacy = {'type': 'ssjj_challenge_aim', 'seconds': 9, 'target_point': 'head',
                  'use_weapon_skill': True}
        self.assertEqual(migrate_runtime_action(legacy), legacy)
        self.assertIsNone(migrate_runtime_action({'type': 'ssjj_mojin_aim_stop'}))
        self.assertEqual(migrate_runtime_action({'type': 'close_process', 'process_name': 'a.exe'})['type'],
                         'close_app')

    def test_visible_groups_only_offer_the_merged_aim_action(self):
        visible = [kind for group, kinds in actions.ACTION_GROUPS.items()
                   if group != actions.HIDDEN_GROUP for kind in kinds]
        self.assertIn('ssjj_aim', visible)
        for retired in ('ssjj_mojin_aim_start', 'ssjj_mojin_aim_stop',
                        'ssjj_challenge_aim', 'close_process'):
            self.assertNotIn(retired, visible)
        self.assertIn(actions.HIDDEN_GROUP, actions.ACTION_GROUPS)
        aim = actions.action_defaults('ssjj_aim')
        self.assertEqual((aim['target_point'], aim['seconds'], aim['use_weapon_skill']),
                         ('feet', 0, False))
        self.assertEqual(actions.validate_action(aim), [])


if __name__ == '__main__':
    unittest.main()
