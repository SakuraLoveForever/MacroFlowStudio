from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.core.external_plugins import discover_plugins
from macroflow.execution import ssjj_navigation
from macroflow.execution import mojin_route
from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import PlaybackStopped
from macroflow.execution.python_script import run_python_script
from macroflow.execution.ssjj_navigation import RouteActorDead, TurnFeedbackTimeout
from macroflow.execution.ssjj_rift_navigation import LocalPlanTimeout, NoCompleteRoute, OffMeshStart
from tools import ssjj_mojin_attack as attack


ADAPTER = Path(__file__).resolve().parents[1] / 'scripts/python/摸金战场.py'
PLATFORM = (6090.91, 5549.29, 1325.97)
START = (5900, 5550, 1325.97)
SESSION = (109000, 7)


class SnapshotChanged(RuntimeError):
    pass


class GameUnavailable(RuntimeError):
    pass


def frame_at(position, *, tick=100):
    return attack.BattleFrame(SESSION, True, True, tick, True,
                              (0, 0, 0), (0, 0), (-.12, -.12), (), position, True)


class MojinPluginTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('macroflow.execution.ssjj_workspace_input.workspace_battle', return_value=None))

    def test_private_startup_rejects_an_existing_system_dispatcher_before_loading_plugin(self):
        player = MacroPlayer()
        with (patch('macroflow.execution.private_execution.current_workspace', return_value=object()),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=object()),
              patch.object(attack, 'import_plugin') as load):
            with self.assertRaisesRegex(RuntimeError, '专注模式'):
                attack.run_mojin_plugin(player, target=PLATFORM)
        load.assert_not_called()

    def test_single_battle_requires_and_uses_saved_route_when_target_is_omitted(self):
        player = MacroPlayer()
        with (TemporaryDirectory() as directory,
              patch.object(attack, '_run_session', return_value=True) as session):
            path = Path(directory) / 'route.json'
            with patch.object(mojin_route, 'MOJIN_ROUTE_PATH', path):
                with self.assertRaisesRegex(ValueError, '请先在摸金路线编辑中选点并保存路线。'):
                    attack.run_mojin_plugin(player)
                mojin_route.save_mojin_route([])
                with self.assertRaisesRegex(ValueError, '请先在摸金路线编辑中选点并保存路线。'):
                    attack.run_mojin_plugin(player)
                session.assert_not_called()

                mojin_route.save_mojin_route((START, PLATFORM))
                self.assertTrue(attack.run_mojin_plugin(player))

        self.assertEqual(session.call_args.kwargs['target'], PLATFORM)
        self.assertEqual(session.call_args.kwargs['waypoints'], (START,))
        self.assertNotIn('direct_waypoints', session.call_args.kwargs)
        self.assertEqual(session.call_args.kwargs['destination'], '路线终点')


    def test_focus_dispatcher_prevents_startup(self):
        player = MacroPlayer()
        with (patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=object()),
              patch.object(attack, 'import_plugin') as load):
            with self.assertRaisesRegex(RuntimeError, '专注模式'):
                attack.run_mojin_plugin(player, target=PLATFORM)
        load.assert_not_called()

    def test_missing_battle_surfaces_error_without_input(self):
        player = MacroPlayer(on_log=Mock())
        plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(
            side_effect=RuntimeError('需要且只能运行一个 SSJJ_BattleClient_Unity.exe')))
        with (patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'import_plugin', return_value=plugin),
              patch.object(attack, 'import_module', return_value=Mock()),
              patch.object(attack, 'sleep'),
              patch.object(attack, 'run_attack') as run):
            with self.assertRaisesRegex(RuntimeError, 'SSJJ_BattleClient_Unity.exe'):
                attack.run_mojin_plugin(player, target=PLATFORM)
        run.assert_not_called()

    def test_plugin_without_navigation_stops_before_attack(self):
        player = MacroPlayer()
        reader = Mock()
        reader.is_foreground.return_value = True
        battle = Mock()
        battle.__enter__ = Mock(return_value=reader)
        battle.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(return_value=battle),
                                 SnapshotChanged=RuntimeError)
        frame = attack.BattleFrame((109000, 7), True, True, 100, True,
                                   (0, 0, 0), (0, 0), (-.12, -.12), (),
                                   (8205.97, 8940.22, 746.85), True)

        with (patch.object(attack, 'import_plugin', return_value=plugin),
              patch.object(attack, 'import_module', return_value=Mock()),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack, 'read_frame', return_value=frame),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack.DodgePlanner, 'open', return_value=None),
              patch.object(attack, 'run_attack') as run):
            with self.assertRaisesRegex(RuntimeError, '二楼.*导航'):
                attack.run_mojin_plugin(player, target=PLATFORM)

        run.assert_not_called()
        battle.__exit__.assert_called_once()

    def test_managed_round_activates_only_the_matched_battle(self):
        for pid in (123, 456):
            with self.subTest(pid=pid):
                player = MacroPlayer()
                reader = Mock(pid=pid)
                reader.is_foreground.return_value = False
                reader.activate.side_effect = lambda: setattr(reader.is_foreground, 'return_value', True)
                connection = Mock(__enter__=Mock(return_value=reader), __exit__=Mock(return_value=False))
                plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(return_value=connection))
                with (patch.object(attack, '_player_checkpoint'),
                      patch.object(attack, 'import_plugin', return_value=plugin),
                      patch.object(attack, 'import_module', return_value=Mock()),
                      patch.object(attack, 'verify_input_files', side_effect=RuntimeError('input check')),
                      patch.object(attack, 'sleep')):
                    with self.assertRaisesRegex(RuntimeError, 'input check' if pid == 123 else '进程已变化'):
                        attack.run_mojin_plugin(player, target=PLATFORM, expected_pid=123)

                if pid == 123:
                    reader.activate.assert_called_once_with()
                else:
                    reader.activate.assert_not_called()

    def test_startup_resamples_transient_snapshots_and_unpublished_memory(self):
        for case in ('recovers', 'memory recovers', 'expires', 'memory expires',
                     'hard error', 'focus lost', 'stop requested'):
            with self.subTest(case=case):
                reader = Mock()
                reader.is_foreground.return_value = True
                connection = Mock(__enter__=Mock(return_value=reader), __exit__=Mock(return_value=False))
                plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(return_value=connection),
                                         SnapshotChanged=SnapshotChanged, GameUnavailable=GameUnavailable)
                changed = (GameUnavailable('无效的游戏内存范围') if case.startswith('memory')
                           else SnapshotChanged('sceneObject 实体集合在读取时发生变化，请重新采样'))
                frame = frame_at(START)
                error = RuntimeError('无效的游戏内存范围')
                clock = [0.0]
                stop = Mock(return_value=False)

                def advance(seconds):
                    clock[0] += seconds

                def read(*_args, **_kwargs):
                    if case == 'hard error':
                        raise error
                    if sample.call_count == 2 and case in ('recovers', 'memory recovers'):
                        return frame
                    if case == 'focus lost':
                        reader.is_foreground.return_value = False
                    if case == 'stop requested':
                        stop.return_value = True
                    raise changed

                with (patch.object(attack, 'import_plugin', return_value=plugin),
                      patch.object(attack, 'import_module', return_value=Mock()),
                      patch.object(attack, 'verify_input_files'),
                      patch.object(attack, 'read_frame', side_effect=read) as sample,
                      patch.object(attack, 'desktop_key_down', stop),
                      patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(attack, 'sleep', side_effect=advance),
                      patch.object(attack.DodgePlanner, 'open', return_value=None) as planner,
                      patch.object(attack, 'run_attack') as run):
                    def start():
                        attack._run_session(attack=True, seconds=60, log=Mock())

                    if case in ('recovers', 'memory recovers', 'stop requested'):
                        start()
                    elif case == 'focus lost':
                        with self.assertRaisesRegex(RuntimeError, '未在前台'):
                            start()
                    else:
                        with self.assertRaises(RuntimeError) as exc:
                            start()
                        self.assertIs(exc.exception, error if case == 'hard error' else changed)

                if case in ('recovers', 'memory recovers'):
                    self.assertEqual(sample.call_count, 2)
                    run.assert_called_once_with(reader, unittest.mock.ANY, frame.session, 60,
                                                SnapshotChanged, None, player=None, platform=None, waypoints=(),
                                                panel_upgrades=True, destination='二楼台子')
                else:
                    if case in ('expires', 'memory expires'):
                        self.assertGreater(sample.call_count, 1)
                        self.assertLessEqual(clock[0], 4.0 + 1e-8)
                    else:
                        sample.assert_called_once()
                    planner.assert_not_called()
                    run.assert_not_called()

    def test_platform_navigation_checks_latest_grounded_position_after_release(self):
        for condition in ('confirmed', 'near', 'below', 'airborne', 'different session'):
            with self.subTest(condition=condition):
                reader = Mock()
                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=START, yaw=0, pitch=0)
                player = MacroPlayer()
                dodge = Mock(geometry='geometry')
                dodge.worker.request.return_value = {
                    'target': list(PLATFORM), 'points': [list(START), list(PLATFORM)],
                }
                reached = frame_at(PLATFORM, tick=140)
                if condition == 'near':
                    reached = replace(reached, position=(PLATFORM[0] - 30, *PLATFORM[1:]))
                elif condition == 'below':
                    reached = replace(reached, position=(*PLATFORM[:2], 746.85))
                elif condition == 'airborne':
                    reached = replace(reached, grounded=False)
                elif condition == 'different session':
                    reached = replace(reached, session=(109000, 8))

                def drive(ctx, route, **options):
                    self.assertTrue(options['strict_path'])
                    self.assertEqual(route.points, [START, PLATFORM])
                    ctx.require_foreground(activate=True)
                    ctx.move(forward=True)
                    self.assertTrue(ctx.forward)
                    self.assertIn(87, player._held_keys)
                    return SimpleNamespace(client_time=130)

                def read(*_args, **kwargs):
                    frame = samples.pop(0)
                    self.assertEqual(kwargs['include_enemies'], frame.tick == 125)
                    if frame is reached:
                        self.assertTrue(context._watchdog.is_alive())
                        self.assertFalse(context.forward)
                        self.assertNotIn(87, player._held_keys)
                    return frame

                samples = [frame_at(START, tick=tick) for tick in (110, 120, 125)] + [reached]
                real_context = attack._PlatformRouteContext

                def capture_context(*args):
                    nonlocal context
                    context = real_context(*args)
                    return context

                context = None
                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(attack, '_PlatformRouteContext', side_effect=capture_context),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
                      patch('macroflow.input.wininput.send_key') as send_key):
                    def approach():
                        attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                               SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')

                    if condition == 'confirmed':
                        approach()
                    else:
                        with self.assertRaisesRegex(RuntimeError, '落地|战斗状态'):
                            approach()

                self.assertEqual(send_key.call_args_list, [call(87, True), call(87, False)])
                self.assertNotIn(87, player._held_keys)
                self.assertFalse(context._watchdog.is_alive())
                self.assertTrue(all(item == call(activate=False)
                                    for item in reader.require_foreground.call_args_list))

    def test_worker_path_ending_on_wrong_floor_does_not_send_movement(self):
        reader = Mock()
        player = MacroPlayer()
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(PLATFORM),
                                             'points': [list(START), [*PLATFORM[:2], 746.85]]}
        with (patch.object(attack, 'read_frame', return_value=frame_at(START, tick=110)),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route') as drive):
            with self.assertRaisesRegex(RuntimeError, '导航路线未连接'):
                attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                       SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')
        drive.assert_not_called()

    def test_single_saved_destination_walks_the_navmesh_route_from_the_live_position(self):
        reader = Mock()
        player = MacroPlayer()
        dodge = Mock(geometry='geometry')
        corner = (5920, 5510, 1325.97)
        frames = [frame_at(START, tick=110), frame_at(START, tick=120), frame_at(PLATFORM, tick=140)]
        dodge.worker.request.return_value = {
            'target': list(PLATFORM), 'points': [START, corner, PLATFORM],
        }

        def drive(_ctx, route, **options):
            self.assertEqual(route.points, [START, corner, PLATFORM])
            self.assertEqual(options.get('stop_indices', ()), ())
            self.assertTrue(options['continuous_walk'])
            self.assertTrue(options['follow_corners_in_motion'])
            self.assertTrue(options['advance_past_corners'])
            self.assertEqual(options['terminal_tolerance'], 12)
            return SimpleNamespace(client_time=130)

        def run_saved(*, target, waypoints, destination, **_):
            attack._reach_platform(reader, Mock(), frame_at(START), target, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30,
                                   waypoints=waypoints, destination=destination, algorithm='astar')
            return True

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'require_mojin_route', return_value=(PLATFORM,)),
              patch.object(attack, '_run_session', side_effect=run_saved),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as follow):
            self.assertTrue(attack.run_mojin_plugin(player))

        dodge.worker.request.assert_called_once_with(
            {'start': START, 'exits': (PLATFORM,), 'groundedStart': True, 'geometryFolder': 'geometry'},
            unittest.mock.ANY)
        follow.assert_called_once()

    def test_navigation_skips_unreachable_waypoint_and_keeps_progress_after_resampling(self):
        player = MacroPlayer()
        dodge = Mock(geometry='geometry')
        before = (5940, 5550, 1325.97)
        blocked = (5970, 5575, 1325.97)
        after = (6000, 5550, 1325.97)
        moved = (5970, 5550, 1325.97)
        requested = []
        walked = []
        frames = [frame_at(point, tick=tick) for point, tick in (
            (START, 110), (START, 120), (moved, 130), (moved, 140), (PLATFORM, 160),
        )]

        def plan(options, _checkpoint):
            goal, = options['exits']
            requested.append((options['start'], goal))
            if goal == blocked:
                raise NoCompleteRoute('中间点无完整路径')
            return {'target': list(goal), 'points': [options['start'], goal]}

        dodge.worker.request.side_effect = plan

        def drive(_context, route, **options):
            walked.append(route.points)
            for option in ('continuous_walk', 'follow_corners_in_motion', 'advance_past_corners'):
                self.assertTrue(options[option])
            self.assertFalse(options.get('stop_indices', ()))
            if len(walked) == 1:
                options['on_progress'](SimpleNamespace(client_time=125), 2)
                raise attack._RouteResample
            return SimpleNamespace(client_time=150)

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch.object(player, '_log_event') as log):
            attack._reach_platform(Mock(), Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30,
                                   waypoints=(before, blocked, after), algorithm='astar')

        self.assertEqual(walked, [[START, before, after, PLATFORM], [moved, after, PLATFORM]])
        self.assertEqual(requested, [(START, before), (before, blocked), (before, after),
                                     (after, PLATFORM), (moved, after), (after, PLATFORM)])
        log.assert_called_once_with('跳过不可达的摸金途经点 2。')

    def test_navigation_preserves_final_path_failure_and_other_waypoint_errors(self):
        waypoint = (5970, 5575, 1325.97)
        no_waypoint = NoCompleteRoute('中间点无完整路径')
        no_destination = NoCompleteRoute('终点无完整路径')
        off_mesh = OffMeshStart('起点不在可走区域')
        timed_out = LocalPlanTimeout('本地规划超时')
        invalid = {'target': list(waypoint), 'points': [START]}
        for responses, error, message in (
            ([no_waypoint, no_destination], NoCompleteRoute, str(no_destination)),
            ([off_mesh], OffMeshStart, str(off_mesh)),
            ([timed_out], LocalPlanTimeout, str(timed_out)),
            ([invalid], attack._PlatformRouteRejected, '未取得通往二楼台子的完整导航路线'),
        ):
            with self.subTest(error=error):
                player = MacroPlayer()
                dodge = Mock(geometry='geometry')
                dodge.worker.request.side_effect = responses
                with (patch.object(attack, 'read_frame', return_value=frame_at(START, tick=110)),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route') as follow,
                      patch.object(player, '_log_event') as log):
                    with self.assertRaisesRegex(error, message):
                        attack._reach_platform(Mock(), Mock(), frame_at(START), PLATFORM, dodge,
                                               SnapshotChanged, player, attack.monotonic() + 30,
                                               waypoints=(waypoint,), algorithm='astar')
                follow.assert_not_called()
                self.assertEqual(dodge.worker.request.call_count, len(responses))
                self.assertFalse(any('跳过不可达' in entry.args[0] for entry in log.call_args_list))

    def test_navigation_keeps_longest_prefix_that_can_reach_destination(self):
        player = MacroPlayer()
        dodge = Mock(geometry='geometry')
        kept = (5940, 5550, 1325.97)
        tail = (6000, 5550, 1325.97)
        requests = []

        def plan(options, _checkpoint):
            origin, (goal,) = options['start'], options['exits']
            requests.append((origin, goal))
            if (origin, goal) == (tail, PLATFORM):
                raise NoCompleteRoute('末段无完整路径')
            return {'target': list(goal), 'points': [origin, goal]}

        def drive(_context, route, **options):
            self.assertEqual(route.points, [START, kept, PLATFORM])
            for option in ('continuous_walk', 'follow_corners_in_motion', 'advance_past_corners'):
                self.assertTrue(options[option])
            self.assertFalse(options.get('stop_indices', ()))
            options['on_progress'](frame_at(kept, tick=125), 1)
            log.assert_not_called()
            options['on_progress'](frame_at(kept, tick=130), 2)
            options['on_progress'](frame_at(kept, tick=131), 2)
            return SimpleNamespace(client_time=135)

        dodge.worker.request.side_effect = plan
        frames = [frame_at(START, tick=110), frame_at(START, tick=120), frame_at(PLATFORM, tick=140)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as follow,
              patch.object(player, '_log_event') as log):
            attack._reach_platform(Mock(), Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30,
                                   waypoints=(kept, tail, tail), algorithm='astar')

        self.assertEqual(requests, [(START, kept), (kept, tail), (tail, PLATFORM), (kept, PLATFORM)])
        follow.assert_called_once()
        self.assertEqual(log.call_args_list, [call('跳过无法接上终点的摸金途经点 2。'),
                                              call('跳过无法接上终点的摸金途经点 3。')])

    def test_navigation_only_retries_confirmed_terminal_path_failure(self):
        waypoint = (5940, 5550, 1325.97)
        path = {'target': list(waypoint), 'points': [START, waypoint]}
        bad_path = {'target': list(PLATFORM), 'points': [waypoint]}
        for failed_leg, expected, fallback in (
            (NoCompleteRoute('末段无完整路径'), NoCompleteRoute('起点无完整终点路径'), True),
            (OffMeshStart('终点前的起点不在可走区域'), OffMeshStart('终点前的起点不在可走区域'), False),
            (LocalPlanTimeout('终点规划超时'), LocalPlanTimeout('终点规划超时'), False),
            (bad_path, attack._PlatformRouteRejected('未取得通往二楼台子的完整导航路线'), False),
        ):
            with self.subTest(failed_leg=failed_leg):
                player = MacroPlayer()
                dodge = Mock(geometry='geometry')
                responses = [path, failed_leg]
                if fallback:
                    responses.append(expected)
                dodge.worker.request.side_effect = responses
                with (patch.object(attack, 'read_frame', return_value=frame_at(START, tick=110)),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route') as follow,
                      patch.object(player, '_log_event') as log):
                    with self.assertRaisesRegex(type(expected), str(expected)):
                        attack._reach_platform(Mock(), Mock(), frame_at(START), PLATFORM, dodge,
                                               SnapshotChanged, player, attack.monotonic() + 30,
                                               waypoints=(waypoint,), algorithm='astar')
                follow.assert_not_called()
                self.assertEqual(dodge.worker.request.call_count, len(responses))
                self.assertFalse(any('跳过' in entry.args[0] for entry in log.call_args_list))

    def test_navigation_releases_route_inputs_before_evading_and_replanning(self):
        player = MacroPlayer()
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {
            'target': list(PLATFORM), 'points': [list(START), list(PLATFORM)],
        }
        warning = attack.Hazard(39, START, 100)
        warned = [replace(frame_at(START, tick=tick), hazards=(warning,)) for tick in (130, 140, 150)]
        frames = [frame_at(START, tick=tick) for tick in (110, 120, 125)] + warned
        frames += [frame_at(START, tick=160), frame_at(START, tick=170), frame_at(PLATFORM, tick=190)]
        events = Mock()

        def drive(context, *_args, **_kwargs):
            events.walk()
            if events.walk.call_count == 1:
                context.move(forward=True)
                context.move(forward=True)
            return SimpleNamespace(client_time=180)

        def evade(*_args):
            self.assertNotIn(87, player._held_keys)

        dodge.choose.return_value = SimpleNamespace(keys=(83,), distance=380, end=(5520, *START[1:]))
        events.evade.side_effect = evade
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch.object(attack, 'pulse', events.evade),
              patch('macroflow.input.wininput.send_key', events.key)):
            attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')

        self.assertEqual([item[0] for item in events.mock_calls], ['walk', 'key', 'key', 'evade', 'walk'])
        self.assertEqual(events.key.call_args_list, [call(87, True), call(87, False)])

    def test_navigation_fights_nearby_mobs_then_replans_from_the_latest_position(self):
        failure = attack.import_plugin().GameUnavailable('无效的游戏内存范围')
        for failure in (None, failure):
            with self.subTest(memory_failure=failure is not None):
                player = MacroPlayer()
                reader = Mock()
                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=START, yaw=0, pitch=0)
                waypoint = (5950, 5550, 1325.97)
                shifted = (5965, 5550, 1325.97)
                near = SimpleNamespace(identity=1, boss=False, feet=(5915, *shifted[1:]))
                far = SimpleNamespace(identity=2, boss=False, feet=(6350, *shifted[1:]))
                dodge = Mock(geometry='geometry')
                events = Mock()
                clock = [0.0]

                def plan(request, _checkpoint):
                    start, (target,) = request['start'], request['exits']
                    events.plan(start, target)
                    return {'target': list(target), 'points': [start, target]}

                def drive(context, route, **options):
                    events.walk(route.points[0])
                    context.move(forward=True)
                    if events.walk.call_count == 1:
                        self.assertTrue(context.forward)
                        self.assertEqual(route.points, [START, waypoint, PLATFORM])
                        self.assertTrue(options['continuous_walk'])
                        self.assertTrue(options['follow_corners_in_motion'])
                        self.assertTrue(options['advance_past_corners'])
                        self.assertEqual(options.get('stop_indices', ()), ())
                        self.assertEqual(tuple(options.get('required_indices', ())), ())
                        passed = SimpleNamespace(position=waypoint, on_ground=True)
                        options['on_progress'](passed, 2)
                        clock[0] += .11
                        context.move(forward=True)
                    return SimpleNamespace(client_time=180)

                def sample(tick, position, *enemies, yaw=0):
                    return replace(frame_at(position, tick=tick), camera=position, enemies=enemies,
                                   angles=(yaw, 0))

                frames = iter((sample(110, START), sample(120, START), sample(125, START, far),
                               sample(130, waypoint, near, far), sample(130, waypoint, far),
                               sample(140, shifted, near, far), sample(145, shifted, near, far, yaw=-180),
                               *([failure] if failure is not None else []),
                               sample(150, shifted, far), sample(160, shifted), sample(170, shifted), sample(175, shifted, far),
                               sample(190, PLATFORM)))

                def read(*_args, include_enemies=True):
                    frame = next(frames)
                    if isinstance(frame, Exception):
                        self.assertEqual(events.button.call_args_list[-1], call('left', True))
                        raise frame
                    if failure is not None and frame.tick == 150:
                        self.assertEqual(events.button.call_args_list[-1], call('left', False))
                    if 140 <= frame.tick <= 150:
                        self.assertNotIn(87, player._held_keys)
                    return frame if include_enemies else replace(frame, enemies=())

                def advance(seconds):
                    clock[0] += seconds

                dodge.worker.request.side_effect = plan
                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
                      patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(attack, 'sleep', side_effect=advance),
                      patch.object(attack, 'send_button', events.button),
                      patch.object(attack, 'send_move_relative', events.turn),
                      patch('macroflow.input.wininput.send_key', events.key)):
                    attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                           SnapshotChanged, player, 30, waypoints=(waypoint,), algorithm='astar')

                self.assertEqual(events.mock_calls, [
                    call.plan(START, waypoint), call.plan(waypoint, PLATFORM), call.walk(START),
                    call.key(87, True), call.key(87, False), call.turn(1500, 0), call.button('left', True),
                    call.button('left', False), call.plan(shifted, PLATFORM), call.walk(shifted),
                    call.key(87, True), call.key(87, False),
                ])

    def test_empty_duplicate_combat_sample_releases_before_waiting_for_a_new_tick(self):
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(PLATFORM), 'points': [START, PLATFORM]}
        player = MacroPlayer()
        near = SimpleNamespace(identity=1, boss=False, feet=(5950, *START[1:]))
        clock = [0.0]
        empty_read = [False]
        events = []
        samples = iter((frame_at(START, tick=110), frame_at(START, tick=120),
                        replace(frame_at(START, tick=130), camera=START, enemies=(near,)),
                        replace(frame_at(START, tick=140), camera=START, enemies=(near,))))

        def read(*_args, include_enemies=True):
            sample = next(samples, None)
            if sample is None:
                sample = frame_at(START, tick=140)
                empty_read[0] = True
                events.append('empty')
            return sample if include_enemies else replace(sample, enemies=())

        def advance(seconds):
            if empty_read[0]:
                self.assertIn('up', events)
                self.assertEqual(events.index('up'), events.index('empty') + 1)
            clock[0] += seconds

        def drive(context, *_args, **_kwargs):
            context.move(forward=True)
            return SimpleNamespace(client_time=140)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance),
              patch.object(attack, 'send_button', side_effect=lambda _, down: events.append('down' if down else 'up')),
              patch('macroflow.input.wininput.send_key')):
            with self.assertRaisesRegex(RuntimeError, '未取得.*最新战斗状态'):
                attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge, SnapshotChanged,
                                       player, .12, algorithm='astar')

    def test_nearby_enemy_is_tracked_before_route_planning(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        shifted = (START[0], START[1] + 10, START[2])
        enemy = SimpleNamespace(identity=1, boss=False, feet=(START[0] + 30, *START[1:]))
        moved = SimpleNamespace(identity=1, boss=False, feet=(START[0], START[1] + 30, START[2]))
        far = SimpleNamespace(identity=1, boss=False, feet=(START[0] + 400, *START[1:]))
        dodge = Mock(geometry='geometry')
        events = Mock()

        def sample(tick, position, target=None, yaw=0):
            return replace(frame_at(position, tick=tick), camera=position, angles=(yaw, 0),
                           enemies=() if target is None else (target,))

        frames = iter((sample(110, START, enemy), sample(120, START, enemy),
                       sample(130, START, moved), sample(140, START, moved, yaw=90),
                       sample(150, shifted, far, yaw=90), sample(160, shifted, far, yaw=90),
                       sample(170, shifted, far, yaw=90), sample(190, PLATFORM)))

        def read(*_args, include_enemies=True):
            frame = next(frames)
            return frame if include_enemies else replace(frame, enemies=())

        def plan(request, _checkpoint):
            start, (target,) = request['start'], request['exits']
            events.plan(start)
            return {'target': list(target), 'points': [start, target]}

        dodge.worker.request.side_effect = plan
        events.walk.return_value = SimpleNamespace(client_time=180)
        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', events.walk),
              patch.object(attack, 'send_button', events.button),
              patch.object(attack, 'send_move_relative', events.turn)):
            attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30, battle_route=True, algorithm='astar')

        self.assertEqual([item[0] for item in events.mock_calls],
                         ['button', 'turn', 'button', 'plan', 'walk'])
        self.assertEqual(events.button.call_args_list,
                         [call('left', True), call('left', False)])
        events.plan.assert_called_once_with(shifted)

    def test_battle_stops_walking_when_fresh_position_reaches_destination_mid_route(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        player = MacroPlayer()
        waypoint = (START[0], START[1] + 40, START[2])
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        frames = [frame_at(START, tick=tick) for tick in (70, 110, 120, 125)]
        frames.extend((frame_at(PLATFORM, tick=130), frame_at(PLATFORM, tick=140),
                       frame_at(PLATFORM, tick=150),
                       replace(frame_at(PLATFORM, tick=160), enemies=(enemy,)),
                       replace(frame_at(PLATFORM, tick=170), playing=False, settled=True)))
        dodge = Mock(geometry='geometry')
        events = Mock()

        def plan(request, _checkpoint):
            start, (target,) = request['start'], request['exits']
            return {'target': list(target), 'points': [start, target]}

        def drive(context, route, **_options):
            self.assertEqual(route.points, [START, waypoint, PLATFORM])
            context.move(forward=True)
            context.move(forward=True)
            self.fail('Should release the route upon reaching the destination')

        dodge.worker.request.side_effect = plan
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch.object(attack, 'sleep'),
              patch.object(attack, 'send_button', events.button),
              patch('macroflow.input.wininput.send_key', events.key)):
            settled = attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, dodge,
                                        player=player, platform=PLATFORM, waypoints=(waypoint,), algorithm='astar', aim_distance=20000)

        self.assertIs(settled, True)
        self.assertEqual(events.mock_calls, [call.key(87, True), call.key(87, False),
                                            call.button('left', True), call.button('left', False)])

    def test_nearby_combat_does_not_resume_on_a_stale_empty_frame_at_timeout(self):
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(PLATFORM), 'points': [START, PLATFORM]}
        player = MacroPlayer()
        near = SimpleNamespace(identity=1, boss=False, feet=(5950, *START[1:]))
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        def drive(context, *_args, **_kwargs):
            context.move(forward=True)
            return SimpleNamespace(client_time=140)

        frames = iter((frame_at(START, tick=110), frame_at(START, tick=120),
                       replace(frame_at(START, tick=130), camera=START, enemies=(near,)),
                       replace(frame_at(START, tick=140), camera=START, enemies=(near,))))

        def read(*_args, include_enemies=True):
            frame = next(frames, frame_at(START, tick=140))
            return frame if include_enemies else replace(frame, enemies=())

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as walk,
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'sleep', side_effect=advance),
              patch.object(attack, 'send_button') as button,
              patch('macroflow.input.wininput.send_key'),
              self.assertRaisesRegex(RuntimeError, '超时|最新战斗状态')):
            attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, .12, algorithm='astar')

        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])
        walk.assert_called_once()
        self.assertFalse(player._held_keys)

    def test_nearby_combat_waits_when_a_live_monster_has_no_aim_vector(self):
        player = MacroPlayer()
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(PLATFORM), 'points': [START, PLATFORM]}
        camera = (*START[:2], START[2] + 65)
        near = SimpleNamespace(identity=1, boss=False, feet=(camera[0] + 50, *camera[1:]))
        overlapping = SimpleNamespace(identity=1, boss=False, feet=camera)
        neighbor = SimpleNamespace(identity=2, boss=False, feet=(camera[0] + 100, *camera[1:]))
        observed_tick = 0
        events = Mock()

        frames = iter((frame_at(START, tick=110), frame_at(START, tick=120),
                       *(replace(frame_at(START, tick=tick), camera=camera, enemies=enemies)
                         for tick, enemies in ((130, (near,)), (140, (overlapping,)),
                                               (150, (overlapping, neighbor)), (160, (overlapping,)),
                                               (170, ()))),
                       frame_at(START, tick=180), frame_at(START, tick=190),
                       frame_at(START, tick=200), frame_at(PLATFORM, tick=220)))

        def read(*_args, include_enemies=True):
            nonlocal observed_tick
            frame = next(frames)
            observed_tick = frame.tick
            return frame if include_enemies else replace(frame, enemies=())

        def walk(context, *_args, **_options):
            events.walk(observed_tick)
            context.move(forward=True)
            return SimpleNamespace(client_time=210)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=walk),
              patch.object(attack, 'send_button', side_effect=lambda *args: events.button(observed_tick, *args)),
              patch('macroflow.input.wininput.send_key', events.key)):
            attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')

        self.assertEqual(events.mock_calls, [call.walk(120), call.button(130, 'left', True),
                                            call.button(140, 'left', False), call.walk(190),
                                             call.key(87, True), call.key(87, False)])

    def test_pause_during_close_combat_evasion_releases_inputs_and_resumes(self):
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=START, yaw=0, pitch=0)
        player = MacroPlayer()
        near = SimpleNamespace(identity=1, boss=False, feet=(5950, *START[1:]))
        hazard = attack.Hazard(39, START, 100)
        dodge = Mock(geometry='geometry')
        dodge.worker.request.return_value = {'target': list(PLATFORM), 'points': [START, PLATFORM]}
        events = Mock()

        def choose(_position, _yaw, _hazards, checkpoint):
            player.pause()
            checkpoint()

        def wait_while_paused():
            if player.paused:
                events.pause()
                player.resume()
                return .1
            return 0

        def drive(context, *_args, **_kwargs):
            context.move(forward=True)
            return SimpleNamespace(client_time=180)

        frames = [frame_at(START, tick=tick) for tick in (110, 120)]
        frames.extend(replace(frame_at(START, tick=tick), camera=START, enemies=(near,), hazards=hazards)
                      for tick, hazards in ((130, ()), (140, ()), (145, (hazard,)), (150, ())))
        frames.extend(frame_at(START, tick=tick) for tick in (160, 165, 170, 175))
        frames.append(frame_at(PLATFORM, tick=190))
        dodge.choose.side_effect = choose
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive) as walk,
              patch.object(attack, 'send_button', events.button),
              patch.object(attack, 'pulse') as evade,
              patch.object(player, 'wait_while_paused', side_effect=wait_while_paused),
              patch('macroflow.input.wininput.send_key', events.key)):
            attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                   SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')

        evade.assert_not_called()
        self.assertEqual(walk.call_count, 2)
        self.assertEqual(events.mock_calls, [call.button('left', True), call.button('left', False),
                                             call.pause(), call.button('left', True), call.button('left', False),
                                             call.key(87, True), call.key(87, False)])

    def test_navigation_releases_route_inputs_and_resamples_after_entity_change(self):
        unavailable = attack.import_plugin().GameUnavailable
        for failure in (SnapshotChanged('sceneObject 实体集合在读取时发生变化，请重新采样'),
                        unavailable('无效的游戏内存范围')):
            with self.subTest(failure=type(failure).__name__):
                player = MacroPlayer()
                reader = Mock()
                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=START, yaw=0, pitch=0)
                dodge = Mock(geometry='geometry')
                shifted = (5910, *START[1:])
                frames = [frame_at(START, tick=tick) for tick in (110, 120, 125)]
                frames += [failure,
                           frame_at(shifted, tick=150), frame_at(shifted, tick=160),
                           frame_at(PLATFORM, tick=190)]
                events = Mock()
                contexts = []

                def plan(request, _checkpoint):
                    events.plan(request['start'])
                    return {'target': list(PLATFORM), 'points': [list(request['start']), list(PLATFORM)]}

                dodge.worker.request.side_effect = plan

                def drive(context, route, **_options):
                    events.walk(route.points[0])
                    contexts.append(context)
                    if len(contexts) == 1:
                        context._route_sensitivity = -.12
                        context.move(forward=True)
                        context.move(dx=25)
                        self.fail('移动不应通过失效的危险检测')
                    self.assertIs(context, contexts[0])
                    self.assertTrue(context._watchdog.is_alive())
                    self.assertEqual(context._route_sensitivity, -.12)
                    self.assertNotIn(87, player._held_keys)
                    return SimpleNamespace(client_time=180)

                with (patch.object(attack, 'read_frame', side_effect=frames),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
                      patch('macroflow.input.wininput.send_key', events.key),
                      patch('macroflow.input.wininput.send_move_relative', events.turn)):
                    attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                           SnapshotChanged, player, attack.monotonic() + 30, algorithm='astar')

                self.assertFalse(contexts[0]._watchdog.is_alive())
                self.assertNotIn(87, player._held_keys)
                self.assertEqual(events.mock_calls, [call.plan(START), call.walk(START), call.key(87, True),
                                                     call.key(87, False), call.plan(shifted), call.walk(shifted)])

    def test_navigation_memory_failures_release_input_and_stop_after_the_read_budget(self):
        unavailable = attack.import_plugin().GameUnavailable
        for failure in (unavailable('无效的游戏内存范围'),
                        RuntimeError('无效的游戏内存范围'), unavailable('游戏不在前台')):
            with self.subTest(failure=failure):
                player = MacroPlayer()
                reader = Mock()
                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=START, yaw=0, pitch=0)
                dodge = Mock(geometry='geometry')
                dodge.worker.request.return_value = {
                    'target': list(PLATFORM), 'points': [list(START), list(PLATFORM)],
                }
                frames = iter(frame_at(START, tick=tick) for tick in (110, 120, 125))
                failures = []
                contexts = []

                def read(*_args, **_kwargs):
                    frame = next(frames, None)
                    if frame is not None:
                        return frame
                    failures.append(failure)
                    raise failure

                def drive(context, route, **_options):
                    contexts.append(context)
                    context.move(forward=True)
                    self.assertIn(87, player._held_keys)
                    context.move(dx=25)
                    self.fail('失效的战斗状态不应放行转向输入')

                with (patch.object(attack, 'read_frame', side_effect=read),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
                      patch('macroflow.input.wininput.send_key') as key,
                      patch('macroflow.input.wininput.send_move_relative') as turn):
                    with self.assertRaises(RuntimeError) as raised:
                        attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                               SnapshotChanged, player, attack.monotonic() + 30,
                                               algorithm='astar')

                if type(failure) is unavailable and str(failure) == '无效的游戏内存范围':
                    self.assertIn('读取摸金战斗状态失败（连续 5 次）', str(raised.exception))
                    self.assertIs(raised.exception.__cause__, failure)
                    self.assertEqual(len(failures), 5)
                else:
                    self.assertIs(raised.exception, failure)
                    self.assertEqual(len(failures), 1)
                self.assertEqual(key.call_args_list, [call(87, True), call(87, False)])
                turn.assert_not_called()
                self.assertEqual(dodge.worker.request.call_count, 1)
                self.assertFalse(contexts[0]._watchdog.is_alive())
                self.assertNotIn(87, player._held_keys)

    def test_combat_memory_resampling_releases_fire_and_requires_new_frames(self):
        unavailable = attack.import_plugin().GameUnavailable
        failure = unavailable('无效的游戏内存范围')
        reader = Mock()
        reader.is_foreground.return_value = True
        enemy = SimpleNamespace(identity=1, boss=False, dead=False, feet=(100, 0, 0), center=(100, 0, 0))
        frame = replace(frame_at(START), enemies=(enemy,), camera=(0, 0, 0))
        for case in ('recovers', 'expires', 'different session'):
            with self.subTest(case=case):
                events = Mock()
                clock = [0.0]
                samples = [frame, replace(frame, tick=110), failure]
                if case == 'recovers':
                    samples += [replace(frame, tick=tick) for tick in (120, 130)]
                    samples.append(replace(frame, tick=140, playing=False))
                elif case == 'different session':
                    samples.append(replace(frame, tick=120, session=(109000, 9)))
                else:
                    samples += [failure] * 4

                def advance(seconds):
                    clock[0] += seconds

                with (patch.object(attack, 'read_frame', side_effect=samples) as read,
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(attack, 'sleep', side_effect=advance),
                      patch.object(attack, 'send_button', events.button),
                      patch.object(attack, 'send_move_relative', events.turn)):
                    if case == 'expires':
                        with self.assertRaisesRegex(RuntimeError, '读取摸金战斗状态失败.*连续 5 次') as raised:
                            attack.run_attack(reader, Mock(), SESSION, 10, SnapshotChanged)
                        self.assertIs(raised.exception.__cause__, failure)
                        self.assertEqual(read.call_count, 7)
                    else:
                        self.assertFalse(attack.run_attack(reader, Mock(), SESSION, 10, SnapshotChanged))
                expected = [call('left', True), call('left', False)]
                if case == 'recovers':
                    expected *= 2
                self.assertEqual(events.button.call_args_list, expected)
                events.turn.assert_not_called()

    def test_navigation_retries_turn_once_from_fresh_stable_pose(self):
        for case in ('recovers', 'second timeout', 'drift during plan', 'deadline'):
            with self.subTest(case=case):
                player = MacroPlayer()
                reader = Mock()
                reader.snapshot_stable.return_value = SimpleNamespace(
                    map_id=109000, dead=False, position=START, yaw=0, pitch=0)
                dodge = Mock(geometry='geometry')
                shifted = (5910, *START[1:])
                clock = [0.]
                contexts = []
                events = Mock()

                def advance(seconds):
                    clock[0] += seconds

                def plan(request, checkpoint):
                    events.plan(request['start'])
                    checkpoint()
                    return {'target': list(PLATFORM), 'points': [list(request['start']), list(PLATFORM)]}

                def drive(context, route, **_options):
                    events.walk(route.points[0])
                    contexts.append(context)
                    if len(contexts) == 1:
                        context._route_sensitivity = -.12
                        context.move(forward=True)
                        raise TurnFeedbackTimeout('原转向超时')
                    self.assertIs(context, contexts[0])
                    self.assertTrue(context._watchdog.is_alive())
                    self.assertIsNone(context._route_sensitivity)
                    self.assertNotIn(87, player._held_keys)
                    if case == 'second timeout':
                        raise TurnFeedbackTimeout('重试转向仍未稳定')
                    return SimpleNamespace(client_time=180)

                dodge.worker.request.side_effect = plan
                frames = [frame_at(START, tick=tick) for tick in (110, 120, 125)]
                stable = replace(frame_at(shifted), angles=(359.99, 0))
                frames += [replace(stable, tick=tick) for tick in (130, 140, 150)]
                frames.append(replace(stable, tick=160, angles=(2, 0) if case == 'drift during plan' else (0, 0)))
                frames.append(frame_at(PLATFORM, tick=190))
                deadline = .03 if case == 'deadline' else 30
                with (patch.object(attack, 'read_frame', side_effect=frames),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
                      patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
                      patch.object(attack, 'sleep', side_effect=advance),
                      patch('macroflow.input.wininput.send_key', events.key)):
                    def approach():
                        attack._reach_platform(reader, Mock(), frame_at(START), PLATFORM, dodge,
                                               SnapshotChanged, player, deadline, algorithm='astar')

                    if case == 'recovers':
                        approach()
                    else:
                        message = {'second timeout': '重试转向仍未稳定', 'drift during plan': '位置或视角发生变化',
                                   'deadline': '稳定超时|台子超时'}[case]
                        with self.assertRaisesRegex(RuntimeError, message):
                            approach()

                self.assertFalse(contexts[0]._watchdog.is_alive())
                self.assertNotIn(87, player._held_keys)
                expected = [call.plan(START), call.walk(START), call.key(87, True), call.key(87, False)]
                if case != 'deadline':
                    expected.append(call.plan(shifted))
                if case in ('recovers', 'second timeout'):
                    expected.append(call.walk(shifted))
                self.assertEqual(events.mock_calls, expected)

    def test_combat_follows_configured_waypoints_and_returns_same_round_settlement(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        waypoint = (START[0] + 20, *START[1:])
        frames = [frame_at(START), frame_at(PLATFORM, tick=110),
                  replace(frame_at(PLATFORM, tick=120), playing=False, settled=True)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform') as reach):
            settled = attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                        player=player, platform=PLATFORM, waypoints=(waypoint,), algorithm='astar')
        self.assertIs(settled, True)
        self.assertEqual(reach.call_args.kwargs['waypoints'], (waypoint,))

    def test_combat_started_at_destination_does_not_walk_earlier_waypoints(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        enemy = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        frames = [frame_at(PLATFORM), replace(frame_at(PLATFORM, tick=110), enemies=(enemy,)),
                  replace(frame_at(PLATFORM, tick=120), playing=False, settled=True)]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform') as reach,
              patch.object(attack, 'send_button') as shoot):
            settled = attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                        player=player, platform=PLATFORM, waypoints=(START,), algorithm='astar', aim_distance=20000)
        self.assertIs(settled, True)
        reach.assert_not_called()
        self.assertEqual(shoot.call_args_list, [call('left', True), call('left', False)])

    def test_final_station_accepts_reported_position_and_attacks_enemy_feet(self):
        target = (10084.45, 5810.07, 746.56)
        position = (10059.36, 5793.45, 746.85)
        camera = (*position[:2], position[2] + 64)
        feet = (position[0] + 100, position[1], position[2])
        enemy = SimpleNamespace(identity=1, boss=False, feet=feet)
        initial = replace(frame_at(position), camera=camera, enemies=(enemy,))
        aligned = attack.aim_error(camera, (0, 0), feet)
        frames = [initial, replace(initial, tick=110),
                  replace(initial, tick=120, angles=aligned),
                  replace(initial, tick=130, playing=False, settled=True)]
        player = MacroPlayer()
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform') as reach,
              patch.object(attack, 'send_move_relative') as aim,
              patch.object(attack, 'send_button') as shoot):
            settled = attack.run_attack(Mock(), Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                        player=player, platform=target, panel_upgrades=False)
        self.assertTrue(settled)
        reach.assert_not_called()
        aim.assert_called_once_with(0, round(aligned[1] / initial.gains[1]))
        self.assertEqual(shoot.call_args_list, [call('left', True), call('left', False)])

    def test_station_attack_accepts_seventy_units_only_on_the_grounded_target_floor(self):
        target = (10084.45, 5810.07, 746.56)
        cases = ((69.9, 0, True, True), (70, 0, True, True), (70.1, 0, True, False),
                 (30, 12.1, True, False), (30, 0, False, False))
        for distance, height, grounded, accepted in cases:
            with self.subTest(distance=distance, height=height, grounded=grounded):
                position = (target[0] - distance, target[1], target[2] + height)
                initial = replace(frame_at(position), grounded=grounded)
                frames = [initial, replace(initial, tick=110),
                          replace(initial, tick=120, playing=False, settled=True)]
                with (patch.object(attack, 'read_frame', side_effect=frames),
                      patch.object(attack, 'desktop_key_down', return_value=False),
                      patch.object(attack, 'input_dispatcher', return_value=None),
                      patch.object(attack, 'sleep'),
                      patch.object(attack, '_reach_platform', side_effect=RuntimeError('继续到终点')) as reach,
                      patch.object(attack, 'send_button') as shoot):
                    def run():
                        return attack.run_attack(Mock(), Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                                 player=MacroPlayer(), platform=target, panel_upgrades=False)
                    if accepted:
                        self.assertTrue(run())
                        reach.assert_not_called()
                    elif grounded:
                        with self.assertRaisesRegex(RuntimeError, '继续到终点'):
                            run()
                        reach.assert_called_once()
                    else:
                        self.assertTrue(run())
                shoot.assert_not_called()

    def test_route_hands_off_only_after_the_final_waypoint_to_the_nearby_station(self):
        target = (10084.45, 5810.07, 746.56)
        near = (10059.36, 5793.45, 746.85)
        origin = (9000, 6000, 746.85)
        waypoints = ((9300, 6000, 746.56), (9600, 6000, 746.56), (9900, 5900, 746.56))
        frames = [frame_at(origin, tick=tick) for tick in (110, 120)]
        frames.extend(frame_at(near, tick=tick) for tick in (125, 130, 140, 150))
        player = MacroPlayer()
        reader = Mock()
        reader.snapshot_stable.return_value = SimpleNamespace(
            map_id=109000, dead=False, position=origin, yaw=0, pitch=0)
        dodge = Mock(geometry='geometry')

        def plan(request, _checkpoint):
            start, (end,) = request['start'], request['exits']
            points = [start]
            if end == target:
                points.append(tuple((a + b) / 2 for a, b in zip(start, end)))
            points.append((*end[:2], end[2] + 3.8))
            return {'target': list(end), 'points': points}

        dodge.worker.request.side_effect = plan

        def drive(context, route, **options):
            context.move(forward=True)
            options['on_progress'](None, len(route.points) - 2)
            context.move(dx=25)
            options['on_progress'](None, len(route.points) - 1)
            context.move(dx=25)
            self.fail('Final station must release movement before issuing another turn')

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(ssjj_navigation, 'follow_route', side_effect=drive),
              patch('macroflow.input.wininput.send_key') as keys,
              patch('macroflow.input.wininput.send_move_relative') as turns):
            result = attack._reach_platform(reader, Mock(), frame_at(origin), target, dodge,
                                            SnapshotChanged, player, attack.monotonic() + 30,
                                            waypoints=waypoints, battle_route=True)
        self.assertEqual(result, target)
        self.assertEqual(keys.call_args_list, [call(87, True), call(87, False)])
        turns.assert_called_once_with(25, 0)

    def test_combat_attempts_return_before_aiming_after_displacement(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        low = (*PLATFORM[:2], 746.85)
        target = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        frames = [frame_at(PLATFORM), replace(frame_at(low, tick=110), enemies=(target,))]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform', side_effect=RuntimeError('无法返回')) as reach,
              patch.object(attack, 'send_move_relative') as aim,
              patch.object(attack, 'send_button') as shoot):
            with self.assertRaisesRegex(RuntimeError, '无法返回'):
                attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                                  player=player, platform=PLATFORM, algorithm='astar')
        reach.assert_called_once()
        aim.assert_not_called()
        shoot.assert_not_called()

    def test_death_during_ascent_waits_for_respawn_then_returns_before_firing(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        ground = (8205, 8940, 746.85)
        target = SimpleNamespace(identity=1, boss=False, feet=(100, 0, 0))
        dead = replace(frame_at(ground, tick=120), alive=False, cursor_locked=False)
        respawn = frame_at(ground, tick=160)
        frames = [frame_at(ground), dead,
                  replace(dead, tick=130), replace(respawn, tick=150, grounded=False), respawn,
                  frame_at(PLATFORM, tick=170), replace(frame_at(PLATFORM, tick=180), enemies=(target,)),
                  replace(frame_at(PLATFORM, tick=190), playing=False)]
        events = Mock()
        events.navigate.side_effect = [RouteActorDead('死亡'), None]
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack, '_reach_platform', events.navigate),
              patch.object(attack, 'send_button', events.shoot)):
            attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                              player=player, platform=PLATFORM, algorithm='astar', aim_distance=20000)
        self.assertEqual([event[0] for event in events.mock_calls],
                         ['navigate', 'navigate', 'shoot', 'shoot'])
        self.assertEqual(events.navigate.call_args_list[-1].args[2], respawn)

    def test_aim_move_uses_short_poll_and_clicks_on_first_aligned_sample(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer()
        enemy = SimpleNamespace(identity=1, boss=False, feet=(50, 0, 0))
        nearby_boss = SimpleNamespace(identity=2, boss=True, feet=(0, 100, 0))
        enemies = (nearby_boss, enemy)
        frames = [frame_at(PLATFORM), replace(frame_at(PLATFORM, tick=110), enemies=enemies),
                  replace(frame_at(PLATFORM, tick=120), enemies=enemies, angles=(90, 0)),
                  replace(frame_at(PLATFORM, tick=130), playing=False)]
        events = Mock()
        clock = [0.0]

        def advance(seconds):
            clock[0] += seconds

        events.sleep.side_effect = advance
        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep', events.sleep),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'send_move_relative', events.aim),
              patch.object(attack, 'send_button', events.shoot)):
            attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                              player=player, platform=PLATFORM, algorithm='astar', aim_distance=20000)
        calls = events.mock_calls
        aimed = next(index for index, event in enumerate(calls) if event[0] == 'aim')
        shot = calls.index(call.shoot('left', True))
        events.aim.assert_called_once_with(-750, 0)
        self.assertLess(sum(event.args[0] for event in calls[aimed + 1:shot]
                            if event[0] == 'sleep'), .02)

    def test_upgrade_guard_only_allows_owned_panel_at_safe_current_position(self):
        reader = Mock()
        reader.is_foreground.return_value = True
        player = MacroPlayer(on_log=Mock())
        unlocked = replace(frame_at(PLATFORM, tick=130), cursor_locked=False)
        warning = attack.Hazard(39, PLATFORM, 100)
        ending = replace(frame_at(PLATFORM, tick=140), playing=False, settled=True)
        guards = [unlocked, unlocked, replace(unlocked, hazards=(warning,)),
                  replace(unlocked, session=(109000, 8)), replace(unlocked, grounded=False)]
        frame = frame_at(PLATFORM)
        clock = [0.0]

        def read(*_args, include_enemies=True):
            if not include_enemies:
                return guards.pop(0)
            return frames.pop(0)

        def advance(seconds):
            clock[0] += seconds

        enemy = SimpleNamespace(identity=1, boss=False, feet=(0, 100, 0))
        frames = [frame, frame_at(PLATFORM, tick=110),
                  replace(frame_at(PLATFORM, tick=120), enemies=(enemy,)), ending]

        def upgrade(read_growth, allowed, wait):
            self.assertFalse(allowed(False))
            self.assertTrue(allowed(True))
            for _ in range(3):
                self.assertFalse(allowed(True))
            return (1, 7)

        with (patch.object(attack, 'read_frame', side_effect=read),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep', side_effect=advance),
              patch.object(attack, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(attack, 'GROWTH_CHECK_SECONDS', 0.008),
              patch.object(attack, 'try_upgrade', side_effect=upgrade) as growth,
              patch.object(attack, 'send_button') as shoot,
              patch.object(attack, 'send_move_relative') as aim):
            attack.run_attack(reader, Mock(), SESSION, 60, SnapshotChanged, Mock(),
                              player=player, platform=PLATFORM, algorithm='astar')
        growth.assert_called_once()
        aim.assert_not_called()
        shoot.assert_not_called()
        player.on_log.assert_any_call('成长面板技能 1 已升至 7 级。')
        player.on_log.assert_any_call('已检测到本局结算。')

    def test_player_stop_releases_mouse_before_propagating(self):
        player = MacroPlayer()
        session = (109000, 7)
        target = SimpleNamespace(identity=1, boss=False, dead=False, feet=(100, 0, 0))
        frames = [attack.BattleFrame(session, True, True, tick, True,
                                     (0, 0, 0), (0, 0), (-.12, -.12), (target,))
                  for tick in (100, 110)]
        reader = Mock()
        reader.is_foreground.return_value = True

        def send(button, down):
            if down:
                player.stop_event.set()

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'send_button', side_effect=send) as button,
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep')):
            with self.assertRaises(PlaybackStopped):
                attack.run_attack(reader, Mock(), session, 60, RuntimeError, player=player, algorithm='astar')
        self.assertEqual(button.call_args_list, [call('left', True), call('left', False)])

    def test_pause_releases_mouse_before_waiting_for_resume(self):
        player = MacroPlayer()
        session = (109000, 7)
        target = SimpleNamespace(identity=1, boss=False, dead=False, feet=(100, 0, 0))
        frames = [attack.BattleFrame(session, True, True, tick, True,
                                     (0, 0, 0), (0, 0), (-.12, -.12), (target,))
                  for tick in (100, 110)]
        reader = Mock()
        reader.is_foreground.return_value = True
        events = []

        def send(button, down):
            events.append((button, down))
            if down:
                player.pause()

        def wait_while_paused():
            if player.paused:
                events.append('pause')
                raise PlaybackStopped()
            return 0

        with (patch.object(attack, 'read_frame', side_effect=frames),
              patch.object(attack, 'send_button', side_effect=send),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(player, 'wait_while_paused', side_effect=wait_while_paused),
              patch.object(attack, 'sleep')):
            with self.assertRaises(PlaybackStopped):
                attack.run_attack(reader, Mock(), session, 60, RuntimeError, player=player, algorithm='astar')
        self.assertEqual(events, [('left', True), ('left', False), 'pause'])

    def test_player_stop_closes_navigation_and_reader(self):
        player = MacroPlayer(on_log=Mock())
        reader = Mock()
        reader.is_foreground.return_value = True
        battle = Mock()
        battle.__enter__ = Mock(return_value=reader)
        battle.__exit__ = Mock(return_value=False)
        plugin = SimpleNamespace(__name__='memory', SSJJReader=Mock(return_value=battle),
                                 SnapshotChanged=RuntimeError)
        frame = frame_at(START)
        order = Mock()

        with (patch.object(attack, 'import_plugin', return_value=plugin),
              patch.object(attack, 'import_module', return_value=Mock()),
              patch.object(attack, 'verify_input_files'),
              patch.object(attack, 'read_frame', return_value=frame),
              patch.object(attack, 'desktop_key_down', return_value=False),
              patch.object(attack, 'input_dispatcher', return_value=None),
              patch.object(attack, 'sleep'),
              patch.object(attack.DodgePlanner, 'open') as open_dodge,
              patch.object(attack, 'run_attack', order.attack)):
            order.attack.side_effect = PlaybackStopped
            with self.assertRaises(PlaybackStopped):
                attack.run_mojin_plugin(player, target=PLATFORM)

        self.assertEqual([event[0] for event in order.mock_calls], ['attack'])
        self.assertIs(order.attack.call_args.kwargs['player'], player)
        self.assertEqual(order.attack.call_args.kwargs['platform'], PLATFORM)
        self.assertEqual(order.attack.call_args.args[3], attack.MATCH_TIMEOUT_SECONDS)
        self.assertGreater(order.attack.call_args.args[3], attack.DEFAULT_SECONDS)
        open_dodge.return_value.close.assert_called_once_with()
        battle.__exit__.assert_called_once()
