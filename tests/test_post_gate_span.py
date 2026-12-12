"""A confirmed gate's old anchor never becomes an unfinished walking target."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from hypothesis import given, settings, strategies as st

from macroflow.execution import ssjj_navigation_planner as planner
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute
from tools import ssjj_challenge_battle as battle


REAL_FOLLOW_COMBAT_ROUTE = battle.follow_combat_route
DOOR = (11501.01, 6165.25, 678.47)
FOLLOWING = (16795.66, 5987.61, 678.8)
ACTUAL_POSES = ((13136.8, 6183.59, 679.04), (13145.515625, 6108.3359375, 679.0391))


class PostGateSpanTests(TestCase):
    def setUp(self):
        self.driver = runner.NativeBattleDriver(Mock(), {})
        self.pose = DOOR
        self.grounded = True
        self.yaw = 0.0
        self.driver.session = SimpleNamespace(map_id=100003, active=Mock(), player=Mock(
            side_effect=lambda: SimpleNamespace(position=self.pose, on_ground=self.grounded, yaw=self.yaw)))
        self.driver.runtime = SimpleNamespace(index=0, enemy_distance=300)
        self.driver._check = Mock(return_value=False)
        self.events = []
        self.driver._arm_gate = Mock(side_effect=lambda point: self.events.append(('arm', point.position)))
        self.enterContext(patch.object(battle, '_route_input', return_value=nullcontext(Mock())))
        self.follow = self.enterContext(patch.object(battle, 'follow_combat_route'))

    def path(self):
        path = planner.GraphPath([(11000, 6165, 678.47), DOOR, FOLLOWING])
        path.gate_segments = ((1, 2),)
        return path

    def walk(self, path):
        self.driver._walk_navigation_points(path, {'corridor_tolerance': 65}, 300, 8000, 'body', 'astar')

    def test_both_real_failure_poses_rejoin_checked_mesh_to_mandatory_following(self):
        for pose in ACTUAL_POSES:
            with self.subTest(pose=pose):
                self.follow.reset_mock()
                self.driver.gate = Mock(side_effect=lambda *args, **kwargs: setattr(self, 'pose', pose))
                self.walk(self.path())
                route = self.follow.call_args.args[1]
                self.assertEqual(route.points[0], tuple(round(v, 2) for v in pose))
                self.assertNotIn(DOOR, route.points)
                self.assertEqual(route.points[-1], FOLLOWING)
                self.assertGreater(len(route.points), 2, 'must retain the checked mesh path, not invent a straight line')
                self.assertEqual(self.follow.call_args.kwargs['start_index'], 1)
                self.assertEqual(self.follow.call_args.kwargs['corridor_tolerance'], 65)

    def test_near_door_keeps_authored_span_but_starts_at_following_before_enemy_check(self):
        self.driver.gate = Mock(side_effect=lambda *args, **kwargs: setattr(self, 'pose', DOOR))
        with patch.object(planner, 'navigation_query') as query:
            self.walk(self.path())
        query.assert_not_called()
        self.assertEqual(self.follow.call_args.args[1].points, [DOOR, FOLLOWING])
        self.assertEqual(self.follow.call_args.kwargs['start_index'], 1)
        self.assertNotIn('start_index', self.follow.call_args_list[0].kwargs)

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(yaw=st.one_of(st.none(), st.floats(min_value=-360, max_value=360, allow_nan=False)))
    def test_real_combat_entry_and_resume_keep_the_completed_anchor_consumed(self, yaw):
        self.pose = DOOR
        self.yaw = yaw
        self.driver.session.playback_player = None
        self.driver.session.reader = Mock()
        self.driver.session.input_guard = Mock()
        self.driver.session.nearby_frame = Mock(side_effect=[battle.CombatObservation((1,), 0), None])

        def aim(*args, **kwargs):
            self.pose = ACTUAL_POSES[0]
            return {'navigation_handoff': False}

        follower = Mock()
        with (patch.object(battle, 'follow_combat_route', side_effect=REAL_FOLLOW_COMBAT_ROUTE),
              patch.object(battle, '_aim', side_effect=aim),
              patch('macroflow.execution.ssjj_navigation.follow_route', follower),
              patch.object(planner, 'navigation_query') as query):
            self.driver._walk_navigation_span([DOOR, FOLLOWING], {}, 300, 8000, 'body', 'astar', after_gate=True)
        query.assert_not_called()
        self.assertEqual(follower.call_args.kwargs['start_index'], 1)
        self.assertEqual(follower.call_args.args[1].points[1], FOLLOWING)
        self.assertEqual(self.driver.session.nearby_frame.call_count, 2)

    def test_literal_visit_real_combat_resume_does_not_revisit_its_sampled_origin(self):
        self.driver.session.playback_player = None
        self.driver.session.reader = Mock()
        self.driver.session.input_guard = Mock()
        self.driver.session.nearby_frame = Mock(side_effect=[battle.CombatObservation((1,), 0), None])
        self.driver._combat = Mock()
        runtime = SimpleNamespace(index=26, generation=1, enemy_distance=18000, combat_enabled=True, _drain=Mock())

        def aim(*args, **kwargs):
            self.pose = ACTUAL_POSES[0]
            return {'navigation_handoff': False}

        def follow(context, route, **options):
            self.assertEqual(options['start_index'], 1)
            self.assertEqual(route.points[1], FOLLOWING)
            self.pose = FOLLOWING

        with (patch.object(battle, 'follow_combat_route', side_effect=REAL_FOLLOW_COMBAT_ROUTE),
              patch.object(battle, '_aim', side_effect=aim),
              patch('macroflow.execution.ssjj_navigation.follow_route', side_effect=follow)):
            self.driver.visit(runner.NativePoint(FOLLOWING, 6, 'walk'), None, runtime)
        self.assertEqual(self.pose, FOLLOWING)

    def test_next_gate_is_armed_before_displaced_rejoin_and_all_following_points_remain(self):
        points = [(0, 0, 0), (1000, 0, 0), (2000, 0, 0), (3000, 0, 0),
                  (4000, 0, 0), (5000, 0, 0), (6000, 0, 0)]
        path = planner.GraphPath(points)
        path.gate_segments = ((1, 2), (4, 5))

        def gate(point, following, runtime, **options):
            self.events.append(('gate', point.position))
            self.pose = (1600, 100, 0) if point.position == points[1] else points[4]

        @contextmanager
        def query(map_id, checkpoint):
            self.events.append(('query',))
            yield Mock()

        self.driver.gate = Mock(side_effect=gate)
        with (patch.object(planner, 'navigation_query', side_effect=query),
              patch.object(planner, '_checked_leg', return_value=[(1600, 100, 0), (1800, 50, 0), points[2]]) as checked):
            self.walk(path)
        self.assertEqual(self.events[:4], [('arm', points[1]), ('gate', points[1]), ('arm', points[4]), ('query',)])
        checked.assert_called_once()
        self.assertEqual(checked.call_args.args[3], points[2])
        self.assertEqual(self.follow.call_args_list[1].args[1].points,
                         [(1600, 100, 0), (1800, 50, 0), points[2], points[3], points[4]])
        self.assertEqual(self.follow.call_args_list[2].args[1].points, points[4:])
        self.assertEqual(self.driver.gate.call_count, 2)

    def test_unconfirmed_gate_never_queries_or_walks_its_far_side(self):
        self.driver.gate = Mock(side_effect=TimeoutError('no same-room break'))
        with patch.object(planner, 'navigation_query') as query, self.assertRaises(TimeoutError):
            self.walk(self.path())
        query.assert_not_called()
        self.follow.assert_called_once()
        self.assertEqual(self.follow.call_args.args[1].points[-1], DOOR)

    def test_invalid_ground_floor_room_or_incomplete_mesh_cannot_start_far_side_input(self):
        for failure in ('ground', 'floor', 'room', 'mesh'):
            with self.subTest(failure=failure):
                self.follow.reset_mock()
                self.grounded = failure != 'ground'
                self.pose = (13136.8, 6183.59, DOOR[2] + (100 if failure == 'floor' else 0))
                self.driver.session.active.side_effect = RuntimeError('room changed') if failure == 'room' else None
                with (patch.object(planner, 'navigation_query', return_value=nullcontext(Mock())),
                      patch.object(planner, '_checked_leg', side_effect=NoCompleteRoute('incomplete')),
                      self.assertRaises(RuntimeError)):
                    self.driver._walk_navigation_span([DOOR, FOLLOWING], {}, 300, 8000, 'body', 'astar', after_gate=True)
                self.follow.assert_not_called()
