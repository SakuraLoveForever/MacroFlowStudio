"""A completed recorded node remains a route entry within its actual arrival tolerance."""
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from hypothesis import example, given, settings, strategies as st

from macroflow.execution.ssjj_node_route import NodeRoute
from macroflow.execution.ssjj_navigation_planner import load_navigation_graph, navigation_query
from macroflow.execution.ssjj_rift_navigation import NoCompleteRoute
from tests.test_industrial1_modules import industrial_driver


ACTUAL = (3281.8828125, 8585.953125, 519.7890625)


class ConfirmedRecordedArrivalTests(TestCase):
    def route(self):
        route = NodeRoute.source(load_navigation_graph(100001), None, algorithm='astar')
        route.plan(100001, route.nodes[0], route.nodes[0], Mock())
        return route

    def test_actual_post_gate_pose_reuses_only_the_successfully_arrived_node(self):
        route = self.route()
        # The prior gate exit leg really completed at node9 within the shared50-unit arrival radius.
        route.plan(100001, route.nodes[8], route.nodes[9], Mock())
        route.confirm_arrival(route.nodes[9], ACTUAL)
        query = Mock(side_effect=AssertionError('already-confirmed entry must not re-query static mesh'))
        path = route.plan(100001, ACTUAL, route.nodes[10], query)
        self.assertEqual(path, [ACTUAL, route.nodes[9], route.nodes[10]])
        self.assertTrue(path.terminal)
        query.assert_not_called()

    def test_same_pose_without_successful_arrival_still_runs_strict_mesh_check(self):
        route = self.route()
        with navigation_query(100001, lambda: None) as query:
            with self.assertRaises(NoCompleteRoute):
                route.plan(100001, ACTUAL, route.nodes[10], query)

    def test_failed_plan_unreached_node_wrong_floor_or_changed_target_cannot_confirm(self):
        route = self.route()
        with self.assertRaises(ValueError):
            route.confirm_arrival(route.nodes[9], ACTUAL)
        route.plan(100001, route.nodes[8], route.nodes[9], Mock())
        for target, position in ((route.nodes[10], route.nodes[10]),
                                 (route.nodes[9], (ACTUAL[0], ACTUAL[1], ACTUAL[2] + 100)),
                                 (route.nodes[9], (ACTUAL[0] + 100, ACTUAL[1], ACTUAL[2]))):
            with self.subTest(target=target, position=position), self.assertRaises(ValueError):
                route.confirm_arrival(target, position)
        with self.assertRaises(NoCompleteRoute):
            route.plan(100001, route.nodes[9], route.nodes[8], Mock())
        with self.assertRaises(ValueError):
            route.confirm_arrival(route.nodes[9], ACTUAL)

    def test_confirmed_entry_is_not_reused_after_displacement_or_on_another_floor(self):
        for displaced in ((ACTUAL[0] + 100, ACTUAL[1], ACTUAL[2]),
                          (ACTUAL[0], ACTUAL[1], ACTUAL[2] + 100)):
            with self.subTest(displaced=displaced):
                route = self.route()
                route.plan(100001, route.nodes[8], route.nodes[9], Mock())
                route.confirm_arrival(route.nodes[9], ACTUAL)
                query = Mock(side_effect=NoCompleteRoute('static entry rejected'))
                with self.assertRaises(NoCompleteRoute):
                    route.plan(100001, displaced, route.nodes[10], query)
                self.assertTrue(query.called)

    def native_fixture(self, *, first_callback=True, first_grounded=True, first_height=None, last_callback=True):
        route = self.route()
        pose, grounded = [route.nodes[8]], [True]
        driver = industrial_driver()
        driver.session.player = lambda: SimpleNamespace(position=pose[0], on_ground=grounded[0])
        confirmations = []
        def plan(start, goal, checkpoint, *, algorithm):
            from macroflow.execution.ssjj_navigation_planner import _HANDPICKED_ROUTE
            self.assertEqual(algorithm, 'astar')
            self.assertEqual(checkpoint, driver._check)
            return _HANDPICKED_ROUTE.get()(100001, start, goal,
                Mock(side_effect=AssertionError('confirmed entry was not propagated')))
        def walk(points, action, engage, aim_distance, target_point, algorithm, *, on_progress, required_points):
            self.assertEqual(required_points, (route.nodes[9], route.nodes[10]))
            for number, goal in enumerate(required_points):
                grounded[0] = first_grounded if number == 0 else True
                if number == 0:
                    pose[0] = ACTUAL if first_height is None else (ACTUAL[0], ACTUAL[1], goal[2] + first_height)
                else:
                    pose[0] = goal
                emit_sample = first_callback if number == 0 else last_callback
                if emit_sample:
                    sample = driver.session.player()
                    self.assertEqual(on_progress(sample, points.index(goal)), (sample, points.index(goal)))
                    confirmations.append(route.confirmed_entry)
        driver.battle = SimpleNamespace(_plan_bound_leg=Mock(side_effect=plan))
        driver._walk_navigation_points = Mock(side_effect=walk)
        driver.observe = Mock(return_value=SimpleNamespace(settled=True, victory=True))
        return driver, route, confirmations

    def navigate_fixture(self, driver, route):
        from tools.ssjj_challenge_battle import ChallengeBattleSettled
        with (patch('tools.ssjj_mojin_actions._navigation_points', return_value=(route.nodes[10], (route.nodes[9],))),
              patch('macroflow.execution.ssjj_node_route.NodeRoute.from_action', return_value=route),
              patch('tools.ssjj_challenge_battle._aim', side_effect=ChallengeBattleSettled),
              patch('tools.ssjj_mojin_attack.desktop_key_down', return_value=False)):
            return driver.navigate({'map_id': 100001, 'target': [], 'algorithm': 'astar', 'route_slot': 1})

    def test_native_driver_confirms_the_completed_leg_before_planning_the_next(self):
        driver, route, confirmations = self.native_fixture()
        result = self.navigate_fixture(driver, route)
        self.assertEqual(confirmations, [9, 10])
        driver._walk_navigation_points.assert_called_once()
        self.assertIn('message', driver.session.reader.events)
        self.assertTrue(result['arrived'])
        self.assertEqual(route.confirmed_entry, 10)
        self.assertEqual(driver.runtime.result['victory'], True)

    @settings(max_examples=60, derandomize=True, deadline=None)
    @example(first_callback=True, first_grounded=True, first_height=15, last_callback=False)
    @example(first_callback=True, first_grounded=True, first_height=16, last_callback=True)
    @given(first_callback=st.booleans(), first_grounded=st.booleans(),
           first_height=st.integers(-30, 30), last_callback=st.booleans())
    def test_native_confirmation_requires_observed_grounded_same_floor_waypoints(
            self, first_callback, first_grounded, first_height, last_callback):
        driver, route, _ = self.native_fixture(first_callback=first_callback,
            first_grounded=first_grounded, first_height=first_height, last_callback=last_callback)
        if not first_callback or not first_grounded:
            with self.assertRaisesRegex(RuntimeError, '尚未确认经过'):
                self.navigate_fixture(driver, route)
            self.assertNotIn('navigation', driver.runtime.result)
        elif abs(first_height) > 15:
            with self.assertRaisesRegex(ValueError, '同层节点'):
                self.navigate_fixture(driver, route)
            self.assertNotIn('navigation', driver.runtime.result)
        else:
            result = self.navigate_fixture(driver, route)
            self.assertTrue(result['arrived'])
            self.assertEqual(route.confirmed_entry, 10)
            self.assertTrue(driver.runtime.result['victory'])
