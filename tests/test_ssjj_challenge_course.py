"""Whole authored challenge courses retain order and settlement evidence."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event
from pathlib import Path
from tempfile import TemporaryDirectory

from macroflow.execution import ssjj_challenge_course as course
from macroflow.execution.python_script import ScriptContext, _request


class ChallengeCourseTests(TestCase):
    def test_nearest_entry_option_crosses_the_script_request(self):
        context = ScriptContext(Mock(), None)
        context._call = Mock()
        context.run_challenge_course('titan', start_from_nearest=True)
        context._call.assert_called_once_with('run_challenge_course', course='titan', start_from_nearest=True)
        with (patch('macroflow.execution.ssjj_challenge_station_plan.load_station_document', return_value=None),
              patch.object(course, 'run_challenge_course', return_value='done') as run):
            self.assertEqual(_request('run_challenge_course', {'course': 'titan', 'start_from_nearest': True},
                                      'player', None, (), 0, {}), 'done')
        run.assert_called_once_with('player', 'titan', start_from_nearest=True)

    def test_nearest_entry_option_reaches_the_saved_station_plan(self):
        saved = {'map_id': 62, 'stations': [{'number': 5}]}
        with (patch('macroflow.execution.ssjj_challenge_station_plan.load_station_document', return_value={}),
              patch('macroflow.execution.ssjj_challenge_station_plan.compile_station_document', return_value=saved),
              patch.object(course, 'run_challenge_course', return_value='done') as run):
            self.assertEqual(_request('run_challenge_course', {'course': 'titan', 'start_from_nearest': True},
                                      'player', None, (), 0, {}), 'done')
        self.assertEqual(run.call_args.args, ('player', 'titan'))
        self.assertEqual(run.call_args.kwargs['numbered_plan'], saved)
        self.assertTrue(run.call_args.kwargs['start_from_nearest'])

    def test_nearest_entry_requires_a_boolean_before_opening_the_game(self):
        for value in (1, 'yes', None):
            with self.subTest(value=value), patch.object(course, 'load_course') as load:
                with self.assertRaises(ValueError):
                    course.run_challenge_course(Mock(), 'titan', start_from_nearest=value)
                load.assert_not_called()

    def test_nearest_entry_uses_xyz_order_and_skips_only_unreachable_candidates(self):
        from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute

        battle = Mock()
        session = SimpleNamespace(map_room='same', combat_room=None)
        battle._active_session.return_value = session
        pose = SimpleNamespace(position=(100, 0, 10), on_ground=True)
        battle._wait_for_route_ready.return_value = pose
        battle._plan_bound_leg.side_effect = [NoCompleteRoute('blocked'), [(100, 0, 10), (130, 0, 10)]]
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()
        with patch.object(course, 'navigation_query') as query:
            self.assertEqual(runner.nearest_entry([(130, 0, 10), (101, 0, 80), (105, 0, 10)]), 0)
        self.assertEqual([call.args[1] for call in battle._plan_bound_leg.call_args_list],
                         [(105, 0, 10), (130, 0, 10)])
        query.assert_called_once_with(62, runner._check)

    def test_nearest_entry_rejects_all_unreachable_before_movement(self):
        from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute

        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        battle._wait_for_route_ready.return_value = SimpleNamespace(position=(0, 0, 10), on_ground=True)
        battle._plan_bound_leg.side_effect = NoCompleteRoute('blocked')
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()
        with patch.object(course, 'navigation_query'), self.assertRaisesRegex(RuntimeError, '接入'):
            runner.nearest_entry([(100, 0, 10)])
        battle.navigate_route.assert_not_called()

    def test_nearest_entry_rejects_wrong_floor_from_real_planner_and_tries_next_stop(self):
        from tools import ssjj_challenge_battle as challenge

        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        battle._wait_for_route_ready.return_value = SimpleNamespace(position=(0, 0, 10), on_ground=True)
        query = Mock(side_effect=[
            {'target': [100, 0, 10], 'points': [(0, 0, 10), (100, 0, 100)]},
            {'target': [200, 0, 10], 'points': [(0, 0, 10), (200, 0, 10)]},
        ])
        battle._plan_bound_leg.side_effect = lambda start, target, checkpoint, **options: challenge._plan_leg(
            start, target, checkpoint, map_id=62, **options)
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()
        with (patch.object(course, 'navigation_query') as navigation,
              patch.object(challenge, 'navigation_graph_bound', return_value=False)):
            navigation.return_value.__enter__.return_value = query
            self.assertEqual(runner.nearest_entry([(100, 0, 10), (200, 0, 10)]), 1)
        self.assertEqual(query.call_count, 2)
        battle.navigate_route.assert_not_called()

    def test_nearest_entry_ties_follow_route_order_and_airborne_pose_is_rejected(self):
        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        pose = SimpleNamespace(position=(0, 0, 10), on_ground=True)
        battle._wait_for_route_ready.return_value = pose
        runner = course.CourseRunner(Mock(), battle, {'map_id': 62})
        runner._check = Mock()
        with patch.object(course, 'navigation_query'):
            self.assertEqual(runner.nearest_entry([(-100, 0, 10), (100, 0, 10)]), 0)
            battle._plan_bound_leg.assert_called_once()
            pose.on_ground = False
            with self.assertRaisesRegex(RuntimeError, '落地'):
                runner.nearest_entry([(-100, 0, 10)])

    def test_nearest_course_skips_prior_phases_and_walks_directly_to_chosen_stop(self):
        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(map_id=62),
                                 _stop_mojin_aim=Mock(), _log_event=Mock())
        phases = [{'mode': 'walk', 'points': [{'position': [10, 0, 10]}]},
                  {'mode': 'authored', 'points': [{'position': [15, 0, 10]},
                                               {'position': [100, 0, 0], 'standing_z': 10, 'transition': 'jump'}],
                   'jump_indices': [2], 'wait_ms': 5, 'fire': {'position': [120, 0, 20]}},
                  {'mode': 'walk', 'points': [{'position': [200, 0, 10]}]}]

        @contextmanager
        def scope(*_a, **_kw):
            try:
                yield battle
            except course.ChallengeBattleSettled:
                pass

        battle.aim.side_effect = course.ChallengeBattleSettled('confirmed')
        with (patch.object(course, 'load_course', return_value={'map_id': 62, 'title': '泰坦', 'phases': phases}),
              patch.object(course, 'challenge_process'), patch.object(course, 'challenge_battle_scope', scope),
              patch.object(course.CourseRunner, 'nearest_entry', return_value=1),
              patch.object(course.CourseRunner, 'run_phase') as phase):
            course.run_challenge_course(player, 'titan', start_from_nearest=True)
        self.assertEqual([call.args[0] for call in phase.call_args_list], [
            {'mode': 'walk', 'points': [{'position': [100, 0, 10]}],
             'wait_ms': 5, 'fire': {'position': [120, 0, 20]}}, phases[2]])

    def test_unknown_course_is_rejected_before_opening_a_battle(self):
        with patch.object(course, 'challenge_battle_scope') as scope:
            with self.assertRaises(ValueError):
                course.run_challenge_course(Mock(), '../other')
        scope.assert_not_called()

    def test_course_requires_the_confirmed_room_and_correct_map(self):
        player = SimpleNamespace(_created_challenge_battle=None)
        with patch.object(course, 'load_course', return_value={'map_id': 62}):
            with self.assertRaisesRegex(RuntimeError, '建房'):
                course.run_challenge_course(player, 'titan')

    def test_same_map_different_race_is_rejected_before_any_input(self):
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(map_id=62, race_type=1))
        with (patch.object(course, 'load_course', return_value={'map_id': 62, 'race_type': 1002}),
              patch.object(course, 'challenge_process') as process):
            with self.assertRaisesRegex(RuntimeError, '模式'):
                course.run_challenge_course(player, 'titan')
        process.assert_not_called()
        player._created_challenge_battle = SimpleNamespace(map_id=83)
        with patch.object(course, 'load_course', return_value={'map_id': 62}):
            with self.assertRaisesRegex(RuntimeError, '地图'):
                course.run_challenge_course(player, 'titan')

    def test_phases_run_in_order_and_final_aim_must_confirm_settlement(self):
        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(map_id=62, process='process'),
                                 _stop_mojin_aim=Mock(), _log_event=Mock())
        plan = {'map_id': 62, 'title': '泰坦', 'phases': [{'id': 1}, {'id': 2}]}

        @contextmanager
        def scope(*_a, **_kw):
            try:
                yield battle
            except course.ChallengeBattleSettled:
                pass

        battle.aim.side_effect = course.ChallengeBattleSettled('confirmed')
        with (patch.object(course, 'load_course', return_value=plan),
              patch.object(course, 'challenge_process', return_value='process'),
              patch.object(course, 'challenge_battle_scope', scope),
              patch.object(course.CourseRunner, 'run_phase') as phase):
            course.run_challenge_course(player, 'titan')
        self.assertEqual([c.args[0] for c in phase.call_args_list], plan['phases'])
        battle.aim.assert_called_once_with(seconds=0, target_point='head', use_weapon_skill=True)

    def test_failed_transition_never_reaches_later_phase_or_final_aim(self):
        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(map_id=62, process='process'),
                                 _stop_mojin_aim=Mock(), _log_event=Mock())
        @contextmanager
        def scope(*_a, **_kw):
            yield battle
        with (patch.object(course, 'load_course', return_value={'map_id': 62, 'title': '泰坦', 'phases': [{}, {}]}),
              patch.object(course, 'challenge_process', return_value='process'),
              patch.object(course, 'challenge_battle_scope', scope),
              patch.object(course.CourseRunner, 'run_phase', side_effect=RuntimeError('jump blocked')) as phase):
            with self.assertRaisesRegex(RuntimeError, 'jump blocked'):
                course.run_challenge_course(player, 'titan')
        self.assertEqual(phase.call_count, 1)
        battle.aim.assert_not_called()

    def test_bridge_sends_only_the_course_identifier(self):
        context = ScriptContext(Mock(), None)
        context._call = Mock()
        context.run_challenge_course('titan')
        context._call.assert_called_once_with('run_challenge_course', course='titan')
        player = Mock()
        with patch.object(course, 'run_challenge_course', return_value='done') as run:
            self.assertEqual(_request('run_challenge_course', {'course': 'titan'}, player, None, (), 0, {}), 'done')
        run.assert_called_once_with(player, 'titan')

    def test_numbered_course_runs_in_the_same_scope_and_does_not_start_implicit_aim(self):
        from macroflow.execution import ssjj_challenge_stations as stations
        battle = Mock()
        battle._active_session.return_value = SimpleNamespace(map_room='same', combat_room=None)
        player = SimpleNamespace(_created_challenge_battle=SimpleNamespace(map_id=62),
                                 _stop_mojin_aim=Mock(), _log_event=Mock())
        plan = {'map_id': 62, 'title': '泰坦', 'phases': []}
        saved = {'stations': [{'number': 7, 'position': [100, 0, 10], 'tasks': []}]}
        run_script = Mock()
        @contextmanager
        def scope(*_a, **_kw):
            try:
                yield battle
            except course.ChallengeBattleSettled:
                pass
        executor = Mock()
        executor.run.side_effect = course.ChallengeBattleSettled('confirmed')
        with (patch.object(course, 'load_course', return_value=plan),
              patch.object(course, 'challenge_process', return_value='process'),
              patch.object(course, 'challenge_battle_scope', scope),
              patch.object(stations, 'StationRunner', return_value=executor) as construct):
            result = course.run_challenge_course(player, 'titan', numbered_plan=saved, run_script=run_script)
        self.assertTrue(result['settled'])
        executor.run.assert_called_once_with(saved['stations'])
        self.assertIs(construct.call_args.kwargs['run_script'], run_script)
        battle.aim.assert_not_called()


class CourseInputTests(TestCase):
    def inputs(self, replies):
        base = Mock()
        base.forward = False
        session = Mock()
        session.player.return_value = SimpleNamespace(position=(0, 0, 10), yaw=0, on_ground=True, client_time=1)
        inputs = course.CourseInput(base, session, Mock(side_effect=replies), 'authored')
        inputs.checkpoint = Mock()
        return inputs, base

    def test_authored_grounded_motion_still_requires_support(self):
        inputs, base = self.inputs([{'clear': False}])
        with self.assertRaisesRegex(RuntimeError, '碰撞'):
            inputs.move(forward=True)
        base.move.assert_not_called()
        base.release.assert_called_once()
        self.assertEqual(inputs.query.call_count, 1)

    def test_normal_navmesh_motion_uses_existing_planner_without_flat_prediction(self):
        inputs, base = self.inputs([])
        inputs.mode = 'walk'
        inputs.move(forward=True)
        inputs.query.assert_not_called()
        base.move.assert_called_once_with(forward=True)

    def test_authored_drop_allows_clear_flight_after_the_ground_check(self):
        inputs, base = self.inputs([{'clear': False}, {'clear': True}])
        inputs.airborne_leg = True
        inputs.move(forward=True)
        base.move.assert_called_once_with(forward=True)
        self.assertEqual([c.args[0]['courseMode'] for c in inputs.query.call_args_list], ['walk', 'air'])

    def test_jump_pulses_are_delivered_even_after_a_slow_collision_request(self):
        inputs, base = self.inputs([{'clear': True}])
        inputs.jumping = True
        now = [1.0]
        def reply(_request):
            now[0] += .2
            return {'clear': True}
        inputs.query.side_effect = reply
        with (patch.object(course, 'monotonic', side_effect=lambda: now[0]),
              patch.object(course, '_private_input', return_value=base)):
            inputs.move(forward=True)
            base.key.assert_called_with(32, True)
            now[0] += .03
            inputs.move(forward=True)
            base.key.assert_called_with(32, False)
            now[0] += .06
            inputs.move(forward=True)
            base.key.assert_called_with(32, True)

    def process_inputs(self, replies):
        from macroflow.execution.ssjj_rift_input import _ProcessRoute
        inputs, _base = self.inputs(replies)
        base = _ProcessRoute(Mock(), Mock(), 100, Mock(), Mock(), None)
        base.combat_enabled = True
        base._send = Mock(return_value=1)
        base.checkpoint = Mock()
        base.release = Mock()
        base.key = Mock()
        base._exports = Mock()
        base._exports.release_route_keys.return_value = {'released': True}
        inputs.base = base
        inputs.jumping = True
        return inputs, base

    def test_wall_jump_suppresses_forward_until_a_fresh_raised_pose_is_clear(self):
        inputs, base = self.process_inputs([{'clear': False}, {'clear': False}, {'clear': True},
                                           {'clear': False}, {'clear': True}])
        with patch.object(course, '_private_input', return_value=base):
            inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
            base.key.assert_called_with(32, True)
            base._send.assert_not_called()
            requests = [c.args[0] for c in inputs.query.call_args_list]
            self.assertEqual(requests[-1]['courseSweep'], ((0, 0, 10), (0, 0, 55)))
            inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
            base._send.assert_not_called()
            inputs.session.player.return_value = SimpleNamespace(
                position=(0, 0, 60), yaw=0, on_ground=False, client_time=2)
            inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
        self.assertEqual(base._send.call_args.args[0], ['W'])
        self.assertEqual(base._send.call_args.args[-1], 240)

    def test_blocked_vertical_jump_releases_before_sending_space_or_forward(self):
        inputs, base = self.process_inputs([{'clear': False}, {'clear': False}, {'clear': False}])
        with patch.object(course, '_private_input', return_value=base):
            with self.assertRaisesRegex(RuntimeError, '碰撞'):
                inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
        base.key.assert_not_called()
        base._send.assert_not_called()
        base.release.assert_called_once()

    def test_clear_horizontal_jump_uses_separate_space_and_validator_accepts_slow_lease(self):
        inputs, base = self.process_inputs([{'clear': True}, {'clear': True}])
        with patch.object(course, '_private_input', return_value=base):
            inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
            inputs.release()
        self.assertEqual([c.args for c in base.key.call_args_list], [(32, True), (32, False)])
        self.assertEqual(base._send.call_args.args[0], ['W'])
        base.release.assert_called_once()

    def test_double_space_continues_while_fresh_low_airborne_frames_still_block_forward(self):
        inputs, base = self.process_inputs([])
        inputs.query.side_effect = lambda request: {
            'clear': request['courseSweep'][0][:2] == request['courseSweep'][1][:2]}
        now = [1.0]
        with (patch.object(course, '_private_input', return_value=base),
              patch.object(course, 'monotonic', side_effect=lambda: now[0])):
            for tick, height, elapsed in ((1, 10, 0), (2, 20, .03), (3, 35, .06), (4, 45, .06)):
                now[0] += elapsed
                inputs.session.player.return_value = SimpleNamespace(
                    position=(0, 0, height), yaw=0, on_ground=tick == 1, client_time=tick)
                inputs.move(forward=True, slow_walk=True, lease_seconds=.24)
        self.assertEqual([c.args for c in base.key.call_args_list],
                         [(32, True), (32, False), (32, True), (32, False)])
        base._send.assert_not_called()

    def test_cancel_checkpoint_releases_the_separate_space_key(self):
        inputs, base = self.process_inputs([{'clear': True}, {'clear': True}])
        with patch.object(course, '_private_input', return_value=base):
            inputs.move(forward=True, lease_seconds=.24)
            inputs.checkpoint = course.CourseInput.checkpoint.__get__(inputs)
            def cancelled(_session, release):
                release()
                raise course.ChallengeStopped('cancelled')
            with patch.object(course, '_course_checkpoint', side_effect=cancelled):
                with self.assertRaisesRegex(course.ChallengeStopped, 'cancelled'):
                    inputs.move(forward=True)
        self.assertEqual([c.args for c in base.key.call_args_list], [(32, True), (32, False)])
        base.release.assert_called_once()


class CoursePhaseTests(TestCase):
    def runner(self):
        self.player = Mock(stop_event=Event())
        self.session = SimpleNamespace(map_room='same', combat_room=None, deadline=None, reader=Mock(), nearby_frame=Mock(return_value=None), playback_player=None, input_guard=Mock(),
                                       player=Mock(return_value=SimpleNamespace(position=(0, 0, 10), on_ground=True)))
        self.battle = Mock()
        self.battle._active_session.return_value = self.session
        self.battle._wait_for_route_ready.return_value = SimpleNamespace(position=(0, 0, 10), on_ground=True)
        runner = course.CourseRunner(self.player, self.battle, {'map_id': 62})
        runner._check = Mock(return_value=0)
        return runner

    def test_an_authored_landing_is_checked_before_the_phase_finishes(self):
        runner = self.runner()
        phase = {'mode': 'authored', 'points': [{'position': [200, 0, 10], 'grounded': True,
                                               'transition': 'drop'}]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', return_value=SimpleNamespace(position=(200, 0, 150), on_ground=True))):
            with self.assertRaisesRegex(RuntimeError, '未确认通过'):
                runner.run_phase(phase)
        self.battle._plan_bound_leg.assert_not_called()

    def test_an_authored_phase_uses_protected_door_points(self):
        runner = self.runner()
        phase = {'mode': 'authored', 'points': [
            {'position': [0, 0, 10], 'flag': 6}, {'position': [200, 0, 10]},
        ]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', return_value=SimpleNamespace(position=(200, 0, 10), on_ground=True)) as follow):
            runner.run_phase(phase)
        self.assertEqual(follow.call_args.kwargs['required_indices'], {0})
        self.assertEqual(follow.call_args.kwargs['stop_indices'], {0})

    def test_gate_action_occurs_before_following_the_post_door_leg(self):
        runner = self.runner()
        runner._gate = Mock()
        refreshed = SimpleNamespace(position=(0, 0, 10), on_ground=True, yaw=45)
        self.session.player.return_value = refreshed
        phase = {'mode': 'authored', 'points': [
            {'position': [0, 0, 10], 'flag': 6}, {'position': [200, 0, 10]},
        ]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        def follow(_inputs, _route, **options):
            result, _index = options['on_progress'](SimpleNamespace(position=(0, 0, 10), on_ground=True), 1)
            self.assertIs(result, refreshed)
            runner._gate.assert_called_once_with((0, 0, 10), (200, 0, 10))
            return SimpleNamespace(position=(200, 0, 10), on_ground=True)
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', side_effect=follow)):
            runner.run_phase(phase)

    def test_numbered_import_keeps_e_gate_interaction_without_blind_attack(self):
        runner = self.runner()
        runner._gate = Mock()
        refreshed = SimpleNamespace(position=(0, 0, 10), on_ground=True, yaw=45)
        self.session.player.return_value = refreshed
        phase = {'mode': 'authored', 'attack_gates': False, 'points': [
            {'position': [0, 0, 10], 'flag': 6}, {'position': [200, 0, 10]},
        ]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        def follow(_inputs, _route, **options):
            result, _index = options['on_progress'](SimpleNamespace(position=(0, 0, 10), on_ground=True), 1)
            self.assertIs(result, refreshed)
            runner._gate.assert_called_once_with((0, 0, 10), (200, 0, 10), attack=False)
            return SimpleNamespace(position=(200, 0, 10), on_ground=True)
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', side_effect=follow)):
            runner.run_phase(phase)

    def test_non_firing_gate_preserves_two_scoped_e_pulses(self):
        for attack in (False, True):
            with self.subTest(attack=attack):
                runner = self.runner()
                origin = SimpleNamespace(position=(100, 0, 10), on_ground=True)
                self.session.player = Mock(return_value=origin)
                runner._fire = Mock()
                channel = Mock()
                base = Mock()
                @contextmanager
                def inputs(*a):
                    yield base
                with (patch.object(course, '_route_input', inputs),
                      patch.object(course, '_private_input', return_value=channel)):
                    if attack:
                        runner._gate(origin.position, (200, 0, 10))
                    else:
                        runner._gate(origin.position, (200, 0, 10), attack=False)
                if attack:
                    runner._fire.assert_called_once_with((200, 0, 45), 2000, origin.position)
                else:
                    runner._fire.assert_not_called()
                self.assertEqual([c.args for c in channel.key.call_args_list],
                                 [(69, True), (69, False), (69, True), (69, False)])
                self.assertEqual([c.kwargs for c in base.wait.call_args_list], [{'ms': 50}] * 4)

    def test_jump_checkpoint_requires_actual_rise_and_horizontal_progress(self):
        runner = self.runner()
        phase = {'mode': 'authored', 'jump_indices': [1], 'points': [
            {'position': [67, 0, 106]}, {'position': [200, 0, 106]}]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        def follow(_inputs, _route, **options):
            progress = options['on_progress']
            self.assertEqual(progress(SimpleNamespace(position=(0, 0, 30), on_ground=False), 1)[1], 1)
            self.assertEqual(progress(SimpleNamespace(position=(0, 0, 106), on_ground=False), 1)[1], 1)
            self.assertEqual(progress(SimpleNamespace(position=(55, 0, 100), on_ground=False), 1)[1], 2)
            return SimpleNamespace(position=(200, 0, 106), on_ground=True)
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', side_effect=follow)):
            runner.run_phase(phase)

    def test_wrong_pad_or_absent_airborne_transition_does_not_complete_phase(self):
        runner = self.runner()
        phase = {'mode': 'authored', 'points': [
            {'position': [200, 0, 110], 'transition': 'launch_pad', 'transition_entry': [100, 0, 10]},
        ]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', return_value=SimpleNamespace(position=(200, 0, 110), on_ground=True))):
            with self.assertRaisesRegex(RuntimeError, '起跳'):
                runner.run_phase(phase)

    def test_wave_wait_borrows_the_current_battle_aim_and_retains_room_guard(self):
        runner = self.runner()
        now = [1.0]
        def aim(**options):
            self.assertEqual(options['seconds'], 1)
            now[0] += options['seconds']
        self.battle.aim.side_effect = aim
        with patch.object(course, 'monotonic', side_effect=lambda: now[0]):
            runner._fight_wait(1000)
        self.battle.aim.assert_called_once()
        self.assertEqual(self.session.combat_room, self.session.map_room)

    def test_pause_inside_wave_checkpoint_preserves_remaining_positive_aim_duration(self):
        runner = self.runner()
        now = [1.0]
        def check():
            now[0] += 10
            return 10
        runner._check.side_effect = check
        self.battle.aim.side_effect = lambda **options: now.__setitem__(0, now[0] + options['seconds'])
        with patch.object(course, 'monotonic', side_effect=lambda: now[0]):
            runner._fight_wait(1000)
        self.battle.aim.assert_called_once_with(seconds=1, target_point='head', use_weapon_skill=True)

    def test_wave_expiry_during_checkpoint_does_not_start_indefinite_or_negative_aim(self):
        runner = self.runner()
        now = [1.0]
        def check():
            now[0] += 2
            return 0
        runner._check.side_effect = check
        with patch.object(course, 'monotonic', side_effect=lambda: now[0]):
            runner._fight_wait(1000)
        self.battle.aim.assert_not_called()

    def test_fixed_fire_borrows_the_existing_session_input(self):
        runner = self.runner()
        state = SimpleNamespace(position=(0, 0, 10), on_ground=True)
        self.session.player = Mock(return_value=state)
        ticks = iter(range(1000))
        self.session.aim_frame = Mock(side_effect=lambda *_a, **_kw: (
            next(ticks), (0, 0, 40), (0, 0), (-.05, -.05), [], state))
        runner._wait = Mock()
        now = [0]
        def clock():
            now[0] += .05
            return now[0]
        with (patch.object(course, 'monotonic', side_effect=clock),
              patch.object(course, '_AimInputs') as held,
              patch('macroflow.execution.ssjj_aim._fixed_aim_tick', return_value=None) as tick):
            tick.side_effect = lambda _frame, _target, inputs, *_rest: inputs.set_fire(True)
            runner._fire((100, 0, 40), 300, (0, 0, 10))
        held.assert_called_once_with(self.session)
        held.return_value.close.assert_called_once()
        self.assertGreater(tick.call_count, 0)
        self.assertGreater(held.return_value.hold_fire.call_count, 1)

    def test_cancel_during_a_phase_releases_all_route_inputs(self):
        runner = self.runner()
        base = Mock()
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield base
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', side_effect=course.ChallengeStopped('cancelled'))):
            with self.assertRaisesRegex(course.ChallengeStopped, 'cancelled'):
                runner.run_phase({'mode': 'authored', 'points': [{'position': [200, 0, 10]}]})
        base.release.assert_called_once()

    def test_changed_room_stops_the_course(self):
        runner = self.runner()
        self.session.map_room = 'another'
        with patch.object(course, '_course_checkpoint'):
            with self.assertRaisesRegex(RuntimeError, '对局'):
                course.CourseRunner._check(runner)

    def test_airborne_before_entering_the_named_pad_is_insufficient(self):
        runner = self.runner()
        phase = {'mode': 'authored', 'points': [
            {'position': [600, 0, 110], 'transition': 'launch_pad', 'transition_entry': [400, 0, 10]}]}
        @contextmanager
        def query(*a, **kw):
            yield Mock()
        @contextmanager
        def inputs(*a):
            yield Mock()
        def follow(_inputs, _route, **options):
            progress = options['on_progress']
            progress(SimpleNamespace(position=(0, 0, 10), on_ground=False), 1)
            progress(SimpleNamespace(position=(400, 0, 10), on_ground=True), 1)
            return SimpleNamespace(position=(600, 0, 110), on_ground=True)
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route', side_effect=follow)):
            with self.assertRaisesRegex(RuntimeError, '起跳'):
                runner.run_phase(phase)

    def test_all_supplied_phases_reach_confirmed_settlement_with_mocked_motion(self):
        for name in ('titan', 'jueming', 'lost_city'):
            with self.subTest(course=name):
                plan = course.load_course(name)
                runner = self.runner()
                self.session.player = Mock()
                self.session.input_guard = Mock()
                self.battle._plan_bound_leg.side_effect = lambda a, b, *_a, **_kw: [a, b]
                self.battle.aim.side_effect = course.ChallengeBattleSettled('native confirmed')
                self.player._created_challenge_battle = SimpleNamespace(
                    map_id=plan['map_id'], race_type=plan['race_type'])
                runner.plan = plan
                runner._gate = Mock()
                runner._fire = Mock()
                runner._fight_wait = Mock()
                def planned_drop(record):
                    state = SimpleNamespace(position=course._standing_point(record), on_ground=True)
                    self.battle._wait_for_route_ready.return_value = state
                    return state
                runner._planned_drop = Mock(side_effect=planned_drop)
                @contextmanager
                def query(*a, **kw):
                    yield Mock(return_value={'clear': True})
                @contextmanager
                def inputs(*a):
                    yield Mock()
                @contextmanager
                def scope(*a, **kw):
                    try:
                        yield self.battle
                    except course.ChallengeBattleSettled:
                        pass
                def follow(held, route, **options):
                    for index, position in enumerate(route.points):
                        pad = any(tuple(r.get('transition_entry', ())) == position
                                  for p in plan['phases'] for r in p['points'])
                        state = SimpleNamespace(position=position, yaw=0, on_ground=not pad)
                        self.session.player.return_value = state
                        options['on_progress'](state, index)
                        held.move(forward=True)
                        options['on_progress'](state, index + 1)
                    self.battle._wait_for_route_ready.return_value = state
                    return state
                with (patch.object(course, 'CourseRunner', return_value=runner),
                      patch.object(course, 'challenge_process', return_value='process'),
                      patch.object(course, 'challenge_battle_scope', scope),
                      patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
                      patch.object(course, 'follow_route', side_effect=follow),
                      patch.object(course.CourseInput, 'checkpoint'),
                      patch.object(course, '_private_input', return_value=Mock())):
                    result = course.run_challenge_course(self.player, name)
                self.assertEqual(result, {'settled': True, 'map_id': plan['map_id']})

    def test_planned_drop_uses_live_physics_and_replans_from_actual_landing(self):
        runner = self.runner()
        start = SimpleNamespace(position=(0, 0, 500), on_ground=True)
        landing = SimpleNamespace(position=(80, 0, 10), on_ground=True)
        self.battle._wait_for_route_ready.return_value = start
        self.session.reader.read_rift_movement.return_value = (62, {
            'gravity': 2000, 'gravityFactor': 1, 'jumpVelocity': 600,
            'groundSpeed': 400, 'airAcceleration': 1600, 'weightless': False, 'fallDamage': True})
        runner._run_segment = Mock(return_value=landing)
        request = Mock(return_value={'target': [100, 0, 10], 'points': [(0, 0, 500), (20, 0, 500)],
                                     'transition': {'kind': 'drop', 'launch': [20, 0, 500],
                                                    'crossing': [60, 0, 500], 'landing': [90, 0, 10],
                                                    'dropCount': 1}})
        @contextmanager
        def query(*a, **kw):
            yield request
        @contextmanager
        def inputs(*a):
            yield Mock()
        def descend(*a):
            self.battle._wait_for_route_ready.return_value = landing
        with (patch.object(course, 'navigation_query', query), patch.object(course, '_route_input', inputs),
              patch.object(course, 'follow_route') as follow,
              patch('macroflow.execution.ssjj_rift_navigation._traverse_drop', side_effect=descend) as traverse):
            runner._planned_drop({'position': [100, 0, 10], 'transition': 'planned_drop'})
        physics = request.call_args.args[0]['drop']['physics']
        self.assertEqual(physics['maxDrop'], 490)
        self.assertEqual(physics['maxJumpDrop'], 400)
        self.assertEqual(follow.call_args.kwargs['final_yaw'], 0)
        self.assertIs(traverse.call_args.args[1], self.session.reader)
        self.assertEqual(runner._run_segment.call_args.args[0], {
            'mode': 'walk', 'points': [{'position': [100, 0, 10]}]})


class CourseCheckpointTests(TestCase):
    def test_pause_extends_the_actual_deadline_before_rechecking_activity(self):
        session = SimpleNamespace(deadline=50, active=Mock())
        with (patch.object(course, '_session_checkpoint', return_value=True),
              patch.object(course, 'monotonic', side_effect=[10, 20])):
            course._course_checkpoint(session)
        self.assertEqual(session.deadline, 60)
        session.active.assert_called_once()


class NumberedStationTests(TestCase):
    def executor(self, frames, *, wave=3, door_states=()):
        from macroflow.execution.ssjj_challenge_stations import StationRunner

        self.now = 0.0
        self.trace = []
        self.actor = SimpleNamespace(position=(100, 0, 10), on_ground=True)
        self.session = SimpleNamespace(map_room='room', reader=SimpleNamespace(), playback_player=None, deadline=None,
                                       player=Mock(return_value=self.actor))
        self.session.pve = Mock()
        self.session.pve.read_enemy_counts.return_value = SimpleNamespace(map_id=62, mobs=0, bosses=0)
        self.runner = SimpleNamespace(session=self.session, room='room', plan={'map_id': 62},
                                      player=Mock(), _check=Mock(return_value=0), _wait=Mock(),
                                      run_phase=Mock())
        self.runner._wait.side_effect = lambda ms: setattr(self, 'now', self.now + ms / 1000)
        self.session.aim_frame = Mock(side_effect=frames)
        progress = Mock()
        states = iter(door_states)
        def sample(room):
            self.assertEqual(room, 'room')
            state = next(states, ('unknown', 0))
            return SimpleNamespace(door_state=state[0], sequence=state[1], wave=wave,
                                   wave_sequence=state[2] if len(state) > 2 else 0)
        progress.sample.side_effect = sample
        progress.begin_door.return_value = 0
        self.progress = progress
        with patch('macroflow.execution.ssjj_challenge_stations.ChallengeProgress', return_value=progress):
            return StationRunner(self.runner, run_script=lambda path: self.trace.append(('script', path)))

    def frame(self, tick, enemies=()):
        return (tick, (100, 0, 20), (0, 0), (-.1, -.1), enemies,
                SimpleNamespace(position=(100, 0, 10), on_ground=True))

    @contextmanager
    def controls(self):
        from macroflow.execution import ssjj_challenge_stations as stations
        aim = Mock()
        aim.__enter__ = Mock(return_value=aim)
        aim.__exit__ = Mock(return_value=False)
        aim.tick.side_effect = lambda *_a, **_kw: self.trace.append('fire')
        with (patch.object(stations, 'StationAim', return_value=aim),
              patch.object(stations, 'monotonic', side_effect=lambda: self.now)):
            yield aim

    def test_red_door_waits_for_fresh_activation_then_stops_at_break(self):
        executor = self.executor([self.frame(1), self.frame(2)], door_states=[
            ('unknown', 0), ('inactive', 1), ('active', 2), ('broken', 3)])
        with self.controls() as aim:
            executor.red_door({'target': [120, 0, 20], 'timeout_seconds': 1}, self.actor.position)
        self.assertEqual(self.trace, ['fire'])
        aim.tick.assert_called_once()
        self.progress.begin_door.assert_called_once()

    def test_red_door_never_fires_after_unpaired_break_and_times_out(self):
        executor = self.executor([], door_states=[('broken', 1)] * 100)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '红门'):
            executor.red_door({'target': [120, 0, 20], 'timeout_seconds': .05}, self.actor.position)
        aim.tick.assert_not_called()

    def test_red_door_stops_firing_when_it_becomes_inactive(self):
        executor = self.executor([self.frame(1)], door_states=[
            ('active', 1), ('inactive', 2), ('inactive', 2), ('broken', 3)])
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '红门'):
            executor.red_door({'target': [120, 0, 20], 'timeout_seconds': .05}, self.actor.position)
        aim.tick.assert_called_once()
        self.assertGreaterEqual(aim.release.call_count, 1)

    def test_clear_does_not_count_repeated_frames_as_empty_time(self):
        executor = self.executor([self.frame(1)] * 20)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'wave': 3, 'no_mobs_seconds': .02, 'timeout_seconds': .06}, self.actor.position)
        aim.tick.assert_not_called()

    def test_clear_waits_for_known_wave_and_attacks_the_living_boss(self):
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(i, [boss]) for i in range(1, 8)],
                                 door_states=[('unknown', 0), ('unknown', 1, 1)] * 4)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'wave': 3, 'no_mobs_seconds': .02, 'timeout_seconds': .06}, self.actor.position)
        self.assertEqual(aim.tick.call_count, 3)

    def test_live_mob_without_an_aimable_body_prevents_clear_completion(self):
        executor = self.executor([self.frame(i) for i in range(1, 20)])
        self.session.pve.read_enemy_counts.return_value = SimpleNamespace(map_id=62, mobs=1, bosses=0)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'wave': 3, 'no_mobs_seconds': .02, 'timeout_seconds': .06}, self.actor.position)
        aim.tick.assert_not_called()

    def test_unknown_wave_initial_empty_state_does_not_complete_clear(self):
        executor = self.executor([self.frame(i) for i in range(1, 20)], wave=None)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'no_mobs_seconds': .02, 'timeout_seconds': .06}, self.actor.position)
        aim.tick.assert_not_called()

    def test_cached_wave_from_a_previous_station_does_not_authorize_initial_zero(self):
        executor = self.executor([self.frame(i) for i in range(1, 20)], wave=3)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'no_mobs_seconds': .02, 'timeout_seconds': .06}, self.actor.position)
        aim.tick.assert_not_called()

    def test_clear_can_follow_observed_mobs_then_fresh_zero_without_wave_field(self):
        mob = SimpleNamespace(identity=4, boss=False, feet=(120, 0, 10), center=(120, 0, 30))
        dead = SimpleNamespace(identity=4, boss=False, dead=True, feet=None, center=None)
        executor = self.executor([self.frame(1, [mob]), self.frame(2, [dead]), self.frame(3), self.frame(4)], wave=None)
        self.session.pve.read_enemy_counts.side_effect = [
            SimpleNamespace(map_id=62, mobs=1, bosses=0), SimpleNamespace(map_id=62, mobs=0, bosses=0),
            SimpleNamespace(map_id=62, mobs=0, bosses=0), SimpleNamespace(map_id=62, mobs=0, bosses=0)]
        with self.controls() as aim:
            executor.clear({'no_mobs_seconds': .02, 'timeout_seconds': 1}, self.actor.position)
        aim.tick.assert_called_once()

    def test_wrong_wave_never_fires_or_completes_clear(self):
        executor = self.executor([], wave=2)
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'wave': 3, 'no_mobs_seconds': .02, 'timeout_seconds': .05}, self.actor.position)
        aim.tick.assert_not_called()

    def test_long_clear_interval_outlasts_the_default_waiting_budget(self):
        executor = self.executor([self.frame(i) for i in range(1, 8)],
                                 door_states=[('unknown', 0), ('unknown', 1, 1)] * 4)
        self.runner._wait.side_effect = lambda ms: setattr(self, 'now', self.now + 200)
        with self.controls() as aim:
            executor.clear({'no_mobs_seconds': 600}, self.actor.position)
        self.assertEqual(self.now, 600)
        aim.tick.assert_not_called()

    def test_explicit_clear_timeout_still_limits_a_long_clear_interval(self):
        executor = self.executor([self.frame(i) for i in range(1, 8)],
                                 door_states=[('unknown', 0), ('unknown', 1, 1)] * 4)
        self.runner._wait.side_effect = lambda ms: setattr(self, 'now', self.now + 200)
        with self.controls(), self.assertRaisesRegex(TimeoutError, '清怪'):
            executor.clear({'no_mobs_seconds': 600, 'timeout_seconds': 400}, self.actor.position)
        self.assertEqual(self.now, 400)

    def test_boss_runs_selected_script_once_before_first_shot(self):
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1), self.frame(2, [boss]), self.frame(3, [boss])])
        settled = course.ChallengeBattleSettled('confirmed')
        def check():
            if self.trace == [('script', 'scripts/切换/拉加成.py'), 'fire']:
                raise settled
            return 0
        self.runner._check.side_effect = check
        with self.controls(), self.assertRaises(course.ChallengeBattleSettled):
            executor.boss({'before_script': 'scripts/切换/拉加成.py', 'timeout_seconds': 1}, self.actor.position)
        self.assertEqual(self.trace, [('script', 'scripts/切换/拉加成.py'), 'fire'])

    def test_boost_failure_prevents_any_attack(self):
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1, [boss])])
        executor.run_script = Mock(side_effect=RuntimeError('helper failed'))
        with self.controls() as aim, self.assertRaisesRegex(RuntimeError, 'helper failed'):
            executor.boss({'before_script': 'scripts/切换/拉加成.py', 'timeout_seconds': 1}, self.actor.position)
        aim.tick.assert_not_called()

    def test_unchecked_boost_runs_boss_without_a_script(self):
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1, [boss]), self.frame(2, [boss])])
        executor.run_script = Mock()
        self.runner._check.side_effect = lambda: (_ for _ in ()).throw(
            course.ChallengeBattleSettled('confirmed')) if self.trace == ['fire'] else 0
        with self.controls(), self.assertRaises(course.ChallengeBattleSettled):
            executor.boss({'timeout_seconds': 1}, self.actor.position)
        executor.run_script.assert_not_called()

    def test_boost_moving_off_the_station_prevents_boss_fire(self):
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1, [boss])])
        executor.run_script = Mock(side_effect=lambda _path: setattr(self.actor, 'position', (400, 0, 10)))
        with self.controls() as aim, self.assertRaisesRegex(RuntimeError, '站位'):
            executor.boss({'before_script': 'boost.py', 'timeout_seconds': 1}, (100, 0, 10))
        aim.tick.assert_not_called()

    def test_station_navigation_does_not_inherit_legacy_firing_or_gate_actions(self):
        executor = self.executor([])
        executor.boss = Mock(side_effect=course.ChallengeBattleSettled('confirmed'))
        with self.controls(), self.assertRaises(course.ChallengeBattleSettled):
            executor.run([{'number': 7, 'position': [100, 0, 10],
                           'phase': {'mode': 'authored', 'points': [{'position': [100, 0, 10], 'flag': 6}],
                                     'jump_indices': [1], 'wait_ms': 20000, 'fire': {'position': [120, 0, 20]}},
                           'tasks': [{'type': 'boss'}]}])
        self.assertEqual(self.runner.run_phase.call_args.args[0], {
            'mode': 'authored', 'points': [{'position': [100, 0, 10], 'flag': 6}],
            'jump_indices': [1], 'attack_gates': False})

    def test_nearest_station_walks_to_selected_stop_then_runs_its_tasks_in_order(self):
        executor = self.executor([])
        self.runner.nearest_entry = Mock(return_value=1)
        rows = [
            {'number': 2, 'position': [0, 0, 10], 'tasks': [{'type': 'clear', 'tag': 'skipped'}]},
            {'number': 5, 'position': [100, 0, 10], 'tasks': [{'type': 'clear', 'tag': 'chosen'}],
             'phase': {'mode': 'authored', 'points': [{'position': [50, 0, 10]},
                                                    {'position': [100, 0, 10], 'transition': 'jump'}],
                       'jump_indices': [2]}},
            {'number': 9, 'position': [100, 0, 10], 'tasks': [{'type': 'boss'}]},
        ]
        executor.clear = Mock()
        executor.boss = Mock(side_effect=course.ChallengeBattleSettled('confirmed'))
        with self.controls(), self.assertRaises(course.ChallengeBattleSettled):
            executor.run(rows, start_from_nearest=True)
        self.runner.nearest_entry.assert_called_once_with([(0, 0, 10), (100, 0, 10), (100, 0, 10)])
        self.assertEqual(self.runner.run_phase.call_args_list[0].args[0], {
            'mode': 'walk', 'points': [{'position': [100, 0, 10]}], 'attack_gates': False})
        self.assertEqual(self.runner.run_phase.call_count, 2)
        executor.clear.assert_called_once_with(rows[1]['tasks'][0], (100, 0, 10))
        executor.boss.assert_called_once_with(rows[2]['tasks'][0], (100, 0, 10))
        self.assertIsNone(self.runner.progress_observer)

    def test_station_aim_borrows_current_input_and_releases_it_on_exit(self):
        from macroflow.execution import ssjj_challenge_stations as stations
        held = Mock(held=True)
        session = Mock()
        frame = SimpleNamespace(camera=(100, 0, 20), angles=(0, 0), gains=(-.1, -.1), fresh_until=4)
        with patch.object(stations, '_AimInputs', return_value=held) as construct:
            with stations.StationAim(session) as aim:
                aim.tick(frame, (120, 0, 20), use_skill=True)
        construct.assert_called_once_with(session)
        held.hold_fire.assert_called_once_with(fresh_until=4)
        held.pulse_skill.assert_called_once_with(fresh_until=4)
        held.close.assert_called_once()

    def test_door_activation_during_preceding_clear_keeps_its_station_barrier(self):
        executor = self.executor([self.frame(1)], door_states=[('active', 1), ('broken', 2)])
        executor.clear = Mock(side_effect=lambda *_args: self.trace.append('clear'))
        with self.controls() as aim, self.assertRaisesRegex(TimeoutError, '结算超时'):
            executor.run([{'number': 7, 'position': [100, 0, 10], 'tasks': [
                {'type': 'clear'}, {'type': 'red_door', 'target': [120, 0, 20], 'timeout_seconds': 1}]}],
                         settlement_timeout_seconds=.05)
        self.progress.begin_door.assert_called_once()
        self.assertEqual(self.trace, ['clear', 'fire'])
        aim.tick.assert_called_once()

    def test_pause_during_poll_does_not_count_towards_continuous_empty_time(self):
        executor = self.executor([self.frame(i) for i in range(1, 8)],
                                 door_states=[('unknown', 0), ('unknown', 1, 1)] * 4)
        self.runner.pause_seconds = 0
        calls = []
        def wait(ms):
            calls.append(ms)
            self.now += ms / 1000
            if len(calls) == 1:
                self.now += 10
                self.runner.pause_seconds += 10
                self.session.deadline += 10
        self.runner._wait.side_effect = wait
        with self.controls():
            executor.clear({'wave': 3, 'no_mobs_seconds': .04, 'timeout_seconds': 1}, self.actor.position)
        self.assertGreaterEqual(self.session.aim_frame.call_count, 4)

    def test_last_station_waits_for_real_settlement_without_starting_extra_attack(self):
        executor = self.executor([])
        self.runner._check.side_effect = lambda: (_ for _ in ()).throw(
            course.ChallengeBattleSettled('confirmed')) if self.now >= .05 else 0
        with self.controls() as aim, self.assertRaises(course.ChallengeBattleSettled):
            executor.run([{'number': 7, 'position': [100, 0, 10], 'tasks': []}],
                         settlement_timeout_seconds=1)
        aim.tick.assert_not_called()
        self.assertIsNone(self.runner.progress_observer)

    def test_private_boost_reuses_bound_channel_before_first_boss_shot(self):
        from macroflow.execution import ssjj_background_replay as replay
        from tests.test_ssjj_background_replay import ReplayChannel
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1, [boss]), self.frame(2, [boss])])
        channel = ReplayChannel()
        self.session.process_input = channel
        executor.run_script = Mock()
        self.runner._check.side_effect = lambda: (_ for _ in ()).throw(
            course.ChallengeBattleSettled('confirmed')) if self.trace == ['fire'] else 0
        with TemporaryDirectory() as folder:
            script = Path(folder, 'boost.py')
            script.write_text('from macroflow.script_code import press, sequence\n'
                              'def build_script():\n    return sequence(press("2", hold_ms=50))\n', encoding='utf-8')
            with (self.controls() as aim, patch.object(replay, 'monotonic', side_effect=lambda: channel.now),
                  self.assertRaises(course.ChallengeBattleSettled)):
                executor.boss({'before_script': str(script), 'timeout_seconds': 1}, self.actor.position)
            aim.tick.assert_called_once()
        executor.run_script.assert_not_called()
        self.assertTrue(any(event[1:] == ('key', 50, True) for event in channel.events), channel.events)
        self.assertTrue(executor.boosted)

    def test_private_boost_preflights_all_actions_before_partial_input(self):
        from macroflow.execution.ssjj_background_replay import BattleReplayUnsupported
        from tests.test_ssjj_background_replay import ReplayChannel
        boss = SimpleNamespace(identity=8, boss=True, feet=(120, 0, 10), center=(120, 0, 30))
        executor = self.executor([self.frame(1, [boss])])
        channel = ReplayChannel()
        self.session.process_input = channel
        executor.run_script = Mock()
        with TemporaryDirectory() as folder:
            script = Path(folder, 'boost.py')
            script.write_text('from macroflow.script_code import action, sequence\n'
                              'def build_script():\n    return sequence(\n'
                              '        action("turn", dx=0, dy=1000, steps=1, duration_ms=0),\n'
                              '        action("mouse_button", button="right", mode="relative", down=True))\n',
                              encoding='utf-8')
            with self.controls() as aim, self.assertRaisesRegex(BattleReplayUnsupported, '动作 2.*左键'):
                executor.boss({'before_script': str(script), 'timeout_seconds': 1}, self.actor.position)
            aim.tick.assert_not_called()
        executor.run_script.assert_not_called()
        self.assertFalse(any(event[1] in ('key', 'turn', 'combat') for event in channel.events), channel.events)
        self.assertFalse(executor.boosted)

    def test_displaced_station_prevents_door_attack(self):
        executor = self.executor([self.frame(1)], door_states=[('active', 1)])
        self.session.aim_frame.return_value = self.frame(1)
        self.session.aim_frame.side_effect = None
        self.actor.position = (400, 0, 10)
        with self.controls() as aim, self.assertRaisesRegex(RuntimeError, '站位'):
            executor.red_door({'target': [120, 0, 20], 'timeout_seconds': 1}, (100, 0, 10))
        aim.tick.assert_not_called()

    def test_stations_keep_visit_and_task_order(self):
        executor = self.executor([])
        executor.red_door = Mock()
        executor.clear = Mock()
        executor.boss = Mock(side_effect=course.ChallengeBattleSettled('confirmed'))
        parent = Mock()
        parent.attach_mock(self.runner.run_phase, 'navigate')
        parent.attach_mock(executor.red_door, 'door')
        parent.attach_mock(executor.clear, 'clear')
        parent.attach_mock(executor.boss, 'boss')
        with self.controls(), self.assertRaises(course.ChallengeBattleSettled):
            executor.run([
                {'number': 7, 'position': [100, 0, 10], 'tasks': [{'type': 'red_door', 'target': [120, 0, 20]}, {'type': 'clear', 'wave': 3}]},
                {'number': 12, 'position': [100, 0, 10], 'tasks': [{'type': 'boss', 'before_script': 'boost.py'}]},
            ])
        self.assertEqual([c[0] for c in parent.mock_calls], ['navigate', 'door', 'clear', 'navigate', 'boss'])
