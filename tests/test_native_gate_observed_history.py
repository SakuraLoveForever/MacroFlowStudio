"""Consume only this armed station's already-observed active-to-break history."""
from itertools import count
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution import zeustool_native_runner as runner
from macroflow.execution.ssjj_node_route import NodeRoute
from tests import test_native_gate_wait_combat as waiting
from tools import ssjj_challenge_battle as battle


class NativeGateObservedHistoryTests(TestCase):
    def setUp(self):
        self.driver = waiting.NativeGateWaitingTests().driver(0)
        self.current = None
        self.identity = 300
        self.position = (0, 0, 0)
        self.point = runner.NativePoint(self.position, 6)
        self.following = runner.NativePoint((1000, 0, 0))
        self.driver.session.player.side_effect = lambda: SimpleNamespace(position=self.position, on_ground=True)
        self.enterContext(patch.object(progress, 'read_challenge_message', side_effect=lambda reader: (100001, self.current)))
        self.enterContext(patch.object(runner, 'monotonic', side_effect=count(0, 30)))
        self.enterContext(patch.object(battle, '_session_checkpoint', return_value=False))
        self.aim = self.enterContext(patch.object(battle, '_aim'))

    def publish(self, kind, *, sample=True):
        self.identity += 1
        self.current = progress.ChallengeMessage(200, self.identity, kind, 1)
        if sample:
            return self.driver.progress.sample(self.driver.session.map_room)

    def arm_and_break(self):
        self.driver._arm_gate(self.point)
        self.publish(47)
        return self.publish(48)

    def run_gate(self):
        self.driver.gate(self.point, self.following, self.driver.runtime)

    def test_fresh_approach_active_and_break_complete_on_first_gate_sample(self):
        observation = self.arm_and_break()
        self.assertEqual((self.driver.barrier, observation.sequence, observation.door_state), (0, 2, 'broken'))
        with patch.object(self.driver.progress, 'begin_door', wraps=self.driver.progress.begin_door) as rearm:
            self.run_gate()
        rearm.assert_not_called()
        self.aim.assert_not_called()
        self.assertIsNone(self.driver.barrier)
        self.assertIsNone(self.driver._gate_station)

    def test_first_ordinary_checkpoint_can_observe_break_before_explicit_gate_sample(self):
        self.driver._arm_gate(self.point)
        self.publish(47)
        self.publish(48, sample=False)

        def checkpoint():
            self.driver.checkpoint(None)
            return False

        self.driver._check.side_effect = checkpoint
        self.run_gate()
        self.assertEqual(self.driver.progress._sequence, 2)
        self.aim.assert_not_called()

    def test_newer_wave_between_approach_active_and_break_preserves_history(self):
        self.driver._arm_gate(self.point)
        self.publish(47)
        self.publish(5)
        observation = self.publish(48)
        self.assertEqual((observation.sequence, observation.door_state), (3, 'broken'))
        self.run_gate()
        self.aim.assert_not_called()

    def test_stale_unpaired_inactive_and_rearmed_unknown_breaks_do_not_complete(self):
        for history in ('stale', 'unpaired', 'inactive', 'unknown'):
            with self.subTest(history=history):
                self.driver.progress = progress.ChallengeProgress(self.driver.session.reader, 100001, self.driver.session.map_room)
                self.driver.barrier = self.driver._gate_station = None
                self.current = None
                self.aim.reset_mock()
                if history == 'stale':
                    self.publish(48)
                self.driver._arm_gate(self.point)
                if history in ('inactive', 'unknown'):
                    self.publish(47)
                    if history == 'inactive':
                        self.publish(46)
                    else:
                        self.publish(5)
                        self.driver.barrier = self.driver.progress.begin_door(accept_current_active=False)
                if history != 'stale':
                    self.publish(48)
                with self.assertRaises(TimeoutError):
                    self.run_gate()
                self.aim.assert_not_called()
                self.assertNotEqual(self.driver.progress._door_state, 'broken')
                self.assertIsNotNone(self.driver.barrier)

    def test_another_station_or_room_cannot_consume_previous_confirmed_break(self):
        self.arm_and_break()
        self.point = runner.NativePoint((2000, 0, 0), 6)
        self.position = self.point.position
        with self.assertRaises(TimeoutError):
            self.run_gate()
        self.assertEqual(self.driver.barrier, 2)
        self.aim.assert_not_called()
        self.driver.session.map_room = (100001, 9, 8, 7, 6)
        with self.assertRaisesRegex(RuntimeError, '对局已变化'):
            self.run_gate()
        self.aim.assert_not_called()

    def test_stop_room_change_and_settlement_keep_explicit_outcomes(self):
        self.arm_and_break()
        self.driver._check.return_value = True
        with self.assertRaises(runner._PathChanged):
            self.run_gate()
        self.driver._check.return_value = False
        for error in (battle.ChallengeStopped('room changed'), battle.ChallengeBattleSettled('settled')):
            with self.subTest(error=type(error).__name__):
                self.driver.session.active.side_effect = error
                with self.assertRaises(type(error)) as caught:
                    self.run_gate()
                self.assertIs(caught.exception, error)
        self.aim.assert_not_called()

    def test_explicit_goal_consecutive_gates_arm_early_then_keep_mandatory_following(self):
        nodes = {i: (i * 1000, 0, 0) for i in range(5)}
        flags = (0, 6, 0, 6, 5)
        edges = [{'a': i, 'b': i + 1, 'dir': 1, 'cost': -1, 'act': flags[i] | flags[i + 1],
                  'source_point_flags': [flags[i], flags[i + 1]]} for i in range(4)]
        path = NodeRoute.source((nodes, edges), 4).plan(100001, nodes[0], nodes[4], Mock())
        walked, barriers = [], []

        def walk(points, *args, **options):
            walked.append(tuple(points))
            self.position = points[-1]
            if self.driver._gate_station is not None:
                self.assertEqual(self.driver._gate_station[1], points[-1], 'next gate must be armed before approach')
                barriers.append(self.driver.barrier)
                self.publish(47)
                self.publish(48)

        self.driver._walk_navigation_span = Mock(side_effect=walk)
        self.driver._walk_navigation_points(path, {}, 300, 8000, 'feet', 'astar')
        self.assertEqual(barriers, [0, 2])
        self.assertEqual(walked, [(nodes[0], nodes[1]), (nodes[1], nodes[2], nodes[3]), (nodes[3], nodes[4])])
        self.aim.assert_not_called()

    def test_literal_controller_consumes_approach_break_then_visits_following(self):
        visited, barriers = [], []
        runtime = runner.NativeAutorouteRuntime(self.driver, map_ids=(100001,))
        self.driver.runtime = runtime
        self.driver.checkpoint, self.driver.renew_manual, self.driver.combat_tick = Mock(), Mock(), Mock()
        self.driver.observe = Mock(side_effect=lambda: SimpleNamespace(settled=len(visited) == 6, victory=True))

        def visit(point, following, host):
            visited.append(point.position)
            self.position = point.position
            if point.is_gate:
                self.driver._arm_gate(point)
                barriers.append(self.driver.barrier)
                self.publish(47)
                self.publish(48)

        self.driver.visit = Mock(side_effect=visit)
        points = ((-1000, 0, 0, 0), (0, 0, 0, 6), (1000, 0, 0, 0),
                  (2000, 0, 0, 6), (3000, 0, 0, 0), (4000, 0, 0, 5))
        for point in points:
            runtime.path_add(*point)
        runtime.path_start()
        for _ in range(7):
            runtime.controller_tick()
        self.assertEqual(visited, [p[:3] for p in points])
        self.assertEqual(barriers, [0, 2])
        self.assertTrue(runtime.result['settled'])
        self.aim.assert_not_called()

    def test_timeout_never_reaches_custom_far_side_span(self):
        points = ((-1000, 0, 0), (0, 0, 0), (1000, 0, 0))
        from macroflow.execution.ssjj_navigation_planner import GraphPath
        path = GraphPath(points)
        path.gate_segments = ((1, 2),)
        walked = []

        def approach(span, *args, **kwargs):
            walked.append(tuple(span))
            self.position = span[-1]
            self.publish(48)

        self.driver._walk_navigation_span = Mock(side_effect=approach)
        with self.assertRaises(TimeoutError):
            self.driver._walk_navigation_points(path, {}, 300, 8000, 'feet', 'astar')
        self.assertEqual(walked, [points[:2]])
        self.aim.assert_not_called()
