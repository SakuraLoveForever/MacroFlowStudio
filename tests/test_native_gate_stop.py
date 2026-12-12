"""Gate approaches must stop inside the existing door check after their coast."""
from contextlib import nullcontext
import math
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.ssjj_navigation_planner import GraphPath
from tests.test_ssjj_route_precision import InertialMovement
from tools import ssjj_challenge_battle as battle


class GateMovement(InertialMovement):
    single_frame_turns = continuous_turns = True

    def __init__(self):
        super().__init__(frame_seconds=.10, coast_seconds=.243)
        self._route_sensitivity = self._route_pitch_sensitivity = .2

    def release(self):
        self.move()


class NativeGateStopTests(TestCase):
    def driver(self):
        motion = GateMovement()
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=126002, map_room=(126002, 1),
            reader=motion, player=motion.snapshot_stable, playback_player=None,
            nearby_frame=Mock(return_value=None), input_guard=Mock(), active=Mock())
        driver.runtime = SimpleNamespace(index=0, generation=1, result={}, enemy_distance=300)
        driver._check = Mock(return_value=False)
        driver._arm_gate = Mock()
        return driver, motion

    def walk(self, driver, motion, path):
        with patch.object(battle, '_route_input', return_value=nullcontext(motion)), \
                patch.object(navigation.time, 'monotonic', side_effect=lambda: motion.now):
            driver._walk_navigation_points(path, {}, None, 300, 'feet', 'astar')

    def test_gate_span_stays_inside_door_radius_after_delayed_pose_and_coast(self):
        driver, motion = self.driver()
        path = GraphPath([(0., 0., 0.), (450., 0., 0.), (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((2, 3),)
        visits = []
        # Keep the real gate-position predicate and same-room break receipt.
        driver._read_progress = Mock(return_value=SimpleNamespace(sequence=1, door_state='broken', state='broken', wave=None, mobs=0, bosses=0, hp_ratio=None, no_mob_elapsed=0))
        driver._read_gate_enemies = Mock(return_value=SimpleNamespace(mobs=0, bosses=0))
        driver.barrier = 0
        original_gate = driver.gate
        original_span = driver._walk_navigation_span

        def gate(point, following, runtime, **options):
            # The live client keeps coasting while the next actor read arrives.
            motion.wait(ms=300)
            visits.append(('gate', motion.snapshot_stable().position))
            original_gate(point, following, runtime, **options)
            motion.wait(ms=1500)
            self.assertLess(math.dist(motion.position[:2], point.position[:2]), 50)
            self.assertFalse(motion.forward or motion.backward)

        def span(points, *args, **kwargs):
            visits.append(('walk', tuple(points)))
            return original_span(points, *args, **kwargs)

        driver.gate = gate
        driver._walk_navigation_span = span
        self.walk(driver, motion, path)
        self.assertEqual([kind for kind, _ in visits], ['walk', 'gate', 'walk'])
        self.assertEqual(visits[0][1], tuple(path[:3]))
        self.assertEqual(visits[2][1], tuple(path[2:]))
        self.assertLess(math.dist(visits[1][1][:2], path[2][:2]), 50)
        self.assertTrue(any(slow for _, _, slow, _ in motion.inputs))
        # The authored intermediate point remains on the approach, not a new stop.
        moving_at_midpoint = [(forward, slow) for pos, forward, slow, _ in motion.inputs
                              if 380 < pos[0] < 470]
        self.assertTrue(moving_at_midpoint)
        self.assertTrue(all(forward and not slow for forward, slow in moving_at_midpoint))

    def test_door_at_end_settles_even_without_an_outgoing_gate_span_yet(self):
        driver, motion = self.driver()
        # The log's last approach read was still moving at 1958.8 units/s.
        # A live update can already lie inside the planar 50-unit radius.
        pose = (940., 0., 0.)
        motion.position, motion.speed = list(pose), 1958.8
        motion.published = SimpleNamespace(map_id=126002, position=pose, yaw=0.,
            pitch=0., client_time=1, dead=False, on_ground=True)
        path = GraphPath([pose, (950., 0., 0.)])
        path.gate_segments, path.door_at_end = (), True
        self.walk(driver, motion, path)
        motion.wait(ms=1500)
        self.assertLess(math.dist(motion.position[:2], path[-1][:2]), 50)
        self.assertFalse(motion.forward or motion.backward)
        self.assertTrue(any(slow for _, _, slow, _ in motion.inputs))

    def test_gate_segment_already_in_radius_must_wait_for_momentum_before_gate(self):
        driver, motion = self.driver()
        pose = (940., 0., 0.)
        motion.position, motion.speed = list(pose), 1958.8
        motion.published = SimpleNamespace(map_id=126002, position=pose, yaw=0.,
            pitch=0., client_time=1, dead=False, on_ground=True)
        path = GraphPath([pose, (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((1, 2),)
        driver._read_progress = Mock(return_value=SimpleNamespace(sequence=1, door_state='broken', state='broken', wave=None, mobs=0, bosses=0, hp_ratio=None, no_mob_elapsed=0))
        driver._read_gate_enemies = Mock(return_value=SimpleNamespace(mobs=0, bosses=0))
        driver.barrier = 0
        original_gate = driver.gate
        gate_poses = []

        def gate(point, following, runtime, **options):
            motion.wait(ms=300)
            gate_poses.append(motion.snapshot_stable().position)
            original_gate(point, following, runtime, **options)
            motion.wait(ms=1500)
            self.assertLess(math.dist(motion.position[:2], point.position[:2]), 50)

        driver.gate = gate
        self.walk(driver, motion, path)
        self.assertEqual(len(gate_poses), 1)
        self.assertLess(math.dist(gate_poses[0][:2], path[1][:2]), 50)
        self.assertTrue(any(slow for _, _, slow, _ in motion.inputs))

    def test_regular_span_retains_its_planar_arrival_without_gate_slow_walk(self):
        driver, motion = self.driver()
        pose = (920., 0., 0.)
        motion.position = list(pose)
        motion.published = SimpleNamespace(map_id=126002, position=pose, yaw=0.,
            pitch=0., client_time=1, dead=False, on_ground=True)
        path = GraphPath([pose, (950., 0., 0.)])
        path.gate_segments, path.door_at_end = (), False
        self.walk(driver, motion, path)
        self.assertEqual(motion.now, 0)
        self.assertFalse(any(forward or slow for _, forward, slow, _ in motion.inputs))

    def test_explicit_gate_inside_precision_radius_never_accepts_unsettled_timeout(self):
        class Unsettled(GateMovement):
            def wait(self, ms=0):
                super().wait(ms=ms)
                self.position[0] += 5
                self.published = SimpleNamespace(map_id=126002, position=tuple(self.position), yaw=0.,
                    pitch=0., client_time=self.tick, dead=False, on_ground=True)

        driver, _ = self.driver()
        motion = Unsettled()
        pose = (940., 0., 0.)
        motion.position = list(pose)
        motion.published = SimpleNamespace(map_id=126002, position=pose, yaw=0.,
            pitch=0., client_time=1, dead=False, on_ground=True)
        driver.session.reader, driver.session.player = motion, motion.snapshot_stable
        path = GraphPath([pose, (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((1, 2),)
        driver.gate = Mock()
        with self.assertRaisesRegex(navigation.RouteBlocked, '未确认停稳'):
            self.walk(driver, motion, path)
        driver.gate.assert_not_called()
        self.assertFalse(motion.forward or motion.backward)

    def test_failed_gate_receipt_never_sends_the_post_gate_span(self):
        driver, motion = self.driver()
        path = GraphPath([(0., 0., 0.), (950., 0., 0.), (1400., 0., 0.)])
        path.gate_segments = ((1, 2),)
        driver.gate = Mock(side_effect=TimeoutError('same-room break was not observed'))
        original_span = driver._walk_navigation_span
        driver._walk_navigation_span = Mock(wraps=original_span)
        with self.assertRaisesRegex(TimeoutError, 'same-room break'):
            self.walk(driver, motion, path)
        driver._walk_navigation_span.assert_called_once()
        self.assertEqual(tuple(driver._walk_navigation_span.call_args.args[0]), tuple(path[:2]))
        motion.wait(ms=1500)
        self.assertLess(math.dist(motion.position[:2], path[1][:2]), 50)

    def test_bad_gate_pose_keeps_original_distance_floor_and_ground_rejection(self):
        for position, grounded in (((899., 0., 0.), True),
                                   ((950., 0., 26.), True),
                                   ((950., 0., 0.), False)):
            with self.subTest(position=position, grounded=grounded):
                driver, _ = self.driver()
                driver.session.player = Mock(return_value=SimpleNamespace(position=position, on_ground=grounded))
                driver._read_progress = Mock()
                with self.assertRaisesRegex(RuntimeError, '尚未确认当前门口站位') as caught:
                    driver.gate(native.NativePoint((950., 0., 0.), 6),
                                native.NativePoint((1400., 0., 0.)), driver.runtime)
                message = str(caught.exception)
                self.assertIn('实际', message)
                self.assertIn('水平距离', message)
                self.assertIn('高度差', message)
                self.assertIn(f'已落地 {grounded}', message)
                driver._arm_gate.assert_not_called()
                driver._read_progress.assert_not_called()
