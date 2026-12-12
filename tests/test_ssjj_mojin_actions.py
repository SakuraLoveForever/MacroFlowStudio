from contextlib import ExitStack, nullcontext
from dataclasses import replace
import math
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch

from macroflow.execution import ssjj_navigation
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.ssjj_navigation_planner import compact_walk_leg
from tools import ssjj_mojin_actions as actions
from tools import ssjj_challenge_battle as challenge
from tools import ssjj_mojin_attack as attack
from tools import ssjj_mojin_growth as growth


SESSION = (109000, 7)
ORIGIN = (5000, 6500, 746.85)
EDGE = (6126.91, 5549.29, 1325.97)


class SnapshotChanged(RuntimeError):
    pass


def frame(tick, **changes):
    base = attack.BattleFrame(SESSION, True, True, tick, True, (0, 0, 0), (0, 0),
                              (-.12, -.12), (), ORIGIN, True)
    return replace(base, **changes)


def actor():
    return SimpleNamespace(stop_event=Event(), running=True, paused=False, _held_keys=set(),
                           _held_buttons=set(), _log_event=Mock(), _created_challenge_battle=None)


class MojinActionsTests(TestCase):
    def test_activity_script_runs_the_current_battle(self):
        from scripts.活动 import ssjj_mojin_navigation

        context = Mock()
        ssjj_mojin_navigation.main(context)
        context.run_mojin_battle.assert_called_once_with(
            travel_distance=100, station_distance=8000, clear_wait=.5,
            auto_attack=True, auto_fire=True, show_aim=True,
            normal_actions=(('1', 100),), normal_cooldown=10,
            boss_actions=(), boss_cooldown=10,
        )

    def setUp(self):
        self.enterContext(patch("macroflow.execution.ssjj_workspace_input.workspace_battle", return_value=None))
        self.player = actor()
        self.reader = MagicMock(pid=123)
        self.reader.__enter__.return_value = self.reader
        self.reader.is_foreground.return_value = True
        self.plugin = SimpleNamespace(SSJJReader=Mock(return_value=self.reader),
                                      SnapshotChanged=SnapshotChanged, __name__='memory')

    def test_coordinate_action_checks_map_and_xyz_before_input(self):
        with patch.object(actions, 'import_plugin') as load:
            for changes in ({'map_id': 99999999}, {'map_id': True}, {'target': ['x', 2, 3]},
                            {'target': [1, 2, float('nan')]}, {'target': [1, 2]},
                            {'waypoints': None}, {'waypoints': [[1, 2, float('inf')]]},
                            {'route_slot': True}, {'route_slot': '2'}, {'route_slot': 4}, {'custom_route': 1},
                            {'attack_at_goal': 0}, {'attack_on_route': 0}, {'use_weapon_skill': 'true'}):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    actions.execute_mojin_action(self.player, {
                        'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(EDGE), **changes,
                    })
        load.assert_not_called()

    def test_coordinate_action_releases_aim_and_uses_exact_recorded_point(self):
        trace = Mock()
        initial = frame(10)
        dodge = Mock()
        with (patch.object(actions, 'stop_mojin_aim', trace.stop),
              patch.object(actions, '_open_battle', return_value=(self.reader, Mock(), initial, self.plugin)),
              patch.object(attack.DodgePlanner, 'open', return_value=dodge),
              patch.object(attack, '_reach_platform', trace.reach)):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(EDGE),
                'attack_at_goal': False,
            })
        self.assertEqual([item[0] for item in trace.mock_calls], ['stop', 'reach'])
        self.assertEqual(trace.reach.call_args.args[3], EDGE)
        self.assertEqual(trace.reach.call_args.args[7], float('inf'))
        self.assertEqual(trace.reach.call_args.kwargs['destination'], '指定坐标')
        self.assertTrue(trace.reach.call_args.kwargs['resume_after_death'])
        self.assertTrue(trace.reach.call_args.kwargs['start_from_nearest'])
        self.assertTrue(trace.reach.call_args.kwargs['replan_on_displacement'])
        self.assertTrue(trace.reach.call_args.kwargs['planar_arrival'])
        self.assertEqual(trace.reach.call_args.kwargs['engage_distance'], 300)
        self.assertEqual(trace.reach.call_args.kwargs['corridor_tolerance'], 65)
        self.assertEqual(trace.reach.call_args.kwargs['target_point'], 'feet')
        dodge.close.assert_called_once_with()

    def test_custom_slot_runs_saved_points_in_order_without_zeustool_snapping(self):
        from macroflow.execution import ssjj_challenge_actions, ssjj_navigation_planner as planner

        start, first, terminal = (0, 0, 20), (10, 0, 20), (20, 0, 20)
        query = Mock(return_value={'target': list(first), 'points': [start, first]})
        nodes = {1: start, 2: first}
        graph = (nodes, [{'a': 1, 'b': 2, 'dir': 1, 'act': 0, 'cost': 1}])
        navigation = {'type': 'ssjj_mojin_navigate', 'target': list(terminal), 'waypoints': [list(first)],
                      'route_slot': 2, 'custom_route': True, 'attack_at_goal': False}

        def check_leg():
            planned = planner.plan_graph_path(62, start, first, query)
            self.assertNotIsInstance(planned, planner.GraphPath)
            self.assertEqual(planned, [start, first])

        def navigate_route(points, **options):
            self.assertEqual(points, (first, terminal))
            self.assertFalse(options['start_from_nearest'])
            check_leg()

        def reach(*args, **options):
            self.assertEqual(args[3], terminal)
            self.assertEqual(options['waypoints'], (first,))
            self.assertFalse(options['start_from_nearest'])
            check_leg()
            raise RuntimeError('navigation interrupted')

        battle = SimpleNamespace(navigate_route=navigate_route)
        with (patch.object(actions, 'stop_mojin_aim'),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(ssjj_challenge_actions, 'challenge_battle_scope', return_value=nullcontext(battle)),
              patch.object(actions, '_open_battle', return_value=(self.reader, Mock(), frame(10), self.plugin)),
              patch.object(attack.DodgePlanner, 'open', return_value=Mock()),
              patch.object(attack, '_reach_platform', side_effect=reach),
              patch.object(planner, 'load_navigation_graph', return_value=graph) as source):
            for slot in (1, 2):
                actions.execute_mojin_action(self.player, {**navigation, 'map_id': 62, 'route_slot': slot,
                                                          'custom_route': False})
            with self.assertRaisesRegex(RuntimeError, 'navigation interrupted'):
                actions.execute_mojin_action(self.player, {**navigation, 'map_id': 109000})
            source.assert_not_called()
            self.assertEqual(query.call_count, 3)
            query.reset_mock()
            self.assertIsInstance(planner.plan_graph_path(62, start, first, query), planner.GraphPath)
            query.assert_not_called()

    def test_both_network_slots_route_through_the_selected_graph(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution.ssjj_handpicked_network import WalkingLink

        start, sample, end = (0, 0, 10), (50, 0, 18), (100, 0, 10)
        network = (start, end), (WalkingLink(0, 1, (start, sample, end), 101.27),)
        query = Mock()

        def navigate(*_args, **_kwargs):
            self.assertEqual(planner.plan_graph_path(47, start, end, query), [start, sample, end])

        with (patch.object(actions, 'build_handpicked_network', return_value=network) as build,
              patch.object(attack, '_check_player_stop'),
              patch.object(actions, '_execute_mojin_action', side_effect=navigate),
              patch.object(planner, 'load_navigation_graph') as source):
            for slot in (1, 2):
                actions.execute_mojin_action(self.player, {
                    'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': slot,
                    'target': end, 'network_nodes': [end, start],
                })
            self.assertEqual(build.call_count, 2)
            self.assertEqual(build.call_args.args[:2], (47, [end, start]))
            source.assert_not_called()
            query.assert_not_called()

    def test_node_action_uses_the_saved_edge_snapshot_in_playback(self):
        from macroflow.execution import ssjj_navigation_planner as planner
        from macroflow.execution import ssjj_node_route as routes

        start, waypoint, goal = (0, 0, 10), (100, 0, 10), (100, 100, 10)
        query = Mock()

        def navigate(*_args, **_kwargs):
            self.assertEqual(planner.plan_graph_path(47, start, goal, query), [start, waypoint, goal])

        with (patch.object(actions, 'build_handpicked_network') as build,
              patch.object(routes, 'checked_walking_link', side_effect=lambda q, m, a, b: (a, b)) as link,
              patch.object(actions, '_execute_mojin_action', side_effect=navigate),
              patch.object(planner, 'load_navigation_graph') as source):
            for slot in (1, 2):
                actions.execute_mojin_action(self.player, {
                    'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': slot,
                    'target': goal, 'node_target': 2, 'network_nodes': [start, waypoint, goal],
                    'network_edges': [[0, 1], [1, 2]],
                })
            build.assert_not_called()
            source.assert_not_called()
            self.assertEqual([call.args[2:] for call in link.call_args_list], [(start, waypoint), (waypoint, goal)] * 2)

    def test_mojin_coordinate_route_resolves_graph_goal_before_checking_arrival(self):
        from macroflow.execution.ssjj_navigation_planner import GraphPath

        requested = (ORIGIN[0] + 10, *ORIGIN[1:])
        station = (ORIGIN[0] + 160, ORIGIN[1], ORIGIN[2] + 100)
        dodge = Mock(geometry='geometry')
        result = SimpleNamespace(client_time=40)

        def follow_route(context, route, **options):
            try:
                context._check_battle()
            except attack._RouteResample:
                self.fail('Walking replanned at the raw target before reaching the graph station')
            return result

        with (patch.object(attack, 'plan_graph_path', side_effect=[
                  GraphPath([ORIGIN, station]), GraphPath([station]),
              ]) as plan,
              patch.object(attack, 'read_frame', side_effect=[frame(20), frame(30), frame(35)]),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=follow_route) as follow):
            reached = attack._reach_platform(
                self.reader, Mock(), frame(10), requested, dodge, SnapshotChanged, self.player,
                float('inf'), planar_arrival=True, battle_route=True, waypoints=(ORIGIN,),
            )

        self.assertEqual(reached, (requested, station))
        self.assertEqual([item.args[1:3] for item in plan.call_args_list], [(ORIGIN, ORIGIN), (station, requested)])
        self.assertEqual(follow.call_args.args[1].points, [ORIGIN, station])
        self.assertTrue(follow.call_args.kwargs['planar_arrival'])
        dodge.worker.request.assert_not_called()

    def test_coordinate_action_handles_respawn_without_restarting_the_script(self):
        monitor = self.player._mojin_respawn_monitor = Mock()
        dead = frame(10, alive=False, cursor_locked=False)

        def fight_own_route(*_args, **_kwargs):
            self.assertIsNone(self.player._mojin_respawn_monitor)

        with (patch.object(actions, '_open_battle', return_value=(self.reader, Mock(), dead, self.plugin)) as opened,
              patch.object(attack.DodgePlanner, 'open', return_value=Mock()),
              patch.object(attack, 'run_attack', side_effect=fight_own_route) as fight):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(EDGE),
                'waypoints': [list(ORIGIN)],
            })
        self.assertTrue(opened.call_args.kwargs['allow_dead'])
        self.assertTrue(fight.call_args.kwargs['resume_after_death'])
        self.assertEqual(fight.call_args.kwargs['respawn_waypoints'], (ORIGIN,))
        self.assertIs(self.player._mojin_respawn_monitor, monitor)

    def test_coordinate_action_holds_goal_and_passes_live_map_route(self):
        initial = frame(10, cursor_locked=False)
        dodge = Mock()
        route = object()
        pve = Mock()
        with (patch.object(actions, '_open_battle', return_value=(self.reader, pve, initial, self.plugin)) as opened,
              patch.object(attack.DodgePlanner, 'open', return_value=dodge),
              patch.object(actions, 'battle_route_identity', return_value=('bound',)),
              patch.object(actions.battle_map, 'route') as open_route,
              patch.object(attack, 'run_attack') as fight):
            open_route.return_value.__enter__.return_value = route
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(EDGE),
                'waypoints': [list(ORIGIN)], 'engage_distance': 180, 'aim_distance': 800,
                'target_point': 'head', 'corridor_tolerance': 85,
            })
        opened.assert_called_once()
        self.assertTrue(opened.call_args.kwargs['aim'])
        self.assertTrue(opened.call_args.kwargs['allow_unlocked'])
        fight.assert_called_once_with(self.reader, pve, SESSION, float('inf'),
                                      SnapshotChanged, dodge, player=self.player, platform=EDGE,
                                      waypoints=(ORIGIN,), panel_upgrades=False, destination='指定坐标',
                                      arrival_radius=actions.ACTION_ARRIVAL_RADIUS, map_route=route,
                                      resume_after_death=True, respawn_waypoints=(ORIGIN,),
                                      start_from_nearest=True, replan_on_displacement=True,
                                      planar_arrival=True, engage_distance=180, aim_distance=180,
                                      target_point='head', algorithm='dijkstra', corridor_tolerance=85)
        dodge.close.assert_called_once_with()

    def test_coordinate_combat_reports_expired_unconfirmed_mouse_turn(self):
        aligned = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        moved = SimpleNamespace(identity=1, boss=False, feet=(0, 100, 0))
        frames = [
            frame(10), frame(20, enemies=(aligned,)), frame(30, enemies=(moved,)),
            frame(40, enemies=(moved,)), frame(50, enemies=(moved,)),
            frame(60, enemies=(moved,), angles=(90, 0)), frame(70, playing=False, settled=True),
        ]
        clock = [0.0]
        events = Mock()

        def advance(_seconds):
            clock[0] += 0.55

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'send_move_relative', events.turn),
              patch.object(attack, 'send_button', events.button),
              self.assertRaisesRegex(RuntimeError, '未确认.*转向')):
            attack.run_attack(self.reader, Mock(), SESSION, float('inf'), SnapshotChanged,
                                              player=self.player, platform=ORIGIN, panel_upgrades=False, algorithm='astar', aim_distance=20000)

        self.assertEqual(events.mock_calls, [call.button('left', True), call.button('left', False),
                                            call.turn(-750, 0)])

    def test_combat_resumes_toward_live_retarget_after_displacement(self):
        new_target = EDGE
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        route = Mock()
        route.pending.side_effect = [True, False, False, False]
        events = Mock()
        events.reach.return_value = new_target
        frames = [
            frame(10),
            frame(30, position=new_target), frame(40, position=new_target, enemies=(enemy,)),
            frame(50), frame(60, playing=False, settled=True),
        ]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform', events.reach),
              patch.object(attack, 'send_button', events.button)):
            self.assertTrue(attack.run_attack(self.reader, Mock(), SESSION, 1, SnapshotChanged, Mock(),
                                              player=self.player, platform=ORIGIN, map_route=route,
                                              panel_upgrades=False, algorithm='astar', aim_distance=20000))
        self.assertEqual([item.args[3] for item in events.reach.call_args_list], [ORIGIN, new_target])
        self.assertEqual([item[0] for item in events.mock_calls], ['reach', 'button', 'button', 'reach'])
        self.assertEqual(events.button.call_args_list, [call('left', True), call('left', False)])
        self.assertEqual(route.observe.call_count, 5)
        self.assertEqual(route.observe.call_args_list[2].kwargs, {'plan': (new_target,), 'target': new_target})

    def test_arrived_action_keeps_the_authored_waypoints_for_later_respawns(self):
        spawn = (ORIGIN[0] + 100, ORIGIN[1], ORIGIN[2])
        frames = [frame(10), frame(30, position=EDGE), frame(40, position=EDGE),
                  frame(50), frame(60, alive=False, cursor_locked=False),
                  frame(70, position=spawn),
                  frame(90, playing=False, settled=True)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform', return_value=(EDGE, EDGE)) as walk):
            self.assertTrue(attack.run_attack(self.reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                              player=self.player, platform=EDGE, waypoints=(ORIGIN,),
                                              respawn_waypoints=(ORIGIN,), panel_upgrades=False,
                                              start_from_nearest=True, replan_on_displacement=True,
                                              planar_arrival=True, algorithm='astar'))

        self.assertEqual([item.kwargs['waypoints'] for item in walk.call_args_list],
                         [(ORIGIN,), (), (ORIGIN,)])
        self.assertEqual([item.kwargs['start_from_nearest'] for item in walk.call_args_list],
                         [True, False, True])
        self.assertTrue(all(item.kwargs['replan_on_displacement'] for item in walk.call_args_list))

    def test_mojin_coordinate_action_starts_nearby_and_rejoins_after_each_respawn(self):
        y, z = ORIGIN[1:]
        first, high, second, third, goal = [(x, y, z) for x in (5100, 5275, 5200, 5300, 5500)]
        high = (high[0], y, z + 300)
        start, spawn_one, spawn_two = (5275, y, z), (5202, y, z), (5495, y, z)
        waypoints = (first, high, second, third)
        self.player.wait_while_paused = Mock()
        dodge = Mock(geometry='geometry')
        frames = [frame(20, position=start), frame(30, position=start),
                  frame(40, alive=False, cursor_locked=False), frame(50, position=spawn_one),
                  frame(60, position=spawn_one), frame(70, position=spawn_one),
                  frame(80, alive=False, cursor_locked=False), frame(90, position=spawn_two),
                  frame(100, position=spawn_two), frame(110, position=spawn_two)]
        walked = []

        def plan(request, _checkpoint):
            origin, (target,) = request['start'], request['exits']
            if (origin, target) == (start, third):
                raise attack.NoCompleteRoute('该楼层接不到最近途经点')
            return {'target': list(target), 'points': [origin, target]}

        def drive(_context, route, **_options):
            walked.append(route.points)
            if len(walked) < 3:
                raise attack.RouteActorDead('死亡')
            return SimpleNamespace(client_time=110)

        dodge.worker.request.side_effect = plan
        with (patch.object(actions, '_open_battle', return_value=(self.reader, Mock(), frame(10, position=start), self.plugin)),
              patch.object(actions, 'battle_route_identity', return_value=None),
              patch.object(attack.DodgePlanner, 'open', return_value=dodge),
              patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, '_player_checkpoint', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'sleep'),
              patch.object(attack, 'follow_navigation_route', side_effect=drive)):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(goal),
                'waypoints': list(map(list, waypoints)), 'attack_at_goal': False, 'algorithm': 'astar',
            })

        self.assertEqual(walked, [[start, second, third, goal],
                                  [spawn_one, second, third, goal], [spawn_two, goal]])

    def test_challenge_coordinate_action_starts_at_nearest_reachable_waypoint(self):
        start = (300, 0, 10)
        first, high, unreachable, entry, later, goal = [
            (10, 0, 10), (300, 0, 600), (299, 0, 10), (380, 0, 10), (150, 0, 10), (500, 0, 10),
        ]
        pose = SimpleNamespace(position=start, on_ground=True, client_time=1)
        for options in ({}, {'attack_at_goal': False}):
            with self.subTest(options=options):
                battle = challenge.ChallengeBattle()
                session = battle._session = Mock(nearby_frame=Mock(return_value=None))
                session.player.return_value = pose

                def plan(origin, target, _checkpoint, *, algorithm, query=None):
                    if (origin, target) == (start, unreachable):
                        raise challenge.NoCompleteRoute('最近途经点不可达')
                    return [origin, target]

                def walk(_session, _origin, route, target, *, on_progress, **_options):
                    for index, point in enumerate(route.points[1:-1], 1):
                        on_progress(SimpleNamespace(position=point, client_time=1), index + 1)
                    return SimpleNamespace(position=target, on_ground=True, client_time=1)

                with (patch('macroflow.execution.ssjj_challenge_actions.challenge_battle_scope',
                            return_value=nullcontext(battle)),
                      patch.object(challenge, 'navigation_query', return_value=nullcontext(Mock())),
                      patch.object(battle, '_route_map_scope', return_value=nullcontext()),
                      patch.object(battle, '_plan_bound_leg', side_effect=plan) as plan_leg,
                      patch.object(battle, '_follow_segment', side_effect=walk) as follow,
                      patch.object(challenge, '_aim', side_effect=challenge.ChallengeBattleSettled) as aim):
                    action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': list(goal),
                              'waypoints': list(map(list, (first, high, unreachable, entry, later))), **options}
                    if options:
                        actions.execute_mojin_action(self.player, action)
                        aim.assert_not_called()
                    else:
                        with self.assertRaises(challenge.ChallengeBattleSettled):
                            actions.execute_mojin_action(self.player, action)
                        aim.assert_called_once()
                self.assertEqual([call.args[:2] for call in plan_leg.call_args_list],
                                 [(start, unreachable), (start, entry), (entry, later), (later, goal)])
                self.assertEqual(follow.call_args.args[2].points, [start, entry, later, goal])

    def test_mojin_coordinate_action_replans_directly_after_each_displacement(self):
        x, y, z = ORIGIN
        first, second, goal = [(x + offset, y, z) for offset in (50, 160, 300)]
        moved_before_walk, displaced = (x + 20, y + 80, z), (x + 120, y + 100, z)
        respawn = (x + 155, y, z)
        self.player.wait_while_paused = Mock()

        def plan(request, _checkpoint):
            if request.get('shortcut') is not None:
                self.assertEqual(request['shortcut'], (moved_before_walk, first))
                return {'clear': True}
            origin, (target,) = request['start'], request['exits']
            return {'target': list(target), 'points': [origin, target]}

        def graph(_map_id, start, target, query, *, blocked_walks=()):
            self.assertFalse(blocked_walks)
            return query({'start': start, 'exits': (target,)})['points']

        for algorithm in ('astar', 'dijkstra'):
            with self.subTest(algorithm=algorithm):
                dodge = Mock(geometry='geometry')
                dodge.worker.request.side_effect = plan
                frames = (
                    frame(20), frame(30, position=moved_before_walk),
                    frame(40, position=moved_before_walk), frame(50, position=moved_before_walk),
                    frame(55, position=moved_before_walk), frame(60, position=displaced),
                    frame(70, position=displaced), frame(80, alive=False, cursor_locked=False),
                    frame(90, position=respawn), frame(100, position=respawn), frame(110, position=respawn),
                )

                def drive(context, _route, *, check_rejoin, **_options):
                    if follow.call_count == 1:
                        self.assertTrue(check_rejoin(moved_before_walk, first))
                        context._route_sensitivity = -.06
                        raise ssjj_navigation.NavigationRouteDisplaced('偏离路线', client_time=55)
                    self.assertEqual(context._route_sensitivity, -.06)
                    if follow.call_count == 2:
                        raise attack.RouteActorDead('死亡')
                    return SimpleNamespace(client_time=110)

                with (patch.object(actions, '_open_battle',
                                   return_value=(self.reader, Mock(), frame(10), self.plugin)),
                      patch.object(actions, 'battle_route_identity', return_value=None),
                      patch.object(attack.DodgePlanner, 'open', return_value=dodge),
                      patch.object(attack, 'read_frame', side_effect=frames),
                      patch.object(attack, '_player_checkpoint', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'sleep'),
                      patch.object(attack, 'plan_graph_path', side_effect=graph) as graph_plan,
                      patch.object(attack, 'follow_navigation_route', side_effect=drive) as follow):
                    actions.execute_mojin_action(self.player, {
                        'type': 'ssjj_mojin_navigate', 'map_id': 109000, 'target': list(goal),
                        'waypoints': list(map(list, (first, second))), 'attack_at_goal': False,
                        'algorithm': algorithm,
                    })
                self.assertEqual([item.args[1].points for item in follow.call_args_list], [
                    [ORIGIN, first, second, goal], [displaced, goal], [respawn, second, goal],
                ])
                self.assertTrue(all(item.kwargs['replan_on_displacement'] for item in follow.call_args_list))
                self.assertTrue(all(item.kwargs['planar_arrival_algorithm'] == algorithm
                                    for item in follow.call_args_list))
                if algorithm == 'dijkstra':
                    graph_legs = [item.args[1:3] for item in graph_plan.call_args_list]
                    self.assertIn((displaced, goal), graph_legs)
                else:
                    graph_plan.assert_not_called()

    def test_mojin_stall_replans_to_the_goal_using_mesh_dijkstra(self):
        from macroflow.execution import ssjj_navigation_planner

        x, y, z = ORIGIN
        first, blocked, bend, goal = [(x + dx, y + dy, z) for dx, dy in (
            (150, 0), (100, 0), (170, 60), (300, 0),
        )]
        nodes = {1: ORIGIN, 2: first, 3: goal}
        edges = [{'a': a, 'b': b, 'dir': 1, 'act': 0, 'cost': -1} for a, b in ((1, 2), (2, 3))]
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(goal), 'points': [blocked, bend, goal]}
        frames = [frame(20), frame(30), frame(40, position=blocked), frame(50, position=blocked)]

        def walk(_context, route, **options):
            self.assertTrue(options['planar_arrival'])
            self.assertEqual(options['planar_arrival_algorithm'], 'dijkstra')
            self.assertEqual(options['corridor_tolerance'], 94.5)
            if route.points[0] == ORIGIN:
                self.assertEqual(route.points, [ORIGIN, first, goal])
                raise ssjj_navigation.WalkStalled('卡住', blocked, first, client_time=30)
            self.assertEqual(route.points, [blocked, bend, goal])
            return SimpleNamespace(client_time=60)

        with (patch.object(ssjj_navigation_planner, 'load_navigation_graph', return_value=(nodes, edges)),
              patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'follow_navigation_route', side_effect=walk) as follow):
            arrived = attack._reach_platform(
                self.reader, Mock(), frame(10), goal, dodge, SnapshotChanged, self.player,
                float('inf'), waypoints=(first,), planar_arrival=True, replan_on_displacement=True,
                corridor_tolerance=94.5,
            )

        self.assertEqual(arrived, (goal, goal))
        self.assertEqual(follow.call_count, 2)
        dodge.worker.request.assert_called_once()
        self.assertEqual(dodge.worker.request.call_args.args[0], {
            'start': blocked, 'exits': (goal,), 'groundedStart': True,
            'algorithm': 'dijkstra', 'blockedWalk': ((blocked, first),), 'geometryFolder': 'geometry',
        })

    def test_combat_route_releases_walk_and_replans_after_crosshair_recovers(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                def plan(map_id, start, target, query, *, blocked_walks=()):
                    self.assertFalse(blocked_walks)
                    return query({'start': start, 'exits': (target,)})['points']
                with patch.object(attack, 'plan_graph_path', side_effect=plan) as graph:
                    self._check_combat_route_releases_walk_and_replans_after_crosshair_recovers(algorithm)
                if algorithm == 'dijkstra':
                    self.assertTrue(graph.called)
                    self.assertTrue(all(call.args[0] == 109000 for call in graph.call_args_list))
                else:
                    graph.assert_not_called()

    def _check_combat_route_releases_walk_and_replans_after_crosshair_recovers(self, algorithm):
        restored = (ORIGIN[0] + 50, *ORIGIN[1:])
        middle = (5500, 5950, 1020)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.side_effect = [
            {'target': list(EDGE), 'points': [ORIGIN, middle, EDGE]},
            {'target': list(EDGE), 'points': [restored, middle, EDGE]},
        ]
        self.player.wait_while_paused = Mock()
        self.player._trace = Mock()
        self.reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=ORIGIN, yaw=0, pitch=0,
        )
        events = Mock()
        samples = iter([
            frame(20), frame(30), frame(35), frame(40, cursor_locked=False),
            frame(50, cursor_locked=False),
            frame(60, position=restored), frame(70, position=restored), frame(80, position=restored),
            frame(85, position=restored), frame(100, position=EDGE),
        ])

        def read(*args, **options):
            result = next(samples)
            events.read(result.tick)
            return result

        def drive(context, route, **options):
            self.assertTrue(options['slow_walk_at_goal'])
            events.walk(route.points[0])
            context.move(forward=True, lease_seconds=.24)
            if route.points[0] == ORIGIN:
                context._check_battle()
            return SimpleNamespace(client_time=90)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch('macroflow.input.wininput.send_key', side_effect=events.key)):
            self.assertEqual(attack._reach_platform(
                self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged, self.player,
                attack.monotonic() + 30, battle_route=True, planar_arrival=True, algorithm=algorithm,
            ), (EDGE, EDGE))

        self.assertEqual(events.walk.call_args_list, [call(ORIGIN), call(restored)])
        self.assertEqual(events.key.call_args_list, [call(87, True), call(87, False)] * 2)
        self.assertLess(events.mock_calls.index(call.key(87, False)), events.mock_calls.index(call.read(50)))

    def test_coordinate_route_renews_turn_retries_only_after_fresh_stable_frames(self):
        cases = [('recovers', True, None), ('recovers', False, None),
                 ('slew', True, None), ('slew', False, None),
                 ('frozen', True, attack.TurnFeedbackTimeout),
                 ('frozen_after_slew', True, attack.TurnFeedbackTimeout),
                 ('replaced', True, attack._BattleEnded),
                 ('settled', True, attack._BattleEnded), ('F12', True, PlaybackStopped)]
        for case, battle_route, error in cases:
            with self.subTest(case=case, battle_route=battle_route):
                player = actor()
                player._trace = Mock()
                self.reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=ORIGIN, yaw=0, pitch=0,
                )
                dodge = Mock(geometry='geometry')
                dodge.worker.request.return_value = {
                    'target': list(EDGE), 'points': [ORIGIN, (5500, 5950, 1020), EDGE],
                }
                failed_turns, tick, clock = 0, 10, 0.
                walking_finished = False

                def read(*_args, **_options):
                    nonlocal tick
                    slewing = failed_turns == 2 and case in ('slew', 'frozen_after_slew') and clock < 2.6
                    if failed_turns == 2 and case != 'recovers':
                        if case == 'frozen' or (case == 'frozen_after_slew' and not slewing):
                            return frame(tick)
                        if case == 'replaced':
                            return frame(tick + 10, session=(109000, 8))
                        if case == 'settled':
                            return frame(tick + 10, playing=False, settled=True)
                    tick += 10
                    return frame(tick, position=EDGE if walking_finished else ORIGIN,
                                 angles=(tick % 360, 0) if slewing else (0, 0))

                def drive(context, _route, **_options):
                    nonlocal failed_turns, walking_finished
                    self.assertFalse(player._held_keys)
                    self.assertIsNone(getattr(context, '_route_sensitivity', None))
                    context._route_sensitivity = -.12
                    context.move(forward=True)
                    if failed_turns < 2:
                        failed_turns += 1
                        raise attack.TurnFeedbackTimeout('fresh live turn not confirmed')
                    walking_finished = True
                    return SimpleNamespace(client_time=tick)

                def advance(seconds):
                    nonlocal clock
                    clock += seconds

                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, '_player_checkpoint'),
                      patch.object(attack, 'desktop_key_down',
                                   side_effect=lambda key: key == attack.VK_F12 and failed_turns == 2 and case == 'F12'),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'monotonic', side_effect=lambda: clock),
                      patch.object(attack, 'sleep', side_effect=advance),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as walk,
                      patch('macroflow.input.wininput.send_key') as key):
                    def approach():
                        return attack._reach_platform(
                            self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged, player,
                            float('inf'), battle_route=battle_route,
                         algorithm='astar')

                    if error is None:
                        self.assertEqual(approach(), EDGE)
                    else:
                        with self.assertRaises(error) as caught:
                            approach()
                        if error is attack._BattleEnded:
                            self.assertEqual(caught.exception.settled, case == 'settled')
                        if case in ('frozen', 'frozen_after_slew'):
                            self.assertIn('稳定超时', str(caught.exception))
                        if case == 'frozen_after_slew':
                            self.assertGreater(clock, 4.5)

                attempts = 3 if error is None else 2
                self.assertEqual(walk.call_count, attempts)
                self.assertEqual(key.call_args_list, [call(87, True), call(87, False)] * attempts)
                self.assertFalse(player._held_keys)

    def test_combat_route_resumes_with_mobs_in_aim_range_outside_engage_range(self):
        boss = SimpleNamespace(identity=1, boss=True, dead=True, feet=(ORIGIN[0] + 10, *ORIGIN[1:]))
        boundary = SimpleNamespace(identity=2, boss=False, feet=(ORIGIN[0] + 100, *ORIGIN[1:]))
        near = SimpleNamespace(identity=3, boss=False, feet=(ORIGIN[0] + 50, *ORIGIN[1:]),
                               center=(ORIGIN[0] + 50, ORIGIN[1], ORIGIN[2] + 50))
        moved = SimpleNamespace(identity=3, boss=False, feet=near.feet,
                                center=(ORIGIN[0] + 50, ORIGIN[1] + 50, ORIGIN[2] + 50))
        other = (boss, boundary)
        samples = iter([
            frame(20, enemies=other), frame(30, enemies=other), frame(40, enemies=(*other, near)),
            frame(50, camera=ORIGIN, angles=(0, 45), enemies=(*other, near)),
            frame(50, enemies=other),
            frame(60, camera=ORIGIN, angles=(0, 45), enemies=(*other, moved)),
            frame(70, enemies=other), frame(80, enemies=other), frame(90, enemies=other),
            frame(110, position=EDGE),
        ])
        middle = (5500, 5950, 1020)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(EDGE), 'points': [ORIGIN, middle, EDGE]}
        events = Mock()
        events.turn.return_value = None
        drive_count = 0

        def read(*_args, include_enemies=True, target_point='feet'):
            if include_enemies:
                self.assertEqual(target_point, 'body')
            return next(samples)

        def drive(context, route, **options):
            nonlocal drive_count
            events.walk(route.points[0])
            drive_count += 1
            if drive_count == 1:
                context._check_battle()
            return SimpleNamespace(client_time=100)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'follow_navigation_route', side_effect=drive),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_turn_to_feet', events.turn),
              patch.object(attack, 'send_button', events.button)):
            self.assertEqual(attack._reach_platform(
                self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged, self.player,
                float('inf'), battle_route=True, engage_distance=100, aim_distance=200, target_point='body',
                algorithm='astar'), EDGE)

        self.assertEqual([item[0] for item in events.mock_calls], ['walk', 'turn', 'button', 'button', 'turn', 'walk'])
        self.assertEqual(events.button.call_args_list, [call('left', True), call('left', False)])
        self.assertEqual(events.turn.call_args.args[1], attack.aim_error(ORIGIN, (0, 45), moved.center))

    def test_route_pause_and_aim_ranges_are_independent_with_and_without_combat(self):
        from macroflow.execution.mojin_combat import MojinCombat

        def enemy(identity, distance):
            return SimpleNamespace(identity=identity, boss=False,
                                   feet=(ORIGIN[0] + distance, *ORIGIN[1:]))

        for configured in (False, True):
            for aim_distance in (60, 200):
                with self.subTest(combat=configured, aim_distance=aim_distance):
                    combat = MojinCombat(log=Mock(), travel_distance=100) if configured else None
                    trigger, farther = enemy(1, 80), enemy(2, 150)
                    if aim_distance < 100:
                        close = enemy(1, 40)
                        samples = [frame(20, camera=ORIGIN, enemies=(trigger,)),
                                   frame(30, camera=ORIGIN, enemies=(trigger,)),
                                   frame(40, camera=ORIGIN, enemies=(close,)), frame(50),
                                   frame(60, position=EDGE)]
                        aimed_at = close.feet
                    else:
                        camera = (ORIGIN[0] + 200, *ORIGIN[1:])
                        samples = [frame(20, camera=camera, enemies=(trigger, farther)),
                                   frame(30, camera=camera, enemies=(trigger, farther)),
                                   frame(40, camera=camera, enemies=(farther,)),
                                   frame(50, position=EDGE)]
                        aimed_at = trigger.feet
                    with (patch.object(attack, 'read_frame', side_effect=samples),
                          patch.object(attack, '_player_checkpoint', return_value=False),
                          patch.object(attack, 'desktop_key_down', return_value=False),
                          patch.object(attack, 'input_dispatcher', return_value=None),
                          patch.object(attack, 'sleep'),
                          patch.object(attack, 'aim_error', return_value=(0, 0)) as aim,
                          patch.object(attack, 'send_button') as shoot,
                          patch.object(attack, 'follow_navigation_route') as walk):
                        self.assertEqual(attack._reach_platform(
                            self.reader, Mock(), frame(10), EDGE, Mock(), SnapshotChanged, self.player,
                            float('inf'), battle_route=True, engage_distance=100, aim_distance=aim_distance,
                            algorithm='astar', combat=combat), EDGE)
                    walk.assert_not_called()  # No plan/walk while a distance-1 mob remains.
                    self.assertEqual(shoot.call_args_list, [call('left', True), call('left', False)])
                    self.assertTrue(aim.called)
                    self.assertEqual(aim.call_args.args[2], aimed_at)

    def test_open_battle_allows_dead_frame_only_for_in_place_resume(self):
        dead = frame(10, alive=False, cursor_locked=False)
        with (ExitStack() as resources,
              patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(actions, 'import_module', return_value=Mock()),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack, 'read_frame', return_value=dead)):
            self.assertIs(actions._open_battle(resources, self.player, allow_dead=True)[2], dead)
            with self.assertRaisesRegex(attack.RouteActorDead, '角色已死亡'):
                actions._open_battle(resources, self.player, aim=True)

    def test_open_battle_can_defer_unlocked_crosshair_to_combat_loop(self):
        unlocked = frame(10, cursor_locked=False)
        with (ExitStack() as resources,
              patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(actions, 'import_module', return_value=Mock()),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack, 'read_frame', return_value=unlocked)):
            self.assertIs(actions._open_battle(resources, self.player, aim=True, allow_unlocked=True)[2], unlocked)
            with self.assertRaisesRegex(RuntimeError, '准星'):
                actions._open_battle(resources, self.player, aim=True)

    def test_map_47_reuses_challenge_navmesh_with_the_playback_player(self):
        event = Mock()
        battle = MagicMock()
        with (patch.object(actions, 'stop_mojin_aim', event.stop),
              patch.object(attack, '_check_player_stop', event.checkpoint),
              patch.object(challenge, 'ChallengeBattle', return_value=battle) as create,
              patch.object(actions, '_open_battle') as mojin):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6127, 4352, 968],
                'engage_distance': 120, 'aim_distance': 800, 'target_point': 'body', 'corridor_tolerance': 90,
                'use_weapon_skill': True, 'attack_on_route': False,
            })
        create.assert_called_once_with(player=self.player, expected_process=None)
        battle.__enter__.return_value.navigate_and_fight.assert_called_once_with(
            ((6127, 4352, 968),), allow_map_target=True, start_from_nearest=True, replan_on_displacement=True,
            engage_distance=None, aim_distance=120, target_point='body', algorithm='dijkstra', corridor_tolerance=90,
            use_weapon_skill=True)
        self.assertEqual(event.mock_calls, [call.stop(self.player), call.checkpoint(self.player)])
        mojin.assert_not_called()

    def test_map_47_supports_arrival_only(self):
        with (patch.object(attack, '_check_player_stop'),
              patch.object(challenge, 'ChallengeBattle') as create):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6127, 4352, 968],
                'attack_at_goal': False, 'engage_distance': 300, 'target_point': 'head',
            })
        battle = create.return_value.__enter__.return_value
        battle.navigate_route.assert_called_once_with(
            ((6127, 4352, 968),), allow_map_target=True, start_from_nearest=True, replan_on_displacement=True,
            engage_distance=300, aim_distance=300, target_point='head', algorithm='dijkstra', corridor_tolerance=65)
        battle.navigate_and_fight.assert_not_called()

    def test_route_entry_waits_without_opening_navigation_until_same_floor_arrival(self):
        entry = {'number': 2, 'position': [6127, 4352, 968], 'timeout_seconds': 120}
        target = (6227, 4400, 968)
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': list(target),
                  'numbered_visits': [3], 'numbered_entry': entry, 'custom_route': True,
                  'attack_at_goal': False, 'algorithm': 'astar'}
        self.player.wait_while_paused = Mock(return_value=0.0)
        poses = iter(((6000, 4352, 968), (6127, 4352, 668), (6127, 4352, 968)))
        with (patch.object(attack, '_check_player_stop'),
              patch.object(self.player.stop_event, 'wait') as wait,
              patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(challenge, 'ChallengeBattle') as create):
            def snapshot():
                create.assert_not_called()
                return SimpleNamespace(map_id=47, position=next(poses), dead=False, on_ground=True)
            self.reader.snapshot_stable.side_effect = snapshot
            battle = create.return_value.__enter__.return_value
            battle.navigate_route.return_value = [{'arrived': True}]
            battle.navigation_pose.return_value = SimpleNamespace(position=target, on_ground=True)
            actions.execute_mojin_action(self.player, action)
        self.assertEqual(wait.call_count, 2)
        battle.navigate_route.assert_called_once()
        self.assertEqual(battle.navigate_route.call_args.args[0], [target])

    def test_route_entry_timeout_never_opens_the_navigation_scope(self):
        self.player.wait_while_paused = Mock(return_value=0.0)
        self.reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=47, position=(6127, 4352, 968), dead=False, on_ground=True,
        )
        with (patch.object(attack, '_check_player_stop'),
              patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(actions, 'monotonic', side_effect=[0., .5, 1.1]),
              patch.object(challenge, 'ChallengeBattle') as create,
              self.assertRaisesRegex(TimeoutError, '等待起点 #2 超时')):
            actions.execute_mojin_action(self.player, {
                'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6227, 4400, 968],
                'numbered_visits': [3], 'custom_route': True, 'attack_at_goal': False,
                'numbered_entry': {'number': 2, 'position': [6127, 4352, 968], 'timeout_seconds': 1},
            })
        create.assert_not_called()

    def test_numbered_route_checks_each_point_and_disables_live_retargeting(self):
        checkpoints = [(6127, 4352, 968), (6227, 4400, 968)]
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': list(checkpoints[-1]),
                  'waypoints': [list(checkpoints[0])], 'numbered_visits': [2, 5],
                  'custom_route': True, 'attack_at_goal': False, 'attack_on_route': False, 'algorithm': 'astar'}
        with (patch.object(attack, '_check_player_stop'),
              patch.object(challenge, 'ChallengeBattle') as create):
            battle = create.return_value.__enter__.return_value
            battle.navigate_route.return_value = [{'arrived': True}]
            battle.navigation_pose.side_effect = [SimpleNamespace(position=point, on_ground=True)
                                                  for point in checkpoints]
            actions.execute_mojin_action(self.player, action)
        self.assertEqual([entry.args for entry in battle.navigate_route.call_args_list],
                         [([point],) for point in checkpoints])
        self.assertTrue(all(not entry.kwargs['allow_map_target'] and not entry.kwargs['start_from_nearest']
                            for entry in battle.navigate_route.call_args_list))
        battle.navigate_and_fight.assert_not_called()

    def test_numbered_route_stops_if_a_mandatory_point_is_on_the_wrong_floor(self):
        with (patch.object(attack, '_check_player_stop'),
              patch.object(challenge, 'ChallengeBattle') as create):
            battle = create.return_value.__enter__.return_value
            battle.navigate_route.return_value = [{'arrived': True}]
            battle.navigation_pose.return_value = SimpleNamespace(position=(6127, 4352, 668), on_ground=True)
            with self.assertRaisesRegex(RuntimeError, '编号 #2.*同层落地'):
                actions.execute_mojin_action(self.player, {
                    'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6227, 4400, 968],
                    'waypoints': [[6127, 4352, 968]], 'numbered_visits': [2, 5],
                    'custom_route': True, 'attack_at_goal': False, 'algorithm': 'astar',
                })
        battle.navigate_route.assert_called_once()

    def test_map_47_keeps_the_confirmed_room_process_bound(self):
        process = Mock(pid=36801)
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6127, 4352, 968]}
        with (patch.object(attack, '_check_player_stop'),
              patch.object(challenge, 'ChallengeBattle') as create):
            actions.execute_mojin_action(self.player, action, expected_process=process)
        create.assert_called_once_with(player=self.player, expected_process=process)
        self.player._created_challenge_battle = SimpleNamespace(map_id=47)
        with self.assertRaisesRegex(RuntimeError, '对应的寻路地图'):
            actions.execute_mojin_action(self.player, {**action, 'map_id': 109000}, expected_process=process)

    def test_map_47_refuses_held_input_and_stops_before_opening_reader(self):
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [6127, 4352, 968]}
        with (patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, '_check_player_stop') as checkpoint,
              patch.object(challenge, 'ChallengeBattle') as create):
            self.player._held_buttons.add('left')
            with self.assertRaisesRegex(RuntimeError, '释放'):
                actions.execute_mojin_action(self.player, action)
            self.player._held_buttons.clear()
            checkpoint.side_effect = PlaybackStopped()
            with self.assertRaises(PlaybackStopped):
                actions.execute_mojin_action(self.player, action)
        create.assert_not_called()

    def test_generic_navigation_accepts_verified_edge_snap_but_refuses_wrong_floor(self):
        snapped = (6114.96484375, EDGE[1], 1330.3634)
        for endpoint in (snapped, (*snapped[:2], 746.85)):
            with self.subTest(endpoint=endpoint):
                initial = frame(10)
                dodge = Mock(geometry='geometry')
                midpoint = [sum(axis) / 2 for axis in zip(ORIGIN, endpoint)]
                dodge.worker.request.return_value = {'target': list(EDGE),
                                                     'points': [list(ORIGIN), midpoint, list(endpoint)]}
                reader = Mock()
                with (patch.object(attack, 'read_frame', side_effect=[frame(20), frame(30),
                                                                     frame(50, position=snapped)]),
                      patch.object(attack, '_player_checkpoint'),
                      patch.object(attack, '_check_player_stop'),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route', return_value=SimpleNamespace(client_time=40)) as drive):
                    def reach():
                        attack._reach_platform(reader, Mock(), initial, EDGE, dodge, SnapshotChanged,
                                               self.player, attack.monotonic() + 30,
                                               destination='指定坐标', arrival_radius=actions.ACTION_ARRIVAL_RADIUS, algorithm='astar')

                    if endpoint == snapped:
                        reach()
                        drive.assert_called_once()
                        self.assertTrue(drive.call_args.kwargs['continuous_walk'])
                        self.assertFalse(drive.call_args.kwargs['pace_steep_descents'])
                        self.assertTrue(drive.call_args.kwargs['follow_corners_in_motion'])
                    else:
                        with self.assertRaisesRegex(RuntimeError, '指定坐标'):
                            reach()
                        drive.assert_not_called()
                self.assertEqual(dodge.worker.request.call_args.args[0]['exits'], (EDGE,))

    def test_ordered_route_replans_only_remaining_waypoints_after_hazard(self):
        waypoint = (5100, 6400, 746.85)
        snapped = (5101, 6400, 747.85)
        relocated = (5150, 6380, 747.85)
        middle = (5610, 5950, 1020)
        reachable_path = [ORIGIN, snapped, middle, EDGE]
        dodge = Mock(geometry='geometry')
        plans = [(waypoint, [ORIGIN, snapped]), (EDGE, [snapped, middle, EDGE]),
                 (EDGE, [relocated, middle, EDGE])]
        dodge.worker.request.side_effect = [{'target': list(point), 'points': points} for point, points in plans]
        path_samples = [frame(20), frame(30), frame(50, position=relocated),
                        frame(60, position=relocated), frame(80, position=EDGE)]
        walked = []
        contexts = []

        def drive(context, route, **options):
            walked.append(route.points)
            contexts.append(context)
            if len(walked) == 1:
                self.assertFalse(options.get('required_indices'))
                self.assertFalse(options.get('stop_indices'))
                self.assertTrue(options['advance_past_corners'])
                context._route_sensitivity = -.06
                passed = SimpleNamespace(position=relocated, on_ground=True)
                self.assertEqual(options['on_progress'](passed, 2), (passed, 2))
                raise attack._RouteHazard(frame(40, position=relocated))
            self.assertEqual(context._route_sensitivity, -.06)
            return SimpleNamespace(client_time=70)

        with (patch.object(attack, 'read_frame', side_effect=path_samples),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive)):
            attack._reach_platform(self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged,
                                   self.player, attack.monotonic() + 30,
                                   destination='指定坐标', arrival_radius=actions.ACTION_ARRIVAL_RADIUS,
                                   waypoints=(waypoint,), algorithm='astar')

        self.assertEqual(walked, [reachable_path, [relocated, middle, EDGE]])
        self.assertIs(contexts[0], contexts[1])
        self.assertEqual([(entry.args[0]['start'], entry.args[0]['exits'])
                          for entry in dodge.worker.request.call_args_list],
                         [(ORIGIN, (waypoint,)), (snapped, (EDGE,)), (relocated, (EDGE,))])
        self.player._log_event.assert_not_called()

    def test_route_failure_logs_latest_good_frame_and_progress_after_releasing_input(self):
        waypoint = (5100, 6400, 746.85)
        middle = (5610, 5950, 1020)
        last = frame(40, position=(5150, 6375, 747.25), angles=(12.25, 0))
        stale = frame(35, position=EDGE)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.side_effect = [
            {'target': list(waypoint), 'points': [ORIGIN, waypoint]},
            {'target': list(EDGE), 'points': [waypoint, middle, EDGE]},
        ]
        event = Mock()
        self.player._log_event = event.log
        self.player._trace = Mock()
        self.reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=last.position, yaw=last.angles[0], pitch=0,
        )
        failure = RuntimeError('路线反馈中断')
        cause = OSError('采样异常')

        def drive(context, route, **options):
            options['on_progress'](last, 2)
            context.move(forward=True, lease_seconds=.24)
            self.assertTrue(context.forward)
            context._check_battle()
            raise failure from cause

        with (patch.object(attack, 'read_frame', side_effect=[frame(20), frame(30), last, stale]) as read,
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch('macroflow.input.wininput.send_key', side_effect=event.key),
              self.assertRaises(RuntimeError) as raised):
            attack._reach_platform(self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged,
                                   self.player, attack.monotonic() + 30, waypoints=(waypoint,), algorithm='astar')

        self.assertIs(raised.exception, failure)
        self.assertIs(raised.exception.__cause__, cause)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(self.player._held_keys, set())
        event.log.assert_called_once()
        message, = event.log.call_args.args
        self.assertEqual(event.mock_calls, [call.key(87, True), call.key(87, False), call.log(message)])
        for detail in ('摸金跑图失败快照', '地图 109000', '战斗 PID 123', '阶段 跟随路线',
                       f'最后有效坐标 {last.position}', '朝向 12.25°', '游戏帧 40',
                       f'终点 {EDGE}', '已过途经点 1/1', f'路线点 3/4 {attack.rounded_point(middle)}',
                       '原因 路线反馈中断'):
            self.assertIn(detail, message)

    def test_route_failure_logs_planning_or_respawn_without_fabricating_a_sample(self):
        for initial_dead, phase in ((False, '规划路线'), (True, '等待复活')):
            with self.subTest(phase=phase):
                player = actor()
                player.wait_while_paused = Mock()
                dodge = Mock(geometry='geometry')
                failure = OSError('导航数据不可用')
                dodge.worker.request.side_effect = failure
                initial = frame(10, alive=not initial_dead, cursor_locked=not initial_dead)
                with (patch.object(attack, 'read_frame', side_effect=failure if initial_dead else None,
                                   return_value=frame(20)),
                      patch.object(attack, '_player_checkpoint'),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      self.assertRaises(OSError) as raised):
                    attack._reach_platform(self.reader, Mock(), initial, EDGE, dodge, SnapshotChanged,
                                           player, attack.monotonic() + 30, resume_after_death=True, algorithm='astar')

                self.assertIs(raised.exception, failure)
                snapshots = [entry.args[0] for entry in player._log_event.call_args_list
                             if '摸金跑图失败快照' in entry.args[0]]
                self.assertEqual(len(snapshots), 1)
                self.assertIn(f'阶段 {phase}', snapshots[0])
                self.assertIn('原因 导航数据不可用', snapshots[0])
                if initial_dead:
                    self.assertNotIn('最后有效坐标', snapshots[0])
                else:
                    self.assertIn(f'最后有效坐标 {ORIGIN}', snapshots[0])

    def test_standalone_route_releases_input_and_replans_from_respawn_without_completed_waypoint(self):
        for algorithm in ('dijkstra', 'astar'):
            with self.subTest(algorithm=algorithm):
                def plan(map_id, start, target, query, *, blocked_walks=()):
                    self.assertFalse(blocked_walks)
                    return query({'start': start, 'exits': (target,)})['points']
                with patch.object(attack, 'plan_graph_path', side_effect=plan) as graph:
                    self._check_standalone_route_releases_input_and_replans_from_respawn_without_completed_waypoint(algorithm)
                if algorithm == 'dijkstra':
                    self.assertTrue(graph.called)
                    self.assertTrue(all(call.args[0] == 109000 for call in graph.call_args_list))
                else:
                    graph.assert_not_called()

    def _check_standalone_route_releases_input_and_replans_from_respawn_without_completed_waypoint(self, algorithm):
        waypoint = (5100, 6400, 746.85)
        spawn = (5200, 6400, 746.85)
        middle = (5610, 5950, 1020)
        dodge = Mock(geometry='geometry')
        plans = [(waypoint, [ORIGIN, waypoint]), (EDGE, [waypoint, middle, EDGE]),
                 (EDGE, [spawn, middle, EDGE])]
        dodge.worker.request.side_effect = [{'target': list(point), 'points': points} for point, points in plans]
        samples = iter((
            frame(20), frame(30), frame(40, alive=False, cursor_locked=False),
            frame(50, alive=False, cursor_locked=False), frame(60, position=spawn, grounded=False),
            frame(70, position=spawn, cursor_locked=False), frame(80, position=spawn),
            frame(90, position=spawn), frame(100, position=spawn), frame(120, position=EDGE),
        ))
        event = Mock()
        clock = [0]
        self.player.wait_while_paused = Mock()

        def read(*args, **kwargs):
            sample = next(samples)
            event.read(sample.tick)
            return sample

        def drive(context, route, **options):
            event.walk(route.points)
            if len(event.walk.mock_calls) == 1:
                options['on_progress'](SimpleNamespace(position=waypoint, on_ground=True), 2)
                context._check_battle()
                self.fail('confirmed death must interrupt the active route')
            return SimpleNamespace(client_time=110)

        def wait(_seconds):
            clock[0] += 46

        original_release = attack._PlatformRouteContext.release

        def release(context):
            event.release()
            original_release(context)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=wait),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch.object(attack._PlatformRouteContext, 'release', release)):
            attack._reach_platform(self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged,
                                   self.player, float('inf'), waypoints=(waypoint,),
                                   resume_after_death=True, planar_arrival=True, algorithm=algorithm)

        self.assertEqual(event.walk.call_args_list, [call([ORIGIN, waypoint, middle, EDGE]),
                                                     call([spawn, middle, EDGE])])
        self.assertLess(event.mock_calls.index(call.release()), event.mock_calls.index(call.read(50)))
        self.assertEqual([(entry.args[0]['start'], entry.args[0]['exits'])
                          for entry in dodge.worker.request.call_args_list],
                         [(ORIGIN, (waypoint,)), (waypoint, (EDGE,)), (spawn, (EDGE,))])

    def test_initial_death_wait_ends_on_settlement_or_stop_without_movement(self):
        cases = ((frame(20, playing=False, settled=True), attack._BattleEnded),
                 (frame(20, session=(109000, 8)), attack._BattleEnded),
                 (None, PlaybackStopped))
        self.player.wait_while_paused = Mock()
        for sample, error in cases:
            with self.subTest(sample=sample):
                dodge = Mock()
                self.player._log_event.reset_mock()
                self.player.stop_event.clear()
                if sample is None:
                    self.player.stop_event.set()
                with (patch.object(attack, 'read_frame', return_value=sample) as read,
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(ssjj_navigation, 'follow_route') as drive,
                      self.assertRaises(error) as raised):
                    attack._reach_platform(self.reader, Mock(), frame(10, alive=False, cursor_locked=False),
                                           EDGE, dodge, SnapshotChanged, self.player, attack.monotonic() + 30,
                                           resume_after_death=True, algorithm='astar')
                if error is attack._BattleEnded:
                    self.assertEqual(raised.exception.settled, sample.settled)
                else:
                    read.assert_not_called()
                dodge.worker.request.assert_not_called()
                drive.assert_not_called()
                self.assertEqual(self.player._log_event.call_args_list,
                                 [call('角色已死亡，等待本局复活。')])

    def test_duplicate_or_snapped_waypoints_share_one_verified_passage(self):
        nearby = (ORIGIN[0] + 1, *ORIGIN[1:])
        middle = (5500, 5950, 1020)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.side_effect = [
            {'target': list(nearby), 'points': [ORIGIN, ORIGIN]},
            {'target': list(EDGE), 'points': [ORIGIN, middle, EDGE]},
        ]

        def drive(_context, route, **options):
            self.assertEqual(route.points, [ORIGIN, middle, EDGE])
            start = SimpleNamespace(position=ORIGIN, on_ground=True)
            self.assertEqual(options['on_progress'](start, 1), (start, 1))
            reached = SimpleNamespace(position=middle, on_ground=True)
            self.assertEqual(options['on_progress'](reached, 2), (reached, 2))
            return SimpleNamespace(client_time=40)

        with (patch.object(attack, 'read_frame', side_effect=[frame(20), frame(30), frame(50, position=EDGE)]),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as walk):
            attack._reach_platform(self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged,
                                   self.player, attack.monotonic() + 30,
                                   destination='指定坐标', arrival_radius=actions.ACTION_ARRIVAL_RADIUS,
                                   waypoints=(ORIGIN, nearby, ORIGIN), algorithm='astar')

        walk.assert_called_once()
        self.assertEqual(dodge.worker.request.call_count, 2)

    def test_compact_walk_leg_keeps_bends_height_changes_and_leg_length_limit(self):
        points = [(0, 0, 0), (50, 0, 0), (100, 0, 0), (100, 50, 0),
                  (100, 75, 15), (100, 100, 30), (100, 125, 30),
                  (900, 125, 30), (1300, 125, 30)]
        self.assertEqual(compact_walk_leg(points),
                         [points[i] for i in (0, 2, 3, 5, 6, 7, 8)])
        self.assertEqual(compact_walk_leg([(0, 0, 0), (2, 0, 0), (1, 0, 0)]),
                         [(0, 0, 0), (2, 0, 0), (1, 0, 0)])

    def test_route_keeps_driving_when_optional_enemy_sample_is_transient(self):
        dodge = Mock(geometry='geometry')
        middle = (5500, 5950, 1020)
        dodge.worker.request.return_value = {'target': list(EDGE),
                                             'points': [ORIGIN, middle, EDGE]}
        clock = [0]

        def drive(context, route, **options):
            clock[0] = 46
            context.require_foreground()
            context._check_battle()
            return SimpleNamespace(client_time=50)

        samples = [frame(20), SnapshotChanged(), frame(30), frame(40), frame(60, position=EDGE)]
        with (patch.object(attack, 'read_frame', side_effect=samples) as read,
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as follow):
            attack._reach_platform(self.reader, Mock(), frame(10), EDGE, dodge, SnapshotChanged,
                                   self.player, 120, algorithm='astar')
        follow.assert_called_once()
        self.assertEqual([item.kwargs['include_enemies'] for item in read.call_args_list],
                         [False, False, False, True, False])

    def test_aim_prefers_boss_and_holds_until_no_target_remains(self):
        boss = SimpleNamespace(identity=1, boss=True, feet=(0, 100, 0))
        mob = SimpleNamespace(identity=2, boss=False, feet=(20, 0, 0))
        frames = [frame(10, enemies=(boss, mob)), frame(20, enemies=(boss, mob)),
                  frame(30, enemies=(boss, mob)), frame(40, angles=(90, 0), enemies=(boss, mob)),
                  frame(50, angles=(90, 0), enemies=(boss,)), frame(60),
                  frame(70, angles=(90, 0), enemies=(boss,)), frame(80, alive=False)]
        inputs = Mock()
        events = []
        sampled = None

        def read(*_args):
            nonlocal sampled
            sampled = frames.pop(0)
            return sampled

        def button(_name, down):
            events.append((sampled.tick, down))

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button', side_effect=button),
              patch.object(attack, 'send_move_relative', inputs.move)):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        self.assertEqual(inputs.mock_calls, [call.move(-750, 0)])
        self.assertEqual(events, [(40, True), (60, False), (70, True), (80, False)])

    def test_confirmed_turn_waits_for_fresh_moving_target_alignment_before_fire(self):
        def enemy_at(angle):
            radians = math.radians(angle)
            return SimpleNamespace(identity=1, boss=False,
                                   feet=(100 * math.cos(radians), 100 * math.sin(radians), 0))
        frames = [frame(10, enemies=(enemy_at(10),)), frame(20, enemies=(enemy_at(10),)),
                  frame(30, angles=(10, 0), enemies=(enemy_at(20),)),
                  frame(40, angles=(10, 0), enemies=(enemy_at(20),)),
                  frame(45, angles=(20, 0), enemies=(enemy_at(20),)), frame(50, alive=False)]
        events = Mock()
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button', events.button),
              patch.object(attack, 'send_move_relative', events.turn)):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        self.assertEqual(events.mock_calls, [call.turn(-83, 0), call.turn(-83, 0),
                                             call.button('left', True), call.button('left', False)])

    def test_nearest_target_change_waits_for_the_pending_visible_target(self):
        first = SimpleNamespace(identity=1, boss=False, feet=(0, 100, 0))
        second = SimpleNamespace(identity=2, boss=False, feet=(-200, 0, 0))
        farther_first = SimpleNamespace(identity=1, boss=False, feet=(0, 300, 0))
        samples = [frame(10, enemies=(first, second)), frame(20, enemies=(first, second)),
                   frame(30, enemies=(farther_first, second)), frame(40, alive=False)]
        with (patch.object(attack, 'read_frame', side_effect=samples),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button') as button,
              patch.object(attack, 'send_move_relative') as turn):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        turn.assert_called_once_with(-750, 0)
        button.assert_not_called()

    def test_held_fire_continues_through_full_turn_and_waits_for_late_yaw_feedback(self):
        first = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        second = SimpleNamespace(identity=2, boss=False, feet=(0, 100, -100))
        dead_first = SimpleNamespace(identity=1, boss=False, dead=True, feet=None)
        frames = [frame(10, enemies=(first,)), frame(20, enemies=(first,)),
                  frame(30, enemies=(dead_first, second)), frame(40, angles=(0, -45), enemies=(second,)),
                  frame(50, angles=(90, -45), enemies=(second,)), frame(60, alive=False)]
        inputs = Mock()
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button', inputs.button),
              patch.object(attack, 'send_move_relative', inputs.move)):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())

        self.assertEqual(inputs.mock_calls, [call.button('left', True), call.move(-750, 375),
                                             call.button('left', False)])

    def test_aim_watchdog_releases_left_when_telemetry_stalls(self):
        for loses_focus in (False, True):
            with self.subTest(loses_focus=loses_focus):
                self._check_stalled_aim_release(loses_focus)

    def _check_stalled_aim_release(self, loses_focus):
        self.reader.is_foreground.return_value = True
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        ticks = iter((10, 20, 30))
        blocked = Event()
        released = Event()
        releases = []

        def read(*_args):
            tick = next(ticks)
            if tick == 30:
                blocked.set()
                if loses_focus:
                    self.reader.is_foreground.return_value = False
                self.assertTrue(released.wait(1), 'stalled telemetry left the mouse pressed')
                return frame(tick, alive=False)
            return frame(tick, enemies=(mob,))

        def send(_button, down):
            if not down:
                releases.append(blocked.is_set())
                released.set()

        # A long telemetry lease for the focus-loss case proves release comes from
        # the focus guard before that lease expires.
        with (patch.object(attack, 'SAMPLE_LIMIT', 2 if loses_focus else .2),
              patch.object(attack, 'read_frame', side_effect=read),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button', side_effect=send) as button):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])
        self.assertEqual(releases, [True])

    def test_aim_does_not_press_or_release_a_physically_held_left_button(self):
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        frames = [frame(10, enemies=(mob,)), frame(20, enemies=(mob,)), frame(30, alive=False)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(actions, 'desktop_key_down', side_effect=lambda vk: vk == 1),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'send_button') as button):
            actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
        button.assert_not_called()

    def test_aim_releases_held_fire_before_buying_attack_then_health(self):
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        for levels, costs, key, upgraded in (((8, 0), (3000, 2000), '1', (9, 0)),
                                            ((9, 0), (-1, 2000), '2', (9, 1))):
            with self.subTest(levels=levels):
                active = (frame(tick, enemies=(mob,)) for tick in (10, 20, 30))
                initial = growth.GrowthState(7, False, True, 5800, levels, (9, 3), costs)
                opened = replace(initial, panel_id=8, visible=True, user_closed=False)
                unaffordable = replace(initial, gold=100)
                result = replace(opened, visible=False, user_closed=True, levels=upgraded)
                samples = iter((unaffordable, initial, initial, opened, result, unaffordable))
                trace = Mock()

                def read(*_args, **kwargs):
                    if kwargs.get('include_enemies') is False:
                        return frame(30)
                    return next(active, frame(40, alive=False))

                with (patch.object(attack, 'GROWTH_CHECK_SECONDS', 0),
                      patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, 'read_growth', side_effect=lambda *_args: next(samples)),
                      patch.object(actions, 'desktop_key_down', return_value=False),
                      patch.object(actions, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'send_button', trace.button),
                      patch.object(growth, 'send_key', trace.key)):
                    actions._aim_loop(self.player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())

                self.assertEqual(trace.mock_calls, [
                    call.button('left', True), call.button('left', False),
                    call.key(ord('P'), True), call.key(ord('P'), False),
                    call.key(ord(key), True), call.key(ord(key), False),
                    call.button('left', True), call.button('left', False),
                ])

    def test_stop_waits_for_worker_to_release_pressed_left_button(self):
        shot = Event()
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        tick = iter(range(2, 1000))

        def send(_button, down):
            if down:
                shot.set()

        with (patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(actions, 'import_module', return_value=Mock()),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack.DodgePlanner, 'open', return_value=None),
              patch.object(attack, 'read_frame', side_effect=lambda *_args, **_kw: frame(next(tick), enemies=(mob,))),
              patch.object(attack, 'send_button', side_effect=send) as button):
            try:
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_start'})
                self.assertTrue(actions.mojin_aim_active(self.player))
                self.assertTrue(shot.wait(2))
            finally:
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_stop'})
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])
        self.assertFalse(actions.mojin_aim_active(self.player))
        self.reader.__exit__.assert_called_once()

    def test_no_input_after_focus_loss_pause_stop_or_new_session(self):
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        for event in ('focus', 'pause', 'stop', 'session', 'settlement', 'f12'):
            with self.subTest(event=event):
                self.reader.is_foreground.return_value = True
                player = actor()
                aborted = Event()

                def read(*_args):
                    if event == 'focus':
                        self.reader.is_foreground.return_value = False
                    elif event == 'pause':
                        player.paused = True
                        player.stop_event.set()
                    elif event == 'stop':
                        player.stop_event.set()
                    elif event == 'f12':
                        aborted.set()
                    return frame(20, enemies=(mob,), session=(109000, 8) if event == 'session' else SESSION,
                                 playing=event != 'settlement')

                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(actions, 'desktop_key_down', side_effect=lambda _vk: aborted.is_set()),
                      patch.object(actions, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'send_button') as button,
                      patch.object(attack, 'send_move_relative') as move):
                    actions._aim_loop(player, self.reader, Mock(), SESSION, None, SnapshotChanged, Event())
                button.assert_not_called()
                move.assert_not_called()

    def test_pause_releases_left_and_resume_requires_a_new_tick(self):
        shot = Event()
        released = Event()
        mob = SimpleNamespace(identity=2, boss=False, feet=(100, 0, 0))
        resume_ticks = iter((10, 10, 20))
        sampled = []
        shots = []

        def read(*_args):
            tick = next(resume_ticks)
            sampled.append(tick)
            return frame(tick, enemies=(mob,))

        def send(_button, down):
            if down:
                shots.append(sampled[-1])
                if len(shots) == 1:
                    self.player.paused = True
                    shot.set()
                else:
                    self.player.stop_event.set()
            else:
                released.set()

        # Replay the last firing frame after resume before a new tick permits fire.
        with (patch.object(actions, 'import_plugin', return_value=self.plugin),
              patch.object(actions, 'import_module', return_value=Mock()),
              patch.object(actions, 'desktop_key_down', return_value=False),
              patch.object(actions, 'input_dispatcher', return_value=None),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack.DodgePlanner, 'open', return_value=None),
              patch.object(attack, 'read_frame', side_effect=lambda *_args, **kw:
                           frame(1) if kw else read()),
              patch.object(attack, 'send_button', side_effect=send) as button):
            try:
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_start'})
                self.assertTrue(shot.wait(2))
                self.assertTrue(released.wait(2))
                self.assertTrue(actions.mojin_aim_active(self.player))
                self.assertEqual(sampled, [10])
                self.player.paused = False
                self.assertTrue(self.player.stop_event.wait(2))
            finally:
                actions.stop_mojin_aim(self.player)
        self.assertEqual(shots, [10, 20])
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)] * 2)

    def test_rejects_start_while_playback_holds_input(self):
        self.player._held_buttons.add('left')
        with patch.object(actions, 'import_plugin') as load:
            with self.assertRaisesRegex(RuntimeError, '输入'):
                actions.execute_mojin_action(self.player, {'type': 'ssjj_mojin_aim_start'})
        load.assert_not_called()
