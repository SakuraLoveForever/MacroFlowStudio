"""Login proof and replay cleanup, with no real game or native boundaries."""
from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution import game_server
from macroflow.services import workflow as engine
from macroflow.services.playback import PlaybackService
from macroflow.execution.player.control import PlaybackStopped


class ServerLoginProofTests(unittest.TestCase):
    def setUp(self):
        self.now, self.paused = 0., 0.
        self.stop, self.ready_at, self.pause_once = False, 5., False
        self.client = Mock(pid=71, **{'create_time.return_value': 1., 'is_running.return_value': True})
        self.lobby = Mock(pid=73, **{'create_time.return_value': 2., 'is_running.return_value': True})
        self.recovery = Mock(directory=Path('C:/fake-game'), client_entry=Path('C:/fake-game/MicroClient.exe'),
                             desktop=None, client=self.client, lobby=self.lobby)
        self.progress = []
        self.bridges = []
        owner = self
        class FakeBridge:
            def __init__(self, receiver, **options):
                owner.bridges.append(self)
                self.receiver = receiver
                self.master_socket = 'master'
                self.master_probe_status = '已确认账号连接'
                self.master_probed_sockets = set()
                self.closed = False
                self.transport_usable = True
                self.connect = Mock()
                self.send = Mock(side_effect=self.post)
                self.probe_master = Mock()
                self.close = Mock(side_effect=lambda **kwargs: setattr(self, 'closed', True))
            @property
            def adventure_user_id(self):
                return 501 if owner.now - owner.paused >= owner.ready_at else None
            def _send_target(self, socket):
                return 'fake-script', socket, 1
            def post(self, *args, before_post=None, **kwargs):
                return before_post() if before_post is not None else True
        self.enterContext(patch.object(game_server, 'RoomCreationBridge', FakeBridge, create=True))
        self.enterContext(patch.object(game_server, 'current_workspace', return_value=None))
        self.enterContext(patch.object(game_server, 'AdventureRecovery', return_value=self.recovery))
        self.enterContext(patch.object(game_server, 'AdventureLoginCache'))
        self.enterContext(patch.object(game_server, 'game_processes',
            side_effect=lambda names: [self.lobby] if names == {'airlobbypreloader.exe'} else [self.client]))
        self.enterContext(patch.object(game_server, '_starting_client', return_value=self.client))
        self.enterContext(patch.object(game_server, '_bind_existing_lobby', return_value=True))
        self.enterContext(patch.object(game_server, '_lobby_unchanged', return_value=True))
        self.enterContext(patch.object(game_server, 'scaling_warning_owners', return_value=[]))
        warning = Mock(pending=None, close_unqueued=False)
        warning.step.return_value = False
        self.enterContext(patch.object(game_server, 'ScalingWarningCloser', return_value=warning))
        self.enterContext(patch.object(game_server, 'game_launch_interrupted', return_value=False))
        self.enterContext(patch.object(game_server, 'game_focus_protection_enabled', return_value=False))
        self.enterContext(patch.object(game_server.time, 'monotonic', side_effect=lambda: self.now))
        self.publish = self.enterContext(patch.object(game_server, 'publish_game_binding'))

    def wait(self, seconds):
        self.now += seconds
        if self.pause_once and self.now >= 2 and self.paused == 0:
            self.now += 60
            self.paused += 60
        return not self.stop

    def run_server(self):
        game_server.enter_game_server(1, stopped=lambda: self.stop, wait=self.wait,
            progress=self.progress.append, paused_seconds=lambda: self.paused)

    def test_process_identity_alone_does_not_advance_and_probes_only_once(self):
        self.run_server()
        self.assertGreaterEqual(self.now, 5.)
        self.publish.assert_called_once()
        self.assertEqual(len(self.bridges), 1)
        self.bridges[0].connect.assert_called_once()
        self.bridges[0].send.assert_called_once()
        self.bridges[0].close.assert_called_once()

    def test_crashed_flash_processes_time_out_at_120_active_seconds_without_publishing(self):
        self.ready_at = float('inf')
        self.pause_once = True
        with self.assertRaisesRegex(game_server.GameConnectionLost, '120'):
            self.run_server()
        self.assertEqual(self.now - self.paused, 120.)
        self.publish.assert_not_called()
        self.assertEqual(len(self.bridges), 1)
        self.bridges[0].send.assert_called_once()
        self.bridges[0].close.assert_called_once()

    def test_stop_during_login_wait_closes_only_the_probe_and_never_publishes(self):
        self.ready_at = float('inf')
        original = self.wait
        def wait(seconds):
            if self.now >= 1:
                self.stop = True
            return original(seconds)
        self.wait = wait
        self.run_server()
        self.publish.assert_not_called()
        self.assertEqual(len(self.bridges), 1)
        self.bridges[0].close.assert_called_once()

    def test_last_second_attach_and_read_share_the_original_deadline(self):
        self.ready_at = float('inf')
        original = game_server.RoomCreationBridge
        def bridge(*args, **kwargs):
            result = original(*args, **kwargs)
            result.connect.side_effect = lambda *args, **kwargs: setattr(self, 'now', 119.5)
            return result
        with patch.object(game_server, 'RoomCreationBridge', side_effect=bridge):
            with self.assertRaises(game_server.GameConnectionLost):
                self.run_server()
        self.assertEqual(self.now, 120.)
        probe = self.bridges[0]
        self.assertEqual(probe.connect.call_args.kwargs['deadline'], 120.)
        self.assertEqual(probe.send.call_args.kwargs['read_deadline'], 120.)
        self.assertEqual(probe.close.call_args.kwargs['detach_timeout'], 0.)

    def test_probe_retirement_cannot_publish_after_the_shared_deadline(self):
        original = game_server.RoomCreationBridge
        def bridge(*args, **kwargs):
            result = original(*args, **kwargs)
            def close(**kwargs):
                result.closed = True
                self.now = 120.
            result.close.side_effect = close
            return result
        with (patch.object(game_server, 'RoomCreationBridge', side_effect=bridge),
              self.assertRaises(game_server.GameConnectionLost)):
            self.run_server()
        self.publish.assert_not_called()

    def test_server_only_workflow_runs_real_timeout_then_cleanup_before_next_server_selection(self):
        self.ready_at = float('inf')
        playback = PlaybackService()
        order = []
        playback.reset_workflow_runtime = Mock(side_effect=lambda: order.append('reset'))
        def close(action):
            order.append('close-all-game')
            self.assertEqual(self.now, 120.)
            self.ready_at = 121.
        playback.player._execute_close_app = Mock(side_effect=close)
        with (patch.object(engine, '_wait_active', side_effect=lambda playback, seconds: self.wait(seconds)),
              patch.object(engine, '_wait_before_replay'),
              patch.object(engine, 'close_targets', return_value=[]),
              patch.object(engine, 'get_plugin_settings', return_value={'server_id': 1})):
            result = engine.run_workflow(playback,
                Workflow(steps=[{'kind': 'plugin', 'plugin': 'game_server', 'repeats': 1}]),
                include_global_modules=False, include_script_globals=False)
        self.assertTrue(result['ok'])
        self.assertEqual(order, ['reset', 'close-all-game'])
        self.assertEqual(len(self.bridges), 2)
        self.assertEqual(self.now, 121.)
        self.publish.assert_called_once()


