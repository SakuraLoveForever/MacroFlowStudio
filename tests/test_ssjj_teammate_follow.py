from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_teammate_follow as follow
from macroflow.ui.qt.battle_map_dialog import BattleMapDialog


def frame(**changes):
    return dict(map_id=47, battle_id='round', active=True, stale=False,
                position=(0, 0, 0), teammates=(('甲', (500, 0, 0)),), **changes)


class TeammateFollowTests(unittest.TestCase):
    def setUp(self):
        query_patch = patch.object(follow, 'navigation_query')
        self.query_scope = query_patch.start()
        self.addCleanup(query_patch.stop)

    def test_valid_moving_target_refresh_keeps_forward_movement(self):
        from tests.test_ssjj_route_precision import Movement

        movement = Movement()
        movement._route_sensitivity = .2
        replacements = []

        def update(pose):
            if not replacements and pose.position[0] >= 200:
                replacements.append(pose.position)
                return follow.Route(126002, [pose.position, (1200, 0, 0)])
            return None

        result = movement.run([(0, 0, 0), (700, 0, 0)], strict_path=True,
                              continuous_walk=True, full_turns=True,
                              follow_corners_in_motion=True, advance_past_corners=True,
                              update_route=update)
        self.assertEqual(len(replacements), 1)
        self.assertLess(abs(result.position[0] - 1200), 25)
        releases = [position for position, forward, _slow, dx in movement.inputs
                    if not forward and not dx and 200 <= position[0] < 950]
        self.assertEqual(releases, [])

    def test_target_requires_same_live_round_and_unique_fresh_coordinate(self):
        self.assertEqual(follow._target(frame(), 'round', 47, '甲'), (500, 0, 0))
        for state in ({**frame(), 'stale': True}, {**frame(), 'active': False},
                      {**frame(), 'battle_id': 'next'}, {**frame(), 'map_id': 48},
                      {**frame(), 'teammates': (('甲', None),)},
                      {**frame(), 'teammates': (('甲', (1, 2, 3)), ('甲', (4, 5, 6)))}):
            with self.subTest(state=state), self.assertRaises(RuntimeError):
                follow._target(state, 'round', 47, '甲')

    def test_near_wait_and_airborne_after_planning_both_resume_movement(self):
        from tests.test_ssjj_route_precision import Movement
        movement = Movement()
        sample = movement.snapshot_stable
        def airborne_sample():
            pose = sample()
            pose.on_ground = False
            return pose
        movement.snapshot_stable = airborne_sample
        with self.assertRaisesRegex(RuntimeError, '请落地后开始跑图') as raised:
            movement.run([(0, 0, 0), (800, 0, 0)], strict_path=True)
        states = [dict(frame(), teammates=(('甲', (100, 0, 0)),)), frame()]
        cancel = Event()
        context = Mock()
        context.wait.side_effect = lambda **_: None
        context.checkpoint.side_effect = lambda: None
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(position=(0, 0, 0), map_id=47, dead=False, on_ground=True)
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        snapshot = Mock(side_effect=lambda: states.pop(0) if len(states) > 1 else states[0])
        plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
        player = Mock(stop_event=Event(), paused=False)
        calls = []
        def walk(*_, **__):
            calls.append(1)
            if len(calls) == 1:
                raise raised.exception
            cancel.set()
        with (patch.object(follow, 'import_plugin', return_value=plugin),
              patch.object(follow, '_open_follow_input', return_value=context),
              patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False, on_ground=True))),
              patch.object(follow, 'import_module'),
              patch.object(follow, 'resolve_navigation_surface', return_value=((500, 0, 0),)),
              patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (500, 0, 0)]) as plan,
              patch.object(follow, 'follow_navigation_route', side_effect=walk) as walk_mock):
            follow.run_teammate_follow(player, battle_id='round', map_id=47, teammate='甲',
                                       cancel=cancel, snapshot=snapshot)
        self.assertEqual(walk_mock.call_count, 2)
        self.assertEqual(plan.call_count, 2)
        context.move.assert_called()
        context.close.assert_called_once()

    def test_controller_rejects_busy_and_its_cancel_does_not_stop_playback(self):
        playback = Mock()
        playback.start_background_job.return_value = True
        busy = Mock(return_value=True)
        controller = follow.TeammateFollow(playback, busy=busy, snapshot=Mock(return_value=frame()))
        self.assertFalse(controller.start('round', 47, '甲'))
        playback.start_background_job.assert_not_called()
        busy.return_value = False
        self.assertTrue(controller.start('round', 47, '甲'))
        self.assertTrue(controller.state()['running'])
        self.assertFalse(controller.start('round', 47, '甲'))
        controller.stop()
        playback.stop.assert_not_called()
        self.assertFalse(controller.state()['running'])

    def test_background_input_reuses_process_channel_without_requesting_foreground(self):
        reader, check = Mock(), Mock()
        context = Mock()
        player = Mock(paused=False, stop_event=Event())
        with (patch.object(follow, 'workspace_battle', return_value=None),
              patch.object(follow, 'open_desktop_input', return_value=context) as open_input):
            self.assertIs(follow._open_follow_input(player, reader, 47, check=check, cancel=Event()), context)
        self.assertEqual(open_input.call_args.args, (player, reader, 47))
        open_input.call_args.kwargs['checkpoint_check']()
        check.assert_called_once()
        reader.require_foreground.assert_not_called()

    def test_background_checkpoint_checks_scoped_cancel_before_process_commands(self):
        context, check = Mock(), Mock(side_effect=follow.PlaybackStopped())
        with (patch.object(follow, 'workspace_battle', return_value=None),
              patch.object(follow, 'open_desktop_input', return_value=context) as open_input):
            follow._open_follow_input(Mock(), Mock(), 47, check=check, cancel=Event())
        with self.assertRaises(follow.PlaybackStopped):
            open_input.call_args.kwargs['checkpoint_check']()
        context.require_foreground.assert_not_called()

    def test_startup_control_check_precedes_optional_target_gap_checks(self):
        player = Mock(paused=False, stop_event=Event())
        target_check = Mock(side_effect=follow._FollowWaiting())
        context, callbacks = Mock(), []
        def open_input(*_, checkpoint_check):
            callbacks.append(checkpoint_check)
            checkpoint_check()
            return context
        with (patch.object(follow, 'workspace_battle', return_value=None),
              patch.object(follow, 'open_desktop_input', side_effect=open_input)):
            self.assertIs(follow._open_follow_input(player, Mock(), 47,
                                                    check=target_check, cancel=Event()), context)
        target_check.assert_not_called()
        with self.assertRaises(follow._FollowWaiting):
            callbacks[0]()

    def test_scoped_cancel_during_startup_does_not_wait_for_global_resume(self):
        player = Mock(paused=True, stop_event=Event())
        cancel = Event()
        cancel.set()
        def open_input(*_, checkpoint_check):
            checkpoint_check()
        with (patch.object(follow, 'workspace_battle', return_value=None),
              patch.object(follow, 'open_desktop_input', side_effect=open_input),
              self.assertRaises(follow.PlaybackStopped)):
            follow._open_follow_input(player, Mock(), 47, check=Mock(), cancel=cancel)
        player.wait_while_paused.assert_not_called()

    def test_moving_target_refreshes_the_same_route_worker_without_restarting_walk(self):
        state, cancel = frame(), Event()
        context = Mock()
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(position=(0, 0, 0), map_id=47, dead=False, on_ground=True)
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
        clock = [0.]
        def walk(_context, _route, **options):
            state['teammates'] = (('甲', (1200, 0, 0)),)
            observe = options['on_progress']
            pose = SimpleNamespace(position=(0, 0, 0), dead=False, on_ground=True)
            self.assertEqual(observe(pose, 1), (pose, 1))
            self.assertIsNone(options['update_route'](pose))
            clock[0] = .21
            self.assertIsInstance(options['update_route'](pose), follow.Route)
            self.assertEqual(observe(pose, 1), (pose, 1))
            self.assertFalse(options['slow_walk_at_goal'])
            self.assertTrue(options['continuous_walk'])
            cancel.set()
        with (patch.object(follow, 'import_plugin', return_value=plugin),
              patch.object(follow, '_open_follow_input', return_value=context),
              patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False, on_ground=True))),
              patch.object(follow, 'import_module'),
              patch.object(follow, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(follow, 'resolve_navigation_surface', return_value=((500, 0, 0),)),
              patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (500, 0, 0)]),
              patch.object(follow, 'follow_navigation_route', side_effect=walk)):
            follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round', map_id=47,
                                       teammate='甲', cancel=cancel, snapshot=lambda: state)
        self.query_scope.assert_called_once()
        self.query_scope.return_value.__exit__.assert_called_once()
        context.move.assert_not_called()
        context.close.assert_called_once()

    def test_one_missing_target_sample_keeps_only_the_existing_valid_route(self):
        state, cancel, clock = frame(), Event(), [0.]
        context = Mock(forward=True)
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(position=(0, 0, 0), dead=False, on_ground=True)
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))

        def walk(_context, _route, **options):
            state['teammates'] = ()
            pose = SimpleNamespace(position=(100, 0, 0), dead=False, on_ground=True)
            clock[0] = .25
            self.assertIsNone(options['update_route'](pose))
            self.assertEqual(options['on_progress'](pose, 1), (pose, 1))
            context.move.assert_not_called()
            clock[0] = .4
            with self.assertRaises(follow._TargetMissing):
                options['on_progress'](pose, 1)
            cancel.set()

        with (patch.object(follow, 'import_plugin', return_value=plugin),
              patch.object(follow, '_open_follow_input', return_value=context),
              patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False))),
              patch.object(follow, 'import_module'),
              patch.object(follow, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(follow, 'resolve_navigation_surface', return_value=((500, 0, 0),)),
              patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (500, 0, 0)]) as plan,
              patch.object(follow, 'follow_navigation_route', side_effect=walk)):
            follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round', map_id=47,
                                       teammate='甲', cancel=cancel, snapshot=lambda: state)
        plan.assert_called_once()
        context.close.assert_called_once()

    def test_existing_query_reuses_surface_and_path_worker_and_keeps_map_bounds(self):
        from macroflow.execution import ssjj_navigation_maps as maps
        from macroflow.execution import ssjj_navigation_planner as planner

        chart = maps.load_navigation_map(47)
        resources = maps.navigation_resources(47)
        query = Mock(side_effect=[{'candidates': [[4700, 4000, 967.74]]},
                                 {'points': [[4600, 4000, 967.74], [4700, 4000, 967.74]],
                                  'target': [4700, 4000, 967.74]}])
        point, = maps.resolve_navigation_surface(47, (4700, 4000), query=query,
                                                 resources=resources, chart=chart)
        with patch.object(planner, 'navigation_query') as open_query:
            path = planner.plan_navigation_path(47, (4600, 4000, 967.74), point, lambda: None,
                                                 algorithm='astar', query=query)
        open_query.assert_not_called()
        self.assertEqual(path[-1], point)
        self.assertEqual(query.call_count, 2)
        self.assertEqual(maps.resolve_navigation_surface(47, (-1000, -1000), query=query,
                                                         resources=resources, chart=chart), ())
        self.assertEqual(query.call_count, 2)
        with patch.object(maps, 'resolve_mojin_surface', return_value=((1000, 1000, 500),)) as resolve:
            self.assertEqual(maps.resolve_navigation_surface(109000, (1000, 1000), query=query),
                             ((1000, 1000, 500),))
        resolve.assert_called_once_with((1000, 1000))

    def test_pause_waits_with_scoped_stop_without_entering_the_players_resume_wait(self):
        reader = Mock()
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
        player = Mock(stop_event=Event(), paused=True)
        cancel = Event()
        context = Mock()
        context.wait.side_effect = lambda **_: cancel.set()
        def build(_player, _reader, _map_id, *, check, cancel):
            context.checkpoint.side_effect = check
            return context
        with (patch.object(follow, 'import_plugin', return_value=plugin),
              patch.object(follow, '_open_follow_input', side_effect=build),
              patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False, on_ground=True))),
              patch.object(follow, 'import_module')):
            follow.run_teammate_follow(player, battle_id='round', map_id=47, teammate='甲',
                                       cancel=cancel, snapshot=frame)
        player.wait_while_paused.assert_not_called()
        context.close.assert_called_once()

    def test_coordinate_gap_releases_and_resumes_or_waits_until_explicit_stop(self):
        for recovers in (True, False):
            with self.subTest(recovers=recovers):
                state = {**frame(), 'teammates': ()}
                cancel, clock = Event(), [0.]
                context = Mock()
                reader = Mock()
                reader.__enter__ = Mock(return_value=reader)
                reader.__exit__ = Mock(return_value=False)
                reader.snapshot_stable.return_value = SimpleNamespace(position=(0, 0, 0), dead=False, on_ground=True)
                plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
                def wait(**_):
                    clock[0] += .25
                    if recovers:
                        state['teammates'] = frame()['teammates']
                    elif clock[0] >= 3:
                        cancel.set()
                context.wait.side_effect = wait
                with (patch.object(follow, 'import_plugin', return_value=plugin),
                      patch.object(follow, '_open_follow_input', return_value=context),
                      patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False, on_ground=True))),
                      patch.object(follow, 'import_module'),
                      patch.object(follow, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(follow, 'resolve_navigation_surface', return_value=((500, 0, 0),)),
                      patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (500, 0, 0)]),
                      patch.object(follow, 'follow_navigation_route', side_effect=lambda *_, **__: cancel.set()) as walk):
                    if recovers:
                        follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round',
                                                   map_id=47, teammate='甲', cancel=cancel, snapshot=lambda: state)
                        walk.assert_called_once()
                    else:
                        follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round',
                                                   map_id=47, teammate='甲', cancel=cancel, snapshot=lambda: state)
                        self.assertGreaterEqual(clock[0], 3)
                        walk.assert_not_called()
                context.move.assert_called()
                context.close.assert_called_once()

    def test_unwalkable_moving_target_releases_until_a_fresh_surface_returns(self):
        for recovers in (True, False):
            with self.subTest(recovers=recovers):
                cancel, clock = Event(), [0.]
                context = Mock()
                reader = Mock()
                reader.__enter__ = Mock(return_value=reader)
                reader.__exit__ = Mock(return_value=False)
                reader.snapshot_stable.return_value = SimpleNamespace(position=(0, 0, 0), dead=False, on_ground=True)
                plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
                def wait(**_):
                    clock[0] += .25
                    if not recovers and clock[0] >= 3:
                        cancel.set()
                context.wait.side_effect = wait
                def surface(*_, **__):
                    return ((500, 0, 0),) if recovers and clock[0] > 0 else ()
                with (patch.object(follow, 'import_plugin', return_value=plugin),
                      patch.object(follow, '_open_follow_input', return_value=context),
                      patch.object(follow, '_read_battle', return_value=((47, 1, 2, 3, 4), SimpleNamespace(dead=False, on_ground=True))),
                      patch.object(follow, 'import_module'),
                      patch.object(follow, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(follow, 'resolve_navigation_surface', side_effect=surface),
                      patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (500, 0, 0)]) as plan,
                      patch.object(follow, 'follow_navigation_route', side_effect=lambda *_, **__: cancel.set()) as walk):
                    if recovers:
                        follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round',
                                                   map_id=47, teammate='甲', cancel=cancel, snapshot=frame)
                        walk.assert_called_once()
                    else:
                        follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round',
                                                   map_id=47, teammate='甲', cancel=cancel, snapshot=frame)
                        self.assertGreaterEqual(clock[0], 3)
                        plan.assert_not_called()
                        walk.assert_not_called()
                context.move.assert_called()
                context.close.assert_called_once()

    def test_follow_control_stops_on_replay_and_needs_selected_position(self):
        playback = Mock()
        playback.start_background_job.return_value = True
        controller = follow.TeammateFollow(playback, busy=lambda: False, snapshot=frame)
        dialog = SimpleNamespace(_follow=controller, _live=frame(), _teammate_selection='甲',
                                 _teammate_names=('甲',), mode_tabs=Mock(),
                                 follow_button=Mock(), teammate_combo=Mock())
        dialog.mode_tabs.currentIndex.return_value = 0
        BattleMapDialog._update_follow_controls(dialog)
        dialog.follow_button.setEnabled.assert_called_with(True)
        controller.start('round', 47, '甲')
        BattleMapDialog._update_follow_controls(dialog)
        dialog.follow_button.setText.assert_called_with('停止跟随')
        dialog.teammate_combo.setEnabled.assert_called_with(False)
        dialog._live['stale'] = True
        BattleMapDialog._update_follow_controls(dialog)
        self.assertTrue(controller.state()['running'])
        dialog.follow_button.setEnabled.assert_called_with(True)
        dialog._live['stale'] = False
        dialog.mode_tabs.currentIndex.return_value = 1
        BattleMapDialog._update_follow_controls(dialog)
        self.assertFalse(controller.state()['running'])
        dialog.follow_button.setText.assert_called_with('开始跟随')
        dialog.follow_button.setEnabled.assert_called_with(False)
        playback.stop.assert_not_called()
        dialog.mode_tabs.currentIndex.return_value = 0
        dialog._live['teammates'] = (('甲', None),)
        BattleMapDialog._update_follow_controls(dialog)
        dialog.follow_button.setEnabled.assert_called_with(False)

    def test_dead_player_can_select_another_teammate_in_the_waiting_job(self):
        live = frame()
        playback = Mock()
        playback.start_background_job.return_value = True
        controller = follow.TeammateFollow(playback, busy=lambda: False, snapshot=lambda: live)
        self.assertFalse(controller.select('乙'))
        self.assertTrue(controller.start('round', 47, '甲'))
        live.update(dead=True, stale=True, teammates=(), teammate_names=('甲', '乙'))
        dialog = SimpleNamespace(_follow=controller, _live=live, _teammate_selection='甲',
                                 _teammate_names=('甲', '乙'), mode_tabs=Mock(),
                                 follow_button=Mock(), teammate_combo=Mock())
        dialog.mode_tabs.currentIndex.return_value = 0
        dialog._update_follow_controls = lambda: BattleMapDialog._update_follow_controls(dialog)
        dialog._update_follow_controls()
        dialog.teammate_combo.setEnabled.assert_called_with(True)
        dialog.teammate_combo.currentData.return_value = '乙'
        BattleMapDialog._remember_teammate(dialog, 2)
        self.assertEqual(controller.state()['teammate'], '乙')
        self.assertTrue(controller.state()['running'])
        self.assertFalse(controller.select('离开的队友'))
        playback.start_background_job.assert_called_once()
        playback.stop.assert_not_called()

    def test_dead_selection_rejection_restores_the_workers_accepted_teammate(self):
        for selected, revived in (('乙', True), (None, False)):
            with self.subTest(selected=selected, revived=revived):
                live = frame()
                playback = Mock()
                playback.start_background_job.return_value = True
                controller = follow.TeammateFollow(playback, busy=lambda: False, snapshot=lambda: live)
                self.assertTrue(controller.start('round', 47, '甲'))
                dead = dict(live, dead=True, stale=True, teammates=(), teammate_names=('甲', '乙'))
                if not revived:
                    live.update(dead)
                dialog = SimpleNamespace(_follow=controller, _live=dead, _teammate_selection='甲',
                                         _teammate_names=('甲', '乙'), mode_tabs=Mock(),
                                         follow_button=Mock(), teammate_combo=Mock())
                dialog.mode_tabs.currentIndex.return_value = 0
                dialog.teammate_combo.currentData.return_value = selected
                dialog.teammate_combo.findData.return_value = 1
                dialog._update_follow_controls = lambda: BattleMapDialog._update_follow_controls(dialog)
                with patch('macroflow.ui.qt.battle_map_dialog.QSignalBlocker', return_value=nullcontext()):
                    BattleMapDialog._remember_teammate(dialog, 2 if selected else 0)
                self.assertEqual(dialog._teammate_selection, '甲')
                self.assertEqual(controller.state()['teammate'], '甲')
                dialog.teammate_combo.findData.assert_called_once_with('甲')
                dialog.teammate_combo.setCurrentIndex.assert_called_once_with(1)
                self.assertTrue(controller.state()['running'])
                playback.start_background_job.assert_called_once()

    def test_dead_player_waits_for_respawn_then_resumes(self):
        cancel, clock = Event(), [0.]
        context, reader = Mock(), Mock()
        reader.__enter__ = Mock(return_value=reader)
        reader.__exit__ = Mock(return_value=False)
        reader.snapshot_stable.side_effect = lambda: SimpleNamespace(position=(0, 0, 0), dead=clock[0] < .5, on_ground=True)
        plugin = SimpleNamespace(__name__='test_plugin', SSJJReader=Mock(return_value=reader))
        def wait(**_):
            clock[0] += .25
        context.wait.side_effect = wait
        def build(_player, _reader, _map_id, *, check, cancel):
            context.checkpoint.side_effect = check
            return context
        with (patch.object(follow, 'import_plugin', return_value=plugin),
              patch.object(follow, '_open_follow_input', side_effect=build),
              patch.object(follow, '_read_battle', side_effect=lambda *_: (
                  (47, 1, 2, 3, 4), SimpleNamespace(dead=clock[0] < .5, on_ground=True))),
              patch.object(follow, 'import_module'),
              patch.object(follow, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(follow, 'resolve_navigation_surface', return_value=((800, 0, 0),)) as surface,
              patch.object(follow, 'plan_navigation_path', return_value=[(0, 0, 0), (800, 0, 0)]),
              patch.object(follow, 'follow_navigation_route', side_effect=lambda *_, **__: cancel.set()) as walk):
            def snapshot():
                return dict(frame(), dead=clock[0] < .5, stale=clock[0] < .5,
                            teammates=() if clock[0] < .5 else (('甲', (500, 0, 0)), ('乙', (800, 0, 0))))
            follow.run_teammate_follow(Mock(stop_event=Event(), paused=False), battle_id='round',
                                       map_id=47, teammate='甲', cancel=cancel, snapshot=snapshot,
                                       selection=lambda: '乙' if clock[0] >= .25 else '甲')
        self.assertGreaterEqual(clock[0], .5)
        walk.assert_called_once()
        self.assertEqual(surface.call_args.args[1], (800, 0))
        self.assertFalse(walk.call_args.kwargs['align_initial_pitch'])
        context.move.assert_called()
        context.close.assert_called_once()

    def test_navigation_can_keep_current_pitch_while_calibrating_yaw(self):
        from tests.test_ssjj_route_precision import Movement
        movement = Movement()
        sample = movement.snapshot_stable
        def tilted_sample():
            pose = sample()
            pose.pitch = 35
            return pose
        movement.snapshot_stable = tilted_sample
        result = movement.run([(0, 0, 0), (800, 0, 0)], strict_path=True, full_turns=True,
                              align_initial_pitch=False)
        self.assertEqual(result.pitch, 35)
        self.assertAlmostEqual(movement._route_sensitivity, .2)


if __name__ == '__main__':
    unittest.main()
