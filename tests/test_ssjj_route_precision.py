"""Headless checks for precision movement and owned key cleanup."""
from itertools import product
import math
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution.ssjj_navigation import (
    Route, RouteBlocked, RouteContext, TurnFeedbackTimeout, follow_navigation_route, follow_route,
)
from macroflow.execution.ssjj_rift_navigation import _corridor_waypoint
from tools import ssjj_challenge_battle as challenge


def state(position=(0, 0, 0), yaw=0, tick=0):
    return SimpleNamespace(map_id=126002, position=tuple(position), yaw=yaw, pitch=0,
                           client_time=tick, dead=False, on_ground=True)


class Movement:
    def __init__(self):
        self.now = 0.0
        self.position = [0.0, 0.0, 0.0]
        self.yaw = 0.0
        self.tick = 0
        self.forward = self.backward = self.crouching = False
        self.inputs = []
        self.reverse_pulses = []
        self.brakes = 0
        self.walk_focus_checks = []

    def snapshot_stable(self):
        return state(self.position, self.yaw, self.tick)

    def require_foreground(self, *, activate=True):
        if self.forward or self.backward:
            self.walk_focus_checks.append(activate)

    def checkpoint(self):
        pass

    def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
        if forward and backward:
            raise AssertionError('opposite movement keys were requested together')
        self.inputs.append((tuple(self.position), forward, crouch, dx))
        self.forward = forward
        self.backward = backward
        self.crouching = crouch
        self.yaw += dx * .2
        if backward:
            self.reverse_pulses.append((tuple(self.position), self.yaw, crouch))

    def brake(self):
        self.brakes += 1
        self.move()

    def wait(self, ms=0):
        step = ms / 1000
        self.now += step
        self.tick += 1
        if self.forward or self.backward:
            distance = (220 if self.crouching else 720) * step
            if self.backward:
                distance = -distance
            angle = math.radians(self.yaw)
            self.position[0] += distance * math.cos(angle)
            self.position[1] += distance * math.sin(angle)

    def log(self, *_args, **_kwargs):
        pass

    def run(self, points, **kwargs):
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: self.now):
            return follow_route(self, Route(126002, points), reader=self, start_index=1, **kwargs)


class InertialMovement(Movement):
    def __init__(self, *, blocked_after_reverse=False, frame_seconds=.035, coast_seconds=.18, crouch_speed=250):
        super().__init__()
        self.speed = self.direction = 0.0
        self.published = super().snapshot_stable()
        self.approach_polls = []
        self.movement_starts = []
        self.release_positions = []
        self.blocked_after_reverse = blocked_after_reverse
        self.frame_seconds = frame_seconds
        self.coast_seconds = coast_seconds
        self.crouch_speed = crouch_speed

    def snapshot_stable(self):
        return self.published

    def move(self, *, forward=False, backward=False, dx=0, crouch=False, slow_walk=False, lease_seconds=.12):
        if (forward or backward) and not (self.forward or self.backward):
            self.movement_starts.append(('S' if backward else 'W', lease_seconds, self.now))
        if (self.forward or self.backward) and not (forward or backward):
            self.release_positions.append(tuple(self.position))
        super().move(forward=forward, backward=backward, dx=dx, crouch=crouch or slow_walk,
                     lease_seconds=lease_seconds)

    def wait(self, ms=0):
        step = ms / 1000
        if (self.forward or self.backward) and self.position[1] < 5:
            self.approach_polls.append(ms)
        if self.blocked_after_reverse and self.reverse_pulses:
            speed = distance = 0.0
        elif self.forward or self.backward:
            self.direction = math.radians(self.yaw + (180 if self.backward else 0))
            limit = self.crouch_speed if self.crouching else 720
            speed = min(limit, self.speed + 5000 * step)
            distance = (self.speed + speed) / 2 * step
        else:
            speed = self.speed * math.exp(-step / self.coast_seconds)
            distance = (self.speed - speed) * self.coast_seconds
        self.speed = speed
        self.position[0] += distance * math.cos(self.direction)
        self.position[1] += distance * math.sin(self.direction)
        self.now += step
        tick = int(self.now / self.frame_seconds)
        if tick != self.tick:
            self.tick = tick
            self.published = super().snapshot_stable()


class OscillatingMovement(InertialMovement):
    """Release frames report alternating overshoots, independent of pulse rounding."""

    def __init__(self, *, blocked_after_reverse=False):
        super().__init__(frame_seconds=.10, blocked_after_reverse=blocked_after_reverse)
        self.release_x = [435] if blocked_after_reverse else [435, 375, 415, 396]

    def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
        releasing = (self.forward or self.backward) and not (forward or backward)
        super().move(forward=forward, backward=backward, dx=dx, crouch=crouch,
                     lease_seconds=lease_seconds)
        if releasing and self.release_x:
            self.position[0] = self.release_x.pop(0)
            self.speed = 0.0


