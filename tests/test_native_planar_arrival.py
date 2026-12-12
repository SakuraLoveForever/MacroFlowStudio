"""Native walking must use the same existing arrival algorithm as its caller."""
from contextlib import nullcontext
import math
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_node_route import NodeRoute
from tests.test_ssjj_route_precision import Movement
from tools import ssjj_challenge_battle as battle


GOAL = (3294.12, 7725.67, 678.47)
PREVIOUS = (3285.22, 9124.76, 678.47)
NEXT = (3302.06, 6477.08, 678.47)
ACTUAL = ((3273.62, 7704.3, 678.47), (3274.1328125, 7704.8359375, 678.46875))


class PublishedStillPose(Movement):
    """Fresh ticks, unchanged observed pose: reproduce the live no-progress state."""
    def snapshot_stable(self):
        return SimpleNamespace(map_id=100003, position=tuple(self.position), yaw=self.yaw,
            pitch=0, client_time=self.tick, dead=False, on_ground=self.grounded)

    def wait(self, ms=0):
        self.now += ms / 1000
        self.tick += 1

    def release(self):
        self.move()


class NativePlanarArrivalTests(TestCase):
    def driver(self, pose, *, grounded=True):
        movement = PublishedStillPose()
        movement.position = list(pose)
        movement.grounded = grounded
        movement.yaw = math.degrees(math.atan2(GOAL[1] - pose[1], GOAL[0] - pose[0]))
        movement._route_sensitivity = movement._route_pitch_sensitivity = .2
        driver = runner.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100003, reader=movement, player=movement.snapshot_stable,
            playback_player=None, input_guard=Mock(), active=Mock(), nearby_frame=Mock(return_value=None))
        driver.runtime = SimpleNamespace(generation=1, result={}, index=12, _drain=Mock(),
            combat_enabled=True, enemy_distance=18000)
        driver._check, driver._combat = Mock(return_value=False), Mock()
        return driver, movement

    def span(self, driver, movement, points, *, algorithm='astar', after_gate=False):
        with (patch.object(battle, '_route_input', return_value=nullcontext(movement)),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now)):
            driver._walk_navigation_span(points, {'corridor_tolerance': 65}, 300, 8000, 'body', algorithm,
                                         after_gate=after_gate)

    def test_both_real019_poses_complete_native_span_without_precision_creep(self):
        for pose in ACTUAL:
            with self.subTest(pose=pose):
                driver, movement = self.driver(pose)
                self.span(driver, movement, [pose, GOAL])
                self.assertEqual(movement.now, 0)
                self.assertFalse(any(forward for _, forward, _, _ in movement.inputs))

    def test_existing_astar_and_dijkstra_radii_remain_strict(self):
        for algorithm, radius in (('astar', 50), ('dijkstra', 35)):
            for distance, arrived in ((radius - 1, True), (radius, False), (radius + 1, False)):
                with self.subTest(algorithm=algorithm, distance=distance):
                    pose = (GOAL[0] - distance, GOAL[1], GOAL[2])
                    driver, movement = self.driver(pose)
                    if arrived:
                        self.span(driver, movement, [pose, GOAL], algorithm=algorithm)
                        self.assertEqual(movement.now, 0)
                    else:
                        with self.assertRaises(navigation.RouteBlocked):
                            self.span(driver, movement, [pose, GOAL], algorithm=algorithm)

    def test_literal_visit_uses_its_existing_fifty_unit_arrival_contract(self):
        driver, movement = self.driver(ACTUAL[0])
        with (patch.object(battle, '_route_input', return_value=nullcontext(movement)),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now)):
            driver.visit(runner.NativePoint(GOAL, 6, 'walk'), None, driver.runtime)
        self.assertEqual(movement.now, 0)
        self.assertEqual(tuple(movement.position), ACTUAL[0])

    def test_combat_clear_resumes_at_following_without_revisiting_completed_origin(self):
        driver, movement = self.driver(PREVIOUS)
        driver.session.nearby_frame.return_value = battle.CombatObservation((1,), 0)

        def aim(*args, **kwargs):
            movement.position = list(ACTUAL[0])
            driver.session.nearby_frame.return_value = None
            return {'navigation_handoff': False}

        with (patch.object(battle, '_aim', side_effect=aim),
              patch('macroflow.execution.ssjj_navigation_planner.navigation_query') as query):
            self.span(driver, movement, [PREVIOUS, GOAL], after_gate=True)
        query.assert_not_called()
        self.assertGreaterEqual(driver.session.nearby_frame.call_count, 2)
        self.assertEqual(movement.now, 0)

    def test_arrived_first_mandatory_point_does_not_skip_the_next_one(self):
        driver, movement = self.driver(ACTUAL[0])
        with self.assertRaises(navigation.RouteBlocked) as caught:
            self.span(driver, movement, [ACTUAL[0], GOAL, NEXT])
        self.assertIn(str(NEXT), str(caught.exception))
        self.assertNotIn(f'目标坐标 {GOAL}', str(caught.exception))

    def test_ground_and_full_navigation_floor_confirmation_stay_strict(self):
        driver, movement = self.driver(ACTUAL[0], grounded=False)
        with self.assertRaises(navigation.RouteActorAirborne):
            self.span(driver, movement, [ACTUAL[0], GOAL])

        origin = (GOAL[0] - 10, GOAL[1], GOAL[2])
        route = NodeRoute.source(({0: origin, 1: GOAL}, [
            {'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': -1}]), 1, algorithm='astar')
        driver, movement = self.driver((GOAL[0], GOAL[1], GOAL[2] + 100))
        driver.session.player = Mock(side_effect=[SimpleNamespace(position=origin, on_ground=True),
                                                  movement.snapshot_stable(), movement.snapshot_stable()])
        driver.battle = Mock()
        driver.battle._plan_bound_leg.side_effect = lambda start, goal, check, **kw: route.plan(100003, start, goal, Mock())
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 100003, 'target': list(GOAL), 'node_target': 1, 'route_slot': 2,
                  'algorithm': 'astar', 'network_nodes': [origin, GOAL],
                  'network_edges': [{'a': 0, 'b': 1, 'act': 0, 'dir': 1, 'cost': -1}],
                  'attack_at_goal': False}
        with (patch.object(NodeRoute, 'from_action', return_value=route),
              patch.object(battle, '_route_input', return_value=nullcontext(movement)),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
              self.assertRaisesRegex(ValueError, '同层节点')):
            driver.navigate(action)
        self.assertNotIn('navigation', driver.runtime.result)
