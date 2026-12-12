"""Offline popup evidence and bounded recovery; no game or desktop capture."""
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
import psutil

from macroflow.execution.adventure_bridge import AdventureBridge
from macroflow.execution import game_network_watch as network
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from tests import test_adventure_plugin as plugin_tests


class AdventureNetworkErrorTests(unittest.TestCase):
    def frame(self):
        image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        path = Path(__file__).parent / 'fixtures/adventure_network_error.png'
        popup = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        image[255:255 + popup.shape[0], 760:760 + popup.shape[1]] = popup
        return image

    def test_popup_requires_both_dialog_feature_and_network_text(self):
        from macroflow.execution.adventure_network_error import network_popup_visible
        with patch('macroflow.execution.adventure_network_error.recognize_image',
                   return_value='网络连接不稳定，请稍后重试') as recognize:
            self.assertTrue(network_popup_visible(self.frame()))
            recognize.reset_mock()
            self.assertFalse(network_popup_visible(np.zeros((1080, 1920, 3), dtype=np.uint8)))
            recognize.assert_not_called()
        with patch('macroflow.execution.adventure_network_error.recognize_image', return_value='背包已满'):
            self.assertFalse(network_popup_visible(self.frame()))

    def test_scaled_popup_is_recognized_without_screen_capture(self):
        from macroflow.execution.adventure_network_error import network_popup_visible
        with patch('macroflow.execution.adventure_network_error.recognize_image',
                   return_value='网络连接不稳定'):
            self.assertTrue(network_popup_visible(cv2.resize(self.frame(), (960, 540))))

    def plugin(self):
        plugin = plugin_tests.AdventurePluginTests().loading_plugin()
        plugin.room_only = True
        plugin.network_entry._capture = Mock(return_value=(self.frame(), (0, 0), 1, (0, 0, 1920, 1080)))
        return plugin

    def test_post_battle_loading_blocks_new_rooms_even_after_quota_refresh(self):
        plugin = self.plugin()
        plugin.session.phase = 'idle'
        plugin.session.entered_at = None
        plugin.session.battle_returned_at = 12
        plugin.session.player = plugin_tests.player()
        plugin.session.guild = ''
        plugin.session.rooms_ready = True
        plugin.session.rooms = {'1': plugin_tests.room()}
        plugin.bridge.master_socket = 'master'
        plugin.last_popup_probe = 11.9  # This frame was sampled before the battle returned.
        clock = [12.]
        with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=False), \
                patch('macroflow.execution.adventure_plugin.loading_shell_visible', return_value=True, create=True), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=lambda: clock[0]):
            plugin.tick(clock[0])
            clock[0] += plugin.stall_seconds - .5
            plugin.tick(clock[0])
            self.assertIsNone(plugin.workflow_restart_reason)
            clock[0] += .5
            plugin.tick(clock[0])
        self.assertIn('大厅加载', plugin.workflow_restart_reason or '')
        plugin.bridge.send.assert_not_called()

    def test_post_battle_loading_that_clears_resumes_normal_selection(self):
        plugin = self.plugin()
        plugin.session.phase = 'idle'
        plugin.session.entered_at = None
        plugin.session.battle_returned_at = 12
        plugin.session.player = plugin_tests.player()
        plugin.session.guild = ''
        plugin.session.rooms_ready = True
        plugin.session.rooms = {'1': plugin_tests.room()}
        plugin.bridge.master_socket = 'master'
        with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=False), \
                patch('macroflow.execution.adventure_plugin.loading_shell_visible',
                      side_effect=[True, False], create=True), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=12):
            plugin.tick(12)
            plugin.bridge.send.assert_not_called()
            plugin.tick(13)
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertTrue(any(call.args[1] == 'createMultipleRpgTeam' for call in plugin.bridge.send.call_args_list))

    def test_missing_post_battle_frame_does_not_confirm_sustained_loading(self):
        plugin = self.plugin()
        plugin.session.phase = 'idle'
        plugin.session.battle_returned_at = 12
        with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=False), \
                patch('macroflow.execution.adventure_plugin.loading_shell_visible', return_value=True), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=12):
            self.assertTrue(plugin._network_failure(12))
            plugin.network_entry._capture.return_value = None
            self.assertFalse(plugin._network_failure(12 + plugin.stall_seconds))
        self.assertIsNone(plugin.workflow_restart_reason)

    def test_popup_must_persist_three_seconds_then_requests_fresh_workflow(self):
        plugin = self.plugin()
        with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True), \
                patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10):
            plugin.tick(10)
            plugin.tick(12.9)
            self.assertIsNone(plugin.workflow_restart_reason)
            plugin.tick(13)
        self.assertIn('3 秒', plugin.workflow_restart_reason)

    def test_either_popup_reporter_can_request_recovery_again_after_a_restart(self):
        for reporters in (('adventure', 'monitor'), ('monitor', 'adventure')):
            with self.subTest(reporters=reporters):
                player = MacroPlayer(on_restart_workflow_request=Mock(return_value=True))
                recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None)
                recovery.client.create_time.return_value = 10
                recovery.lobby.create_time.return_value = 11
                recovery.client.children.return_value = []
                recovery.lobby.net_connections.return_value = []
                for reporter in reporters:
                    watch = network.GameNetworkWatch(player, lifecycle_lock=threading.RLock(),
                                                     stop_generation=lambda: 0)
                    watch.bind(recovery)
                    watch._capture_client = Mock(return_value=None)
                    watch.entry._capture = Mock(return_value=('frame', (0, 0), 42, (0, 0, 1024, 650)))
                    plugin = self.plugin()
                    plugin.recovery = recovery
                    token = network._active.set(watch)
                    try:
                        if reporter == 'adventure':
                            with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True), \
                                    patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10):
                                plugin._network_failure(10)
                                plugin._network_failure(13)
                            self.assertIsNone(plugin.workflow_restart_reason)
                            captures = plugin.network_entry._capture.call_count
                            self.assertTrue(plugin._network_failure(13.1))
                            self.assertTrue(plugin._network_failure(14))
                            self.assertEqual(plugin.network_entry._capture.call_count, captures)
                        else:
                            with patch.object(network.adventure_network_error,
                                              'network_popup_visible', return_value=True):
                                watch.tick(10)
                                watch.tick(13)
                        with self.assertRaises(PlaybackStopped):
                            watch.checkpoint()
                    finally:
                        watch.close()
                        network._active.reset(token)
                self.assertEqual(player.on_restart_workflow_request.call_count, 2)

    def test_room_only_popup_uses_exact_watch_binding_and_discards_stale_capture(self):
        for change in ('unrelated binding', 'unreadable identity', 'rebind during capture', 'readable clear'):
            with self.subTest(change=change):
                recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None)
                recovery.client.create_time.return_value = 10
                recovery.lobby.create_time.return_value = 11
                watch = network.GameNetworkWatch(MacroPlayer(), lifecycle_lock=threading.RLock(),
                                                 stop_generation=lambda: 0)
                watch.bind(recovery)
                plugin = self.plugin()
                plugin.recovery = recovery
                token = network._active.set(watch)
                try:
                    with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True), \
                            patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10):
                        plugin._network_failure(10)
                    if change == 'unrelated binding':
                        recovery.lobby.create_time.return_value = 12
                    if change == 'unreadable identity':
                        recovery.lobby.create_time.side_effect = psutil.AccessDenied(3)
                    if change == 'rebind during capture':
                        frame = plugin.network_entry._capture.return_value

                        def capture(*_args):
                            watch.reset()
                            watch.bind(recovery)
                            return frame

                        plugin.network_entry._capture.side_effect = capture
                    with patch('macroflow.execution.adventure_plugin.network_popup_visible',
                               return_value=change != 'readable clear'):
                        plugin._network_failure(13)
                    self.assertFalse(watch.failure)
                    self.assertIsNone(plugin.workflow_restart_reason)
                    if change in {'unrelated binding', 'unreadable identity'}:
                        self.assertIn('等待确认', plugin.session.status)
                        captures = plugin.network_entry._capture.call_count
                        self.assertTrue(plugin._network_failure(13.1))
                        self.assertEqual(plugin.network_entry._capture.call_count, captures)
                finally:
                    watch.close()
                    network._active.reset(token)

    def test_inflight_monitor_clear_cannot_erase_confirmed_adventure_popup(self):
        recovery = SimpleNamespace(client=Mock(pid=2), lobby=Mock(pid=3), desktop=None)
        recovery.client.create_time.return_value = 10
        recovery.lobby.create_time.return_value = 11
        recovery.client.children.return_value = []
        recovery.lobby.net_connections.return_value = []
        player = MacroPlayer(on_restart_workflow_request=Mock(return_value=True))
        watch = network.GameNetworkWatch(player, lifecycle_lock=threading.RLock(),
                                         stop_generation=lambda: 0)
        self.addCleanup(watch.close)
        watch.bind(recovery)
        watch._capture_client = Mock(return_value=None)

        def capture(*_args):
            watch.observe_lobby_popup(watch.lobby_popup_ticket(recovery))
            return ('older clear frame', (0, 0), 42, (0, 0, 1024, 650))

        with patch.object(watch.entry, '_capture', side_effect=capture), \
                patch.object(network.adventure_network_error, 'network_popup_visible', return_value=False):
            watch.tick(13)
        with self.assertRaises(PlaybackStopped):
            watch.checkpoint()
        player.on_restart_workflow_request.assert_called_once()

    def test_slow_first_capture_or_recognition_does_not_count_as_popup_duration(self):
        for slow_stage in ('capture', 'recognition'):
            with self.subTest(slow_stage=slow_stage):
                plugin = self.plugin()
                clock = [10.0]
                frame = plugin.network_entry._capture.return_value
                delayed = [False]

                def delay(stage):
                    if stage == slow_stage and not delayed[0]:
                        clock[0] += 90
                        delayed[0] = True

                def capture(*_args):
                    delay('capture')
                    return frame

                def recognize(_image):
                    delay('recognition')
                    return True

                plugin.network_entry._capture.side_effect = capture
                with patch('macroflow.execution.adventure_plugin.time.monotonic',
                           side_effect=lambda: clock[0]), \
                        patch('macroflow.execution.adventure_plugin.network_popup_visible',
                              side_effect=recognize):
                    plugin.tick(clock[0])
                    self.assertEqual(plugin.network_popup_since, 100)
                    for now in (100.5, 102.99):
                        clock[0] = now
                        plugin.tick(now)
                        self.assertIsNone(plugin.workflow_restart_reason)
                    clock[0] = 103
                    plugin.tick(103)
                self.assertIn('3 秒', plugin.workflow_restart_reason)

    def test_missing_frame_or_disappearing_popup_breaks_continuous_timer(self):
        for missing_frame in (False, True):
            with self.subTest(missing_frame=missing_frame):
                plugin = self.plugin()
                with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True) as visible, \
                        patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10) as clock:
                    plugin.tick(10)
                    if missing_frame:
                        plugin.network_entry._capture.return_value = None
                    else:
                        visible.return_value = False
                    plugin.tick(12)
                    plugin.network_entry._capture.return_value = (self.frame(), (0, 0), 1, (0, 0, 1920, 1080))
                    visible.return_value = True
                    clock.return_value = 13
                    plugin.tick(13)
                    plugin.tick(15.9)
                self.assertIsNone(plugin.workflow_restart_reason)

    def test_confirmed_connection_close_does_not_wait_for_general_stall_timeout(self):
        plugin = self.plugin()
        plugin.bridge.connection_lost = True
        plugin.tick(10)
        self.assertIn('连接已断开', plugin.workflow_restart_reason)

    def test_closed_lobby_recovers_before_delayed_bridge_detach_or_popup_capture(self):
        plugin = self.plugin()
        plugin.bridge.connection_lost = False
        plugin.recovery.lobby = Mock(pid=17)
        plugin.recovery.lobby.is_running.return_value = False
        plugin.recovery.restart = Mock()
        plugin.tick(10)
        self.assertIn('大厅进程已关闭', plugin.workflow_restart_reason)
        plugin.network_entry._capture.assert_not_called()
        plugin.bridge.send.assert_not_called()
        plugin.recovery.restart.assert_not_called()

    def test_closed_lobby_without_standalone_recovery_stops_instead_of_restarting(self):
        plugin = self.plugin()
        plugin.room_only = plugin.auto_restart = False
        plugin.bridge.connection_lost = False
        plugin.recovery.lobby = Mock(pid=17)
        plugin.recovery.lobby.is_running.return_value = False
        plugin._restart_game = Mock()
        self.assertTrue(plugin._network_failure(10))
        self.assertFalse(plugin.session.running)
        self.assertTrue(plugin.stop_event.is_set())
        plugin._restart_game.assert_not_called()
        plugin.network_entry._capture.assert_not_called()

    def test_lobby_closing_during_capture_recovers_even_if_capture_raises(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                plugin = self.plugin()
                plugin.recovery.lobby = Mock(pid=17)
                plugin.recovery.lobby.is_running.return_value = True
                def capture(*args):
                    plugin.recovery.lobby.is_running.return_value = False
                    if failed:
                        raise RuntimeError('window disappeared during capture')
                    return None
                plugin.network_entry._capture.side_effect = capture
                self.assertTrue(plugin._network_failure(10))
                self.assertIn('大厅进程已关闭', plugin.workflow_restart_reason)

    def test_closing_during_failed_capture_cannot_override_pause_or_stop(self):
        for action in ('pause', 'stop', 'pause_resume'):
            with self.subTest(action=action):
                plugin = self.plugin()
                plugin.recovery.lobby = Mock(pid=17)
                plugin.recovery.lobby.is_running.return_value = True
                def capture(*args):
                    plugin.recovery.lobby.is_running.return_value = False
                    if action == 'stop':
                        plugin.stop_event.set()
                    else:
                        plugin.set_paused(True)
                        if action == 'pause_resume':
                            plugin.set_paused(False)
                    raise RuntimeError('window disappeared during capture')
                plugin.network_entry._capture.side_effect = capture
                self.assertTrue(plugin._network_failure(10))
                self.assertIsNone(plugin.workflow_restart_reason)

    def test_disabled_standalone_recovery_stops_without_restarting_client(self):
        for disconnected in (False, True):
            plugin = self.plugin()
            plugin.room_only = plugin.auto_restart = False
            plugin.bridge.connection_lost = disconnected
            plugin._restart_game = Mock()
            with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True), \
                    patch('macroflow.execution.adventure_plugin.time.monotonic', return_value=10):
                plugin._network_failure(10)
                plugin._network_failure(13)
            plugin._restart_game.assert_not_called()
            self.assertFalse(plugin.session.running)
            self.assertTrue(plugin.stop_event.is_set())

    def test_pause_or_stop_during_capture_cannot_publish_a_stale_confirmation(self):
        for action in ('pause', 'stop'):
            plugin = self.plugin()
            frame = plugin.network_entry._capture.return_value
            def capture(*args):
                if action == 'pause':
                    plugin.set_paused(True)
                else:
                    plugin.stop_event.set()
                return frame
            plugin.network_entry._capture.side_effect = capture
            plugin.network_popup_since = 10
            with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True):
                plugin._network_failure(13)
            self.assertIsNone(plugin.workflow_restart_reason)
            self.assertIsNone(plugin.network_popup_since)

    def test_failed_capture_interrupts_popup_confirmation(self):
        plugin = self.plugin()
        plugin.network_popup_since = 10
        plugin.network_entry._capture.side_effect = RuntimeError('surface was replaced')
        with self.assertRaisesRegex(RuntimeError, 'surface'):
            plugin._network_failure(13)
        self.assertIsNone(plugin.network_popup_since)

    def test_pause_and_resume_during_capture_restarts_confirmation_from_next_frame(self):
        plugin = self.plugin()
        frame = plugin.network_entry._capture.return_value
        def capture(*args):
            plugin.set_paused(True)
            plugin.set_paused(False)
            return frame
        plugin.network_entry._capture.side_effect = capture
        plugin.network_popup_since = 10
        with patch('macroflow.execution.adventure_plugin.network_popup_visible', return_value=True):
            plugin._network_failure(13)
        self.assertIsNone(plugin.workflow_restart_reason)
        self.assertIsNone(plugin.network_popup_since)

    def test_confirming_popup_blocks_room_requests_between_image_probes(self):
        plugin = self.plugin()
        plugin.network_popup_since = plugin.last_popup_probe = 10
        self.assertTrue(plugin._network_failure(10.1))
        plugin.network_entry._capture.assert_not_called()

    def test_bridge_tracks_confirmed_channel_close_and_reconnection(self):
        bridge = AdventureBridge(Mock())
        bridge.master_socket, bridge.rpg_socket = 'master', 'rpg'
        bridge.socket_closed('unrelated')
        self.assertFalse(bridge.connection_lost)
        bridge.socket_closed('rpg')
        self.assertTrue(bridge.connection_lost)
        bridge.observe('rpg2', 'in', {'functionName': 'callbackGetRpgRoomList', 'parameters': [[]]}, 2200)
        self.assertFalse(bridge.connection_lost)
