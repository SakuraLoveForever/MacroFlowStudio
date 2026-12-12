"""Shared action definitions remain pure and runtime validation keeps real rules."""
from copy import deepcopy
import unittest

from macroflow.core import action_catalog as catalog, action_parameters as parameters
from macroflow.services import actions


class ActionCatalogTests(unittest.TestCase):
    def test_coordinate_normalization_leaves_non_navigation_rows_unchanged(self):
        for kind in (None, '', [], {}, 'delay'):
            with self.subTest(kind=kind):
                row = {'type': kind, 'target': [1.2345, 2, 3]}
                before = deepcopy(row)
                self.assertIs(actions.normalize_action_coordinates(row), row)
                self.assertEqual(row, before)

    def test_services_use_the_same_catalogue_objects(self):
        for name in ('ActionSpec', 'ACTION_SPECS', 'ACTION_GROUPS', 'action_spec',
                     'action_defaults', 'action_kind_label', 'sequence_token',
                     'iter_action_specs', 'safe_clone_action'):
            with self.subTest(name=name):
                self.assertIs(getattr(actions, name), getattr(catalog, name))

    def test_groups_cover_the_catalogue_once_and_factories_are_independent(self):
        grouped = [key for keys in catalog.ACTION_GROUPS.values() for key in keys]
        self.assertCountEqual(grouped, catalog.ACTION_SPECS)
        self.assertEqual(len(grouped), len(set(grouped)))
        for key, spec in catalog.ACTION_SPECS.items():
            with self.subTest(key=key):
                first, second = spec.factory(), spec.factory()
                expected = deepcopy(second)
                self.assertEqual(first['type'], key)
                self.assertEqual(spec.key, key)
                self.assertIsNot(first, second)
                first['changed'] = True
                for value in first.values():
                    if isinstance(value, list):
                        value.append('changed')
                    elif isinstance(value, dict):
                        value['changed'] = True
                self.assertEqual(second, expected)
                self.assertEqual(spec.factory(), expected)
                self.assertIs(catalog.action_spec(key), spec)

    def test_defaults_assign_unique_ids_without_mutating_factories(self):
        for key in catalog.ACTION_SPECS:
            with self.subTest(key=key):
                one, two = catalog.action_defaults(key), catalog.action_defaults(key)
                self.assertNotEqual(one['action_id'], two['action_id'])
                self.assertNotIn('action_id', catalog.ACTION_SPECS[key].factory())
                self.assertEqual(one['type'], 'delay' if key in
                                 ('ssjj_route', 'ssjj_recording') else key)

    def test_aim_factory_uses_shared_configuration(self):
        self.assertEqual(catalog.action_spec('ssjj_aim').factory(), {
            'type': 'ssjj_aim', 'delay_ms': 0,
            'fire_mode': parameters.DEFAULT_FIRE_MODE,
            'target_point': parameters.DEFAULT_TARGET,
            'seconds': parameters.DEFAULT_SECONDS,
            'use_weapon_skill': parameters.DEFAULT_SKILL,
            'hold_until_settle': parameters.DEFAULT_HOLD_UNTIL_SETTLE,
            'hold_ms': parameters.DEFAULT_HOLD_MS,
            'interval_ms': parameters.DEFAULT_INTERVAL_MS,
        })

    def test_unknown_kind_and_sequence_errors_stay_explicit(self):
        with self.assertRaisesRegex(KeyError, '未知动作类型：missing'):
            catalog.action_spec('missing')
        self.assertEqual(catalog.action_kind_label('recorded_input'), '录制动作')
        self.assertEqual(catalog.sequence_token('滚轮上', 2), '[滚轮上:2]')
        self.assertEqual(catalog.sequence_token(delay_ms=20), '[延时:20]')
        with self.assertRaisesRegex(ValueError, '滚轮次数必须是正整数'):
            catalog.sequence_token('滚轮下', 0)

    def test_node_navigation_validates_actual_target_against_normalized_nodes(self):
        action = catalog.action_spec('ssjj_mojin_navigate').factory() | {
            'map_id': parameters.ZOMBIE_MAP_ID,
            'target': [10, 20, 30], 'node_target': 1, 'route_slot': 2,
            'network_nodes': [[0, 0, 0], [10, 20, 30]],
            'network_edges': [[0, 1]],
        }
        original = deepcopy(action)
        self.assertEqual(actions.validate_action(action), [])
        self.assertEqual(action, original)
        for changes in ({'target': [10, 20, 31]}, {'node_target': 2}):
            with self.subTest(changes=changes):
                self.assertIn('终点坐标不属于所选路网节点。',
                              actions.validate_action(action | changes))
        self.assertIn('寻路网连线引用了无效节点。', actions.validate_action(
            action | {'network_edges': [[0, 9]]}))


if __name__ == '__main__':
    unittest.main()
