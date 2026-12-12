"""Industrial1 route combat is driven only by the existing engage radius."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution import ssjj_navigation_planner as planner
from macroflow.execution import ssjj_node_route as node_module
from macroflow.services.actions import validate_action
from macroflow.services.script_properties import read_script_properties
from tools import ssjj_challenge_battle as battle
from tools import ssjj_mojin_actions as actions

A, B, C = (100., 0., 10.), (200., 0., 10.), (300., 0., 10.)


class Industrial1EngageRadiusTests(TestCase):
    def test_new_autoroute_has_no_station_option_and_keeps_selected_expert5(self):
        from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source

        defaults = get_defaults({})
        defaults['script'].update(USE_CUSTOM_NAVIGATION=False, ROOM_DIFFICULTY='专家5')
        source = render_autoroute_source('1', defaults['script'], defaults['navigation'])
        self.assertNotIn('combat_stations', source)
        props = {p.name: p for p in read_script_properties(source)}
        self.assertEqual(props['ROOM_DIFFICULTY'].value, '专家5')
        self.assertGreater(props['NAVIGATION'].value['engage_distance'], 0)
        self.assertFalse(hasattr(props['NAVIGATION'], 'combat_stations'))

    def test_legacy_marks_do_not_split_walk_or_disable_engage_circle(self):
        driver = runner.NativeBattleDriver(Mock(), {})
        pose = SimpleNamespace(position=A, on_ground=True, dead=False)
        driver.session = SimpleNamespace(map_id=100001, active=Mock(), player=lambda: pose)
        driver._check = Mock(return_value=False)
        driver.in_flight = False
        with (patch.object(battle, '_route_input', return_value=nullcontext(Mock())),
              patch.object(battle, 'follow_combat_route') as walk,
              patch.object(battle, '_aim') as aim):
            driver._walk_navigation_span([A, B, C], {'combat_stations': [B]}, 3000, 3000, 'body', 'astar')
        walk.assert_called_once()
        self.assertEqual(walk.call_args.args[1].points, [A, B, C])
        self.assertEqual(walk.call_args.kwargs['engage_distance'], 3000)
        self.assertEqual(walk.call_args.kwargs['aim_distance'], 3000)
        aim.assert_not_called()

    def test_navigation_ignores_legacy_marks_and_keeps_selected_radius(self):
        graph = ({10: A, 20: B, 30: C}, [
            {'a': 10, 'b': 20, 'act': 0, 'dir': 1, 'cost': 100},
            {'a': 20, 'b': 30, 'act': 0, 'dir': 1, 'cost': 100}])
        driver = runner.NativeBattleDriver(Mock(), {})
        pose = SimpleNamespace(position=A, on_ground=True, dead=False)
        driver.session = SimpleNamespace(map_id=100001, active=Mock(), player=lambda: pose)
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check = Mock(return_value=False)
        driver._combat = Mock()
        driver.battle = Mock()
        driver.battle._plan_bound_leg.side_effect = lambda start, goal, check, **kw: planner._HANDPICKED_ROUTE.get()(100001, start, goal, Mock())
        def walk(inputs, route, **options):
            self.assertEqual(options['engage_distance'], 2600)
            for index, point in enumerate(route.points):
                pose.position = point
                options['on_progress'](pose, index)
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'route_slot': 1,
                  'node_target': 30, 'target': list(C), 'combat_stations': [list(B)],
                  'engage_distance': 2600, 'attack_at_goal': False, 'algorithm': 'astar'}
        with (patch.object(node_module, 'load_navigation_graph', return_value=graph),
              patch.object(battle, '_route_input', return_value=nullcontext(Mock())),
              patch.object(battle, 'follow_combat_route', side_effect=walk) as follower,
              patch.object(battle, '_aim') as aim):
            result = driver.navigate(action)
        self.assertTrue(result['arrived'])
        follower.assert_called_once()
        aim.assert_not_called()

    def test_saving_navigation_discards_removed_station_field(self):
        from macroflow.ui.qt.action_editor import ActionDialog
        old = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': list(C),
               'combat_stations': [list(B)], 'engage_distance': 3000}
        edited = {key: value for key, value in old.items() if key != 'combat_stations'}
        fake = SimpleNamespace(action=old, kind='ssjj_mojin_navigate', findChildren=lambda kind: [],
            mojin_position=SimpleNamespace(value=lambda: edited, saved_route_drafts=lambda: None),
            _navigation_defaults_apply=None, widgets={}, failure_check=None, failure_editor=None, delay_spin=None)
        result = ActionDialog._collect(fake)
        self.assertNotIn('combat_stations', result)
        self.assertEqual(result['engage_distance'], 3000)
        self.assertEqual(old['combat_stations'], [list(B)])

    def test_generic_navigation_ignores_legacy_station_data(self):
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': list(C),
                  'combat_stations': [list(B)], 'engage_distance': 3000}
        with patch.object(actions, '_execute_mojin_action', return_value='normal-navigation') as execute:
            result = actions.execute_mojin_action(Mock(), action)
        self.assertEqual(result, 'normal-navigation')
        self.assertEqual(execute.call_args.args[1]['engage_distance'], 3000)

    def test_removed_station_field_is_not_validated_as_a_live_feature(self):
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [1, 2, 3],
                  'combat_stations': 'obsolete-data', 'engage_distance': 3000}
        errors = validate_action(action)
        self.assertFalse(any('驻点' in str(error) for error in errors), errors)
