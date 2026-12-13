"""Offline continuous movement and single-radius native encounter contracts."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import zeustool_native_runner as native
from tests import test_industrial_continuity as continuity
from tests import test_industrial_continuous_fire as fire
from tests.test_ssjj_route_precision import InertialMovement
from tools import ssjj_challenge_battle as battle


class NativeRouteContinuityTests(TestCase):
    def test_partial_native_turn_feedback_does_not_revoke_continuous_walking(self):
        class PartialTurn(InertialMovement):
            _route_sensitivity = _route_pitch_sensitivity = .2
            single_frame_turns = continuous_turns = True

            def __init__(self):
                super().__init__(frame_seconds=.035)
                self.turns = []
                self.revokes = []

            def move(self, *, dx=0, forward=False, **kwargs):
                super().move(dx=dx, forward=forward, **kwargs)
                if dx and forward:
                    if not self.turns:
                        self.yaw -= dx * .08
                    self.turns.append((self.now, dx))

            def cancel_turn(self):
                self.revokes.append((tuple(self.position), self.forward))
                self.move()

        movement = PartialTurn()
        points = [(0, 0, 0), (410, 0, 0), (410, 950, 0)]
        result = movement.run(
            points, strict_path=True, full_turns=True, continuous_walk=True,
            pace_steep_descents=False, follow_corners_in_motion=True,
            advance_past_corners=True)
        self.assertGreaterEqual(len(movement.turns), 2)
        self.assertFalse(any(walking for _, walking in movement.revokes), movement.revokes)
        self.assertGreater(movement.release_positions[0][1], 500)
        self.assertLessEqual(navigation.math.dist(result.position, points[-1]), 20)
        self.assertFalse(movement.forward or movement.backward)

    def test_native_route_aim_uses_the_stop_radius_not_the_old_aim_radius(self):
        fixture = fire.IndustrialContinuousFireTests()
        near = fire.enemy(1)
        far = fire.enemy(2, (0., 1000., 0.))
        edges, turns, _, result, _ = fixture.replay([
            ([near], (0., 0.)), ([far], (0., 0.)), ([], (0., 0.)),
        ])
        self.assertEqual(edges, [(1, True), (2, False)])
        self.assertEqual(turns, [], 'an out-of-radius enemy must not acquire a turn')
        self.assertEqual(result['left_press_intervals'], 1)

    def test_native_navigation_uses_one_radius_for_travel_and_goal(self):
        driver = native.NativeBattleDriver(Mock(), {})
        position = [(0., 0., 0.)]
        driver.session = SimpleNamespace(map_id=100001,
            player=lambda: SimpleNamespace(position=position[0], on_ground=True))
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check = Mock(return_value=False)
        driver._combat = Mock()
        driver.battle = Mock()
        driver.battle._plan_bound_leg.side_effect = lambda start, goal, *args, **kwargs: [start, goal]
        goal = (400., 0., 0.)
        radius = 420.

        def walk(points, action, engage, aim_distance, *args, **kwargs):
            self.assertEqual((engage, aim_distance), (radius, radius))
            position[0] = points[-1]
            kwargs['on_progress'](SimpleNamespace(position=position[0], on_ground=True), 1)

        driver._walk_navigation_points = Mock(side_effect=walk)
        action = dict(map_id=100001, target=list(goal), route_slot=2,
                      engage_distance=radius, aim_distance=8000., attack_at_goal=True)
        with (patch('tools.ssjj_mojin_actions._navigation_points', return_value=(goal, ())),
              patch.object(battle, '_aim', side_effect=battle.ChallengeBattleSettled) as aim):
            driver.observe = Mock(return_value=SimpleNamespace(victory=True))
            driver.navigate(action)
        self.assertEqual(aim.call_args.kwargs['aim_distance'], radius)

    def test_fresh_enemy_does_not_stop_movement_or_enter_clear_loop(self):
        fixture = continuity.IndustrialContinuityTests()
        driver, movement, points = fixture.walking_fixture()
        encountered = []

        def nearby(position, radius, _point):
            if position[0] >= 140 and not encountered:
                self.assertTrue(movement.forward)
                encountered.append(position)
                self.assertLess(position[0], 250)
                enemy = SimpleNamespace(dead=False, boss=False, feet=(position[0]+15, *position[1:]),
                                        center=(position[0]+15, *position[1:]))
                return battle.CombatObservation((movement.tick, position, (0., 0.), (1., 1.),
                                                 [enemy], position), movement.now)

        driver.session.nearby_frame.side_effect = nearby

        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: movement.now),
              patch.object(battle, '_aim', side_effect=AssertionError) as aim):
            driver._walk_navigation_span(points, {}, 300, 300, 'body', 'astar',
                                         required_points=tuple(points))
        aim.assert_not_called()
        self.assertEqual(len(encountered), 1)
        self.assertTrue(navigation.navigation_arrived(movement.position, points[-1], algorithm='astar'))
        self.assertFalse(movement.forward)

    def nearby_session(self, *, native_owner=True):
        session = object.__new__(battle._BattleSession)
        session._nearby_read_failures = 0
        session.pve = SimpleNamespace(SnapshotChanged=ValueError)
        session.transient_errors = (OSError,)
        session.native_single_owner = native_owner
        session.native_combat = SimpleNamespace()
        session.native_observe_frame = Mock()
        session.aim_frame = Mock(return_value=(1, fire.ORIGIN, (0., 0.), (-1., -1.),
                                               [fire.enemy(1)], fire.ORIGIN))
        return session

    def test_slow_positive_native_observation_stops_for_fresh_resampling(self):
        session = self.nearby_session()
        with patch.object(battle, 'monotonic', side_effect=[0., battle.AIM_LEASE + .01]):
            observation = session.nearby_frame(fire.ORIGIN, 300, 'body')
        self.assertIsNotNone(observation)
        self.assertEqual(observation.sampled_at, 0.)
        session.native_observe_frame.assert_not_called()
        # This is only a stop signal. Combat must read a fresh frame before fire.
        session = SimpleNamespace(**vars(session))
        session.process_input = Mock()
        session.reader = SimpleNamespace()
        session.input_guard = Mock()
        session.playback_player = None
        session.deadline = .3
        session.native_combat = SimpleNamespace(
            auto_fire=True, auto_attack=True, actions_blocked=False, clear_wait=0.,
            report_target=Mock(), tick_actions=Mock(), cancel_actions=Mock())
        session.map_room = (100001, 1, 2, 3, 4)
        now = [battle.AIM_LEASE + .01]
        session.aim_frame.return_value = (2, fire.ORIGIN, (0., 0.), (-1., -1.), [], fire.ORIGIN)
        with (patch.object(battle, 'monotonic', side_effect=lambda: now[0]),
              patch.object(battle, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)),
              patch.object(battle, 'pause_navigation'), patch.object(battle, 'update_suspended_pose'),
              patch.object(battle, 'desktop_key_down', return_value=False)):
            result = battle._aim(session, 'body', engage_distance=300, aim_distance=300,
                                initial_frame=observation.frame, initial_sampled_at=observation.sampled_at)
        self.assertEqual(result['left_press_intervals'], 0)
        self.assertTrue(session.aim_frame.called)
        self.assertFalse(any(call.kwargs.get('fire') is True for call in session.process_input.combat.call_args_list))

    def test_slow_non_native_or_negative_observation_does_not_start_combat(self):
        for owner, enemies in ((False, [fire.enemy(1)]), (True, []),
                               (True, [fire.enemy(1, dead=True)]),
                               (True, [fire.enemy(1, (1000., 0., 0.))])):
            with self.subTest(owner=owner, enemies=enemies):
                session = self.nearby_session(native_owner=owner)
                frame = list(session.aim_frame.return_value)
                frame[4] = enemies
                session.aim_frame.return_value = tuple(frame)
                with patch.object(battle, 'monotonic', side_effect=[0., battle.AIM_LEASE + .01]):
                    self.assertIsNone(session.nearby_frame(fire.ORIGIN, 300, 'body'))
