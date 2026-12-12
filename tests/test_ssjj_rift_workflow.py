"""Run Dimensional Rift as an owned workflow step without live game connections."""
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution.adventure_bridge import GameRuntimeFailure
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import (
    _ForegroundMinimizer,
    _run_plugin_step,
    _wait_for_adventure_attachment,
    run_workflow,
)


STEP = {'kind': 'plugin', 'plugin': 'ssjj_rift', 'repeats': 1}
FAILURE = 'getClientRpgUserInfo：未收到原生发送回执。请求结果未知，已停止且不会重发'
RECEIPT_FAILURE = ('失败步骤：同步大厅、冒险及房间状态；检测结果：getClientRpgUserInfo：'
                   '未收到原生发送回执。请求结果未知，已禁用当前会话发送')


class RiftWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.plugin = Mock(thread=None, navigation_active=False, cleanup_pending=False, owns_game_resources=False,
                           closed=threading.Event())
        self.plugin.snapshot.return_value = {'running': False, 'status': FAILURE}
        self.create_plugin = Mock(return_value=self.plugin)
        self.legacy_factory = stack.enter_context(patch(
            'macroflow.execution.ssjj_rift_plugin.RiftRoomPlugin', side_effect=self.create_plugin))
        self.private_factory = stack.enter_context(patch(
            'macroflow.execution.ssjj_private_rift_plugin.PrivateRiftRoomPlugin', side_effect=self.create_plugin))
        self.saved = {'chapters': {'12600': {'difficulty_ids': [1260041], 'stay_minutes': 17},
                                   '12110': {'enabled': False, 'stay_minutes': 41}}}
        stack.enter_context(patch('macroflow.core.storage.load_app_settings', return_value={'ssjj_rift': self.saved}))
        self.playback = SimpleNamespace(player=MacroPlayer(), paused=False, _heartbeat=Mock(), _emit=Mock(),
                                        _request_restart=Mock(return_value=True),
                                        _defer_workflow_restart=Mock(return_value=True))

    def test_native_handoff_wait_expires_without_replacing_the_previous_owner(self):
        self.plugin.thread = Mock()
        self.plugin.thread.is_alive.return_value = True
        self.plugin.retired_lobby_exited.return_value = False
        self.playback._adventure_plugin = self.plugin

        with patch('macroflow.services.workflow._ADVENTURE_HANDOFF_SECONDS', 0, create=True):
            with self.assertRaisesRegex(RuntimeError, '旧大厅原生会话仍未释放'):
                _wait_for_adventure_attachment(self.playback)

        self.assertIs(self.playback._adventure_plugin, self.plugin)
        self.create_plugin.assert_not_called()

    def test_native_handoff_wait_handles_global_guards_before_attach(self):
        hit = {'guard_key': 'expired'}
        self.playback.player.on_guard_poll = Mock(return_value=hit)
        with patch('macroflow.services.workflow.adventure_cleanup_blocker', side_effect=['旧会话处理中', '']), \
                patch.object(self.playback.player.stop_event, 'wait', return_value=False), \
                patch.object(self.playback.player, 'handle_guard_hit') as handle:
            _wait_for_adventure_attachment(self.playback)
        # The shared boundary polls again to bound a persistently matching guard,
        # but must execute that guard only once before returning to attachment.
        self.assertEqual(self.playback.player.on_guard_poll.call_count, 2)
        self.playback.player.on_guard_poll.assert_called_with()
        handle.assert_called_once_with(hit)

    def test_failure_closes_old_rift_before_restarting_at_first_executable_row(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[{'kind': 'module', 'repeats': 0, 'original_repeats': 1}, dict(STEP)])

        def first_row(*_args):
            self.assertEqual(playback._current_workflow_row, 1)
            self.assertIsNone(playback._adventure_plugin)
            self.assertEqual(workflow.steps[0]['repeats'], 1)
            self.plugin.close.assert_called_once_with(wait=False)
            self.plugin.stop_without_return.assert_called_once_with(abandon=True)
            playback.player.stop_event.set()
            return True

        with patch('macroflow.services.workflow._run_module_step', side_effect=first_row) as replay:
            run_workflow(playback, workflow, start_index=1, include_global_modules=False)
        replay.assert_called_once()
        self.assertIs(self.create_plugin.call_args.kwargs.get('workflow_owned'), True)
        self.assertEqual(self.create_plugin.call_args.kwargs.get('on_stop_request'), playback.stop)
        self.plugin.start_rift.assert_called_once_with([1260041], chapter_minutes={12600: 17, 12110: 41})

    def test_receipt_failure_replays_before_cleanup_without_qt_and_fences_rift_reentry(self):
        for outcome in ('released', 'lobby_exited', 'cancelled'):
            with self.subTest(outcome=outcome):
                events = []
                reached_boundary = threading.Event()
                released = threading.Event()
                lobby_exited = threading.Event()
                replayed = threading.Event()

                def emit(event):
                    events.append(event)
                    if event.get('kind') in ('workflow_recovery', 'finished'):
                        reached_boundary.set()

                playback = PlaybackService(on_event=emit)
                playback.set_restart_handler(None)
                workflow = Workflow(steps=[{'kind': 'module', 'repeats': 0, 'original_repeats': 1},
                                           {'kind': 'plugin', 'plugin': 'game_server'}, dict(STEP)])
                self.plugin.thread = Mock()
                self.plugin.thread.is_alive.side_effect = lambda: not released.is_set()
                self.plugin.retired_lobby_exited.side_effect = lobby_exited.is_set
                self.plugin.snapshot.return_value = {'running': True, 'workflow_restart_reason': RECEIPT_FAILURE}
                replacement = Mock(thread=None, navigation_active=False, cleanup_pending=False,
                                   closed=threading.Event())
                replacement.snapshot.side_effect = lambda: playback.stop() or {'running': True}
                self.create_plugin.reset_mock()
                self.create_plugin.side_effect = [self.plugin, replacement]

                def first_row(*_args):
                    self.assertIs(playback._adventure_plugin, self.plugin)
                    self.assertEqual(workflow.steps[0]['repeats'], 1)
                    self.assertFalse(released.is_set())
                    replayed.set()
                    return True

                with patch('macroflow.services.workflow._run_module_step', side_effect=first_row) as first, \
                        patch('macroflow.execution.game_server.enter_game_server',
                              side_effect=[GameRuntimeFailure('后台选服连接暂时失败'), None]):
                    self.assertTrue(playback.start_workflow(workflow, start_index=2, test_mode=True,
                                                           include_global_modules=False))
                    try:
                        self.assertTrue(reached_boundary.wait(2))
                        self.assertTrue(playback.running)
                        self.assertFalse(any(event['kind'] == 'finished' for event in events))
                        self.assertTrue(replayed.is_set())
                        self.assertEqual(first.call_count, 2)
                        replacement.start_rift.assert_not_called()
                        if outcome == 'cancelled':
                            playback.stop()
                            self.assertTrue(playback.wait(2))
                            replacement.start_rift.assert_not_called()
                        else:
                            (released if outcome == 'released' else lobby_exited).set()
                            self.assertTrue(playback.wait(2))
                            replacement.start_rift.assert_called_once()
                            if outcome == 'lobby_exited':
                                self.assertTrue(self.plugin.thread.is_alive())
                    finally:
                        playback.stop()
                        released.set()
                        playback.wait(2)
                self.assertFalse(playback.last_error)

    def test_pending_navigation_keeps_owner_but_requests_restart_immediately(self):
        self.plugin.navigation_active = True
        with self.assertRaises(PlaybackStopped):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.plugin.close.assert_called_once_with(wait=False)
        self.assertIs(self.playback._adventure_plugin, self.plugin)
        self.playback._defer_workflow_restart.assert_not_called()
        self.playback._request_restart.assert_called_once_with({
            'type': 'restart_workflow', 'restart_workflow_target_row': 1,
            'restart_workflow_restore_repeats': True, 'trigger_module': '次元裂隙',
            'trigger_reason': FAILURE, 'plugin_failure_replay': True,
        })

    def test_snapshot_error_restarts_the_workflow_after_closing_the_rift(self):
        self.plugin.snapshot.side_effect = OSError('读取次元裂隙状态失败')

        def restart(action):
            self.plugin.close.assert_called_once_with(wait=False)
            self.assertIsNone(self.playback._adventure_plugin)
            self.assertIn('读取次元裂隙状态失败', action['trigger_reason'])
            return True

        self.playback._request_restart.side_effect = restart
        with self.assertRaises(PlaybackStopped):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.playback._request_restart.assert_called_once()

    def test_dead_rift_worker_restarts_even_when_the_session_still_says_running(self):
        self.plugin.thread = Mock()
        self.plugin.thread.is_alive.return_value = False
        self.plugin.snapshot.side_effect = [{'running': True}, PlaybackStopped()]
        with self.assertRaises(PlaybackStopped):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.plugin.snapshot.assert_called_once_with()
        self.playback._request_restart.assert_called_once()
        self.assertIn('后台线程已退出', self.playback._request_restart.call_args.args[0]['trigger_reason'])

    def test_close_error_keeps_ownership_but_still_requests_restart(self):
        self.plugin.close.side_effect = RuntimeError('冒险会话尚未分离')
        self.plugin.cleanup_pending = True
        with self.assertRaises(PlaybackStopped):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.assertIs(self.playback._adventure_plugin, self.plugin)
        self.playback._defer_workflow_restart.assert_not_called()
        self.playback._request_restart.assert_called_once()
        self.assertEqual(self.playback._request_restart.call_args.args[0]['trigger_reason'], FAILURE)

    def test_user_stop_wins_over_a_failed_rift_snapshot(self):
        def stopped():
            self.playback.player.stop_event.set()
            return {'running': False, 'status': FAILURE}

        self.plugin.snapshot.side_effect = stopped
        self.assertIsNone(_run_plugin_step(self.playback, dict(STEP), None, 0))
        self.plugin.stop.assert_called_once_with()
        self.plugin.close.assert_called_once_with()
        self.playback._request_restart.assert_not_called()
        self.playback._defer_workflow_restart.assert_not_called()

    def test_unconfirmed_failed_battle_exit_stops_without_workflow_replay(self):
        reason = '本局 Unity 启动失败后仍未确认退出，保留后台启动保护'
        self.plugin.snapshot.return_value = {
            'running': False, 'status': reason, 'workflow_terminal_failure': reason,
        }
        self.plugin.cleanup_pending = True

        with self.assertRaisesRegex(RuntimeError, reason):
            _run_plugin_step(self.playback, dict(STEP), None, 0)

        self.plugin.close.assert_called_once_with()
        self.assertIs(self.playback._adventure_plugin, self.plugin)
        self.playback._request_restart.assert_not_called()

    def test_private_rift_retains_workflow_global_guard_callback(self):
        player = self.playback.player
        prior_poll = Mock(return_value={'guard_key': 'confirm'})
        player.on_guard_poll = prior_poll
        guards = SimpleNamespace(guards=[
            SimpleNamespace(key='confirm', source='workflow', obj={
                'recognize': 'image', 'template': r'images\结算确定.png'}),
        ], poll=Mock(return_value={'guard_key': 'confirm'}))
        self.plugin.settlement_pending = object()  # A visual token must never drive the private path.
        self.plugin.snapshot.return_value = {'running': True, 'status': '后台战斗中'}
        active_polls = []

        def start(*_args, **_kwargs):
            self.assertIs(getattr(self.playback, '_adventure_plugin', None), self.plugin)
            self.assertIs(self.plugin.workflow_starting, True)
            active_polls.append(player.on_guard_poll)

        self.plugin.start_rift.side_effect = start

        def stop_after_poll(_seconds):
            active_polls.append(player.on_guard_poll)
            player.stop_event.set()
            return True

        with (patch.object(player.stop_event, 'wait', side_effect=stop_after_poll),
              patch.object(player, 'handle_guard_hit') as handle):
            _run_plugin_step(self.playback, dict(STEP), guards, 0)

        self.private_factory.assert_called_once()
        self.legacy_factory.assert_not_called()
        self.assertIs(self.plugin.workflow_starting, False)
        self.assertTrue(active_polls)
        self.assertTrue(all(poll is prior_poll for poll in active_polls))
        self.assertIs(player.on_guard_poll, prior_poll)
        self.assertEqual(prior_poll.call_count, 2)
        prior_poll.assert_called_with()
        guards.poll.assert_not_called()
        handle.assert_called_once_with({'guard_key': 'confirm'})
        self.plugin.finish_settlement.assert_not_called()
        self.playback._request_restart.assert_not_called()

    def test_normal_adventure_retains_workflow_global_guard_callback(self):
        player = self.playback.player
        prior_poll = Mock(return_value=None)
        player.on_guard_poll = prior_poll
        guards = SimpleNamespace(poll=Mock(return_value=None))
        normal = Mock(thread=None, navigation_active=False, cleanup_pending=False, closed=threading.Event())
        normal.snapshot.return_value = {'running': True, 'status': '冒险战斗中'}

        def stop_after_poll(_seconds):
            player.stop_event.set()
            return True

        with (patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=normal) as factory,
              patch('macroflow.execution.adventure_plugin.current_adventure_config',
                    return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 0}),
              patch.object(player.stop_event, 'wait', side_effect=stop_after_poll)):
            _run_plugin_step(self.playback, {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}, guards, 0)

        factory.assert_called_once()
        self.private_factory.assert_not_called()
        guards.poll.assert_not_called()
        self.assertIs(player.on_guard_poll, prior_poll)
        prior_poll.assert_called_once_with()

    def test_workflow_suspends_foreground_minimization_during_rift_and_resumes_after(self):
        playback = PlaybackService()
        normal = {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}
        workflow = Workflow(steps=[dict(normal), dict(STEP), dict(normal)],
                            foreground_minimize_processes=['notepad.exe'])
        minimizer = None
        step_effects = []

        def capture_minimizer(instance):
            nonlocal minimizer
            minimizer = instance

        def poll_during_step(_playback, step, *_args):
            with patch.object(minimizer._stop, 'wait', side_effect=[minimizer._stop.is_set(), True]):
                minimizer._loop()
            step_effects.append((step['plugin'], minimize.call_count, activate.call_count))
            return True

        with (patch.object(_ForegroundMinimizer, 'start', autospec=True, side_effect=capture_minimizer),
              patch('macroflow.services.workflow._run_plugin_step', side_effect=poll_during_step),
              patch('macroflow.input.foreground_guard.minimize_listed_foreground',
                    return_value='notepad.exe') as minimize,
              patch('macroflow.input.wininput.is_window_minimized', return_value=False),
              patch('macroflow.input.wininput.activate_window') as activate):
            result = run_workflow(playback, workflow, hwnd=101, include_global_modules=False)

        self.assertTrue(result['ok'])
        self.assertEqual(step_effects, [('adventure_rooms', 1, 1), ('ssjj_rift', 1, 1),
                                        ('adventure_rooms', 2, 2)])

    def test_invalid_startup_assets_report_the_error_without_restarting(self):
        self.plugin.start_rift.side_effect = RuntimeError('本地导航依赖尚未安装')
        with self.assertRaisesRegex(RuntimeError, '本地导航依赖尚未安装'):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.assertIsNone(self.playback._adventure_plugin)
        self.assertIs(self.plugin.workflow_starting, False)
        self.playback._request_restart.assert_not_called()
        self.playback._defer_workflow_restart.assert_not_called()

    def test_rift_start_failure_retains_the_owner_if_native_resources_are_held(self):
        def start(*_args, **_kwargs):
            self.plugin.owns_game_resources = True
            raise RuntimeError('后台启动中止')

        self.plugin.start_rift.side_effect = start
        with self.assertRaisesRegex(RuntimeError, '后台启动中止'):
            _run_plugin_step(self.playback, dict(STEP), None, 0)
        self.assertIs(self.playback._adventure_plugin, self.plugin)
        self.assertIs(self.plugin.workflow_starting, False)
