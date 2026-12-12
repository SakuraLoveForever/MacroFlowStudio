import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import psutil

from macroflow.execution import ssjj_rift_navigation as navigation
from macroflow.execution.python_script import ScriptContext, _request
from macroflow.execution.ssjj_navigation import RouteBlocked, TurnFeedbackTimeout, WalkStalled


MAP = 126002
EXIT = (1500.0, 0.0, 0.0)


def pose(x=0.0, *, map_id=MAP, dead=False, client_time=0):
    return SimpleNamespace(map_id=map_id, position=(x, 0.0, 0.0), yaw=0.0, pitch=0.0,
                           dead=dead, on_ground=True, client_time=client_time)


class LocalPlanWorkerTests(unittest.TestCase):
    def setUp(self):
        scratch = navigation.BASE_DIR / '.tmp' / 'rift-nav-worker-tests'
        scratch.mkdir(parents=True, exist_ok=True)
        folder = Path(self.enterContext(TemporaryDirectory(dir=scratch)))
        script = folder / 'planner.py'
        script.write_text('''
import json, os, sys, time
for line in sys.stdin:
    message = json.loads(line)
    request = message['request']
    if request.get('stall'):
        time.sleep(60)
    target = request['exits'][0]
    reply_id = message['id'] - 1 if request.get('stale') else message['id']
    print(json.dumps({'id': reply_id, 'result': {'points': [request['start'], target],
                    'target': target, 'pid': os.getpid()}}), flush=True)
''', encoding='utf-8')
        self.worker = navigation._NavmeshWorker(sys.executable, script, folder / 'test.navmesh')
        self.addCleanup(self.worker.close)

    def test_prestarted_child_is_reused_and_keeps_each_pose_and_target(self):
        self.worker.start()
        prestarted_pid = self.worker.process.pid
        first = self.worker.request({'start': [1, 0, 0], 'exits': [[10, 0, 0]]}, Mock())
        second = self.worker.request({'start': [2, 0, 0], 'exits': [[20, 0, 0]]}, Mock())
        self.assertEqual((first['pid'], second['pid']), (prestarted_pid, prestarted_pid))
        self.assertEqual(second['points'], [[2, 0, 0], [20, 0, 0]])

    def test_cancellation_reaps_the_local_child(self):
        self.worker.request({'start': [1, 0, 0], 'exits': [[10, 0, 0]]}, Mock())
        process = self.worker.process
        checkpoint = Mock(side_effect=[None, InterruptedError('stopped')])
        with self.assertRaisesRegex(InterruptedError, 'stopped'):
            self.worker.request({'stall': True}, checkpoint)
        self.assertIsNotNone(process.poll())
        self.assertIsNone(self.worker.process)

    def test_timeout_reaps_child_and_allows_existing_navigation_retry(self):
        self.worker.request({'start': [1, 0, 0], 'exits': [[10, 0, 0]]}, Mock())
        expired = self.worker.process
        with patch.object(navigation, '_LOCAL_PLAN_TIMEOUT', .15), self.assertRaises(navigation.LocalPlanTimeout):
            self.worker.request({'stall': True}, Mock())
        self.assertIsNotNone(expired.poll())
        self.assertIsNone(self.worker.process)
        fresh = self.worker.request({'start': [2, 0, 0], 'exits': [[20, 0, 0]]}, Mock())
        self.assertNotEqual(fresh['pid'], expired.pid)

    def test_out_of_order_reply_is_discarded_and_child_reaped(self):
        self.worker.request({'start': [1, 0, 0], 'exits': [[10, 0, 0]]}, Mock())
        process = self.worker.process
        with self.assertRaisesRegex(RuntimeError, '无效响应'):
            self.worker.request({'start': [2, 0, 0], 'exits': [[20, 0, 0]], 'stale': True}, Mock())
        self.assertIsNotNone(process.poll())
        self.assertIsNone(self.worker.process)


