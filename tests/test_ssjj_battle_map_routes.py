from contextlib import contextmanager, nullcontext
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from macroflow.execution import ssjj_navigation
from tools import ssjj_challenge_battle as challenge
from tools import ssjj_mojin_actions as actions
from tools import ssjj_mojin_attack as attack


def pose(position, tick, *, map_id=47):
    return SimpleNamespace(map_id=map_id, position=position, client_time=tick, yaw=0, pitch=0,
                           on_ground=True, dead=False)


def map_request():
    mailbox = []
    route = Mock()
    route.pending.side_effect = lambda: bool(mailbox)
    route.take_target.side_effect = lambda: mailbox.pop() if mailbox else None
    return route, mailbox


class BattleMapRoutesTests(TestCase):
    def test_challenge_reroutes_after_releasing_movement_and_clearing_nearby_monster(self):
        self._run_challenge_click(unreachable=False)

    def test_unreachable_challenge_click_keeps_only_unfinished_original_waypoints(self):
        self._run_challenge_click(unreachable=True)

    def test_generic_map_retarget_keeps_map_and_algorithm_through_the_shared_lifecycle(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                self._run_challenge_click(unreachable=False, map_id=100001, selected_algorithm=algorithm)

    def _run_challenge_click(self, *, unreachable, map_id=47, selected_algorithm='astar'):
        start, passed, remaining, old_goal = (0, 0, 16), (200, 0, 16), (400, 0, 16), (600, 0, 16)
        moved, new_goal = (215, 10, 16), (400, 300, 16)
        goal = old_goal if unreachable else new_goal
        battle = challenge.ChallengeBattle(map_id=map_id)
        session = battle._session = Mock(map_room=(map_id, 10, 11, 12, 13), reader=Mock(pid=99))
        session.player.side_effect = [pose(start, 1, map_id=map_id), pose(start, 2, map_id=map_id),
                                      pose(moved, 5, map_id=map_id), pose(goal, 7, map_id=map_id)]
        detected = challenge.CombatObservation((3, passed, (0, 0), (-.1, -.1), [], passed), 0.)
        session.nearby_frame.side_effect = [None, detected, None, None]
        route, mailbox = map_request()
        movement = [Mock(), Mock()]
        scope_finished = []

        @contextmanager
        def scope(bound_map, initial, *, identity):
            self.assertEqual((bound_map, initial.position, identity), (map_id, start, ('bound',)))
            self.assertEqual(session.map_route_room, session.map_room)
            try:
                yield route
            finally:
                scope_finished.append(True)

        def plan(origin, endpoint, _checkpoint, *, algorithm, **binding):
            self.assertEqual(algorithm, selected_algorithm)
            if 'query' in binding:
                self.assertTrue(callable(binding.pop('query')))
            self.assertEqual(binding, {} if map_id == 47 else {'map_id': map_id})
            if endpoint == new_goal:
                movement[0].close.assert_called_once_with()
                aim.assert_called_once_with(session, target_point='feet', engage_distance=300,
                                            aim_distance=8000, initial_frame=detected.frame, initial_sampled_at=0.)
                self.assertEqual(origin, moved)
                if unreachable:
                    raise challenge.NoCompleteRoute('不可达')
            return [origin, endpoint]

        def follow(context, path, **options):
            self.assertEqual(path.map_id, map_id)
            if context is movement[0]:
                self.assertEqual(path.points, [start, passed, remaining, old_goal])
                mailbox.append(new_goal)
                options['on_progress'](pose(passed, 3, map_id=map_id), 2)
                self.fail('the original route kept walking past a pending click')
            else:
                self.assertEqual(path.points, [moved, remaining, old_goal] if unreachable else [moved, new_goal])
                if unreachable:
                    options['on_progress'](pose(remaining, 6, map_id=map_id), 2)
                return pose(goal, 7, map_id=map_id)

        with (patch.object(challenge, 'battle_route_identity', return_value=('bound',)),
              patch.object(challenge.battle_map, 'route', scope),
              patch.object(challenge, '_plan_leg', side_effect=plan),
              patch.object(challenge, '_ChallengeRouteContext', side_effect=movement),
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow),
              patch.object(challenge, '_aim') as aim,
              patch.object(battle, '_wait_for_stable_pose', return_value=pose(moved, 4, map_id=map_id))):
            results = battle.navigate_route([passed, remaining, old_goal], allow_map_target=True,
                                            algorithm=selected_algorithm)

        self.assertEqual([result['target'] for result in results],
                         [passed, remaining, old_goal] if unreachable else [passed, new_goal])
        route.report.assert_called_once_with('选定落点无法到达，继续原路线' if unreachable else '终点已更新')
        movement[1].close.assert_called_once_with()
        self.assertEqual(scope_finished, [True])
        self.assertIsNone(session.map_route_room)

    def test_challenge_arrival_tolerance_still_avoids_starting_a_route(self):
        initial = pose((100, 100, 20), 10)
        target = (110, 100, 20)
        battle = challenge.ChallengeBattle()
        battle._session = Mock(map_room=(47, 10, 11, 12, 13), reader=Mock(pid=99))
        battle._session.player.return_value = initial
        with (patch.object(challenge, 'battle_route_identity', return_value=('bound',)),
              patch.object(challenge.battle_map, 'route') as bind,
              patch.object(challenge, '_plan_leg') as plan):
            route, = battle.navigate_route([target], allow_map_target=True, algorithm='astar')
        bind.assert_not_called()
        plan.assert_not_called()
        self.assertEqual((route['position'], route['arrived']), (initial.position, True))

    def test_challenge_can_retarget_during_aim_when_starting_at_goal(self):
        old_goal, start, new_goal = (200, 0, 20), (210, 0, 20), (600, 0, 20)
        battle = challenge.ChallengeBattle()
        session = battle._session = Mock(map_room=(47, 10, 11, 12, 13), reader=Mock(pid=99),
                                         playback_player=None, pve=SimpleNamespace(SnapshotChanged=OSError))
        session.player.side_effect = lambda: pose(start, session.player.call_count)
        session.nearby_frame.return_value = None
        route, mailbox = map_request()
        ownership = []

        @contextmanager
        def owned_route(map_id, initial, *, identity):
            self.assertEqual((map_id, initial.position, identity), (47, start, ('bound',)))
            ownership.append('open')
            try:
                yield route
            finally:
                ownership.append('closed')

        def read(target_point, *, include_actor_state):
            self.assertEqual((target_point, include_actor_state), ('head', True))
            self.assertEqual(ownership, ['open'])
            self.assertEqual(session.map_route_room, session.map_room)
            if session.aim_frame.call_count == 1:
                mailbox.append(new_goal)
                return 10, start, (0, 0), (-.1, -.1), [], pose(start, 10)
            raise challenge.ChallengeBattleSettled()

        def walk(_context, path, *, on_progress, **_):
            self.assertEqual(ownership, ['open'])
            self.assertEqual(path.points, [start, new_goal])
            on_progress(pose(new_goal, 20), 1)

        session.aim_frame.side_effect = read
        with (patch.object(challenge, 'battle_route_identity', return_value=('bound',)),
              patch.object(challenge.battle_map, 'route', owned_route),
              patch.object(challenge, '_plan_leg', return_value=[start, new_goal]) as plan,
              patch.object(challenge, '_ChallengeRouteContext', return_value=Mock()) as movement,
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(battle, '_wait_for_stable_pose', return_value=pose(start, 4)),
              self.assertRaises(challenge.ChallengeBattleSettled)):
            battle.navigate_and_fight([old_goal], target_point='head', algorithm='astar')

        self.assertEqual(ownership, ['open', 'closed'])
        self.assertEqual(session.aim_frame.call_count, 2)
        self.assertIsNone(session.map_route_room)
        self.assertFalse(mailbox)
        plan.assert_called_once_with(start, new_goal, session.input_guard, algorithm='astar')
        route.report.assert_called_once_with('终点已更新')
        movement.return_value.close.assert_called_once_with()

    def test_mojin_click_replans_from_a_fresh_pose_without_replacing_context(self):
        self._run_mojin_click()

    def test_mojin_discards_superseded_target_after_success_or_rejection(self):
        for superseded in ('planned', 'rejected'):
            with self.subTest(superseded=superseded):
                self._run_mojin_click(superseded=superseded)

    def _run_mojin_click(self, *, superseded=None):
        start, waypoint, old_goal = (5000, 6500, 750), (5200, 6500, 750), (5400, 6500, 750)
        moved, new_goal = (5080, 6510, 750), (5200, 6700, 750)
        moved_again, latest_goal = (5090, 6513, 750), (5300, 6800, 750)
        origin, goal = (moved_again, latest_goal) if superseded else (moved, new_goal)
        room = (109000, 10, 11, 12, 13)
        route, mailbox = map_request()
        dodge, reader, pve = Mock(geometry='geometry'), Mock(pid=99), Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(map_id=109000, position=start,
                                                             yaw=0, pitch=0, dead=False)
        plugin = SimpleNamespace(SnapshotChanged=RuntimeError)
        player = SimpleNamespace(paused=False, stop_event=Event(), _held_keys=set(), _trace=Mock(), _log_event=Mock())
        walks = []

        def frame(position, tick):
            return attack.BattleFrame(room, True, True, tick, True, (0, 0, 0), (0, 0), (-.12, -.12),
                                      (), position, True)

        def nav(request, _checkpoint):
            plan_origin, (endpoint,) = request['start'], request['exits']
            if endpoint in (new_goal, latest_goal):
                self.assertFalse(walks[0]._closed.is_set())
                self.assertFalse(walks[0].forward)
                self.assertEqual(player._held_keys, set())
            if endpoint == new_goal and superseded:
                mailbox.append(latest_goal)
                if superseded == 'rejected':
                    raise attack.NoCompleteRoute('不可达')
            return {'target': list(endpoint), 'points': [plan_origin, endpoint]}

        def follow(context, path, **options):
            for option in ('continuous_walk', 'follow_corners_in_motion', 'advance_past_corners'):
                self.assertTrue(options[option])
            self.assertEqual(options['stop_indices'], ())
            self.assertEqual(options['required_indices'], {1} if not walks else set())
            self.assertTrue(callable(options['check_rejoin']))
            self.assertTrue(options['slow_walk_at_goal'])
            self.assertNotIn('slow_walk_indices', options)
            walks.append(context)
            if len(walks) == 1:
                self.assertEqual(path.points, [start, waypoint, old_goal])
                context._route_sensitivity = -.12
                context.move(forward=True, lease_seconds=.2)
                self.assertTrue(context.forward)
                mailbox.append(new_goal)
                context.move(forward=True)
                self.fail('the original route kept walking after a target change')
            self.assertIs(context, walks[0])
            self.assertEqual(context._route_sensitivity, -.12)
            self.assertEqual(path.points, [origin, goal])
            context.move(forward=True, lease_seconds=.2)
            self.assertTrue(context.forward)
            return SimpleNamespace(client_time=70)

        frames = [frame(start, 20), frame(start, 30), frame(start, 35), frame(moved, 40), frame(moved, 50)]
        if superseded:
            frames.append(frame(moved_again, 55))
        frames.extend([frame(origin, 60), frame(origin, 65), frame(goal, 80)])
        dodge.worker.request.side_effect = nav
        with (patch.object(actions, 'stop_mojin_aim'),
              patch.object(actions, '_open_battle', return_value=(reader, pve, frame(start, 10), plugin)),
              patch.object(actions, 'battle_route_identity', return_value=('bound',)) as identify,
              patch.object(actions.battle_map, 'route', return_value=nullcontext(route)) as bind,
              patch.object(attack.DodgePlanner, 'open', return_value=dodge),
              patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow),
              patch('macroflow.input.wininput.send_key') as send_key):
            actions.execute_mojin_action(player, {'type': 'ssjj_mojin_navigate', 'map_id': 109000,
                                                  'target': list(old_goal), 'waypoints': [list(waypoint)],
                                                  'attack_at_goal': False, 'algorithm': 'astar'})

        identify.assert_called_once_with(99, room)
        self.assertEqual(bind.call_args.args[0], 109000)
        self.assertEqual(bind.call_args.kwargs['identity'], ('bound',))
        self.assertEqual(len(walks), 2)
        self.assertTrue(walks[0]._closed.is_set())
        self.assertEqual(player._held_keys, set())
        self.assertEqual(send_key.call_args_list, [call(87, True), call(87, False), call(87, True), call(87, False)])
        plans = [(start, waypoint), (start, waypoint), (waypoint, old_goal), (moved, new_goal)]
        if superseded:
            plans.append((moved_again, latest_goal))
        requests = [entry.args[0] for entry in dodge.worker.request.call_args_list]
        self.assertEqual([(request['start'], request['exits'][0]) for request in requests], plans)
        published_targets = [entry.kwargs['target'] for entry in route.observe.call_args_list if 'plan' in entry.kwargs]
        self.assertEqual(published_targets, [old_goal, goal, goal])
        route.report.assert_called_once_with('终点已更新')
