"""Exercise the automatic replay boundary without game, windows or input."""
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.services import workflow as engine
from macroflow.services.playback import PlaybackService


class WorkflowFailureRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.playback = PlaybackService(on_event=self.events.append)
        self.enterContext(patch.object(type(self.playback.player), '_execute_close_app'))
        self.enterContext(patch.object(engine, 'close_targets', return_value=[]))

        def record(_playback, error):
            if isinstance(error, AssertionError):
                raise error  # Fixture failures must fail the test instead of entering game recovery.

        self.enterContext(patch.object(PlaybackService, 'record_recoverable_failure', autospec=True,
                                      side_effect=record))

    def test_terminal_room_failure_replays_setup_with_old_owner_still_fenced(self):
        failure = ('同步大厅、冒险及房间状态持续异常：本局后台启动或战斗进程收尾尚未确认；'
                   '本局私有战斗尚未清理，未重启大厅')
        plugin = Mock(thread=None, navigation_active=False, cleanup_pending=True, closed=threading.Event())
        plugin.close.side_effect = lambda **_kwargs: plugin.closed.set()
        plugin.snapshot.return_value = {'running': False, 'workflow_terminal_failure': failure}
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 0, 'original_repeats': 1},
                               {'kind': 'plugin', 'plugin': 'adventure_rooms'}])

        def setup(*_args):
            self.assertIs(self.playback._adventure_plugin, plugin)
            self.assertEqual(plan.steps[0]['repeats'], 1)
            self.assertEqual(plugin.workflow_restart_reason, failure)
            plugin.stop_without_return.assert_called_once_with(abandon=True)
            plugin.close.assert_called_once_with(wait=False)
            self.playback.stop()
            return True

        with (patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin),
              patch('macroflow.execution.adventure_plugin.current_adventure_config',
                    return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}),
              patch.object(engine, '_run_module_step', side_effect=setup) as first):
            engine.run_workflow(self.playback, plan, start_index=1, include_global_modules=False)

        first.assert_called_once()
        self.assertIs(self.playback._adventure_plugin, plugin)
        self.assertTrue(any(failure in event.get('text', '') and '从第 1 行开始' in event['text']
                            for event in self.events))
        notices = [event for event in self.events if event['kind'] == 'workflow_restarted']
        self.assertEqual([event['detail'] for event in notices], [failure])

    def test_unexpected_script_module_and_plugin_errors_replay_from_row_one(self):
        for row, runner in (({'kind': 'script'}, '_run_script_step'),
                            ({'kind': 'module'}, '_run_module_step'),
                            ({'kind': 'plugin', 'plugin': 'game_server'}, '_run_plugin_step')):
            with self.subTest(row=row):
                playback = PlaybackService(on_event=self.events.append)
                step = dict(row, repeats=1, original_repeats=1)
                plan = Workflow(steps=[step])
                with patch.object(engine, runner, side_effect=[OSError('模拟运行时 I/O 故障'), True]) as run:
                    result = engine.run_workflow(playback, plan, include_global_modules=False)
                self.assertTrue(result['ok'])
                self.assertEqual(run.call_count, 2)

    def test_replay_preparation_failure_retries_before_touching_first_row(self):
        order = []
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])

        def prepare(*_args, **_kwargs):
            order.append('prepare')
            if order.count('prepare') < 3:
                raise RuntimeError('后台进程尚未退出')

        def row(*_args):
            if not order:
                order.append('initial')
                raise OSError('初次执行故障')
            order.append('first')
            return True

        with (patch.object(engine, '_prepare_workflow_replay', side_effect=prepare),
              patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(engine, '_run_module_step', side_effect=row)):
            result = engine.run_workflow(self.playback, plan, include_global_modules=False)

        self.assertTrue(result['ok'])
        self.assertEqual(order, ['initial', 'prepare', 'prepare', 'prepare', 'first'])
        notices = [event for event in self.events if event['kind'] == 'workflow_restarted']
        self.assertEqual(len(notices), 1)
        self.assertIn('后台进程尚未退出', notices[0]['detail'])

    def test_attachment_timeout_replays_without_replacing_the_unreleased_owner(self):
        failure = '私有会话未确认退出'
        plugin = Mock(thread=None, navigation_active=False, cleanup_pending=True,
                      closed=threading.Event())
        plugin.retired_lobby_exited.return_value = False
        plugin.snapshot.return_value = {'running': False, 'workflow_terminal_failure': failure}
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        attempts = 0

        def setup(*_args):
            nonlocal attempts
            attempts += 1
            self.assertIs(self.playback._adventure_plugin, plugin)
            if attempts == 2:
                self.playback.stop()
            return True

        with (patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin) as create,
              patch('macroflow.execution.adventure_plugin.current_adventure_config',
                    return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}),
              patch.object(engine, '_ADVENTURE_HANDOFF_SECONDS', 0),
              patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(engine, '_run_module_step', side_effect=setup)):
            result = engine.run_workflow(self.playback, plan, start_index=1, include_global_modules=False)

        self.assertFalse(result['ok'])
        self.assertEqual(attempts, 2)
        create.assert_called_once()
        plugin.retry_cleanup.assert_called_once()
        self.assertTrue(any('旧大厅原生会话仍未释放' in event.get('text', '') for event in self.events))

    def test_explicit_room_replay_retries_a_still_fenced_handoff_in_test_mode(self):
        failure = '同步大厅、冒险及房间状态持续异常：本局后台启动或战斗进程收尾尚未确认'
        plugin = Mock(thread=None, navigation_active=False, cleanup_pending=True,
                      closed=threading.Event(), workflow_restart_reason=failure)
        plugin.retired_lobby_exited.return_value = False
        plugin.snapshot.return_value = {'running': True, 'workflow_restart_reason': failure}
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        setup_runs = []

        def setup(*_args):
            self.assertIs(self.playback._adventure_plugin, plugin)
            setup_runs.append(self.playback._current_workflow_row)
            if len(setup_runs) == 2:
                self.playback.stop()
            return True

        with (patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin) as create,
              patch('macroflow.execution.adventure_plugin.current_adventure_config',
                    return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}),
              patch.object(engine, '_ADVENTURE_HANDOFF_SECONDS', 0),
              patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', 0),
              patch.object(engine, '_run_module_step', side_effect=setup)):
            result = engine.run_workflow(self.playback, plan, start_index=1, test_mode=True,
                                         include_global_modules=False)

        self.assertEqual(result, {'ok': False, 'detail': '工作流已停止'})
        self.assertEqual(setup_runs, [1, 1])
        create.assert_called_once()
        plugin.stop_without_return.assert_called_once_with(abandon=True)
        plugin.close.assert_called_once_with(wait=False)
        plugin.retry_cleanup.assert_called_once()
        replays = [event['text'] for event in self.events if '从第 1 行开始' in event.get('text', '')]
        self.assertEqual(len(replays), 2)
        self.assertIn(failure, replays[0])
        self.assertIn('旧大厅原生会话仍未释放', replays[1])
        self.assertFalse(any(event['kind'] == 'workflow_restarted' for event in self.events))

    def test_pause_defers_replay_until_resumed(self):
        waiting = threading.Event()
        replayed = threading.Event()
        plan = Workflow(steps=[{'kind': 'module'}])

        def emit(event):
            if '重新执行工作流' in event.get('text', ''):
                waiting.set()

        self.playback.on_event = emit

        def step(*_args):
            if not waiting.is_set():
                self.playback.pause()
                raise OSError('临时错误')
            replayed.set()
            return True

        with (patch.object(engine, '_run_module_step', side_effect=step),
              patch.object(engine, '_WORKFLOW_REPLAY_INTERVAL', .01)):
            self.assertTrue(self.playback.start_workflow(plan, include_global_modules=False))
            try:
                self.assertTrue(waiting.wait(2))
                self.assertFalse(replayed.wait(.15))
                self.playback.resume()
                self.assertTrue(replayed.wait(2))
                self.assertTrue(self.playback.wait(2))
            finally:
                self.playback.stop()

    def test_user_stop_during_recovery_wait_prevents_retry(self):
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])

        def stop_at_wait(_seconds):
            self.playback.stop()
            return True

        with (patch.object(engine, '_run_module_step', side_effect=OSError('临时错误')) as row,
              patch.object(self.playback.player.stop_event, 'wait', side_effect=stop_at_wait)):
            result = engine.run_workflow(self.playback, plan, include_global_modules=False)

        self.assertFalse(result['ok'])
        row.assert_called_once()
        self.assertFalse(any(event['kind'] == 'workflow_restarted' for event in self.events))

    def test_watchdog_handoff_cancel_does_not_publish_a_replay(self):
        plan = Workflow(steps=[{'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}])
        self.playback.on_adventure_attach_relaunch = Mock(side_effect=lambda *_: self.playback.stop())

        def request_relaunch(*_args):
            engine._restart_after_plugin_failure(
                self.playback, '冒险自动进房', '后台通信尚未就绪', adventure_attach_relaunch=True)
            return True

        with (patch.object(engine, '_run_plugin_step', side_effect=request_relaunch) as row,
              patch.object(engine, '_wait_before_replay')):
            result = engine.run_workflow(self.playback, plan, include_global_modules=False)

        self.assertFalse(result['ok'])
        row.assert_called_once()
        self.playback.on_adventure_attach_relaunch.assert_called_once_with(plan, '后台通信尚未就绪')
        self.assertFalse(any(event['kind'] == 'workflow_restarted' for event in self.events))

    def test_external_replay_reason_is_emitted_once_at_worker_entry(self):
        plan = Workflow(name='重新接管', steps=[{'kind': 'module', 'repeats': 1}])
        with patch.object(engine, '_run_module_step', return_value=True):
            self.assertTrue(self.playback.start_workflow(
                plan, restart_generation=0, manual_start=False,
                restart_reason='看门狗恢复了中断的工作流', include_global_modules=False))
            self.assertTrue(self.playback.wait(2))
        kinds = [event['kind'] for event in self.events]
        self.assertEqual(kinds.count('workflow_restarted'), 1)
        self.assertLess(kinds.index('workflow_restarted'), kinds.index('workflow_step'))
        restart = self.events[kinds.index('workflow_restarted')]
        self.assertEqual(restart['label'], '重新接管')
        self.assertEqual(restart['detail'], '看门狗恢复了中断的工作流')
        self.assertEqual(restart['workflow_id'], id(plan))

    def test_test_run_reports_exception_without_auto_replaying_an_ordinary_row(self):
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])
        with (patch.object(engine, '_run_module_step', side_effect=OSError('临时错误')) as row,
              self.assertRaisesRegex(OSError, '临时错误')):
            engine.run_workflow(self.playback, plan, test_mode=True, include_global_modules=False)
        row.assert_called_once()