class WorkflowReplayGameCleanupTests(unittest.TestCase):
    def run_workflow(self, *, external=False, test_mode=False, cleanup_failure=False, stop_cleanup=False):
        playback = PlaybackService()
        order = []
        playback.reset_workflow_runtime = Mock(side_effect=lambda: order.append('reset-services'))
        def cleanup(action):
            order.append('close-game')
            self.assertIn('AirLobbyPreloader.exe', action['wait_for_processes'])
            self.assertIn('SSJJ_BattleClient_Unity.exe', action['wait_for_processes'])
            self.assertIn('WDlauncher.exe', action['wait_for_processes'])
            if stop_cleanup:
                playback.stop()
            if cleanup_failure:
                playback.stop()
                raise RuntimeError('owned battle remains')
        playback.player._execute_close_app = Mock(side_effect=cleanup)
        plan = Workflow(steps=[{'kind': 'plugin', 'plugin': 'game_server', 'repeats': 1}])
        calls = [0]
        def server(*args, **kwargs):
            calls[0] += 1
            order.append('select-server')
            if calls[0] == 1 and not external:
                raise game_server.GameConnectionLost('120秒未确认真实账号登录')
            return True
        with (patch.object(engine, '_run_plugin_step', side_effect=server),
              patch.object(engine, '_wait_before_replay'),
              patch.object(engine, 'close_targets', return_value=[]),
              patch.object(engine, 'reset_game_watch')):
            options = dict(include_global_modules=False, include_script_globals=False, test_mode=test_mode,
                           restart_reason='外部自动恢复' if external else None)
            if stop_cleanup:
                with self.assertRaises(PlaybackStopped):
                    engine.run_workflow(playback, plan, **options)
                result = {'ok': False}
            else:
                result = engine.run_workflow(playback, plan, **options)
        return order, result, playback

    def test_server_only_workflow_cleans_all_game_processes_before_automatic_row_one_replay(self):
        order, result, playback = self.run_workflow()
        self.assertEqual(order, ['select-server', 'reset-services', 'close-game', 'select-server'])
        self.assertTrue(result['ok'])

    def test_external_restart_reason_uses_the_same_worker_cleanup_before_row_one(self):
        order, result, playback = self.run_workflow(external=True)
        self.assertEqual(order, ['reset-services', 'close-game', 'select-server'])
        self.assertTrue(result['ok'])

    def test_test_mode_never_closes_the_game(self):
        order, result, playback = self.run_workflow(external=True, test_mode=True)
        self.assertNotIn('close-game', order)

    def test_stop_during_cleanup_prevents_selecting_another_server(self):
        order, result, playback = self.run_workflow(external=True, stop_cleanup=True)
        self.assertNotIn('select-server', order)

    def test_unconfirmed_cleanup_never_restarts_the_first_row(self):
        order, result, playback = self.run_workflow(external=True, cleanup_failure=True)
        self.assertNotIn('select-server', order)

    def test_stop_generation_change_during_reset_prevents_any_close(self):
        playback = PlaybackService()
        playback.player._execute_close_app = Mock()
        def reset():
            playback.stop()
            playback.player.stop_event.clear()
        playback.reset_workflow_runtime = reset
        with self.assertRaises(PlaybackStopped):
            engine._prepare_workflow_replay(playback, test_mode=False)
        playback.player._execute_close_app.assert_not_called()
