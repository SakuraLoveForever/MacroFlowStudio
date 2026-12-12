"""Headless simulation tests for continuous non-stop Pure-Pursuit + damped steering."""
import math
from unittest import TestCase
from unittest.mock import patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution.ssjj_steering import ContinuousSteeringController, polyline_lookahead
from tests.test_ssjj_route_precision import InertialMovement


class ContinuousSteeringTests(TestCase):
    def _replay(self, points, *, stop_indices=(), required_indices=(), perturb_at_x=None, yaw_jump=0.0):
        class ContinuousSim(InertialMovement):
            single_frame_turns = continuous_turns = True
            _route_sensitivity = _route_pitch_sensitivity = .2

            def __init__(self):
                super().__init__(frame_seconds=.05)
                self.perturbed = False

            def wait(self, ms=0):
                super().wait(ms)
                if perturb_at_x is not None and not self.perturbed and self.position[0] >= perturb_at_x:
                    self.perturbed = True
                    self.yaw += yaw_jump
                    self.position[1] += 35.0

            def cancel_turn(self):
                self.move()

        sim = ContinuousSim()
        route = navigation.Route(126002, points, allow_long_segments=True)
        poses = []
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: sim.now):
            result = navigation.follow_route(
                sim,
                route,
                reader=sim,
                start_index=1,
                strict_path=True,
                full_turns=True,
                continuous_walk=True,
                pace_steep_descents=False,
                follow_corners_in_motion=True,
                advance_past_corners=True,
                planar_arrival=True,
                planar_arrival_algorithm='dijkstra',
                replan_on_displacement=True,
                check_rejoin=lambda *_: True,
                corridor_tolerance=120,
                required_indices=required_indices,
                stop_indices=stop_indices,
                align_initial_pitch=False,
                on_progress=lambda state, idx: poses.append((state.position, idx)) or (state, idx),
            )
        return sim, result, poses

    def test_polyline_lookahead_crosses_intermediate_corners_until_stop(self):
        points = [(0.0, 0.0, 0.0), (200.0, 0.0, 0.0), (200.0, 200.0, 0.0), (400.0, 200.0, 0.0)]
        ahead = polyline_lookahead((150.0, 0.0, 0.0), points, 1, 120.0)
        self.assertEqual(ahead, (200.0, 70.0, 0.0))
        capped = polyline_lookahead((150.0, 0.0, 0.0), points, 1, 120.0, stop_indices={1})
        self.assertEqual(capped, (200.0, 0.0, 0.0))

    def test_l_and_s_curve_corners_never_stop_w_key_during_cruise(self):
        points = [(0, 0, 0), (500, 0, 0), (500, 500, 0), (1050, 500, 0)]
        sim, arrived, _ = self._replay(points)
        # W is never released during cruise or intermediate corners; only at the final precision stop zone.
        self.assertTrue(sim.release_positions)
        self.assertTrue(
            all(math.dist(pos[:2], points[-1][:2]) <= 200 for pos in sim.release_positions),
            sim.release_positions,
        )
        self.assertLessEqual(math.dist(arrived.position[:2], points[-1][:2]), 50)
        self.assertFalse(sim.forward)

    def test_lateral_offset_recovers_swiftly_without_oscillation(self):
        points = [(0, 0, 0), (900, 0, 0), (1800, 0, 0)]
        sim, arrived, poses = self._replay(points, perturb_at_x=220.0, yaw_jump=8.0)
        turns = [dx for pos, _fwd, _crouch, dx in sim.inputs if dx and 230 < pos[0] < 1650]
        reversals = sum(a * b < 0 for a, b in zip(turns, turns[1:]))
        self.assertLessEqual(reversals, 2, turns)
        tail_lateral = max(abs(pos[1]) for pos, _ in poses if pos[0] > 950)
        self.assertLess(tail_lateral, 12.0)
        self.assertLessEqual(math.dist(arrived.position[:2], points[-1][:2]), 50)

    def test_explicit_stop_index_decelerates_even_in_continuous_mode(self):
        points = [(0, 0, 0), (450, 0, 0), (900, 0, 0)]
        sim, arrived, poses = self._replay(points, stop_indices=(1,), required_indices=(1,))
        self.assertGreaterEqual(len(sim.release_positions), 2)
        self.assertTrue(any(math.dist(pos[:2], points[1][:2]) <= 35 for pos, _ in poses))
        self.assertLessEqual(math.dist(arrived.position[:2], points[-1][:2]), 50)

    def test_micro_reversal_suppression_ignores_ping_pong_jitter(self):
        ctrl = ContinuousSteeringController()
        points = [(0.0, 0.0, 0.0), (1000.0, 0.0, 0.0)]
        first = ctrl.compute_turn_error((200.0, -10.0, 0.0), -2.0, (700.0, 0.0), points, 1, 1.0)
        self.assertTrue(first.should_turn)
        self.assertGreater(first.damped_error, 0.0)
        # Immediate tiny opposite-sign error inside 0.30s must be suppressed.
        jitter = ctrl.compute_turn_error((230.0, 1.0, 0.0), 0.5, (700.0, 0.0), points, 1, 1.05)
        self.assertFalse(jitter.should_turn)
        self.assertEqual(jitter.damped_error, 0.0)
