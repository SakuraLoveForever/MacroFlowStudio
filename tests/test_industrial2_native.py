"""Industrial2 uses explicit recorded roles with the shared native execution."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import autoroute_actions as actions
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_navigation_planner import load_navigation_graph
from macroflow.execution.ssjj_node_route import NodeRoute
from tests import test_native_gate_snapshot_retry as snapshots
from tests import test_native_gate_wait_combat as gates


ROLES = ('walk', 'walk', 'walk', 'walk', 'walk', 'gate', 'walk',
         'walk', 'walk', 'walk', 'gate', 'walk', 'walk', 'finish')


class Industrial2NativeTests(TestCase):
    def test_source_and_saved_roles_plan_two_gates_and_finish_without_mutating_edges(self):
        graph = load_navigation_graph(100002)
        nodes, edges = graph
        route = NodeRoute.source(graph, 13, algorithm='astar')
        self.assertEqual(tuple(route.point_flags.values()), (6,) * 14)
        self.assertEqual(tuple(route.point_roles.values()), ROLES)
        path = route.plan(100002, nodes[0], nodes[13], Mock())
        self.assertEqual(path.gate_segments, ((5, 6), (10, 11)))
        self.assertTrue(path.terminal)
        self.assertFalse(path.door_at_end)
        action = {'map_id': 100002, 'node_target': None, 'algorithm': 'astar', 'target': [],
                  'network_nodes': list(nodes.values()),
                  'network_edges': [{key: value for key, value in edge.items()
                                     if key not in ('source_point_flags', 'source_point_roles')} for edge in edges]}
        action['network_edges'][0]['cost'] = 17
        before = deepcopy(action)
        saved = NodeRoute.from_action(action, use_source=False)
        self.assertEqual(action, before)
        self.assertEqual(saved.source_edges[0]['cost'], 17)
        order = saved.ordered_points(nodes[0])
        legs = [saved.plan(100002, a, b, Mock()) for a, b in zip(order, order[1:])]
        self.assertEqual(sum(len(leg.gate_segments) for leg in legs), 2)
        self.assertTrue(legs[-1].terminal)
        self.assertFalse(legs[-1].door_at_end)

    def test_raw_all_six_route_retains_flags_but_only_roles_authorize_two_gates(self):
        graph = NodeRoute.source(load_navigation_graph(100002), 13)
        points = [(*point, graph.point_flags[node]) for node, point in graph.nodes.items()]
        visited, doors = [], []
        driver = Mock()
        driver.observe.side_effect = lambda: SimpleNamespace(settled=len(visited) == 14, victory=True)
        driver.visit.side_effect = lambda point, following, runtime: visited.append(point)
        driver.gate.side_effect = lambda point, following, runtime: doors.append((point, following))
        runtime = runner.NativeAutorouteRuntime(driver, map_ids=(100002,))
        runtime.sleep = lambda ms: runtime.controller_tick()
        edited = list(points)
        edited[0] = (edited[0][0] + 10, *edited[0][1:])
        actions.follow_route(runtime, edited, roles=ROLES)
        self.assertEqual(visited[0].position, edited[0][:3])
        self.assertEqual(tuple(point.flag for point in visited), (6,) * 14)
        self.assertEqual(tuple(point.role for point in visited), ROLES)
        self.assertEqual([point.position for point, _ in doors],
                         [points[index][:3] for index in (5, 10)])
        self.assertTrue(all(following is not None for _, following in doors))
        self.assertTrue(runtime.result['settled'])
        self.assertTrue(runtime.result['victory'])

    def test_has_enemy_reuses_typed_snapshot_budget_and_bound_room(self):
        driver = gates.NativeGateWaitingTests().driver(0)
        reader = snapshots.ChangingCollectionReader()
        reader.map_id = lambda: 100002
        driver.session.map_id = 100002
        driver.session.reader = reader
        driver.session.pve = snapshots.pve
        with patch('tools.ssjj_challenge_battle.sleep'):
            self.assertFalse(driver.query('has_enemy', (), driver.runtime))
        self.assertEqual(reader.samples, 2)
        self.assertGreaterEqual(driver.session.active.call_count, 3)

    def test_invalid_or_conflicting_roles_and_unproven_actions_remain_rejected(self):
        nodes, edges = load_navigation_graph(100002)
        for roles in (['walk'], ['walk', 'jump'], ['walk', 'gate']):
            with self.subTest(roles=roles):
                changed = deepcopy(edges)
                changed[0]['source_point_roles'] = roles
                with self.assertRaises(ValueError):
                    NodeRoute.source((nodes, changed), 13)
        with self.assertRaises(ValueError):
            actions.follow_route(Mock(), [(*point, 6) for point in nodes.values()], roles=ROLES[:-1])
        changed = deepcopy(edges)
        changed[0]['act'] = 99
        with self.assertRaises(ValueError):
            NodeRoute.source((nodes, changed), 13)