class RiftNavigationTests(unittest.TestCase):
    def test_drive_starts_loading_the_map_before_waiting_for_exits(self):
        worker = Mock()
        ready = Mock()

        def poll(*_args, **_kwargs):
            worker.start.assert_called_once_with()
            worker.request.assert_not_called()
            ready.assert_called_once_with()
            return {'map_id': MAP, 'won': True}

        with (patch.object(navigation, '_NavmeshWorker', return_value=worker),
              patch.object(navigation, 'RouteContext', return_value=self.context),
              patch.object(navigation, 'navigate', side_effect=poll),
              patch.object(navigation.shutil, 'which', return_value='node'),
              patch.object(Path, 'is_file', return_value=True)):
            result = navigation._drive_rift(Mock(), self.reader, MAP, 30, ready, None, Mock())

        self.assertTrue(result['won'])
        worker.close.assert_called_once_with()

    def test_dragon_map_uses_only_its_own_extraction_marker_reader(self):
        dragon = 121103
        self.reader.snapshot_stable.return_value = pose(map_id=dragon)
        self.reader.map_id.return_value = dragon
        self.reader.read_dragon_rift_exits.return_value = dragon, (EXIT,)

        def finish(_route, _check):
            self.reader.read_rift_outcome.return_value = True

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            self.assertEqual(navigation.navigate(self.context, self.reader, self.planner, finish,
                                                 map_id=dragon, timeout_seconds=1),
                             {'map_id': dragon, 'won': True})
        self.reader.read_rift_exits.assert_not_called()
        self.reader.read_dragon_rift_exits.assert_called()

    def setUp(self):
        self.enterContext(patch.object(navigation, '_RiftCombat', return_value=Mock(fight=Mock(return_value=False))))
        class GameUnavailable(RuntimeError):
            pass

        class SnapshotChanged(RuntimeError):
            pass

        self.memory = SimpleNamespace(GameUnavailable=GameUnavailable, SnapshotChanged=SnapshotChanged)
        self.enterContext(patch.object(navigation, 'plugin', self.memory))
        self.reader = Mock()
        self.reader.map_id.return_value = MAP
        self.reader.snapshot_stable.return_value = pose()
        self.reader.read_rift_exits.return_value = (MAP, (EXIT,))
        self.reader.read_rift_outcome.return_value = None
        self.context = Mock()
        self.clock = 0.0
        self.context.wait.side_effect = self.advance_clock
        self.planner = Mock(side_effect=lambda start, exits: ([start, (750.0, 0.0, 0.0), EXIT], EXIT))

    def advance_clock(self, *, ms):
        self.clock += ms / 1000
        self.reader.snapshot_stable.return_value.client_time += ms

    def run_navigation(self, follow, *, timeout=1):
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            return navigation.navigate(self.context, self.reader, self.planner, follow,
                                       map_id=MAP, timeout_seconds=timeout)

    def wait_for_room_departure(self, state, *, map_id=MAP, timeout=1, read_generation=lambda: 0):
        self.reader.snapshot_stable.return_value.map_id = map_id
        self.reader.map_id.return_value = map_id
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock),
              patch.object(navigation, 'read_battle_state', side_effect=state)):
            return navigation._wait_for_room_departure(self.context, self.reader, map_id, self.clock + timeout,
                                                       read_generation=read_generation)

    def test_star_walker_waits_above_five_minutes_even_with_open_circle(self):
        result = self.wait_for_room_departure([(300.001, 2), (300.0, 2)])
        self.assertIsNone(result)
        self.assertEqual(self.clock, .25)

    def test_dragon_immediately_leaves_for_a_verified_open_circle(self):
        dragon = 121103
        self.reader.read_dragon_rift_exits.return_value = dragon, (EXIT,)
        self.assertIsNone(self.wait_for_room_departure(AssertionError('must not read roster first'), map_id=dragon))
        self.assertEqual(self.clock, 0)

    def test_both_chapters_prioritize_a_circle_when_only_self_remains(self):
        for map_id, markers in ((MAP, self.reader.read_rift_exits), (121103, self.reader.read_dragon_rift_exits)):
            with self.subTest(map_id=map_id):
                markers.side_effect = [(map_id, ()), (map_id, (EXIT,))]
                self.assertIsNone(self.wait_for_room_departure([(None, 1), (None, 1)], map_id=map_id))

    def test_verified_empty_circle_requires_two_fresh_eligible_samples(self):
        for map_id, markers, state in (
            (MAP, self.reader.read_rift_exits, [(300.0, None), (299.999, None)]),
            (121103, self.reader.read_dragon_rift_exits, [(None, 1), (None, 1)]),
        ):
            with self.subTest(map_id=map_id):
                before = self.clock
                markers.return_value = map_id, ()
                proof = self.wait_for_room_departure(state, map_id=map_id)
                self.assertIn('撤离点未开放', proof.reason)
                self.assertEqual(self.clock - before, .25)
                self.assertEqual(proof.observed_at, self.clock)

    def test_unknown_marker_or_changed_trigger_cannot_authorize_abandonment(self):
        self.reader.read_rift_exits.side_effect = [
            (MAP, ()), self.memory.SnapshotChanged('marker read changed'), (MAP, ()), (MAP, (EXIT,)),
        ]
        result = self.wait_for_room_departure([(None, 1), (None, 1), (300, 2), (300, 2)])
        self.assertIsNone(result)
        self.assertEqual(self.clock, .75)

    def test_frozen_frames_and_increased_countdown_cannot_authorize_abandonment(self):
        self.reader.read_rift_exits.return_value = MAP, ()
        self.context.wait.side_effect = lambda *, ms: setattr(self, 'clock', self.clock + ms / 1000)
        with self.assertRaisesRegex(RuntimeError, '超时'):
            self.wait_for_room_departure([(300, 2), (299, 2)], timeout=.5)
        self.context.wait.side_effect = self.advance_clock
        self.reader.read_rift_exits.side_effect = [(MAP, ()), (MAP, ()), (MAP, (EXIT,))]
        self.assertIsNone(self.wait_for_room_departure([(298, 2), (300, 2), (299, 2)]))
        self.assertEqual(self.clock, 1)

    def test_server_loss_takes_precedence_over_an_empty_circle(self):
        self.reader.read_rift_exits.return_value = MAP, ()
        self.reader.read_rift_outcome.side_effect = [None, None, False]
        with self.assertRaises(navigation.RiftBattleLost):
            self.wait_for_room_departure([(None, 1), (None, 1)])

    def test_verified_dead_self_still_leaves_an_empty_room_at_the_deadline(self):
        self.reader.snapshot_stable.return_value.dead = True
        self.reader.read_rift_exits.return_value = MAP, ()
        self.assertIn('撤离点未开放', self.wait_for_room_departure([(300.0, None), (299.999, None)]).reason)

    def test_pause_generation_cannot_combine_pre_pause_and_post_pause_evidence(self):
        self.reader.read_rift_exits.return_value = MAP, ()
        proof = self.wait_for_room_departure([(None, 1)] * 3, read_generation=lambda: 0 if self.clock == 0 else 2)
        self.assertEqual(proof.pause_generation, 2)
        self.assertEqual(proof.observed_at, .5)

    def test_route_recheck_leaves_when_the_circle_closes_after_mandatory_departure(self):
        self.reader.read_rift_exits.side_effect = [(MAP, (EXIT,))] + [(MAP, ())] * 4
        follow = Mock()
        with (patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock),
              patch.object(navigation, 'read_battle_state', return_value=(299.9, None))):
            result = navigation.navigate(self.context, self.reader, self.planner, follow,
                                         map_id=MAP, timeout_seconds=1,
                                         await_departure=lambda context, reader, map_id, deadline, **_options:
                                         navigation._wait_for_room_departure(context, reader, map_id, deadline,
                                                                             read_generation=lambda: 0,
                                                                             authorized=True))
        self.assertIn('撤离点未开放', result['departure'].reason)
        self.planner.assert_called_once()
        follow.assert_not_called()

    def test_waits_without_movement_and_plans_from_position_when_circle_appears(self):
        def publish_on_third_read():
            if self.reader.read_rift_exits.call_count < 3:
                self.planner.assert_not_called()
                return MAP, ()
            self.reader.snapshot_stable.return_value = pose(180.0)
            return MAP, (EXIT,)

        def finish(route, check):
            self.assertEqual(route.points[0], pose(180.0).position)
            self.assertGreater(len(route.points), 2)
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        self.reader.read_rift_exits.side_effect = publish_on_third_read
        self.assertTrue(self.run_navigation(finish)['won'])
        self.assertEqual(self.clock, .5)
        self.planner.assert_called_once_with(pose(180.0).position, (EXIT,))

    def test_no_circle_times_out_without_planning_or_walking(self):
        self.reader.read_rift_exits.return_value = (MAP, ())
        follow = Mock()
        with self.assertRaisesRegex(RuntimeError, '结算圈'):
            self.run_navigation(follow, timeout=.5)
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_recovers_a_transient_circle_read_without_reopening(self):
        self.reader.read_rift_exits.side_effect = [
            self.memory.GameUnavailable('无效的游戏内存范围'), (MAP, (EXIT,)), (MAP, (EXIT,)),
        ]

        def finish(_route, _check):
            self.reader.read_rift_outcome.return_value = True

        self.assertTrue(self.run_navigation(finish)['won'])
        self.planner.assert_called_once()

    def test_persistent_circle_read_failure_reaches_outer_recovery(self):
        error = self.memory.GameUnavailable('无效的游戏内存范围')
        self.reader.read_rift_exits.side_effect = error
        follow = Mock()
        with self.assertRaises(self.memory.GameUnavailable) as caught:
            self.run_navigation(follow)
        self.assertIs(caught.exception, error)
        self.assertEqual(self.reader.read_rift_exits.call_count, 3)
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_busy_scene_keeps_waiting_for_a_consistent_circle_snapshot(self):
        error = self.memory.SnapshotChanged('sceneObject 实体集合在读取时发生变化，请重新采样')
        self.reader.read_rift_exits.side_effect = [error] * 7 + [(MAP, (EXIT,))] * 2

        def finish(_route, _check):
            self.reader.read_rift_outcome.return_value = True

        self.assertTrue(self.run_navigation(finish, timeout=3)['won'])
        self.assertEqual(self.reader.read_rift_exits.call_count, 9)
        self.planner.assert_called_once()
        self.assertAlmostEqual(self.clock, 1.75)

    def test_busy_scene_does_not_allow_walking_after_map_change(self):
        self.reader.read_rift_exits.side_effect = self.memory.SnapshotChanged('场景正在变化')
        self.reader.snapshot_stable.side_effect = [pose(), pose(map_id=126003)]
        follow = Mock()

        with self.assertRaisesRegex(RuntimeError, '地图已变化'):
            self.run_navigation(follow)

        self.reader.read_rift_exits.assert_called_once()
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_marker_churn_keeps_the_live_reader_until_an_exit_can_be_verified(self):
        error = self.memory.SnapshotChanged('场景正在变化')
        self.reader.read_rift_exits.side_effect = [error] * 24 + [(MAP, (EXIT,))] * 2

        def finish(_route, _check):
            self.reader.read_rift_outcome.return_value = True

        follow = Mock(side_effect=finish)
        self.assertTrue(self.run_navigation(follow, timeout=10)['won'])
        self.assertAlmostEqual(self.clock, 6)
        self.context.log.assert_any_call('读取撤离点：场景正在变化，等待一致的撤离点坐标（已等 2.0 秒）')
        self.planner.assert_called_once()
        follow.assert_called_once()

    def test_persistent_marker_churn_respects_the_round_deadline(self):
        self.reader.read_rift_exits.side_effect = self.memory.SnapshotChanged('场景正在变化')
        follow = Mock()

        with self.assertRaisesRegex(RuntimeError, '结算圈超时'):
            self.run_navigation(follow, timeout=6)

        self.assertAlmostEqual(self.clock, 6)
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_settlement_can_confirm_victory_after_the_character_is_removed(self):
        def finish(_route, _check):
            self.reader.snapshot_stable.side_effect = RuntimeError('本人角色状态尚未就绪')
            self.reader.read_rift_outcome.side_effect = [
                self.memory.GameUnavailable('无效的游戏内存范围'), None, True,
            ]

        self.assertTrue(self.run_navigation(finish)['won'])

    def test_settlement_detects_a_map_change_before_a_result(self):
        def finish(_route, _check):
            self.reader.map_id.return_value = 126003

        with self.assertRaisesRegex(RuntimeError, '地图已变化'):
            self.run_navigation(finish)
        self.planner.assert_called_once()

    def test_stop_or_new_map_during_wait_prevents_movement(self):
        from macroflow.execution.player.control import PlaybackStopped

        self.reader.read_rift_exits.return_value = (MAP, ())
        follow = Mock()
        self.context.wait.side_effect = PlaybackStopped
        with self.assertRaises(PlaybackStopped):
            self.run_navigation(follow)
        self.context.wait.side_effect = self.advance_clock
        self.reader.snapshot_stable.side_effect = [pose(), pose(map_id=126003)]
        with self.assertRaisesRegex(Exception, '地图'):
            self.run_navigation(follow)
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_replans_after_block_from_new_position_and_releases_input(self):
        follow = Mock()

        def first_attempt(route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = pose(420.0)
                raise RouteBlocked('test blocked')
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        follow.side_effect = first_attempt
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0] for call in self.planner.call_args_list],
                         [pose().position, pose(420.0).position])
        self.context.release.assert_called()

    def test_confirmed_stall_excludes_the_directed_leg_from_the_next_planner_request(self):
        blocked_walks = []
        worker = Mock()
        worker.request.side_effect = [
            {'points': [pose().position, (500, 0, 0), (1000, 0, 0), EXIT], 'target': EXIT},
            {'points': [pose(30).position, (500, 200, 0), (1000, 200, 0), EXIT], 'target': EXIT},
        ]

        def plan(start, exits):
            return navigation.plan_path('node', 'query', 'mesh', start, exits, checkpoint=self.context.checkpoint,
                                        worker=worker, blocked_walks=blocked_walks)

        segment = (pose(30).position, (500, 0, 0))

        def steer(route, _check):
            if worker.request.call_count == 1:
                self.reader.snapshot_stable.return_value = pose(30)
                raise WalkStalled('confirmed stall', *segment)
            self.assertEqual(route.points[1], (500, 200, 0))
            self.reader.read_rift_outcome.return_value = True

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            self.assertTrue(navigation.navigate(self.context, self.reader, plan, steer,
                                                map_id=MAP, timeout_seconds=10, blocked_walks=blocked_walks)['won'])
        first, second = [call.args[0] for call in worker.request.call_args_list]
        self.assertNotIn('blockedWalk', first)
        self.assertEqual(second['blockedWalk'], (segment,))

    def test_replans_more_than_three_times_for_movement_and_query_failures(self):
        plan = self.planner.side_effect

        def query(start, exits):
            if self.planner.call_count <= 2:
                raise RouteBlocked('本地导航计算超时')
            return plan(start, exits)

        follow = Mock()

        def steer(_route, _check):
            if follow.call_count <= 2:
                raise RouteBlocked('偏离路线')
            self.reader.read_rift_outcome.return_value = True

        self.planner.side_effect = query
        follow.side_effect = steer
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual(self.planner.call_count, 5)
        self.assertEqual(self.context.release.call_count, 4)

    def test_stationary_unreachable_exit_retries_three_times_then_reports_the_height_difference(self):
        self.reader.snapshot_stable.return_value.position = (-2510.90625, -421.703125, 3665.359375)
        self.reader.read_rift_exits.return_value = MAP, ((-2150, -1358, 871.5),)
        self.planner.side_effect = navigation.NoCompleteRoute('没有通往当前撤离点的完整路径')
        follow = Mock()

        with self.assertRaisesRegex(RuntimeError, '连续 3 次.*高度差.*2794'):
            self.run_navigation(follow)

        self.assertEqual(self.planner.call_count, 3)
        self.assertEqual(self.context.release.call_count, 3)
        self.assertFalse(any('等位置稳定' in call.args[0] for call in self.context.log.call_args_list))
        follow.assert_not_called()

    def test_unsafe_stationary_start_stops_replanning_and_reports_the_actual_coordinate(self):
        position = (-1999.99, -392.48, 3718.05)
        self.reader.snapshot_stable.return_value.position = position
        self.planner.side_effect = navigation.OffMeshStart('角色起点不在当前楼层的可走区域内')
        follow = Mock()
        diagnostic = navigation._RiftFailureContext()

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            with self.assertRaisesRegex(RuntimeError, r'连续 3 次.*-1999\.99.*同层接入'):
                navigation.navigate(self.context, self.reader, self.planner, follow, map_id=MAP,
                                    timeout_seconds=1, diagnostic=diagnostic)

        self.assertEqual(self.planner.call_count, 3)
        self.assertEqual(diagnostic.sample.position, position)
        self.assertEqual(diagnostic.phase, '规划路线')
        self.assertEqual(diagnostic.target, EXIT)
        self.assertEqual(diagnostic.plans, 3)
        follow.assert_not_called()

    def test_stationary_local_plan_timeouts_stop_after_three_attempts(self):
        follow = Mock()

        def communicate(_request=None, *, timeout=None):
            if timeout is None:
                return '', ''
            self.clock += 8.1
            raise subprocess.TimeoutExpired('node', timeout)

        def plan(start, exits):
            return navigation.plan_path('node', Path('query.mjs'), Path('map.navmesh'),
                                        start, exits, checkpoint=self.context.checkpoint)

        self.planner.side_effect = plan
        with patch.object(navigation.subprocess, 'Popen') as popen:
            process = popen.return_value.__enter__.return_value
            process.poll.return_value = None
            process.communicate.side_effect = communicate
            with self.assertRaisesRegex(RuntimeError, '连续 3 次本地导航计算超时'):
                self.run_navigation(follow, timeout=25)

        self.assertEqual(self.planner.call_count, 3)
        self.assertEqual(process.kill.call_count, 3)
        follow.assert_not_called()

    def test_no_route_does_not_count_as_a_local_plan_timeout(self):
        self.planner.side_effect = [
            navigation.NoCompleteRoute('没有通往当前撤离点的完整路径'),
            *[navigation.LocalPlanTimeout('本地导航计算超时') for _ in range(3)],
        ]
        follow = Mock()

        with self.assertRaisesRegex(RuntimeError, '连续 3 次本地导航计算超时'):
            self.run_navigation(follow)

        self.assertEqual(self.planner.call_count, 4)
        follow.assert_not_called()

    def test_cross_level_route_replans_from_the_actual_grounded_landing(self):
        high = (0.0, 0.0, 500.0)
        landed = (290.0, 8.0, 0.0)
        self.reader.snapshot_stable.return_value.position = high
        walk = self.planner.side_effect
        self.planner.side_effect = [navigation.NoCompleteRoute('没有步行路线'), walk(landed, (EXIT,))]
        transition = navigation.DropTransition('drop', (120.0, 0.0, 500.0),
                                               (260.0, 0.0, 500.0), (260.0, 0.0, 0.0))
        find_drop = Mock(return_value=([high, (90.0, 0.0, 500.0)], EXIT, transition))

        def cross(route, link, check):
            self.assertEqual(route.points[-1], (90.0, 0.0, 500.0))
            self.assertEqual(link, transition)
            check(self.reader.snapshot_stable.return_value, 1)
            self.reader.snapshot_stable.return_value.position = landed

        def finish(route, _check):
            self.assertEqual(route.points[0], landed)
            self.reader.read_rift_outcome.return_value = True

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            result = navigation.navigate(self.context, self.reader, self.planner, finish, map_id=MAP,
                                         timeout_seconds=1, find_drop=find_drop, cross=cross)

        self.assertTrue(result['won'])
        find_drop.assert_called_once_with(high, (EXIT,), ())
        self.assertEqual([call.args[0] for call in self.planner.call_args_list], [high, landed])

    def test_approach_failure_does_not_exclude_a_drop_until_crossing_fails(self):
        high = (0.0, 0.0, 500.0)
        landed = (290.0, 8.0, 0.0)
        transition = navigation.DropTransition('drop', (120.0, 0.0, 500.0),
                                               (260.0, 0.0, 500.0), (260.0, 0.0, 0.0))
        self.reader.snapshot_stable.return_value.position = high
        landing_route = self.planner.side_effect(landed, (EXIT,))
        self.planner.side_effect = [navigation.NoCompleteRoute('没有步行路线') for _ in range(3)] + [landing_route]
        find_drop = Mock(return_value=([high, transition.launch], EXIT, transition))

        def cross(_route, link, check):
            if find_drop.call_count == 1:
                raise RouteBlocked('走向跨层入口时偏离导航通路')
            if find_drop.call_count == 2:
                launch = pose(120.0)
                launch.position = transition.launch
                overshot = pose(300.0, client_time=10)
                overshot.position = (300.0, 0.0, 500.0)
                with patch.object(self.reader, 'snapshot_stable', side_effect=[launch, overshot]):
                    navigation._traverse_drop(self.context, self.reader, MAP, link, check)
            self.reader.snapshot_stable.return_value.position = landed

        def finish(_route, _check):
            self.reader.read_rift_outcome.return_value = True

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            result = navigation.navigate(self.context, self.reader, self.planner, finish, map_id=MAP,
                                         timeout_seconds=1, find_drop=find_drop, cross=cross)

        self.assertTrue(result['won'])
        self.context.move.assert_called_once_with(forward=True)
        self.assertEqual([call.args[2] for call in find_drop.call_args_list], [(), (), (transition,)])

    def test_jump_runs_up_then_brakes_in_air_and_releases_input_at_landing(self):
        transition = navigation.DropTransition('jump', (100.0, 0.0, 500.0),
                                               (240.0, 0.0, 500.0), (300.0, 0.0, 0.0),
                                               500, 20, 2000)

        def frame(tick, x, z, grounded):
            sample = pose(x, client_time=tick)
            sample.position = (x, 0.0, z)
            sample.on_ground = grounded
            return sample

        self.reader.snapshot_stable.side_effect = [
            frame(0, 0, 500, True), frame(160, 80, 500, True), frame(196, 98, 500, True),
            frame(240, 120, 530, False), frame(484, 242, 520, False),
            frame(670, 295, 400, False), frame(900, 298, 0, True),
        ]
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            navigation._traverse_drop(self.context, self.reader, MAP, transition, Mock())

        moves = [call.kwargs for call in self.context.move.call_args_list]
        self.assertEqual([i for i, move in enumerate(moves) if move.get('jump')], [2])
        self.assertTrue(any(move.get('backward') for move in moves[3:]))
        self.context.release.assert_called_once_with()

    def test_verified_walk_off_rechecks_health_before_moving(self):
        transition = navigation._drop_transition({
            'kind': 'drop', 'launch': [-1961, -374, 3710], 'crossing': [-2106, -374, 3710],
            'landing': [-2146, -374, 841], 'speed': 651, 'speedTolerance': 20,
            'acceleration': 6510, 'verifiedWalk': True, 'dropCount': 1,
        })
        self.reader.snapshot_stable.return_value = pose(map_id=126005)
        self.reader.snapshot_stable.return_value.details = SimpleNamespace(hp=160)

        with self.assertRaisesRegex(RouteBlocked, '血量'):
            navigation._traverse_drop(self.context, self.reader, 126005, transition, Mock())

        self.context.move.assert_not_called()
        self.context.release.assert_called_once_with()

    def test_verified_walk_off_does_not_count_an_upper_rim_step_as_landing(self):
        transition = navigation.DropTransition('drop', (0, 0, 3710), (145, 0, 3710),
                                               (185, 0, 841), 651, 20, 6510, verified_walk=True)
        upper = pose(map_id=126005)
        upper.position = (0, 0, 3710)
        upper.details = SimpleNamespace(hp=2270026)
        rim = pose(180, map_id=126005, client_time=300)
        rim.position = (180, 0, 3665)
        self.reader.snapshot_stable.side_effect = [upper, upper, rim]

        with self.assertRaisesRegex(RouteBlocked, '未到达下层'):
            navigation._traverse_drop(self.context, self.reader, 126005, transition, Mock())

        self.context.release.assert_called_once_with()

    def test_changed_position_or_exit_gets_a_new_attempt_after_an_unreachable_exit(self):
        for change in ('position', 'exit'):
            with self.subTest(change=change):
                self.planner.reset_mock()
                self.reader.snapshot_stable.return_value = pose()
                self.reader.read_rift_exits.return_value = MAP, (EXIT,)
                self.reader.read_rift_outcome.return_value = None

                def plan(start, exits):
                    attempt = self.planner.call_count
                    if attempt < 5:
                        if attempt == 2 and change == 'position':
                            self.reader.snapshot_stable.return_value = pose(40)
                        if attempt == 2 and change == 'exit':
                            self.reader.read_rift_exits.return_value = MAP, ((1400.0, 0.0, 0.0),)
                        raise navigation.NoCompleteRoute('没有通往当前撤离点的完整路径')
                    return [start, (750.0, 0.0, 0.0), exits[0]], exits[0]

                self.planner.side_effect = plan

                def finish(_route, _check):
                    self.reader.read_rift_outcome.return_value = True

                self.assertTrue(self.run_navigation(finish)['won'])
                self.assertEqual(self.planner.call_count, 5)

    def test_replans_when_arrival_does_not_settle_and_time_remains(self):
        follow = Mock()

        def steer(_route, _check):
            if follow.call_count == 2:
                self.reader.read_rift_outcome.return_value = True

        follow.side_effect = steer
        with patch.object(navigation, 'SETTLEMENT_SECONDS', .25):
            self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual(follow.call_count, 2)
        self.assertGreaterEqual(self.clock, .25)

    def test_turn_feedback_retries_do_not_consume_the_geometry_attempts(self):
        follow = Mock()

        def steer(route, check):
            if follow.call_count <= 4:
                self.reader.snapshot_stable.return_value = pose(follow.call_count * 100.0)
                raise TurnFeedbackTimeout('鼠标转向暂未响应')
            if follow.call_count == 5:
                raise RouteBlocked('偏离路线')
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        follow.side_effect = steer
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0][0] for call in self.planner.call_args_list], [0, 100, 200, 300, 400, 400])
        self.assertEqual(self.context.release.call_count, 5)

    def test_turn_feedback_waits_for_fresh_stable_yaw_before_retrying(self):
        follow = Mock()

        def steer(route, check):
            if follow.call_count == 1:
                raise TurnFeedbackTimeout('鼠标转向响应持续变化')
            self.assertGreaterEqual(self.clock, .4 - 1e-8)
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        def wait(*, ms):
            self.clock += ms / 1000
            tick = int(round(self.clock * 1000)) // 100
            frame = pose(400.0, client_time=tick)
            frame.yaw = (0, 15, 20)[min(tick, 2)]
            self.reader.snapshot_stable.return_value = frame

        follow.side_effect = steer
        self.context.wait.side_effect = wait
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0][0] for call in self.planner.call_args_list], [0, 400])

    def test_stationary_turn_retry_reuses_the_verified_route_once(self):
        attempted_routes = []
        planned = self.planner.side_effect

        def plan(start, exits):
            self.clock += .2
            return planned(start, exits)

        def steer(route, check):
            attempted_routes.append(route)
            if len(attempted_routes) <= 2:
                raise TurnFeedbackTimeout('鼠标朝向校准未读到朝向变化')
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        self.planner.side_effect = plan
        self.assertTrue(self.run_navigation(steer)['won'])
        self.assertEqual(self.planner.call_count, 2)
        self.assertIs(attempted_routes[0], attempted_routes[1])
        self.assertIsNot(attempted_routes[1], attempted_routes[2])
        self.assertLess(self.clock, .6)

    def test_turn_retry_does_not_reuse_after_observed_movement_or_changed_exits(self):
        for changed in ('movement', 'exits'):
            with self.subTest(changed=changed):
                self.clock = 0.0
                self.planner.reset_mock()
                self.reader.snapshot_stable.return_value = pose()
                self.reader.read_rift_outcome.return_value = None
                self.reader.read_rift_exits.return_value = MAP, (EXIT,)
                follow = Mock()

                def steer(route, check):
                    if follow.call_count == 1:
                        if changed == 'movement':
                            check(pose(100.0), 1)
                        else:
                            self.reader.read_rift_exits.return_value = MAP, (EXIT, (1600, 0, 0))
                        raise TurnFeedbackTimeout('鼠标转向响应持续变化')
                    self.reader.read_rift_outcome.return_value = True
                    check(pose(1500.0), len(route.points) - 1)

                follow.side_effect = steer
                self.assertTrue(self.run_navigation(follow)['won'])
                self.assertEqual(self.planner.call_count, 2)

    def test_turn_retry_checks_live_drop_physics_again(self):
        self.planner.side_effect = navigation.NoCompleteRoute('没有步行路线')
        start = (0.0, 0.0, 500.0)
        self.reader.snapshot_stable.return_value.position = start
        transition = navigation.DropTransition('drop', (120.0, 0.0, 500.0),
                                               (260.0, 0.0, 500.0), (260.0, 0.0, 0.0))
        find_drop = Mock(return_value=([start, transition.launch], EXIT, transition))
        cross = Mock()

        def attempt(_route, _transition, check):
            if cross.call_count == 1:
                raise TurnFeedbackTimeout('跨层入口转向未响应')
            self.reader.read_rift_outcome.return_value = True
            check(self.reader.snapshot_stable.return_value, 0)

        cross.side_effect = attempt
        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            result = navigation.navigate(self.context, self.reader, self.planner, Mock(), map_id=MAP,
                                         timeout_seconds=1, find_drop=find_drop, cross=cross)

        self.assertTrue(result['won'])
        self.assertEqual(find_drop.call_count, 2)

    def test_turn_recovery_rechecks_yaw_after_planning_before_moving(self):
        follow = Mock()
        replanned_at = None

        def plan(start, exits):
            nonlocal replanned_at
            if self.planner.call_count == 2:
                self.reader.snapshot_stable.return_value.yaw = 15.0
                replanned_at = self.clock
            return [start, (750.0, 0.0, 0.0), EXIT], EXIT

        def steer(route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = pose(40.0)
                raise TurnFeedbackTimeout('鼠标转向响应持续变化')
            self.assertGreaterEqual(self.clock - replanned_at, .05 - 1e-8)
            self.assertEqual(self.planner.call_count, 2)
            self.reader.read_rift_outcome.return_value = True
            check(pose(1500.0), len(route.points) - 1)

        self.planner.side_effect = plan
        follow.side_effect = steer
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual(follow.call_count, 2)

    def test_persistent_turn_failures_end_at_the_existing_deadline(self):
        follow = Mock(side_effect=TurnFeedbackTimeout('鼠标转向暂未响应'))
        with self.assertRaisesRegex(RuntimeError, '转向重试超时'):
            self.run_navigation(follow, timeout=.35)
        self.assertGreater(follow.call_count, 3)
        self.assertEqual(self.context.release.call_count, follow.call_count)
        self.assertAlmostEqual(self.clock, .35)

    def test_stopping_during_turn_recovery_does_not_retry_input(self):
        from macroflow.execution.player.control import PlaybackStopped

        follow = Mock(side_effect=TurnFeedbackTimeout('鼠标转向暂未响应'))
        self.context.wait.side_effect = PlaybackStopped
        with self.assertRaises(PlaybackStopped):
            self.run_navigation(follow)
        follow.assert_called_once()
        self.context.release.assert_called_once_with()

    def test_passes_collinear_portals_and_rejoins_at_first_sharp_turn(self):
        points = [(1815.81, 1580.38, 100), (1280.56, 1606.84, 100),
                  (1129.16, 1614.32, 100), (1109.82, 1615.28, 100),
                  (1073.18, 1617.09, 100), (1028.18, 1617.09, 130),
                  (998.18, 1587.09, 140)]
        target = points[-1]
        self.reader.snapshot_stable.return_value.position = points[0]
        self.reader.read_rift_exits.return_value = (MAP, (target,))
        self.planner.side_effect = None
        self.planner.return_value = (points, target)

        def finish(route, check):
            current = pose()
            current.position = (1012.1875, 1622.8125, 136.875)
            self.assertEqual(check(current, 1), (current, 5))
            current.position = (988.0, 1440.0, 135.0)
            with self.assertRaisesRegex(RouteBlocked, '偏离导航通路'):
                check(current, 5)
            self.reader.read_rift_outcome.return_value = True

        self.assertTrue(self.run_navigation(finish)['won'])
        self.planner.assert_called_once()

    def test_does_not_join_a_forward_segment_on_another_floor(self):
        points = [(0, 0, 0), (100, 0, 0), (150, 0, 45), (250, 0, 45)]
        with self.assertRaisesRegex(RouteBlocked, '偏离导航通路') as error:
            navigation._corridor_waypoint(points, 1, (190, 0, 0), grounded=True)
        self.assertNotIsInstance(error.exception, navigation.GroundedCorridorDeviation)

    def test_straight_overshoot_stays_on_the_corner_for_reverse_correction(self):
        points = [(4659.09, 6425.52, 105.69), (4658.45, 6852.09, 105),
                  (4658.31, 6942.09, 105), (4658.18, 7032.09, 105),
                  (4628.18, 7062.09, 105), (4523.18, 7167.09, 105)]
        self.assertEqual(navigation._corridor_waypoint(points, 1, (4658.22, 7112.98, 101.58)), 3)
        for position in [(4718.22, 7112.98, 101.58), (4658.22, 7112.98, 60), (4658.22, 7240, 101.58)]:
            with self.subTest(position=position), self.assertRaisesRegex(RouteBlocked, '偏离导航通路'):
                navigation._corridor_waypoint(points, 1, position)

    def test_replans_quickly_from_a_fresh_grounded_position_after_motion_slows(self):
        follow = Mock()

        def steer(route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = pose(400.0)
                raise RouteBlocked('test blocked')
            self.reader.read_rift_outcome.return_value = True

        def wait(*, ms):
            self.clock += ms / 1000
            tick = int(round(self.clock * 1000)) // 100
            if tick == 1:
                self.reader.snapshot_stable.return_value = pose(420.0, client_time=100)
            elif tick == 2:
                self.reader.snapshot_stable.return_value = pose(424.0, client_time=200)

        follow.side_effect = steer
        self.context.wait.side_effect = wait
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0] for call in self.planner.call_args_list],
                         [pose().position, pose(424.0).position])
        self.assertAlmostEqual(self.clock, .2)
        self.context.brake.assert_not_called()

    def test_grounded_corridor_deviation_replans_immediately_from_a_fresh_pose(self):
        displaced = pose(250.0, client_time=100)
        displaced.position = (250.0, 84.2, 0.0)
        fresh = pose(265.0, client_time=110)
        fresh.position = (265.0, 85.0, 0.0)

        def steer(_route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = fresh
                check(displaced, 1)
            else:
                self.reader.read_rift_outcome.return_value = True

        follow = Mock(side_effect=steer)
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0] for call in self.planner.call_args_list], [pose().position, fresh.position])
        self.context.wait.assert_not_called()
        self.context.release.assert_called_once_with()
        self.assertTrue(any('立即' in call.args[0] and '偏差 84.2' in call.args[0]
                            for call in self.context.log.call_args_list))

    def test_immediate_corridor_replan_waits_if_position_moves_while_planning(self):
        displaced = pose(250.0, client_time=100)
        displaced.position = (250.0, 84.2, 0.0)
        drifted = pose(300.0, client_time=110)
        drifted.position = (300.0, 84.2, 0.0)
        plan = self.planner.side_effect

        def plan_with_drift(start, exits):
            if self.planner.call_count == 2:
                self.context.wait.assert_not_called()
                self.reader.snapshot_stable.return_value = drifted
            return plan(start, exits)

        def steer(route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = displaced
                check(displaced, 1)
            else:
                self.assertEqual(route.points[0], drifted.position)
                self.reader.read_rift_outcome.return_value = True

        self.planner.side_effect = plan_with_drift
        follow = Mock(side_effect=steer)
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual([call.args[0] for call in self.planner.call_args_list],
                         [pose().position, displaced.position, drifted.position])
        self.assertEqual(follow.call_count, 2)
        self.context.wait.assert_called_once_with(ms=navigation.REPLAN_POLL_MS)

    def test_immediate_corridor_replan_does_not_wait_for_a_second_marker_scan_before_planning(self):
        displaced = pose(250.0, client_time=100)
        displaced.position = (250.0, 106.8, 0.0)
        new_exit = (1600.0, 0.0, 0.0)
        self.planner.side_effect = lambda start, exits: ([start, (750.0, 0.0, 0.0), exits[0]], exits[0])

        def read_exits():
            if follow.call_count == 0:
                return MAP, (EXIT,)
            self.assertGreaterEqual(self.planner.call_count, 2)
            if self.clock < 2.5:
                raise self.memory.SnapshotChanged('场景正在变化')
            return MAP, (new_exit,)

        def steer(route, check):
            if follow.call_count == 1:
                self.reader.snapshot_stable.return_value = displaced
                check(displaced, 1)
            self.assertEqual(route.points[-1], new_exit)
            self.reader.read_rift_outcome.return_value = True

        self.reader.read_rift_exits.side_effect = read_exits
        follow = Mock(side_effect=steer)
        self.assertTrue(self.run_navigation(follow, timeout=10)['won'])
        self.assertEqual(follow.call_count, 2)
        self.assertEqual(self.planner.call_args_list[1].args, (displaced.position, (EXIT,)))
        self.assertEqual(self.planner.call_args.args, (displaced.position, (new_exit,)))
        self.context.log.assert_any_call('复核撤离点：场景正在变化，等待一致的撤离点坐标（已等 2.0 秒）')

    def test_replans_if_the_circle_changes_before_any_input(self):
        new_exit = (1600.0, 0.0, 0.0)
        self.reader.read_rift_exits.side_effect = lambda: (
            MAP, (EXIT if self.reader.read_rift_exits.call_count == 1 else new_exit,))
        self.planner.side_effect = lambda start, exits: ([start, (750.0, 0.0, 0.0), exits[0]], exits[0])

        def finish(route, check):
            self.assertEqual(route.points[-1], new_exit)
            self.reader.read_rift_outcome.return_value = True
            check(pose(1600.0), len(route.points) - 1)

        follow = Mock(side_effect=finish)
        self.assertTrue(self.run_navigation(follow)['won'])
        self.assertEqual(self.planner.call_count, 2)
        follow.assert_called_once()

    def test_arrival_alone_is_not_settlement(self):
        with self.assertRaisesRegex(RuntimeError, '胜利'):
            self.run_navigation(Mock())

    def test_only_the_result_read_after_arrival_holds_the_room(self):
        waits = []

        def arrive(_route, _check):
            self.assertEqual(waits, [])
            self.reader.read_rift_outcome.return_value = True

        with patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock):
            result = navigation.navigate(self.context, self.reader, self.planner, arrive, map_id=MAP,
                                         timeout_seconds=30, on_result_wait=waits.append)
        self.assertTrue(result['won'])
        self.assertEqual(waits, [True, False])

    def test_dead_actor_before_extraction_is_an_unreachable_round(self):
        self.reader.snapshot_stable.return_value = pose(dead=True)
        follow = Mock()
        with self.assertRaisesRegex(navigation.NoCompleteRoute, '角色已死亡'):
            self.run_navigation(follow)
        self.context.release.assert_called_once_with()
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_own_result_can_arrive_with_the_death_snapshot(self):
        self.reader.snapshot_stable.return_value = pose(dead=True)
        self.reader.read_rift_outcome.side_effect = [None, True]
        self.assertEqual(self.run_navigation(Mock()), {'map_id': MAP, 'won': True})
        self.context.release.assert_called_once_with()

    def test_accepts_confirmed_victory_after_player_telemetry_is_gone(self):
        def finish(route, check):
            self.reader.snapshot_stable.side_effect = OSError('Player state no longer exists')
            self.reader.read_rift_outcome.return_value = True

        self.assertTrue(self.run_navigation(finish)['won'])
        self.reader.map_id.return_value = 126003
        with self.assertRaisesRegex(RuntimeError, '地图'):
            self.run_navigation(Mock())

    def test_server_failure_is_not_reported_as_victory(self):
        self.reader.read_rift_outcome.return_value = False
        follow = Mock()
        with self.assertRaisesRegex(RuntimeError, '失败'):
            self.run_navigation(follow)
        self.planner.assert_not_called()
        follow.assert_not_called()

    def test_local_query_round_trip_uses_no_shell_or_console(self):
        with patch.object(navigation.subprocess, 'Popen') as popen:
            process = popen.return_value.__enter__.return_value
            process.communicate.return_value = (json.dumps({'points': [pose().position, EXIT], 'target': EXIT}), '')
            process.returncode = 0
            points, exit_position = navigation.plan_path('node', Path('query.mjs'), Path('map.navmesh'),
                                                         pose().position, (EXIT,), checkpoint=Mock())
        self.assertEqual(exit_position, EXIT)
        self.assertEqual(tuple(points[-1]), EXIT)
        self.assertEqual(popen.call_args.args[0], ['node', 'query.mjs', 'map.navmesh'])
        request = json.loads(process.communicate.call_args.args[0])
        self.assertEqual(request, {'start': [0.0, 0.0, 0.0], 'exits': [list(EXIT)]})

    def test_stop_cancels_local_query(self):
        from macroflow.execution.player.control import PlaybackStopped

        with patch.object(navigation.subprocess, 'Popen') as popen:
            process = popen.return_value.__enter__.return_value
            process.poll.return_value = None
            process.communicate.side_effect = [subprocess.TimeoutExpired('node', .1), ('', '')]
            with self.assertRaises(PlaybackStopped):
                navigation.plan_path('node', Path('query.mjs'), Path('map.navmesh'),
                                     pose().position, (EXIT,), checkpoint=Mock(side_effect=PlaybackStopped))
        process.kill.assert_called_once()

    def test_local_query_retries_unreachable_start_but_not_invalid_mesh(self):
        with patch.object(navigation.subprocess, 'Popen') as popen:
            process = popen.return_value.__enter__.return_value
            process.returncode = 1
            for message, error in (('角色起点不在当前楼层的可走区域内', navigation.OffMeshStart),
                                   ('地图 NavMesh 格式无效，请重新生成', RuntimeError)):
                with self.subTest(message=message):
                    process.communicate.return_value = ('', f'撤离寻路失败：{message}\n')
                    with self.assertRaisesRegex(error, message) as caught:
                        navigation.plan_path('node', Path('query.mjs'), Path('map.navmesh'),
                                             pose().position, (EXIT,), checkpoint=Mock())
                    self.assertIs(type(caught.exception), error)

    def test_existing_python_entry_delegates_navigation_to_player(self):
        connection = Mock()
        connection.recv.return_value = (True, {'won': True})
        context = ScriptContext(connection, Path('.'))
        self.assertTrue(context.navigate_rift_exit(timeout_seconds=120)['won'])
        connection.send.assert_called_once_with(('navigate_rift_exit', {'timeout_seconds': 120}))
        player = Mock()
        with patch.object(navigation, 'run_rift_navigation', return_value={'won': True}) as run:
            self.assertTrue(_request('navigate_rift_exit', {'timeout_seconds': 120}, player, None, (), 0, {})['won'])
        run.assert_called_once_with(player, timeout_seconds=120)

    def test_reader_loading_error_explains_how_to_retry_without_internal_class_name(self):
        plugin = Mock()
        plugin.SSJJReader.side_effect = RuntimeError(
            '尚未加载游戏类：Assets.Sources.Modules.Ui.UiEventCondition.UiIEventCondition，请进入关卡')
        player = Mock()
        player.stop_event.is_set.return_value = False
        with patch.object(navigation, 'plugin', plugin):
            with self.assertRaises(RuntimeError) as caught:
                navigation.run_rift_navigation(player, timeout_seconds=120)
        self.assertEqual(str(caught.exception), '暂时读不到关卡状态。请进入关卡并等待加载完成后重试。')


class BoundBattleReaderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(navigation, '_RiftCombat', return_value=Mock(fight=Mock(return_value=False))))
        class GameUnavailable(RuntimeError):
            pass

        class SnapshotChanged(RuntimeError):
            pass

        self.clock = 0.0
        self.reader = MagicMock()
        self.reader.__enter__.return_value = self.reader
        self.reader.pid = 4321
        self.reader.snapshot.return_value = pose()
        self.plugin = SimpleNamespace(SSJJReader=Mock(return_value=self.reader),
                                      GameUnavailable=GameUnavailable, SnapshotChanged=SnapshotChanged)
        self.process = Mock(pid=4321)
        self.process.name.return_value = 'SSJJ_BattleClient_Unity.exe'
        self.process.is_running.return_value = True
        self.player = Mock()
        self.player.paused = False
        self.player.wait_while_paused.return_value = 0.0
        self.player.stop_event.is_set.return_value = False
        self.player.stop_event.wait.side_effect = self.wait
        self.context = Mock()
        self.navigate = Mock(return_value={'map_id': MAP, 'won': True})
        self.window_lease = Mock()

    def wait(self, seconds):
        self.clock += seconds
        return False

    def run_bound(self, *, on_ready=None, load_timeout=.5):
        with (patch.object(navigation, 'plugin', self.plugin),
              patch.object(psutil, 'Process', return_value=self.process) as find_process,
              patch('macroflow.execution.ssjj_rift_window.BattleWindowGuard', return_value=self.window_lease),
              patch.object(navigation.time, 'monotonic', side_effect=lambda: self.clock),
              patch.object(navigation.shutil, 'which', return_value='node'),
              patch.object(Path, 'is_file', return_value=True),
              patch.object(navigation, 'RouteContext', self.context),
              patch.object(navigation, 'navigate', self.navigate)):
            result = navigation.run_rift_navigation(
                self.player, timeout_seconds=120, expected_map_id=MAP, expected_pid=4321,
                load_timeout_seconds=load_timeout, on_ready=on_ready)
            find_process.assert_called_once_with(4321)
            return result

    def test_waits_through_loading_then_navigates_with_bound_reader(self):
        self.plugin.SSJJReader.side_effect = [KeyError('Assembly-CSharp'),
            RuntimeError('尚未加载游戏类：示例'), self.reader]
        self.reader.snapshot.side_effect = [self.plugin.GameUnavailable('当前未进入地图'),
                                           pose(map_id=0), pose()]

        def ready():
            self.navigate.assert_not_called()
            self.assertEqual(self.reader.snapshot.call_count, 3)

        on_ready = Mock(side_effect=ready)
        self.assertTrue(self.run_bound(on_ready=on_ready)['won'])
        self.assertAlmostEqual(self.clock, .4)
        on_ready.assert_called_once_with()
        self.assertIs(self.navigate.call_args.args[1], self.reader)
        self.reader.__exit__.assert_called_once()

    def test_initial_reader_does_not_take_focus_from_another_window(self):
        def open_reader():
            self.window_lease.is_foreground.assert_not_called()
            return self.reader

        self.plugin.SSJJReader.side_effect = open_reader
        self.assertTrue(self.run_bound()['won'])
        self.window_lease.is_foreground.assert_not_called()

    def test_focus_loss_waits_for_the_bound_window_after_releasing_input_then_retries(self):
        self.reader.snapshot.side_effect = [pose(client_time=1), pose(client_time=2), pose(client_time=3)]
        self.navigate.side_effect = [self.plugin.GameUnavailable('游戏不在前台：战斗窗口失焦'),
                                     {'map_id': MAP, 'won': True}]
        attempts = iter((False, True, True))
        focus_results = []

        def is_foreground():
            self.context.return_value.close.assert_called_once_with()
            self.reader.__exit__.assert_called_once()
            self.navigate.assert_called_once()
            focus_results.append(next(attempts))
            return focus_results[-1]

        self.window_lease.is_foreground.side_effect = is_foreground
        self.assertTrue(self.run_bound()['won'])
        self.assertEqual(focus_results, [False, True, True])
        self.assertEqual(self.navigate.call_count, 2)
        self.assertEqual(self.context.call_count, 2)

    def test_rebind_passes_a_fresh_dead_actor_to_the_rift_outcome_check(self):
        self.reader.snapshot.side_effect = [pose(client_time=1), pose(dead=True, client_time=2),
                                           pose(dead=True, client_time=3)]
        self.navigate.side_effect = [self.plugin.SnapshotChanged('战斗状态正在更新'),
                                     navigation.NoCompleteRoute('角色已死亡，停止跑图')]

        with self.assertRaisesRegex(navigation.NoCompleteRoute, '角色已死亡'):
            self.run_bound()
        self.assertEqual(self.navigate.call_count, 2)

    def test_rejects_unrelated_pid_and_map_before_starting_navigation(self):
        for reader_pid, map_id, error in ((6789, MAP, '进程'), (4321, 126003, '地图')):
            with self.subTest(reader_pid=reader_pid, map_id=map_id):
                self.reader.pid = reader_pid
                self.reader.snapshot.return_value = pose(map_id=map_id)
                self.reader.__exit__.reset_mock()
                with self.assertRaisesRegex(RuntimeError, error):
                    self.run_bound()
                self.reader.__exit__.assert_called_once()
        self.navigate.assert_not_called()
        self.context.assert_not_called()
        self.player.stop_event.wait.assert_not_called()

    def test_stop_cancels_loading_and_closes_the_reader(self):
        from macroflow.execution.player.control import PlaybackStopped

        self.reader.snapshot.side_effect = self.plugin.SnapshotChanged()
        self.player.stop_event.wait.side_effect = lambda seconds: True
        with self.assertRaises(PlaybackStopped):
            self.run_bound()
        self.reader.__exit__.assert_called_once()
        self.navigate.assert_not_called()

    def test_loading_timeout_excludes_player_pause_and_is_bounded(self):
        self.reader.snapshot.side_effect = self.plugin.GameUnavailable('当前未进入地图')

        def pause_once():
            if self.clock == 0:
                self.clock = 2.0
                return 2.0
            return 0.0

        self.player.wait_while_paused.side_effect = pause_once
        with self.assertRaisesRegex(RuntimeError, '等待.*超时'):
            self.run_bound(load_timeout=.25)
        self.assertAlmostEqual(self.clock, 2.25)
        self.reader.__exit__.assert_called_once()
        self.navigate.assert_not_called()

    def test_stops_when_expected_process_exits_during_loading(self):
        self.reader.snapshot.side_effect = self.plugin.GameUnavailable('当前未进入地图')
        self.process.is_running.side_effect = [True, False]
        with self.assertRaisesRegex(RuntimeError, '进程.*退出'):
            self.run_bound()
        self.reader.__exit__.assert_called_once()
        self.navigate.assert_not_called()
