"""Headless achievement plugin contracts; never connect to a game."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.season_weekly import timestamp
from macroflow.services.participation_weekly import ParticipationWeeklyClient, ParticipationWeeklyPlugin
from macroflow.services.season_weekly import SeasonWeeklyService


def catalog():
    tasks = [dict(id=i, type=kind, targetValue=target, mode_id=mode,
                  min_seconds=seconds, period='2026-12-11|2026-12-18')
             for i, kind, target, mode, seconds in [
                 (1, 104, 1, 3, 180), (2, 104, 3, 3, 180),
                 (3, 104, 3, 15, 300), (4, 803, 300, None, 0),
                 (5, 104, 1, 19, 180)]]
    return dict(modes=[dict(id=i, label=str(i)) for i in (3, 15, 19)],
                seasons=[dict(start='2026-12-01', end='2027-01-01',
                              task_ids=[r['id'] for r in tasks])],
                tasks={str(r['id']): r for r in tasks})


class ParticipationWeeklyTests(unittest.TestCase):
    def client(self):
        client = ParticipationWeeklyClient(catalog=catalog(), clock=lambda: 0, timeout=.01)
        client.server_ms, client.server_at = timestamp('2026-12-16'), 0
        return client

    def test_selects_ids_not_display_names_and_retains_real_durations(self):
        client = self.client()
        self.assertEqual([r['id'] for r in client.tasks()], [1, 2, 3])
        self.assertEqual(client.tasks()[-1]['min_seconds'], 300)
        client.catalog['seasons'][0]['name'] = 'new display name'
        self.assertEqual([r['id'] for r in client.tasks()], [1, 2, 3])

    def test_expired_catalog_never_means_completed(self):
        client = self.client()
        client.server_ms = timestamp('2027-02-01')
        with self.assertRaisesRegex(RuntimeError, '更新目录'):
            client.tasks()

    def test_claims_only_ready_participation_milestones(self):
        client = self.client()
        client.progress = {1: 1, 2: 2, 3: 3, 4: 300, 5: 1}
        client.claimed = {1}
        self.assertEqual(client.claimable_tasks(), [3])

    def test_targets_do_not_sum_one_and_three_round_milestones(self):
        client = self.client()
        client.progress = {1: 1, 2: 1, 3: 0}
        plugin = ParticipationWeeklyPlugin(client=client)
        plugin.task_rows = client.tasks()
        targets, progress, minimum = plugin._targets()
        self.assertEqual((targets[3], progress[3]), (3, 1))
        self.assertEqual(minimum[15], 300)

    def test_stop_cancels_tick_without_any_account_attach(self):
        client = self.client()
        plugin = ParticipationWeeklyPlugin(client=client)
        plugin.start(listen=False)
        plugin.stop()
        plugin._attach_account = Mock()
        plugin.tick()
        plugin._attach_account.assert_not_called()
        self.assertTrue(client.stopped.is_set())

    def test_cli_help_does_not_construct_plugin(self):
        from tools.run_participation_weekly import main
        with patch('tools.run_participation_weekly.ParticipationWeeklyPlugin') as factory:
            with self.assertRaises(SystemExit) as result:
                main(['--help'])
        self.assertEqual(result.exception.code, 0)
        factory.assert_not_called()

    def test_stop_during_pid_lookup_never_constructs_or_attaches_bridge(self):
        client = self.client()
        plugin = ParticipationWeeklyPlugin(client=client)
        plugin.start(listen=False)
        def find_pid():
            plugin.stop()
            return 42
        with patch('macroflow.services.participation_weekly.lobby_pid', side_effect=find_pid), \
             patch('macroflow.services.participation_weekly.AdventureBridge') as factory:
            plugin.tick()
        factory.assert_not_called()
        self.assertFalse(plugin.running)
        self.assertTrue(client.stopped.is_set())

    def test_stop_during_construction_or_connection_never_probes(self):
        for phase in ('construct', 'connect'):
            with self.subTest(phase=phase):
                client = self.client()
                plugin = ParticipationWeeklyPlugin(client=client)
                plugin.start(listen=False)
                bridge = Mock(session=object(), master_socket=None)
                def construct(*args, **kwargs):
                    if phase == 'construct':
                        plugin.stop()
                    else:
                        bridge.connect.side_effect = lambda *args, **kwargs: plugin.stop()
                    return bridge
                with patch('macroflow.services.participation_weekly.lobby_pid', return_value=42), \
                     patch('macroflow.services.participation_weekly.AdventureBridge', side_effect=construct):
                    plugin.tick()
                if phase == 'construct':
                    bridge.connect.assert_not_called()
                else:
                    bridge.connect.assert_called_once_with(42, stopped=client.stopped)
                bridge.probe_master.assert_not_called()
                self.assertTrue(client.stopped.is_set())

    def test_dead_session_retires_without_cancelling_the_new_read_generation(self):
        client = self.client()
        old = client.bridge = Mock(session=None)
        client.progress = {2: 2}
        plugin = ParticipationWeeklyPlugin(client=client)
        plugin.start(listen=False)
        new = Mock(session=object(), master_socket=None)
        with patch('macroflow.services.participation_weekly.lobby_pid', return_value=42), \
             patch('macroflow.services.participation_weekly.AdventureBridge', return_value=new):
            plugin.tick()
        old.close.assert_called_once()
        self.assertFalse(client.stopped.is_set())
        self.assertEqual(client.progress, {})
        self.assertIsNone(client.tasks_context)
        new.connect.assert_called_once_with(42, stopped=client.stopped)
        new.probe_master.assert_called_once_with(client.stopped)

    def test_disabled_real_room_protocol_keeps_refreshing_then_claims_once(self):
        from macroflow.execution.adventure_protocol import encode_rpc
        client = self.client()
        client.catalog['tasks']['3']['type'] = 803
        now, done, claimed, writes = [0.], {1: 1, 2: 2}, {1}, []
        client.clock = lambda: now[0]

        def receive(name, *values):
            client.receive(dict(functionName=name, parameters=list(values)), channel_kind='master')

        def send(role, name, params, stopped, **kwargs):
            # Use the real encoder, including its deliberate room-operation prohibition.
            encode_rpc(name, params)
            writes.append(name)
            if name == 'syncServerTime':
                receive('callBackSyncServerTime', timestamp('2026-12-16'))
            elif name == 'getActivityDrawTasks':
                receive('callbackGetActivityDrawTasks',
                        {str(i): dict(taskInfo=dict(id=i, targetValue=1 if i == 1 else 3), value=v)
                         for i, v in done.items()}, list(claimed))
            elif name == 'completeTask':
                claimed.add(params[0])
                receive('callbackCompleteRpgTask', 1, params[0], [])
            else:
                self.fail(name)

        client.bridge = SimpleNamespace(session=object(), master_socket='master', normal_socket=None,
                                        global_socket=None, socket_tokens={'master': 1}, send=send)
        plugin = ParticipationWeeklyPlugin(client=client, clock=lambda: now[0])
        plugin.start(listen=False)
        plugin.tick()
        self.assertTrue(plugin.running)
        self.assertIn('未指定 --routes', plugin.status)
        self.assertIn('1 场', plugin.status)
        before = list(writes)
        plugin.tick()
        self.assertEqual(writes, before)
        now[0] = 15
        plugin.tick()
        self.assertTrue(plugin.running)
        self.assertEqual(writes.count('getActivityDrawTasks'), 2)
        done[2] = 3
        now[0] = 30
        plugin.tick()
        self.assertTrue(plugin.completed_run)
        self.assertFalse(plugin.running)
        self.assertEqual(writes.count('completeTask'), 1)
        plugin.tick()
        self.assertEqual(writes.count('completeTask'), 1)

    def test_cli_check_is_offline_and_never_constructs_plugin(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tools.run_participation_weekly import main
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'catalog.json'
            path.write_text(json.dumps(catalog()), encoding='utf8')
            with patch('tools.run_participation_weekly.time.time', return_value=timestamp('2026-12-16') / 1000), \
                 patch('tools.run_participation_weekly.ParticipationWeeklyPlugin') as factory:
                self.assertEqual(main(['--check', '--catalog', str(path)]), 0)
            factory.assert_not_called()


class NativeRouteScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.client = ParticipationWeeklyClient(catalog=catalog(), clock=lambda: self.now)
        self.client.server_ms, self.client.server_at = timestamp('2026-12-16'), 0
        self.client.progress = {1: 1, 2: 2, 3: 2}
        self.client.claimed = {1}
        self.client.bridge = SimpleNamespace(pid=42, session=object(), master_socket='master',
            normal_socket=None, global_socket=None, socket_tokens={'master': 1}, adventure_user_id='u1')
        self.routes = Mock(modes={3, 15})
        self.plugin = ParticipationWeeklyPlugin(client=self.client, routes=self.routes, clock=lambda: self.now)
        def refresh():
            self.client.sequences['tasks'] += 1
            self.client.tasks_context = self.client.mutation_context()
        self.client.refresh = Mock(side_effect=refresh)
        def claim(**kwargs):
            self.client.claimed.update(self.client.claimable_tasks())
        self.client.claim_ready = Mock(side_effect=claim)
        self.plugin.start(listen=False)
        self.find = self.enterContext(patch(
            'macroflow.services.participation_weekly.AdventureBattleExit.find_battle', return_value=None))

        self.process = self.enterContext(patch(
            'macroflow.services.participation_weekly.psutil.Process',
            side_effect=lambda pid: Mock(**{'create_time.return_value': 123.})))

    def battle(self, pid=81):
        return pid

    def test_two_modes_run_once_each_then_claim_only_after_fresh_progress(self):
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)
        self.assertEqual(self.routes.play.call_args.args[:2], (42, 3))
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)
        self.find.return_value = self.battle()
        self.now = 1
        self.plugin.tick()
        self.client.progress[2] = 3
        self.now = 15
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)
        self.find.return_value = None
        self.now = 16
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['phase'], 'progress')
        self.assertEqual(self.routes.play.call_count, 1)
        # Even already observed progress needs a new post-exit query.
        self.plugin.tick()
        self.assertIsNone(self.plugin.route_round)
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 2)
        self.assertEqual(self.routes.play.call_args.args[:2], (42, 15))
        self.find.return_value = self.battle(82)
        self.plugin.tick()
        self.find.return_value = None
        self.plugin.tick()
        self.client.progress[3] = 3
        self.plugin.tick()
        self.assertTrue(self.plugin.completed_run)
        self.assertEqual(self.client.claimed, {1, 2, 3})
        self.assertEqual(self.routes.play.call_count, 2)

    def test_existing_battle_prevents_native_route(self):
        self.find.return_value = self.battle()
        self.plugin.tick()
        self.routes.play.assert_not_called()
        self.assertTrue(self.plugin.running)

    def test_stop_during_route_preserves_fence_and_cannot_restart(self):
        def play(pid, mode, stopped):
            self.plugin.stop()
            self.assertTrue(stopped.is_set())
        self.routes.play.side_effect = play
        self.plugin.tick()
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)
        with self.assertRaisesRegex(RuntimeError, '未确认'):
            self.plugin.start(listen=False)

    def test_launch_timeout_stops_without_repeat(self):
        self.plugin.tick()
        self.now = 121
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.assertIn('未确认战斗启动', self.plugin.status)
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)

    def test_no_progress_after_exit_never_rejoins(self):
        self.plugin.tick()
        self.find.return_value = self.battle()
        self.plugin.tick()
        self.find.return_value = None
        self.plugin.tick()
        self.now = 121
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.assertIn('参与进度未增加', self.plugin.status)
        self.assertEqual(self.routes.play.call_count, 1)

    def test_route_failure_is_not_a_retryable_read_failure(self):
        self.routes.play.side_effect = OSError('native error')
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)

    def test_account_change_stops_but_normal_channel_change_is_allowed(self):
        self.plugin.tick()
        self.client.bridge.normal_socket = 'normal'
        self.client.bridge.socket_tokens['normal'] = 2
        self.plugin.tick()
        self.assertTrue(self.plugin.running)
        self.client.bridge.adventure_user_id = 'u2'
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.assertEqual(self.routes.play.call_count, 1)

    def test_unmapped_mode_stops_before_sending_any_route(self):
        self.routes.modes = {15}
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.routes.play.assert_not_called()

    def test_existing_battle_exit_requires_a_new_task_snapshot(self):
        self.find.return_value = self.battle()
        self.plugin.tick()
        self.find.return_value = None
        self.plugin.tick()
        self.routes.play.assert_not_called()
        self.plugin.tick()
        self.routes.play.assert_called_once()

    def test_launch_timeout_starts_after_route_returns(self):
        self.routes.play.side_effect = lambda *args: setattr(self, 'now', 400.)
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['until'], 520.)
        self.now = 401.
        self.plugin.tick()
        self.assertTrue(self.plugin.running)

    def test_interrupted_route_without_stop_terminates_instead_of_retry(self):
        self.routes.play.side_effect = InterruptedError('context')
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.plugin.tick()
        self.assertEqual(self.routes.play.call_count, 1)

    def test_refused_server_state_stops_before_route(self):
        self.client.phase = 'failed'
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.routes.play.assert_not_called()

    def test_cli_read_only_check_cannot_start_routes_or_calibration(self):
        from tools.run_participation_weekly import main
        for option in ('--calibrate', '--routes'):
            with self.subTest(option=option), \
                 patch('tools.run_participation_weekly.ParticipationWeeklyPlugin') as factory:
                with self.assertRaises(SystemExit) as result:
                    main(['--check', option, 'not-opened.json'])
                self.assertEqual(result.exception.code, 2)
                factory.assert_not_called()

    def test_integer_pid_identity_reuse_stops_without_replaying_route(self):
        self.plugin.tick()
        self.find.return_value = 81
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['battle'], (81, 123.))
        self.process.side_effect = lambda pid: Mock(**{'create_time.return_value': 124.})
        self.plugin.tick()
        self.assertFalse(self.plugin.running)
        self.assertIn('战斗进程已替换', self.plugin.status)
        self.assertEqual(self.routes.play.call_count, 1)

    def test_vanished_pid_during_identity_lookup_preserves_round_fence(self):
        import psutil
        self.plugin.tick()
        self.find.return_value = 81
        self.process.side_effect = psutil.NoSuchProcess(81)
        self.plugin.tick()
        self.assertTrue(self.plugin.running)
        self.assertEqual(self.plugin.route_round['phase'], 'starting')
        self.assertEqual(self.routes.play.call_count, 1)
        self.process.side_effect = lambda pid: Mock(**{'create_time.return_value': 123.})
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['phase'], 'battle')
        self.process.side_effect = psutil.NoSuchProcess(81)
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['phase'], 'battle')
        self.assertTrue(self.plugin.running)
        self.find.return_value = None
        self.plugin.tick()
        self.assertEqual(self.plugin.route_round['phase'], 'progress')
        self.assertEqual(self.routes.play.call_count, 1)

    def test_cli_calibrate_only_current_three_round_modes(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tools.run_participation_weekly import main
        with TemporaryDirectory() as folder:
            p = Path(folder) / 'catalog.json'
            p.write_text(json.dumps(catalog()), encoding='utf8')
            with patch('tools.run_participation_weekly.time.time', return_value=timestamp('2026-12-16') / 1000), \
                 patch('macroflow.execution.weekly_routes.calibrate') as calibrate, \
                 patch('tools.run_participation_weekly.ParticipationWeeklyPlugin') as plugin:
                self.assertEqual(main(['--calibrate', str(Path(folder) / 'routes.json'),
                                       '--catalog', str(p)]), 0)
            calibrate.assert_called_once_with(Path(folder) / 'routes.json', {3: '3', 15: '15'})
            plugin.assert_not_called()


if __name__ == '__main__':
    unittest.main()
