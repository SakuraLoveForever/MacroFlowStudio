"""Industrial3 keeps all recorded points and uses the proven shared roles."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from macroflow.execution import autoroute_actions as actions
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_navigation_planner import load_navigation_graph
from macroflow.execution.ssjj_node_route import NodeRoute


ROLES = tuple({10: 'gate', 25: 'gate', 27: 'finish'}.get(i, 'walk') for i in range(28))


class Industrial3NativeTests(TestCase):
    def test_source_saved_and_explicit_goal_preserve_only_two_gate_roles_and_finish(self):
        nodes, edges = graph = load_navigation_graph(100003)
        route = NodeRoute.source(graph, 27, algorithm='astar')
        self.assertEqual(tuple(route.point_roles.values()), ROLES)
        self.assertEqual([i for i, flag in route.point_flags.items() if flag == 6], [10, 11, 12, 13, 25, 26, 27])
        path = route.plan(100003, nodes[0], nodes[27], Mock())
        self.assertEqual(path.gate_segments, ((10, 11), (25, 26)))
        self.assertTrue(path.terminal)
        self.assertFalse(path.door_at_end)
        gate = NodeRoute.source(graph, 25).plan(100003, nodes[0], nodes[25], Mock())
        self.assertTrue(gate.door_at_end)
        self.assertFalse(gate.terminal)
        action = {'map_id': 100003, 'node_target': None, 'algorithm': 'astar', 'target': [],
                  'network_nodes': list(nodes.values()),
                  'network_edges': [{key: value for key, value in edge.items()
                                     if key not in ('source_point_flags', 'source_point_roles')} for edge in edges]}
        action['network_edges'][0]['cost'] = 29
        before = deepcopy(action)
        saved = NodeRoute.from_action(action, use_source=False)
        self.assertEqual(action, before)
        self.assertEqual(saved.source_edges[0]['cost'], 29)
        order = saved.ordered_points(nodes[0])
        self.assertEqual(len(order), 28)
        legs = [saved.plan(100003, a, b, Mock()) for a, b in zip(order, order[1:])]
        self.assertEqual(sum(len(leg.gate_segments) for leg in legs), 2)
        self.assertTrue(legs[-1].terminal)
        self.assertFalse(legs[-1].door_at_end)

    def test_literal_route_controller_retains_flags_and_allows_real_victory_before_finish(self):
        graph = NodeRoute.source(load_navigation_graph(100003), 27)
        points = [(*point, graph.point_flags[node]) for node, point in graph.nodes.items()]
        for winning_after in (28, 27):
            with self.subTest(winning_after=winning_after):
                visited, doors = [], []
                driver = Mock()
                driver.observe.side_effect = lambda: SimpleNamespace(settled=len(visited) == winning_after, victory=True)
                driver.visit.side_effect = lambda point, following, runtime: visited.append(point)
                driver.gate.side_effect = lambda point, following, runtime: doors.append((point, following))
                runtime = runner.NativeAutorouteRuntime(driver, map_ids=(100003,))
                runtime.sleep = lambda ms: runtime.controller_tick()
                actions.follow_route(runtime, points, roles=ROLES)
                self.assertEqual([p.flag for p in visited], [p[3] for p in points[:winning_after]])
                self.assertEqual([p.role for p in visited], list(ROLES[:winning_after]))
                self.assertEqual([p.position for p, _ in doors], [points[i][:3] for i in (10, 25)])
                self.assertTrue(all(following is not None for _, following in doors))
                self.assertTrue(runtime.result['settled'])
                self.assertTrue(runtime.result['victory'])
