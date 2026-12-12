"""Central autoroute defaults and generated native scripts remain independent of authored files."""
import ast
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.execution.ssjj_room_catalog import room_entry
from macroflow.services import autoroute_defaults as defaults
from macroflow.services.script_properties import read_script_properties


TEMP = Path(__file__).resolve().parents[1] / '.tmp/autoroute-defaults-20261126'


class AutorouteDefaultsTests(TestCase):
    def navigation(self, mode='1'):
        action = defaults.new_navigation_action({})
        action.update(map_id=room_entry('adventure', mode).map_id, algorithm='astar', engage_distance=4500,
                      target=[], node_target=None, network_nodes=[[1, 2, 3], [4, 5, 6]],
                      network_edges=[{'a': 0, 'b': 1, 'dir': 1, 'act': 0, 'cost': -1}])
        return action

    def test_get_defaults_returns_complete_independent_values_without_recursive_action_defaults(self):
        with patch('macroflow.services.actions.action_defaults', side_effect=AssertionError('recursive factory')):
            first = defaults.get_defaults({})
            second = defaults.get_defaults({})
        self.assertEqual(first['script'], {
            'ROOM_PASSWORD': '132', 'ROOM_CAMP': 1, 'ROOM_DIFFICULTY': '普通', 'BACKPACK': 3,
            'BOOST_KEYS': '3e', 'BOOST_KEY_INTERVAL_MS': 200, 'BOOST_LOOP_INTERVAL_SECONDS': 20,
            'BOOST_COOLDOWN_DRIVEN': True,
            'RED_DOOR_NO_MOB_DELAY_SECONDS': 3,
            'USE_CUSTOM_NAVIGATION': True,
        })
        self.assertTrue({'map_id', 'node_target', 'network_nodes', 'network_edges', 'red_doors',
                         'red_door_no_mob_delay_seconds', 'route_slot',
                         'algorithm', 'engage_distance', 'corridor_tolerance',
                         'target_point', 'attack_on_route', 'attack_at_goal', 'use_weapon_skill'}
                        <= first['navigation'].keys())
        first['navigation']['network_nodes'].append([1, 2, 3])
        self.assertEqual(second['navigation']['network_nodes'], [])

    def test_save_updates_only_central_settings_key_and_keeps_both_groups(self):
        TEMP.mkdir(parents=True, exist_ok=True)
        settings = {'sound_enabled': False, 'unrelated': {'preserved': 7}}
        with TemporaryDirectory(dir=TEMP) as folder, patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
            defaults.save_defaults(settings, 'script', {'ROOM_CAMP': 2, 'BOOST_KEY_INTERVAL_MS': 250})
            defaults.save_defaults(settings, 'navigation', {'algorithm': 'astar', 'engage_distance': 5000})
            saved = json.loads(storage.SETTINGS_PATH.read_text(encoding='utf-8'))
        self.assertEqual(saved, settings)
        self.assertEqual(settings['unrelated'], {'preserved': 7})
        self.assertFalse(settings['sound_enabled'])
        self.assertEqual(defaults.get_defaults(settings)['script']['ROOM_CAMP'], 2)
        self.assertEqual(defaults.get_defaults(settings)['navigation']['engage_distance'], 5000)

    def test_new_navigation_action_uses_fresh_identity_and_deep_copies_saved_nodes(self):
        settings = {'autoroute_defaults': {'navigation': self.navigation()}}
        first = defaults.new_navigation_action(settings)
        second = defaults.new_navigation_action(settings)
        self.assertNotEqual(first['action_id'], second['action_id'])
        self.assertNotEqual(first['action_id'], settings['autoroute_defaults']['navigation']['action_id'])
        first['network_nodes'][0][0] = 99
        self.assertEqual(second['network_nodes'][0][0], 1)
        self.assertEqual(settings['autoroute_defaults']['navigation']['network_nodes'][0][0], 1)

    def test_rendered_source_has_literal_properties_real_map_and_shared_native_calls(self):
        values = defaults.get_defaults({})['script']
        values.update(ROOM_DIFFICULTY='专家5', ROOM_CAMP=2)
        navigation = self.navigation()
        original = deepcopy(navigation)
        source = defaults.render_autoroute_source('1', values, navigation)
        properties = {item.name: item for item in read_script_properties(source)}
        self.assertEqual(properties['ROOM_DIFFICULTY'].value, '专家5')
        self.assertEqual(properties['ROOM_CAMP'].choices, {'风暴': 1, '雷霆': 2})
        self.assertEqual(properties['NAVIGATION'].value['network_nodes'], navigation['network_nodes'])
        self.assertFalse(any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.parse(source).body))
        self.assertNotIn('.lua', source)
        namespace = {'__file__': 'generated.py'}
        exec(compile(source, 'generated.py', 'exec'), namespace)
        from macroflow.execution.zeustool_native_runner import load_native_program

        TEMP.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=TEMP) as folder:
            path = Path(folder) / 'generated.py'
            path.write_text(source, encoding='utf-8')
            metadata, program = load_native_program(path)
            self.assertTrue(callable(program))
            self.assertEqual(metadata, namespace['AUTOROUTE'])
        self.assertEqual(namespace['AUTOROUTE']['map_ids'], [room_entry('adventure', '1').map_id])
        context, runtime = Mock(), Mock()
        namespace['main'](context)
        room = context.run_native_autoroute.call_args.kwargs['room']
        self.assertEqual((room['difficulty'], room['multiple_id'], room['camp']), (1016, 101601, 2))
        with patch('macroflow.execution.autoroute_actions.run_autoroute', return_value='arrived') as run:
            self.assertEqual(namespace['program'](runtime), 'arrived')
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs['navigation']['network_nodes'], navigation['network_nodes'])
            self.assertTrue(run.call_args.kwargs['boost_cooldown_driven'])
        self.assertEqual(navigation, original)

    def test_other_map_and_disabled_custom_navigation_clear_coordinates_but_keep_parameters(self):
        values = defaults.get_defaults({})['script']
        navigation = self.navigation()
        for mode, custom in [('2', True), ('1', False)]:
            with self.subTest(mode=mode, custom=custom):
                values['USE_CUSTOM_NAVIGATION'] = custom
                source = defaults.render_autoroute_source(mode, values, navigation)
                namespace = {'__file__': 'generated.py'}
                exec(compile(source, 'generated.py', 'exec'), namespace)
                action = namespace['NAVIGATION']
                self.assertEqual(action['map_id'], room_entry('adventure', mode).map_id)
                self.assertEqual((action['target'], action['network_nodes'], action['network_edges']), ([], [], []))
                self.assertIsNone(action['node_target'])
                self.assertEqual((action['algorithm'], action['engage_distance']), ('astar', 4500))
                self.assertEqual(action['route_slot'], 1)
                self.assertNotIn('ROUTE', namespace)

    def test_templates_allow_empty_coordinates_but_reject_invalid_types_and_selected_difficulty(self):
        settings = {}
        with patch.object(storage, 'update_app_settings', side_effect=lambda target, update: target.update(update)):
            defaults.save_defaults(settings, 'navigation', {'map_id': None, 'target': [], 'network_nodes': []})
            for group, invalid in [('script', {'BOOST_KEY_INTERVAL_MS': 0.5}),
                                   ('script', {'ROOM_CAMP': 0}), ('navigation', {'algorithm': 'unknown'}),
                                   ('navigation', {'type': 'delay'})]:
                with self.subTest(group=group, invalid=invalid), self.assertRaises(ValueError):
                    defaults.save_defaults(settings, group, invalid)
        script = defaults.get_defaults({})['script']
        script['ROOM_DIFFICULTY'] = '专家999'
        with self.assertRaises(ValueError):
            defaults.render_autoroute_source('1', script, self.navigation())

    def test_empty_templates_allow_all_slots_without_hiding_parameter_or_nonempty_geometry_errors(self):
        from macroflow.services.actions import validate_action

        for slot in (1, 2):
            with self.subTest(slot=slot), patch.object(storage, 'update_app_settings') as writer:
                defaults.save_defaults({}, 'navigation', {'route_slot': slot, 'algorithm': 'astar',
                                                          'engage_distance': 400})
                writer.assert_called_once()
                saved = writer.call_args.args[1]['autoroute_defaults']['navigation']
                self.assertEqual(saved['route_slot'], slot)
                self.assertEqual((saved['map_id'], saved['target'], saved['network_nodes'],
                                  saved['network_edges'], saved['node_target']), (None, [], [], [], None))
                if slot != 1:
                    selected = {**saved, 'map_id': room_entry('adventure', '1').map_id}
                    self.assertTrue(validate_action(selected))
                    with self.assertRaises(ValueError):
                        defaults.render_autoroute_source('1', defaults.get_defaults({})['script'], selected)
        for invalid in ({'route_slot': 3}, {'route_slot': 99}, {'route_slot': True}, {'algorithm': 'unknown'},
                        {'engage_distance': 0}, {'engage_distance': float('inf')}, {'map_id': -1},
                        {'network_nodes': [[1, 2]]}, {'network_edges': [{'a': 0, 'b': 1}]},
                        {'target': [1]}, {'node_target': 2}):
            with self.subTest(invalid=invalid), patch.object(storage, 'update_app_settings') as writer:
                with self.assertRaises(ValueError):
                    defaults.save_defaults({}, 'navigation', {'route_slot': 2, **invalid})
                writer.assert_not_called()
