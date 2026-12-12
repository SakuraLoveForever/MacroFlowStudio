from contextvars import Context
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.execution.navigation_minimap import (
    navigation_scope, navigation_snapshot, update_suspended_pose,
)
from macroflow.execution.ssjj_navigation import NavigationRouteDisplaced, Route, follow_navigation_route
from tests.test_ssjj_route_precision import InertialMovement
from tools import ssjj_challenge_battle as challenge


POINTS = ((0, 0, 0), (100, 0, 0), (200, 0, 0))
ROUTE = Route(47, list(POINTS))
PLAYER = SimpleNamespace(position=(10, 0, 0), yaw=15)
DEVIATED = SimpleNamespace(position=(35, 70, 0), yaw=60)


class NavigationMinimapTests(unittest.TestCase):
    def test_snapshot_tracks_route_next_node_and_actual_rejoin(self):
        with navigation_scope() as overlay:
            overlay.plan(ROUTE, None)
            overlay.track(PLAYER, 1, None)
            frame = navigation_snapshot()
            self.assertEqual(frame.points, POINTS)
            self.assertEqual((frame.position, frame.yaw, frame.next_index), (PLAYER.position, 15, 1))
            self.assertEqual(frame.leg, (PLAYER.position, POINTS[1]))

            with navigation_scope() as nested:
                self.assertIs(nested, overlay)
                connector = (145, 0, 0)
                overlay.track(DEVIATED, 1, (2, DEVIATED.position, connector))
                frame = navigation_snapshot()
                self.assertEqual(frame.phase, 'rejoining')
                self.assertEqual(frame.next_index, 2)
                self.assertEqual(frame.leg, (DEVIATED.position, connector, POINTS[2]))

            overlay.replanning(DEVIATED, 2)
            frame = navigation_snapshot()
            self.assertEqual(frame.phase, 'replanning')
            self.assertEqual(frame.points, POINTS)
            self.assertEqual(frame.position, DEVIATED.position)
            self.assertEqual(frame.leg, ())
            update_suspended_pose(PLAYER.position, PLAYER.yaw)
            self.assertEqual(navigation_snapshot().position, PLAYER.position)
            self.assertEqual(navigation_snapshot().next_index, 2)
        self.assertIsNone(navigation_snapshot())

    def test_outer_scope_keeps_failed_follower_visible_until_retry_finishes(self):
        reader = Mock()
        reader.game_window.return_value = 42

        def displaced(*args, overlay, **kwargs):
            overlay.track(DEVIATED, 1, None)
            raise NavigationRouteDisplaced('角色偏离导航路线', client_time=1)

        def arrived(*args, overlay, **kwargs):
            overlay.track(PLAYER, 1, None)
            return PLAYER

        with navigation_scope():
            with patch('macroflow.execution.ssjj_navigation.follow_route', side_effect=displaced):
                with self.assertRaises(NavigationRouteDisplaced):
                    follow_navigation_route(Mock(), ROUTE, reader=reader)
            self.assertEqual(navigation_snapshot().phase, 'replanning')
            self.assertEqual(navigation_snapshot().hwnd, 42)
            with patch('macroflow.execution.ssjj_navigation.follow_route', side_effect=arrived):
                self.assertIs(follow_navigation_route(Mock(), ROUTE, reader=reader), PLAYER)
            self.assertIsNone(navigation_snapshot())

    def test_real_follower_keeps_the_original_leg_for_a_clear_lookahead(self):
        route = Route(126002, [(0, 0, 0), (350, 0, 0), (660, 0, 0)])
        movement = InertialMovement()
        movement.position[:2] = (100, 38)
        movement.published.position = tuple(movement.position)
        movement._route_sensitivity = .2
        observed = []

        def observe(sample, index):
            observed.append(navigation_snapshot())
            return sample, index

        check = Mock(return_value=True)
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                follow_corners_in_motion=True, advance_past_corners=True, replan_on_displacement=True,
                check_rejoin=check, required_indices={1}, on_progress=observe,
            )

        check.assert_called_once_with((100, 38, 0), (200, 0, 0))
        first = observed[0]
        self.assertEqual(first.next_index, 1)
        self.assertEqual(first.leg, ((100, 38, 0), route.points[1]))
        self.assertTrue(all(frame.phase == 'following' for frame in observed))
        self.assertTrue(any(frame.next_index == 2 for frame in observed))
        self.assertIsNone(navigation_snapshot())

    def test_real_follower_keeps_the_remaining_detour_in_its_minimap_leg(self):
        route = Route(126002, [(0, 0, 0), (350, 0, 0), (660, 0, 0)])
        movement = InertialMovement()
        movement.position[:2] = (100, 75)
        movement.published.position = tuple(movement.position)
        movement._route_sensitivity = .2
        bends = ((140, 55, 0), (170, 30, 0))
        observed = []

        def observe(sample, index):
            observed.append(navigation_snapshot())
            return sample, index

        plan = Mock(side_effect=lambda start, end: [start, *bends, end])
        with patch('macroflow.execution.ssjj_navigation.time.monotonic', side_effect=lambda: movement.now):
            follow_navigation_route(
                movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                planar_arrival_algorithm='dijkstra', follow_corners_in_motion=True, advance_past_corners=True,
                replan_on_displacement=True, check_rejoin=lambda *_: False, required_indices={1},
                on_progress=observe, plan_rejoin=plan)

        start, endpoint = plan.call_args.args
        connectors = [frame for frame in observed if frame.phase == 'rejoining']
        self.assertEqual(connectors[0].leg, (start, *bends, endpoint, route.points[1]))
        progressed = next(frame for frame in connectors if frame.leg[1] == bends[1])
        self.assertNotEqual(progressed.position, start)
        self.assertEqual(progressed.leg, (progressed.position, bends[1], endpoint, route.points[1]))

    def test_real_follower_reports_a_failed_connector_at_the_deviation_position(self):
        route = Route(126002, [(0, 0, 0), (350, 0, 0), (660, 0, 0)])
        movement = InertialMovement()
        movement.position[:2] = (100, 75)
        movement.published.position = tuple(movement.position)
        movement.published.yaw = 35
        check = Mock(return_value=False)

        with navigation_scope(), patch('macroflow.execution.ssjj_navigation.time.monotonic',
                                       side_effect=lambda: movement.now):
            with self.assertRaises(NavigationRouteDisplaced):
                follow_navigation_route(
                    movement, route, reader=movement, full_turns=True, continuous_walk=True, planar_arrival=True,
                    replan_on_displacement=True, check_rejoin=check, required_indices={1},
                )
            check.assert_called_once()
            frame = navigation_snapshot()
            self.assertEqual((frame.phase, frame.leg), ('replanning', ()))
            self.assertEqual((frame.position, frame.yaw), ((100, 75, 0), 35))
            self.assertEqual(frame.points, tuple(route.points))

        self.assertIsNone(navigation_snapshot())

    def test_nearby_challenge_combat_pauses_and_updates_the_actual_pose(self):
        session = Mock(playback_player=None, deadline=monotonic() + 5)
        session.pve.SnapshotChanged = ValueError
        nearby = SimpleNamespace(identity=1, boss=False, feet=(31, 72, 0))
        views = []

        def aim_frame(*args, **kwargs):
            views.append(navigation_snapshot())
            if len(views) == 1:
                return 2, (32, 70, 40), (60, 0), (1, 1), [nearby], DEVIATED.position
            return 3, (12, 0, 40), (15, 0), (1, 1), [], PLAYER.position

        session.aim_frame.side_effect = aim_frame
        with navigation_scope() as overlay:
            overlay.plan(ROUTE, None)
            overlay.track(PLAYER, 1, None)
            with (patch.object(challenge, '_AimInputs'),
                  patch.object(challenge, 'aim_error', return_value=(0, 0)),
                  patch.object(challenge, 'sleep')):
                challenge._aim(session, engage_distance=100, aim_distance=100, after_tick=1)

            self.assertEqual((views[0].phase, views[0].leg), ('paused', ()))
            self.assertEqual((views[1].position, views[1].yaw), (DEVIATED.position, DEVIATED.yaw))
            frame = navigation_snapshot()
            self.assertEqual((frame.position, frame.yaw), (PLAYER.position, PLAYER.yaw))
            self.assertEqual((frame.points, frame.leg), (POINTS, ()))
            overlay.track(PLAYER, 1, None)
            frame = navigation_snapshot()
            self.assertEqual((frame.phase, frame.leg), ('following', (PLAYER.position, POINTS[1])))
        self.assertIsNone(navigation_snapshot())

    def test_pens_keep_distinct_styles_and_embedded_view_disables_focus(self):
        from PySide6.QtCore import Qt
        from inspect import getsource
        from macroflow.ui.qt.navigation_minimap import (
            AMBER, PLAN, NavigationMinimapPanel, _NavigationMapView, _cosmetic_pen,
        )

        route_pen = _cosmetic_pen(PLAN, 2.5)
        leg_pen = _cosmetic_pen(AMBER, 2.5, dashed=True)
        self.assertNotEqual(route_pen.color(), leg_pen.color())
        self.assertEqual(leg_pen.style(), Qt.DashLine)
        self.assertTrue(route_pen.isCosmetic() and leg_pen.isCosmetic())
        self.assertIn('setFocusPolicy(Qt.NoFocus)', getsource(NavigationMinimapPanel.__init__))
        self.assertIn('setInteractive(False)', getsource(_NavigationMapView.__init__))
        self.assertNotIn('WindowStaysOnTopHint', getsource(NavigationMinimapPanel))

    def test_closing_old_scope_does_not_clear_a_new_owner(self):
        with navigation_scope() as first:
            first.plan(ROUTE, None)
            first.track(PLAYER, 1, None)
            new_context = Context()
            manager = navigation_scope()
            second = new_context.run(manager.__enter__)
            second.plan(ROUTE, None)
            second.track(DEVIATED, 1, None)
        try:
            self.assertEqual(navigation_snapshot().position, DEVIATED.position)
        finally:
            new_context.run(manager.__exit__, None, None, None)
        self.assertIsNone(navigation_snapshot())

    def test_embedded_panel_reads_the_same_published_frame_without_a_window(self):
        from macroflow.ui.qt.navigation_minimap import NavigationMinimapPanel

        panel = SimpleNamespace(render=Mock())
        NavigationMinimapPanel.refresh(panel)
        panel.render.assert_called_once_with(None)
        with navigation_scope() as overlay:
            overlay.plan(ROUTE, None)
            overlay.track(PLAYER, 1, None)
            NavigationMinimapPanel.refresh(panel)
            panel.render.assert_called_with(navigation_snapshot())
            overlay.replanning(DEVIATED, 1)
            NavigationMinimapPanel.refresh(panel)
            panel.render.assert_called_with(navigation_snapshot())
        NavigationMinimapPanel.refresh(panel)
        panel.render.assert_called_with(None)
