"""Weekly GUI session contracts without game or visible windows."""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.weekly_session import WeeklySession


CATALOG = {'modes': [{'id': 3, 'label': '模式名称会变化'}]}
TASKS = [
    dict(id=7, type=104, mode_id=3, targetValue=1, min_seconds=180,
         period='2026-12-11|2026-12-18'),
    dict(id=8, type=104, mode_id=3, targetValue=3, min_seconds=180,
         period='2026-12-11|2026-12-18'),
]


class FakePlugin:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.running = False
        self.completed_run = False
        self.route_round = None
        self.route_blocked = False
        self.tasks_generation = None
        self.task_rows = []
        self.status = '待同步'
        self.client = SimpleNamespace(
            catalog=CATALOG, generation=0, server_ms=None,
            unknown=False, stopped=threading.Event(),
            condition=threading.RLock(), claimed={7},
            task_value=lambda row: 1,
            close=Mock())
        self.attached = threading.Event()
        self.refresh_calls = []
        self.tick_calls = 0

    def start(self, *, listen):
        assert listen is False
        self.running = True
        self.client.stopped.clear()

    def _attach_account(self, current):
        self.attached.set()
        return current()

    def _refresh_tasks(self, current, *, claim):
        self.refresh_calls.append(claim)
        self.task_rows = TASKS
        self.tasks_generation = 0
        self.client.server_ms = 1

    def tick(self):
        self.tick_calls += 1
        self._refresh_tasks(lambda: True, claim=True)
        self.status = '未指定 --routes，当前仅同步与领奖；尚缺：2场'
        self.running = False

    def stop(self):
        self.running = False
        self.client.stopped.set()


class WeeklySessionTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        def factory(**kwargs):
            plugin = FakePlugin(**kwargs)
            self.created.append(plugin)
            return plugin
        self.enterContext(patch('macroflow.services.weekly_session.ParticipationWeeklyPlugin',
                                side_effect=factory))

    def wait(self, session):
        until = time.monotonic() + 3
        while session.snapshot()['busy'] and time.monotonic() < until:
            time.sleep(.005)
        self.assertFalse(session.snapshot()['busy'], session.snapshot())

    def test_initial_rows_are_unconfirmed_and_snapshot_is_detached(self):
        session = WeeklySession()
        state = session.snapshot()
        self.assertTrue(state['modes'])
        self.assertTrue(all(row['done'] is None for row in state['modes']))
        state['modes'].clear()
        self.assertTrue(session.snapshot()['modes'])

    def test_sync_is_one_read_without_claims_routes_or_tick(self):
        session = WeeklySession()
        session.sync()
        self.wait(session)
        plugin = self.created[0]
        self.assertEqual(plugin.refresh_calls, [False])
        self.assertEqual(plugin.tick_calls, 0)
        self.assertIsNone(plugin.kwargs['routes'])
        self.assertEqual(session.snapshot()['modes'][0]['done'], 1)
        self.assertEqual(session.snapshot()['modes'][0]['reward'], '部分已领取')
        self.assertIn('未领奖', session.snapshot()['status'])
        plugin.client.close.assert_called_once()

    def test_default_start_only_passes_no_routes_and_translates_cli_status(self):
        session = WeeklySession()
        session.start()
        self.wait(session)
        self.assertIsNone(self.created[0].kwargs['routes'])
        self.assertEqual(self.created[0].tick_calls, 1)
        self.assertNotIn('--routes', session.snapshot()['status'])
        self.assertIn('仅同步', session.snapshot()['status'])

    def test_explicit_routes_are_passed_unchanged(self):
        session = WeeklySession()
        routes = object()
        session.start(routes)
        self.wait(session)
        self.assertIs(self.created[0].kwargs['routes'], routes)

    def test_cleanup_blocks_reentry_but_stop_and_snapshot_do_not_wait(self):
        release = threading.Event()
        closed = threading.Event()
        original = FakePlugin.tick
        def tick(plugin):
            original(plugin)
            plugin.client.close.side_effect = lambda: (closed.set(), release.wait(2))
        with patch.object(FakePlugin, 'tick', tick):
            session = WeeklySession()
            session.start()
            self.assertTrue(closed.wait(1))
            try:
                started = time.monotonic()
                session.stop()
                session.snapshot()
                self.assertLess(time.monotonic() - started, .1)
                with self.assertRaisesRegex(RuntimeError, '收尾'):
                    session.sync()
            finally:
                release.set()
            self.wait(session)
        session.sync()
        self.wait(session)
        self.assertEqual(len(self.created), 2)

    def test_close_permanently_prevents_restart(self):
        session = WeeklySession()
        session.close()
        with self.assertRaisesRegex(RuntimeError, '关闭'):
            session.start()

    def test_busy_owner_prevents_any_attach(self):
        session = WeeklySession(busy_provider=lambda: True)
        with self.assertRaisesRegex(RuntimeError, '占用'):
            session.sync()
        self.assertEqual(self.created, [])

    def test_unknown_claim_or_unconfirmed_round_latches_restart_fence(self):
        for kind in ['unknown', 'round', 'cleanup']:
            with self.subTest(kind=kind):
                def tick(plugin):
                    plugin.running = False
                    if kind == 'unknown':
                        plugin.client.unknown = True
                    elif kind == 'round':
                        plugin.route_round = {'phase': 'starting'}
                    else:
                        plugin.client.close.side_effect = RuntimeError('private native detail')
                with patch.object(FakePlugin, 'tick', tick):
                    session = WeeklySession()
                    session.start()
                    self.wait(session)
                    with self.assertRaises(RuntimeError):
                        session.start()
                    self.assertNotIn('private native', session.snapshot()['status'])

    def test_stop_during_attach_never_refreshes_or_clears_cancellation(self):
        entered, release = threading.Event(), threading.Event()
        def attach(plugin, current):
            entered.set()
            release.wait(2)
            return True
        with patch.object(FakePlugin, '_attach_account', attach):
            session = WeeklySession()
            session.sync()
            self.assertTrue(entered.wait(1))
            session.stop()
            self.assertTrue(self.created[0].client.stopped.is_set())
            release.set()
            self.wait(session)
            self.assertEqual(self.created[0].refresh_calls, [])

    def test_async_error_is_sanitized_and_cleanup_runs(self):
        with patch.object(FakePlugin, '_attach_account', side_effect=ValueError('secret-token')):
            session = WeeklySession()
            session.sync()
            self.wait(session)
            self.assertIn('ValueError', session.snapshot()['status'])
            self.assertNotIn('secret', session.snapshot()['status'])
            self.created[0].client.close.assert_called_once()

    def test_missing_catalog_does_not_break_ui_construction(self):
        with patch('macroflow.services.weekly_session.load_catalog', side_effect=ValueError('private')):
            session = WeeklySession()
        self.assertEqual(session.snapshot()['modes'], [])
        self.assertIn('目录不可用', session.snapshot()['status'])
        self.assertNotIn('private', session.snapshot()['status'])

    def test_completed_real_plugin_preserves_final_progress_after_stop_generation(self):
        from macroflow.services.participation_weekly import ParticipationWeeklyPlugin
        from tests.test_participation_weekly import catalog
        from macroflow.execution.season_weekly import timestamp
        def factory(**kwargs):
            plugin = ParticipationWeeklyPlugin(catalog=catalog(), **kwargs)
            client = plugin.client
            client.server_ms, client.server_at = timestamp('2026-12-16'), client.clock()
            client.bridge = SimpleNamespace(session=object(), master_socket='master',
                normal_socket=None, socket_tokens={'master': 1})
            client.claimed = {row['id'] for row in client.catalog['tasks'].values()}
            client.refresh = Mock()
            client.close = Mock()
            plugin._attach_account = Mock(return_value=True)
            self.created.append(plugin)
            return plugin
        with patch('macroflow.services.weekly_session.ParticipationWeeklyPlugin', side_effect=factory):
            session = WeeklySession()
            session.start()
            self.wait(session)
        plugin = self.created[-1]
        self.assertTrue(plugin.completed_run, session.snapshot())
        self.assertNotEqual(plugin.tasks_generation, plugin.client.generation)
        self.assertTrue(all(row['done'] == 3 and row['reward'] == '已领取'
                            for row in session.snapshot()['modes']))
        self.assertEqual(session.snapshot()['period'], '2026-12-11 – 2026-12-17')

    def test_blocked_mutation_still_allows_read_only_sync_after_successful_cleanup(self):
        def tick(plugin):
            plugin.running = False
            plugin.client.unknown = True
        with patch.object(FakePlugin, 'tick', tick):
            session = WeeklySession()
            session.start()
            self.wait(session)
        session.sync()
        self.wait(session)
        self.assertEqual(self.created[-1].refresh_calls, [False])
        with self.assertRaisesRegex(RuntimeError, '未确认'):
            session.start()

    def test_stop_during_factory_cannot_be_cleared_by_start(self):
        entered, release = threading.Event(), threading.Event()
        plugin = FakePlugin()
        def factory(**kwargs):
            entered.set()
            release.wait(2)
            return plugin
        with patch('macroflow.services.weekly_session.ParticipationWeeklyPlugin', side_effect=factory):
            session = WeeklySession()
            session.start()
            self.assertTrue(entered.wait(1))
            session.stop()
            release.set()
            self.wait(session)
        self.assertFalse(plugin.running)
        self.assertEqual(plugin.tick_calls, 0)


if __name__ == '__main__':
    unittest.main()
