"""F12 from multiple hooks must stop once per physical press, without a UI."""
import threading
import unittest
from unittest.mock import Mock, patch

from macroflow.ui.app.recovery import RecoveryMixin
from macroflow.ui.app.runtime.hotkeys import RuntimeHotkeysMixin, keyboard


class HookApp(RecoveryMixin, RuntimeHotkeysMixin):
    pass


class TkEmergencyHotkeyTests(unittest.TestCase):
    def setUp(self):
        self.app = HookApp()
        self.app._hotkey_pressed = set()
        self.app._emergency_stop_lock = threading.Lock()
        self.app.input_guard = Mock(active=False)
        self.app._cancel_workflow_recovery = Mock()
        self.app.workflow_stop = threading.Event()
        self.app.player = Mock()
        self.app._stop_hotkey_script = Mock()
        self.app.stop_all = Mock()
        self.app._ui = Mock()
        self.app._log = Mock()
        plugins = patch('macroflow.ui.app.plugins_runtime.stop_interval_plugins')
        self.plugins = plugins.start()
        self.addCleanup(plugins.stop)
        with patch('macroflow.ui.app.runtime.hotkeys.keyboard.Listener') as listener:
            self.app._start_hotkeys()
            callbacks = listener.call_args.kwargs
        self.press, self.release = callbacks['on_press'], callbacks['on_release']

    def test_autorepeat_and_focus_hook_share_one_stop_until_physical_release(self):
        for focus in (False, True):
            with self.subTest(focus=focus):
                self.app.input_guard.active = focus
                self.app._emergency_stop_from_hook()
                for _ in range(114):
                    self.press(keyboard.Key.f12)
                self.release(keyboard.Key.f12, injected=True)
                self.press(keyboard.Key.f12)
                self.app._ui.assert_called_once_with(self.app.stop_all)
                self.app.player.stop.assert_called_once()
                self.app._cancel_workflow_recovery.assert_called_once()
                self.plugins.assert_called_once_with(self.app)
                self.assertTrue(self.app.workflow_stop.is_set())
                self.release(keyboard.Key.f12)
                self.press(keyboard.Key.f12)
                self.assertEqual(self.app._ui.call_count, 2)
                self.release(keyboard.Key.f12)
                for mock in (self.app._ui, self.app.player.stop,
                             self.app._cancel_workflow_recovery, self.plugins):
                    mock.reset_mock()

    def test_simultaneous_hooks_reserve_one_stop_before_cleanup(self):
        barrier = threading.Barrier(8)
        threads = [threading.Thread(target=lambda: (barrier.wait(), self.app._emergency_stop_from_hook()))
                   for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.app._ui.assert_called_once_with(self.app.stop_all)
        self.app._cancel_workflow_recovery.assert_called_once()

    def test_release_waits_for_press_reservation_before_clearing_latch(self):
        lock = threading.Lock()
        release_waiting = threading.Event()

        class ObservedLock:
            def __enter__(self):
                release_waiting.set()
                lock.acquire()

            def __exit__(self, *args):
                lock.release()

        self.app._emergency_stop_lock = ObservedLock()
        lock.acquire()
        thread = threading.Thread(target=lambda: self.release(keyboard.Key.f12))
        try:
            thread.start()
            self.assertTrue(release_waiting.wait(1))
            # Finish an overlapping press reservation before release can clear it.
            self.app._hotkey_pressed.add(keyboard.Key.f12.value.vk)
        finally:
            lock.release()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.press(keyboard.Key.f12)
        self.app._ui.assert_called_once_with(self.app.stop_all)


if __name__ == '__main__':
    unittest.main()
