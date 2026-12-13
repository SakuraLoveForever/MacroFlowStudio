from contextlib import nullcontext
import math
from struct import pack
from types import SimpleNamespace
from threading import Event
from time import monotonic
import unittest
from unittest.mock import ANY, Mock, call, patch

from macroflow.execution import ssjj_navigation
from macroflow.execution.player import PlaybackStopped
from macroflow.execution.ssjj_navigation import TurnFeedbackTimeout
from tools import ssjj_challenge_battle as challenge


class _TransientMemoryError(RuntimeError):
    """Stand-in for the plugin's GameUnavailable/SnapshotChanged errors."""


class _ChangedSnapshot(RuntimeError):
    """Stand-in for a snapshot invalidated by a changing entity."""


def session_mock(**kwargs):
    return Mock(nearby_frame=Mock(return_value=None), **kwargs)


def observation(tick=3, position=(0, 0, 0), enemies=()):
    return challenge.CombatObservation((tick, position, (0, 0), (1, 1), list(enemies), position), 0.)


class ChallengeBattleTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None))

    def test_head_target_distance_uses_the_same_upper_body_estimate_as_aiming(self):
        lower = SimpleNamespace(boss=False, identity=1, center=(20, 0, 30), feet=(20, 0, 0))
        farther = SimpleNamespace(boss=False, identity=2, center=(45, 0, 0), feet=(45, 0, -10))
        missing = SimpleNamespace(boss=False, identity=3, center=None, feet=(10, 0, 0))
        self.assertIs(challenge._target((0, 0, 0), [lower, farther], 'center'), lower)
        self.assertIs(challenge._target((0, 0, 0), [lower, farther], 'feet'), lower)
        self.assertIs(challenge._target((0, 0, 0), [lower, farther, missing], 'head'), farther)
        self.assertIsNone(challenge._target((0, 0, 0), [missing], 'head'))

    def test_standalone_head_aim_uses_estimated_point_and_preserves_target_feedback(self):
        lower = SimpleNamespace(boss=False, identity=1, center=(80, 0, 30), feet=(80, 0, 0))
        target = SimpleNamespace(boss=False, identity=2, center=(45, 0, 0), feet=(45, 0, -10))
        camera, angles = (0, 0, 0), (0, 0)
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock(playback_player=None, pve=SimpleNamespace(SnapshotChanged=OSError))
        now = 0.0

        def advance(seconds):
            nonlocal now
            now += seconds

        session.aim_frame.side_effect = lambda _, **kwargs: (session.aim_frame.call_count, camera, angles, (1, 1),
                                                   [lower, target], camera)
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, '_AimInputs') as inputs,
              patch.object(challenge, 'aim_error', return_value=(3, 0)) as error,
              patch.object(challenge, 'send_move_relative') as move,
              patch.object(challenge, '_ChallengeAimFeedback') as feedback):
            inputs.return_value.hold_fire.return_value = False
            feedback.return_value.update.return_value = 'waiting'
            battle.aim(seconds=.04, target_point='head')

        error.assert_called_once_with(camera, angles, (45, 0, 8))
        move.assert_called_once_with(3, 0)
        feedback.assert_called_once_with((3, 0), angles, 0, target.identity, previous=None, retried=False)
        feedback.return_value.update.assert_called_once_with(angles, .02, target_id=target.identity)
        self.assertEqual(session.aim_frame.call_args_list, [call('head', include_actor_position=True)] * 2)
        inputs.return_value.close.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_navigation_combat_started_at_goal_still_visits_authored_waypoints(self):
        battle = challenge.ChallengeBattle()
        goal, waypoint = (400, 0, 20), (100, 0, 20)
        session = battle._session = session_mock(map_route_room=None)
        session.player.return_value = SimpleNamespace(position=goal, on_ground=True, client_time=1)

        def walk(_session, _origin, route, _target, *, on_progress, stop_at_goal, **_):
            self.assertEqual(route.points, [goal, waypoint, goal])
            self.assertFalse(stop_at_goal)
            on_progress(SimpleNamespace(position=waypoint, on_ground=True), 2)
            return SimpleNamespace(position=goal, on_ground=True)

        with (patch.object(challenge, '_plan_leg', side_effect=lambda a, b, *_args, **_options: [a, b]) as plan,
              patch.object(battle, '_follow_segment', side_effect=walk) as follow,
              patch.object(challenge, '_aim', side_effect=challenge.ChallengeBattleSettled()) as aim,
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight([waypoint, goal], allow_map_target=False, algorithm='astar')

        self.assertEqual(plan.call_args_list, [call(goal, waypoint, ANY, algorithm='astar'),
                                               call(waypoint, goal, ANY, algorithm='astar')])
        follow.assert_called_once()
        aim.assert_called_once_with(session, target_point='feet', use_weapon_skill=False, aim_distance=8000,
                                    station=goal, map_route=None, station_algorithm='astar')
        self.assertIsNone(session.deadline)

    def test_navigation_combat_releases_single_leg_walk_at_actual_goal(self):
        battle = challenge.ChallengeBattle()
        start, goal = (0, 0, 20), (400, 0, 20)
        session = battle._session = session_mock()
        session.player.side_effect = [
            SimpleNamespace(position=start, on_ground=True, client_time=tick) for tick in (1, 2)
        ]
        ctx = Mock()

        def walk(_ctx, route, *, on_progress, slow_walk_at_goal, **_):
            self.assertTrue(slow_walk_at_goal)
            self.assertEqual(route.points, [start, goal])
            on_progress(SimpleNamespace(position=goal, on_ground=True, client_time=3), 1)
            self.fail('Movement continued after sampling the final goal')

        def attack(session_to_aim, *, target_point, use_weapon_skill, aim_distance, station, map_route, station_algorithm):
            self.assertEqual(aim_distance, 8000)
            self.assertEqual(station_algorithm, 'astar')
            self.assertEqual(target_point, 'feet')
            self.assertFalse(use_weapon_skill)
            self.assertIs(session_to_aim, session)
            self.assertEqual(station, goal)
            self.assertIsNone(map_route)
            ctx.close.assert_called_once_with()
            raise challenge.ChallengeBattleSettled()

        with (patch.object(challenge, '_plan_leg', side_effect=lambda a, b, _, **options: [a, b]),
              patch.object(challenge, '_ChallengeRouteContext', return_value=ctx),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(challenge, '_aim', side_effect=attack),
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight([goal], allow_map_target=False, algorithm='astar')

    def test_navigation_combat_waits_through_fresh_unstable_turns_and_retries(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, goal = (0, 0, 20), (400, 0, 20)
        now = 0.
        unstable_until = challenge.TURN_RETRY_WAIT_SECONDS + .2
        contexts = [Mock(), Mock(), Mock()]

        def pose(position):
            tick = session.player.call_count
            yaw = tick % 2 if now < unstable_until else 0
            return SimpleNamespace(position=position, on_ground=True,
                                   client_time=tick, yaw=yaw, pitch=0)

        def wait(seconds):
            nonlocal now
            now += seconds

        def walk(ctx, _route, *, on_progress, **_):
            if ctx is not contexts[-1]:
                raise TurnFeedbackTimeout('转向持续变化')
            on_progress(pose(goal), 1)

        session.player.side_effect = lambda: pose(start)
        with (patch.object(challenge, '_plan_leg', return_value=[start, goal]) as plan,
              patch.object(challenge, '_ChallengeRouteContext', side_effect=contexts),
              patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=wait),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(challenge, '_aim', side_effect=challenge.ChallengeBattleSettled()) as aim,
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight([goal], allow_map_target=False, engage_distance=180, target_point='head', algorithm='astar')

        self.assertEqual(plan.call_count, 3)
        aim.assert_called_once_with(session, target_point='head', use_weapon_skill=False, aim_distance=8000,
                                    station=goal, map_route=None, station_algorithm='astar')
        self.assertGreater(now, unstable_until)
        for context in contexts:
            context.close.assert_called_once_with()

    def test_renewable_turn_recovery_stops_when_telemetry_freezes(self):
        battle = challenge.ChallengeBattle()
        session = session_mock(deadline=math.inf)
        session.player.return_value = SimpleNamespace(position=(0, 0, 20), on_ground=True,
                                                      client_time=8, yaw=0, pitch=0)
        now = 0.

        def wait(seconds):
            nonlocal now
            now += seconds

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=wait),
              self.assertRaises(TurnFeedbackTimeout)):
            battle._wait_for_stable_pose(session, renew_on_fresh=True)

        self.assertAlmostEqual(now, challenge.TURN_RETRY_WAIT_SECONDS)

    def test_challenge_aim_releases_unlocked_cursor_and_reacquires_only_on_new_tick(self):
        enemy = SimpleNamespace(boss=False, identity=1, feet=(40, 0, 0))
        session = session_mock(deadline=.09, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot),
                       playback_player=None)
        frame = (10, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0))
        session.aim_frame.side_effect = [
            frame, challenge._CursorUnlocked(), frame, (11, *frame[1:]), (12, *frame[1:-1], []),
        ]
        now = 0.
        events = []

        def wait(seconds):
            nonlocal now
            now += seconds

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=wait),
              patch.object(challenge, 'send_button', side_effect=lambda _, down:
                           events.append((session.aim_frame.call_count, down))),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_move_relative') as move):
            challenge._aim(session)

        self.assertEqual(events, [(1, True), (2, False), (4, True), (5, False)])
        move.assert_not_called()

    def test_challenge_aim_empty_duplicate_tick_releases_without_reengaging_until_fresh(self):
        enemy = SimpleNamespace(boss=False, identity=1, feet=(40, 0, 0))
        for use_skill in (False, True):
            with self.subTest(use_skill=use_skill):
                session = session_mock(deadline=.07, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot),
                               playback_player=None)
                frame = (10, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0))
                session.aim_frame.side_effect = [frame, (*frame[:4], [], frame[5]), frame, (11, *frame[1:])]
                now = 0.
                events = []

                def wait(seconds):
                    nonlocal now
                    now += seconds

                with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
                      patch.object(challenge, 'sleep', side_effect=wait),
                      patch.object(challenge, '_AimInputs') as lease,
                      patch.object(challenge, 'send_move_relative') as move):
                    inputs = lease.return_value
                    inputs.hold_fire.side_effect = lambda **_: events.append((session.aim_frame.call_count, 'fire'))
                    release = inputs.release if use_skill else inputs.release_fire
                    release.side_effect = lambda *_: events.append((session.aim_frame.call_count, 'release'))
                    challenge._aim(session, use_weapon_skill=use_skill)
                self.assertEqual(events, [(1, 'fire'), (2, 'release'), (4, 'fire')])
                move.assert_not_called()

    def test_f12_stops_aim_while_the_cursor_is_unlocked(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.shared, session.room, session.game, session.data = 1, 2, 3, 4
        session.reader = Mock()
        session.playback_player = None
        session.deadline = math.inf
        session.transient_errors = (_TransientMemoryError,)
        session.pve = SimpleNamespace(SnapshotChanged=_ChangedSnapshot)
        session.active = Mock()
        session.player = Mock()
        session.has_focus = Mock(return_value=True)
        session.control = object()
        stopped = False

        def wait(_seconds):
            nonlocal stopped
            stopped = True

        with (patch.object(challenge, '_int', return_value=1),
              patch.object(challenge, 'desktop_key_down', side_effect=lambda key: stopped),
              patch.object(challenge, 'sleep', side_effect=wait),
              patch.object(session, 'aim_frame') as frame,
              patch.object(challenge, 'send_button') as button,
              self.assertRaisesRegex(challenge.ChallengeStopped, '指定停止')):
            challenge._aim(session)

        frame.assert_not_called()
        button.assert_not_called()
        session.player.assert_called_once_with()

    def test_goal_aim_releases_fire_before_returning_to_navigation(self):
        goal = (100, 0, 20)
        moved = SimpleNamespace(position=(150, 0, 20), on_ground=True)
        enemy = SimpleNamespace(boss=False, identity=1, feet=(140, 0, 20))
        session = session_mock(deadline=1, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot),
                       playback_player=None)
        session.aim_frame.side_effect = [
            (tick, goal, (0, 0), (-.1, -.1), [enemy], actor)
            for tick, actor in ((1, SimpleNamespace(position=goal, on_ground=True)), (2, moved))
        ]
        with (patch.object(challenge, 'monotonic', return_value=0),
              patch.object(challenge, 'sleep'),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_button') as button,
              patch.object(challenge, 'send_move_relative') as move,
              self.assertRaises(challenge._StationDisplaced) as displaced):
            challenge._aim(session, station=goal)

        self.assertIs(displaced.exception.sample, moved)
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])
        move.assert_not_called()

    def test_navigation_replans_only_to_the_active_goal_after_displacement(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self._check_navigation_replans_only_to_the_active_goal_after_displacement(algorithm)

    def _check_navigation_replans_only_to_the_active_goal_after_displacement(self, algorithm):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        old_goal, new_goal = (300, 0, 20), (400, 0, 20)
        moved = SimpleNamespace(position=(260, 0, 20), on_ground=True, client_time=7)
        session.player.return_value = moved
        with (patch.object(battle, '_run_route', return_value=[{'target': new_goal, 'points': [old_goal, new_goal]}]) as route,
              patch.object(challenge, '_aim', side_effect=[challenge._StationDisplaced(moved),
                                                         challenge.ChallengeBattleSettled()]) as aim,
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight([old_goal], allow_map_target=False, algorithm=algorithm, corridor_tolerance=92.5)

        self.assertEqual(route.call_args_list, [
            call(session, [old_goal], False, None, map_route=None, stop_at_goal=True,
                 engage_distance=300, aim_distance=8000, target_point='feet', algorithm=algorithm, resume_nearest=False,
                 respawn_targets=[old_goal], replan_on_displacement=False, corridor_tolerance=92.5),
            call(session, [new_goal], False, moved, map_route=None, stop_at_goal=True,
                 engage_distance=300, aim_distance=8000, target_point='feet', algorithm=algorithm, resume_nearest=False,
                 respawn_targets=[new_goal], replan_on_displacement=False, corridor_tolerance=92.5),
        ])
        self.assertEqual(aim.call_args_list, [call(session, target_point='feet', use_weapon_skill=False, aim_distance=8000,
                                                   station=new_goal, map_route=None, station_algorithm=algorithm)] * 2)

    def test_challenge_aim_uses_weapon_skill_only_while_a_target_is_present(self):
        enemy = SimpleNamespace(boss=False, identity=1, feet=(40, 0, 0))
        session = session_mock(deadline=.045, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot),
                       playback_player=None)
        session.aim_frame.side_effect = [
            (tick, (0, 0, 0), (0, 0), (-.1, -.1), enemies, (0, 0, 0))
            for tick, enemies in enumerate(([], [enemy], []), start=1)
        ]
        now = 0.
        events = []

        def wait(seconds):
            nonlocal now
            now += seconds

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=wait),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_button'),
              patch.object(challenge, 'send_key', side_effect=lambda key, down:
                           events.append((session.aim_frame.call_count, key, down)))):
            challenge._aim(session, use_weapon_skill=True)

        self.assertEqual(events, [(2, challenge.VK_E, True), (3, challenge.VK_E, False)])

    def test_background_fire_and_weapon_skill_use_the_same_lease_and_rejection_clears_held(self):
        session = SimpleNamespace(deadline=monotonic() + 60, playback_player=None,
                                  process_input=Mock())
        session.process_input.combat.side_effect = [True, True, False]
        with (patch.object(challenge, '_check_aim_control'), patch.object(challenge, 'Thread')):
            inputs = challenge._AimInputs(session)
            try:
                self.assertTrue(inputs.hold_fire(fresh_until=session.deadline))
                self.assertTrue(inputs.pulse_skill(fresh_until=session.deadline))
                self.assertFalse(inputs.hold_fire(fresh_until=session.deadline))
                self.assertFalse(inputs.held)
            finally:
                inputs.close()
        self.assertEqual(session.process_input.combat.call_args_list, [
            call(fire=True, skill=False, lease_ms=180), call(fire=True, skill=True, lease_ms=180),
            call(fire=True, skill=True, lease_ms=180),
        ])

    def test_input_guard_that_outlasts_the_snapshot_blocks_the_stale_input(self):
        for slow_check, use_skill, fire_count in ((1, True, 0), (2, True, 1), (1, False, 0)):
            with self.subTest(slow_check=slow_check, use_skill=use_skill):
                now, checks = 0., 0
                session = session_mock(deadline=.21, playback_player=None, process_input=Mock(),
                               pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot))
                enemy = SimpleNamespace(boss=False, identity=1, feet=(30, 0 if use_skill else 30, 0))
                session.aim_frame.return_value = (1, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0))

                def advance(seconds):
                    nonlocal now
                    now += seconds

                def check(_session):
                    nonlocal checks
                    checks += 1
                    if checks == slow_check:
                        advance(.20)

                with (patch.object(challenge, 'Thread'),
                      patch.object(challenge, 'monotonic', side_effect=lambda: now),
                      patch.object(challenge, 'sleep', side_effect=advance),
                      patch.object(challenge, '_check_aim_control', side_effect=check)):
                    challenge._aim(session, use_weapon_skill=use_skill)

                self.assertEqual(checks, slow_check)
                self.assertEqual(session.process_input.combat.call_args_list,
                                 [call(fire=True, skill=False, lease_ms=180)] * fire_count)
                session.process_input.turn.assert_not_called()

    def test_watchdog_releases_an_expired_lease_before_trying_the_slow_guard(self):
        route = Mock()
        session = SimpleNamespace(playback_player=None, deadline=10., process_input=route)
        with (patch.object(challenge, 'Thread'), patch.object(challenge, 'monotonic', return_value=1.),
              patch.object(challenge, '_check_aim_control') as check):
            inputs = challenge._AimInputs(session)
            inputs.done = Mock()
            inputs.done.wait.side_effect = [False, True]
            inputs.held, inputs.expiry = True, 1.
            inputs._watch()
        route.release_combat.assert_called_once_with()
        check.assert_not_called()
        self.assertFalse(inputs.held)

    def test_watchdog_does_not_hold_release_lock_during_the_guard(self):
        route = Mock()
        session = SimpleNamespace(playback_player=None, deadline=10., process_input=route)
        with patch.object(challenge, 'Thread'), patch.object(challenge, 'monotonic', return_value=1.):
            inputs = challenge._AimInputs(session)
            inputs.done = Mock()
            inputs.done.wait.side_effect = [False, True]
            inputs.held, inputs.expiry = True, 2.

            def check(_session):
                self.assertTrue(inputs.lock.acquire(blocking=False))
                inputs.lock.release()
                inputs.release('停止')

            with patch.object(challenge, '_check_aim_control', side_effect=check):
                inputs._watch()
        route.release_combat.assert_called_once_with()
        self.assertIsNone(inputs.error)
        self.assertEqual(inputs.fire_release_reason, '停止')

    def test_aim_trace_distinguishes_unusable_head_points_from_an_empty_snapshot(self):
        camera = (0, 0, 0)
        valid = SimpleNamespace(boss=False, identity=2, feet=(40, 0, 0), center=(40, 0, 20))
        unusable = SimpleNamespace(boss=False, identity=1, feet=(40, 0, 0), center=None)
        session = session_mock(deadline=2.5, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot))
        session.aim_frame.side_effect = [
            (tick, camera, (0, 0), (-.1, -.1), enemies, camera)
            for tick, enemies in enumerate(([valid], [unusable], [], [valid], []), start=1)
        ]
        now = 0.

        def wait(_seconds):
            nonlocal now
            now += .5

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=wait),
              patch.object(challenge, '_session_checkpoint', return_value=False),
              patch.object(challenge, '_check_aim_control'), patch.object(challenge, 'Thread'),
              patch.object(challenge, '_aim_paused', return_value=False),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'send_button'), patch.object(challenge, 'send_move_relative')):
            challenge._aim(session, target_point='head')

        traces = [record.args[0] for record in session.playback_player._trace.call_args_list]
        self.assertTrue(any('按下左键' in line and '目标 2' in line for line in traces))
        self.assertTrue(any('有怪物但没有有效瞄准点' in line and '怪物 1 个' in line for line in traces))
        self.assertTrue(any('当前快照没有怪物' in line and '怪物 0 个' in line for line in traces))

    def test_same_room_is_the_only_positive_settlement(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.reader = Mock()
        session.reader.map_id.return_value = challenge.MAP_ID
        session.reader.read.return_value = b'\x00'
        session.reader.ptr.side_effect = {1: 10, 2: 20, 3: 30}.__getitem__
        session.shared_slot, session.room_slot, session.data_slot = 1, 2, 3
        session.shared, session.room, session.data, session.game = 10, 20, 30, 40
        session.result = 50
        session.room_data = 60
        session.map_route_room = None
        session.expected_process = None
        session.combat_room = session.map_room
        session.check_room = Mock()
        with (patch.object(challenge, '_int', return_value=challenge.RACE_TYPE),
              patch.object(challenge, '_battle_status', return_value=(False, True)) as status):
            with self.assertRaises(challenge.ChallengeBattleSettled):
                session._active_once()
            session.check_room.assert_called_once_with()
            status.assert_called_once_with(session.reader, session.game, session.result)
            status.reset_mock()
            session.game = 41
            with self.assertRaises(challenge.ChallengeStopped) as stopped:
                session._active_once()
            self.assertNotIsInstance(stopped.exception, challenge.ChallengeBattleSettled)
            status.assert_not_called()

    def test_active_retries_a_transient_memory_invalidation(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.transient_errors = (_TransientMemoryError,)
        attempts = []

        def active_once():
            attempts.append(1)
            if len(attempts) < 3:
                raise _TransientMemoryError('无效的游戏内存范围')

        session._active_once = active_once
        with patch.object(challenge, 'sleep') as wait:
            session.active()

        self.assertEqual(len(attempts), 3)
        self.assertEqual(wait.call_count, 2)

    def test_active_rebinds_stale_pointers_after_the_retry_budget(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.transient_errors = (_TransientMemoryError,)
        session._active_once = Mock(side_effect=[
            *([_TransientMemoryError('无效的游戏内存范围')] * 5), None,
        ])
        session._bind = Mock()
        with patch.object(challenge, 'sleep'):
            session.active()
        self.assertEqual(session._active_once.call_count, 6)
        session._bind.assert_called_once_with()

    def test_active_reports_one_clear_error_when_rebinding_does_not_help(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.transient_errors = (_TransientMemoryError,)
        session._active_once = Mock(side_effect=_TransientMemoryError('无效的游戏内存范围'))
        session._bind = Mock()
        with patch.object(challenge, 'sleep'):
            with self.assertRaisesRegex(challenge.ChallengeStopped,
                                        '读取挑战对局状态失败.*已重试 5 次.*无效的游戏内存范围'):
                session.active()
        self.assertEqual(session._active_once.call_count, 10)
        session._bind.assert_called_once_with()

    def test_input_guard_retries_a_transient_control_read(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.transient_errors = (_TransientMemoryError,)
        session.check_input_window = Mock()
        session.reader = Mock()
        session.control = object()
        with (patch.object(challenge, '_int',
                           side_effect=[_TransientMemoryError('无效的游戏内存范围'), 0]) as read,
              patch.object(challenge, 'sleep')):
            session.input_guard()
        self.assertEqual(read.call_count, 2)

    def test_player_retries_a_transient_snapshot_change(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.transient_errors = (_TransientMemoryError,)
        session.active = Mock()
        sample = SimpleNamespace(map_id=challenge.MAP_ID, dead=False)
        session.reader = Mock()
        session.reader.snapshot.side_effect = [_TransientMemoryError('无效的游戏内存范围'), sample]
        with patch.object(challenge, 'sleep'):
            self.assertIs(session.player(), sample)
        self.assertEqual(session.reader.snapshot.call_count, 2)

    def test_entry_retries_a_transient_battle_reader_open(self):
        reader = Mock(pid=10)
        session = SimpleNamespace(reader=reader, active=session_mock(), has_focus=Mock(return_value=True))
        plugin = SimpleNamespace(
            __name__='plugin',
            SSJJReader=Mock(side_effect=[_TransientMemoryError('无效的游戏内存范围'), reader]),
            GameUnavailable=_TransientMemoryError, SnapshotChanged=_TransientMemoryError,
        )
        with (patch.object(challenge, 'import_plugin', return_value=plugin),
              patch.object(challenge, 'import_module'),
              patch.object(challenge, '_BattleSession', return_value=session) as factory,
              patch.object(challenge, 'sleep')):
            battle = challenge.ChallengeBattle(wait_focus=0, dry_run=True)
            with battle as opened:
                self.assertIs(opened, battle)

        self.assertEqual(plugin.SSJJReader.call_count, 2)
        factory.assert_called_once_with(
            reader, ANY, expected_process=None, player=None, map_id=47, race_type=None,
            transient_errors=(_TransientMemoryError, _TransientMemoryError),
            focus_handler=ANY,
        )
        session.active.assert_called_once_with()
        reader.close.assert_called_once_with()

    def open_battle(self, *, dry_run=False, foreground=18, owner_pid=10):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.playback_player = None
        session.shared, session.room, session.game, session.data = 20, 21, 22, 23
        session.reader = Mock(pid=10)
        session.reader.game_window.return_value = 92
        session.reader.user.GetForegroundWindow.return_value = foreground
        session.reader._window_pid.side_effect = lambda hwnd: owner_pid if hwnd == 92 else 44
        session.reader._battle_children.return_value = []
        session.active = Mock()
        ticks = [0]

        def sample():
            ticks[0] += 1
            return SimpleNamespace(client_time=ticks[0], map_id=challenge.MAP_ID, dead=False, on_ground=True)

        session.player = Mock(side_effect=sample)
        plugin = SimpleNamespace(__name__='plugin', SSJJReader=lambda: session.reader,
                                 GameUnavailable=_TransientMemoryError,
                                 SnapshotChanged=_TransientMemoryError)
        session.pve = plugin
        self.enterContext(patch.object(challenge, 'import_plugin', return_value=plugin))
        self.enterContext(patch.object(challenge, 'import_module'))
        self.enterContext(patch.object(challenge, '_BattleSession', return_value=session))
        return challenge.ChallengeBattle(wait_focus=0, dry_run=dry_run), session

    def test_workspace_entry_uses_process_input_without_foreground_or_desktop_guard(self):
        battle, session = self.open_battle()
        private = Mock()
        workspace = Mock()
        workspace.verify.return_value = True
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=workspace),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', return_value=private) as open_input,
              patch.object(challenge, 'activate_window', side_effect=AssertionError('OS activation')),
              patch.object(challenge, '_focus_window', side_effect=AssertionError('OS focus')),
              patch.object(challenge, 'desktop_key_down', return_value=False)):
            with battle:
                self.assertIs(session.process_input, private)
                self.assertTrue(open_input.call_args.kwargs['background_check']())
            private.close.assert_called_once()
        session.reader.close.assert_called_once()

    def test_no_focus_without_workspace_uses_desktop_process_input(self):
        from threading import Event
        player = SimpleNamespace(paused=False, stop_event=Event(), wait_while_paused=lambda: None,
                                 _background_no_focus=True, _log_event=lambda *a: None)
        battle, session = self.open_battle()
        battle.player = player
        private = Mock()
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None),
              patch('macroflow.execution.ssjj_rift_input.open_desktop_input', return_value=private) as open_input,
              patch.object(challenge, 'activate_window', side_effect=AssertionError('OS activation')),
              patch.object(challenge, '_focus_window', side_effect=AssertionError('OS focus')),
              patch.object(challenge, 'desktop_key_down', return_value=False)):
            with battle:
                self.assertIs(session.process_input, private)
                self.assertEqual(open_input.call_args.args[1], session.reader)
            private.close.assert_called_once()
        session.reader.close.assert_called_once()

    def test_workspace_initialization_failure_closes_reader_without_foreground_fallback(self):
        battle, session = self.open_battle()
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=Mock()),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', side_effect=RuntimeError('attach failed')),
              patch.object(challenge, 'activate_window', side_effect=AssertionError('OS activation'))):
            with self.assertRaisesRegex(RuntimeError, 'attach failed'):
                battle.__enter__()
        session.reader.close.assert_called_once()

    def test_failed_workspace_startup_clears_session_and_closes_reader_when_detach_is_pending(self):
        from macroflow.execution.adventure_background_guard import BattleGuardCleanupPending
        battle, session = self.open_battle()
        process_input = Mock()
        process_input.close.side_effect = BattleGuardCleanupPending('input detach pending')
        with (patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=Mock()),
              patch('macroflow.execution.ssjj_rift_input.open_workspace_input', return_value=process_input),
              patch.object(battle, '_wait_for_telemetry', side_effect=RuntimeError('telemetry failed')),
              patch.object(challenge, 'activate_window', side_effect=AssertionError('OS activation'))):
            with self.assertRaisesRegex(BattleGuardCleanupPending, 'input detach pending'):
                battle.__enter__()
        self.assertIsNone(battle._session)
        session.reader.close.assert_called_once()
        process_input.close.assert_called_once()

    def test_live_entry_activates_battle_window_before_starting(self):
        battle, session = self.open_battle()
        session.reader._window_pid.side_effect = lambda hwnd: 44
        session.reader._battle_children.side_effect = lambda hwnd: [93] if hwnd == 92 else []

        def activate(hwnd):
            session.active.assert_called()
            session.reader.user.GetForegroundWindow.return_value = hwnd
            return False

        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'activate_window', create=True, side_effect=activate) as activate_window,
              battle):
            activate_window.assert_called_once_with(92)
            self.assertTrue(session.has_focus())

    def test_live_entry_refuses_a_window_from_another_battle_process(self):
        battle, session = self.open_battle(owner_pid=88)
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'activate_window', create=True) as activate_window,
              self.assertRaisesRegex(challenge.ChallengeStopped, '战斗端窗口')):
            with battle:
                self.fail('Opened a session with a different battle process')
        activate_window.assert_not_called()
        session.reader.close.assert_called_once_with()

    def test_live_entry_refuses_a_replaced_or_different_confirmed_battle(self):
        _, session = self.open_battle()
        for pid, running in ((11, True), (10, False)):
            with self.subTest(pid=pid, running=running):
                session.reader.close.reset_mock()
                process = Mock(pid=pid)
                process.is_running.return_value = running
                battle = challenge.ChallengeBattle(expected_process=process)
                with (patch.object(challenge, 'activate_window') as activate,
                      self.assertRaisesRegex(challenge.ChallengeStopped, '已确认的房间')):
                    with battle:
                        self.fail('Opened a different battle process')
                activate.assert_not_called()
                session.active.assert_not_called()
                session.reader.close.assert_called_once_with()

    def test_live_entry_stops_when_windows_does_not_give_window_focus(self):
        battle, session = self.open_battle()
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'activate_window', create=True, return_value=True) as activate_window,
              self.assertRaisesRegex(challenge.ChallengeStopped, '前台')):
            with battle:
                self.fail('Opened a session while another window was foreground')
        activate_window.assert_called_once_with(92)
        session.reader.close.assert_called_once_with()
        self.assertIsNone(battle._session)

    def test_live_entry_honors_stop_before_foreground_request(self):
        battle, session = self.open_battle()
        with (patch.object(challenge, 'desktop_key_down', return_value=True),
              patch.object(challenge, 'activate_window', create=True) as activate_window,
              self.assertRaisesRegex(challenge.ChallengeStopped, '停止')):
            with battle:
                self.fail('Opened a session after F12')
        activate_window.assert_not_called()
        session.reader.close.assert_called_once_with()

    def test_action_owned_battle_activates_the_battle_window(self):
        _, session = self.open_battle()
        player = Mock()
        battle = challenge.ChallengeBattle(player=player)

        def activate(hwnd):
            session.reader.user.GetForegroundWindow.return_value = hwnd
            return True

        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'activate_window', side_effect=activate) as activate_window,
              battle):
            self.assertTrue(session.has_focus())

        activate_window.assert_called_once_with(92)
        self.assertGreaterEqual(session.player.call_count, 2)
        session.reader.close.assert_called_once_with()

    def test_check_input_window_reacquires_focus_before_stopping(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.playback_player = None
        session.deadline = float('inf')
        session.active = Mock()
        session.has_focus = Mock(side_effect=[False, True])
        session.focus_handler = Mock()
        with patch.object(challenge, 'desktop_key_down', return_value=False):
            session.check_input_window()
        session.focus_handler.assert_called_once_with()

    def test_action_owned_route_releases_movement_before_waiting_for_pause(self):
        session = session_mock()
        player = session.playback_player = Mock(paused=True, stop_event=Event(), _held_keys={87})
        with patch.object(challenge._ChallengeRouteContext, '_watch'):
            ctx = challenge._ChallengeRouteContext(session)
        order = Mock()
        player.wait_while_paused = order.wait
        player._poll_guards = order.guards
        player._settle_after_guard = order.settle
        session.input_guard = order.check
        with patch('macroflow.input.wininput.send_key', order.key):
            try:
                ctx._walk_key = 87
                ctx.checkpoint()
                self.assertEqual([entry[0] for entry in order.mock_calls],
                                 ['key', 'wait', 'guards', 'settle', 'check'])
                self.assertEqual(order.key.call_args.args, (87, False))
                self.assertNotIn(87, player._held_keys)
            finally:
                ctx.close()

    def test_dry_entry_does_not_activate(self):
        battle, session = self.open_battle(dry_run=True)
        with (patch.object(challenge, 'desktop_key_down') as stop,
              patch.object(challenge, 'activate_window', create=True) as activate_window,
              battle):
            stop.assert_not_called()
            session.reader.game_window.assert_not_called()
            activate_window.assert_not_called()

    def test_focused_entry_does_not_activate_again_when_action_loses_focus(self):
        battle, session = self.open_battle(foreground=92)
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'activate_window', create=True) as activate_window,
              patch.object(challenge, '_int', return_value=0), battle):
            session.reader.game_window.reset_mock()
            activate_window.reset_mock()
            session.reader.user.GetForegroundWindow.return_value = 18
            session.control = object()
            with self.assertRaisesRegex(challenge.ChallengeStopped, '前台'):
                battle.aim()
            session.reader.game_window.assert_not_called()
            activate_window.assert_not_called()

    def test_dry_run_keeps_exact_target_and_sends_no_input(self):
        start, target = (1, 2, 3), (11, 22, 33)
        battle = challenge.ChallengeBattle(dry_run=True)
        sample = SimpleNamespace(position=start, on_ground=True, client_time=1)
        battle._session = session_mock()
        battle._session.player.return_value = sample
        with (patch.object(challenge, '_plan', return_value=[start, target]) as plan,
              patch.object(ssjj_navigation, 'follow_route') as walk,
              patch.object(challenge, 'send_button') as send):
            result = battle.navigate(*target, algorithm='astar')
            self.assertEqual(result, {'target': target, 'points': [start, target],
                                      'arrived': False, 'position': start})
            self.assertEqual(plan.call_args.args[:2], (start, target))
            walk.assert_not_called()
            send.assert_not_called()
            battle._session.has_focus.assert_not_called()

    def test_dry_route_chains_from_actual_planner_endpoints(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        start, first, second = (0, 0, 20), (100, 0, 20), (200, 0, 20)
        snapped_first, snapped_second = (104, 0, 24), (197, 0, 25)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)
        with (patch.object(challenge, '_plan', side_effect=[
                [start, snapped_first], [snapped_first, snapped_second]]) as plan,
              patch.object(ssjj_navigation, 'follow_route') as walk,
              patch.object(challenge, 'desktop_key_down', return_value=False)):
            segments = battle.navigate_route([start, first, second], algorithm='astar')

        self.assertEqual(plan.call_args_list, [
            call(start, first, session.active), call(snapped_first, second, session.active),
        ])
        self.assertEqual([(segment['start'], segment['end']) for segment in segments], [
            (start, start), (start, snapped_first), (snapped_first, snapped_second),
        ])
        session.player.assert_called_once_with()
        session.input_guard.assert_not_called()
        walk.assert_not_called()

    def test_live_route_joins_planned_legs_in_one_walk(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, first, second = (0, 0, 20), (100, 0, 20), (200, 0, 30)
        snapped_first = (105, 0, 20)
        passage = (109, 0, 22)
        session.player.side_effect = [
            SimpleNamespace(position=position, on_ground=True, client_time=tick)
            for tick, position in enumerate((start, start, second))
        ]

        def follow(_ctx, route, **kwargs):
            self.assertEqual(route.points, [start, snapped_first, second])
            self.assertEqual(plan.call_count, 2)  # Preflight both legs before movement.
            kwargs['on_progress'](SimpleNamespace(position=passage, on_ground=True), 2)
            return session.player()

        with (patch.object(challenge, '_plan', side_effect=[
                [start, snapped_first], [snapped_first, second]]) as plan,
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow) as walk):
            segments = battle.navigate_route([first, second], algorithm='astar')

        self.assertEqual(plan.call_args_list, [
            call(start, first, session.input_guard), call(snapped_first, second, session.input_guard),
        ])
        self.assertEqual([(segment['start'], segment['end']) for segment in segments], [
            (start, passage), (snapped_first, second),
        ])
        self.assertTrue(all(segment['arrived'] for segment in segments))
        walk.assert_called_once()
        self.assertTrue(walk.call_args.kwargs['planar_arrival'])
        self.assertFalse(walk.call_args.kwargs['pace_steep_descents'])
        self.assertEqual(walk.call_args.kwargs['required_indices'], {1})
        self.assertIsNone(session.deadline)

    def test_live_arrival_uses_strict_planar_radius_without_height_or_grounding(self):
        start, target = (0, 0, 20), (100, 0, 20)
        for position, grounded in (((150, 0, 20), True), ((149, 0, 150), False)):
            with self.subTest(position=position, grounded=grounded):
                battle = challenge.ChallengeBattle()
                session = battle._session = session_mock()
                session.player.side_effect = [
                    SimpleNamespace(position=start, on_ground=True, client_time=1),
                    SimpleNamespace(position=start, on_ground=True, client_time=2),
                    SimpleNamespace(position=position, on_ground=grounded, client_time=3),
                ]
                with (patch.object(challenge, '_plan', return_value=[start, target]),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=lambda *a, **k: session.player())):
                    if grounded:
                        with self.assertRaisesRegex(challenge.ChallengeStopped, '未确认角色到达指定路线终点'):
                            battle.navigate(*target, algorithm='astar')
                    else:
                        self.assertTrue(battle.navigate(*target, algorithm='astar')['arrived'])

    def test_route_uses_first_complete_candidate_even_if_entry_has_a_detour(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 10), (5, 0, 10), (100, 0, 40), (200, 0, 40)
        snapped_second = (104, 0, 40)
        detour = (0, 150, 10)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)
        paths = {
            (start, first): [start, detour, first],
            (first, second): [first, snapped_second],
            (start, second): [start, snapped_second],
            (snapped_second, goal): [snapped_second, goal],
        }
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, '_plan', side_effect=lambda a, b, _: paths[a, b]) as plan,
              patch.object(ssjj_navigation, 'follow_route') as walk):
            segments = battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm='astar')

        self.assertEqual([segment['target'] for segment in segments], [first, second, goal])
        self.assertEqual([segment['segment'] for segment in segments], [1, 2, 3])
        self.assertEqual(segments[1]['end'], segments[2]['start'])
        self.assertEqual(plan.call_args_list, [
            call(start, first, ANY),
            call(first, second, ANY),
            call(snapped_second, goal, ANY),
        ])
        session.player.assert_called_once_with()
        session.input_guard.assert_not_called()
        walk.assert_not_called()

    def test_route_uses_second_entry_when_first_suffix_is_blocked(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 10), (200, 0, 10), (100, 0, 40), (200, 200, 40)
        good_end, bad_end = (104, 0, 40), (96, 0, 40)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)
        paths = {
            (start, first): [start, first],
            (first, second): [first, bad_end],
            (good_end, goal): [good_end, goal],
            (start, second): [start, good_end],
        }

        def plan(start, target, checkpoint):
            if (start, target) == (bad_end, goal):
                raise challenge.NoCompleteRoute('后续有障碍')
            return paths[start, target]

        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, '_plan', side_effect=plan)):
            segments = battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm='astar')

        self.assertEqual([segment['target'] for segment in segments], [second, goal])
        self.assertEqual([segment['segment'] for segment in segments], [2, 3])
        self.assertEqual(segments[-1]['start'], good_end)

    def test_route_has_no_movement_when_neither_entry_has_a_complete_suffix(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 10), (200, 0, 10), (100, 0, 40), (200, 200, 40)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)

        def plan(start, target, checkpoint):
            if target == goal:
                raise challenge.NoCompleteRoute('终点有障碍')
            return [start, target]

        with (patch.object(challenge, '_plan', side_effect=plan),
              patch.object(ssjj_navigation, 'follow_route') as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '第 3 段.*终点有障碍')):
            battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm='astar')

        walk.assert_not_called()
        self.assertIsNone(session.deadline)

    def test_route_does_not_treat_planner_fault_as_an_unreachable_entry(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        session.player.return_value = SimpleNamespace(position=(0, 0, 20), on_ground=True)
        with (patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, '_plan', side_effect=RuntimeError('导航进程故障')) as plan,
              patch.object(ssjj_navigation, 'follow_route') as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '导航进程故障')):
            battle.navigate_route([(100, 0, 20), (200, 0, 20), (300, 0, 20)], allow_skip_first=True, algorithm='astar')

        plan.assert_called_once()
        walk.assert_not_called()

    def test_dry_entry_preflight_honors_f12(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        with (patch.object(challenge, 'desktop_key_down', return_value=True),
              patch.object(challenge, '_plan') as plan,
              patch.object(ssjj_navigation, 'follow_route') as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '停止')):
            battle.navigate_route([(100, 0, 20), (200, 0, 20), (300, 0, 20)], allow_skip_first=True, algorithm='astar')

        session.player.assert_not_called()
        session.input_guard.assert_not_called()
        plan.assert_not_called()
        walk.assert_not_called()

    def test_route_does_not_bypass_the_only_waypoint(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        start, first, goal = (0, 0, 20), (100, 0, 20), (200, 0, 20)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)
        with patch.object(challenge, '_plan', side_effect=[[start, first], [first, goal]]) as plan:
            segments = battle.navigate_route([first, goal], allow_skip_first=True, algorithm='astar')
        self.assertEqual([segment['target'] for segment in segments], [first, goal])
        self.assertEqual(plan.call_count, 2)

    def test_route_reselects_after_death_and_releases_movement_before_respawn(self):
        self._run_respawn_navigation(map_id=47, algorithm='astar')

    def test_generic_map_respawn_keeps_the_selected_algorithm_and_releases_movement(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self._run_respawn_navigation(map_id=100001, algorithm=algorithm)

    def test_normal_navigation_rejoins_the_nearest_waypoint_after_each_death(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, respawn_one, respawn_two = (0, 0, 20), (299, 0, 20), (406, 0, 20)
        route_points = [(100, 0, 20), (299, 0, 220), (300, 0, 20), (400, 0, 20), (500, 0, 20)]
        expected_walks = [[start, *route_points], [respawn_one, *route_points[2:]],
                          [respawn_two, route_points[-1]]]
        walks = []

        def pose(position):
            return SimpleNamespace(position=position, on_ground=True, client_time=1)

        def plan(start, target, checkpoint, *, algorithm, query=None):
            if start == respawn_two and target == route_points[3]:
                raise challenge.NoCompleteRoute('最近点不可达')
            return [start, target]

        def walk(session, origin, route, target, *, on_progress, **kwargs):
            walks.append(route.points)
            if len(walks) < len(expected_walks):
                raise challenge.RouteActorDead('死亡')
            for index, point in enumerate(route.points[1:-1], 1):
                on_progress(pose(point), index + 1)
            return pose(target)

        session.player.return_value = pose(start)
        with (patch.object(battle, '_route_map_scope', return_value=nullcontext()),
              patch.object(battle, '_plan_bound_leg', side_effect=plan),
              patch.object(battle, '_follow_segment', side_effect=walk),
              patch.object(battle, '_wait_for_respawn', side_effect=[pose(respawn_one), pose(respawn_two)]) as wait):
            segments = battle.navigate_route(route_points, allow_map_target=True)

        self.assertEqual(walks, expected_walks)
        self.assertEqual([segment['target'] for segment in segments], route_points[-1:])
        self.assertEqual(wait.call_count, 2)

    def test_displacement_replans_directly_to_final_goal_until_actual_death(self):
        start, first, second, goal = [(x, 0, 10) for x in (0, 50, 200, 500)]
        moved, moved_again, respawn = (80, 200, 10), (100, 300, 10), (190, 0, 10)

        def pose(position, tick):
            return SimpleNamespace(position=position, on_ground=True, client_time=tick)

        for method in ('navigate_route', 'navigate_and_fight'):
            for algorithm in ('astar', 'dijkstra'):
                with self.subTest(method=method, algorithm=algorithm):
                    player = Mock()
                    battle = challenge.ChallengeBattle(player=player)
                    session = battle._session = session_mock()
                    session.player.return_value = pose(start, 10)
                    walks = []

                    def walk(_session, _origin, route, target, *, on_progress, replan_on_displacement, **_options):
                        self.assertTrue(replan_on_displacement)
                        walks.append(route.points)
                        if len(walks) == 1:
                            raise ssjj_navigation.NavigationRouteDisplaced('偏离路线', client_time=20)
                        if len(walks) == 2:
                            raise ssjj_navigation.WalkStalled('已确认卡住', moved, goal, client_time=40)
                        if len(walks) == 3:
                            raise challenge.RouteActorDead('死亡')
                        for index, point in enumerate(route.points[1:-1], 1):
                            on_progress(pose(point, 70), index + 1)
                        return pose(target, 80)

                    with (patch.object(battle, '_plan_bound_leg', side_effect=lambda a, b, *_args, **_kw: [a, b]) as plan,
                          patch.object(battle, '_follow_segment', side_effect=walk),
                          patch.object(battle, '_wait_for_route_ready',
                                       side_effect=(pose(moved, 21), pose(moved_again, 41))) as ready,
                          patch.object(battle, '_wait_for_respawn', return_value=pose(respawn, 60)) as revived,
                          patch.object(challenge, '_aim', side_effect=challenge.ChallengeBattleSettled) as aim):
                        kwargs = dict(allow_map_target=False, start_from_nearest=True,
                                      replan_on_displacement=True, algorithm=algorithm)
                        if method == 'navigate_route':
                            battle.navigate_route((first, second, goal), **kwargs)
                            aim.assert_not_called()
                        else:
                            with self.assertRaises(challenge.ChallengeBattleSettled):
                                battle.navigate_and_fight((first, second, goal), **kwargs)
                            aim.assert_called_once()
                    self.assertEqual(walks, [[start, first, second, goal], [moved, goal],
                                             [moved_again, goal], [respawn, second, goal]])
                    self.assertEqual([item.args[:2] for item in plan.call_args_list], [
                        (start, first), (first, second), (second, goal),
                        (moved, goal), (moved_again, goal), (respawn, second), (second, goal),
                    ])
                    self.assertTrue(all(item.kwargs['algorithm'] == algorithm for item in plan.call_args_list))
                    self.assertEqual([item.kwargs.get('blocked_walks') for item in plan.call_args_list],
                                     [None, None, None, None, ((moved, goal),), None, None])
                    self.assertEqual(ready.call_args_list, [call(session, after_tick=20), call(session, after_tick=40)])
                    revived.assert_called_once_with(session)
                    self.assertEqual(player._log_event.call_args_list, [
                        call('角色已偏离路线，重新规划到指定坐标。'),
                        call('角色卡住，重新规划到指定坐标。'),
                    ])

    def test_nearby_combat_precedes_off_route_replanning(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, moved, cleared, goal = (0, 0, 20), (80, 200, 20), (120, 200, 20), (500, 0, 20)

        def pose(position, tick):
            return SimpleNamespace(position=position, on_ground=True, client_time=tick)

        session.player.return_value = pose(start, 10)
        session.nearby_frame.side_effect = lambda position, _distance, _point: observation(21, moved) if position == moved else None
        with (patch.object(battle, '_plan_bound_leg', side_effect=lambda a, b, *_args, **_kw: [a, b]) as plan,
              patch.object(battle, '_follow_segment', side_effect=[
                  ssjj_navigation.NavigationRouteDisplaced('偏离路线', client_time=20), pose(goal, 40)]),
              patch.object(battle, '_wait_for_route_ready', side_effect=[pose(moved, 21), pose(cleared, 30)]) as ready,
              patch.object(challenge, '_aim') as aim):
            aim.side_effect = lambda *_args, **_kwargs: self.assertEqual(plan.call_count, 1)
            segment, = battle.navigate_route([goal], replan_on_displacement=True, engage_distance=180)

        aim.assert_called_once_with(session, target_point='feet', engage_distance=180, aim_distance=8000, initial_frame=observation(21, moved).frame, initial_sampled_at=0.)
        self.assertEqual(ready.call_args_list, [call(session, after_tick=20), call(session, after_tick=21)])
        self.assertEqual([item.args[:2] for item in plan.call_args_list], [(start, goal), (cleared, goal)])
        self.assertEqual(segment['position'], goal)

    def test_fresh_grounded_drift_is_passed_to_checked_local_rejoin_with_battle_calibration(self):
        start = SimpleNamespace(position=(0, 0, 10), client_time=10, on_ground=True)
        moved = SimpleNamespace(position=(60, 0, 10), client_time=11, on_ground=True)
        battle = challenge.ChallengeBattle(player=Mock())
        session = session_mock()
        session.player.return_value = moved
        goal = (300, 0, 10)
        route = ssjj_navigation.Route(battle.map_id, [start.position, goal])
        first, second, next_battle = (SimpleNamespace(checkpoint=Mock()) for _ in range(3))
        query = Mock(return_value={'clear': True})

        def follow(context, received, *, check_rejoin, corridor_tolerance, **_options):
            self.assertIs(received, route)
            self.assertEqual(corridor_tolerance, 97)
            self.assertTrue(check_rejoin(moved.position, goal))
            if context is second:
                self.assertEqual(context._route_sensitivity, -.06)
                self.assertEqual(context._route_pitch_sensitivity, -.07)
            else:
                self.assertFalse(hasattr(context, '_route_sensitivity'))
                context._route_sensitivity = -.06
                context._route_pitch_sensitivity = -.07
            return moved

        with (patch.object(challenge, '_route_input', side_effect=map(nullcontext, (first, second, next_battle))),
              patch.object(challenge, 'navigation_query', return_value=nullcontext(query)),
              patch.object(challenge, 'battle_route_identity', side_effect=('battle-one', 'battle-one', 'battle-two')),
              patch.object(challenge, 'follow_navigation_route', side_effect=follow)):
            for _ in range(3):
                self.assertIs(battle._follow_segment(session, start, route, goal, replan_on_displacement=True,
                                                     corridor_tolerance=97), moved)
        self.assertEqual(query.call_args_list, [
            call({'shortcut': (moved.position, moved.position), 'blockedWalk': ()}),
            call({'shortcut': (moved.position, goal), 'blockedWalk': ()}),
        ] * 3)
        moved.on_ground = False
        with self.assertRaisesRegex(challenge.ChallengeStopped, '未落地'):
            battle._follow_segment(session, start, route, goal, replan_on_displacement=True)

    def test_retry_planner_uses_the_selected_algorithm_with_the_confirmed_blocked_direction(self):
        start, blocked_end, goal = (0, 0, 10), (100, 0, 10), (200, 250, 10)
        blocked = ((start, blocked_end),)
        for algorithm in ('astar', 'dijkstra'):
            with self.subTest(algorithm=algorithm):
                query = Mock(return_value={'target': list(goal), 'points': [start, goal]})
                with patch.object(challenge, 'navigation_query', return_value=nullcontext(query)):
                    self.assertEqual(challenge._plan_leg(start, goal, Mock(), algorithm=algorithm,
                                                         blocked_walks=blocked), [start, goal])
                query.assert_called_once_with({'start': start, 'exits': (goal,), 'groundedStart': True,
                                               'algorithm': algorithm, 'blockedWalk': blocked})

    def test_navigation_combat_resumes_authored_route_before_arrival_and_returns_to_goal_after_arrival(self):
        for algorithm in ('astar', 'dijkstra'):
            with self.subTest(algorithm=algorithm):
                self._check_navigation_combat_returns_to_goal(algorithm)

    def _check_navigation_combat_returns_to_goal(self, algorithm):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock(playback_player=None, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot))
        start, respawn_walking, respawn_aiming, moved = (0, 0, 20), (90, 0, 20), (290, 0, 20), (410, 0, 20)
        goal = (500, 0, 20)
        route_points = [(100, 0, 20), (300, 0, 20), goal]
        events = []
        enemy = SimpleNamespace(boss=False, identity=1, feet=(540, 0, 20), center=(540, 0, 30))

        def pose(position, on_ground=True):
            return SimpleNamespace(position=position, on_ground=on_ground, client_time=1)

        def walk(_session, origin, route, target, *, on_progress, stop_at_goal, algorithm, **kwargs):
            events.append(('walk', route.points, algorithm, stop_at_goal))
            if origin.position == start:
                raise challenge.RouteActorDead('死亡')
            for index, point in enumerate(route.points[1:-1], 1):
                on_progress(pose(point), index + 1)
            return pose(target)

        player_states = iter((pose(start), pose(respawn_walking), challenge.RouteActorDead('死亡'),
                              pose(respawn_aiming, False), pose(respawn_aiming), pose(moved)))

        def player():
            sample = next(player_states)
            if isinstance(sample, Exception):
                events.append(('still_dead',))
                raise sample
            if sample.position == respawn_aiming:
                events.append(('respawn', sample.on_ground))
            return sample

        def aim_frame(tick, position):
            return (tick, goal, challenge.aim_error(goal, (0, 0), ssjj_navigation.navigation_aim_point(enemy, 'head')), (-.1, -.1), [enemy], pose(position))

        session.player.side_effect = player
        session.aim_frame.side_effect = [aim_frame(1, goal), challenge.RouteActorDead('死亡'),
                                         aim_frame(3, goal), aim_frame(4, moved), aim_frame(5, goal),
                                         challenge.ChallengeBattleSettled()]
        with (patch.object(battle, '_plan_bound_leg', side_effect=lambda a, b, *_args, **_options: [a, b]),
              patch.object(battle, '_follow_segment', side_effect=walk),
              patch.object(challenge, 'monotonic', return_value=0),
              patch.object(challenge, 'sleep'),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_button', side_effect=lambda _, down: events.append(('fire', down))),
              patch.object(challenge, 'send_key', side_effect=lambda key, down: events.append(('skill', key, down))),
              patch.object(challenge, 'send_move_relative'),
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight(route_points, allow_map_target=False, target_point='head',
                                      algorithm=algorithm, use_weapon_skill=True)

        self.assertEqual(events, [
            ('walk', [start, *route_points], algorithm, False),
            ('walk', [respawn_walking, *route_points], algorithm, False),
            ('fire', True), ('skill', challenge.VK_E, True), ('fire', False), ('skill', challenge.VK_E, False),
            ('still_dead',), ('respawn', False), ('respawn', True),
            ('walk', [respawn_aiming, goal], algorithm, True),
            ('fire', True), ('skill', challenge.VK_E, True), ('fire', False), ('skill', challenge.VK_E, False),
            ('walk', [moved, goal], algorithm, True),
            ('fire', True), ('skill', challenge.VK_E, True), ('fire', False), ('skill', challenge.VK_E, False),
        ])
        self.assertEqual(session.aim_frame.call_args_list, [call('head', include_actor_state=True)] * 6)

    def test_station_recovery_finishes_nearby_combat_before_planning_to_original_goal(self):
        for algorithm in ('astar', 'dijkstra'):
            for reason in ('displaced', 'respawned'):
                for engage_distance in (180, None):
                    with self.subTest(algorithm=algorithm, reason=reason, engage_distance=engage_distance):
                        self._check_station_recovery_combat(algorithm, reason, engage_distance)

    def _check_station_recovery_combat(self, algorithm, reason, engage_distance):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock(playback_player=None, pve=SimpleNamespace(SnapshotChanged=_ChangedSnapshot))
        goal, moved, cleared = (500, 0, 20), (320, 0, 20), (330, 10, 20)
        start = SimpleNamespace(position=goal, on_ground=True, client_time=1)
        recovery = SimpleNamespace(position=moved, on_ground=True, client_time=10)
        current = SimpleNamespace(position=cleared, on_ground=True, client_time=13)
        nearby = SimpleNamespace(identity=2, feet=(335, 0, 20), center=(335, 0, 80), boss=False)
        farther = SimpleNamespace(identity=3, feet=(700, 0, 20), center=(700, 0, 80), boss=False)
        events = []
        pose_to_plan = current if engage_distance is not None else recovery

        def frame(tick, enemies):
            return tick, (320, 0, 80), (0, 0), (1, 1), enemies, moved

        def plan(origin, target, *_args, **_kwargs):
            events.append(('plan', origin, target))
            if origin == goal:
                return [goal]
            return [origin, target]

        def walk(_session, origin, _route, target, **_kwargs):
            events.append(('walk', origin.position, target))
            return start

        def aim_frame(_target_point, *, include_actor_state=False, include_actor_position=False):
            if include_actor_state:
                if not events or events[-1][0] != 'walk':
                    if reason == 'respawned':
                        raise challenge.RouteActorDead('死亡')
                    return 2, goal, (0, 0), (1, 1), [nearby], recovery
                raise challenge.ChallengeBattleSettled()
            self.assertTrue(include_actor_position)
            item = next(combat_frames)
            if isinstance(item, Exception):
                raise item
            events.append(('combat-frame', item[0]))
            return item

        combat_frames = iter((frame(11, [nearby, farther]), _ChangedSnapshot(), frame(11, []), frame(12, [farther])))
        session.player.side_effect = [start, recovery, current]
        session.nearby_frame.side_effect = lambda position, _radius, _point: observation(11, moved, [nearby, farther]) if position == moved else None
        session.aim_frame.side_effect = aim_frame
        with (patch.object(battle, '_plan_bound_leg', side_effect=plan),
              patch.object(battle, '_follow_segment', side_effect=walk),
              patch.object(challenge, '_AimInputs') as inputs,
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'sleep'),
              self.assertRaises(challenge.ChallengeBattleSettled)):
            inputs.return_value.hold_fire.side_effect = lambda **_: events.append(('fire',))
            battle.navigate_and_fight([goal], allow_map_target=False, target_point='head',
                                      engage_distance=engage_distance, algorithm=algorithm)

        initial_plan = [('plan', goal, goal)] if algorithm == 'dijkstra' else []
        combat = [('combat-frame', 11), ('fire',), ('combat-frame', 11), ('combat-frame', 12)]
        self.assertEqual(events, [*initial_plan, *(combat if engage_distance is not None else []),
                                  ('plan', pose_to_plan.position, goal), ('walk', pose_to_plan.position, goal)])
        if engage_distance is None:
            session.nearby_frame.assert_not_called()

    def test_live_map_retarget_survives_death_only_after_the_new_target_is_planned(self):
        start, first, old_goal = (0, 0, 20), (100, 0, 20), (300, 0, 20)
        respawn, new_goal = (800, 0, 20), (900, 0, 20)

        def pose(position):
            return SimpleNamespace(position=position, on_ground=True, client_time=1)

        for method in ('navigate_route', 'navigate_and_fight'):
            for reachable in (True, False):
                with self.subTest(method=method, reachable=reachable):
                    battle = challenge.ChallengeBattle()
                    session = battle._session = session_mock()
                    session.player.return_value = pose(start)
                    map_route = Mock()
                    map_route.pending.return_value = False
                    map_route.take_target.return_value = new_goal
                    walks = []

                    def plan(a, b, checkpoint, *, algorithm, query=None):
                        if b == new_goal and not reachable:
                            raise challenge.NoCompleteRoute('新点不可达')
                        return [a, b]

                    def walk(session, origin, route, target, **kwargs):
                        walks.append(route.points)
                        if len(walks) == 1:
                            raise challenge._MapTargetChanged()
                        if len(walks) == 2:
                            raise challenge.RouteActorDead('死亡')
                        return pose(target)

                    with (patch.object(battle, '_route_map_scope', side_effect=lambda *_: nullcontext(map_route)),
                          patch.object(battle, '_plan_bound_leg', side_effect=plan),
                          patch.object(battle, '_follow_segment', side_effect=walk),
                          patch.object(battle, '_wait_for_stable_pose', return_value=pose(start)),
                          patch.object(battle, '_wait_for_respawn', return_value=pose(respawn)) as wait,
                          patch.object(challenge, '_aim', side_effect=challenge.ChallengeBattleSettled())):
                        if method == 'navigate_and_fight':
                            with self.assertRaises(challenge.ChallengeBattleSettled):
                                battle.navigate_and_fight([first, old_goal], allow_map_target=True)
                        else:
                            battle.navigate_route([first, old_goal], allow_map_target=True)

                    middle = [start, new_goal] if reachable else [start, first, old_goal]
                    self.assertEqual(walks, [[start, first, old_goal], middle,
                                            [respawn, new_goal if reachable else old_goal]])
                    map_route.report.assert_called_once_with('终点已更新' if reachable else '选定落点无法到达，继续原路线')
                    wait.assert_called_once_with(session)

    def _run_respawn_navigation(self, *, map_id, algorithm):
        battle = challenge.ChallengeBattle(map_id=map_id)
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 10), (30, 0, 10), (200, 0, 40), (300, 0, 40)
        respawn = (190, 0, 40)
        session.player.side_effect = [
            SimpleNamespace(position=start, on_ground=True, client_time=1),
            SimpleNamespace(position=start, on_ground=True, client_time=2),
            challenge.RouteActorDead('死亡'),
            SimpleNamespace(position=respawn, on_ground=False, client_time=3),
            SimpleNamespace(position=respawn, on_ground=True, client_time=4),
            SimpleNamespace(position=respawn, on_ground=True, client_time=6),
            SimpleNamespace(position=goal, on_ground=True, client_time=7),
        ]
        contexts = [Mock(), Mock()]

        def check_wait():
            contexts[0].close.assert_called_once_with()

        session.check_input_window.side_effect = check_wait

        binding = {} if map_id == 47 else {'algorithm': algorithm, 'map_id': map_id, 'query': ANY}

        def plan(start, target, checkpoint, **options):
            self.assertEqual(options, binding)
            if start == respawn and target == first:
                raise challenge.NoCompleteRoute('复活后的第一点不可达')
            return [start, target]

        def walk_route(_ctx, route, **kwargs):
            self.assertEqual(route.map_id, map_id)
            if route.points[0] == start:
                raise challenge.RouteActorDead('死亡')
            self.assertEqual(route.points, [respawn, second, goal])
            kwargs['on_progress'](SimpleNamespace(position=second, on_ground=True), 2)
            return session.player()

        hook = '_plan' if map_id == 47 else '_plan_leg'
        with (patch.object(challenge, hook, side_effect=plan) as planner,
              patch.object(challenge, 'navigation_query', side_effect=lambda *_args, **_kwargs:
                           nullcontext(Mock(return_value={'clear': True}))),
              patch.object(challenge, '_ChallengeRouteContext', side_effect=contexts),
              patch.object(challenge, 'sleep'),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk_route) as walk):
            segments = battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm=algorithm)

        self.assertEqual([segment['target'] for segment in segments], [second, goal])
        self.assertEqual(walk.call_count, 2)
        self.assertIn(call(respawn, second, session.input_guard, **binding), planner.call_args_list)
        self.assertEqual(session.check_input_window.call_count, 4)
        self.assertIsNone(session.deadline)

    def test_route_stops_during_respawn_wait_instead_of_restarting(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 10), (30, 0, 10), (200, 0, 40), (300, 0, 40)
        session.player.side_effect = [
            SimpleNamespace(position=start, on_ground=True, client_time=1),
            SimpleNamespace(position=start, on_ground=True, client_time=2),
        ]
        session.check_input_window.side_effect = challenge.ChallengeStopped('停止')
        with (patch.object(challenge, '_plan', side_effect=lambda start, target, _: [start, target]),
              patch.object(ssjj_navigation, 'follow_route', side_effect=challenge.RouteActorDead('死亡')) as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '停止')):
            battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm='astar')
        walk.assert_called_once()
        self.assertIsNone(session.deadline)

    def test_respawn_wait_times_out_without_walking(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        session.player.side_effect = challenge.RouteActorDead('死亡')
        with (patch.object(challenge, 'monotonic', side_effect=[0, 0, 21]),
              patch.object(challenge, 'sleep'),
              self.assertRaisesRegex(challenge.ChallengeStopped, '复活落地超时')):
            battle._wait_for_respawn(session)

        session.check_input_window.assert_called_once_with()
        session.player.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_unlocked_cursor_only_signals_respawn_for_confirmed_death(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.playback_player = None
        session.reader = Mock()
        session.control = object()
        session.check_input_window = Mock()
        alive = SimpleNamespace(map_id=challenge.MAP_ID, dead=False)
        session.active = Mock()
        with patch.object(challenge, '_int', return_value=1):
            session.reader.snapshot.return_value = alive
            with self.assertRaisesRegex(challenge.ChallengeStopped, '准星未锁定'):
                session.input_guard()
            session.reader.snapshot.return_value = SimpleNamespace(map_id=challenge.MAP_ID, dead=True)
            with self.assertRaises(challenge.RouteActorDead):
                session.input_guard()

        self.assertEqual(session.check_input_window.call_count, 2)

    def test_route_validates_later_points_before_reading_or_planning(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        with (patch.object(challenge, '_plan') as plan,
              self.assertRaisesRegex(ValueError, '第 2 段.*三个有限数值')):
            battle.navigate_route([(0, 0, 20), (100, float('nan'), 20)], algorithm='astar')

        session.player.assert_not_called()
        session.input_guard.assert_not_called()
        plan.assert_not_called()

    def test_live_middle_waypoint_counts_when_passed_on_a_different_floor(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, waypoint, target = (0, 0, 20), (100, 0, 20), (200, 0, 20)
        session.player.side_effect = [
            SimpleNamespace(position=position, on_ground=True, client_time=tick)
            for tick, position in enumerate((start, start, target))
        ]

        def follow(_ctx, route, **kwargs):
            kwargs['on_progress'](SimpleNamespace(position=(100, 0, 33), on_ground=True), 2)
            return session.player()

        with (patch.object(challenge, '_plan', side_effect=[[start, waypoint], [waypoint, target]]) as plan,
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow) as walk):
            segments = battle.navigate_route([waypoint, target], algorithm='astar')

        self.assertEqual(segments[0]['position'], (100, 0, 33))
        self.assertEqual(plan.call_count, 2)
        walk.assert_called_once()
        self.assertIsNone(session.deadline)

    def test_live_route_replans_only_the_unfinished_suffix_after_turn_feedback_timeout(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 0), (400, 0, 0), (400, 500, 0), (800, 500, 0)
        stopped_at = (400, 160, 0)
        samples = [SimpleNamespace(position=position, on_ground=True, client_time=tick, yaw=90, pitch=0)
                   for tick, position in enumerate((start, start, stopped_at, stopped_at, goal))]
        session.player.side_effect = samples

        def follow(_ctx, route, **kwargs):
            if route.points[0] == start:
                self.assertEqual(route.points, [start, first, second, goal])
                kwargs['on_progress'](SimpleNamespace(position=first, on_ground=True), 2)
                raise TurnFeedbackTimeout('转向持续变化')
            self.assertEqual(route.points, [stopped_at, second, goal])
            kwargs['on_progress'](SimpleNamespace(position=second, on_ground=True), 2)
            return session.player()

        contexts = [Mock(), Mock()]

        def confirm_stable(_session, *, renew_on_fresh):
            self.assertFalse(renew_on_fresh)
            contexts[0].close.assert_called_once_with()
            return session.player()

        with (patch.object(challenge, '_plan', side_effect=lambda a, b, _, **options: [a, b]) as plan,
              patch.object(battle, '_wait_for_stable_pose', side_effect=confirm_stable),
              patch.object(challenge, '_ChallengeRouteContext', side_effect=contexts),
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow) as walk):
            segments = battle.navigate_route([first, second, goal], allow_skip_first=True, algorithm='astar')

        self.assertEqual(plan.call_args_list, [call(a, b, session.input_guard) for a, b in (
            (start, first), (first, second), (second, goal), (stopped_at, second), (second, goal),
        )])
        self.assertEqual([segment['segment'] for segment in segments], [1, 2, 3])
        self.assertEqual(segments[1]['start'], stopped_at)
        self.assertEqual([segment['end'] for segment in segments], [first, second, goal])
        self.assertEqual(walk.call_count, 2)
        contexts[1].close.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_live_duplicate_waypoints_already_reached_send_no_movement(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        target = (400, 0, 20)
        session.player.return_value = SimpleNamespace(position=target, on_ground=True, client_time=1)

        with (patch.object(challenge, '_plan') as plan, patch.object(ssjj_navigation, 'follow_route') as walk):
            segments = battle.navigate_route([target, target], algorithm='astar')

        self.assertEqual([segment['position'] for segment in segments], [target, target])
        self.assertTrue(all(segment['arrived'] for segment in segments))
        plan.assert_not_called()
        walk.assert_not_called()
        session.input_guard.assert_called()
        self.assertIsNone(session.deadline)

    def test_coordinate_navigation_releases_movement_and_replans_after_nearby_combat(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self._check_coordinate_navigation_releases_movement_and_replans_after_nearby_combat(algorithm)

    def _check_coordinate_navigation_releases_movement_and_replans_after_nearby_combat(self, algorithm):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, encounter, resumed, goal = (0, 0, 20), (100, 0, 20), (110, 30, 20), (400, 0, 20)

        def sample(position, tick):
            return SimpleNamespace(position=position, on_ground=True, client_time=tick, yaw=0, pitch=0)

        session.player.side_effect = [sample(start, 1), sample(start, 2), sample(resumed, 5), sample(goal, 6)]
        session.nearby_frame.side_effect = [None, observation(3), None, None]
        contexts = [Mock(), Mock()]

        def walk(context, route, **kwargs):
            if context is contexts[0]:
                self.assertEqual(route.points, [start, goal])
                kwargs['on_progress'](sample(encounter, 3), 1)
                self.fail('Walking must yield immediately at the encounter')
            self.assertEqual(route.points, [resumed, goal])
            kwargs['on_progress'](sample(resumed, 5), 1)
            return session.player()

        def fight(*args, **kwargs):
            contexts[0].close.assert_called_once_with()
            contexts[1].close.assert_not_called()

        with (patch.object(challenge, '_plan_leg', side_effect=lambda a, b, _, **options: [a, b]) as plan,
              patch.object(challenge, 'navigation_query', side_effect=lambda *_args, **_kwargs:
                           nullcontext(Mock(return_value={'clear': True}))),
              patch.object(challenge, '_ChallengeRouteContext', side_effect=contexts),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(challenge, '_aim', side_effect=fight) as aim,
              patch.object(battle, '_wait_for_stable_pose', return_value=sample(resumed, 4))):
            result = battle.navigate(*goal, algorithm=algorithm)

        aim.assert_called_once_with(session, target_point='feet', engage_distance=300, aim_distance=8000, initial_frame=observation(3).frame, initial_sampled_at=0.)
        self.assertTrue(result['arrived'])
        self.assertEqual(result['position'], goal)
        self.assertEqual(plan.call_args_list, [call(start, goal, ANY, algorithm=algorithm), call(resumed, goal, ANY, algorithm=algorithm)])
        contexts[1].close.assert_called_once_with()

    def test_route_continues_after_a_transient_nearby_memory_failure(self):
        battle = challenge.ChallengeBattle()
        failure = _TransientMemoryError('无效的游戏内存范围')
        pve = SimpleNamespace(SnapshotChanged=_ChangedSnapshot, read_enemies=Mock(side_effect=[
            (challenge.MAP_ID, []), (challenge.MAP_ID, []), failure, (challenge.MAP_ID, []),
        ]))
        start, first, second, goal = (0, 0, 20), (100, 0, 20), (200, 0, 20), (400, 0, 20)

        def sample(position, tick):
            return SimpleNamespace(position=position, on_ground=True, client_time=tick, yaw=0, pitch=0)

        with patch.object(challenge._BattleSession, '_bind') as bind:
            session = battle._session = challenge._BattleSession(
                Mock(), pve, transient_errors=(_TransientMemoryError, _ChangedSnapshot))
        session.shared, session.room, session.game, session.data = 10, 20, 30, 40
        session.aim_frame = Mock(side_effect=[observation(1).frame, observation(2).frame, failure, observation(4).frame])
        session.input_guard = Mock()
        session.player = Mock(side_effect=[sample(start, 1), sample(start, 2), sample(goal, 6)])
        context = Mock()

        def walk(_, route, *, on_progress, **kwargs):
            self.assertEqual(route.points, [start, first, second, goal])
            for index, position in enumerate((first, second, goal), start=1):
                current = sample(position, index + 2)
                self.assertEqual(on_progress(current, index), (current, index))
                context.close.assert_not_called()
            return current

        with (patch.object(challenge, '_plan_leg', return_value=[start, first, second, goal]) as plan,
              patch.object(challenge, '_ChallengeRouteContext', return_value=context),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(challenge, '_aim') as aim,
              patch.object(challenge, 'sleep') as wait):
            segment, = battle.navigate_route([goal], algorithm='astar')

        self.assertTrue(segment['arrived'])
        self.assertEqual(segment['position'], goal)
        self.assertEqual(session.aim_frame.call_count, 4)
        bind.assert_called_once_with()
        plan.assert_called_once()
        context.close.assert_called_once_with()
        aim.assert_not_called()
        wait.assert_not_called()

    def test_nearby_probe_reports_persistent_memory_failure_after_a_coherent_read(self):
        attempts = challenge.MEMORY_READ_ATTEMPTS
        failure = _TransientMemoryError('无效的游戏内存范围')
        pve = SimpleNamespace(SnapshotChanged=_ChangedSnapshot, read_enemies=Mock(side_effect=[
            *([failure] * (attempts - 1)), (challenge.MAP_ID, []), _ChangedSnapshot(),
            *([failure] * attempts),
        ]))
        with patch.object(challenge._BattleSession, '_bind') as bind:
            session = challenge._BattleSession(
                Mock(), pve, transient_errors=(_TransientMemoryError, _ChangedSnapshot))
        session.shared, session.room, session.game, session.data = 1, 2, 3, 4
        session.aim_frame = Mock(side_effect=[
            *([failure] * (attempts - 1)), observation().frame, _ChangedSnapshot(), *([failure] * attempts)])
        position = (0, 0, 0)
        with patch.object(challenge, 'sleep') as wait:
            for _ in range(2 * attempts):
                self.assertFalse(session.nearby_frame(position))
            with self.assertRaisesRegex(challenge.ChallengeStopped,
                                        rf'读取附近怪物失败.*{attempts} 次.*无效的游戏内存范围'):
                session.nearby_frame(position)
        self.assertEqual(session.aim_frame.call_count, 2 * attempts + 1)
        bind.assert_called_once_with()
        wait.assert_not_called()

    def test_route_resumes_only_unfinished_explicit_waypoints_after_combat(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self._check_route_resumes_only_unfinished_explicit_waypoints_after_combat(algorithm)

    def _check_route_resumes_only_unfinished_explicit_waypoints_after_combat(self, algorithm):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, first, second, goal = (0, 0, 0), (400, 0, 0), (400, 500, 0), (800, 500, 0)
        resumed = (420, 20, 0)

        def sample(position, tick):
            return SimpleNamespace(position=position, on_ground=True, client_time=tick, yaw=0, pitch=0)

        session.player.side_effect = [sample(start, 1), sample(start, 2), sample(resumed, 5), sample(goal, 7)]
        session.nearby_frame.side_effect = [None, observation(3), None, None]
        contexts = [Mock(), Mock()]

        def walk(context, route, **kwargs):
            if context is contexts[0]:
                kwargs['on_progress'](sample(first, 3), 2)
                self.fail('Walking must yield before continuing to the next waypoint')
            self.assertEqual(route.points, [resumed, second, goal])
            kwargs['on_progress'](sample(second, 6), 2)
            return session.player()

        with (patch.object(challenge, '_plan_leg', side_effect=lambda a, b, _, **options: [a, b]) as plan,
              patch.object(challenge, 'navigation_query', side_effect=lambda *_args, **_kwargs:
                           nullcontext(Mock(return_value={'clear': True}))),
              patch.object(challenge, '_ChallengeRouteContext', side_effect=contexts),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(challenge, '_aim') as aim,
              patch.object(battle, '_wait_for_stable_pose', return_value=sample(resumed, 4))):
            segments = battle.navigate_route([first, second, goal], allow_skip_first=True,
                                             engage_distance=180, target_point='head', algorithm=algorithm)

        aim.assert_called_once_with(session, target_point='head', engage_distance=180, aim_distance=8000, initial_frame=observation(3).frame, initial_sampled_at=0.)
        self.assertIn(call(first, 180, 'head'), session.nearby_frame.call_args_list)
        self.assertEqual([(a, b) for a, b, _ in (entry.args for entry in plan.call_args_list)], [
            (start, first), (first, second), (second, goal), (resumed, second), (second, goal),
        ])
        self.assertEqual([item['position'] for item in segments], [first, second, goal])

    def test_initial_encounter_clears_before_route_calibration_and_plan_only_does_not_fight(self):
        start, goal = (0, 0, 0), (400, 0, 0)
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run):
                battle = challenge.ChallengeBattle(dry_run=dry_run)
                session = battle._session = session_mock()
                samples = [SimpleNamespace(position=position, on_ground=True, client_time=tick, yaw=0, pitch=0)
                           for tick, position in enumerate((start, start, start, start, goal))]
                session.player.side_effect = samples[:2] + samples[3:]
                session.nearby_frame.side_effect = [observation(1), None]
                with (patch.object(challenge, '_plan_leg', side_effect=lambda a, b, _, **options: [a, b]),
                      patch.object(challenge, '_ChallengeRouteContext') as context,
                      patch.object(ssjj_navigation, 'follow_route', side_effect=lambda *a, **k: session.player()) as walk,
                      patch.object(challenge, '_aim', side_effect=lambda *a, **k: walk.assert_not_called()) as aim,
                      patch.object(battle, '_wait_for_stable_pose', return_value=samples[2])):
                    battle.navigate(*goal, algorithm='astar')
                if dry_run:
                    aim.assert_not_called()
                    walk.assert_not_called()
                    session.nearby_frame.assert_not_called()
                else:
                    aim.assert_called_once_with(session, target_point='feet', engage_distance=300, aim_distance=8000, initial_frame=observation(1).frame, initial_sampled_at=0.)
                    context.assert_called_once_with(session)
                    walk.assert_called_once()

    def test_nearby_probe_checks_behind_the_player_and_excludes_distant_or_off_floor_targets(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.reader = Mock()
        session.playback_player = None
        session.shared, session.room, session.game, session.data = 1, 2, 3, 4
        session.pve = SimpleNamespace(SnapshotChanged=_TransientMemoryError, read_enemies=Mock())

        def enemy(identity, feet):
            return SimpleNamespace(identity=identity, feet=feet, boss=False)

        far = enemy(1, (301, 0, 0))
        upstairs = enemy(2, (0, 0, 301))
        behind = enemy(3, (-299, 0, 0))
        exact = enemy(4, (-300, 0, 0))
        boss = SimpleNamespace(identity=5, feet=(20, 0, 0), boss=True)
        session.transient_errors = ()
        session.aim_frame = Mock(side_effect=[
            observation(1, enemies=[far, upstairs, exact]).frame, observation(2, enemies=[far, boss]).frame,
            observation(3, enemies=[far, behind]).frame,
            _TransientMemoryError('snapshot changed'),
        ])
        self.assertFalse(session.nearby_frame((0, 0, 0)))
        self.assertIsNotNone(session.nearby_frame((0, 0, 0)))  # An in-range Boss also pauses navigation.
        self.assertTrue(session.nearby_frame((0, 0, 0)))
        self.assertFalse(session.nearby_frame((0, 0, 0)))

    def test_navigation_combat_requires_a_fresh_clear_frame_and_ignores_distant_targets(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        near = SimpleNamespace(identity=1, feet=(-299, 0, 0), boss=False)
        far = SimpleNamespace(identity=2, feet=(301, 0, 0), boss=False)

        def frame(tick, enemies):
            return (tick, (0, 0, 65), (0, 0), (1, 1), enemies, (0, 0, 0))

        session.aim_frame.side_effect = [
            frame(10, []), frame(11, [near, far]), _TransientMemoryError('snapshot changed'),
            frame(11, []), frame(12, [far]),
        ]
        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)) as error,
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=300, aim_distance=8000, after_tick=10)

        self.assertEqual(session.aim_frame.call_count, 5)
        lease.return_value.hold_fire.assert_called_once_with(fresh_until=ANY)
        error.assert_called_once_with((0, 0, 65), (0, 0), near.feet)
        lease.return_value.close.assert_called_once_with()

    def test_navigation_combat_releases_input_and_hands_death_back_to_route(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        mob = SimpleNamespace(identity=1, feet=(40, 0, 0), boss=False)
        session.aim_frame.side_effect = [
            (11, (0, 0, 65), (0, 0), (1, 1), [mob], (0, 0, 0)), challenge.RouteActorDead('死亡'),
        ]
        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'sleep'),
              self.assertRaises(challenge.RouteActorDead)):
            challenge._aim(session, engage_distance=300, aim_distance=8000, after_tick=10)

        lease.return_value.hold_fire.assert_called_once_with(fresh_until=ANY)
        lease.return_value.release.assert_called_once_with('角色死亡')
        lease.return_value.close.assert_called_once_with()

    def test_navigation_combat_tracks_moving_body_and_clears_at_strict_boundary(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        actor, camera = (0, 0, 0), (0, 0, 65)
        initial = SimpleNamespace(identity=1, feet=(110, 0, 0), center=(110, 0, 80), boss=False)
        moved = SimpleNamespace(identity=1, feet=(120, 0, 0), center=(120, 0, 85), boss=False)
        edge = SimpleNamespace(identity=1, feet=(125, 0, 0), center=(100, 0, 80), boss=False)
        boss = SimpleNamespace(identity=2, feet=(250, 0, 0), center=(250, 0, 80), boss=True, dead=True)
        session.aim_frame.side_effect = [(tick, camera, (0, 0), (1, 1), [boss, mob], actor)
                                         for tick, mob in enumerate((initial, moved, edge), 1)]

        with (patch.object(challenge, '_AimInputs'),
              patch.object(challenge, 'aim_error', return_value=(0, 0)) as error,
              patch.object(challenge, 'sleep')):
            challenge._aim(session, target_point='body', engage_distance=125, aim_distance=8000, after_tick=0)

        self.assertEqual(error.call_args_list, [call(camera, (0, 0), initial.center),
                                               call(camera, (0, 0), moved.center)])
        self.assertEqual(session.aim_frame.call_args_list, [call('body', include_actor_position=True)] * 3)

    def test_navigation_combat_ignores_replayed_clear_tick_after_rollback(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        enemy = SimpleNamespace(identity=1, feet=(20, 0, 0), boss=False)

        def frame(tick, enemies):
            return (tick, (0, 0, 65), (0, 0), (1, 1), enemies, (0, 0, 0))

        session.aim_frame.side_effect = [frame(12, [enemy]), frame(11, []), frame(12, []), frame(13, [])]
        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=300, aim_distance=8000, after_tick=10)

        self.assertEqual(session.aim_frame.call_count, 4)
        lease.return_value.release.assert_called_once_with('快照时间回退')
        lease.return_value.hold_fire.assert_called_once_with(fresh_until=ANY)

    def test_navigation_combat_resumes_when_only_farther_targets_remain(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        actor, camera = (0, 0, 0), (0, 0, 65)
        near = SimpleNamespace(identity=1, feet=(50, 0, 0), boss=False)
        far = SimpleNamespace(identity=2, feet=(150, 0, 0), boss=False)
        boss = SimpleNamespace(identity=3, feet=(80, 0, 0), boss=True)
        session.aim_frame.side_effect = [
            (11, camera, (0, 0), (1, 1), [near, far], actor),
            (12, camera, (0, 0), (1, 1), [far, boss], actor),
            (13, camera, (0, 0), (1, 1), [far], actor),
        ]

        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=100, aim_distance=200, after_tick=10)

        self.assertEqual(lease.return_value.hold_fire.call_count, 2)
        self.assertEqual(session.aim_frame.call_count, 3)

    def test_navigation_combat_stays_paused_when_a_mob_is_outside_aim_range(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        actor, camera = (0, 0, 0), (0, 0, 65)
        near = SimpleNamespace(identity=1, feet=(50, 0, 0), boss=False)
        far = SimpleNamespace(identity=1, feet=(90, 0, 0), boss=False)
        session.aim_frame.side_effect = [
            (11, camera, (0, 0), (1, 1), [near], actor),
            (12, camera, (0, 0), (1, 1), [far], actor),
            (13, camera, (0, 0), (1, 1), [near], actor),
            (14, camera, (0, 0), (1, 1), [], actor),
        ]

        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)),
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=100, aim_distance=60, after_tick=10)

        self.assertEqual(lease.return_value.hold_fire.call_count, 2)
        lease.return_value.release_fire.assert_called_once()
        self.assertEqual(session.aim_frame.call_count, 4)

    def test_navigation_combat_attacks_enemy_overlapping_actor_but_away_from_camera(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.shared, session.room, session.game, session.data = 1, 2, 3, 4
        session.reader = Mock()
        session.playback_player = None
        session.deadline = monotonic() + 60
        session.input_guard = Mock()
        actor, camera = (0, 0, 0), (0, 0, 65)
        near = SimpleNamespace(identity=1, feet=(.5, 0, 0), boss=False)
        session.pve = SimpleNamespace(SnapshotChanged=_TransientMemoryError,
                                      read_enemies=Mock(return_value=(challenge.MAP_ID, [near])))
        session.aim_frame = Mock(side_effect=[
            (11, camera, (0, 0), (1, 1), [near], actor),
            (12, camera, (0, 0), (1, 1), [], actor),
        ])
        detected = session.nearby_frame(actor)
        self.assertIsNotNone(detected)
        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error', return_value=(0, 0)) as error,
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=300, aim_distance=8000,
                           initial_frame=detected.frame, initial_sampled_at=detected.sampled_at)

        self.assertEqual(session.aim_frame.call_count, 2)
        lease.return_value.hold_fire.assert_called_once_with(fresh_until=ANY)
        error.assert_called_once_with(camera, (0, 0), near.feet)

    def test_navigation_combat_waits_when_only_nearby_target_overlaps_camera(self):
        session = session_mock(playback_player=None, deadline=monotonic() + 60)
        session.pve.SnapshotChanged = _TransientMemoryError
        actor, camera = (0, 0, 0), (0, 0, 65)
        enemy = SimpleNamespace(identity=1, feet=camera, boss=False)
        session.aim_frame.side_effect = [
            (11, camera, (0, 0), (1, 1), [enemy], actor),
            (12, camera, (0, 0), (1, 1), [], actor),
        ]
        with (patch.object(challenge, '_AimInputs') as lease,
              patch.object(challenge, 'aim_error') as error,
              patch.object(challenge, 'sleep')):
            challenge._aim(session, engage_distance=300, aim_distance=8000, after_tick=10)

        self.assertEqual(session.aim_frame.call_count, 2)
        lease.return_value.hold_fire.assert_not_called()
        error.assert_not_called()

    def test_route_reports_failed_segment_and_stops(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        session = battle._session = session_mock()
        start, first = (0, 0, 20), (100, 0, 20)
        session.player.return_value = SimpleNamespace(position=start, on_ground=True)
        with (patch.object(challenge, '_plan', side_effect=[
                [start, first], RuntimeError('没有可通过的路线')]) as plan,
              self.assertRaisesRegex(challenge.ChallengeStopped, '第 2 段.*没有可通过的路线')):
            battle.navigate_route([first, (200, 0, 20), (300, 0, 20)], algorithm='astar')
        self.assertEqual(plan.call_count, 2)

    def test_invalid_target_fails_before_planning(self):
        battle = challenge.ChallengeBattle()
        with patch.object(challenge, '_plan') as plan, self.assertRaises(ValueError):
            battle.navigate(True, 10, 20, algorithm='astar')
        plan.assert_not_called()

    def test_refuses_wrong_floor_and_off_axis_planner_endpoint(self):
        start, target = (1, 2, 3), (11, 22, 33)
        for endpoint in ((11, 22, 933), (41, 22, 33)):
            battle = challenge.ChallengeBattle(dry_run=True)
            battle._session = session_mock()
            battle._session.player.return_value = SimpleNamespace(position=start, on_ground=True, client_time=1)
            with (patch.object(challenge, '_plan', return_value=[start, endpoint]),
                  patch.object(ssjj_navigation, 'follow_route') as walk,
                  self.assertRaises(challenge.ChallengeStopped)):
                battle.navigate(*target, algorithm='astar')
            walk.assert_not_called()

    def test_already_on_target_requires_grounded_snapshot(self):
        battle = challenge.ChallengeBattle(dry_run=True)
        battle._session = session_mock()
        battle._session.player.return_value = SimpleNamespace(position=(1, 2, 3), on_ground=False)
        with (patch.object(challenge, '_plan') as plan,
              self.assertRaisesRegex(challenge.ChallengeStopped, '落地')):
            battle.navigate(1, 2, 3, algorithm='astar')
        plan.assert_not_called()

    def test_navigation_checks_fresh_origin_before_sending_input(self):
        battle = challenge.ChallengeBattle(wait_focus=0)
        battle._session = session_mock()
        start, target = (10, 20, 30), (100, 120, 30)
        battle._session.player.side_effect = [
            SimpleNamespace(position=start, on_ground=True, client_time=10),
            SimpleNamespace(position=(25, 20, 30), on_ground=True, client_time=11),
        ]
        with (patch.object(challenge, '_plan', return_value=[start, target]),
              patch.object(ssjj_navigation, 'follow_route') as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '原起点')):
            battle.navigate(*target, algorithm='astar')
        walk.assert_not_called()
        self.assertIsNone(battle._session.deadline)

    def test_turn_timeout_releases_input_and_replans_from_stable_grounded_pose(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, new_start, target = (0, 0, 20), (45, 0, 20), (100, 0, 20)
        first_context, retry_context = Mock(), Mock()
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        def read():
            for tick, position, grounded, yaw, pitch in (
                (1, start, True, 0, 0),
                (2, start, True, 0, 0),
                (3, new_start, False, 178, 0),
                (4, new_start, True, 179.99, -179.99),
                (4, new_start, True, 179.99, -179.99),
                (5, new_start, True, -179.99, 179.99),
                (6, new_start, True, -180, 180),
                (7, new_start, True, -180, 180),
                (8, target, True, 0, 0),
            ):
                if tick > 2:
                    first_context.close.assert_called_once_with()
                yield SimpleNamespace(client_time=tick, position=position, on_ground=grounded, yaw=yaw, pitch=pitch)

        def plan(position, target, checkpoint):
            self.assertEqual(session.deadline, 45)
            self.assertEqual(session.player.call_count, 1 if position == start else 7)
            return [position, target]

        session.player.side_effect = read()
        def walk_route(_context, route, **options):
            if route.points[0] == start:
                raise TurnFeedbackTimeout('转向持续变化')
            return session.player()

        with (patch.object(challenge, '_plan', side_effect=plan) as planner,
              patch.object(challenge, '_ChallengeRouteContext', side_effect=[first_context, retry_context]),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=sleep),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk_route) as walk):
            segment, = battle.navigate_route([target], algorithm='astar')

        self.assertEqual(planner.call_args_list, [call(start, target, ANY), call(new_start, target, ANY)])
        self.assertEqual([invocation.args[1].points for invocation in walk.call_args_list],
                         [[start, target], [new_start, target]])
        self.assertEqual(segment['start'], start)
        self.assertEqual(segment['points'], [new_start, target])
        self.assertEqual(segment['end'], target)
        retry_context.close.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_turn_timeout_stops_if_heading_never_settles(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, target = (0, 0, 20), (100, 0, 20)
        context = Mock()
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        def sample():
            tick = session.player.call_count
            return SimpleNamespace(client_time=tick, position=start, on_ground=True, yaw=0, pitch=tick)

        session.player.side_effect = sample
        with (patch.object(challenge, '_plan', return_value=[start, target]) as planner,
              patch.object(challenge, '_ChallengeRouteContext', return_value=context),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=sleep),
              patch.object(ssjj_navigation, 'follow_route', side_effect=TurnFeedbackTimeout('转向持续变化')) as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '第 1 段.*等待.*稳定')):
            battle.navigate_route([target], algorithm='astar')

        walk.assert_called_once()
        planner.assert_called_once()
        context.close.assert_called_once_with()
        self.assertLess(now[0], 10)
        self.assertIsNone(session.deadline)

    def test_turn_timeout_cancellation_blocks_replanning_and_movement(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, target = (0, 0, 20), (100, 0, 20)
        context = Mock()
        session.player.side_effect = [SimpleNamespace(position=start, on_ground=True, client_time=tick)
                                      for tick in (1, 2)]

        def checkpoint():
            if context.close.called:
                raise challenge.ChallengeStopped('已指定停止')

        session.input_guard.side_effect = checkpoint
        with (patch.object(challenge, '_plan', return_value=[start, target]) as planner,
              patch.object(challenge, '_ChallengeRouteContext', return_value=context),
              patch.object(ssjj_navigation, 'follow_route', side_effect=TurnFeedbackTimeout('转向持续变化')) as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '第 1 段.*已指定停止')):
            battle.navigate_route([target], algorithm='astar')

        walk.assert_called_once()
        planner.assert_called_once()
        context.close.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_second_turn_timeout_does_not_retry_again(self):
        battle = challenge.ChallengeBattle()
        session = battle._session = session_mock()
        start, target = (0, 0, 20), (100, 0, 20)
        first_context, retry_context = Mock(), Mock()
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        def sample():
            return SimpleNamespace(client_time=session.player.call_count, position=start,
                                   on_ground=True, yaw=0, pitch=0)

        session.player.side_effect = sample
        with (patch.object(challenge, '_plan', return_value=[start, target]) as planner,
              patch.object(challenge, '_ChallengeRouteContext', side_effect=[first_context, retry_context]),
              patch.object(challenge, 'monotonic', side_effect=lambda: now[0]),
              patch.object(challenge, 'sleep', side_effect=sleep),
              patch.object(ssjj_navigation, 'follow_route', side_effect=[TurnFeedbackTimeout('转向持续变化'),
                                                                  TurnFeedbackTimeout('重试仍未稳定')]) as walk,
              self.assertRaisesRegex(challenge.ChallengeStopped, '第 1 段.*重试仍未稳定')):
            battle.navigate_route([target], algorithm='astar')

        self.assertEqual(walk.call_count, 2)
        self.assertEqual(planner.call_count, 2)
        first_context.close.assert_called_once_with()
        retry_context.close.assert_called_once_with()
        self.assertIsNone(session.deadline)

    def test_aim_holds_across_targets_and_releases_when_no_enemy_remains(self):
        class SnapshotChanged(RuntimeError):
            pass

        mob = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        boss = SimpleNamespace(boss=True, identity=1, feet=(11, 0, 0))
        session = session_mock(deadline=.15, pve=SimpleNamespace(SnapshotChanged=SnapshotChanged), playback_player=None)
        dead_boss = SimpleNamespace(identity=boss.identity, boss=True, dead=True)
        session.aim_frame.side_effect = [
            (tick, (0, 0, 0), (0, 0), (-.1, -.1), enemies, (0, 0, 0))
            for tick, enemies in enumerate(([], [], [mob], [boss], [], [], [dead_boss, mob], []))
        ]
        now = 0.0
        button_events = []

        def advance(seconds):
            nonlocal now
            now += seconds

        def send_button(button, down):
            button_events.append((session.aim_frame.call_count, button, down))

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button', side_effect=send_button),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_move_relative') as move):
            result = challenge._aim(session)

        self.assertEqual(button_events, [
            (3, 'left', True), (5, 'left', False), (7, 'left', True), (8, 'left', False),
        ])
        self.assertEqual(result['left_press_intervals'], 2)
        move.assert_not_called()

    def test_aim_lease_releases_despite_stalled_telemetry(self):
        class SnapshotChanged(RuntimeError):
            pass

        mob = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        boss = SimpleNamespace(boss=True, identity=1, feet=(11, 0, 0))
        self.assertIs(challenge._target((0, 0, 0), [boss, mob]), boss)
        session = session_mock(deadline=monotonic() + 3, pve=SimpleNamespace(SnapshotChanged=SnapshotChanged),
                       playback_player=None)
        released = Event()
        ticks = iter(range(3))

        def read_frame(_target_point, **kwargs):
            tick = next(ticks)
            if tick == 2:
                self.assertTrue(released.wait(.7), 'stalled read left the mouse pressed')
                raise challenge.ChallengeStopped('reader stopped')
            return tick, (0, 0, 0), (0, 0), (-.1, -.1), [mob], (0, 0, 0)

        def send_button(_button, down):
            if not down:
                released.set()

        session.aim_frame.side_effect = read_frame
        with (patch.object(challenge, 'send_button', side_effect=send_button) as sender,
              patch.object(challenge, 'desktop_key_down', return_value=False),
              self.assertRaisesRegex(challenge.ChallengeStopped, 'reader stopped')):
            challenge._aim(session)
        self.assertEqual(sender.call_args_list, [call('left', True), call('left', False)])

    def test_aim_waits_for_new_target_alignment_after_pending_turn(self):
        first = SimpleNamespace(boss=False, identity=1, feet=(0, 20, 0))
        second = SimpleNamespace(boss=False, identity=2, feet=(-20, 0, 0))
        session = session_mock(deadline=.29, pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                       playback_player=None)
        dead_first = SimpleNamespace(identity=first.identity, boss=False, dead=True)
        frames = [((0, 0), []), ((0, 0), [first])]
        frames += [((.4, 0), [dead_first, second])] * 11  # Fresh ticks, but only slight heading jitter.
        frames += [((90, 0), [dead_first, second]), ((-180, 0), [])]
        session.aim_frame.side_effect = [
            (tick, (0, 0, 0), angles, (-.001, -.001), enemies, (0, 0, 0))
            for tick, (angles, enemies) in enumerate(frames)
        ]
        now = 0.0
        events = []

        def advance(seconds):
            nonlocal now
            now += seconds

        def record(*values):
            events.append((session.aim_frame.call_count, *values))

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button', side_effect=record),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_move_relative', side_effect=record)):
            result = challenge._aim(session)

        self.assertEqual(events, [(2, -90000, 0), (14, -90000, 0)])
        self.assertEqual(result['left_press_intervals'], 0)

    def test_aim_ignores_a_transient_snapshot_conflict_without_releasing_fire(self):
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        session = session_mock(deadline=.09, pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                       playback_player=None)
        session.aim_frame.side_effect = [
            (0, (0, 0, 0), (0, 0), (-.1, -.1), [], (0, 0, 0)),
            (1, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0)),
            _TransientMemoryError(),
            (2, (0, 0, 0), (0, 0), (-.1, -.1), [enemy], (0, 0, 0)),
            (3, (0, 0, 0), (0, 0), (-.1, -.1), [], (0, 0, 0)),
        ]
        now = 0.0
        events = []

        def advance(seconds):
            nonlocal now
            now += seconds

        def record(button, down):
            events.append((session.aim_frame.call_count, button, down))

        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button', side_effect=record),
              patch.object(challenge, 'desktop_key_down', return_value=False)):
            challenge._aim(session)

        self.assertEqual(events, [(2, 'left', True), (5, 'left', False)])

    def test_challenge_aim_corrects_a_settled_partial_turn_from_fresh_angles(self):
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        for response_delay in (0., challenge.AIM_TURN_TIMEOUT):
            with self.subTest(response_delay=response_delay):
                session = session_mock(deadline=.65, pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                               playback_player=None)
                now = 0.
                tick = 0
                moves = []

                def frame(_target_point, **kwargs):
                    nonlocal tick
                    tick += 1
                    angles = (-13.84, 2.62)
                    if len(moves) == 2:
                        angles = (0, 0)
                    elif moves and now - moves[0][2] >= response_delay:
                        angles = (-5.68, 1.3)
                    gains = (-.2, -.21) if moves else (-.1, -.1)
                    return tick, (0, 0, 0), angles, gains, [enemy], (0, 0, 0)

                def advance(seconds):
                    nonlocal now
                    now += seconds

                session.aim_frame.side_effect = frame
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
                      patch.object(challenge, 'sleep', side_effect=advance),
                      patch.object(challenge, 'send_button') as button,
                      patch.object(challenge, 'desktop_key_down', return_value=False),
                      patch.object(challenge, 'send_move_relative',
                                   side_effect=lambda dx, dy: moves.append((dx, dy, now)))):
                    result = challenge._aim(session)

                self.assertEqual([(x, y) for x, y, _ in moves], [(-138, 26), (-28, 6)])
                elapsed = moves[1][2] - moves[0][2]
                self.assertGreaterEqual(elapsed, max(
                    challenge.AIM_PARTIAL_WAIT_SECONDS, response_delay + challenge.AIM_PARTIAL_SETTLE))
                if response_delay == 0:
                    self.assertLess(elapsed, challenge.AIM_TURN_TIMEOUT)
                self.assertEqual(result['turns_observed'], 1)
                self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_pitch_partial_feedback_requires_both_axes_and_a_settled_response(self):
        feedback = challenge._ChallengeAimFeedback((20., 15.), (0., 0.), 0., 2)
        self.assertEqual(feedback.update((10., 8.), .02, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 8.), .08, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 8.), .16, target_id=2), 'correct')

        feedback = challenge._ChallengeAimFeedback((20., 15.), (0., 0.), 0., 2)
        self.assertEqual(feedback.update((10., 0.), .02, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 0.), .30, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 8.), .32, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 8.), .34, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 8.), .39, target_id=2), 'correct')

    def test_pitch_partial_feedback_does_not_speed_up_missing_or_unsettled_input(self):
        for angles in ((0., 0.), (-1., -1.)):
            with self.subTest(angles=angles):
                feedback = challenge._ChallengeAimFeedback((20., 15.), (0., 0.), 0., 2)
                self.assertEqual(feedback.update(angles, .02, target_id=2), 'waiting')
                self.assertEqual(feedback.update(angles, .16, target_id=2), 'waiting')
        feedback = challenge._ChallengeAimFeedback((20., 15.), (0., 0.), 0., 2)
        for now, angles in ((.02, (8., 4.)), (.10, (10., 8.)), (.16, (12., 10.))):
            self.assertEqual(feedback.update(angles, now, target_id=2), 'waiting')

    def test_yaw_only_partial_feedback_keeps_existing_response_window(self):
        feedback = challenge._ChallengeAimFeedback((20., 0.), (0., 0.), 0., 2)
        self.assertEqual(feedback.update((10., 0.), .02, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 0.), .16, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 0.), .30, target_id=2), 'waiting')
        self.assertEqual(feedback.update((10., 0.), .41, target_id=2), 'correct')

    def test_challenge_aim_reports_lost_correction_without_resending_unconfirmed_input(self):
        expected = (54.88, -4.22)
        partial = (25.92, -2.76)
        yaw, pitch = map(math.radians, expected)
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20 * math.cos(yaw), 20 * math.sin(yaw),
                                                            20 * math.tan(pitch)))
        session = session_mock(deadline=2., pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                       playback_player=None)
        now = 0.
        angles = (0., 0.)
        tick = 0
        moves = []

        def frame(_target_point, **kwargs):
            nonlocal tick
            tick += 1
            return tick, (0, 0, 0), angles, (-.1, -.1), [enemy], (0, 0, 0)

        def advance(seconds):
            nonlocal now
            now += seconds

        def move(dx, dy):
            nonlocal angles
            moves.append((dx, dy, now))
            if len(moves) == 1:
                angles = partial
            elif len(moves) == 3:
                angles = tuple(angle - .1 * delta for angle, delta in zip(angles, (dx, dy)))
            elif len(moves) == 4:
                angles = expected

        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button') as button,
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_move_relative', side_effect=move),
              self.assertRaisesRegex(RuntimeError, '未确认.*转向')):
            challenge._aim(session)

        self.assertEqual([(dx, dy) for dx, dy, _ in moves], [(-549, 42), (-290, 15)])
        self.assertGreaterEqual(now - moves[1][2], challenge.AIM_TURN_TIMEOUT)
        button.assert_not_called()

    def test_challenge_aim_waits_for_moving_camera_and_reports_unapplied_turn(self):
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        for response in ('moving', 'unapplied'):
            with self.subTest(response=response):
                session = session_mock(deadline=.65, pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                               playback_player=None)
                now = 0.
                tick = 0

                def frame(_target_point, **kwargs):
                    nonlocal tick
                    degree = -13.84 + tick * .2 if response == 'moving' else -13.84
                    tick += 1
                    return tick, (0, 0, 0), (degree, 2.62), (-.1, -.1), [enemy], (0, 0, 0)

                def advance(seconds):
                    nonlocal now
                    now += seconds

                session.aim_frame.side_effect = frame
                with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
                      patch.object(challenge, 'sleep', side_effect=advance),
                      patch.object(challenge, 'send_button') as button,
                      patch.object(challenge, 'desktop_key_down', return_value=False),
                      patch.object(challenge, 'send_move_relative') as move):
                    if response == 'unapplied':
                        with self.assertRaisesRegex(RuntimeError, '未确认.*转向'):
                            challenge._aim(session)
                    else:
                        result = challenge._aim(session)
                        self.assertEqual(result['turns_observed'], 0)

                self.assertEqual(move.call_args_list, [call(-138, 26)])
                button.assert_not_called()

    def test_challenge_aim_renews_corrections_when_turns_repeat_partial_feedback(self):
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        session = session_mock(deadline=2., pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                       playback_player=None)
        now = 0.
        yaw = -40.
        tick = 0
        movements = []

        def frame(_target_point, **kwargs):
            nonlocal tick
            tick += 1
            return tick, (0, 0, 0), (yaw, 0), (-.1, -.1), [enemy], (0, 0, 0)

        def advance(seconds):
            nonlocal now
            now += seconds

        def move(dx, dy):
            nonlocal yaw
            movements.append((dx, dy))
            yaw /= 2

        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button') as button,
                      patch.object(challenge, 'desktop_key_down', return_value=False),
                      patch.object(challenge, 'send_move_relative', side_effect=move)):
            result = challenge._aim(session)

        self.assertEqual(movements, [(-400, 0), (-200, 0), (-100, 0), (-50, 0), (-25, 0)])
        self.assertEqual(result['turns_observed'], 0)
        button.assert_not_called()

    def test_challenge_aim_finishes_small_residuals_inside_a_correction_chain(self):
        enemy = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 0))
        session = session_mock(deadline=1.5, pve=SimpleNamespace(SnapshotChanged=_TransientMemoryError),
                       playback_player=None)
        now = 0.
        tick = 0
        moves = []

        def frame(_target_point, **kwargs):
            nonlocal tick
            tick += 1
            return tick, (0, 0, 0), ((-2., -.9, -.79, 0.)[len(moves)], 0), (-.1, -.1), [enemy], (0, 0, 0)

        def advance(seconds):
            nonlocal now
            now += seconds

        session.aim_frame.side_effect = frame
        with (patch.object(challenge, 'monotonic', side_effect=lambda: now),
              patch.object(challenge, 'sleep', side_effect=advance),
              patch.object(challenge, 'send_button'),
              patch.object(challenge, 'desktop_key_down', return_value=False),
              patch.object(challenge, 'send_move_relative', side_effect=lambda dx, dy: moves.append((dx, dy)))):
            result = challenge._aim(session)

        self.assertEqual(moves, [(-20, 0), (-9, 0), (-8, 0)])
        self.assertEqual(result['turns_observed'], 1)

    def test_aim_frame_converts_injected_mouse_counts_for_raw_and_non_raw_input(self):
        session = session_mock(map_id=challenge.MAP_ID, camera='camera', control='control', config_slot='config_slot', player_slot='player_slot')
        session.reader.field.side_effect = lambda _instance, name: name
        session.reader.ptr.side_effect = {'config_slot': 'config', 'player_slot': 'player'}.__getitem__
        session._player_snapshot.return_value = SimpleNamespace(client_time=42, dead=False)
        session.pve.component_map.return_value = {'FovComponent': 'fov'}
        session.pve.read_enemies.return_value = challenge.MAP_ID, []
        for raw in (0, 1):
            for reversal in (0, 1):
                for fov in (90, 45):
                    with self.subTest(raw=raw, reversal=reversal, fov=fov):
                        values = {'position': pack('<3f', 1, 2, 3), 'Yaw': pack('<f', 4), 'Pitch': pack('<f', 5),
                                  'Fov': pack('<i', fov), 'MouseSensitivity': pack('<i', 50),
                                  'RawInput': pack('<i', raw), 'MouseReversal': pack('<i', reversal)}
                        session.reader.read.side_effect = lambda field, _size: values[field]
                        for target_point in ('feet', 'center', 'head'):
                            with self.subTest(target_point=target_point):
                                _tick, _pos, _angles, gains, _targets = challenge._BattleSession._aim_frame_once(
                                    session, target_point)
                                session.pve.read_enemies.assert_called_with(
                                    session.reader, include_centers=target_point != 'feet',
                                    include_feet=target_point != 'center', include_dead=True, death_scope=session.map_room)
                                expected_gain = .06 * fov / 90
                                self.assertAlmostEqual(gains[0], -expected_gain)
                                self.assertAlmostEqual(gains[1], expected_gain if reversal else -expected_gain)

    def test_torn_actor_snapshot_does_not_take_the_general_walk_retry_path(self):
        session = object.__new__(challenge._BattleSession)
        session.reader = Mock()
        session.reader.snapshot.side_effect = _ChangedSnapshot('角色状态在读取期间变化')
        session.transient_errors = (_TransientMemoryError, _ChangedSnapshot)
        session.pve = SimpleNamespace(SnapshotChanged=_ChangedSnapshot)
        session._bind, session.active, session.input_guard = Mock(), Mock(), Mock()
        with (patch.object(challenge, 'sleep') as wait,
              self.assertRaisesRegex(_ChangedSnapshot, '读取期间变化')):
            session.aim_frame('head')
        session.reader.snapshot.assert_called_once_with()
        session._bind.assert_not_called()
        session.active.assert_not_called()
        session.input_guard.assert_not_called()
        wait.assert_not_called()

    def test_aim_snapshot_conflict_goes_back_to_the_live_loop_without_rebinding(self):
        session = object.__new__(challenge._BattleSession)
        session.map_id = challenge.MAP_ID
        session.race_type = challenge.RACE_TYPE
        session.pve = SimpleNamespace(SnapshotChanged=_TransientMemoryError)
        session.transient_errors = (_TransientMemoryError,)
        session._aim_frame_once = Mock(side_effect=_TransientMemoryError('changed'))
        session._bind = Mock()

        with (patch.object(challenge, 'sleep') as wait,
              self.assertRaises(_TransientMemoryError)):
            session.aim_frame('feet')

        wait.assert_not_called()
        session._bind.assert_not_called()

    def test_continuous_aim_selects_actual_body_center_and_releases_before_pausing(self):
        mob = SimpleNamespace(boss=False, identity=2, feet=(20, 0, 5), center=(20, 0, 20))
        player = Mock(paused=False, stop_event=Event())
        player._poll_guards.return_value = False
        battle = challenge.ChallengeBattle(player=player)
        session = battle._session = session_mock(playback_player=player)
        tick = 0
        events = []

        def read_frame(target_point, **kwargs):
            nonlocal tick
            self.assertEqual(target_point, 'center')
            tick += 1
            self.assertLessEqual(tick, 2, 'target was never engaged')
            return tick, (0, 0, 0), (0, 0), (-.1, -.1), [mob], (0, 0, 0)

        def send_button(button, down):
            events.append((button, down))
            if down:
                player.paused = True

        def wait_while_paused():
            if player.paused:
                self.assertEqual(events, [('left', True), ('left', False)])
                self.assertEqual(session.deadline, float('inf'))
                player.stop_event.set()
                raise PlaybackStopped()
            return 0.0

        player.wait_while_paused.side_effect = wait_while_paused
        session.aim_frame.side_effect = read_frame
        with (patch.object(challenge, 'aim_error', return_value=(0, 0)) as error,
              patch.object(challenge, 'send_button', side_effect=send_button),
              patch.object(challenge, 'desktop_key_down', return_value=False), self.assertRaises(PlaybackStopped)):
            battle.aim(seconds=0, target_point='center')
        error.assert_called_once_with((0, 0, 0), (0, 0), mob.center)
        self.assertEqual(events, [('left', True), ('left', False)])
        self.assertIsNone(session.deadline)
