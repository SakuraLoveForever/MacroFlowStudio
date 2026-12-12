"""Adventure timeout hands control back to the workflow without touching the game."""
from contextlib import contextmanager
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution.adventure_bridge import GameRuntimeFailure, attach_with_retry
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.adventure_rooms import ROOM_ACK_SECONDS
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_adventure_rooms, run_workflow
from tests.helpers.adventure_transport import mock_lobby_session
from tests.test_adventure_bridge import mock_agent_ready
from tests.test_adventure_rooms import room


class TransportError(Exception):
    pass


class ProcessNotFoundError(Exception):
    pass


class AdventureWorkflowTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(MacroPlayer, '_execute_close_app'))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=False))

        def record(_playback, error):
            if isinstance(error, AssertionError):
                raise error

        self.enterContext(patch.object(PlaybackService, 'record_recoverable_failure', autospec=True,
                                      side_effect=record))

    @contextmanager
    def mock_startup_lobby(self, playback, attach, *, setup_result=None):
        def bind(recovery, _pid):
            recovery.platform_supported = True

        native = Mock(side_effect=attach)
        frida = SimpleNamespace(
            attach=native, TransportError=TransportError, ProcessNotFoundError=ProcessNotFoundError,
            Cancellable=MagicMock, OperationCancelledError=type('OperationCancelledError', (Exception,), {}),
            _frida=SimpleNamespace(Cancellable=lambda: Mock(is_cancelled=lambda: False)),
        )
        with (patch('macroflow.execution.adventure_plugin.current_adventure_config',
                    return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}),
              patch('macroflow.execution.adventure_plugin.game_processes', return_value=[SimpleNamespace(pid=123)]),
              patch('macroflow.execution.adventure_plugin.AdventureRecovery.bind', new=bind),
              patch('psutil.Process') as process,
              # These tests count workflow attachment attempts, not the bridge's internal retries.
              patch('macroflow.execution.adventure_bridge.attach_with_retry',
                    side_effect=lambda frida, pid, **options: attach_with_retry(
                        frida, pid, attempts=1, delay=0, **options)),
              patch.dict('sys.modules', frida=frida, pyamf=SimpleNamespace()),
              patch('macroflow.services.workflow._run_module_step', return_value=True,
                    side_effect=setup_result) as setup,
              patch('macroflow.services.workflow._WORKFLOW_REPLAY_INTERVAL', 0)):
            process.return_value.name.return_value = 'AirLobbyPreloader.exe'
            process.return_value.create_time.return_value = 123.0
            try:
                yield native, setup
            finally:
                if playback.running:
                    playback.stop(wait=True)

    def test_repeated_lobby_transport_failure_keeps_replaying_if_host_relaunch_is_unavailable(self):
        events = []
        playback = PlaybackService(events.append)
        self.addCleanup(playback.stop)
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        native_detail = 'opaque native diagnostic'
        attempts = 0

        def attach(_pid):
            nonlocal attempts
            attempts += 1
            if attempts >= 3:
                playback.stop()
            raise TransportError(native_detail)

        def unavailable(workflow, reason):
            self.assertIs(workflow, plan)
            self.assertIsNone(playback._adventure_plugin)
            self.assertIn('未能挂接游戏大厅', reason)
            self.assertEqual(attempts, 2)
            return False

        playback.on_adventure_attach_relaunch = Mock(side_effect=unavailable)
        with (self.mock_startup_lobby(playback, attach) as (native, setup),
              patch('macroflow.services.workflow._wait_before_replay') as wait):
            self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
            self.assertTrue(playback.wait(4))
        self.assertEqual(native.call_count, 3)
        self.assertEqual(setup.call_count, 2)
        playback.on_adventure_attach_relaunch.assert_called_once()
        self.assertGreater(wait.call_args.args[1], 0)
        self.assertIsNone(playback._adventure_plugin)
        finished = [event for event in events if event['kind'] == 'finished']
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0]['stopped'])
        self.assertNotIn(native_detail, str(events))

    def test_f8_holds_row_one_replay_until_resumed_after_withdrawing_relaunch(self):
        playback = PlaybackService()
        self.addCleanup(playback.stop)
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        paused = threading.Event()
        replayed = threading.Event()
        setups = 0

        def setup(*_args):
            nonlocal setups
            setups += 1
            if setups == 2:
                replayed.set()
                playback.stop()
            return True

        def withdraw(*_args):
            playback.pause()
            paused.set()

        playback.on_adventure_attach_relaunch = withdraw
        with (self.mock_startup_lobby(playback, TransportError(), setup_result=setup) as (native, _),
              patch('macroflow.services.workflow._ADVENTURE_ATTACH_REPLAY_INTERVAL', 0)):
            self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
            self.assertTrue(paused.wait(4))
            self.assertFalse(replayed.wait(.3))
            self.assertTrue(playback.paused)
            playback.resume()
            self.assertTrue(replayed.wait(4))
            self.assertTrue(playback.wait(4))
        self.assertEqual(native.call_count, 2)

    def test_f8_at_replay_checkpoint_or_during_runtime_reset_holds_setup_until_resumed(self):
        for pause_boundary in ('restored counts', 'resource release'):
            with self.subTest(pause_boundary=pause_boundary):
                playback = PlaybackService()
                plan = Workflow(steps=[{'kind': 'module', 'repeats': 1, 'original_repeats': 1},
                                       {'kind': 'plugin', 'plugin': 'adventure_rooms'}],
                                start_resolution={'name': 'mock resolution'})
                paused = threading.Event()
                replayed = threading.Event()
                setups = 0

                def pause(*_args):
                    if setups == 1 and not paused.is_set():
                        playback.pause()
                        paused.set()

                def event_received(event):
                    if (pause_boundary == 'restored counts' and event['kind'] == 'step_changed'
                            and event['index'] == 0 and event['step']['repeats'] == 1):
                        pause()

                def setup(_playback, _step, _hwnd, _interval, _repeats, on_repeat_complete):
                    nonlocal setups
                    setups += 1
                    if setups == 1:
                        on_repeat_complete(1, 1)
                    else:
                        replayed.set()
                        playback.stop()
                    return True

                playback.on_event = event_received
                with (self.mock_startup_lobby(playback, TransportError(), setup_result=setup) as (native, _),
                      patch('macroflow.services.workflow._ADVENTURE_ATTACH_REPLAY_INTERVAL', 0),
                      patch('macroflow.services.workflow._apply_resolution') as resolution,
                      patch.object(type(playback.player), '_release_all',
                                   side_effect=pause if pause_boundary == 'resource release' else None)):
                    self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
                    self.assertTrue(paused.wait(4))
                    self.assertFalse(replayed.wait(.3))
                    self.assertTrue(playback.paused)
                    resolution.assert_not_called()  # Startup resolution belongs to the client.
                    playback.resume()
                    self.assertTrue(replayed.wait(4))
                    self.assertTrue(playback.wait(4))
                resolution.assert_not_called()
                self.assertEqual(native.call_count, 2)

    def test_only_confirmed_native_attachment_replenishes_the_replay(self):
        for attached in (True, False):
            with self.subTest(attached=attached):
                playback = PlaybackService()
                self.addCleanup(playback.stop)
                plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
                session = mock_lobby_session()
                mock_agent_ready(session.create_script.return_value)
                second_attempt = session if attached else ProcessNotFoundError('模拟大厅已退出')
                responses = iter([TransportError(), second_attempt, TransportError(), TransportError()])
                attempts = 0
                relaunches = []

                def attach(_pid):
                    nonlocal attempts
                    attempts += 1
                    response = next(responses, None)
                    if response is None:
                        playback.stop()
                        raise TransportError()
                    if isinstance(response, Exception):
                        raise response
                    return response

                def unavailable(*_args):
                    relaunches.append(attempts)
                    return False

                playback.on_adventure_attach_relaunch = unavailable
                # After the successful handshake, a different recovery restarts the workflow.
                with (self.mock_startup_lobby(playback, attach) as (native, setup),
                      patch.object(AdventureRoomPlugin, 'tick', side_effect=GameRuntimeFailure('大厅状态已变化')),
                      patch('macroflow.services.workflow._wait_before_replay')):
                    self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
                    self.assertTrue(playback.wait(4))
                self.assertEqual(native.call_count, 5)
                self.assertEqual(setup.call_count, 4)
                self.assertEqual(relaunches, [4] if attached else [3, 4])
                self.assertEqual(session.detach.call_count, int(attached))

    def test_automatic_workflow_handoff_keeps_the_used_lobby_replay(self):
        playback = PlaybackService()
        self.addCleanup(playback.stop)
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])

        def stop_for_handoff(*_args):
            playback.player.stop()
            return False

        def stop_during_relaunch(workflow, reason):
            self.assertIs(workflow, plan)
            playback.stop()
            raise PlaybackStopped()

        playback.on_adventure_attach_relaunch = Mock(side_effect=stop_during_relaunch)
        with (self.mock_startup_lobby(playback, TransportError(), setup_result=stop_for_handoff) as (native, setup),
              patch('macroflow.services.workflow._ADVENTURE_ATTACH_REPLAY_INTERVAL', 0)):
            self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
            self.assertTrue(playback.wait(4))
            setup.assert_called_once()
            native.assert_called_once_with(123)
            self.assertTrue(playback.prepare_workflow_restart(playback.stop_generation))
            self.assertTrue(playback.start_workflow(plan, start_index=1, manual_start=False,
                                                    include_global_modules=False))
            self.assertTrue(playback.wait(4))
        setup.assert_called_once()
        self.assertEqual(native.call_count, 2)
        playback.on_adventure_attach_relaunch.assert_called_once()
        self.assertFalse(playback.last_error)

    def test_retained_lobby_after_attach_failure_can_replay_setup_without_reattaching(self):
        playback = PlaybackService()
        self.addCleanup(playback.stop)
        plan = Workflow(steps=[{'kind': 'module'}, {'kind': 'plugin', 'plugin': 'adventure_rooms'}])
        setup_runs = []
        playback.on_adventure_attach_relaunch = Mock()

        def setup(*_args):
            setup_runs.append(playback._adventure_plugin)
            if len(setup_runs) > 1:
                playback.stop()
            return True

        with (self.mock_startup_lobby(playback, TransportError(), setup_result=setup) as (native, replay),
              patch('macroflow.execution.adventure_plugin.AdventureRecovery.close',
                    side_effect=RuntimeError('模拟旧大厅仍未释放')),
              patch('macroflow.services.workflow._ADVENTURE_HANDOFF_SECONDS', 0)):
            self.assertTrue(playback.start_workflow(plan, start_index=1, include_global_modules=False))
            self.assertTrue(playback.wait(4))
        native.assert_called_once_with(123)
        self.assertEqual(replay.call_count, 2)
        playback.on_adventure_attach_relaunch.assert_not_called()
        self.assertIs(playback._adventure_plugin, setup_runs[0])
        self.assertIs(playback._adventure_plugin, setup_runs[1])
        self.assertFalse(playback.last_error)

    def test_missing_native_receipt_replays_first_row_after_abandoning_old_room(self):
        playback = PlaybackService()
        failure = 'getClientRpgUserInfo：未收到原生发送回执。请求结果未知，已停止且不会重发'
        plugin = Mock(thread=None, navigation_active=False, cleanup_pending=False)
        plugin.snapshot.return_value = {'running': False, 'room_count': 643, 'status': failure}
        plan = Workflow(steps=[
            {'kind': 'module', 'repeats': 0, 'original_repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
        ])

        def first_row(*_args):
            self.assertEqual(playback._current_workflow_row, 1)
            self.assertEqual(plan.steps[0]['repeats'], 1)
            self.assertIsNone(playback._adventure_plugin)
            plugin.stop_without_return.assert_called_once_with(abandon=True)
            plugin.close.assert_called_once_with(wait=False)
            playback.player.stop_event.set()
            return True

        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                patch('macroflow.services.workflow._run_module_step', side_effect=first_row) as replay:
            run_workflow(playback, plan, start_index=1, include_global_modules=False)
        replay.assert_called_once()
        plugin.stop.assert_not_called()

    def test_local_setup_failure_does_not_replay(self):
        playback = PlaybackService()
        playback._restart_impl = Mock(return_value=True)
        failure = '检测到多个游戏大厅，无法确认目标'
        plugin = Mock(thread=None, navigation_active=False, cleanup_pending=False)
        plugin.snapshot.return_value = {
            'running': False, 'workflow_terminal_failure': failure, 'status': failure,
        }
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                self.assertRaisesRegex(RuntimeError, failure):
            _run_adventure_rooms(playback, {}, Mock())
        plugin.close.assert_called_once_with()
        playback._restart_impl.assert_not_called()

    def test_unconfirmed_postbattle_leave_restarts_without_resending(self):
        for followup in ('none', 'malformed', 'unmatched', 'reply', 'F12'):
            with self.subTest(followup=followup):
                playback = PlaybackService()
                playback.player.execution_display = None
                starts = []

                def plugin_factory(*args, **kwargs):
                    plugin = AdventureRoomPlugin(*args, **kwargs)
                    plugin.battle_exit = Mock(process=None)
                    plugin.recovery.close = Mock()
                    plugin.bridge.close = Mock()
                    plugin.bridge.session = object()
                    plugin.bridge.rpg_socket = 'rpg'
                    plugin.bridge.send = Mock()

                    def start(**_config):
                        starts.append(plugin)
                        plugin.room_only = True
                        plugin.session.start([1])
                        plugin.session.target = room()
                        def pending_request():
                            plugin.session.phase = 'leaving_team'
                            self.assertEqual(plugin.session.next_request(0), ('rpg', 'leaveRpgTeam', []))

                        if len(starts) == 2 and followup == 'unmatched':
                            plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': None})
                        pending_request()
                        if len(starts) == 2:
                            if followup == 'F12':
                                playback.stop()
                                return
                            if followup in {'reply', 'malformed'}:
                                plugin.session.receive({'functionName': 'callbackLeaveRpgTeam',
                                                        'parameters': None if followup == 'reply' else [0]})
                                if plugin.session.pending is None:
                                    pending_request()
                        plugin._finish_battle_return(ROOM_ACK_SECONDS)

                    plugin.start = Mock(side_effect=start)
                    return plugin

                def module(*_args):
                    if len(starts) == 2:
                        playback.player.stop_event.set()
                    return True

                workflow = Workflow(steps=[
                    {'kind': 'module', 'repeats': 1},
                    {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
                ])
                with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', side_effect=plugin_factory), \
                        patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value={
                            'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                        patch('macroflow.services.workflow._run_module_step', side_effect=module) as first_row:
                    self.assertTrue(playback.start_workflow(workflow, include_global_modules=False))
                    playback._thread.join(3)

                self.assertFalse(playback.running)
                self.assertEqual(len(starts), 2)
                self.assertEqual(first_row.call_count, 2 if followup == 'F12' else 3)
                for plugin in starts:
                    plugin.bridge.send.assert_not_called()
                self.assertFalse(playback.last_error)

    def test_guard_action_does_not_leave_its_click_displayed_as_plugin_activity(self):
        playback = PlaybackService()
        plugin = Mock(thread=None)
        progress = Mock()
        snapshots = 0

        def snapshot():
            nonlocal snapshots
            snapshots += 1
            if snapshots == 3:
                playback.player.stop_event.set()
            return {'running': True, 'room_count': 1, 'status': 'waiting'}

        plugin.snapshot.side_effect = snapshot
        hits = iter([None, {'guard_key': 'activity', 'actions': []}])
        playback.player.on_guard_poll = Mock(side_effect=lambda: next(hits, None))
        playback.player.handle_guard_hit = Mock()
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 20, 'server_id': 1}):
            _run_adventure_rooms(playback, {}, progress)
        playback.player.handle_guard_hit.assert_called_once()
        self.assertEqual(progress.call_count, 2)
        self.assertEqual(progress.call_args_list[0], progress.call_args_list[1])

    def test_timeout_replays_first_row_and_closes_old_plugin_before_reentry(self):
        playback = PlaybackService()
        events = []
        plugins = [Mock(thread=None), Mock(thread=None)]
        plugins[0].snapshot.side_effect = [{
            'running': True, 'workflow_restart_reason': '进入冒险频道：180 秒内未收到所需确认',
        }, RuntimeError('timeout request was ignored')]
        plugins[0].stop_without_return.side_effect = lambda **_: events.append('stop')
        plugins[0].close.side_effect = lambda **_options: events.append('close')

        def finish():
            playback.player.stop_event.set()
            return {'running': True}

        plugins[1].snapshot.side_effect = finish
        workflow = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms'},
        ])
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', side_effect=plugins), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                patch('macroflow.services.workflow._run_module_step',
                      side_effect=lambda *a: events.append('first row') or True):
            result = run_workflow(playback, workflow, include_global_modules=False)
        self.assertFalse(result['ok'])  # The second round ends with an explicit stop.
        self.assertEqual(events, ['first row', 'stop', 'close', 'first row'])
        plugins[0].close.assert_called_once()

    def test_guard_restart_with_pending_owner_replays_setup_without_host_handoff(self):
        events = []
        playback = PlaybackService(on_event=events.append)
        restart = Mock(return_value=True)
        playback.set_restart_handler(restart)
        plugin = Mock(thread=None, cleanup_pending=True)
        self.addCleanup(playback.stop, wait=True)
        reason = '进入冒险频道未确认'

        def request_restart():
            playback._request_restart({
                'restart_workflow_target_row': 1, 'restart_workflow_restore_repeats': True,
                'trigger_reason': reason,
            })
            raise PlaybackStopped()

        plugin.snapshot.side_effect = request_restart
        workflow = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
        ])
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                patch('macroflow.services.workflow._run_module_step',
                      side_effect=lambda *_: playback.stop() or True) as first_row:
            self.assertTrue(playback.start_workflow(workflow, start_index=1, include_global_modules=False))
            self.assertTrue(playback.wait(2))

        self.assertFalse(playback.running)
        restart.assert_not_called()
        self.assertIs(playback._adventure_plugin, plugin)
        plugin.retry_cleanup.assert_not_called()
        first_row.assert_called_once()
        self.assertTrue(any(event.get('detail') == reason for event in events))
        self.assertEqual(events[-1]['detail'], '工作流已停止')

    def test_user_stop_after_snapshot_prevents_restart_request(self):
        playback = PlaybackService()
        playback._restart_impl = Mock(return_value=True)
        plugin = Mock(thread=None)
        plugin.closed = threading.Event()

        def stop():
            playback.player.stop_event.set()
            return {'running': True, 'workflow_restart_reason': '180 秒未确认'}

        plugin.snapshot.side_effect = stop
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}):
            _run_adventure_rooms(playback, {}, Mock())
        playback._restart_impl.assert_not_called()
        plugin.stop.assert_called_once()
        plugin.close.assert_called_once()

    def test_live_worker_does_not_block_plugin_restart_and_preserves_reason(self):
        playback = PlaybackService()
        playback._restart_impl = Mock(return_value=True)
        plugin = Mock()
        plugin.thread.is_alive.return_value = True
        plugin.snapshot.return_value = {
            'running': True, 'workflow_restart_reason': '进入冒险频道未确认',
        }
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                self.assertRaises(PlaybackStopped):
            _run_adventure_rooms(playback, {}, Mock())
        playback._restart_impl.assert_called_once()
        self.assertEqual(playback._restart_impl.call_args.args[0]['trigger_reason'], '进入冒险频道未确认')
        self.assertIs(playback._adventure_plugin, plugin)

    def test_pending_resources_block_manual_rerun_until_cleanup_completes(self):
        playback = PlaybackService()
        plugin = Mock(thread=None, cleanup_pending=True)
        playback._adventure_plugin = plugin
        workflow = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
        ])
        with patch('macroflow.services.workflow._run_module_step', return_value=True) as first_row:
            with self.assertRaisesRegex(RuntimeError, '资源尚未释放'):
                run_workflow(playback, workflow, segment=(0, 0), include_global_modules=False)
            plugin.retry_cleanup.assert_called_once()
            first_row.assert_not_called()
            self.assertIs(playback._adventure_plugin, plugin)

            plugin.cleanup_pending = False
            result = run_workflow(playback, workflow, segment=(0, 0), include_global_modules=False)
            self.assertTrue(result['ok'])
            first_row.assert_called_once()
            self.assertIsNone(playback._adventure_plugin)

    def test_guard_restart_replays_setup_but_fences_live_old_worker(self):
        events = []
        playback = PlaybackService(events.append)
        plugin = Mock(closed=threading.Event(), navigation_active=False, cleanup_pending=True)
        plugin.close.side_effect = lambda **_: plugin.closed.set()
        plugin.retired_lobby_exited.return_value = False
        plugin.thread.is_alive.return_value = True
        workflow = Workflow(steps=[
            {'kind': 'module', 'repeats': 1},
            {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
        ])

        def request_restart():
            self.assertTrue(playback._request_restart({
                'restart_workflow_target_row': 1, 'restart_workflow_restore_repeats': True,
                'trigger_reason': '原大厅连接已断开',
            }))
            raise PlaybackStopped()

        plugin.snapshot.side_effect = request_restart
        rows = []

        def first_row(*_args):
            self.assertIs(playback._adventure_plugin, plugin)
            self.assertTrue(plugin.thread.is_alive())
            rows.append(playback._current_workflow_row)
            if len(rows) == 2:
                playback.stop()
            return True

        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin) as factory, \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                patch('macroflow.services.workflow._ADVENTURE_HANDOFF_SECONDS', 0), \
                patch('macroflow.services.workflow._WORKFLOW_REPLAY_INTERVAL', 0), \
                patch('macroflow.services.workflow._run_module_step', side_effect=first_row):
            result = run_workflow(playback, workflow, start_index=1, include_global_modules=False)
        self.assertEqual(result, {'ok': False, 'detail': '工作流已停止'})
        self.assertEqual(rows, [1, 1])
        factory.assert_called_once()
        self.assertIs(playback._adventure_plugin, plugin)
        self.assertTrue(any('原大厅连接已断开' in event.get('text', '') for event in events))
        self.assertTrue(any('旧大厅原生会话仍未释放' in event.get('text', '') for event in events))

    def test_user_stop_during_cleanup_keeps_ownership_without_restarting(self):
        playback = PlaybackService()
        playback._restart_impl = Mock(return_value=True)
        plugin = Mock()
        plugin.thread.is_alive.return_value = True
        plugin.snapshot.return_value = {
            'running': True, 'workflow_restart_reason': '进入冒险频道未确认',
        }
        plugin.close.side_effect = lambda **_options: playback.player.stop()
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}):
            _run_adventure_rooms(playback, {}, Mock())
        playback._restart_impl.assert_not_called()
        self.assertIs(playback._adventure_plugin, plugin)

    def test_unhandled_restart_request_reports_error_and_closes_plugin(self):
        playback = PlaybackService()
        plugin = Mock(thread=None)
        plugin.snapshot.side_effect = [
            {'running': True, 'workflow_restart_reason': '180 秒未确认'},
            RuntimeError('timeout request was ignored'),
        ]
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config',
                      return_value={'chapters': [1], 'stall_seconds': 40, 'server_id': 1}), \
                self.assertRaisesRegex(RuntimeError, '无法重新执行工作流'):
            _run_adventure_rooms(playback, {}, Mock())
        plugin.close.assert_called_once()
