"""Published route annotations and encounter logs use sampled state only."""
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import navigation_minimap as maps
from macroflow.execution import ssjj_navigation as navigation
from macroflow.execution import zeustool_native_runner as native
from macroflow.execution.ssjj_navigation_planner import GraphPath
from tools import ssjj_challenge_battle as battle


POINTS = ((0., 0., 0.), (100., 0., 0.), (100., 300., 0.), (400., 300., 0.))


def pose(position, tick=1):
    return SimpleNamespace(position=position, yaw=0., on_ground=True, client_time=tick)


class NativeRouteObservabilityTests(TestCase):
    def test_native_span_publishes_before_following_and_cleans_up(self):
        driver = native.NativeBattleDriver(Mock(), {})
        driver.session = SimpleNamespace(map_id=100001, playback_player=None,
            input_guard=Mock(), player=lambda: pose(POINTS[0]),
            reader=SimpleNamespace(), nearby_frame=Mock(return_value=None))
        driver._check = Mock(return_value=False)

        def follow(_input, route, **options):
            frame = maps.navigation_snapshot()
            self.assertIsNotNone(frame, 'the native HUD needs a frame before the first movement')
            self.assertEqual(frame.planned_points, POINTS)
            options['overlay'].track(pose((40., 0., 0.)), 1, None)
            self.assertEqual(maps.navigation_snapshot().trail[-1][-1], (40., 0., 0.))
            return pose(POINTS[-1])

        with patch.object(battle, '_route_input', return_value=nullcontext(Mock())), \
                patch.object(navigation, 'follow_route', side_effect=follow):
            driver._walk_navigation_span(list(POINTS), {}, None, 300, 'body', 'astar')
        self.assertIsNone(maps.navigation_snapshot())

    def test_complete_plan_and_unique_gate_ids_survive_local_spans(self):
        path = GraphPath(POINTS)
        path.gate_segments = ((1, 2), (1, 2), (2, 3))
        path.door_at_end = True
        with maps.navigation_scope() as overlay:
            overlay.plan(SimpleNamespace(map_id=100001, points=path,
                gate_segments=path.gate_segments, door_at_end=True), None, entire_route=True)
            overlay.track(pose(POINTS[0]), 0, None)
            self.assertEqual([(g.number, g.position, g.cleared) for g in maps.navigation_snapshot().gates],
                             [(1, POINTS[1], False), (2, POINTS[2], False), (3, POINTS[3], False)])
            overlay.gate(POINTS[1], pose(POINTS[1]))
            overlay.gate_cleared(POINTS[1])
            overlay.plan(navigation.Route(100001, list(POINTS[1:])), None)
            overlay.track(pose(POINTS[2]), 1, None)
            frame = maps.navigation_snapshot()
            self.assertEqual(frame.planned_points, POINTS)
            self.assertEqual(frame.points, POINTS[1:])
            self.assertTrue(frame.gates[0].cleared)
            self.assertEqual([g.number for g in frame.gates], [1, 2, 3])

    def test_trail_is_bounded_sampled_and_split_on_confirmed_discontinuity(self):
        with maps.navigation_scope() as overlay:
            overlay.plan(navigation.Route(47, [(0, 0, 0), (10000, 0, 0)], allow_long_segments=True), None)
            for i in range(1100):
                overlay.track(pose((float(i), 0., 0.)), 1, None)
            frame = maps.navigation_snapshot()
            self.assertEqual(sum(map(len, frame.trail)), 1024)
            self.assertEqual(frame.trail[-1][-1], (1099., 0., 0.))
            overlay.discontinuity()
            overlay.track(pose((8000., 0., 0.)), 1, None)
            self.assertEqual(maps.navigation_snapshot().trail[-1], ((8000., 0., 0.),))
            self.assertEqual(sum(map(len, maps.navigation_snapshot().trail)), 1024)
        self.assertIsNone(maps.navigation_snapshot())

    def test_map_change_drops_old_trajectory_gates_and_encounters(self):
        with maps.navigation_scope() as overlay:
            overlay.plan(navigation.Route(47, list(POINTS)), None)
            overlay.track(pose(POINTS[0]), 1, None)
            overlay.engage(POINTS[0], 300, 2)
            overlay.plan(navigation.Route(100001, list(POINTS)), None)
            overlay.track(pose(POINTS[1]), 1, None)
            frame = maps.navigation_snapshot()
            self.assertEqual(frame.map_id, 100001)
            self.assertEqual(frame.engagements, ())
            self.assertEqual(frame.trail, ((POINTS[1],),))

    def test_travel_keeps_steering_and_releases_only_combat_on_exit(self):
        def frame(tick, point, sampled=1.):
            enemy = SimpleNamespace(dead=False, boss=False, feet=point)
            return battle.CombatObservation((tick, POINTS[0], (0., 0.), (1., 1.), [enemy], POINTS[0]), sampled)

        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                channel, context = Mock(), Mock()
                session = SimpleNamespace(playback_player=None, native_single_owner=True, deadline=float('inf'),
                    process_input=channel, reader=SimpleNamespace(), input_guard=Mock(),
                    native_combat=SimpleNamespace(auto_fire=True, actions_blocked=False),
                    player=lambda: pose(POINTS[0]), nearby_frame=Mock(side_effect=[
                        frame(1, POINTS[1]), frame(1, POINTS[1]), frame(2, POINTS[2]),
                        frame(3, POINTS[1], 0.), None,
                        frame(4, POINTS[1])]))

                def follow(ctx, route, *, on_progress, **kwargs):
                    channel.combat.assert_called_once()
                    on_progress(pose(POINTS[0]), 0)  # repeated frame must not renew input
                    for i in range(1, 4):
                        on_progress(pose(POINTS[i]), i)
                    channel.combat.assert_called_once()
                    channel.release_combat.assert_called_once()
                    on_progress(pose(POINTS[3]), 3)
                    if cancel:
                        raise InterruptedError('cancel')
                    return 'arrived'

                with patch.object(battle, '_aim', side_effect=AssertionError('stationary combat')), \
                        patch.object(battle, 'monotonic', return_value=1.01):
                    def walk():
                        return battle.follow_combat_route(context, navigation.Route(47, list(POINTS)),
                            session=session, moving_combat=True, engage_distance=400, follow=follow)
                    if cancel:
                        self.assertRaises(InterruptedError, walk)
                    else:
                        self.assertEqual(walk(), 'arrived')
                context.release.assert_not_called()
                self.assertEqual((channel.combat.call_count, channel.release_combat.call_count), (2, 2))
                self.assertFalse(hasattr(session, 'native_aim_inputs'))

    def test_encounter_logs_actual_stop_once_and_resumes_only_after_clear(self):
        player = Mock()
        observation = battle.CombatObservation((4, (20., 0., 20.), (0., 0.), (1., 1.),
            [SimpleNamespace(dead=False, boss=False, feet=(50., 0., 0.)),
             SimpleNamespace(dead=True, boss=False, feet=(30., 0., 0.)),
             SimpleNamespace(dead=False, boss=False, feet=(5000., 0., 0.))], (20., 0., 0.)), 0.)
        session = SimpleNamespace(playback_player=player, input_guard=Mock(),
            reader=SimpleNamespace(), player=lambda: pose((20., 0., 0.)),
            nearby_frame=Mock(side_effect=[observation, None]), native_combat=SimpleNamespace())
        context = Mock()
        states = []

        def fight(*args, **kwargs):
            context.release.assert_called_once_with()
            frame = maps.navigation_snapshot()
            states.append(frame)
            self.assertEqual(frame.phase, 'combat')
            self.assertEqual((frame.engagements[0].position, frame.engagements[0].radius,
                              frame.engagements[0].alive), ((20., 0., 0.), 300., 1))
            maps.pause_navigation()
            self.assertEqual(maps.navigation_snapshot().phase, 'combat')
            return {'navigation_handoff': False}

        with patch.object(battle, '_session_checkpoint'), patch.object(battle, '_aim', side_effect=fight), \
                patch.object(battle, 'monotonic', return_value=.05):
            battle.follow_combat_route(context, navigation.Route(47, list(POINTS)), session=session,
                                       engage_distance=300, follow=Mock(return_value='arrived'))
        text = [str(call.args[0]) for call in player._log_event.call_args_list]
        self.assertEqual(len(text), 2)
        self.assertIn('触发坐标 (20.00, 0.00, 0.00)', text[0])
        self.assertIn('路点 1/4', text[0])
        self.assertIn('圈内活怪 1', text[0])
        self.assertIn('恢复原路段', text[1])
        self.assertIsNone(maps.navigation_snapshot())

    def test_cancelled_combat_never_logs_a_successful_resume(self):
        player = Mock()
        obs = battle.CombatObservation((2, (0, 0, 20), (0, 0), (1, 1),
            [SimpleNamespace(dead=False, boss=False, feet=POINTS[1])], POINTS[0]), 0.)
        session = SimpleNamespace(playback_player=player, input_guard=Mock(), reader=SimpleNamespace(),
            player=lambda: pose(POINTS[0]), nearby_frame=Mock(return_value=obs))
        with patch.object(battle, '_session_checkpoint'), patch.object(battle, 'monotonic', return_value=.02), \
                patch.object(battle, '_aim', side_effect=TimeoutError('feedback')):
            with self.assertRaises(TimeoutError):
                battle.follow_combat_route(Mock(), navigation.Route(47, list(POINTS)), session=session)
        self.assertEqual(player._log_event.call_count, 1)
        self.assertNotIn('恢复原路段', player._log_event.call_args.args[0])
        self.assertIsNone(maps.navigation_snapshot())

    def test_gate_is_only_cleared_by_existing_broken_receipt(self):
        path = SimpleNamespace(map_id=100001, points=POINTS, gate_segments=((1, 2),))
        driver = native.NativeBattleDriver(Mock(), {})
        driver.runtime = SimpleNamespace(index=0, enemy_distance=300)
        driver.session = SimpleNamespace(map_room=(100001, 1), player=lambda: pose(POINTS[1]))
        driver.barrier = 0
        driver._check = Mock(return_value=False)
        driver._arm_gate = Mock()
        driver._read_gate_enemies = Mock(return_value=SimpleNamespace(mobs=0, bosses=0))
        driver._read_progress = Mock(return_value=SimpleNamespace(sequence=1, door_state='broken', state='broken', wave=None, mobs=0, bosses=0, hp_ratio=None, no_mob_elapsed=0))
        with maps.navigation_scope() as overlay:
            overlay.plan(path, None, entire_route=True)
            overlay.track(pose(POINTS[1]), 1, None)
            self.assertFalse(maps.navigation_snapshot().gates[0].cleared)
            driver.gate(native.NativePoint(POINTS[1], 6), native.NativePoint(POINTS[2]), driver.runtime)
            self.assertTrue(maps.navigation_snapshot().gates[0].cleared)
            self.assertIn('红门 1', driver.player._log_event.call_args.args[0])
            stopped = driver.player._log_event.call_args_list[0].args[0]
            self.assertIn('门口停步，坐标 (100.00, 0.00, 0.00)', stopped)
            self.assertIn('等待本局红门击破确认', stopped)

    def test_full_native_navigation_keeps_gate_visible_between_spans(self):
        driver = native.NativeBattleDriver(Mock(), {})
        current = [POINTS[0]]
        driver.session = SimpleNamespace(map_id=100001, playback_player=None,
            input_guard=Mock(), player=lambda: pose(current[0]), reader=SimpleNamespace(),
            nearby_frame=Mock(return_value=None), active=Mock())
        driver.runtime = SimpleNamespace(generation=1, result={})
        driver._check, driver._combat, driver._arm_gate = Mock(return_value=False), Mock(), Mock()
        planned = GraphPath(POINTS)
        planned.gate_segments, planned.door_at_end, planned.terminal = ((1, 2),), False, False
        driver.battle = Mock()
        driver.battle._plan_bound_leg.return_value = planned
        observed = []

        def follow(_input, route, **options):
            frame = maps.navigation_snapshot()
            self.assertEqual(frame.planned_points, POINTS)
            self.assertEqual(frame.gates[0].position, POINTS[1])
            observed.append(('walk', tuple(route.points)))
            current[0] = route.points[-1]
            options['overlay'].track(pose(current[0]), len(route.points) - 1, None)
            options['on_progress'](pose(current[0]), len(route.points) - 1)
            return pose(current[0])

        def gate(point, following, runtime, **options):
            frame = maps.navigation_snapshot()
            self.assertIsNotNone(frame)
            self.assertEqual(frame.planned_points, POINTS)
            observed.append(('gate', point.position, following.position))
            maps.navigation_overlay().gate(point.position, pose(current[0]))
            maps.navigation_overlay().gate_cleared(point.position)

        driver.gate = gate
        with patch.object(battle, '_route_input', return_value=nullcontext(Mock())), \
                patch.object(navigation, 'follow_route', side_effect=follow), \
                patch('tools.ssjj_mojin_actions._navigation_points', return_value=(POINTS[-1], ())):
            result = driver.navigate(dict(map_id=100001, target=list(POINTS[-1]),
                route_slot=2, attack_on_route=False, attack_at_goal=False))
        self.assertTrue(result['arrived'])
        self.assertEqual(observed, [('walk', POINTS[:2]), ('gate', POINTS[1], POINTS[2]),
                                    ('walk', POINTS[1:])])
        self.assertIsNone(maps.navigation_snapshot())

    def test_late_positive_logs_wait_not_a_confirmed_combat_or_clear(self):
        player = Mock()
        obs = battle.CombatObservation((2, (0, 0, 20), (0, 0), (1, 1),
            [SimpleNamespace(dead=False, boss=False, feet=POINTS[1])], POINTS[0]), 0.)
        session = SimpleNamespace(playback_player=player, input_guard=Mock(), reader=SimpleNamespace(),
            player=lambda: pose(POINTS[0]), nearby_frame=Mock(side_effect=[obs, None]))

        def fight(*args, **kwargs):
            self.assertEqual(maps.navigation_snapshot().engagements, ())
            return {'navigation_handoff': False}

        with patch.object(battle, '_session_checkpoint'), patch.object(battle, 'monotonic', return_value=.2), \
                patch.object(battle, '_aim', side_effect=fight):
            battle.follow_combat_route(Mock(), navigation.Route(47, list(POINTS)), session=session,
                                       follow=Mock(return_value='arrived'))
        player._log_event.assert_called_once()
        self.assertIn('等待新鲜快照', player._log_event.call_args.args[0])
        self.assertIn('最后导航坐标 (0.00, 0.00, 0.00)', player._log_event.call_args.args[0])
        self.assertIn('接战距离 300', player._log_event.call_args.args[0])
        self.assertNotIn('范围内无怪', player._log_event.call_args.args[0])

    def test_real_aim_confirms_encounter_after_stale_positive_stop(self):
        self._late_stop_with_real_aim(confirm=True)

    def test_real_aim_does_not_invent_encounter_after_stale_then_clear(self):
        self._late_stop_with_real_aim(confirm=False)

    def _late_stop_with_real_aim(self, *, confirm):
        player = SimpleNamespace(paused=False, stop_event=Event(), _log_event=Mock(), _trace=Mock())
        channel = Mock(turn_cancelled=True)
        channel.combat.return_value = True
        enemy = SimpleNamespace(identity=8, dead=False, boss=False,
                                feet=(100., 0., 0.), center=(100., 0., 0.))
        old = battle.CombatObservation((10, (0., 0., 0.), (0., 0.), (1., 1.), [enemy], POINTS[0]), 0.)
        now = [.2]
        sampled = []
        frames = [(11, (25., 0., 0.), (0., 0.), (1., 1.), [enemy], (25., 0., 0.)),
                  (12, (27., 0., 0.), (0., 0.), (1., 1.), [enemy], (27., 0., 0.)),
                  (13, (28., 0., 0.), (0., 0.), (1., 1.), [], (28., 0., 0.))] if confirm else [
                  (11, (25., 0., 0.), (0., 0.), (1., 1.), [], (25., 0., 0.))]

        def read(*args, **kwargs):
            sampled.append(maps.navigation_snapshot())
            return frames[len(sampled) - 1]

        session = SimpleNamespace(playback_player=player, input_guard=Mock(), reader=SimpleNamespace(),
            player=lambda: pose(POINTS[0]), nearby_frame=Mock(side_effect=[old, None]),
            aim_frame=Mock(side_effect=read), native_single_owner=True, process_input=channel,
            deadline=1., map_room=(47, 1), pve=SimpleNamespace(SnapshotChanged=ValueError))
        returned = []

        def arrive(*args, **kwargs):
            returned.append(maps.navigation_snapshot())
            return 'arrived'

        with patch.object(battle, '_session_checkpoint', return_value=False), \
                patch.object(battle, 'desktop_key_down', return_value=False), \
                patch.object(battle, 'monotonic', side_effect=lambda: now[0]), \
                patch.object(battle, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
            result = battle.follow_combat_route(Mock(), navigation.Route(47, list(POINTS)), session=session,
                engage_distance=300, follow=arrive)
        self.assertEqual(result, 'arrived')
        self.assertEqual(sampled[0].phase, 'paused')
        self.assertEqual(sampled[0].engagements, ())
        self.assertEqual(len(returned[0].engagements), int(confirm))
        messages = [call.args[0] for call in player._log_event.call_args_list]
        self.assertIn('最后导航坐标 (0.00, 0.00, 0.00)', messages[0])
        if confirm:
            marker = returned[0].engagements[0]
            self.assertEqual((marker.position, marker.alive), ((25., 0., 0.), 1))
            self.assertEqual(sampled[1].phase, 'combat')
            self.assertEqual(channel.combat.call_count, 2)
            self.assertEqual(len(messages), 3)
            self.assertIn('确认坐标 (25.00, 0.00, 0.00)', messages[1])
            self.assertIn('范围内无怪，恢复原路段', messages[2])
        else:
            self.assertEqual(len(messages), 1)
            channel.combat.assert_not_called()
        self.assertIsNone(maps.navigation_snapshot())
