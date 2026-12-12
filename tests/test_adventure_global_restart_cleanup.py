"""Global recovery abandons the old room before replaying workflow row one."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution import game_network_watch as network
from macroflow.execution.adventure_bridge import GameRuntimeFailure
from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.ui.app.adventure_plugin import run_adventure_workflow
from tests import test_adventure_rooms as rooms


class AdventureGlobalRestartCleanupTests(unittest.TestCase):
    def setUp(self):
        # Replay preparation drains the real game; this fixture owns no process.
        self.enterContext(patch.object(MacroPlayer, '_execute_close_app'))
        self.enterContext(patch('macroflow.services.workflow.close_targets', return_value=False))
        self.enterContext(patch('macroflow.services.workflow._WORKFLOW_REPLAY_INTERVAL', 0))

        def record(_playback, error):
            if not isinstance(error, GameRuntimeFailure):
                raise error  # A broken fixture must fail, not become an endless game recovery.

        self.enterContext(patch.object(PlaybackService, 'record_recoverable_failure', autospec=True,
                                      side_effect=record))

    def make_plugin(self, phase):
        plugin = AdventureRoomPlugin(SimpleNamespace())
        plugin.bridge = Mock(pid=17, rpg_socket='rpg')
        plugin.battle_exit = Mock(process=object())
        plugin.recovery = Mock(page='battle', desktop=None, lobby=None, client=None)

        def start(**_):
            plugin.session.start([1])
            plugin.session.target = rooms.room()
            plugin.session.phase = phase
            plugin.session.pending = ('leaveRpgTeam', 100) if phase == 'leaving_team' else None

        plugin.start = Mock(side_effect=start)
        return plugin

    def test_global_failure_cleans_old_room_before_full_restart_at_row_one(self):
        for phase in ('occupied', 'exiting', 'leaving_team'):
            with self.subTest(phase=phase):
                playback = PlaybackService()
                plugin = self.make_plugin(phase)
                start = plugin.start.side_effect

                def begin(**kwargs):
                    start(**kwargs)
                    watch = network._active.get()
                    watch.bind(SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None))
                    watch.fail('大厅连接已断开', watch.epoch)

                plugin.start.side_effect = begin
                rows = []

                def first_row(*_):
                    rows.append(playback._current_workflow_row)
                    self.assertFalse(plugin.restore_pending)
                    self.assertTrue(plugin.closed.is_set())
                    self.assertIsNone(plugin.session.pending)
                    plugin.battle_exit.request.assert_not_called()
                    plugin.bridge.send.assert_not_called()
                    playback.player.stop_event.set()
                    return True

                plan = Workflow(steps=[
                    {'kind': 'module', 'repeats': 0, 'original_repeats': 1} for _ in range(7)
                ] + [{'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}])
                with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                        patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value={
                            'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                        patch('macroflow.execution.adventure_entry.AdventureEntry._capture', return_value=None), \
                        patch('macroflow.services.workflow._run_module_step', side_effect=first_row):
                    run_workflow(playback, plan, start_index=7, include_global_modules=False)
                self.assertEqual(rows, [1])

    def test_tk_global_restart_does_not_schedule_return_of_the_old_room(self):
        plugin = self.make_plugin('leaving_team')
        player = MacroPlayer()
        player.on_execution_check = Mock(side_effect=PlaybackStopped)
        app = SimpleNamespace(workflow_stop=player.stop_event, player=player,
                              _workflow_heartbeat=Mock(), _evaluate_global_guards=Mock())
        with patch('macroflow.ui.app.adventure_plugin.get_adventure_plugin', return_value=plugin), \
                patch('macroflow.ui.app.adventure_plugin.current_adventure_config', return_value={
                    'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                self.assertRaises(PlaybackStopped):
            run_adventure_workflow(app, {})
        self.assertFalse(plugin.restore_pending)
        self.assertIsNone(plugin.session.pending)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.request.assert_not_called()

    def test_private_replay_runs_setup_before_waiting_for_owned_cleanup(self):
        cases = (('network', False, False), ('network', True, False), ('network', True, True),
                 ('loading', True, False), ('loading', True, True))
        for trigger, qt_style_callback, stop_during_cleanup in cases:
            with self.subTest(trigger=trigger, qt_style_callback=qt_style_callback,
                              stop_during_cleanup=stop_during_cleanup):
                playback = PlaybackService()
                if qt_style_callback:
                    def defer_to_qt(_action):
                        playback.player.stop_event.set()
                        return True

                    host_restart = Mock(side_effect=defer_to_qt)
                    playback.set_restart_handler(host_restart)
                plugin = self.make_plugin('occupied')
                plugin.private_desktop = True
                plugin._private_battle = SimpleNamespace(attempt=object())
                plugin.bridge.closed = False
                plugin.bridge.native_operation_pending = False
                lobby = plugin.recovery.lobby = Mock(pid=17, **{'is_running.return_value': True,
                                                                'net_connections.return_value': []})
                client = Mock(pid=18, **{'is_running.return_value': True, 'children.return_value': []})
                start = plugin.start.side_effect

                def begin(**kwargs):
                    start(**kwargs)
                    watch = network._active.get()
                    watch.bind(SimpleNamespace(client=client, lobby=lobby, desktop=None))
                    if trigger == 'network':
                        watch.fail('大厅或冒险连接已断开', watch.epoch)
                    else:
                        plugin.room_only = kwargs['room_only']
                        plugin.session.joined_room = plugin.session.target
                        plugin.session.entered_at = 100
                        plugin._private_battle = Mock(
                            process=None, bound_process=None,
                            attempt=SimpleNamespace(session=plugin.session, target=plugin.session.target),
                            **{'same_connection.return_value': True,
                               'background.status.return_value': {'state': 'guarded'},
                               'confirm_suppressed_without_child.return_value': False},
                        )
                        self.assertTrue(plugin._advance_private_battle(190))
                        self.assertIn('本局私有 Unity 启动未获确认', plugin.workflow_restart_reason)

                def close(*, wait=True):
                    plugin.closed.set()
                    plugin.cleanup_pending = True
                    if stop_during_cleanup:
                        playback.stop()

                def cleanup():
                    if plugin.retry_cleanup.call_count == 2:
                        plugin._private_battle = None
                        plugin.cleanup_pending = False

                plugin.start.side_effect = begin
                plugin.close = Mock(side_effect=close)
                plugin.retry_cleanup = Mock(side_effect=cleanup)
                rows = []

                def first_row(*_):
                    rows.append(playback._current_workflow_row)
                    plugin.close.assert_called_once_with(wait=False)
                    self.assertTrue(plugin.cleanup_pending)
                    self.assertIs(playback._adventure_plugin, plugin)
                    lobby.is_running.return_value = False
                    plugin.bridge.closed = True
                    self.assertFalse(plugin.retired_lobby_exited())
                    return True

                replacement = self.make_plugin('idle')
                def make_owner(*_args, **_kwargs):
                    if not rows:
                        return plugin
                    self.assertFalse(plugin.cleanup_pending)
                    playback.player.stop_event.set()
                    return replacement

                plan = Workflow(steps=[
                    {'kind': 'module', 'repeats': 1},
                    {'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1},
                ])
                with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', side_effect=make_owner) as factory, \
                        patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value={
                            'chapters': [1], 'stall_seconds': 20, 'server_id': 1, 'private_desktop': True}), \
                        patch.object(network.GameNetworkWatch, '_run'), \
                        patch('macroflow.services.workflow._run_module_step', side_effect=first_row):
                    if trigger == 'network' and stop_during_cleanup:
                        with self.assertRaises(PlaybackStopped):
                            run_workflow(playback, plan, start_index=1, include_global_modules=False)
                    else:
                        result = run_workflow(playback, plan, start_index=1, include_global_modules=False)
                        if stop_during_cleanup:
                            self.assertEqual(result, {'ok': False, 'detail': '工作流已停止'})
                self.assertEqual(rows, [] if stop_during_cleanup else [1])
                self.assertEqual(factory.call_count, 1 if stop_during_cleanup else 2)
                self.assertEqual(plugin.retry_cleanup.call_count, 0 if stop_during_cleanup else 2)
                plugin.bridge.send.assert_not_called()
                plugin.battle_exit.request.assert_not_called()
                if qt_style_callback:
                    host_restart.assert_not_called()

    def test_fixture_assertion_fails_instead_of_replaying_forever(self):
        playback = PlaybackService()
        plan = Workflow(steps=[{'kind': 'module', 'repeats': 1}])
        with patch('macroflow.services.workflow._run_module_step', side_effect=AssertionError('fixture failure')):
            with self.assertRaisesRegex(AssertionError, 'fixture failure'):
                run_workflow(playback, plan, include_global_modules=False)

    def test_accepted_popup_replay_with_stop_flag_does_not_return_to_old_lobby(self):
        playback = PlaybackService()
        plugin = self.make_plugin('occupied')
        start = plugin.start.side_effect

        def begin(**kwargs):
            start(**kwargs)
            plugin.restore_pending = True
            watch = network._active.get()
            watch.bind(SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None))
            watch.fail('网络连接不稳定弹窗持续 3 秒', watch.epoch)

        def restart(_action):
            playback.player.stop_event.set()
            return True

        plugin.start.side_effect = begin
        playback.set_restart_handler(restart)
        plan = Workflow(steps=[{'kind': 'plugin', 'plugin': 'adventure_rooms', 'repeats': 1}])
        with patch('macroflow.execution.adventure_plugin.AdventureRoomPlugin', return_value=plugin), \
                patch('macroflow.execution.adventure_plugin.current_adventure_config', return_value={
                    'chapters': [1], 'stall_seconds': 20, 'server_id': 1}), \
                patch.object(network.GameNetworkWatch, '_run'):
            with self.assertRaises(PlaybackStopped):
                run_workflow(playback, plan, include_global_modules=False)
        self.assertTrue(plugin.closed.is_set())
        self.assertFalse(plugin.restore_pending)
        plugin.battle_exit.request.assert_not_called()
        plugin.bridge.send.assert_not_called()