class PrecisionRouteTests(unittest.TestCase):
    def test_dijkstra_advances_through_an_ordinary_node_from_fifty_units(self):
        route = Route(126002, [(0, 0, 0), (45, 0, 0), (450, 0, 0)])
        for required in ((), (1,)):
            with self.subTest(required=required):
                movement = InertialMovement()
                movement._route_sensitivity = .2
                passed = []

                def observe(sample, index):
                    if index == 2 and not passed:
                        passed.append(sample.position[0])
                    return sample, index

                with patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now):
                    follow_navigation_route(
                        movement, route, reader=movement, full_turns=True, continuous_walk=True,
                        planar_arrival=True, planar_arrival_algorithm='dijkstra',
                        follow_corners_in_motion=True, advance_past_corners=True,
                        replan_on_displacement=True, check_rejoin=lambda *_: True,
                        required_indices=required, on_progress=observe)
                if required:
                    self.assertGreater(passed[0], 10)
                else:
                    self.assertEqual(passed[0], 0)

    def test_dijkstra_recovery_can_steer_to_a_nearer_projection_on_the_slope_approach(self):
        start = (5373.63, 7158.12, 968.04)
        points = [(5588.83, 7133.18, 968.04), (5266.78, 7126.57, 951.53)]
        calls = []

        def check_rejoin(position, target):
            calls.append((position, target))
            return target[0] >= 5320

        join = navigation._forward_rejoin(start, points, 1, set(), check_rejoin, projected=True)
        self.assertGreater(len(calls), 1)
        self.assertEqual((join.index, join.points[0]), (1, start))
        self.assertAlmostEqual(join.points[1][0], 5324.24, places=2)

    def test_dijkstra_recovery_uses_a_short_walk_around_a_blocked_straight_connector(self):
        position = (5868.88, 7021.83, 968.04)
        points = [(5989.34, 7093.35, 968.04), (5588.83, 7133.18, 968.04)]
        portal = (5880.72, 7033.67, 970)
        bend = (5857.09, 7047.67, 970)
        detour = lambda start, end: [start, portal, bend, (*end[:2], 970)]
        plan_rejoin = Mock(side_effect=detour)
        blocked = Mock(return_value=False)

        join = navigation._forward_rejoin(position, points, 1, {1}, blocked,
                                           projected=True, plan_rejoin=plan_rejoin)
        self.assertEqual(join.index, 1)
        self.assertEqual(join.points[:3], (position, portal, bend))
        self.assertAlmostEqual(join.points[-1][0], 5737.79, places=2)
        plan_rejoin.assert_called_once_with(position, (*join.points[-1][:2], 968.04))

        for unwalkable in ((portal[0], portal[1], 930), (portal[0], 6800, portal[2])):
            with self.subTest(unwalkable=unwalkable):
                self.assertIsNone(navigation._forward_rejoin(
                    position, points, 1, {1}, blocked, projected=True,
                    plan_rejoin=lambda start, end: [start, unwalkable, end]))

    def test_dijkstra_recovery_tries_the_nearer_projection_when_the_first_detour_is_too_long(self):
        position = (5880, 6980, 968.04)
        points = [(5989.34, 7093.35, 968.04), (5588.83, 7133.18, 968.04)]
        bend = (5880, 7033, 970)
        plan_rejoin = Mock(side_effect=lambda start, end: [
            start, (6140, 6970, 970) if end[0] < 5800 else bend, end,
        ])

        join = navigation._forward_rejoin(position, points, 1, {1}, lambda *_: False,
                                           projected=True, plan_rejoin=plan_rejoin)
        self.assertEqual(plan_rejoin.call_count, 2)
        self.assertEqual(join.points[:2], (position, bend))
        self.assertEqual(join.points[-1], plan_rejoin.call_args.args[1])

    def test_dijkstra_connector_passes_a_crossed_portal_only_with_a_clear_outgoing_leg(self):
        origin = (6040.86, 6015.15, 388.91)
        portal = (6040.86, 5990.76, 390.0)
        bend = (6030.0, 5952.48, 390.0)
        waypoint = (5994.42, 5827.05, 388.91)
        stride = (6040, 5970, 388.91)
        route = Route(126002, [(5482.37, 5819.66, 388.91), waypoint, (6532.44, 5834.83, 388.91)])
        join = navigation._RouteRejoin(1, (origin, portal, bend, waypoint))

        class NextInputObserved(Exception):
            pass

        class ConnectorStride(InertialMovement):
            def __init__(self):
                super().__init__()
                self.position[:] = origin
                self.yaw = -90
                self.published = state(origin, self.yaw)
                self._route_sensitivity = .2
                self.steering_at_stride = None

            def wait(self, ms=0):
                if self.forward and self.tick == 0:
                    self.now += .06
                    self.tick += 1
                    self.position[:] = stride
                    self.published = state(stride, self.yaw, self.tick)
                else:
                    super().wait(ms)

            def move(self, *, dx=0, **options):
                if self.tick == 1 and self.steering_at_stride is None:
                    self.steering_at_stride = dx * self._route_sensitivity
                    raise NextInputObserved()
                super().move(dx=dx, **options)

        for clear in (True, False):
            with self.subTest(clear=clear):
                movement = ConnectorStride()
                check_rejoin = Mock(return_value=clear)
                with (patch.object(navigation, '_forward_rejoin', return_value=join),
                      patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
                      self.assertRaises(NextInputObserved)):
                    follow_navigation_route(
                        movement, route, reader=movement, full_turns=True, continuous_walk=True,
                        planar_arrival=True, planar_arrival_algorithm='dijkstra',
                        follow_corners_in_motion=True, advance_past_corners=True,
                        replan_on_displacement=True, check_rejoin=check_rejoin,
                        required_indices=(1,), corridor_tolerance=150)
                if clear:
                    self.assertLess(abs(movement.steering_at_stride), 50)
                    self.assertEqual(check_rejoin.call_args_list, [call(stride, bend), call(stride, waypoint)])
                else:
                    self.assertGreater(abs(movement.steering_at_stride), 150)
                    check_rejoin.assert_called_once_with(stride, bend)

    def test_zombie_siege_rejoins_the_original_route_without_visiting_the_temporary_point(self):
        # Map 47, 2026-11-18 at 03:25:14. The live run was already steering at this
        # connector when the pose passed east of it, then circled for six seconds.
        before = (5482.37, 5819.66, 388.91)
        waypoint = (5994.42, 5827.05, 388.91)
        goal = (8073.49, 5857.09, 388.91)
        route = Route(47, [before, waypoint, (6532.44, 5834.83, 388.91),
                           (7043.51, 5842.22, 388.91), (7558.99, 5849.66, 388.91), goal])
        position, yaw = (5805.8, 5744.91, 388.91), 114.24
        temporary = (5706.47, 5822.89, 388.91)
        join = navigation._RouteRejoin(1, (position, temporary))

        class LoggedMovement(InertialMovement):
            def __init__(self):
                super().__init__(frame_seconds=.05)
                self.position[:] = position
                self.yaw = yaw
                self._route_sensitivity = -.05937
                self.published = self.pose()

            def pose(self):
                sample = state(self.position, self.yaw, self.tick)
                sample.map_id = 47
                return sample

            def wait(self, ms=0):
                tick = self.tick
                super().wait(ms=ms)
                if self.tick != tick:
                    self.published = self.pose()

            def move(self, *, dx=0, **options):
                self.yaw += dx * self._route_sensitivity
                super().move(dx=0, **options)

        # The mesh allows the short lookahead from this frame. The direct ray to
        # the farther original waypoint is obstructed until closer to the lane.
        def check_rejoin(start, target):
            return target != waypoint or abs(start[1] - waypoint[1]) < 25

        for algorithm, radius in (('dijkstra', 35), ('astar', 50)):
            with self.subTest(algorithm=algorithm):
                movement = LoggedMovement()
                visited = []

                def observe(sample, index):
                    if not visited or index != visited[-1]:
                        visited.append(index)
                    return sample, index

                options = dict(full_turns=True, continuous_walk=True, planar_arrival=True,
                               planar_arrival_algorithm=algorithm, follow_corners_in_motion=True,
                               advance_past_corners=True, replan_on_displacement=True,
                               required_indices=(1, 2, 3, 4), corridor_tolerance=150, on_progress=observe)
                with (patch.object(navigation, '_forward_rejoin', wraps=navigation._forward_rejoin) as make_connector,
                      patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now)):
                    arrived = follow_navigation_route(movement, route, reader=movement,
                                                      check_rejoin=check_rejoin, **options)

                make_connector.assert_not_called()
                self.assertEqual(visited, [1, 2, 3, 4, 5])
                self.assertLess(math.dist(arrived.position[:2], goal[:2]), radius)
                self.assertGreater(min(math.dist(point[:2], temporary[:2]) for point, *_ in movement.inputs), 20)

                # A blocked forward lookahead must replan when the old connector
                # is behind the actor, before any movement toward the old point.
                movement = LoggedMovement()
                with (patch.object(navigation, '_forward_rejoin', side_effect=[join, None]),
                      patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
                      self.assertRaises(navigation.NavigationRouteDisplaced)):
                    follow_navigation_route(movement, route, reader=movement,
                                            check_rejoin=lambda *_: False, **options)
                self.assertEqual(movement.position, list(position))
                self.assertEqual(movement.yaw, yaw)

    def test_zombie_siege_astar_continues_after_a_logged_stride_across_slope_points(self):
        # Map 47, 2026-11-18 at 03:30:57. A new pose landed on the next part of
        # the ramp, past three short waypoints on the same line.
        route = Route(47, [(4980.0, 7087.35, 800.0), (4755.0, 7074.69, 700.0),
                           (4715.0, 7072.43, 675.0), (4635.0, 7067.93, 634.74),
                           (4515.0, 7061.18, 580.0), (4402.5, 7054.85, 518.4)])
        before = (4814.94, 7080.58, 729.91)
        after = (4618.72, 7074.25, 627.68)
        yaw = -176.69

        class NextInputObserved(Exception):
            pass

        class LoggedStride(Movement):
            def __init__(self):
                super().__init__()
                self.position[:] = before
                self.yaw = yaw
                self._route_sensitivity = -.05937
                self.next_turn = None

            def snapshot_stable(self):
                sample = super().snapshot_stable()
                sample.map_id = 47
                return sample

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.forward:
                    self.position[:] = after

            def move(self, *, forward=False, dx=0, **options):
                if self.position == list(after) and (forward or dx):
                    self.next_turn = dx * self._route_sensitivity
                    raise NextInputObserved
                super().move(forward=forward, dx=dx, **options)

        movement = LoggedStride()
        tracked = []

        def observe(sample, index):
            if not tracked or tracked[-1] != index:
                tracked.append(index)
            return sample, index

        # Use follow_route so the test can isolate the logged slope section.
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
              self.assertRaises(NextInputObserved)):
            follow_route(
                movement, route, reader=movement, start_index=1, strict_path=True,
                full_turns=True, continuous_walk=True, pace_steep_descents=False,
                planar_arrival=True, planar_arrival_algorithm='astar', follow_corners_in_motion=True,
                advance_past_corners=True, replan_on_displacement=True, check_rejoin=lambda *_: True,
                corridor_tolerance=150, on_progress=observe)

        self.assertEqual(tracked, [1, 2, 3, 4])
        self.assertLess(abs(movement.next_turn), 15)

    def test_dijkstra_keeps_walking_inside_the_astar_arrival_radius(self):
        goal = (45, 0, 0)
        route = Route(126002, [(0, 0, 0), goal])
        for algorithm in ('astar', 'dijkstra'):
            with self.subTest(algorithm=algorithm):
                movement = InertialMovement()
                with patch('macroflow.execution.ssjj_navigation.time.monotonic',
                           side_effect=lambda: movement.now):
                    arrived = follow_navigation_route(
                        movement, route, reader=movement, planar_arrival=True,
                        planar_arrival_algorithm=algorithm, full_turns=True, continuous_walk=True,
                    )
                if algorithm == 'dijkstra':
                    self.assertTrue(movement.movement_starts)
                    self.assertLess(math.dist(arrived.position[:2], goal[:2]), 35)
                else:
                    self.assertEqual(arrived.position, route.points[0])
                    self.assertFalse(movement.movement_starts)

    def test_automatic_walk_connects_forward_on_the_same_floor_without_stopping(self):
        class OffsetMovement(InertialMovement):
            def __init__(self):
                super().__init__()
                self.pushed = False
                self.messages = []

            def wait(self, ms=0):
                super().wait(ms=ms)
                if not self.pushed and self.forward and self.position[0] > 95:
                    self.pushed = True
                    self.position[1] += 95
                    self.published.position = tuple(self.position)

            def log(self, message, **_kwargs):
                self.messages.append(message)

        route = Route(126002, [(0, 0, 0), (450, 0, 0), (850, 0, 0)])
        movement = OffsetMovement()
        connections = []

        def check(start, target):
            self.assertEqual(start[2], target[2])
            self.assertGreater(target[0], start[0])
            self.assertLess(target[0], 450)
            self.assertEqual(target[1], 0)
            connections.append((start, target))
            return True

        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True,
                check_rejoin=check)

        self.assertTrue(movement.pushed)
        self.assertTrue(connections)
        origins = [start[0] for start, _ in connections]
        self.assertEqual(origins, sorted(set(origins)))
        self.assertEqual(sum('水平转向校准完成' in m for m in movement.messages), 1)
        self.assertFalse(any(x < 600 for x, _, _ in movement.release_positions), movement.release_positions)
        corrections = [dx for (x, _, _), forward, _, dx in movement.inputs if 95 < x < 300 and forward and dx]
        self.assertGreater(len(corrections), 1)
        self.assertLessEqual(max(map(abs, corrections)), 100)
        self.assertLess(math.dist(result.position, route.points[-1]), 50)

    def test_navigation_corridor_tolerance_changes_only_horizontal_deviation(self):
        class OffsetMovement(InertialMovement):
            def __init__(self, height):
                super().__init__()
                self.height = height
                self.pushed = False

            def wait(self, ms=0):
                super().wait(ms=ms)
                if not self.pushed and self.forward and self.published.position[0] > 95:
                    self.pushed = True
                    self.position[1] += 80
                    self.position[2] += self.height
                    self.published.position = tuple(self.position)

        route = Route(126002, [(0, 0, 0), (450, 0, 0), (850, 0, 0)])
        for tolerance, height, checked in ((65, 0, 2), (90, 0, 0), (90, 35, 0)):
            with self.subTest(tolerance=tolerance, height=height):
                movement = OffsetMovement(height)
                check_rejoin = Mock(return_value=True)
                with patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now):
                    options = dict(reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                                   planar_arrival_algorithm='dijkstra', follow_corners_in_motion=True,
                                   advance_past_corners=True, replan_on_displacement=True,
                                   check_rejoin=check_rejoin, corridor_tolerance=tolerance)
                    if height:
                        with self.assertRaises(navigation.NavigationRouteDisplaced):
                            follow_navigation_route(movement, route, **options)
                    else:
                        result = follow_navigation_route(movement, route, **options)
                        self.assertLess(math.dist(result.position, route.points[-1]), 35)
                self.assertTrue(movement.pushed)
                self.assertEqual(check_rejoin.call_count, checked)

    def test_offset_before_the_map_replay_ramp_joins_once_without_releasing_w(self):
        route = Route(126002, [(0, 0, 0), (-452.97, 63.2, 0), (-896.64, 92.87, 0), (-1405.07, 64.39, 0)])

        class OffsetMovement(InertialMovement):
            def __init__(self):
                super().__init__(frame_seconds=.05)
                self.pushed = False
                self._route_sensitivity = .2
                self.yaw = self.published.yaw = math.degrees(math.atan2(63.2, -452.97))

            def wait(self, ms=0):
                super().wait(ms=ms)
                if not self.pushed and self.forward and self.published.position[0] < -230:
                    self.pushed = True
                    self.position[1] -= 90
                    self.published.position = tuple(self.position)

        movement = OffsetMovement()
        check_rejoin = Mock(return_value=True)
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True,
                check_rejoin=check_rejoin)

        self.assertTrue(movement.pushed)
        self.assertEqual(check_rejoin.call_count, 2)
        self.assertFalse(any(x > -1000 for x, _, _ in movement.release_positions), movement.release_positions)
        self.assertLess(math.dist(result.position, route.points[-1]), 50)

    def test_preplanned_start_that_slid_toward_a_required_waypoint_keeps_it(self):
        route = Route(126002, [(0, 0, 0), (230, 0, 0), (460, 0, 0)])
        movement = InertialMovement()
        movement.position[:2] = (100, 38)
        movement.published.position = tuple(movement.position)
        movement._route_sensitivity = .2
        connections = []
        completed = []

        def check(start, target):
            connections.append((start, target))
            return True

        def observe(sample, index):
            completed.append(index)
            return sample, index

        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True,
                check_rejoin=check, required_indices={1}, on_progress=observe)
        self.assertEqual(connections, [((100, 38, 0.0), (200, 0, 0))])
        self.assertEqual(list(dict.fromkeys(completed)), [1, 2])
        self.assertLess(math.dist(result.position, route.points[-1]), 50)

    def test_automatic_walk_slows_before_the_map_replay_hairpin(self):
        movement = InertialMovement(frame_seconds=.1)
        movement._route_sensitivity = .2
        movement.yaw = 73.08
        movement.published.yaw = movement.yaw
        route = Route(126002, [(0, 0, 0), (20.6253, 67.7849, 0), (23.6047, -148.4069, 0),
                              (-420, -150, 0)])
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True,
                check_rejoin=lambda *_: True)
        turn_at = next(i for i, (_, _, _, dx) in enumerate(movement.inputs) if abs(dx) >= 600)
        before_turn = movement.inputs[:turn_at]
        self.assertTrue(any(forward and slow for _, forward, slow, _ in before_turn))
        self.assertLess(math.dist(result.position, route.points[-1]), 50)

    def test_automatic_walk_steers_through_a_required_turn_without_releasing_w(self):
        movement = InertialMovement(frame_seconds=.05)
        movement._route_sensitivity = .2
        movement.yaw = movement.published.yaw = 90
        route = Route(126002, [(0, 0, 0), (0, 440, 0), (-400, 480, 0), (-720, 480, 0)])

        with (patch.object(movement, 'move', wraps=movement.move) as move,
              patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now)):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True,
                planar_arrival=True, planar_arrival_algorithm='dijkstra', follow_corners_in_motion=True,
                advance_past_corners=True, replan_on_displacement=True, check_rejoin=lambda *_: True,
                required_indices=(1,))

        inputs = [request.kwargs for request in move.call_args_list]
        self.assertTrue(any(request.get('forward')
                            and request.get('lease_seconds') == navigation._CONTINUOUS_FORWARD_LEASE
                            for request in inputs))
        sharp_turn = next(request for request in inputs
                          if abs(request.get('dx', 0) * .2) >= navigation._NAVIGATION_SHARP_TURN)
        self.assertTrue(sharp_turn['forward'])
        self.assertFalse(sharp_turn['backward'])
        self.assertTrue(sharp_turn.get('slow_walk'))
        self.assertLessEqual(sharp_turn['lease_seconds'], navigation._CONTINUOUS_FORWARD_LEASE)
        self.assertFalse(any(x > route.points[-2][0] for x, _, _ in movement.release_positions),
                         movement.release_positions)
        self.assertLess(math.dist(result.position, route.points[-1]), 35)

    def test_automatic_walk_keeps_w_while_live_ramp_height_differs_from_the_planned_line(self):
        class RampMovement(InertialMovement):
            def __init__(self, fall):
                super().__init__(frame_seconds=.05)
                self._route_sensitivity = .2
                self.position[2] = 90.0
                self.published.position = tuple(self.position)
                self.fall = fall

            def wait(self, ms=0):
                tick = self.tick
                super().wait(ms)
                if self.tick != tick:
                    x = self.position[0]
                    # The platform stays level through the first half of the
                    # portal before the actual collision slope descends.
                    self.position[2] = (15.0 if self.fall and x > 95 else
                                        min(90.0, max(0.0, (440 - x) * .48)))
                    self.published.position = tuple(self.position)

        route = Route(126002, [(0, 0, 90), (440, 0, 0), (900, 0, 0)])
        for fall in (False, True):
            with self.subTest(fall=fall):
                movement = RampMovement(fall)
                check_rejoin = Mock(return_value=False)

                def follow():
                    with patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now):
                        return follow_navigation_route(
                            movement, route, reader=movement, full_turns=True, continuous_walk=True,
                            planar_arrival=True, planar_arrival_algorithm='dijkstra',
                            follow_corners_in_motion=True, advance_past_corners=True,
                            replan_on_displacement=True, pace_steep_descents=False,
                            required_indices=(1,), check_rejoin=check_rejoin)

                if fall:
                    with self.assertRaises(navigation.NavigationRouteDisplaced):
                        follow()
                    self.assertFalse(movement.forward)
                else:
                    result = follow()
                    check_rejoin.assert_not_called()
                    self.assertFalse(any(x <= 440 for x, _, _ in movement.release_positions),
                                     movement.release_positions)
                    self.assertLess(math.dist(result.position, route.points[-1]), 35)

    def test_automatic_walk_reports_a_grounded_forward_stall_for_replanning(self):
        class BlockedMovement(InertialMovement):
            def wait(self, ms=0):
                position = self.position[:]
                super().wait(ms=ms)
                self.position = position
                self.published.position = tuple(position)

        movement = BlockedMovement()
        movement._route_sensitivity = .2
        route = Route(126002, [(0, 0, 0), (450, 0, 0), (850, 0, 0)])
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            with self.assertRaises(navigation.WalkStalled):
                follow_navigation_route(
                    movement, route, reader=movement, progress_timeout=.3, full_turns=True,
                    continuous_walk=True, planar_arrival=True, replan_on_displacement=True,
                    check_rejoin=lambda *_: True)
        self.assertFalse(movement.forward)

    def test_automatic_walk_keeps_its_calibration_after_failed_turn_feedback(self):
        class BadTurn(InertialMovement):
            def move(self, *, dx=0, **kwargs):
                previous = self.yaw
                super().move(dx=dx, **kwargs)
                if dx and self.bad_feedback is not None:
                    self.yaw = previous + self.bad_feedback

        route = Route(126002, [(0, 0, 0), (500, 0, 0)])
        for yaw, feedback, reason in ((3.1, 0, '未读到朝向变化'), (90, .4, '未到达目标角度')):
            with self.subTest(feedback=feedback):
                movement = BadTurn()
                movement._route_sensitivity = .2
                movement.yaw = movement.published.yaw = yaw
                movement.bad_feedback = feedback

                def follow():
                    return follow_navigation_route(
                        movement, route, reader=movement, full_turns=True, continuous_walk=True,
                        planar_arrival=True, replan_on_displacement=True, check_rejoin=lambda *_: True)

                with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
                    with self.assertRaisesRegex(TurnFeedbackTimeout, reason):
                        follow()
                    self.assertEqual(movement._route_sensitivity, .2)
                    movement.bad_feedback = None
                    result = follow()
                self.assertLess(math.dist(result.position, route.points[-1]), 50)

    def test_automatic_walk_releases_input_on_a_fresh_grounded_displacement(self):
        class DisplacedMovement(InertialMovement):
            def __init__(self, offset):
                super().__init__()
                self.offset = offset
                self.displaced_at = None

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.displaced_at is None and self.forward and self.published.position[0] > 80:
                    self.displaced_at = self.tick
                    self.position = [a + b for a, b in zip(self.position, self.offset)]
                    self.published.position = tuple(self.position)
                    self.published.on_ground = False

        route = Route(126002, [(0, 0, 0), (300, 0, 0), (600, 0, 0)])
        for offset, expect_query in (((0, 100, 0), True), ((0, 0, -40), False), ((-300, 0, 0), False)):
            with self.subTest(offset=offset):
                movement = DisplacedMovement(offset)
                check_rejoin = Mock(return_value=False)
                with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
                    with self.assertRaisesRegex(RuntimeError, '偏离导航路线') as raised:
                        follow_navigation_route(
                            movement, route, reader=movement, full_turns=True, continuous_walk=True,
                            planar_arrival=True, replan_on_displacement=True, check_rejoin=check_rejoin)

                self.assertIsInstance(raised.exception, navigation.NavigationRouteDisplaced)
                self.assertEqual(raised.exception.client_time, movement.displaced_at + 1)
                self.assertEqual(check_rejoin.called, expect_query)
                self.assertFalse(movement.forward or movement.backward)

    def test_automatic_walk_distinguishes_delayed_turn_coast_from_a_push(self):
        class DelayedTurn(InertialMovement):
            def __init__(self, pushed):
                super().__init__(frame_seconds=.1)
                self._route_sensitivity = .2
                self.pending_turn = None
                self.x_before_turn = None
                self.pushed = pushed
                self.pushed_at = None

            def move(self, *, dx=0, **kwargs):
                super().move(**kwargs)
                if dx:
                    self.pending_turn = self.now + .16, dx

            def wait(self, ms=0):
                super().wait(ms=ms)
                x, y, z = self.published.position
                if self.pushed and self.pushed_at is None and x > 410 and y > 90:
                    self.pushed_at = self.tick
                    self.position[0] += 80
                    self.published.position = (x + 80, y, z)
                if self.pending_turn and self.now >= self.pending_turn[0]:
                    if self.x_before_turn is None:
                        self.x_before_turn = self.published.position[0]
                    self.yaw += self.pending_turn[1] * .2
                    self.pending_turn = None

        route = Route(126002, [(0, 0, 0), (300, 0, 0), (300, 300, 0)])

        def walk(movement):
            with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
                return follow_navigation_route(
                    movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                    follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True)

        coasting = DelayedTurn(pushed=False)
        result = walk(coasting)
        self.assertGreater(coasting.x_before_turn, 365)
        self.assertLess(math.dist(result.position, route.points[-1]), 50)
        self.assertFalse(coasting.forward or coasting.backward)

        pushed = DelayedTurn(pushed=True)
        with self.assertRaises(navigation.NavigationRouteDisplaced) as raised:
            walk(pushed)
        self.assertEqual(raised.exception.client_time, pushed.pushed_at)
        self.assertFalse(pushed.forward or pushed.backward)

    def test_automatic_route_advances_with_xy_under_fifty_across_floors_and_ignores_heading(self):
        movement = Movement()
        movement.yaw = 180
        movement._route_sensitivity = .2
        points = [(0, 0, 0), (49, 0, 150), (0, 49, 250)]
        passed = []

        def observe(sample, index):
            passed.append(index)
            return sample, index

        result = movement.run(points, strict_path=True, planar_arrival=True, on_progress=observe)

        self.assertEqual(result.position, (0, 0, 0))
        self.assertEqual(passed, [1, 2])
        self.assertTrue(all(not forward and not dx for _, forward, _, dx in movement.inputs))

    def test_automatic_point_at_exactly_fifty_requires_movement(self):
        movement = Movement()
        movement._route_sensitivity = .2

        result = movement.run([(0, 0, 0), (50, 0, 100)], strict_path=True, planar_arrival=True)

        self.assertGreater(result.position[0], 0)
        self.assertLess(math.dist(result.position[:2], (50, 0)), 50)
        self.assertFalse(movement.forward)

    def test_slow_walk_holds_w_with_caps_only_at_the_final_point(self):
        class SlowWalk(Movement):
            def __init__(self):
                super().__init__()
                self.walk_modes = []

            def move(self, *, forward=False, slow_walk=False, lease_seconds=.12, **kwargs):
                self.walk_modes.append((self.position[0], forward, slow_walk, lease_seconds))
                super().move(forward=forward, crouch=slow_walk, lease_seconds=lease_seconds, **kwargs)

        movement = SlowWalk()
        route = Route(126002, [(0, 0, 0), (300, 0, 0), (600, 0, 0), (950, 0, 0)])
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            follow_navigation_route(movement, route, reader=movement, full_turns=True, continuous_walk=True,
                                    pace_steep_descents=False, follow_corners_in_motion=True,
                                    advance_past_corners=True, required_indices=(2,))

        modes = movement.walk_modes
        self.assertTrue(any(250 < x < 315 and forward and not slow for x, forward, slow, _ in modes))
        self.assertTrue(any(495 < x < 585 and forward and not slow for x, forward, slow, _ in modes))
        self.assertTrue(any(845 < x < 930 and slow for x, _, slow, _ in modes))
        self.assertTrue(all(x >= 830 for x, _, slow, _ in modes if slow))
        self.assertTrue(all(forward and lease >= .12 for _, forward, slow, lease in modes if slow))
        final_leg = [(forward, slow) for x, forward, slow, _ in modes if 850 < x < 930]
        self.assertEqual(set(final_leg), {(True, True)})
        self.assertEqual(modes[-1][1:3], (False, False))

    def test_slow_walk_settles_at_the_goal_with_inertia_and_delayed_frames(self):
        route = Route(126002, [(0, 0, 0), (950, 0, 0)])
        for period, coast, tolerance in product((.035, .1), (.18, .243), (12, 20)):
            with self.subTest(period=period, coast=coast, tolerance=tolerance):
                movement = InertialMovement(frame_seconds=period, coast_seconds=coast)
                with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
                    result = follow_navigation_route(
                        movement, route, reader=movement, full_turns=True, continuous_walk=True,
                        pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                        terminal_tolerance=tolerance)

                self.assertLessEqual(math.dist(result.position, route.points[-1]), tolerance)
                self.assertTrue(any(slow for _, _, slow, _ in movement.inputs))
                self.assertLessEqual(len(movement.movement_starts), 3)
                self.assertTrue(all(key == 'W' and lease >= .12 for key, lease, _ in movement.movement_starts))
                self.assertFalse(movement.forward or movement.backward)
                movement.wait(ms=1500)
                self.assertLessEqual(math.dist(movement.position, route.points[-1]), tolerance)

    def test_terminal_correction_keeps_slow_walk_after_sliding_outside_entry_distance(self):
        class SlidingApproach(Movement):
            def __init__(self):
                super().__init__()
                self.walk_modes = []
                self.slid = False

            def move(self, *, forward=False, slow_walk=False, **kwargs):
                self.walk_modes.append((forward, slow_walk))
                super().move(forward=forward, crouch=slow_walk, **kwargs)

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.crouching and not self.slid:
                    # The live trace overshot the goal, then slid 188.5 units away.
                    self.position[0] = 950 + 188.5
                    self.slid = True

        movement = SlidingApproach()
        route = Route(126002, [(0, 0, 0), (950, 0, 0)])
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True,
                pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                replan_on_displacement=True)

        self.assertTrue(movement.slid)
        entered = movement.walk_modes.index((True, True))
        self.assertTrue(any(forward for forward, _ in movement.walk_modes[entered + 1:]))
        self.assertTrue(all(slow for forward, slow in movement.walk_modes[entered:] if forward))
        self.assertLessEqual(math.dist(result.position, route.points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

        movement.walk_modes.clear()
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            follow_navigation_route(
                movement, Route(126002, [(950, 0, 0), (1900, 0, 0)]), reader=movement,
                full_turns=True, continuous_walk=True, pace_steep_descents=False,
                follow_corners_in_motion=True, advance_past_corners=True)
        first_forward = next(slow for forward, slow in movement.walk_modes if forward)
        self.assertFalse(first_forward)

    def test_slow_walk_presses_caps_before_starting_w(self):
        with patch('macroflow.input.wininput.send_key') as send, patch.object(RouteContext, '_watch'):
            player = Mock(paused=False, stop_event=Event(), _held_keys=set())
            reader = Mock(snapshot_stable=Mock(return_value=state()))
            context = RouteContext(player, reader, 126002)
            try:
                context.move(forward=True, slow_walk=True)
                self.assertEqual(send.call_args_list, [call(20, True), call(87, True)])
                self.assertEqual(player._held_keys, {20, 87})
            finally:
                context.close()
        self.assertEqual(send.call_args_list[2:], [call(87, False), call(20, False)])
        self.assertFalse(player._held_keys)

    def test_slow_walk_releases_owned_keys_when_caps_or_w_press_fails(self):
        for failed_key in (20, 87):
            with self.subTest(failed_key=failed_key), patch.object(RouteContext, '_watch'):
                def send(vk, down):
                    if vk == failed_key and down:
                        raise RuntimeError('input rejected')

                player = Mock(paused=False, stop_event=Event(), _held_keys=set())
                reader = Mock(snapshot_stable=Mock(return_value=state()))
                context = RouteContext(player, reader, 126002)
                with patch('macroflow.input.wininput.send_key', side_effect=send) as keys:
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'input rejected'):
                            context.move(forward=True, slow_walk=True)
                        self.assertFalse(context.forward or context.backward)
                        self.assertFalse(player._held_keys)
                    finally:
                        context.close()
                expected = [call(20, True), call(20, False)] if failed_key == 20 else [
                    call(20, True), call(87, True), call(87, False), call(20, False)]
                self.assertEqual(keys.call_args_list, expected)

    def test_short_slow_walk_from_rest_coasts_inside_the_goal_on_late_frames(self):
        route = Route(126002, [(0, 0, 0), (40, 0, 0)])
        for coast in (.18, .243):
            with self.subTest(coast=coast):
                movement = InertialMovement(frame_seconds=.1, coast_seconds=coast)
                with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
                    result = follow_navigation_route(
                        movement, route, reader=movement, full_turns=True, continuous_walk=True,
                        pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                        terminal_tolerance=12)

                self.assertLessEqual(math.dist(result.position, route.points[-1]), 12)
                self.assertTrue(all(slow for _, forward, slow, _ in movement.inputs if forward))
                self.assertEqual(len(movement.movement_starts), 1)
                self.assertFalse(movement.forward or movement.backward)
                movement.wait(ms=1500)
                self.assertLessEqual(math.dist(movement.position, route.points[-1]), 12)

    def test_slow_walk_owned_inputs_release_on_pause_focus_loss_and_stop(self):
        for interruption in ('pause', 'focus', 'stop'):
            with self.subTest(interruption=interruption), patch('macroflow.input.wininput.send_key') as send:
                player = Mock(paused=False, stop_event=Event(), _held_keys=set())
                reader = Mock(snapshot_stable=Mock(return_value=state()))
                with patch.object(RouteContext, '_watch'):
                    context = RouteContext(player, reader, 126002)
                self.addCleanup(context.close)
                context.move(forward=True)
                context.move(forward=True, slow_walk=True)
                context.move(forward=True, slow_walk=True)
                self.assertEqual(send.call_args_list, [call(87, True), call(20, True)])
                self.assertEqual(player._held_keys, {87, 20})

                if interruption == 'pause':
                    player.paused = True
                    context.checkpoint()
                elif interruption == 'focus':
                    focus_lost = RuntimeError('focus lost')
                    reader.require_foreground.side_effect = focus_lost
                    with self.assertRaises(RuntimeError) as stopped:
                        context.move(forward=True, slow_walk=True)
                    self.assertIs(stopped.exception, focus_lost)
                else:
                    player.stop_event.set()
                    with self.assertRaises(PlaybackStopped):
                        context.checkpoint()
                self.assertCountEqual(send.call_args_list[2:], [call(87, False), call(20, False)])
                self.assertEqual(player._held_keys, set())

    def test_rift_travel_turns_at_a_corner_without_releasing_movement(self):
        points = [(0, 0, 0), (400, 0, 0), (400, 500, 0)]

        def check(sample, index):
            return sample, _corridor_waypoint(points, index, sample.position, grounded=True)

        for shortcut_clear in (True, False):
            with self.subTest(shortcut_clear=shortcut_clear):
                movement = InertialMovement(frame_seconds=.035, coast_seconds=.18)
                movement._route_sensitivity = .2
                movement.single_frame_turns = True
                result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                                      on_progress=check, check_shortcut=lambda start, end: shortcut_clear)

                turn = next((position, forward) for position, forward, _, dx in movement.inputs if dx > 200)
                self.assertTrue(turn[1], 'turn and W must be sent together')
                self.assertLessEqual(math.dist(turn[0], points[1]), 35 if shortcut_clear else 12)
                self.assertTrue(movement.release_positions)
                self.assertGreater(movement.release_positions[0][1], 200)
                self.assertLessEqual(math.dist(result.position, points[-1]), 20)
                self.assertFalse(movement.forward or movement.backward)

    def test_rift_travel_corrects_again_on_the_first_fresh_turn_feedback(self):
        class Displaced(Movement):
            _route_sensitivity = .2
            single_frame_turns = True

            def __init__(self):
                super().__init__()
                self.turns = []

            def move(self, *, forward=False, dx=0, **kwargs):
                if dx:
                    self.turns.append((self.now, forward))
                super().move(forward=forward, dx=dx, **kwargs)

        movement = Displaced()
        pushes = 0

        def check(sample, index):
            nonlocal pushes
            if pushes == 0 and sample.position[0] >= 100:
                movement.position[1], movement.yaw = 45, 40
                pushes += 1
            elif pushes == 1 and movement.turns:
                movement.position[1] = -45
                pushes += 1
            return movement.snapshot_stable(), index

        points = [(0, 0, 0), (800, 0, 0)]
        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True, on_progress=check)

        first, second = movement.turns[:2]
        self.assertTrue(first[1] and second[1])
        self.assertAlmostEqual(second[0] - first[0], .01)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_challenge_turns_in_motion_when_a_stride_passes_within_the_waypoint(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 600, 0)]
        movement = InertialMovement(frame_seconds=.066, coast_seconds=.18)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True)

        turn = next((position, forward) for position, forward, _, dx in movement.inputs if dx > 200)
        self.assertTrue(turn[1])
        self.assertLessEqual(math.dist(turn[0], points[1]), 24)
        self.assertGreater(movement.release_positions[0][1], 300)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_challenge_keeps_w_for_the_turn_into_a_short_terminal_leg(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 55, 0)]
        movement = InertialMovement(frame_seconds=.035, coast_seconds=.18)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True)

        turn = next((position, forward) for position, forward, _, dx in movement.inputs if dx > 200)
        self.assertTrue(turn[1])
        self.assertGreater(movement.release_positions[0][1], 5)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_logged_map_47_bevel_slows_the_approach_and_carries_w_into_the_exit(self):
        # Map 47 placed the two corners only 42 units apart at the bottom of the ramp.
        points = [(4389.33, 4517.01, 390), (4170, 4506.76, 390), (4140, 4536.76, 390),
                  (4140, 4626.76, 390), (4558.03, 5345.19, 390)]
        movement = InertialMovement(frame_seconds=.08)
        movement.position[:] = points[0]
        movement.yaw = -175.44
        movement.published = state(movement.position, movement.yaw)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              planar_arrival=True, planar_arrival_algorithm='astar',
                              pace_steep_descents=False, follow_corners_in_motion=True,
                              advance_past_corners=True, check_rejoin=lambda *_: True)

        self.assertTrue(any(x > 4260 and forward and slow for (x, _, _), forward, slow, _ in movement.inputs))
        self.assertGreater(movement.release_positions[0][1], 4626.76)
        self.assertLess(math.dist(result.position, points[-1]), 50)

    def test_challenge_cruise_keeps_w_between_delayed_frames(self):
        class SlowCruise(InertialMovement):
            _route_sensitivity = .2
            single_frame_turns = True

            def wait(self, ms=0):
                if self.position[0] >= 650:
                    self.frame_seconds = .035
                super().wait(ms=ms)

        movement = SlowCruise(frame_seconds=.16)
        points = [(0, 0, 0), (400, 0, 0), (1100, 0, 0)]
        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True)

        self.assertGreater(movement.release_positions[0][0], 800)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_challenge_corrects_a_settled_partial_turn_without_releasing_w(self):
        class PartialTurn(InertialMovement):
            _route_sensitivity = .2
            single_frame_turns = True

            def __init__(self):
                super().__init__(frame_seconds=.035)
                self.turns = []

            def move(self, *, dx=0, forward=False, **kwargs):
                super().move(dx=dx, forward=forward, **kwargs)
                if dx and forward:
                    if not self.turns:
                        self.yaw -= dx * .08
                    self.turns.append((self.now, dx))

        movement = PartialTurn()
        points = [(0, 0, 0), (410, 0, 0), (410, 950, 0)]
        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True)

        first, correction = movement.turns[:2]
        self.assertLess(abs(correction[1]), abs(first[1]))
        self.assertGreaterEqual(correction[0] - first[0], .05)
        self.assertLess(correction[0] - first[0], .5)
        self.assertGreater(movement.release_positions[0][1], 500)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_challenge_cruise_does_not_extend_the_lease_on_frozen_telemetry(self):
        class Frozen(Movement):
            _route_sensitivity = .2
            frozen = state()

            def __init__(self):
                super().__init__()
                self.leases = []
                self.released_at = None

            def snapshot_stable(self):
                return self.frozen

            def move(self, *, forward=False, lease_seconds=.12, **kwargs):
                if forward:
                    self.leases.append(lease_seconds)
                elif self.forward:
                    self.released_at = self.now
                super().move(forward=forward, lease_seconds=lease_seconds, **kwargs)

        movement = Frozen()
        with self.assertRaisesRegex(RuntimeError, '快照未更新'):
            movement.run([(0, 0, 0), (800, 0, 0)], strict_path=True, full_turns=True, continuous_walk=True,
                         pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True)

        self.assertEqual(len(movement.leases), 1)
        self.assertLessEqual(movement.leases[0], .24)
        self.assertAlmostEqual(movement.released_at, movement.leases[0], delta=.011)
        self.assertFalse(movement.forward)

    def test_challenge_does_not_reverse_at_a_passed_downhill_vertex(self):
        points = [
            (4980, 7087.35, 800),
            (4755, 7074.69, 700),
            (4715, 7072.44, 675),
            (4635, 7067.93, 634.74),
            (4515, 7061.18, 580),
        ]
        observed = (4664.93, 7072.98, 661.97)
        self.assertFalse(navigation.navigation_arrived(observed, points[2]))
        self.assertTrue(navigation.navigation_arrived(observed, points[3]))

        class NextInputObserved(Exception):
            pass

        class DescentFrame(InertialMovement):
            def __init__(self, position, on_ground):
                super().__init__()
                self.position[:] = (4800, 7077.22, 719.4)
                self.yaw = -176.78
                self.published = state(self.position, self.yaw, self.tick)
                self._route_sensitivity = .2
                self.single_frame_turns = True
                self.stride = position
                self.landed = on_ground
                self.recorded = False

            def snapshot_stable(self):
                sample = super().snapshot_stable()
                sample.map_id = 47
                return sample

            def wait(self, ms=0):
                if self.recorded:
                    raise NextInputObserved()
                if self.forward:
                    self.recorded = True
                    self.now += .10
                    self.tick += 1
                    self.position[:] = self.stride
                    self.yaw = -172.01
                    self.published = state(self.position, self.yaw, self.tick)
                    self.published.on_ground = self.landed
                else:
                    super().wait(ms)

        cases = (
            ('adjacent slope', observed, True, (), points, True, 4),
            ('required waypoint', observed, True, {2}, points, True, 2),
            ('wrong floor', (4664.93, 7072.98, 695), True, (), points, True, 2),
            ('outside outgoing corridor', (4664.93, 7150, 661.97), True, (), points, False, 2),
            ('airborne', observed, False, (), points, True, 2),
            ('sharp turn', observed, True, (), [*points[:3], (4640, 7160, 634.74), points[-1]], False, 2),
        )
        for label, position, on_ground, required, route_points, check_displacement, expected in cases:
            with self.subTest(label=label):
                movement = DescentFrame(position, on_ground)
                indices = []

                def progress(sample, index):
                    if sample.position == position:
                        indices.append(index)
                    return sample, index

                with (patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
                      self.assertRaises(NextInputObserved)):
                    follow_navigation_route(
                        movement, Route(47, route_points), reader=movement, planar_arrival=True,
                        full_turns=True, continuous_walk=True, pace_steep_descents=False,
                        follow_corners_in_motion=True, advance_past_corners=True,
                        required_indices=required, on_progress=progress,
                        replan_on_displacement=check_displacement,
                    )

                self.assertEqual(indices[-1], expected)
                turns = [abs(dx * .2) for at, _, _, dx in movement.inputs if at == position]
                if label == 'adjacent slope':
                    self.assertLess(max(turns), 90)
                elif label in ('required waypoint', 'wrong floor'):
                    self.assertGreater(max(turns), 160)

    def test_challenge_does_not_skip_a_required_corner_after_a_wide_stride(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 600, 0)]
        movement = InertialMovement(frame_seconds=.1, coast_seconds=.18)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                              required_indices={1})

        self.assertEqual(movement.release_positions[0][1], 0)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_challenge_retargets_from_a_drifted_position_without_releasing_w(self):
        routes = (
            ([(0, 0, 0), (200, 0, 0), (410, 0, 0), (410, 600, 0)], -20),
            ([(0, 0, 0), (300, 0, 0), (410, 0, 0), (410, 600, 0)], 20),
        )

        class Displaced(InertialMovement):
            _route_sensitivity = .2
            single_frame_turns = True
            displaced = False

            def snapshot_stable(self):
                frame = super().snapshot_stable()
                if not self.displaced and frame.position[0] >= 360:
                    self.displaced = True
                    self.position[1] = drift
                    self.published = state(self.position, self.yaw, self.tick)
                    self.crossed = self.published.position
                    return self.published
                return frame

        for points, drift in routes:
            with self.subTest(points=points, drift=drift):
                movement = Displaced(frame_seconds=.1)
                battle = challenge.ChallengeBattle()
                session = battle._session = Mock(reader=movement, nearby_frame=Mock(return_value=None))
                session.player.side_effect = lambda: movement.snapshot_stable()
                start = movement.snapshot_stable()
                movement.wait(100)

                with (patch.object(challenge, 'MAP_ID', start.map_id),
                      patch.object(challenge, '_ChallengeRouteContext', return_value=movement),
                      patch.object(movement, 'close', create=True),
                      patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now)):
                    battle._follow_segment(session, start, Route(start.map_id, points), points[-1])

                position, forward, _, turn = next(item for item in movement.inputs if abs(item[3]) > 200)
                self.assertEqual(position, movement.crossed)
                self.assertTrue(forward)
                expected = math.degrees(math.atan2(points[-1][1] - drift, points[-1][0] - position[0]))
                self.assertAlmostEqual(turn * .2, expected, delta=1)
                self.assertGreater(movement.release_positions[0][1], 300)
                self.assertLess(math.dist(movement.snapshot_stable().position[:2], points[-1][:2]), 50)

    def test_mojin_rejects_airborne_and_off_level_crossings(self):
        class Crossing(InertialMovement):
            _route_sensitivity = .2
            single_frame_turns = True
            waypoint_height_tolerance = 12
            crossing_at = None

            def snapshot_stable(self):
                frame = super().snapshot_stable()
                if frame.position[0] >= 375 and self.crossing_at is None:
                    self.crossing_at = self.now
                if self.crossing_at is not None and self.now - self.crossing_at < .14:
                    frame = state((*frame.position[:2], height), frame.yaw, frame.client_time)
                    frame.on_ground = grounded
                return frame

        for height, grounded in ((20, True), (0, False)):
            with self.subTest(height=height, grounded=grounded):
                movement = Crossing(frame_seconds=.035)
                points = [(0, 0, 0), (410, 0, 0), (410, 600, 0)]
                samples = []

                def progress(sample, index):
                    if sample.position[0] >= points[1][0]:
                        samples.append((sample.position[2], sample.on_ground, index))
                    return sample, index

                result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                                      pace_steep_descents=False, follow_corners_in_motion=True,
                                      advance_past_corners=True, on_progress=progress)
                invalid_indices = [index for z, on_ground, index in samples if (z, on_ground) == (height, grounded)]
                self.assertEqual(set(invalid_indices), {1})
                self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_mojin_turns_on_the_first_grounded_frame_that_reaches_the_corner(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 600, 0)]
        movement = InertialMovement(frame_seconds=.035)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                              terminal_tolerance=12)

        position, forward, _, turn = next(item for item in movement.inputs if abs(item[3]) > 200)
        self.assertLessEqual(math.dist(position, points[1]), 12)
        self.assertTrue(forward)
        self.assertAlmostEqual(turn * .2, math.degrees(math.atan2(600, 410 - position[0])), delta=1)
        self.assertGreater(movement.release_positions[0][1], 300)
        self.assertLessEqual(math.dist(result.position[:2], points[-1][:2]), 12)

    def test_mojin_turns_up_the_short_next_leg_on_the_first_frame_past_the_corner(self):
        points = [(0, 0, 0), (410, 0, 0), (410, 42, 15)]
        movement = InertialMovement(frame_seconds=.1)
        movement._route_sensitivity = .2
        movement.single_frame_turns = True

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                              terminal_tolerance=12)

        position, forward, _, turn = next(item for item in movement.inputs if abs(item[3]) > 200)
        self.assertGreater(position[0] - points[1][0], 36)
        self.assertLessEqual(position[0] - points[1][0], 72)
        self.assertTrue(forward)
        self.assertAlmostEqual(turn * .2, math.degrees(math.atan2(42, 410 - position[0])), delta=1)
        self.assertGreater(movement.release_positions[0][1], 0)
        self.assertLessEqual(math.dist(result.position[:2], points[-1][:2]), 12)

    def test_mojin_advances_a_reached_corner_while_old_turn_feedback_is_pending(self):
        class DelayedTurn(Movement):
            _route_sensitivity = .2
            single_frame_turns = True
            pending = None

            def __init__(self):
                super().__init__()
                self.turns = []

            def move(self, *, dx=0, **kwargs):
                if dx:
                    if self.pending is not None:
                        raise AssertionError('a second turn was sent while the first was pending')
                    self.pending = (self.now + .15, dx * .2)
                    self.turns.append((tuple(self.position), self.yaw + dx * .2, kwargs.get('forward')))
                super().move(**kwargs)

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.pending is not None and self.now >= self.pending[0]:
                    self.yaw += self.pending[1]
                    self.pending = None

        points = [(0, 0, 0), (410, 0, 0), (410, 600, 0)]
        movement = DelayedTurn()
        first_reached = first_advanced = None
        nudged = False

        def progress(sample, index):
            nonlocal first_reached, first_advanced, nudged
            if index == 1 and sample.position[0] >= 350 and not nudged:
                movement.yaw = 10
                sample = movement.snapshot_stable()
                nudged = True
            if index == 1 and first_reached is None and math.dist(sample.position, points[1]) <= 12:
                self.assertIsNotNone(movement.pending)
                first_reached = sample.client_time
            if index == 2 and first_advanced is None:
                first_advanced = sample.client_time
            return sample, index

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
                              terminal_tolerance=12, on_progress=progress)

        self.assertIsNotNone(first_reached)
        self.assertEqual(first_advanced, first_reached)
        position, heading, forward = movement.turns[1]
        self.assertTrue(forward)
        self.assertAlmostEqual(heading, math.degrees(math.atan2(600 - position[1], 410 - position[0])), delta=1)
        self.assertLessEqual(math.dist(result.position, points[-1]), 12)

    def test_rift_travel_reaches_tight_corner_without_a_shortcut_on_slow_telemetry(self):
        points = [(0, 0, 0), (400, 0, 0), (400, 500, 0)]
        for period, coast in product((.066, .1, .12), (.18, .243)):
            with self.subTest(period=period, coast=coast):
                movement = InertialMovement(frame_seconds=period, coast_seconds=coast)
                movement._route_sensitivity = .2
                movement.single_frame_turns = True
                positions = {}

                def check(sample, index):
                    positions.setdefault(index, sample.position)
                    return sample, _corridor_waypoint(points, index, sample.position, grounded=True)

                result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                                      on_progress=check, check_shortcut=lambda start, end: False)

                self.assertLessEqual(math.dist(positions[2], points[1]), 12)
                self.assertLessEqual(math.dist(result.position, points[-1]), 20)
                self.assertFalse(movement.forward or movement.backward)

    def test_rift_uses_a_checked_shortcut_from_within_the_wider_arrival_margin(self):
        movement = Movement()
        movement.position[0] = 75
        checked = []

        def clear(start, end):
            checked.append((start, end))
            return True

        movement.run([(0, 0, 0), (100, 0, 0), (240, 0, 0), (500, 0, 0)],
                     strict_path=True, full_turns=True, check_shortcut=clear)
        self.assertEqual(checked[0], ((75, 0, 0), (240, 0, 0)))
        self.assertLessEqual(abs(500 - movement.position[0]), 20)

    def test_confirmed_forward_stall_reports_the_directed_leg(self):
        class Blocked(Movement):
            def wait(self, ms=0):
                self.now += ms / 1000
                self.tick += 1

            def forward_received(self):
                return self.forward

        movement = Blocked()
        with self.assertRaisesRegex(RouteBlocked, '无进展') as caught:
            movement.run([(0, 0, 0), (400, 0, 0), (800, 0, 0)],
                         strict_path=True, full_turns=True, progress_timeout=.1)
        self.assertEqual(getattr(caught.exception, 'segment', None), ((0, 0, 0), (400, 0, 0)))
        self.assertFalse(movement.forward)

    def test_rift_calibrates_both_initial_axes_in_one_window(self):
        class Calibration(Movement):
            def __init__(self, pitch, gain, first_response_delay):
                super().__init__()
                self.yaw = -3.2  # The first horizontal probe also aligns this test route.
                self.pitch = pitch
                self.gain = gain
                self.first_response_delay = first_response_delay
                self.pending = None
                self.turns = []
                self.first_step = None

            def snapshot_stable(self):
                sample = super().snapshot_stable()
                sample.pitch = self.pitch
                return sample

            def move(self, *, dx=0, dy=0, **kwargs):
                if dx or dy:
                    self.turns.append((self.now, dx, dy))
                if dy:
                    target = max(-89, min(89, self.pitch + dy * self.gain))
                    if self.first_response_delay is not None:
                        self.pitch = (self.pitch + target) / 2
                        self.pending = self.now + self.first_response_delay, target
                        self.first_response_delay = None
                    else:
                        self.pitch = target
                if kwargs.get('forward') or kwargs.get('backward'):
                    if self.pending is not None or abs(self.pitch) > 1:
                        raise AssertionError('movement began before pitch was settled and horizontal')
                    if self.first_step is None:
                        self.first_step = self.now
                super().move(dx=dx, **kwargs)

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.pending is not None and self.now >= self.pending[0]:
                    self.pitch = self.pending[1]
                    self.pending = None

        points = [(0, 0, 0), (400, 0, 0)]
        for initial, gain, delay in ((45, .2, None), (45, -.2, .8), (-89, -.2, None), (3.2, -.2, None)):
            with self.subTest(initial=initial, gain=gain, delay=delay):
                serial = Calibration(initial, gain, delay)
                serial.run(points, strict_path=True)
                shared = Calibration(initial, gain, delay)
                shared.run(points, strict_path=True, full_turns=True)

                self.assertEqual(shared.turns[0], (0, 16, 16))
                self.assertEqual(shared.turns[1][1:], (0, -16))
                self.assertGreaterEqual(shared.turns[1][0], 1)
                self.assertAlmostEqual(serial.first_step - shared.first_step, 1)
                self.assertAlmostEqual(shared._route_pitch_sensitivity, gain)

        unstable = Calibration(45, .2, .99)
        with self.assertRaisesRegex(TurnFeedbackTimeout, '持续变化'):
            unstable.run(points, strict_path=True, full_turns=True)
        self.assertEqual(unstable.turns, [(0, 16, 16)])
        self.assertIsNone(unstable.first_step)

    def test_rift_levels_initial_pitch_before_any_movement(self):
        class Pitched(Movement):
            _route_sensitivity = .2

            def __init__(self, pitch, gain):
                super().__init__()
                self.pitch = pitch
                self.gain = gain
                self.vertical_inputs = []
                self.walk_pitches = []

            def snapshot_stable(self):
                sample = super().snapshot_stable()
                sample.pitch = self.pitch
                return sample

            def move(self, *, dy=0, **kwargs):
                self.pitch = max(-89, min(89, self.pitch + dy * self.gain))
                if dy:
                    self.vertical_inputs.append(dy)
                if kwargs.get('forward') or kwargs.get('backward'):
                    self.walk_pitches.append(self.pitch)
                super().move(**kwargs)

        points = [(0, 0, 0), (400, 0, 0)]
        for initial, gain in ((-89, -.2), (45, .2), (.5, .2)):
            with self.subTest(initial=initial, gain=gain):
                movement = Pitched(initial, gain)
                movement.run(points, strict_path=True)
                self.assertEqual(bool(movement.vertical_inputs), abs(initial) > 1)
                self.assertTrue(movement.walk_pitches)
                self.assertTrue(all(abs(pitch) <= 1 for pitch in movement.walk_pitches))

        movement = Pitched(45, .2)
        movement.run(points)
        self.assertFalse(movement.vertical_inputs)
        self.assertEqual(movement.pitch, 45)

        movement = Pitched(45, 0)
        with self.assertRaisesRegex(RouteBlocked, '俯仰角校准失败'):
            movement.run(points, strict_path=True)
        self.assertFalse(movement.walk_pitches)

    def test_final_rift_approach_keeps_moving_when_small_yaw_error_is_safe(self):
        movement = Movement()
        movement._route_sensitivity = .2
        movement.yaw = 4.39
        endpoint = (120, 0, 0)
        result = movement.run([(0, 0, 0), endpoint], strict_path=True)
        first_walk = next(i for i, (_, forward, _, _) in enumerate(movement.inputs) if forward)
        self.assertFalse(any(dx for _, _, _, dx in movement.inputs[:first_walk]))
        self.assertLessEqual(math.dist(result.position, endpoint), 20)

        movement = Movement()
        movement._route_sensitivity = .2
        movement.yaw = 4.39
        endpoint = (200, 0, 0)
        result = movement.run([(0, 0, 0), endpoint], strict_path=True)
        first_walk = next(i for i, (_, forward, _, _) in enumerate(movement.inputs) if forward)
        self.assertTrue(any(dx for _, _, _, dx in movement.inputs[:first_walk]))
        self.assertLessEqual(math.dist(result.position, endpoint), 20)

    def test_corrects_a_sideways_push_on_the_first_fresh_frame_of_a_long_leg(self):
        class Pushed(Movement):
            def __init__(self, offset):
                super().__init__()
                self.offset = offset
                self.pushed_at = None
                self._route_sensitivity = .2

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.forward and self.pushed_at is None and self.position[0] >= 20:
                    self.pushed_at = self.position[0]
                    self.position[1] += self.offset

        for offset in (-12, 12):
            with self.subTest(offset=offset):
                movement = Pushed(offset)
                movement.run([(0, 0, 0), (900, 0, 0)], strict_path=True)
                first_turn, dx = next((position, dx) for position, _, _, dx in movement.inputs if dx)
                self.assertAlmostEqual(first_turn[0], movement.pushed_at)
                self.assertGreater(abs(dx), 20)
                self.assertLess(dx * offset, 0)
                self.assertTrue(any(90 < pos[0] < 180 and abs(pos[1]) <= 6
                                    for pos, _, _, _ in movement.inputs))

    def test_releases_w_for_corner_before_the_last_portal_on_slow_telemetry(self):
        movement = InertialMovement(frame_seconds=.10, coast_seconds=.243)
        points = [(0, 0, 0), (450, 0, 0), (550, 0, 0), (630, 0, 0),
                  (700, 0, 0), (700, 400, 0)]
        result = movement.run(points, strict_path=True)
        self.assertTrue(movement.release_positions)
        self.assertLess(movement.release_positions[0][0], points[-3][0])
        self.assertEqual(movement.brakes, 0)
        self.assertFalse(any(crouch for _, _, crouch, _ in movement.inputs))
        self.assertTrue(movement.walk_focus_checks)
        self.assertFalse(any(movement.walk_focus_checks))
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_advances_a_sloped_portal_when_live_ground_differs_from_interpolation(self):
        movement = Movement()
        points = [(0, 0, 0), (100, 0, 15), (300, 0, 0)]
        result = movement.run(points, strict_path=True, progress_timeout=.8)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_rift_corrects_sideways_without_aiming_back_into_a_short_ramp_portal(self):
        class FirstTurn(Movement):
            def move(self, *, dx=0, **kwargs):
                super().move(dx=dx, **kwargs)
                if dx:
                    raise StopIteration

        movement = FirstTurn()
        movement.position = [9197.54, 4269.77, 307.68]
        movement.yaw = 79.31
        movement._route_sensitivity = .2
        points = [(9166.21875, 4248.87793, 277.60419), (9168.56120, 4288.87793, 300.93753),
                  (9173.24609, 4368.87793, 327.60419), (9175.88086, 4413.87793, 333.31195)]

        with self.assertRaises(StopIteration):
            movement.run(points, strict_path=True, full_turns=True)

        self.assertGreater(movement.yaw, 95)
        self.assertLess(movement.yaw, 110)

    def test_sharp_corner_reaches_the_turn_without_shift(self):
        points = [(0, 0, 0), (230, 0, 0), (315, 0, 0), (360, 0, 0),
                  (400, 0, 0), (400, 400, 0)]
        movement = Movement()
        result = movement.run(points, strict_path=True)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        turn = next((position, forward) for position, forward, _crouch, dx in movement.inputs
                    if dx > 200)
        self.assertLessEqual(math.dist(turn[0], points[-2]), 12)
        self.assertFalse(turn[1])
        self.assertEqual(movement.brakes, 0)
        self.assertFalse(any(crouch for _, _, crouch, _ in movement.inputs))
        self.assertFalse(movement.forward or movement.backward)

    def test_reversals_do_not_build_speed_after_a_large_overshoot(self):
        movement = InertialMovement(frame_seconds=.10, coast_seconds=.243)
        movement.position[0] = 481
        movement.published = state(movement.position)
        movement._route_sensitivity = .2
        points = [(0, 0, 0), (400, 0, 0), (550, 150, 0)]
        result = movement.run(points, strict_path=True)
        self.assertTrue(movement.reverse_pulses)
        self.assertEqual(movement.brakes, 0)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_rift_overshoot_turns_in_one_input_then_walks_back(self):
        movement = Movement()
        movement.position[0] = 481
        movement._route_sensitivity = .2
        points = [(0, 0, 0), (400, 0, 0), (400, 400, 0)]

        result = movement.run(points, strict_path=True, full_turns=True)

        turn, = [entry for entry in movement.inputs if abs(entry[3]) >= 800]
        self.assertEqual(turn, ((481, 0, 0), False, False, -900))
        self.assertTrue(any(position[0] > 412 and forward for position, forward, _, _ in movement.inputs))
        self.assertFalse(movement.reverse_pulses)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_rift_close_pulses_settle_before_renewing_movement(self):
        movement = InertialMovement(frame_seconds=.035, coast_seconds=.243)
        movement.position[0] = -43.3
        movement.published = state(movement.position)
        movement._route_sensitivity = .2
        points = [(100, 0, 0), (0, 0, 0)]
        progress = Mock(side_effect=lambda current, index: (current, index))

        result = movement.run(points, strict_path=True, full_turns=True, terminal_tolerance=12, on_progress=progress)

        self.assertLessEqual(math.dist(result.position, points[-1]), 12)
        self.assertFalse(movement.reverse_pulses)
        self.assertGreater(len(movement.movement_starts), 1)
        self.assertTrue(all(key == 'W' and 0 < duration <= .02 for key, duration, _ in movement.movement_starts))
        pulse_times = [started for _, _, started in movement.movement_starts]
        self.assertTrue(all(later - earlier >= .05 for earlier, later in zip(pulse_times, pulse_times[1:])))
        self.assertGreater(progress.call_count, len(pulse_times) * 2)

    def test_rift_retries_a_proven_missed_pulse_without_waiting_for_coast(self):
        class MissedMovement(Movement):
            released_at = None

            def __init__(self, displacement):
                super().__init__()
                self.starts = []
                self.displacement = displacement
                self.publish_after_release = False

            def move(self, *, forward=False, **kwargs):
                was_forward = self.forward
                super().move(forward=forward, **kwargs)
                if forward and not was_forward:
                    self.starts.append(self.now)
                if was_forward and not forward and self.released_at is None:
                    self.released_at = self.now
                    self.publish_after_release = True
                    return True

            def wait(self, ms=0):
                if self.forward and self.released_at is None:
                    self.forward = False
                    super().wait(ms)
                    if self.now - self.starts[0] >= .02:
                        self.tick -= 1  # The key expires just before a new telemetry frame.
                    self.forward = True
                else:
                    super().wait(ms)
                    if self.publish_after_release:
                        self.position[0] += self.displacement
                        self.publish_after_release = False

        for displacement in (0, .8):
            with self.subTest(displacement=displacement):
                movement = MissedMovement(displacement)
                movement.position[0] = -43.3
                movement._route_sensitivity = .2
                result = movement.run([(-100, 0, 0), (0, 0, 0)], strict_path=True, full_turns=True)
                wait = movement.starts[1] - movement.released_at
                self.assertEqual(wait < .05, displacement == 0)
                self.assertLessEqual(math.dist(result.position, (0, 0, 0)), 20)

    def test_rift_recovers_a_precision_walk_whose_short_leases_always_miss_at_30_hz(self):
        class FixedCollector(Movement):
            def __init__(self):
                super().__init__()
                self.position[0] = -43.3
                self.now = .001
                self.next_frame = 1 / 30
                self._route_sensitivity = .2
                self.expiry = 0
                self.single_frame = self.delivered = False
                self.deliveries = []
                self.attempts = 0

            def move(self, *, forward=False, backward=False, dx=0, lease_seconds=.12, **kwargs):
                was_moving = self.forward or self.backward
                super().move(forward=forward, backward=backward, dx=dx, **kwargs)
                if forward or backward:
                    self.expiry = self.now + lease_seconds
                    self.attempts += 1
                    self.delivered = self.single_frame = False
                elif was_moving and not dx:
                    return not self.delivered and not self.single_frame

            def pulse_once(self, *, backward):
                self.move(forward=not backward, backward=backward, lease_seconds=.06)
                self.single_frame = True
                return .06

            def wait(self, ms=0):
                self.now += ms / 1000
                while self.next_frame <= self.now:
                    self.tick += 1
                    if ((self.forward or self.backward) and self.next_frame < self.expiry
                            and not (self.single_frame and self.delivered)):
                        self.position[0] += -15 if self.backward else 15
                        self.deliveries.append((self.attempts, self.single_frame))
                        self.delivered = True
                    self.next_frame += 1 / 30

        movement = FixedCollector()
        result = movement.run([(-100, 0, 0), (0, 0, 0)], strict_path=True, full_turns=True, progress_timeout=.5)
        self.assertLessEqual(math.dist(result.position, (0, 0, 0)), 20)
        self.assertEqual(movement.deliveries, [(2, True), (4, True)])
        self.assertFalse(movement.forward or movement.backward)

    def test_rift_cancels_a_queued_frame_before_the_next_waypoint(self):
        class Observed(Exception):
            pass

        class CorrectedMovement(Movement):
            pulse_requested = delivered = False

            def move(self, *, forward=False, backward=False, **kwargs):
                was_moving = self.forward or self.backward
                super().move(forward=forward, backward=backward, **kwargs)
                return was_moving and not (forward or backward or self.pulse_requested)

            def pulse_once(self, *, backward):
                self.move(forward=not backward, backward=backward)
                self.pulse_requested = True
                return .06

            def wait(self, ms=0):
                self.now += ms / 1000
                if self.tick == 0 and self.now >= .034:
                    self.tick = 1
                if self.tick == 1 and self.now >= .060:
                    self.position[:] = 5, 0, -40
                    self.tick = 2
                if self.tick == 2 and self.now >= .067:
                    self.delivered = self.pulse_requested and self.forward
                    self.tick = 3

        points = [(-100, 0, 20), (0, 0, -40), (10, 0, -40), (10, 100, -40)]
        movement = CorrectedMovement()
        movement.position[:] = -15, 0, -40
        movement._route_sensitivity = .2

        def observe(sample, index):
            if sample.client_time == 3:
                self.assertEqual(index, 2)
                raise Observed()
            return sample, _corridor_waypoint(points, index, sample.position, grounded=True)

        with self.assertRaises(Observed):
            movement.run(points, strict_path=True, full_turns=True, on_progress=observe)
        self.assertTrue(movement.pulse_requested)
        self.assertFalse(movement.delivered)

    def test_rift_flat_terminal_approach_uses_one_bounded_pulse_from_recorded_pose(self):
        # Map 126004 at 23:35:54.710, with the terminal segment from its navmesh.
        outer_pose = (9180.77, 4928.83, 323.22)
        inside_pose = (9195.12, 4898.90, 323.22)
        terminal = (9203, 4877, 327.604)
        flat_start = (9005.09, 5253.88, 327.604)
        for name, pose, yaw, start, options, expected_budget in (
            ('outer', outer_pose, -63.54, flat_start, {}, .04),
            ('inner', inside_pose, -70.26, flat_start, {}, .02),
            ('slope', outer_pose, -63.54, (9005.09, 5253.88, 337.604), {}, .02),
            ('handoff', outer_pose, -63.54, flat_start, {'final_yaw': -63.54}, .02),
        ):
            with self.subTest(name=name):
                movement = InertialMovement(frame_seconds=.1, coast_seconds=.243)
                movement._route_sensitivity = .2
                movement.position[:] = pose
                movement.yaw = yaw
                movement.published = state(pose, yaw)
                result = movement.run([start, terminal], strict_path=True, full_turns=True, **options)
                self.assertLessEqual(math.dist(result.position, terminal), 20)
                self.assertEqual(movement.movement_starts[0][1], expected_budget)
                self.assertFalse(movement.reverse_pulses)
                if name == 'outer':
                    self.assertEqual(len(movement.movement_starts), 1)
                    self.assertLessEqual(movement.now, .61)

    def test_rift_flat_corner_reaches_the_recorded_turn_with_a_bounded_pulse(self):
        # Dragon 121104 at 18:12:38.262, approaching the first of two mandatory turns.
        pose = (3076.26, -6500.78, 1498.95)
        points = [(3100.62695, -6414.546875, 1501.51611), (3055.62695, -6549.546875, 1501.51611),
                  (3025.62695, -6579.546875, 1501.51611), (2905.62695, -6579.546875, 1496.51611)]
        slope = [(points[0][0], points[0][1], 1520), *points[1:]]
        for name, start, route, expected_lease in (
            ('flat', pose, points, .04),
            ('slope', pose, slope, .02),
            ('off_center', (3079, -6501.73, 1498.95), points, .02),
        ):
            with self.subTest(name=name):
                movement = InertialMovement(frame_seconds=.035, coast_seconds=.18)
                movement.position[:] = start
                movement.yaw = -114.24
                movement._route_sensitivity = .2
                movement.published = state(start, movement.yaw)
                turn_arrivals = {}

                def observe(sample, index):
                    turn_arrivals.setdefault(index, (sample, movement.now))
                    return sample, index

                result = movement.run(route, strict_path=True, full_turns=True, on_progress=observe)

                self.assertEqual(movement.movement_starts[0][1], expected_lease)
                for index in (2, 3):
                    self.assertLessEqual(math.dist(turn_arrivals[index][0].position[:2], points[index - 1][:2]), 12)
                self.assertLessEqual(math.dist(result.position, points[-1]), 20)
                self.assertFalse(movement.reverse_pulses)
                if name == 'flat':
                    self.assertLessEqual(turn_arrivals[2][1], .90)

    def test_rift_brakes_before_the_recorded_dragon_descent_without_slowing_the_approach(self):
        points = [(2247.29, 2060.05, 2406.52), (2230.63, 2015.45, 2406.52),
                  (2194.32, 1963.0, 2416.31), (2151.53, 1901.21, 2420.06),
                  (2130.14, 1870.31, 2421.70), (2087.36, 1808.51, 2408.15),
                  (2044.89, 1747.16, 2380.64), (1981.17, 1655.13, 2323.26),
                  (1910.29, 1552.75, 2249.22), (1839.41, 1450.37, 2182.75),
                  (1793.78, 1384.45, 2149.09), (1748.15, 1318.54, 2122.92)]

        class DescentMovement(InertialMovement):
            def wait(self, ms=0):
                last_tick = self.tick
                super().wait(ms)
                y = self.position[1]
                for start, end in zip(points, points[1:]):
                    if end[1] <= y <= start[1]:
                        self.position[2] = start[2] + (end[2] - start[2]) * (y - start[1]) / (end[1] - start[1])
                        break
                if self.tick != last_tick:
                    self.published = state(self.position, self.yaw, self.tick)
                    self.published.map_id = 121104

        movement = DescentMovement(frame_seconds=.035, coast_seconds=.18)
        movement.position[:] = points[0]
        movement.yaw = math.degrees(math.atan2(points[1][1] - points[0][1], points[1][0] - points[0][0]))
        movement._route_sensitivity = .2
        movement.published = state(movement.position, movement.yaw)
        movement.published.map_id = 121104
        approach_speeds, descent_speeds = [], []

        def observe(sample, index):
            y = sample.position[1]
            if y > 1980:
                approach_speeds.append(movement.speed)
            elif points[9][1] + 15 <= y <= points[6][1]:
                descent_speeds.append(movement.speed)
            return sample, index

        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            result = follow_route(movement, Route(121104, points), reader=movement, start_index=1,
                                  strict_path=True, full_turns=True, on_progress=observe)

        self.assertGreater(max(approach_speeds), 500)
        self.assertLess(max(descent_speeds), 250)
        self.assertLessEqual(movement.now, 8.15)
        self.assertLessEqual(math.dist(result.position[:2], points[-1][:2]), 20)

    def test_continuous_descent_keeps_forward_held_until_the_lower_landing(self):
        points = [(0, 0, 330), (300, 0, 165), (600, 0, 0), (1000, 0, 0)]

        class StairMovement(InertialMovement):
            _route_sensitivity = .2

            def wait(self, ms=0):
                previous_tick = self.tick
                super().wait(ms)
                self.position[2] = max(0, 330 - .55 * self.position[0])
                if self.tick != previous_tick:
                    self.published = state(self.position, self.yaw, self.tick)

        movement = StairMovement()
        movement.position[:] = points[0]
        movement.published = state(movement.position)

        result = movement.run(points, strict_path=True, full_turns=True, continuous_walk=True,
                              pace_steep_descents=False)

        self.assertTrue(movement.release_positions)
        self.assertGreaterEqual(movement.release_positions[0][0], 600)
        self.assertEqual(movement.movement_starts[0][0], 'W')
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_rift_retries_a_lost_full_turn_without_splitting_the_angle(self):
        class LostOnce(Movement):
            def move(self, *, dx=0, **kwargs):
                yaw = self.yaw
                super().move(dx=dx, **kwargs)
                if dx and sum(bool(entry[3]) for entry in self.inputs) == 1:
                    self.yaw = yaw

        movement = LostOnce()
        movement.yaw = 90
        movement._route_sensitivity = .2
        points = [(0, 0, 0), (500, 0, 0)]
        with self.assertRaisesRegex(TurnFeedbackTimeout, '未读到朝向变化'):
            movement.run(points, strict_path=True, full_turns=True)

        result = movement.run(points, strict_path=True, full_turns=True)

        self.assertEqual([dx for _, _, _, dx in movement.inputs if dx], [-450, -450])
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_rift_walks_after_the_recorded_small_full_turn_residual(self):
        class HangarTurn(Movement):
            def move(self, *, dx=0, **kwargs):
                yaw = self.yaw
                super().move(dx=dx, **kwargs)
                self.yaw = yaw - dx * .06

        movement = HangarTurn()
        movement.yaw = -118.69
        movement._route_sensitivity = -.06076
        points = [(0, 0, 0), (145.5, 0, 0), (300, 0, 0)]

        result = movement.run(points, strict_path=True, full_turns=True)

        first_walk = next(i for i, (_, forward, _, _) in enumerate(movement.inputs) if forward)
        self.assertEqual([dx for _, _, _, dx in movement.inputs[:first_walk] if dx], [-1953])
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_rift_crossing_trims_a_small_final_yaw_residual_once(self):
        class HangarTurn(Movement):
            def move(self, *, dx=0, **kwargs):
                yaw = self.yaw
                super().move(dx=dx, **kwargs)
                self.yaw = yaw - dx * .06

        movement = HangarTurn()
        movement._route_sensitivity = -.06076

        result = movement.run([(0, 0, 0), (0, 0, 0)], strict_path=True, full_turns=True, final_yaw=118.69)

        self.assertEqual([dx for _, _, _, dx in movement.inputs if dx], [-1953, -25])
        self.assertLessEqual(abs(result.yaw - 118.69), 1)

    def test_rift_accepts_a_certified_shaft_entry_without_walking_back_to_the_launch(self):
        from macroflow.execution.ssjj_rift_navigation import DropTransition, _at_drop_handoff

        launch = (-1960.74, -374.32, 3709.87)
        crossing = (-2106.45, -374.32, 3709.87)
        transition = DropTransition('drop', launch, crossing, (-2145.74, -374.32, 841.21),
                                    verified_walk=True, handoff=(40, 60))
        movement = Movement()
        movement.position = [-2003.16, -370.74, 3718.05]
        movement.yaw = 153.89
        movement._route_sensitivity = .2

        result = movement.run([(-1924.99, -403.20, 3697.96), launch], strict_path=True, full_turns=True,
                              final_yaw=180, finish_near=lambda sample: _at_drop_handoff(sample, transition))

        self.assertTrue(_at_drop_handoff(result, transition))
        self.assertEqual([dx for _, _, _, dx in movement.inputs if dx], [131])
        self.assertFalse(any(forward for _, forward, _, _ in movement.inputs))
        self.assertFalse(_at_drop_handoff(state((-1985.07, -363.94, 3721.58)), transition))
        self.assertFalse(_at_drop_handoff(state((-2003.16, -363.94, 3718.05)), transition))
        self.assertFalse(_at_drop_handoff(state((-2003.16, -370.74, 3665.36)), transition))

    def test_rift_does_not_reverse_during_the_last_shaft_approach_slide(self):
        from macroflow.execution.ssjj_rift_navigation import DropTransition, _at_drop_handoff

        launch = (-1960.74, -374.32, 3709.87)
        crossing = (-2106.45, -374.32, 3709.87)
        transition = DropTransition('drop', launch, crossing, (-2145.74, -374.32, 841.21),
                                    verified_walk=True, handoff=(40, 60))

        class ReleasedApproach(Movement):
            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.tick == 1:
                    self.now += .095
                    self.forward = False  # The lease expired before the late game frame arrived.
                    self.position = [-1985.07, -363.94, 3721.58]
                elif self.tick == 2:
                    self.now += .095
                    self.position = [-2003.16, -370.74, 3718.05]

        movement = ReleasedApproach()
        movement.position = [-1902.37, -402.93, 3702.0]
        movement.yaw = 153.89
        movement._route_sensitivity = .2

        result = movement.run([tuple(movement.position), launch], strict_path=True, full_turns=True,
                              final_yaw=180, finish_near=lambda sample: _at_drop_handoff(sample, transition))

        self.assertTrue(_at_drop_handoff(result, transition))
        self.assertEqual([dx for _, _, _, dx in movement.inputs if dx], [131])

    def test_rift_corrects_a_partly_applied_full_turn_without_aborting(self):
        class PartialTurn(Movement):
            def move(self, *, dx=0, **kwargs):
                super().move(dx=dx, **kwargs)
                self.yaw -= dx * .05

        movement = PartialTurn()
        movement.yaw = 90
        movement._route_sensitivity = .2
        # A partly applied turn (or an external mouse nudge) is corrected with
        # another pulse instead of aborting the whole route.
        result = movement.run([(0, 0, 0), (500, 0, 0)], strict_path=True, full_turns=True)

        self.assertIsNotNone(result)
        pulses = [dx for _, _, _, dx in movement.inputs if dx]
        self.assertGreaterEqual(len(pulses), 2, pulses)
        self.assertEqual(movement._route_sensitivity, .2)
        self.assertGreater(movement.position[0], 480)
        self.assertTrue(any(forward for _, forward, _, _ in movement.inputs))

    def test_alternating_overshoots_switch_direction_without_waiting_for_a_full_stop(self):
        movement = OscillatingMovement()
        points = [(0, 0, 0), (400, 0, 0), (400, 400, 0)]
        result = movement.run(points, strict_path=True)
        self.assertTrue(movement.reverse_pulses, 'the overshot corner must be recovered with S')
        position, yaw, _ = movement.reverse_pulses[0]
        self.assertGreater(position[0], points[1][0] + 12)
        self.assertLessEqual(abs((yaw + 180) % 360 - 180), 1)
        first_reverse = next(index for index, (key, _, _) in enumerate(movement.movement_starts) if key == 'S')
        corrections = movement.movement_starts[first_reverse:first_reverse + 3]
        self.assertEqual([key for key, _, _ in corrections], ['S', 'W', 'S'])
        self.assertTrue(all(0 < seconds <= .12 for _, seconds, _ in corrections), corrections)
        self.assertLess(corrections[2][2] - corrections[0][2], .55, corrections)
        self.assertFalse(any(abs(dx) > 800 for _, _, _, dx in movement.inputs))
        self.assertTrue(any(0 < ms <= 5 for ms in movement.approach_polls))
        self.assertEqual(movement.brakes, 0)
        self.assertFalse(any(crouch for _, _, crouch, _ in movement.inputs))
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward or movement.crouching)

    def test_fresh_snapshots_without_motion_still_exhaust_the_progress_budget(self):
        movement = OscillatingMovement(blocked_after_reverse=True)
        points = [(0, 0, 0), (400, 0, 0), (400, 400, 0)]
        with self.assertRaisesRegex(RouteBlocked, '无进展'):
            movement.run(points, strict_path=True, progress_timeout=.8)
        self.assertTrue(movement.reverse_pulses)
        self.assertLess(movement.now, 5)
        self.assertFalse(movement.forward or movement.backward or movement.crouching)

    def test_frozen_telemetry_during_walking_releases_keys_and_never_turns(self):
        class Frozen(InertialMovement):
            last = None

            def snapshot_stable(self):
                if self.last is None and self.forward:
                    self.last = self.published
                return self.published if self.last is None else self.last

        movement = Frozen()
        with self.assertRaisesRegex(RuntimeError, '快照未更新'):
            movement.run([(0, 0, 0), (400, 0, 0), (400, 400, 0)], strict_path=True)
        self.assertFalse(any(abs(dx) > 200 for _, _, _, dx in movement.inputs))
        self.assertFalse(movement.forward or movement.backward)

    def test_advancing_a_passed_waypoint_waits_for_the_turn_already_sent(self):
        class DelayedTurn(Movement):
            pending = None

            def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
                super().move(forward=forward, backward=backward, crouch=crouch, lease_seconds=lease_seconds)
                if dx:
                    if self.pending is not None:
                        raise AssertionError('a second turn was sent while the first was pending')
                    self.pending = (self.now + .15, dx)

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.pending is not None and self.now >= self.pending[0]:
                    self.yaw += self.pending[1] * .2
                    self.pending = None

        movement = DelayedTurn()
        movement.yaw = 40
        movement._route_sensitivity = .2
        advanced = False

        def check(current, index):
            nonlocal advanced
            if index == 1 and movement.pending is not None:
                movement.position[0] = 205
                advanced = True
                return movement.snapshot_stable(), index + 1
            return current, index

        points = [(0, 0, 0), (200, 0, 0), (400, 0, 0), (600, 0, 0)]
        result = movement.run(points, strict_path=True, on_progress=check)
        self.assertTrue(advanced)
        self.assertLessEqual(math.dist(result.position, points[-1]), 20)

    def test_live_unstable_or_unanswered_calibration_is_retryable_but_frozen_is_fatal(self):
        class Calibration(Movement):
            def __init__(self, signal):
                super().__init__()
                self.signal = signal

            def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
                super().move(forward=forward, backward=backward, crouch=crouch, lease_seconds=lease_seconds)
                if self.signal != 'none':
                    self.yaw += dx * .2

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.signal == 'drift':
                    self.yaw += .1
                elif self.signal == 'frozen':
                    self.tick = min(self.tick, 1)

        for signal in ('drift', 'frozen', 'none'):
            with self.subTest(signal=signal):
                movement = Calibration(signal)
                with self.assertRaises(RuntimeError) as error:
                    movement.run([(0, 0, 0), (500, 0, 0)], strict_path=True)
                self.assertEqual(isinstance(error.exception, RouteBlocked), signal != 'frozen')
                self.assertFalse(any(forward for _, forward, _, _ in movement.inputs))

    def test_large_turn_uses_one_full_calibrated_mouse_delta(self):
        movement = Movement()
        movement.yaw = 90
        movement._route_sensitivity = .2
        route = [(0, 0, 0), (500, 0, 0)]
        result = movement.run(route, strict_path=True)
        turns = [dx for _, _, _, dx in movement.inputs if dx]
        self.assertEqual(turns, [-450])
        self.assertLessEqual(math.dist(result.position, route[-1]), 20)

    def test_pending_turn_uses_its_feedback_budget_before_walking_stall(self):
        class DelayedTurn(Movement):
            def __init__(self, response):
                super().__init__()
                self.response = response
                self.pending = None
                self.yaw = 90
                self._route_sensitivity = .2

            def move(self, *, dx=0, **kwargs):
                yaw = self.yaw
                super().move(dx=dx, **kwargs)
                self.yaw = yaw
                if dx and self.response != 'lost':
                    delta = dx * .2 if self.response == 'complete' else -.2
                    self.pending = self.now + .25, delta

            def wait(self, ms=0):
                super().wait(ms=ms)
                if self.pending is not None and self.now >= self.pending[0]:
                    self.yaw += self.pending[1]
                    self.pending = None

        route = [(0, 0, 0), (500, 0, 0)]
        for response in ('complete', 'lost', 'partial'):
            with self.subTest(response=response):
                movement = DelayedTurn(response)
                if response == 'complete':
                    result = movement.run(route, strict_path=True, progress_timeout=.15)
                    self.assertLessEqual(math.dist(result.position, route[-1]), 20)
                elif response == 'lost':
                    with self.assertRaisesRegex(TurnFeedbackTimeout, '未读到朝向变化'):
                        movement.run(route, strict_path=True, progress_timeout=.15)
                    self.assertAlmostEqual(movement.now, 1, delta=.02)
                else:
                    with self.assertRaisesRegex(RouteBlocked, '路线点 2 超时'):
                        movement.run(route, strict_path=True, progress_timeout=.15)
                    self.assertAlmostEqual(movement.now, 30, delta=.02)
                self.assertFalse(movement.forward or movement.backward)

    def test_a_rejected_full_turn_retries_with_a_verified_smaller_input(self):
        class LimitedTurn(Movement):
            def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
                super().move(forward=forward, backward=backward, dx=dx, crouch=crouch,
                             lease_seconds=lease_seconds)
                self.yaw -= dx * .2
                if abs(dx) <= 256:  # A large synthetic event is lost.
                    self.yaw += dx * self._route_sensitivity

        movement = LimitedTurn()
        movement.yaw = -76.5
        movement._route_sensitivity = -.06076
        route = [(0, 0, 0), (500, 0, 0)]
        with self.assertRaisesRegex(RouteBlocked, '未读到朝向变化'):
            movement.run(route, strict_path=True)
        self.assertEqual([dx for _, _, _, dx in movement.inputs if dx], [-1259])
        self.assertFalse(movement.forward or movement.backward)
        result = movement.run(route, strict_path=True)
        turns = [dx for _, _, _, dx in movement.inputs if dx]
        self.assertGreater(len(turns), 1)
        self.assertLessEqual(max(map(abs, turns[1:])), 256)
        self.assertLessEqual(math.dist(result.position, route[-1]), 20)

    def test_unanswered_chunk_uses_a_smaller_step_on_the_next_attempt(self):
        class LimitedTurn(Movement):
            def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
                super().move(forward=forward, backward=backward, dx=dx, crouch=crouch,
                             lease_seconds=lease_seconds)
                if abs(dx) > 128:
                    self.yaw -= dx * .2

        movement = LimitedTurn()
        movement.yaw = 90
        movement._route_sensitivity = .2
        route = [(0, 0, 0), (500, 0, 0)]
        with self.assertRaisesRegex(RouteBlocked, '未读到朝向变化'):
            movement.run(route, strict_path=True)
        self.assertFalse(movement.forward or movement.backward)
        with self.assertRaisesRegex(RouteBlocked, '未读到朝向变化'):
            movement.run(route, strict_path=True)
        self.assertFalse(movement.forward or movement.backward)
        result = movement.run(route, strict_path=True)
        turns = [dx for _, _, _, dx in movement.inputs if dx]
        self.assertEqual(turns[:3], [-450, -225, -112])
        self.assertLessEqual(math.dist(result.position, route[-1]), 20)

    def test_recovered_turn_does_not_limit_the_next_corner(self):
        class LostFirstTurn(Movement):
            lost_first_turn = False

            def move(self, *, dx=0, **kwargs):
                yaw = self.yaw
                super().move(dx=dx, **kwargs)
                if dx and not self.lost_first_turn:
                    self.lost_first_turn = True
                    self.yaw = yaw

        movement = LostFirstTurn()
        movement.yaw = 90
        movement._route_sensitivity = .2
        route = [(0, 0, 0), (400, 0, 0), (400, 400, 0)]
        with self.assertRaisesRegex(RouteBlocked, '未读到朝向变化'):
            movement.run(route, strict_path=True)
        result = movement.run(route, strict_path=True)
        turns = [dx for _, _, _, dx in movement.inputs if dx]
        self.assertEqual(turns[:3], [-450, -225, -225])
        self.assertGreater(turns[3], 400)
        self.assertLessEqual(math.dist(result.position, route[-1]), 20)

    def test_frozen_telemetry_during_a_turn_does_not_send_it_again(self):
        class FrozenTurn(Movement):
            frozen = None

            def move(self, *, forward=False, backward=False, dx=0, crouch=False, lease_seconds=.12):
                if dx and self.frozen is None:
                    self.frozen = self.snapshot_stable()
                super().move(forward=forward, backward=backward, dx=dx, crouch=crouch,
                             lease_seconds=lease_seconds)

            def snapshot_stable(self):
                return self.frozen or super().snapshot_stable()

        movement = FrozenTurn()
        movement.yaw = 90
        movement._route_sensitivity = .2
        with self.assertRaisesRegex(RuntimeError, '快照未更新') as error:
            movement.run([(0, 0, 0), (500, 0, 0)], strict_path=True)
        self.assertNotIsInstance(error.exception, RouteBlocked)
        self.assertEqual(sum(bool(dx) for _, _, _, dx in movement.inputs), 1)
        self.assertFalse(movement.forward or movement.backward)


