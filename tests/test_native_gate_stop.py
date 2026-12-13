"""Native red doors use the configured range without precision stopping."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.ssjj_navigation_planner import GraphPath
from tests import test_native_planar_arrival as planar
from tests.test_ssjj_route_precision import InertialMovement
from tools import ssjj_challenge_battle as battle


class NativeGateStopTests(TestCase):
    def driver(self, pose=(0., 0., 0.)):
        driver, motion = planar.NativePlanarArrivalTests().driver(pose)
        driver.session.map_room = (100003, 1)
        driver._arm_gate = Mock()
        return driver, motion

    def test_gate_span_passes_configured_radius_without_stop_indices_or_slow_walk(self):
        driver, motion = self.driver()
        path = GraphPath([(0., 0., 0.), (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((1, 2),)
        driver.gate = Mock()
        with (patch.object(battle, '_route_input', return_value=nullcontext(motion)),
              patch.object(battle, 'follow_combat_route',
                           side_effect=lambda _ctx, route, **_kw: setattr(motion, 'position', list(route.points[-1]))) as follow):
            driver._walk_navigation_points(path, {'corridor_tolerance': 85}, 300, 300, 'feet', 'astar')
        first, second = follow.call_args_list
        self.assertEqual(first.kwargs['terminal_arrival_radius'], 85)
        self.assertEqual(second.kwargs['terminal_arrival_radius'], 50)
        for call in follow.call_args_list:
            self.assertNotIn('stop_indices', call.kwargs)
            self.assertNotIn('slow_walk_at_goal', call.kwargs)
            self.assertTrue(call.kwargs['moving_combat'])
            self.assertEqual(call.kwargs['engage_distance'], 300)
        self.assertEqual(driver.gate.call_args.kwargs['arrival_radius'], 85)

    def test_terminal_door_inside_configured_range_finishes_without_input_or_settle(self):
        GOAL = planar.GOAL
        pose = (GOAL[0] - 70, GOAL[1], GOAL[2])
        driver, motion = self.driver(pose)
        path = GraphPath([pose, GOAL])
        path.gate_segments, path.door_at_end = (), True
        with (patch.object(battle, '_route_input', return_value=nullcontext(motion)),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: motion.now)):
            driver._walk_navigation_points(path, {'corridor_tolerance': 85}, None, 300, 'feet', 'dijkstra')
        self.assertEqual(motion.now, 0)
        self.assertFalse(any(forward or slow for _, forward, slow, _ in motion.inputs))

    def test_regular_span_keeps_algorithm_radius_and_does_not_use_gate_range(self):
        GOAL = planar.GOAL
        pose = (GOAL[0] - 70, GOAL[1], GOAL[2])
        driver, motion = self.driver(pose)
        path = GraphPath([pose, GOAL])
        path.gate_segments, path.door_at_end = (), False
        with (patch.object(battle, '_route_input', return_value=nullcontext(motion)),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: motion.now),
              self.assertRaises(navigation.RouteBlocked)):
            driver._walk_navigation_points(path, {'corridor_tolerance': 85}, None, 300, 'feet', 'dijkstra')

    def test_invalid_gate_radius_is_rejected(self):
        for radius in (0, -1, float('inf'), float('nan'), True):
            with self.subTest(radius=radius):
                driver, motion = self.driver()
                with (patch.object(battle, '_route_input', return_value=nullcontext(motion)),
                      self.assertRaisesRegex(ValueError, '到达范围')):
                    driver._walk_navigation_span([(0., 0., 0.), (950., 0., 0.)], {}, None, 300,
                                                 'feet', 'astar', arrival_radius=radius)

    def test_gate_recheck_uses_same_range_and_keeps_floor_and_ground_guards(self):
        point, following = native.NativePoint((950., 0., 0.), 6), native.NativePoint((1400., 0., 0.))
        for position, grounded, accepted in (((880., 0., 0.), True, True),
                                              ((865., 0., 0.), True, False),
                                              ((950., 0., 26.), True, False),
                                              ((950., 0., 0.), False, False)):
            with self.subTest(position=position, grounded=grounded):
                driver, _ = self.driver()
                driver.session.player = Mock(return_value=SimpleNamespace(position=position, on_ground=grounded))
                driver._read_progress = Mock(side_effect=TimeoutError('receipt wait entered'))
                driver._read_gate_enemies = Mock(return_value=SimpleNamespace(mobs=0, bosses=0))
                message = 'receipt wait entered' if accepted else '尚未确认当前门口站位'
                error = TimeoutError if accepted else RuntimeError
                with self.assertRaisesRegex(error, message):
                    driver.gate(point, following, driver.runtime, arrival_radius=85)
                self.assertEqual(driver._arm_gate.called, accepted)

    def test_failed_gate_receipt_never_sends_post_gate_span(self):
        driver, _ = self.driver()
        path = GraphPath([(0., 0., 0.), (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((1, 2),)
        driver.gate = Mock(side_effect=TimeoutError('same-room break was not observed'))
        driver._walk_navigation_span = Mock()
        with self.assertRaisesRegex(TimeoutError, 'same-room break'):
            driver._walk_navigation_points(path, {}, None, 300, 'feet', 'astar')
        driver._walk_navigation_span.assert_called_once()

    def test_gate_approach_from_outside_range_never_uses_precision_braking(self):
        motion = InertialMovement(frame_seconds=.035)
        motion._route_sensitivity = motion._route_pitch_sensitivity = .2
        motion.run([(0., 0., 0.), (950., 0., 0.)],
                   strict_path=True, full_turns=True, planar_arrival=True,
                   continuous_walk=True, follow_corners_in_motion=True, advance_past_corners=True,
                   terminal_arrival_radius=85, pace_steep_descents=False)
        self.assertFalse(any(slow for _, _, slow, _ in motion.inputs))
        self.assertTrue(motion.release_positions)
        self.assertLess(abs(950 - motion.release_positions[0][0]), 85)
        self.assertLess(len(motion.release_positions), 4)

    def test_gate_node_confirmation_accepts_same_range_without_changing_ordinary_nodes(self):
        route = planar.NodeRoute.source(({0: (0., 0., 0.), 1: (950., 0., 0.)}, [
            {'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': -1}]), 1, algorithm='dijkstra')
        route.plan(100003, (0., 0., 0.), (950., 0., 0.), Mock())
        with self.assertRaisesRegex(ValueError, '同层节点'):
            route.confirm_arrival((950., 0., 0.), (880., 0., 0.))
        route.confirm_arrival((950., 0., 0.), (880., 0., 0.), arrival_radius=85)
        self.assertEqual(route.confirmed_entry, 1)

    def test_final_gate_goal_keeps_accepted_live_station_without_smaller_recheck(self):
        goal, pose = (950., 0., 0.), (880., 0., 0.)
        route = planar.NodeRoute.source(({0: (0., 0., 0.), 1: goal}, [
            {'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': -1}]), 1, algorithm='dijkstra')
        route.point_flags[1] = 6
        driver, motion = self.driver(pose)
        driver.battle = Mock()
        driver.session.player = Mock(side_effect=[SimpleNamespace(position=(0., 0., 0.), on_ground=True),
                                                 SimpleNamespace(position=pose, on_ground=True)])
        driver.battle._plan_bound_leg.side_effect = lambda start, target, check, **kw: route.plan(100003, start, target, Mock())
        driver._walk_navigation_points = Mock()
        driver.observe = Mock(return_value=SimpleNamespace(victory=True))
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100003, 'target': list(goal), 'node_target': 1, 'route_slot': 2,
                  'algorithm': 'dijkstra', 'corridor_tolerance': 85, 'attack_at_goal': True,
                  'network_nodes': [(0., 0., 0.), goal],
                  'network_edges': [{'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': -1}]}
        with (patch.object(planar.NodeRoute, 'from_action', return_value=route),
              patch('copy.copy', return_value=route),
              patch.object(battle, '_aim', side_effect=battle.ChallengeBattleSettled) as aim):
            driver.navigate(action)
        self.assertEqual(aim.call_args.kwargs['station'], pose)
        self.assertEqual(route.confirmed_entry, 1)
