import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin, load_selection, save_selection
from macroflow.execution.adventure_rooms import RoomPolicy
from tests.test_adventure_rooms import catalog, room


class AdventureSettingsLifecycleTests(unittest.TestCase):
    def setUp(self):
        window_restore = patch('macroflow.input.wininput.user32.ShowWindowAsync', return_value=True)
        window_restore.start()
        self.addCleanup(window_restore.stop)

    def plugin(self):
        return AdventureRoomPlugin(SimpleNamespace(), RoomPolicy(catalog()))

    def test_running_covers_session_and_restart_lifecycle(self):
        plugin = self.plugin()
        self.assertFalse(plugin.running)
        plugin.session.start([1])
        self.assertTrue(plugin.running)
        plugin.session.stop()
        plugin.restart_requested = object()
        self.assertTrue(plugin.running)
        plugin.restart_requested = None
        plugin.restarting = True
        self.assertTrue(plugin.running)
        plugin.restarting = False
        self.assertFalse(plugin.running)

    def test_hide_flag_is_off_by_default_and_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'selection.json'
            self.assertFalse(load_selection([1], path)[8])
            save_selection([1], [1], path, hide_after_battle=True)
            self.assertTrue(load_selection([1], path)[8])

    def test_native_desktop_does_not_minimize_without_opt_in(self):
        plugin = self.plugin()
        plugin.recovery.directory = Path('.')
        plugin.entry.ready = True
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin._keep_game_minimized(100)
        minimize.assert_not_called()

    def test_native_hide_only_applies_after_battle_entry(self):
        plugin = self.plugin()
        plugin.hide_after_battle = True
        plugin.recovery.directory = Path('.')
        plugin.entry.ready = True
        with patch('macroflow.execution.adventure_plugin.minimize_game_windows') as minimize:
            plugin._keep_game_minimized(100)
            minimize.assert_not_called()
            plugin.recovery.page = 'battle'
            plugin._keep_game_minimized(101)
            minimize.assert_called_once()

    def test_pause_blocks_tick_and_native_return_hook(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.battle_exit = Mock()
        plugin._observe_page = Mock()
        plugin.set_paused(True)
        plugin.tick(100)
        plugin._observe_page.assert_not_called()
        plugin.battle_exit.set_paused.assert_called_with(True)

    def test_paused_worker_consumes_private_desktop_emergency_stop(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.paused = True
        desktop = SimpleNamespace(f12_requested=True)
        plugin.recovery.desktop = desktop
        plugin.recovery.close = Mock()
        plugin.bridge.close = Mock()
        plugin.battle_exit.close = Mock()
        with patch.object(plugin.closed, 'wait', side_effect=lambda delay: plugin.closed.set()):
            plugin.run()
        self.assertTrue(plugin.stop_event.is_set())
        self.assertFalse(plugin.session.running)
        self.assertFalse(desktop.f12_requested)

    def test_resume_preserves_remaining_room_and_pending_timeout(self):
        plugin = self.plugin()
        plugin.session.entered_at = 40
        plugin.session.pending = ('joinRpgRoom', 80)
        plugin.recovery.waiting_until = 100
        with patch('macroflow.execution.adventure_plugin.time.monotonic', side_effect=[50, 70]):
            plugin.set_paused(True)
            plugin.set_paused(False)
        self.assertEqual(plugin.session.entered_at, 60)
        self.assertEqual(plugin.session.pending, ('joinRpgRoom', 100))
        self.assertEqual(plugin.recovery.waiting_until, 120)

    def test_stop_queues_normal_return_without_blocking_hotkey(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.phase = 'occupied'
        plugin.bridge.pid = 123
        plugin.battle_exit = Mock()
        plugin.stop()
        self.assertTrue(plugin.restore_pending)
        plugin.battle_exit.request.assert_not_called()
        self.assertFalse(plugin.session.running)

    def test_stop_during_join_waits_for_ack_then_returns_late_battle(self):
        plugin = self.plugin()
        plugin.session.start([1])
        plugin.session.target = room()
        plugin.session.pending = ('joinRpgRoom', 120)
        plugin.bridge = Mock(pid=123, rpg_socket='rpg')
        plugin.battle_exit = Mock()
        plugin.battle_exit.find_battle.return_value = None
        plugin.stop()
        self.assertTrue(plugin.restore_pending)
        plugin._restore_lobby(100)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.request.assert_not_called()
        plugin.session.receive({'functionName': 'callbackJoinRpgRoom', 'parameters': [1]})
        plugin._restore_lobby(101)
        plugin.bridge.send.assert_not_called()
        plugin.battle_exit.find_battle.return_value = 456
        plugin._restore_lobby(102)
        plugin.battle_exit.request.assert_called_once()
        plugin.battle_exit.find_battle.return_value = None
        plugin._restore_lobby(103)
        plugin.bridge.send.assert_called_once()
        plugin.session.receive({'functionName': 'callbackLeaveRpgTeam', 'parameters': []})
        plugin._restore_lobby(104)
        self.assertFalse(plugin.restore_pending)
        self.assertFalse(plugin.session.running)

    def test_restore_returns_then_leaves_team_without_restart(self):
        plugin = self.plugin()
        plugin.bridge = Mock(pid=123, rpg_socket='rpg')
        plugin.battle_exit = Mock()
        plugin.battle_exit.find_battle.side_effect = [456, None]
        plugin.restore_pending = True
        plugin.restore_stage = None
        plugin.restore_deadline = None
        plugin._restore_lobby(100)
        plugin.battle_exit.request.assert_called_once()
        plugin.bridge.send.assert_not_called()
        plugin._restore_lobby(101)
        plugin.bridge.send.assert_called_once()
        self.assertEqual(plugin.bridge.send.call_args.args[:3], ('rpg', 'leaveRpgTeam', []))
        plugin.session.phase, plugin.session.pending = 'idle', None
        plugin._restore_lobby(102)
        self.assertFalse(plugin.restore_pending)

    def test_mid_operation_checkpoint_waits_for_resume_and_stop_interrupts_it(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                plugin = self.plugin()
                plugin.set_paused(True)
                checked, finished = threading.Event(), threading.Event()
                outcome = []

                def check():
                    checked.set()
                    outcome.append(plugin.activity_stop.is_set())
                    finished.set()

                worker = threading.Thread(target=check)
                worker.start()
                self.assertTrue(checked.wait(1))
                self.assertFalse(finished.wait(.05))
                plugin.stop() if stop else plugin.set_paused(False)
                self.assertTrue(finished.wait(1))
                worker.join(1)
                self.assertEqual(outcome, [stop])

    def test_cleanup_retries_until_battle_native_handler_is_ready(self):
        plugin = self.plugin()
        plugin.bridge = Mock(pid=123)
        plugin.battle_exit = Mock()
        plugin.battle_exit.request.side_effect = [None, 456]
        plugin.restore_pending = True
        plugin._restore_lobby(100)
        self.assertIsNone(plugin.restore_stage)
        plugin._restore_lobby(101)
        self.assertEqual(plugin.restore_stage, 'battle')

    def test_restoration_timeout_never_restarts_or_kills_existing_game(self):
        plugin = self.plugin()
        plugin.restore_pending = True
        plugin.restore_deadline = 100
        plugin.recovery.restart = Mock()
        plugin.recovery.close = Mock()
        plugin._restore_lobby(100)
        self.assertFalse(plugin.restore_pending)
        plugin.recovery.restart.assert_not_called()
        plugin.recovery.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
