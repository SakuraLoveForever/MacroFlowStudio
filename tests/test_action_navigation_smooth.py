from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_navigation as navigation
from tests.test_ssjj_battle_map_routes import map_request, pose
from tools import ssjj_challenge_battle as challenge
from tools import ssjj_mojin_attack as attack


class SmoothActionNavigationTests(unittest.TestCase):
    def test_shared_astar_query_keeps_an_already_reached_leg_without_a_query(self):
        point, query = (100, 200, 16), Mock()
        self.assertEqual(challenge._plan_leg(point, point, Mock(), algorithm='astar', query=query), [point])
        query.assert_not_called()

    def test_action_route_replacement_follows_the_new_corner_and_arrives(self):
        from tests.test_ssjj_route_precision import InertialMovement

        movement = InertialMovement()
        movement._route_sensitivity = .2
        movement.single_frame_turns = True
        updated = []

        def replace(sample):
            if not updated and sample.position[0] >= 180:
                updated.append(sample.position)
                return navigation.Route(126002, [sample.position, (500, 0, 0), (500, 650, 0)])
            return None

        samples = []

        def observe(sample, index):
            samples.append(sample.position)
            return sample, index

        arrived = movement.run(
            [(0, 0, 0), (900, 0, 0)], strict_path=True, full_turns=True, continuous_walk=True,
            pace_steep_descents=False, follow_corners_in_motion=True, advance_past_corners=True,
            planar_arrival=True, check_rejoin=lambda start, end: True, replan_on_displacement=True,
            update_route=replace, on_progress=observe,
        )
        self.assertEqual(len(updated), 1)
        self.assertLess(abs(arrived.position[0] - 500), 10)
        self.assertLess(abs(arrived.position[1] - 650), 50)
        self.assertTrue(any(abs(point[0] - 500) < 50 and abs(point[1]) < 50 for point in samples))
        self.assertFalse(movement.forward)

    def test_challenge_consecutive_legs_share_one_planning_query(self):
        start, first, goal = (0, 0, 16), (300, 0, 16), (600, 0, 16)
        battle, query = challenge.ChallengeBattle(map_id=100001), Mock()

        def plan(origin, target, checkpoint, **options):
            self.assertIs(options['query'], query)
            self.assertEqual(options['map_id'], 100001)
            return [origin, target]

        with (patch.object(challenge, 'navigation_query', return_value=nullcontext(query)) as opened,
              patch.object(challenge, '_plan_leg', side_effect=plan)):
            segments = battle._plan_route([first, goal], pose(start, 1, map_id=100001), Mock(), algorithm='astar')
        self.assertEqual(opened.call_count, 1)
        self.assertEqual([item['points'] for item in segments], [[start, first], [first, goal]])

    def test_challenge_single_goal_retargets_in_current_input_and_updates_result(self):
        for algorithm, rejected in (('astar', False), ('dijkstra', False), ('astar', True), ('dijkstra', True)):
            with self.subTest(algorithm=algorithm, rejected=rejected):
                start, moving, goal, selected = (0, 0, 16), (150, 0, 16), (600, 0, 16), (900, 100, 16)
                replacement_path = [moving, (450, 0, 16), selected]
                battle = challenge.ChallengeBattle()
                session = Mock(reader=Mock(pid=99), map_room=(47, 1, 2, 3, 4))
                session.player.return_value = pose(start, 2)
                session.nearby_frame.return_value = None
                map_route, mailbox = map_request()
                context, query = Mock(), Mock(return_value={'clear': True})
                planned = [{'segment': 1, 'target': goal, 'points': [start, goal],
                            'start': start, 'end': goal, 'position': start, 'arrived': False}]
                respawn = [goal]

                def plan(origin, target, checkpoint, **options):
                    self.assertEqual(options, {'algorithm': algorithm, 'query': query,
                                               'map_id': 47, 'blocked_walks': ()})
                    self.assertEqual((origin, target), (moving, selected))
                    context.close.assert_not_called()
                    if rejected:
                        raise challenge.NoCompleteRoute('不可达')
                    return replacement_path

                def walk(input_context, route, **options):
                    self.assertIs(input_context, context)
                    mailbox.append(selected)
                    replacement = options['update_route'](pose(moving, 3))
                    if rejected:
                        self.assertIsNone(replacement)
                    else:
                        self.assertEqual(replacement.points, replacement_path)
                    context.move.assert_not_called()
                    context.close.assert_not_called()
                    return pose(goal if rejected else selected, 4)

                with (patch.object(challenge, '_route_input', return_value=nullcontext(context)),
                      patch.object(challenge, 'navigation_query', return_value=nullcontext(query)) as opened,
                      patch.object(challenge, '_route_calibration', return_value=nullcontext()),
                      patch.object(challenge, '_plan_leg', side_effect=plan),
                      patch.object(navigation, 'follow_route', side_effect=walk)):
                    result = battle._walk_route(
                        session, pose(start, 1), planned, Mock(), map_route=map_route,
                        respawn_targets=respawn, replan_on_displacement=True, algorithm=algorithm,
                        engage_distance=None, aim_distance=8000, target_point='feet',
                    )
                self.assertEqual(result[0]['target'], goal if rejected else selected)
                self.assertEqual(respawn, [goal if rejected else selected])
                self.assertEqual(opened.call_count, 1)
                map_route.report.assert_called_once_with('选定落点无法到达，继续原路线' if rejected else '终点已更新')

    def test_challenge_nearby_combat_precedes_smooth_target_replacement(self):
        start, moving, goal, selected = (0, 0, 16), (150, 0, 16), (600, 0, 16), (900, 0, 16)
        battle = challenge.ChallengeBattle()
        session = Mock(reader=Mock(pid=99), map_room=(47, 1, 2, 3, 4))
        session.player.return_value = pose(start, 2)
        session.nearby_frame.side_effect = [None, challenge.CombatObservation((3, moving, (0, 0), (-.1, -.1), [], moving), 0.)]
        map_route, mailbox = map_request()

        def walk(context, route, **options):
            mailbox.append(selected)
            options['update_route'](pose(moving, 3))

        with (patch.object(challenge, '_route_input', return_value=nullcontext(Mock())),
              patch.object(challenge, 'navigation_query', return_value=nullcontext(Mock(return_value={'clear': True}))),
              patch.object(challenge, '_route_calibration', return_value=nullcontext()),
              patch.object(challenge, '_plan_leg') as plan,
              patch.object(navigation, 'follow_route', side_effect=walk),
              self.assertRaises(challenge._NearbyCombat)):
            battle._follow_segment(session, pose(start, 1), navigation.Route(47, [start, goal]), goal,
                                   map_route=map_route, replan_on_displacement=True, on_retarget=Mock())
        self.assertEqual(mailbox, [selected])
        plan.assert_not_called()

    def test_mojin_single_goal_retargets_through_existing_worker_without_release(self):
        self._run_mojin_single_goal(algorithm='astar')
        self._run_mojin_single_goal(algorithm='dijkstra')

    def test_mojin_unreachable_click_preserves_current_route_without_release(self):
        self._run_mojin_single_goal(algorithm='astar', rejected=True)

    def _run_mojin_single_goal(self, *, algorithm, rejected=False):
        start, moving, old_goal, selected = (5000, 6500, 750), (5100, 6500, 750), (5400, 6500, 750), (5500, 6600, 750)
        room = (109000, 10, 11, 12, 13)
        map_route, mailbox = map_request()
        context = Mock()
        context._route_sensitivity = -.12
        reader = Mock(pid=99)
        player = Mock(paused=False, stop_event=Event(), _held_keys=set())
        dodge = Mock(geometry='geometry')
        initial = self.mojin_frame(room, start, 10)
        frames = [self.mojin_frame(room, start, tick) for tick in (20, 30, 35)]
        frames.extend([self.mojin_frame(room, moving, 40), self.mojin_frame(room, old_goal if rejected else selected, 60)])

        def query(request, checkpoint):
            if 'shortcut' in request:
                return {'clear': True}
            target, = request['exits']
            if rejected and target == selected:
                raise attack.NoCompleteRoute('不可达')
            return {'target': list(target), 'points': [request['start'], target]}

        def walk(input_context, route, **options):
            self.assertIs(input_context, context)
            mailbox.append(selected)
            replacement = options['update_route'](pose(moving, 36, map_id=109000))
            if rejected:
                self.assertIsNone(replacement)
            else:
                self.assertEqual(replacement.points, [moving, selected])
            context.release.assert_not_called()
            self.assertEqual(input_context._route_sensitivity, -.12)
            return pose(old_goal if rejected else selected, 50, map_id=109000)

        dodge.worker.request.side_effect = query
        with (patch.object(attack, '_PlatformRouteContext', return_value=context),
              patch.object(attack, '_route_calibration', return_value=nullcontext()),
              patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, '_player_checkpoint'),
              patch.object(attack, '_check_player_stop'),
              patch.object(attack, '_require_input'),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'plan_graph_path', side_effect=lambda map_id, origin, target, query, **_:
                           query({'start': origin, 'exits': (target,)})['points']),
              patch.object(attack, 'follow_navigation_route', side_effect=walk)):
            result = attack._reach_platform(
                reader, Mock(), initial, old_goal, dodge, RuntimeError, player, float('inf'),
                map_route=map_route, planar_arrival=True, replan_on_displacement=True,
                engage_distance=0, algorithm=algorithm,
            )
        endpoint = old_goal if rejected else selected
        self.assertEqual(result, (endpoint, endpoint))
        map_route.report.assert_called_once_with('选定落点无法到达，继续原路线' if rejected else '终点已更新')
        self.assertTrue(any(entry.args[0].get('exits') == (selected,) for entry in dodge.worker.request.call_args_list))

    @staticmethod
    def mojin_frame(room, position, tick):
        return attack.BattleFrame(room, True, True, tick, True, (0, 0, 0), (0, 0), (-.12, -.12), (), position, True)


if __name__ == '__main__':
    unittest.main()
