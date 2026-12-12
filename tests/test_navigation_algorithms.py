import base64
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from macroflow import script_code
from macroflow.core.text_script import _navigate
from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution.python_script import ScriptContext
from macroflow.services.actions import action_defaults, validate_action


class NavigationAlgorithmTests(unittest.TestCase):
    def test_defaults_validation_and_script_builders(self):
        action = action_defaults('ssjj_mojin_navigate')
        self.assertEqual(action['algorithm'], 'dijkstra')
        action.update(map_id=47, target=[1, 2, 3])
        self.assertEqual(validate_action({key: value for key, value in action.items() if key != 'algorithm'}), [])
        for algorithm in ('dijkstra', 'astar'):
            self.assertEqual(validate_action(dict(action, algorithm=algorithm)), [])
            self.assertEqual(script_code.navigate(1, 2, 3, algorithm=algorithm)['algorithm'], algorithm)
            self.assertEqual(_navigate(1, 2, 3, 算法=algorithm)['algorithm'], algorithm)
        for algorithm in (None, True, '', 'A*', 'Dijkstra'):
            self.assertTrue(validate_action(dict(action, algorithm=algorithm)))
        connection = Mock()
        connection.recv.return_value = (True, None)
        ScriptContext(connection, None).navigate(1, 2, 3, algorithm='astar')
        self.assertEqual(connection.send.call_args.args[0][1]['action']['algorithm'], 'astar')

    def test_python_and_json_roundtrip_preserve_both_algorithms(self):
        with tempfile.TemporaryDirectory() as folder:
            for algorithm in ('dijkstra', 'astar'):
                action = script_code.navigate(1, 2, 3, algorithm=algorithm)
                script = MacroScript(name='route', actions=[action])
                for suffix in ('.py', '.json'):
                    path = Path(folder) / ('route' + suffix)
                    storage.save_script(script, path)
                    self.assertEqual(storage.load_script(path).actions[0]['algorithm'], algorithm)

    def test_custom_slots_are_map_scoped_and_saved_actions_keep_their_route(self):
        from macroflow.execution import ssjj_navigation_slots as presets

        first, goal = [1.11, 2, 3], [4, 5, 6]
        with tempfile.TemporaryDirectory() as folder, patch.object(presets, '_SLOT_DIR', Path(folder)):
            presets.save_route_slot(62, 2, [first, goal])
            self.assertEqual(presets.load_route_slot(62, 2), (tuple(first), tuple(goal)))
            self.assertEqual(presets.load_route_slot(47, 2), ())
            with self.assertRaises(ValueError):
                presets.load_route_slot(62, 3)
            presets.save_route_slot(62, 1, [first, goal])
            self.assertEqual(presets.load_route_slot(62, 1), (tuple(first), tuple(goal)))
            with self.assertRaises(ValueError):
                presets.save_route_slot(62, 2, [[1, 2, float('inf')]])
            self.assertEqual(presets.load_route_slot(62, 2), (tuple(first), tuple(goal)))

            action = script_code.navigate(*goal, map_id=62, route_slot=2, network_nodes=[first, goal])
            self.assertEqual(validate_action(action), [])
            self.assertEqual(validate_action(dict(action, route_slot=1)), [])
            for changes in ({'route_slot': 3}, {'algorithm': 'astar'}, {'waypoints': [first]},
                            {'network_nodes': [first, first]}, {'network_nodes': None},
                            {'route_slot': 2, 'network_nodes': []}):
                self.assertTrue(validate_action(action | changes), changes)
            presets.save_route_slot(62, 2, ())
            self.assertEqual(presets.load_route_slot(62, 2), ())
            for suffix in ('.py', '.json'):
                path = Path(folder) / ('route' + suffix)
                storage.save_script(MacroScript(name='route', actions=[action]), path)
                saved, = storage.load_script(path).actions
                self.assertEqual(saved['route_slot'], 2)
                self.assertEqual((saved['network_nodes'], saved['target']), ([first, goal], goal))

    def test_preview_uses_the_selected_algorithm_and_preserves_the_travel_order(self):
        from contextlib import nullcontext
        from macroflow.execution import ssjj_navigation_planner as planner

        start, first, goal = (0, 0, 20), (5, 0, 20), (200, 0, 20)
        nodes = {1: start, 2: first, 3: goal}
        edges = [{'a': a, 'b': b, 'dir': 1, 'act': 0, 'cost': 1} for a, b in ((1, 2), (2, 3))]
        checkpoint = Mock()
        query = Mock(side_effect=lambda options: {'target': list(options['exits'][0]),
                                                   'points': [options['start'], options['exits'][0]]})
        with (patch.object(planner, 'navigation_query', return_value=nullcontext(query)),
              patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)) as load):
            self.assertEqual(planner.preview_navigation_route(47, start, (first, goal), checkpoint,
                                                              algorithm='dijkstra'), [start, first, goal])
            query.assert_not_called()
            load.reset_mock()
            self.assertEqual(planner.preview_navigation_route(47, start, (goal,), checkpoint,
                                                              algorithm='astar'), [start, goal])
            load.assert_not_called()
            query.assert_called_once_with({'start': start, 'exits': (goal,), 'groundedStart': True})  # Mesh defaults to A*.

    def test_source_binding_and_resource_version_are_explicit(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        graph = {'version': 2, 'map': '', 'upAxis': 'z', 'zones': [],
                 'nodes': [{'id': 1, 'x': 0, 'y': 0, 'z': 20}], 'edges': []}
        raw = json.dumps(graph).encode()
        mask = b'MiniInject2026'
        encoded = base64.b64encode(bytes(value ^ mask[i % len(mask)] for i, value in enumerate(raw))).decode()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'graph.lua'
            source.write_text(f'mi_loadGraphStr("{encoded}")\nerror("must not execute")', encoding='utf-8')
            version = planner.geometry_path(47).name
            with patch.object(planner, '_resource_hashes', return_value=['mesh', 'geometry']):
                with self.assertRaisesRegex(ValueError, '版本'):
                    planner.prepare_navigation_graph(source, map_id=47, map_version='wrong', root=root)
                result = planner.prepare_navigation_graph(source, map_id=47, map_version=version, root=root)
                self.assertEqual(result['nodes'], 1)
                self.assertEqual(planner.load_navigation_graph(47, root=root)[0], {1: (0, 0, 20)})
                path = Path(result['path'])
                data = json.loads(path.read_text(encoding='utf-8'))
                data['map_id'] = 109000
                path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, '不匹配'):
                    planner.load_navigation_graph(47, root=root)
                data['map_id'] = 47
                data['resource_hashes'] = ['old-mesh', 'geometry']
                path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, '资源版本'):
                    planner.load_navigation_graph(47, root=root)

    def test_directed_weighted_graph_uses_raw_nodes_without_collision_queries(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        nodes = {1: (0, 0, 20), 2: (10, 10, 20), 3: (20, 0, 20)}
        edges = [{'a': a, 'b': b, 'dir': 1, 'act': 0, 'cost': cost}
                 for a, b, cost in ((1, 3, 50), (1, 2, 1), (2, 3, 1))]

        query = Mock(side_effect=AssertionError('source graph planning must not query geometry'))

        with patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)):
            points = planner.plan_graph_path(47, nodes[1], nodes[3], query)
            self.assertEqual(points, [nodes[1], nodes[2], nodes[3]])
            with self.assertRaisesRegex(RuntimeError, '没有.*步行路线'):
                planner.plan_graph_path(47, nodes[3], nodes[1], query)


    def test_source_graph_with_only_stationary_walk_edges_uses_mesh_dijkstra(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        start, goal = (0, 0, 20), (100, 0, 20)
        nodes = {1: start, 2: start, 3: goal}
        edges = [{'a': 1, 'b': 2, 'dir': 1, 'act': 0, 'cost': 1},
                 {'a': 2, 'b': 3, 'dir': 1, 'act': 6, 'cost': 1}]
        query = Mock(return_value={'target': list(goal), 'points': [start, goal]})

        with patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)):
            self.assertEqual(planner.plan_graph_path(47, start, goal, query), [start, goal])

        query.assert_called_once_with({'start': start, 'exits': (goal,),
                                      'groundedStart': True, 'algorithm': 'dijkstra'})

    def test_stalled_leg_uses_shared_dijkstra_planner_with_the_blocked_direction(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        start, blocked_point, goal = (0, 0, 20), (50, 0, 20), (100, 0, 20)
        blocked = ((start, blocked_point),)
        query = Mock(return_value={'target': list(goal), 'points': [start, goal]})

        with patch.object(planner, 'load_navigation_graph') as graph:
            points = planner.plan_graph_path(47, start, goal, query, blocked_walks=blocked)

        self.assertEqual(points, [start, goal])
        graph.assert_not_called()
        query.assert_called_once_with({'start': start, 'exits': (goal,), 'groundedStart': True,
                                      'algorithm': 'dijkstra', 'blockedWalk': blocked})

    def test_source_empty_map_is_identified_for_native_dijkstra(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(planner.load_navigation_graph(47, root=Path(folder)))

    def test_graph_snaps_both_endpoints_by_xyz_without_distance_limit(self):
        from macroflow.execution import ssjj_navigation_planner as planner

        nodes = {1: (0, 0, 20), 2: (10, 0, 800), 3: (200, 0, 20), 4: (190, 0, 800)}
        edges = [{'a': 1, 'b': 3, 'dir': 1, 'act': 0, 'cost': 1}]
        start, target = (10, -1200, 20), (190, 100, 20)
        query = Mock(side_effect=AssertionError('source graph planning must not query geometry'))
        with patch.object(planner, 'load_navigation_graph', return_value=(nodes, edges)):
            self.assertEqual(planner.plan_graph_path(47, start, target, query), [start, nodes[1], nodes[3]])

    def test_map_47_selects_graph_or_original_navmesh(self):
        from tools import ssjj_challenge_battle as battle

        start, middle, goal = (0, 0, 20), (50, 20, 20), (100, 0, 20)
        with (patch.object(battle, 'navigation_query') as scope,
              patch.object(battle, 'plan_graph_path', return_value=[start, middle, goal]) as graph,
              patch.object(battle, '_plan', return_value=[start, goal]) as astar):
            self.assertEqual(battle._plan_leg(start, goal, lambda: None), [start, middle, goal])
            graph.assert_called_once()
            astar.assert_not_called()
            self.assertEqual(battle._plan_leg(start, goal, lambda: None, algorithm='astar'), [start, goal])
            astar.assert_called_once()
            self.assertEqual(scope.call_count, 1)

    def test_generic_coordinate_route_uses_the_snapped_graph_endpoint_and_arrival_frame(self):
        from types import SimpleNamespace
        from macroflow.execution import ssjj_navigation, ssjj_navigation_planner as planner
        from tools import ssjj_challenge_battle as battle

        start, node, target = (0, 0, 20), (45, 0, 150), (400, 0, 150)
        graph = ({1: start, 2: node}, [{'a': 1, 'b': 2, 'dir': 1, 'act': 0, 'cost': 1}])
        sample = lambda point, tick, grounded: SimpleNamespace(position=point, client_time=tick, on_ground=grounded)
        def query_shortcut(options):
            self.assertEqual(options, {'shortcut': (start, start), 'blockedWalk': ()})
            return {'clear': True}

        for distance in (34, 35, 49):
            with self.subTest(distance=distance):
                actor = battle.ChallengeBattle(map_id=100001)
                session = actor._session = Mock(nearby_frame=Mock(return_value=None))
                session.player.side_effect = [sample(start, 1, True), sample(start, 2, True)]
                arrival = sample((node[0] + distance, 0, 20), 3, False)
                navmesh = Mock(side_effect=query_shortcut)
                with (patch.object(planner, 'load_navigation_graph', return_value=graph),
                      patch.object(battle, 'navigation_query') as query,
                      patch.object(battle, '_ChallengeRouteContext'),
                      patch.object(ssjj_navigation, 'follow_route', return_value=arrival) as follow):
                    query.return_value.__enter__.return_value = navmesh
                    if distance < 35:
                        result = actor.navigate(*target)
                        self.assertEqual(result, {'target': target, 'points': [start, node],
                                                  'arrived': True, 'position': arrival.position})
                    else:
                        with self.assertRaisesRegex(battle.ChallengeStopped, '未确认角色通过指定路点'):
                            actor.navigate(*target)

                self.assertTrue(follow.call_args.kwargs['planar_arrival'])
                self.assertEqual(follow.call_args.kwargs['planar_arrival_algorithm'], 'dijkstra')
                self.assertIsNotNone(follow.call_args.kwargs['check_rejoin'])
                navmesh.assert_called_once()

    def test_generic_combat_uses_single_graph_node_as_station(self):
        from types import SimpleNamespace
        from macroflow.execution import ssjj_navigation_planner as planner
        from tools import ssjj_challenge_battle as battle

        node, target = (0, 0, 20), (200, 0, 20)
        actor = battle.ChallengeBattle(map_id=100001)
        session = actor._session = Mock(nearby_frame=Mock(return_value=None))
        session.player.return_value = SimpleNamespace(position=node, client_time=1, on_ground=True)
        with (patch.object(actor, '_plan_bound_leg', return_value=planner.GraphPath([node])),
              patch.object(battle, '_aim', side_effect=battle.ChallengeBattleSettled) as aim,
              self.assertRaises(battle.ChallengeBattleSettled)):
            actor.navigate_and_fight([target], allow_map_target=False)

        aim.assert_called_once_with(session, target_point='feet', use_weapon_skill=False, aim_distance=8000,
                                    station=node, map_route=None, station_algorithm='dijkstra')


if __name__ == '__main__':
    unittest.main()
