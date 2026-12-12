"""Qt context protocol dispatch and stop propagation without windows or game I/O."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.lobby_rewards import LobbyRewards
from macroflow.services.rewards import RewardService
from macroflow.services.warehouse import WarehouseService
from macroflow.ui.qt.context import AppContext


class BackgroundRewardDispatchTests(unittest.TestCase):
    def test_free_reward_uses_protocol_confirmation_timeout(self):
        rewards = LobbyRewards()
        rewards.receive({'functionName': 'callbackGetRpgAdventureEvent', 'parameters': [
            {'bean': {'eventList': [{'eventId': 90}], 'eventCount': 0}}]})
        reply = threading.Timer(.02, lambda: rewards.receive({
            'functionName': 'callbackFetchRpgAdventureReward', 'parameters': [[], 0, [], 0]}))
        rewards.bridge = SimpleNamespace(session=object(), send=Mock(side_effect=lambda *a: reply.start()))
        context = SimpleNamespace(_ensure_lobby_rewards=lambda: rewards)
        try:
            result = AppContext._background_query(context, 'fetchRpgAdventureReward', [])
        finally:
            reply.join(1)
        self.assertTrue(result['sent'])
        self.assertTrue(rewards.event_claimed)
        self.assertFalse(rewards.unknown)
        self.assertEqual(rewards.bridge.send.call_args.args[:3],
                         ('master', 'fetchRpgAdventureReward', [1]))

    def test_free_reward_choice_parameter_is_not_a_timeout(self):
        rewards = Mock(ready=True)
        context = SimpleNamespace(_ensure_lobby_rewards=lambda: rewards)
        AppContext._background_query(context, 'fetchRpgAdventureReward', [1])
        rewards.claim_free_event.assert_called_once_with()


class BackgroundServiceStopTests(unittest.TestCase):
    def test_stop_dismisses_execution_window_while_worker_cleanup_is_pending(self):
        from macroflow.ui.qt.app import MainWindow

        context = SimpleNamespace(recovery=Mock(), interval_plugins=Mock(),
                                  playback=SimpleNamespace(running=True, stop=Mock()),
                                  playbackEvent=Mock(), recording=SimpleNamespace(running=False))
        window = SimpleNamespace(context=context, mini=Mock(), banner=Mock(),
                                 _execution_window=Mock(), _update_controls=Mock(),
                                 _scheduled_session=None, navigation_minimap=Mock())
        context.playbackEvent.emit.side_effect = lambda event: MainWindow._on_playback_event(window, event)
        context.playback.stop.side_effect = lambda: window.navigation_minimap.handle_event.assert_called_once_with(
            {'kind': 'stopped'})
        AppContext.stop(context)
        context.playback.stop.assert_called_once_with()
        self.assertTrue(context.playback.running)
        window.mini.hide.assert_called_once_with()
        window._execution_window.handle.assert_called_with({'kind': 'stopped'})
        window.navigation_minimap.handle_event.assert_called_once_with({'kind': 'stopped'})
        window.navigation_minimap.shutdown.assert_not_called()

    def test_global_stop_stops_background_service_work_but_keeps_listeners(self):
        rewards = RewardService(autostart=False)
        warehouse = WarehouseService.__new__(WarehouseService)
        warehouse.stop_event = threading.Event()
        warehouse._claim_lock = threading.RLock()
        warehouse.inventory = SimpleNamespace(revision=0)
        warehouse.closed = False
        warehouse._listener_stop = threading.Event()
        context = SimpleNamespace(recovery=Mock(), interval_plugins=Mock(), playback=Mock(),
                                  reward_service=rewards, warehouse_service=warehouse, playbackEvent=Mock())
        AppContext.stop(context)
        self.assertTrue(warehouse.stop_event.is_set())
        self.assertFalse(rewards.looping())
        self.assertEqual(rewards.stop_reason, 'stopped')
        self.assertFalse(warehouse.closed)
        self.assertFalse(warehouse._listener_stop.is_set())
        self.assertFalse(rewards.closed)
        self.assertFalse(rewards.listener_stop.is_set())
        context.playback.stop.assert_called_once_with()

    def test_global_stop_allows_background_services_to_be_uninitialized(self):
        context = SimpleNamespace(recovery=Mock(), interval_plugins=Mock(), playback=Mock(), playbackEvent=Mock())
        AppContext.stop(context)
        context.playback.stop.assert_called_once_with()


class LobbySelectionTests(unittest.TestCase):
    def test_mutating_services_reject_multiple_lobbies_and_recover_when_unambiguous(self):
        from macroflow.execution.lobby_rewards import lobby_pid as reward_pid
        from macroflow.services.warehouse import lobby_pid as warehouse_pid
        processes = [SimpleNamespace(pid=pid, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)
                     for pid in (7, 8)]
        for select_pid in (reward_pid, warehouse_pid):
            with self.subTest(module=select_pid.__module__):
                with patch('psutil.process_iter', return_value=processes):
                    with self.assertRaisesRegex(RuntimeError, '多个'):
                        select_pid()
                with patch('psutil.process_iter', return_value=processes[:1]):
                    self.assertEqual(select_pid(), 7)
