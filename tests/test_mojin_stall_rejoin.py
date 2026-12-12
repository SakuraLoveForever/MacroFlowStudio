from collections import deque
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.ssjj_navigation import RouteBlocked, WalkStalled
from macroflow.execution.ssjj_navigation_planner import GraphPath
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute
from tests.test_ssjj_mojin_plugin import PLATFORM, START, SnapshotChanged, frame_at
from tests.test_ssjj_route_precision import Movement
from tools import ssjj_mojin_attack as attack


def stalled(origin, target, tick):
    return WalkStalled('已确认走路无进展', origin, target, client_time=tick)


class CappedMovement(Movement):
    def __init__(self, cap, *, interrupted=False):
        self.forward_lease = None
        super().__init__()
        self.cap = cap
        self.interrupted = interrupted
        self._route_sensitivity = .2

    @property
    def forward(self):
        return self.forward_lease is not None

    @forward.setter
    def forward(self, down):
        if not down:
            self.forward_lease = None
        elif self.forward_lease is None:
            self.forward_lease = object()

    def wait(self, ms=0):
        super().wait(ms)
        if self.position[0] >= self.cap:
            self.position[0] = self.cap
            if self.interrupted:
                self.forward = False
                self.interrupted = False


class MojinForegroundEvidenceTests(unittest.TestCase):
    def test_release_and_repress_inside_move_does_not_carry_forward_evidence(self):
        class ReleaseInsideMove(CappedMovement):
            interrupted_inside_move = False

            def __init__(self, delayed_distance):
                super().__init__(40)
                self.delayed_distance = delayed_distance

            def move(self, *, forward=False, **options):
                if forward and self.forward and self.position[0] == self.cap and not self.interrupted_inside_move:
                    super().move()
                    # A move from the old press may only be reported on the next poll.
                    self.cap += self.delayed_distance
                    self.position[0] = self.cap
                    self.interrupted_inside_move = True
                super().move(forward=forward, **options)

        for delayed_distance in (0, 7):
            with self.subTest(delayed_distance=delayed_distance):
                movement = ReleaseInsideMove(delayed_distance)
                with self.assertRaises(RouteBlocked) as result:
                    movement.run([(0, 0, 0), (650, 0, 0)], strict_path=True, full_turns=True,
                                 continuous_walk=True, pace_steep_descents=False, progress_timeout=.3,
                                 observe_foreground_stalls=True)
                self.assertTrue(movement.interrupted_inside_move)
                self.assertIs(type(result.exception), RouteBlocked)
                self.assertFalse(movement.forward)

    def test_real_follower_distinguishes_a_moving_lease_from_a_dead_or_interrupted_input(self):
        for cap, interrupted, expected in ((40, False, WalkStalled), (0, False, RouteBlocked),
                                           (40, True, RouteBlocked)):
            with self.subTest(cap=cap, interrupted=interrupted):
                movement = CappedMovement(cap, interrupted=interrupted)
                with self.assertRaises(expected) as result:
                    movement.run([(0, 0, 0), (650, 0, 0)], strict_path=True, full_turns=True,
                                 continuous_walk=True, pace_steep_descents=False, progress_timeout=.3,
                                 observe_foreground_stalls=True)
                self.assertIs(type(result.exception), expected)
                self.assertFalse(movement.forward)
                if expected is WalkStalled:
                    self.assertEqual(result.exception.segment, ((40, 0, 0), (650, 0, 0)))
                    self.assertEqual(result.exception.client_time, movement.tick)


class MojinStallRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.reader = Mock(pid=7)
        self.player = Mock(paused=False)
        self.player.stop_event.is_set.return_value = False
        self.dodge = Mock(geometry='geometry')
        self.frames = deque()
        self.context = Mock()
        self.input_held = False
        self.plans = []
        self.walks = []
        self.context.release.side_effect = self.release
        self.dodge.worker.request.side_effect = self.plan
        self.enterContext(patch.object(attack, 'read_frame', side_effect=lambda *_a, **_k: self.frames.popleft()))
        self.enterContext(patch.object(attack, 'desktop_key_down', return_value=False))
        self.enterContext(patch.object(attack, 'input_dispatcher', return_value=None))
        self.enterContext(patch.object(attack, '_PlatformRouteContext', return_value=self.context))
        self.drive = self.enterContext(patch.object(attack, 'follow_navigation_route'))

    def release(self):
        self.input_held = False

    def plan(self, options, _checkpoint):
        self.assertFalse(self.input_held)
        self.plans.append(options)
        target, = options['exits']
        return {'target': list(target), 'points': [options['start'], target]}

    def samples(self, *values):
        self.frames.extend(frame_at(point, tick=tick) for tick, point in values)

    def approach(self, **options):
        return attack._reach_platform(self.reader, Mock(), frame_at(START), PLATFORM, self.dodge,
                                      SnapshotChanged, self.player, attack.monotonic() + 10, **options)

    def test_rejoins_from_a_new_released_pose_without_repeating_or_skipping_waypoints(self):
        done = (5930, 5550, 1325.97)
        pending = (6020, 5550, 1325.97)
        failed = (5980, 5550, 1325.97)
        self.samples((110, START), (120, START), (125, failed), (140, PLATFORM), (150, PLATFORM), (170, PLATFORM))

        def drive(_context, route, **options):
            self.walks.append((route.points, options))
            self.input_held = True
            if len(self.walks) == 1:
                options['on_progress'](SimpleNamespace(client_time=130), 2)
                raise stalled(failed, pending, 130)
            return SimpleNamespace(client_time=160)

        self.drive.side_effect = drive
        self.assertEqual(self.approach(waypoints=(done, pending), battle_route=True), PLATFORM)
        self.assertEqual([points for points, _ in self.walks],
                         [[START, done, pending, PLATFORM], [PLATFORM, pending, PLATFORM]])
        self.assertTrue(self.walks[0][1]['observe_foreground_stalls'])
        self.assertEqual(self.walks[1][1]['required_indices'], {1})
        self.assertEqual(self.walks[1][1]['stop_indices'], {1})
        self.assertNotIn('blockedWalk', self.plans[2])
        self.assertEqual(self.plans[3]['start'], PLATFORM)
        self.assertEqual(self.plans[3]['blockedWalk'], ((failed, pending),))
        self.assertEqual(self.plans[3]['algorithm'], 'dijkstra')
        self.assertFalse(self.input_held)

    def test_missing_recovery_leg_stops_instead_of_skipping_the_required_point(self):
        pending = (6020, 5550, 1325.97)
        failed = (5980, 5550, 1325.97)
        self.samples((110, START), (120, START), (140, failed))
        self.drive.side_effect = stalled(failed, pending, 130)

        def plan(options, checkpoint):
            if 'blockedWalk' in options:
                self.assertEqual(options['exits'], (pending,))
                self.assertFalse(self.input_held)
                raise NoCompleteRoute('无可走绕行')
            return self.plan(options, checkpoint)

        self.dodge.worker.request.side_effect = plan
        with self.assertRaisesRegex(attack._PlatformRouteRejected, '卡住.*接回'):
            self.approach(waypoints=(pending,))
        self.drive.assert_called_once()

    def test_unrelated_stops_and_process_route_do_not_request_an_alternate(self):
        for error, attachment in ((RouteBlocked('普通无进展'), None), (stalled(START, PLATFORM, 130), Mock())):
            with self.subTest(error=error):
                self.reader._mojin_input = attachment
                self.samples((110, START), (120, START))
                self.drive.side_effect = error
                with self.assertRaises(type(error)) as result:
                    self.approach(algorithm='astar')
                self.assertIs(result.exception, error)
                self.assertNotIn('blockedWalk', self.plans[-1])
        self.assertEqual(len(self.plans), 2)

    def test_changed_battle_cannot_start_an_alternate(self):
        failed = (5980, 5550, 1325.97)
        self.samples((110, START), (120, START))
        self.frames.append(replace(frame_at(failed, tick=140), session=(109000, 8)))
        self.drive.side_effect = stalled(failed, PLATFORM, 130)
        with self.assertRaises(attack._BattleEnded):
            self.approach(algorithm='astar')
        self.drive.assert_called_once()
        self.assertEqual(len(self.plans), 1)

    def test_same_direction_stops_on_the_first_repeat(self):
        failed = (5980, 5550, 1325.97)
        self.samples((110, START), (120, START), (140, failed), (150, failed))
        self.drive.side_effect = [stalled(failed, PLATFORM, 130), stalled(failed, PLATFORM, 160)]
        with self.assertRaisesRegex(RouteBlocked, '同一方向再次卡住'):
            self.approach(algorithm='astar')
        self.assertEqual(self.drive.call_count, 2)
        self.assertEqual(self.plans[-1]['blockedWalk'], ((failed, PLATFORM),))

    def test_planar_dijkstra_uses_the_existing_graph_until_stuck_then_requires_correct_height(self):
        failed = (5980, 5550, 1325.97)
        other_floor = (PLATFORM[0], PLATFORM[1], PLATFORM[2] + 30)
        self.samples((110, START), (120, START), (140, failed), (150, failed), (170, other_floor))
        self.drive.side_effect = [stalled(failed, PLATFORM, 130), SimpleNamespace(client_time=160)]
        with patch.object(attack, 'plan_graph_path', return_value=GraphPath([START, PLATFORM])) as graph:
            with self.assertRaisesRegex(RuntimeError, '未确认.*落地'):
                self.approach(planar_arrival=True, algorithm='dijkstra')
        graph.assert_called_once()
        self.assertTrue(self.drive.call_args_list[0].kwargs['planar_arrival'])
        self.assertFalse(self.drive.call_args_list[1].kwargs['planar_arrival'])
        self.assertEqual(len(self.plans), 1)
        self.assertEqual(self.plans[0]['blockedWalk'], ((failed, PLATFORM),))
        self.assertEqual(self.plans[0]['algorithm'], 'dijkstra')

    def test_retries_are_capped_without_a_global_deadline(self):
        first = (5980, 5550, 1325.97)
        second = (5990, 5560, 1325.97)
        third = (6000, 5570, 1325.97)
        self.samples((110, START), (120, START), (140, first), (150, first),
                     (170, second), (180, second))
        self.drive.side_effect = [stalled(first, PLATFORM, 130), stalled(second, PLATFORM, 160),
                                  stalled(third, PLATFORM, 190)]
        with self.assertRaisesRegex(RouteBlocked, '达到.*2.*上限'):
            attack._reach_platform(self.reader, Mock(), frame_at(START), PLATFORM, self.dodge,
                                   SnapshotChanged, self.player, float('inf'), algorithm='astar')
        self.assertEqual(self.drive.call_count, 3)
        self.assertEqual(self.plans[-1]['blockedWalk'], ((first, PLATFORM), (second, PLATFORM)))
