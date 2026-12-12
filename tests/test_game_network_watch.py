"""Workflow network evidence and cancellation, without native windows or clocks."""
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psutil

from macroflow.execution import game_network_watch as network
from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution.player import MacroPlayer, PlaybackStopped


LOBBY_EXE = Path('C:/game/Lobby/AirLobbyPreloader.exe')
LOBBY_FRAME = ('frame', (0, 0), 42, (0, 0, 1024, 650))


class GameNetworkWatchTests(unittest.TestCase):
    def setUp(self):
        self.player = MacroPlayer()
        self.player.on_restart_workflow_request = Mock(return_value=True)
        self.generation = 0
        self.watch = network.GameNetworkWatch(
            self.player, lifecycle_lock=threading.RLock(),
            stop_generation=lambda: self.generation)
        self.addCleanup(self.watch.close)
        self.recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None)
        self.recovery.client.children.return_value = []
        self.recovery.lobby.net_connections.return_value = []
        self.recovery.client.create_time.return_value = 10
        self.recovery.lobby.create_time.return_value = 11
        self.recovery.lobby.exe.return_value = str(LOBBY_EXE)
        self.watch.bind(self.recovery)
        self.watch.entry._capture = Mock(return_value=LOBBY_FRAME)
        self.watch._capture_client = Mock(return_value=None)
        detector_patch = patch.object(network.adventure_network_error,
                                      'network_popup_visible', return_value=True)
        self.detector = detector_patch.start()
        self.addCleanup(detector_patch.stop)

    def test_lobby_startup_grace_excludes_pause_and_ends_after_binding(self):
        self.watch.reset()
        now = 0
        with (patch.object(network, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch('macroflow.execution.adventure_recovery.game_processes', return_value=[]) as processes):
            self.assertTrue(self.watch.expect_lobby(LOBBY_EXE, 10))
            self.player.pause()
            now = 120
            self.watch.checkpoint()
            processes.assert_not_called()
            self.player.resume()
            self.player._total_pause_seconds = 100
            self.watch.checkpoint()
            processes.assert_called_once()
            self.player.on_restart_workflow_request.assert_not_called()

            self.watch.bind(self.recovery)
            now = 161
            self.watch.checkpoint()
            processes.assert_called_once()
        self.player.on_restart_workflow_request.assert_not_called()

    def test_lobby_that_starts_then_exits_before_binding_replays_row_one(self):
        self.watch.reset()
        lobby = Mock(pid=41)
        lobby.exe.return_value = str(LOBBY_EXE)
        lobby.create_time.return_value = 11
        lobby.is_running.return_value = True
        now = 0
        with (patch.object(network, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch('macroflow.execution.adventure_recovery.game_processes',
                    side_effect=lambda _: [lobby] if lobby.is_running.return_value else [])):
            self.assertTrue(self.watch.expect_lobby(LOBBY_EXE, 10))
            now = 1
            self.watch.tick()
            lobby.is_running.return_value = False
            now = 2
            with self.assertRaises(network.GameNetworkReplayRequested):
                self.watch.checkpoint()

        action = self.player.on_restart_workflow_request.call_args.args[0]
        self.assertEqual(action['restart_workflow_target_row'], 1)
        self.assertTrue(action['plugin_failure_replay'])
        self.assertIn('大厅进程已关闭', action['trigger_reason'])

    def test_unbound_lobby_stays_watched_after_the_startup_deadline(self):
        self.watch.reset()
        lobby = self.recovery.lobby
        now = 0
        with (patch.object(network, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch('macroflow.execution.adventure_recovery.game_processes', return_value=[lobby])):
            self.watch.expect_lobby(LOBBY_EXE, 10)
            now = 60
            self.watch.checkpoint()
            self.player.on_restart_workflow_request.assert_not_called()

            lobby.is_running.return_value = False
            now = 61
            with self.assertRaises(network.GameNetworkReplayRequested) as replay:
                self.watch.checkpoint()
            self.assertIn('大厅进程已关闭', replay.exception.reason)

    def test_unrelated_or_older_lobby_does_not_satisfy_startup(self):
        self.watch.reset()
        foreign = Mock(pid=41, **{'exe.return_value': 'C:/other/Lobby/AirLobbyPreloader.exe',
                                   'create_time.return_value': 20})
        old = Mock(pid=42, **{'exe.return_value': str(LOBBY_EXE), 'create_time.return_value': 8})
        now = 0
        with (patch.object(network, 'time', SimpleNamespace(monotonic=lambda: now)),
              patch('macroflow.execution.adventure_recovery.game_processes', return_value=[foreign, old])):
            self.watch.expect_lobby(LOBBY_EXE, 10)
            now = 60
            with self.assertRaises(network.GameNetworkReplayRequested) as replay:
                self.watch.checkpoint()
            self.assertIn('未检测到游戏大厅', replay.exception.reason)

    def test_rebinding_another_lobby_cannot_hide_the_started_lobby_exit(self):
        self.watch.reset()
        lobby = Mock(pid=41, **{'exe.return_value': str(LOBBY_EXE), 'create_time.return_value': 11})
        with patch('macroflow.execution.adventure_recovery.game_processes', return_value=[lobby]):
            self.watch.expect_lobby(LOBBY_EXE, 10)
            self.watch.tick()
        self.watch.bind(self.recovery)
        self.assertIsNone(self.watch.binding)
        lobby.is_running.return_value = False

        with self.assertRaises(network.GameNetworkReplayRequested) as replay:
            self.watch.checkpoint()
        self.assertIn('大厅进程已关闭', replay.exception.reason)

    def test_three_seconds_requests_full_restart_only_at_execution_checkpoint(self):
        self.watch.tick(0)
        self.watch.tick(2.99)
        self.assertFalse(self.watch.failure)
        self.watch.tick(3)
        self.player.on_restart_workflow_request.assert_not_called()
        caller = threading.get_ident()
        def restart(action):
            self.assertEqual(threading.get_ident(), caller)
            self.assertEqual(action['restart_workflow_target_row'], 1)
            self.assertTrue(action['restart_workflow_restore_repeats'])
            return True
        self.player.on_restart_workflow_request.side_effect = restart
        with self.assertRaises(PlaybackStopped):
            self.watch.checkpoint()
        self.assertIsNone(self.watch.binding)
        self.assertFalse(self.watch.failure)

    def test_repeated_binding_does_not_clear_continuous_popup(self):
        self.watch.tick(0)
        self.watch.bind(self.recovery)
        self.watch.tick(3)
        self.assertTrue(self.watch.failure)

    def test_native_popup_can_confirm_while_the_lobby_has_no_frame(self):
        self.watch._capture_client.return_value = ('native', 42)
        self.watch.entry._capture.return_value = None
        self.watch.tick(0)
        self.watch.tick(2.99)
        self.assertFalse(self.watch.failure)
        self.watch.tick(3)
        self.assertEqual(self.watch.failure, network._NETWORK_POPUP)

    def test_native_and_lobby_popup_windows_do_not_share_continuity(self):
        self.watch.entry._capture.return_value = ('lobby', (0, 0), 42, (0, 0, 1024, 650))
        self.watch._capture_client.return_value = None
        self.watch.tick(0)

        self.watch.entry._capture.return_value = None
        self.watch._capture_client.return_value = ('native', 42)
        self.watch.tick(3)
        self.assertFalse(self.watch.failure)

        self.watch._capture_client.return_value = ('native', 43)
        self.watch.tick(6)
        self.assertFalse(self.watch.failure)
        self.watch.tick(9)
        self.assertEqual(self.watch.failure, network._NETWORK_POPUP)

    def test_native_recognition_error_does_not_hide_confirmed_lobby_popup(self):
        self.watch._capture_client.return_value = ('native', 20)
        self.watch.entry._capture.return_value = ('lobby', (0, 0), 42, (0, 0, 1024, 650))

        def detect(image):
            if image == 'native':
                raise OSError('OCR unavailable for native frame')
            return True

        self.detector.side_effect = detect
        self.watch.tick(0)
        self.watch.tick(3)
        self.assertEqual(self.watch.failure, network._NETWORK_POPUP)
        self.assertEqual([args.args[0] for args in self.detector.call_args_list], ['native', 'lobby'] * 2)

    def test_late_native_frames_confirm_without_counting_pending_as_missing(self):
        self.watch.entry._capture.return_value = None
        self.watch.binding.client.exe.return_value = 'C:/game/MicroClient64/MicroClient.exe'
        del self.watch._capture_client
        release = threading.Event()

        def paint(*_args):
            release.wait(3)
            return 'native'

        info = SimpleNamespace(class_name='SSJJ_MainWnd', process_path=self.watch.binding.client.exe.return_value,
                               client_size=(1920, 1080))
        with (patch.object(network, '_FRAME_CAPTURE_TIMEOUT', .01),
              patch('macroflow.execution.adventure_recovery._windows_for', return_value={20: 2}),
              patch('macroflow.input.wininput.user32.GetAncestor', return_value=20),
              patch('macroflow.input.wininput.get_window_info', return_value=info),
              patch('macroflow.execution.adventure_entry.background_frame', side_effect=paint)):
            for now in (0, 1, 2, 3):
                release.clear()
                try:
                    self.watch.tick(now)
                finally:
                    release.set()
                self.watch.client_capture.flight[2].join(1)
                self.watch.tick(now + .5)
        self.assertEqual(self.watch.failure, network._NETWORK_POPUP)

    def test_late_frame_is_discarded_when_ownership_or_geometry_changes(self):
        for changed in ('binding', 'pause', 'size', 'missing'):
            with self.subTest(changed=changed):
                self.watch.reset()
                self.watch.bind(self.recovery)
                self.watch.entry._capture.return_value = None
                del self.watch._capture_client
                client = self.watch.binding.client
                client.exe.return_value = 'C:/game/MicroClient64/MicroClient.exe'
                self.detector.reset_mock()
                entered, release = threading.Event(), threading.Event()
                info = SimpleNamespace(class_name='SSJJ_MainWnd', process_path=client.exe.return_value,
                                       client_size=(1920, 1080))

                def slow(*_args):
                    entered.set()
                    release.wait(3)
                    return 'stale'

                with (patch.object(network, '_FRAME_CAPTURE_TIMEOUT', .01),
                      patch('macroflow.execution.adventure_recovery._windows_for', return_value={20: 2}) as windows,
                      patch('macroflow.input.wininput.user32.GetAncestor', return_value=20),
                      patch('macroflow.input.wininput.get_window_info', return_value=info),
                      patch('macroflow.execution.adventure_entry.background_frame') as painter):
                    painter.side_effect = lambda *_: slow() if painter.call_count == 1 else None
                    try:
                        self.watch.tick(0)
                        self.assertTrue(entered.wait(1))
                        if changed == 'binding':
                            self.watch.reset()
                            self.watch.bind(self.recovery)
                        elif changed == 'pause':
                            self.player._total_pause_seconds += .5
                        elif changed == 'size':
                            info.client_size = (1024, 650)
                        else:
                            windows.return_value = {}
                            self.watch.tick(1)
                            windows.return_value = {20: 2}
                    finally:
                        release.set()
                    self.watch.client_capture.flight[2].join(1)
                    self.watch.tick(2)
                    self.detector.assert_not_called()
                    self.assertFalse(self.watch.failure)
                self.watch._capture_client = Mock(return_value=None)

    def test_late_air_wrapper_crop_keeps_the_original_lobby_window(self):
        import numpy as np

        del self.watch.entry._capture
        release, entered = threading.Event(), threading.Event()
        lobby = SimpleNamespace(hwnd=42, class_name='ApolloRuntimeContentWindow', process_path=str(LOBBY_EXE),
                                client_size=(1024, 650), window_rect=(10, 10, 1024, 650))
        wrapper = SimpleNamespace(hwnd=43, client_size=(1100, 720), window_rect=(0, 0, 1100, 720))

        def paint(hwnd, *_size):
            if hwnd == 42:
                return None
            entered.set()
            release.wait(3)
            channel = np.tile(np.arange(1100, dtype=np.uint8), (720, 1))
            return np.stack((channel, channel, channel), axis=2)

        with (patch.object(network, '_FRAME_CAPTURE_TIMEOUT', .01),
              patch('macroflow.execution.adventure_recovery._windows_for', return_value={42: 3}),
              patch('macroflow.input.wininput.get_window_info',
                    side_effect=lambda hwnd: lobby if hwnd == 42 else wrapper),
              patch('macroflow.input.wininput.user32.IsWindowVisible', return_value=True),
              patch('macroflow.input.wininput.user32.GetAncestor', return_value=43),
              patch('win32gui.ClientToScreen', side_effect=lambda hwnd, _: (10, 10) if hwnd == 42 else (0, 0)),
              patch('macroflow.execution.adventure_entry.background_frame', side_effect=paint) as capture):
            try:
                self.watch.tick(0)
                self.assertTrue(entered.wait(1))
                self.detector.assert_not_called()
            finally:
                release.set()
            self.watch.lobby_capture.flight[2].join(1)
            self.watch.tick(1)

        self.assertEqual([call.args[0] for call in capture.call_args_list], [42, 43])
        self.assertEqual(self.detector.call_args.args[0].shape, (650, 1024, 3))
        self.assertEqual(self.watch.popup_evidence, {(network._NETWORK_POPUP, 'lobby', 42): (1, 1)})

    def test_interruption_resets_continuous_evidence(self):
        for kind in ('clear', 'missing', 'capture_error', 'pause', 'pause_during_capture'):
            with self.subTest(kind=kind):
                self.watch.reset()
                self.watch.bind(self.recovery)
                self.player.resume()
                self.watch.entry._capture.reset_mock(side_effect=True, return_value=True)
                self.watch.entry._capture.return_value = LOBBY_FRAME
                self.detector.return_value = True
                self.watch.tick(0)
                if kind == 'clear':
                    self.detector.return_value = False
                elif kind == 'missing':
                    self.watch.entry._capture.return_value = None
                elif kind == 'capture_error':
                    self.watch.entry._capture.side_effect = RuntimeError('frame unavailable')
                elif kind == 'pause':
                    self.player.pause()
                else:
                    def pause(*_):
                        self.player._total_pause_seconds += 1
                        return LOBBY_FRAME
                    self.watch.entry._capture.side_effect = pause
                self.watch.tick(2)
                self.player.resume()
                self.detector.return_value = True
                self.watch.entry._capture.side_effect = None
                self.watch.entry._capture.return_value = LOBBY_FRAME
                self.watch.tick(3)
                self.assertFalse(self.watch.failure)
                self.watch.tick(6)
                self.assertTrue(self.watch.failure)

    def test_pid_reuse_and_late_old_events_cannot_poison_new_binding(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        stale = network.connection_failure_callback(3)
        self.watch.tick(0)
        self.recovery.lobby.create_time.return_value = 12
        self.watch.bind(self.recovery)
        stale('old socket closed')
        self.watch.tick(3)
        self.assertFalse(self.watch.failure)
        self.watch.tick(6)
        self.assertTrue(self.watch.failure)

    def test_rebind_during_slow_capture_discards_old_frame(self):
        def rebind(*_):
            self.watch.reset()
            self.watch.bind(self.recovery)
            return LOBBY_FRAME
        self.watch.entry._capture.side_effect = rebind
        self.watch.tick(0)
        self.assertFalse(self.watch.popup_evidence)
        self.assertFalse(self.watch.failure)
        self.detector.assert_not_called()

    def test_f12_during_capture_discards_frame_without_restart(self):
        def stop(*_):
            self.player.stop_event.set()
            return LOBBY_FRAME
        self.watch.entry._capture.side_effect = stop
        self.watch.tick(0)
        self.watch.tick(5)
        self.assertFalse(self.watch.failure)
        self.assertFalse(self.watch.popup_evidence)
        self.detector.assert_not_called()
        self.watch.entry._capture.assert_called_once()

    def test_popup_clock_starts_after_slow_capture_has_finished(self):
        clock = [0]
        def capture(*_):
            clock[0] = 100
            return LOBBY_FRAME
        self.watch.entry._capture.side_effect = capture
        with patch.object(network.time, 'monotonic', side_effect=lambda: clock[0]):
            self.watch.tick()
        self.assertEqual(self.watch.popup_evidence, {(network._NETWORK_POPUP, 'lobby', 42): (100, 100)})
        self.assertFalse(self.watch.failure)

    def test_closed_process_is_confirmed_without_a_frame(self):
        self.recovery.lobby.is_running.return_value = False
        self.watch.tick(0)
        self.assertIn('大厅进程已关闭', self.watch.failure)
        self.watch.entry._capture.assert_not_called()

    def test_transient_process_query_error_does_not_end_monitoring(self):
        self.recovery.lobby.is_running.side_effect = [psutil.AccessDenied(3), True, True, True]
        self.watch.tick(0)
        self.assertFalse(self.watch.failure)
        self.watch.tick(1)
        self.assertEqual(self.watch.popup_evidence, {(network._NETWORK_POPUP, 'lobby', 42): (1, 1)})

    def test_f12_and_stop_generation_prevent_restart(self):
        for stop in ('event', 'generation'):
            with self.subTest(stop=stop):
                self.watch.fail('disconnected', self.watch.epoch)
                if stop == 'event':
                    self.player.stop_event.set()
                else:
                    self.player.stop_event.clear()
                    self.generation += 1
                with self.assertRaises(PlaybackStopped):
                    self.watch.checkpoint()
                self.player.on_restart_workflow_request.assert_not_called()

    def test_private_desktop_uses_and_closes_its_own_handle(self):
        source = Mock(name='source desktop')
        source.name = 'MacroFlow-test'
        self.recovery.desktop = source
        self.watch.bind(self.recovery)
        with patch('macroflow.execution.adventure_desktop.BackgroundDesktop') as factory:
            self.watch.tick(0)
            source.close()
            self.watch.tick(1)
            factory.assert_called_once_with(name='MacroFlow-test')
            self.assertIs(self.watch.entry._capture.call_args.args[0].desktop, factory.return_value)
            self.watch.close()
            factory.return_value.close.assert_called_once()
            source.close.assert_called_once()

    def test_bridge_reports_only_trusted_unexpected_disconnections(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        bridge = AdventureBridge(Mock())
        bridge._network_failure = network.connection_failure_callback(3)
        bridge.master_socket = 17
        bridge.socket_closed(99)
        self.assertFalse(self.watch.failure)
        bridge.socket_closed(17)
        self.assertTrue(self.watch.failure)
        self.watch.reset()
        self.watch.bind(self.recovery)
        bridge._network_failure = network.connection_failure_callback(3)
        bridge.close()
        self.assertFalse(self.watch.failure)

    def test_instrumentation_detach_is_not_game_network_evidence(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        bridge = AdventureBridge(Mock())
        bridge._network_failure = network.connection_failure_callback(3)
        bridge.session = object()
        bridge._detached('connection-terminated', source_session=bridge.session)
        self.assertFalse(self.watch.failure)

    def test_only_recognized_game_protocol_publishes_remote_ports(self):
        token = network._active.set(self.watch)
        self.addCleanup(network._active.reset, token)
        bridge = AdventureBridge(Mock())
        bridge._network_channel = network.game_channel_callback(3)
        bridge.observe(1, 'in', {'functionName': 'unrelated'}, 443)
        self.assertFalse(self.watch.binding.game_ports)
        bridge.observe(2, 'in', {'functionName': 'callBackLoginSuccess', 'parameters': []}, 80)
        self.assertEqual(self.watch.binding.game_ports, {80})
        bridge.close()
        self.assertIsNone(bridge._network_channel)

    def test_scope_restores_existing_check_after_exception(self):
        previous = Mock()
        self.player.on_execution_check = previous
        host = SimpleNamespace(player=self.player, lock=threading.RLock())
        @network.watch_workflow_game(lifecycle_lock=lambda h: h.lock, stop_generation=lambda h: 0)
        def run(_host):
            self.assertIsNotNone(network._active.get())
            raise ValueError('ordinary execution failure')
        with self.assertRaises(ValueError):
            run(host)
        self.assertIs(self.player.on_execution_check, previous)
        self.assertIsNone(network._active.get())

    def test_reused_adventure_worker_uses_the_new_workflow_scope(self):
        from macroflow.execution.adventure_plugin import AdventureRoomPlugin
        plugin = AdventureRoomPlugin(SimpleNamespace())
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        other = network.GameNetworkWatch(self.player, lifecycle_lock=threading.RLock(),
                                         stop_generation=lambda: 0)
        self.addCleanup(other.close)
        seen = []
        def begin(_candidate):
            seen.append(network._active.get())
            plugin.restart_requested = None
            plugin.closed.set()
        with patch.object(plugin, '_begin_start', side_effect=begin):
            for watch in (self.watch, other):
                plugin.closed.clear()
                token = network._active.set(watch)
                try:
                    plugin.start([1], room_only=True)
                finally:
                    network._active.reset(token)
                plugin.run()
        self.assertEqual(seen, [self.watch, other])

    def test_new_start_between_worker_clock_and_lock_uses_new_scope(self):
        from macroflow.execution.adventure_plugin import AdventureRoomPlugin
        plugin = AdventureRoomPlugin(SimpleNamespace())
        plugin.thread = Mock()
        plugin.thread.is_alive.return_value = True
        plugin.network_watch = self.watch
        other = network.GameNetworkWatch(self.player, lifecycle_lock=threading.RLock(),
                                         stop_generation=lambda: 0)
        self.addCleanup(other.close)
        changed, seen = False, []
        def clock():
            nonlocal changed
            if not changed:
                changed = True
                token = network._active.set(other)
                try:
                    plugin.start([1], room_only=True)
                finally:
                    network._active.reset(token)
            return 1
        def begin(_candidate):
            seen.append(network._active.get())
            plugin.restart_requested = None
            plugin.closed.set()
        with patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=clock), patch.object(
                plugin, '_begin_start', side_effect=begin):
            plugin.run()
        self.assertEqual(seen, [other])
