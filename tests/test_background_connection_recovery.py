"""Connection failures must leave finite plugin waits and request a fresh workflow."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import background_game_actions as actions
from macroflow.execution.adventure_bridge import GameRuntimeFailure, NativeSendUncertain
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from tests import test_background_game_actions as action_tests


class BackgroundConnectionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.helper = action_tests.BackgroundGameActionsTests()
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        self.recovery = actions.AdventureRecovery.return_value
        self.recovery.lobby.is_running.return_value = True

    def test_closed_bound_lobby_fails_before_capture_or_protocol_for_every_action(self):
        for kind in ('lobby_popup_cleanup', 'lobby_chat_collapse', 'lobby_adventure_open', 'king_scuffle_afk'):
            with self.subTest(kind=kind), patch.object(actions, 'AdventureEntry') as entry, self.helper.bridge():
                self.recovery.lobby.is_running.return_value = False
                with self.assertRaisesRegex(RuntimeError, '大厅进程已关闭'):
                    self.helper.run_action(kind)
                entry.return_value._capture.assert_not_called()
        self.assertEqual(self.recovery.close.call_count, 4)

    def test_lobby_closure_during_wait_does_not_keep_waiting_until_the_configured_timeout(self):
        def wait(seconds):
            self.helper.clock += seconds
            if seconds > 0:
                self.recovery.lobby.is_running.return_value = False
            return True
        with patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value.find_surface.return_value = None
            with self.assertRaisesRegex(RuntimeError, '大厅进程已关闭'):
                actions.run_background_game_action('lobby_adventure_open', stopped=lambda: False,
                    wait=wait, progress=Mock(), wait_timeout_seconds=20)
        self.assertLess(self.helper.clock, 20)

    def test_closed_native_client_recovers_even_if_its_air_child_is_still_running(self):
        self.recovery.client.is_running.return_value = False
        with patch.object(actions, 'AdventureEntry') as entry:
            with self.assertRaisesRegex(RuntimeError, '微端进程已关闭'):
                self.helper.run_action('lobby_adventure_open')
        entry.return_value._capture.assert_not_called()

    def test_confirmed_protocol_disconnect_does_not_wait_for_the_reply_timeout(self):
        def factory(receiver):
            bridge = Mock(error='', master_socket=1, connection_lost=True)
            self.bridge = bridge
            return bridge
        with patch.object(actions, 'AdventureBridge', side_effect=factory):
            with self.assertRaisesRegex(RuntimeError, '连接已断开'):
                self.helper.run_action('king_scuffle_afk')
        self.bridge.send.assert_not_called()
        self.bridge.close.assert_called_once()

    def test_stop_during_wait_wins_over_lobby_loss(self):
        def wait(seconds):
            self.helper.clock += seconds
            if seconds > 0:
                self.helper.stop = True
                self.recovery.lobby.is_running.return_value = False
            return not self.helper.stop
        with patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value.find_surface.return_value = None
            self.assertIsNone(actions.run_background_game_action('lobby_adventure_open',
                stopped=lambda: self.helper.stop, wait=wait, progress=Mock()))
        self.recovery.close.assert_called_once()

    def test_shared_workflow_requests_row_one_with_full_reset_on_connection_loss(self):
        from macroflow.services import workflow
        playback = SimpleNamespace(player=SimpleNamespace(stop_event=threading.Event(), on_guard_poll=None),
                                   _request_restart=Mock(return_value=True))
        with patch.object(workflow, 'get_plugin_settings', return_value={}), patch.object(
                workflow, 'run_background_game_action', side_effect=actions.GameConnectionLost('大厅进程已关闭')):
            with self.assertRaises(PlaybackStopped):
                workflow._run_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, None, 7)
        request = playback._request_restart.call_args.args[0]
        self.assertEqual(request['restart_workflow_target_row'], 1)
        self.assertIs(request['restart_workflow_restore_repeats'], True)
        self.assertIsNone(playback.player.on_guard_poll)

    def test_tk_workflow_requests_fresh_restart_but_standalone_does_not(self):
        from macroflow.ui.app import background_game_plugin as host
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                app = SimpleNamespace(workflow_stop=threading.Event(),
                    player=SimpleNamespace(stop_event=threading.Event(), _total_pause_seconds=0),
                    _on_restart_workflow_request=Mock(return_value=True), _ui=Mock(), _log=Mock())
                with patch.object(host, 'get_plugin_settings', return_value={}), patch.object(
                        host, 'run_background_game_action', side_effect=actions.GameConnectionLost('连接已断开')):
                    with self.assertRaises(actions.GameConnectionLost if standalone else PlaybackStopped):
                        host.run_background_game_workflow(app, 'lobby_adventure_open', standalone=standalone)
                if standalone:
                    app._on_restart_workflow_request.assert_not_called()
                else:
                    request = app._on_restart_workflow_request.call_args.args[0]
                    self.assertEqual(request['restart_workflow_target_row'], 1)
                    self.assertTrue(request['restart_workflow_restore_repeats'])
                self.assertFalse(app._background_game_status['lobby_adventure_open']['running'])

    def test_stop_at_workflow_failure_handoff_prevents_restart(self):
        from macroflow.services import workflow
        stop = threading.Event()
        playback = SimpleNamespace(player=SimpleNamespace(stop_event=stop, on_guard_poll=None),
                                   _request_restart=Mock())
        def cancelled(*args, **kwargs):
            stop.set()
            raise actions.GameConnectionLost('连接已断开')
        with patch.object(workflow, 'get_plugin_settings', return_value={}), patch.object(
                workflow, 'run_background_game_action', side_effect=cancelled):
            workflow._run_plugin_step(playback, {'plugin': 'king_scuffle_afk'}, None, 7)
        playback._request_restart.assert_not_called()

    def test_workflow_replays_live_failures_at_the_shared_plugin_boundary(self):
        from macroflow.services import workflow
        for plugin, failure in (
            ('game_server', GameRuntimeFailure('选服时游戏大厅进程已关闭')),
            ('lobby_popup_cleanup', GameRuntimeFailure('精彩活动后台关闭未确认')),
            ('lobby_chat_collapse', GameRuntimeFailure('聊天后台操作未发送')),
            ('lobby_adventure_open', GameRuntimeFailure('冒险首页未确认')),
            ('king_scuffle_afk', NativeSendUncertain('托管请求未收到原生发送回执')),
        ):
            with self.subTest(plugin=plugin):
                playback = SimpleNamespace(player=SimpleNamespace(stop_event=threading.Event()),
                                           _request_restart=Mock(return_value=True))
                with patch.object(workflow, '_dispatch_plugin_step', side_effect=failure), \
                        self.assertRaises(PlaybackStopped):
                    workflow._run_plugin_step(playback, {'plugin': plugin}, None, 0)
                request = playback._request_restart.call_args.args[0]
                self.assertEqual(request['trigger_module'], workflow.PLUGIN_LABELS[plugin])
                self.assertEqual(request['trigger_reason'], str(failure))
                self.assertEqual(request['restart_workflow_target_row'], 1)
                self.assertTrue(request['restart_workflow_restore_repeats'])

    def test_last_row_connection_failure_actually_replays_the_first_consumed_row(self):
        from macroflow.core.models import Workflow
        from macroflow.services import workflow
        from macroflow.services.playback import PlaybackService
        playback = PlaybackService()
        rows = [{'kind': 'module', 'label': str(i), 'repeats': 0, 'original_repeats': 1}
                for i in range(7)]
        rows.append({'kind': 'plugin', 'plugin': 'king_scuffle_afk', 'repeats': 1})
        seen = []
        def first_row(service, step, *_args):
            seen.append(step['label'])
            service.player.stop_event.set()
            return True
        with patch.object(workflow, 'get_plugin_settings', return_value={}), patch.object(
                workflow, 'run_background_game_action', side_effect=actions.GameConnectionLost('连接已断开')), patch.object(
                workflow, '_run_module_step', side_effect=first_row), patch.object(
                MacroPlayer, '_execute_close_app'), patch.object(
                workflow, 'close_targets', return_value=False), patch.object(
                workflow, '_WORKFLOW_REPLAY_INTERVAL', 0):
            workflow.run_workflow(playback, Workflow(steps=rows), start_index=7, include_global_modules=False)
        self.assertEqual(seen, ['0'])
        self.assertEqual(rows[1]['repeats'], 1)
