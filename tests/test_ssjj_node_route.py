from pathlib import Path
from math import dist
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution import ssjj_node_route as routes
from macroflow.execution.ssjj_navigation_planner import load_navigation_graph, navigation_query, navigation_source_graph
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute, OffMeshStart
from macroflow.services.actions import validate_action


A, B, C, D = (0, 0, 10), (100, 0, 10), (100, 100, 10), (200, 0, 10)


class NodeRouteTests(TestCase):
    def test_only_edges_from_the_snapshot_can_reach_the_exact_goal(self):
        route = routes.NodeRoute.saved((A, B, C, D), ((0, 1), (1, 3), (0, 2), (2, 3)), 3)

        def direct(_query, _map, a, b):
            return () if (a, b) == (B, D) else (a, b)

        with (patch.object(routes, '_checked_leg', side_effect=lambda q, m, a, b: [a, b]),
              patch.object(routes, 'checked_walking_link', side_effect=direct) as link):
            self.assertEqual(route.plan(47, A, D, Mock()), [A, C, D])
            self.assertEqual([call.args[2:] for call in link.call_args_list], [(A, B), (B, D), (A, C), (C, D)])
            with self.assertRaises(NoCompleteRoute):
                route.plan(47, A, B, Mock())

    def test_entry_checks_walking_and_never_infers_a_reverse_edge(self):
        route = routes.NodeRoute.saved((A, B, C, D), ((0, 3), (2, 3)), 3)
        start = (-10, -10, 10)

        def join(_query, _map, a, b):
            if b == A:
                raise OffMeshStart('wall')
            return [a, b]

        with (patch.object(routes, '_checked_leg', side_effect=join) as leg,
              patch.object(routes, 'checked_walking_link', side_effect=lambda q, m, a, b: (a, b))):
            self.assertEqual(route.plan(47, start, D, Mock()), [start, C, D])
            self.assertEqual([call.args[-1] for call in leg.call_args_list], [A, C])
            with self.assertRaises(NoCompleteRoute):
                route.plan(47, B, D, Mock())  # A selected but disconnected node isn't bypassed.
        with self.assertRaises(NoCompleteRoute):
            routes.NodeRoute.saved((A, B), ((0, 1),), 0).plan(47, B, A, Mock())

    def test_source_id_is_authoritative_even_at_overlapping_coordinates(self):
        graph = {0: A, 1: B, 2: B}, [{'a': 0, 'b': 2, 'act': 0, 'dir': 1, 'cost': 15}]
        with patch.object(routes, '_checked_leg', return_value=[A]):
            self.assertEqual(routes.NodeRoute.source(graph, 2).plan(47, A, B, Mock()), [A, B])
            with self.assertRaises(NoCompleteRoute):
                routes.NodeRoute.source(graph, 1).plan(47, A, B, Mock())

    def test_astar_respects_imported_cost_even_when_a_cheaper_path_is_farther_away(self):
        graph = {0: A, 1: (10000, 0, 10), 2: D}, [
            {'a': a, 'b': b, 'act': 0, 'dir': 1, 'cost': cost}
            for a, b, cost in ((0, 2, 20), (0, 1, 1), (1, 2, 1))
        ]
        routes_by_algorithm = [routes.NodeRoute.source(graph, 2, algorithm=algo)
                               for algo in ('dijkstra', 'astar')]
        self.assertEqual(routes_by_algorithm[0].heuristic_scale, 0)
        self.assertGreater(routes_by_algorithm[1].heuristic_scale, 0)
        for route in routes_by_algorithm:
            self.assertEqual(route.plan(47, A, D, Mock()), [A, graph[0][1], D])

    def test_logged_stair_resume_rejoins_an_edge_instead_of_backtracking_to_its_node(self):
        from tools.ssjj_challenge_battle import _plan_leg

        nodes = ((6000.84, 4440.04, 967.74), (3723.89, 4496.26, 388.62), (4127.68, 5811.76, 388.62),
                 (4946.49, 5823., 388.62), (5911.11, 5823., 388.62), (6954.25, 5789.27, 388.62),
                 (8064.68, 5766.78, 388.62))
        edges = ((0, 1), (1, 0), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6))
        start, goal = (5063.875, 4494.2890625, 849.2890625), nodes[-1]
        for algorithm in ('dijkstra', 'astar'):
            graph = routes.NodeRoute.saved(nodes, edges, 6, algorithm=algorithm)
            with navigation_source_graph(False, handpicked=graph.plan):
                path = _plan_leg(start, goal, lambda: None, map_id=47, algorithm=algorithm)
            self.assertEqual((path[0], path[-1]), (start, goal))
            self.assertNotIn(nodes[0], path)
            self.assertIn(nodes[1], path)
            with navigation_query(47, lambda: None) as query:
                self.assertEqual(query({'walkingRejoin': (start, path[1])}), {'clear': True})
                self.assertEqual(query({'walkingRejoin': (start, (*path[1][:2], 439.42))}), {'clear': False})

    def test_manual_stair_deviation_rejoins_the_saved_corridor_from_the_logged_pose(self):
        nodes = ((6000.84, 4440.04, 967.74), (3723.89, 4496.26, 388.62),
                 (4127.68, 5811.76, 388.62), (4946.49, 5823., 388.62),
                 (5911.11, 5823., 388.62), (6954.25, 5789.27, 388.62),
                 (8064.68, 5766.78, 388.62))
        edges = ((0, 1), (1, 0), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6))
        start, goal = (4604.41, 4376.58, 627.68), nodes[-1]
        for algorithm in ('dijkstra', 'astar'):
            route = routes.NodeRoute.saved(nodes, edges, 6, algorithm=algorithm)
            with navigation_query(47, lambda: None) as query:
                path = route.plan(47, start, goal, query)
                self.assertEqual((path[0], path[-1]), (start, goal))
                self.assertNotIn(nodes[0], path)
                self.assertIn(nodes[1], path)
                self.assertGreater(dist(start[:2], path[1][:2]), 75)
                self.assertEqual(query({'walkingRejoin': (start, path[1])}), {'clear': True})
                self.assertEqual(query({'walkingRejoin': (start, (*path[1][:2], 439.42))}), {'clear': False})

    def test_saved_edge_rejoin_rejects_remote_and_other_floor_positions(self):
        route = routes.NodeRoute.saved((A, D), ((0, 1),), 1)
        with (patch.object(routes, '_checked_leg', side_effect=NoCompleteRoute('no connector')),
              patch.object(routes, 'checked_walking_link', return_value=(A, D))):
            for start in ((100, 121, 10), (100, 98, 26)):
                query = Mock(return_value={'clear': True})
                with self.assertRaises(NoCompleteRoute):
                    route.plan(47, start, D, query)
                query.assert_not_called()

    def test_action_snapshot_is_validated_and_round_trips(self):
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': 2, 'node_target': 2,
                  'target': list(C), 'network_nodes': list(map(list, (A, B, C))), 'network_edges': [[0, 1], [1, 2]],
                  'algorithm': 'astar'}
        self.assertFalse(validate_action(action))
        for changed in ({'node_target': None}, {'node_target': True}, {'target': list(B)}, {'network_edges': [[0, 3]]},
                        {'algorithm': 'other'}, {'waypoints': [list(A)]}):
            self.assertTrue(validate_action(action | changed), changed)
        self.assertFalse(validate_action(action | {'route_slot': 1}))
        self.assertTrue(validate_action(action | {'route_slot': 3}))
        with TemporaryDirectory() as folder:
            for suffix in ('.py', '.json'):
                path = Path(folder) / ('route' + suffix)
                storage.save_script(MacroScript(name='route', actions=[action]), path)
                saved, = storage.load_script(path).actions
                route = routes.NodeRoute.from_action(saved, use_source=False)
                self.assertEqual(route.nodes[route.goal], C)
                self.assertEqual(saved['network_edges'], [[0, 1], [1, 2]])
                self.assertEqual(saved['algorithm'], 'astar')
                self.assertGreater(route.heuristic_scale, 0)
        graph, _ = load_navigation_graph(47)
        source = {'map_id': 47, 'node_target': 55, 'target': list(graph[55])}
        self.assertEqual(routes.NodeRoute.from_action(source, use_source=True).goal, 55)
        with self.assertRaises(ValueError):
            routes.NodeRoute.from_action(source | {'target': list(graph[0])}, use_source=True)
