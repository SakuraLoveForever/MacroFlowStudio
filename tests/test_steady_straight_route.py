"""Offline straight-leg tracking keeps the active authored waypoint and real stops."""
import math
from unittest import TestCase
from unittest.mock import patch
from macroflow.execution import ssjj_navigation as navigation
from tests.test_ssjj_route_precision import InertialMovement


class SteadyStraightRouteTests(TestCase):
    def replay(self, points, *, stop_indices=(), perturbation=2., frame_seconds=.12):
        class Perturbed(InertialMovement):
            single_frame_turns = continuous_turns = True
            _route_sensitivity = _route_pitch_sensitivity = .2
            def __init__(self):
                super().__init__(frame_seconds=frame_seconds)
                self.disturbed = False
            def wait(self, ms=0):
                super().wait(ms)
                if self.position[0] > 200 and not self.disturbed:
                    self.disturbed = True
                    self.yaw += perturbation
            def cancel_turn(self):
                self.move()
        movement = Perturbed()
        route = navigation.Route(126002, points)
        original = tuple(route.points)
        poses = []
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now):
            result = navigation.follow_route(movement, route, reader=movement, start_index=1,
                strict_path=True, full_turns=True, continuous_walk=True,
                pace_steep_descents=False, follow_corners_in_motion=True,
                advance_past_corners=True, planar_arrival=True, required_indices=set(range(1, len(points))),
                stop_indices=stop_indices, align_initial_pitch=False,
                on_progress=lambda state,index: poses.append((state.position,index)) or (state,index))
        self.assertEqual(tuple(route.points), original)
        return movement, result, poses

    def test_two_degree_drift_is_corrected_without_repeated_straight_leg_reversals(self):
        points = [(0, 0, 0), (900, 0, 0), (1800, 0, 0), (2700, 0, 0)]
        movement, arrived, poses = self.replay(points)
        turns = [dx for position, forward, crouch, dx in movement.inputs
                 if dx and 100 < position[0] < 2500]
        reversals = sum(a * b < 0 for a,b in zip(turns, turns[1:]))
        self.assertLessEqual(reversals, 1, turns)
        self.assertLessEqual(max(abs(point[1]) for point,index in poses), 2.)
        self.assertTrue(navigation.navigation_arrived(arrived.position, points[-1], algorithm='astar'))
        self.assertFalse(movement.forward)
        self.assertGreater(movement.release_positions[0][0], 2500)
        for point in points[1:-1]:
            self.assertTrue(any(math.dist(position, point) < 50 for position,index in poses), point)

    def test_explicit_stop_and_real_bend_still_require_the_authored_point(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 700, 0)]
        movement, arrived, poses = self.replay(points, stop_indices=(1,), perturbation=0., frame_seconds=.035)
        self.assertLess(movement.release_positions[0][0], 410)
        self.assertTrue(any(math.dist(position, points[1]) <= 25 for position,index in poses))
        self.assertTrue(navigation.navigation_arrived(arrived.position, points[-1], algorithm='astar'))
        self.assertFalse(movement.forward)

    def test_collinear_required_nodes_are_all_confirmed_before_final_arrival(self):
        points = [(0, 0, 0), (280, 0, 0), (560, 0, 0), (840, 0, 0)]
        movement, arrived, poses = self.replay(points, perturbation=0., frame_seconds=.035)
        for number, point in enumerate(points[1:], 1):
            self.assertTrue(any(index == number and math.dist(position, point) < 50
                                for position,index in poses), (number, point))
        self.assertTrue(navigation.navigation_arrived(arrived.position, points[-1], algorithm='astar'))
        self.assertFalse(movement.forward)
