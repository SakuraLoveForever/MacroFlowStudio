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
        self.assertIn('自动进房不可用', plugin.status)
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


if __name__ == '__main__':
    unittest.main()