class WalkLeaseTests(unittest.TestCase):
    def context(self):
        player = SimpleNamespace(_held_keys=set(), paused=False, stop_event=Event(), _trace=Mock())
        reader = Mock()
        reader.snapshot_stable.return_value = state()
        return RouteContext(player, reader, 126002, activate_while_walking=False)

    def test_direction_changes_never_overlap_w_and_s(self):
        with patch('macroflow.input.wininput.send_key') as send:
            context = self.context()
            try:
                context.move(forward=True)
                context.move(backward=True)
                self.assertTrue(context.backward)
                self.assertFalse(context.forward)
                self.assertEqual(context.player._held_keys, {83})
                context.move(forward=True)
                self.assertFalse(context.backward)
                self.assertEqual(context.player._held_keys, {87})
            finally:
                context.close()
        self.assertEqual(send.call_args_list, [call(87, True), call(87, False), call(83, True),
                                               call(83, False), call(87, True), call(87, False)])
        self.assertFalse(context.player._held_keys)

    def test_jump_lease_releases_both_keys_when_feedback_stops(self):
        now = 0.0
        released = Event()

        def send(vk, down):
            if vk == 32 and not down:
                released.set()

        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: now), \
                patch('macroflow.input.wininput.send_key', side_effect=send) as key:
            context = self.context()
            try:
                context.move(forward=True, jump=True, lease_seconds=.05)
                self.assertEqual(context.player._held_keys, {32, 87})
                now = .06
                self.assertTrue(released.wait(.5))
            finally:
                context.close()
        self.assertFalse(context.player._held_keys)
        self.assertEqual(key.call_args_list, [call(87, True), call(32, True), call(87, False), call(32, False)])

    def test_short_reverse_lease_releases_without_a_controller_tick(self):
        now = 0.0
        released = Event()

        def send(vk, down):
            if vk == 83 and not down:
                released.set()

        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: now), \
                patch('macroflow.input.wininput.send_key', side_effect=send) as key:
            context = self.context()
            try:
                context.move(backward=True, lease_seconds=.020)
                # The controller issues no calls while the watchdog clock passes
                # the pulse deadline. The old .12 s lease would still be live.
                now = .050
                self.assertTrue(released.wait(.5))
            finally:
                context.close()
        self.assertFalse(context.backward)
        self.assertEqual(key.call_args_list, [call(83, True), call(83, False)])
        self.assertFalse(context.player._held_keys)

    def test_watchdog_releases_movement_on_pause_stop_or_focus_loss(self):
        for reason in ('pause', 'stop', 'focus'):
            for direction, vk, slow_walk in (('forward', 87, False), ('backward', 83, False), ('forward', 87, True)):
                with self.subTest(reason=reason, direction=direction, slow_walk=slow_walk):
                    self.check_interrupted_walk(reason, direction, vk, slow_walk=slow_walk)

    def check_interrupted_walk(self, reason, direction, movement_key, *, slow_walk):
        released = Event()

        def send(vk, down):
            if vk == (20 if slow_walk else movement_key) and not down:
                released.set()

        with patch('macroflow.input.wininput.send_key', side_effect=send) as key:
            context = self.context()
            try:
                context.move(**{direction: True}, slow_walk=slow_walk)
                if reason == 'pause':
                    context.player.paused = True
                elif reason == 'stop':
                    context.player.stop_event.set()
                else:
                    context.reader.require_foreground.side_effect = RuntimeError('focus lost')
                self.assertTrue(released.wait(.5))
                if direction == 'backward':
                    context.reader.require_foreground.assert_called_with(activate=False)
            finally:
                context.close()
        expected = [call(movement_key, True), call(movement_key, False)]
        if slow_walk:
            expected = [call(20, True), call(87, True), call(87, False), call(20, False)]
        self.assertEqual(key.call_args_list, expected)
        self.assertFalse(context.player._held_keys)


if __name__ == '__main__':
    unittest.main()
