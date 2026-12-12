"""Recorded point flags retain gate boundaries without guessing graph action enums."""
from types import SimpleNamespace
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution.ssjj_node_route import NodeRoute
from macroflow.execution.ssjj_navigation_planner import GraphPath
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute
from macroflow.execution.zeustool_native_runner import NativeBattleDriver


POINTS = ((0, 0, 10), (100, 0, 10), (200, 0, 10), (300, 0, 10))
FLAGS = (0, 6, 0, 5)


def recorded_graph():
    return dict(enumerate(POINTS)), [
        {'a': index, 'b': index + 1, 'dir': 1, 'cost': index + 2,
         'act': FLAGS[index] | FLAGS[index + 1], 'source_point_flags': [FLAGS[index], FLAGS[index + 1]]}
        for index in range(3)
    ]


class NodeRouteGateActionTests(TestCase):
    def test_explicit_goal_plans_gate_once_at_the_recorded_door_node(self):
        graph = recorded_graph()
        route = NodeRoute.source(graph, 3)
        path = route.plan(100001, POINTS[0], POINTS[-1], Mock())
        self.assertEqual(path, list(POINTS))
        self.assertEqual(path.gate_segments, ((1, 2),))
        self.assertIs(path.terminal, True)
        self.assertEqual(route.source_edges, graph[1])
        self.assertEqual(route.edges, ((0, 1, 2), (1, 2, 3), (2, 3, 4)))
        with self.assertRaises(NoCompleteRoute):
            NodeRoute.source(graph, 0).plan(100001, POINTS[-1], POINTS[0], Mock())

    def test_no_goal_sequence_preserves_gate_metadata_on_the_outgoing_leg_only(self):
        route = NodeRoute.source(recorded_graph(), None)
        self.assertEqual(route.ordered_points(POINTS[0]), POINTS)
        incoming = route.plan(100001, POINTS[0], POINTS[1], Mock())
        outgoing = route.plan(100001, POINTS[1], POINTS[2], Mock())
        self.assertEqual(incoming.gate_segments, ())
        self.assertIs(incoming.door_at_end, True)
        self.assertEqual(outgoing.gate_segments, ((0, 1),))

    def test_unproven_action_enum_remains_a_clear_rejection(self):
        nodes, edges = recorded_graph()
        for act in (6, 99):
            with self.subTest(act=act):
                edge = {'a': 0, 'b': 1, 'dir': 1, 'act': act, 'cost': 1}
                with self.assertRaisesRegex(ValueError, str(act)):
                    NodeRoute.source((nodes, [edge]), None).ordered_points(POINTS[0])
                with self.assertRaisesRegex(NoCompleteRoute, str(act)):
                    NodeRoute.source((nodes, [edge]), 1).plan(100001, POINTS[0], POINTS[1], Mock())

    def test_native_gate_confirmation_precedes_post_gate_walking(self):
        path = GraphPath(POINTS)
        path.gate_segments = ((1, 2),)
        events = []
        driver = NativeBattleDriver.__new__(NativeBattleDriver)
        driver.runtime = SimpleNamespace(index=0, enemy_distance=300)
        driver._arm_gate = Mock()
        driver._walk_navigation_span = Mock(side_effect=lambda points, *args, **kwargs: events.append(('walk', tuple(points))))
        driver.gate = Mock(side_effect=lambda point, following, runtime, **options: events.append(('gate', point.position, following.position)))
        driver._walk_navigation_points(path, {}, 300, 8000, 'feet', 'astar')
        self.assertEqual(events, [('walk', POINTS[:2]), ('gate', POINTS[1], POINTS[2]), ('walk', POINTS[1:])])

    def test_gate_timeout_never_sends_the_post_gate_span(self):
        path = GraphPath(POINTS)
        path.gate_segments = ((1, 2),)
        driver = NativeBattleDriver.__new__(NativeBattleDriver)
        driver.runtime = SimpleNamespace(index=0, enemy_distance=300)
        driver._arm_gate = Mock()
        driver._walk_navigation_span = Mock()
        driver.gate = Mock(side_effect=TimeoutError('no actual door break'))
        with self.assertRaises(TimeoutError):
            driver._walk_navigation_points(path, {}, 300, 8000, 'feet', 'astar')
        driver._walk_navigation_span.assert_called_once()
        self.assertEqual(tuple(driver._walk_navigation_span.call_args.args[0]), POINTS[:2])

    def test_real_industrial_source_and_current_saved_snapshot_bind_the_same_two_doors(self):
        from macroflow.execution.ssjj_navigation_planner import load_navigation_graph

        graph = load_navigation_graph(100001)
        nodes, edges = graph
        source_route = NodeRoute.source(graph, 10)
        source_path = source_route.plan(100001, source_route.nodes[0], source_route.nodes[10], Mock())
        self.assertEqual(source_path.gate_segments, ((2, 3), (8, 9)))
        self.assertIs(source_path.terminal, True)
        # Reproduce the already-saved user snapshot shape without depending on
        # subsequent edits to the user's authored script.
        action = {'map_id': 100001, 'node_target': None, 'target': [], 'route_slot': 1,
                  'network_nodes': [list(point) for point in nodes.values()],
                  'network_edges': [{key: value for key, value in edge.items() if key != 'source_point_flags'}
                                    for edge in edges]}
        before = deepcopy(action)
        saved_route = NodeRoute.from_action(action, use_source=False)
        ordered = saved_route.ordered_points(saved_route.nodes[0])
        self.assertEqual(len(ordered), 11)
        last_leg = saved_route.plan(100001, saved_route.nodes[8], saved_route.nodes[10], Mock())
        self.assertEqual(last_leg.gate_segments, ((0, 1),))
        self.assertIs(last_leg.terminal, True)
        self.assertEqual(action, before)

    def test_terminal_flag_waits_for_same_battle_settlement_instead_of_returning_at_arrival(self):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled

        driver = NativeBattleDriver(Mock(), {})
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check, driver._combat = Mock(return_value=False), Mock()
        driver.session = SimpleNamespace(map_id=100001,
            player=Mock(return_value=SimpleNamespace(position=POINTS[-1], on_ground=True)))
        path = GraphPath([POINTS[-1]])
        path.terminal, path.gate_segments = True, ()
        driver.battle = Mock()
        driver.battle._plan_bound_leg.return_value = path
        driver.observe = Mock(return_value=SimpleNamespace(settled=True, victory=True))
        action = {'map_id': 100001, 'target': [], 'route_slot': 1, 'attack_at_goal': False}
        with (patch('tools.ssjj_mojin_actions._navigation_points', return_value=(POINTS[-1], ())),
              patch('macroflow.execution.ssjj_node_route.NodeRoute.from_action'),
              patch('tools.ssjj_challenge_battle._aim', side_effect=ChallengeBattleSettled) as aim):
            driver.navigate(action)
        aim.assert_called_once()
        driver.observe.assert_called_once()
        self.assertEqual(driver.runtime.result['settled'], True)
        self.assertEqual(driver.runtime.result['victory'], True)
