"""Retirement keeps the actual weekly worker and mutex owner alive until release."""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.season_weekly import SeasonWeeklyClient
from macroflow.services.participation_weekly import ParticipationWeeklyPlugin
from macroflow.services.weekly_native import NativeWeeklyRounds, retire_weekly_resources
from macroflow.services.weekly_session import WeeklySession
from tests.test_weekly_session import FakePlugin


class RetirementTests(unittest.TestCase):
    def test_native_false_then_success_releases_mutex_only_after_exit_retirement(self):
        r = NativeWeeklyRounds(SimpleNamespace())
        mutex = r._mutex = Mock()
        r._owner_thread = threading.get_ident()
        r.exit.close = Mock(side_effect=[False, True])
        with patch('win32event.ReleaseMutex') as release:
            self.assertIs(r.close(), False)
            self.assertIs(r._mutex, mutex)
            release.assert_not_called()
            mutex.Close.assert_not_called()
            self.assertIs(r.close(), True)
            release.assert_called_once_with(mutex)
            mutex.Close.assert_called_once_with()

    def test_exit_exception_does_not_release_mutex(self):
        r = NativeWeeklyRounds(SimpleNamespace())
        mutex = r._mutex = Mock()
        r._owner_thread = threading.get_ident()
        r.exit.close = Mock(side_effect=RuntimeError('retirement failed'))
        with patch('win32event.ReleaseMutex') as release:
            with self.assertRaises(RuntimeError):
                r.close()
            release.assert_not_called()
            self.assertIs(r._mutex, mutex)

    def test_another_thread_cannot_retire_or_release_the_mutex(self):
        r = NativeWeeklyRounds(SimpleNamespace())
        r._mutex, r._owner_thread = Mock(), threading.get_ident() + 1
        r.exit.close = Mock()
        with patch('win32event.ReleaseMutex') as release:
            self.assertIs(r.close(), False)
            r.exit.close.assert_not_called()
            release.assert_not_called()

    def test_real_client_propagates_explicit_false_from_the_captured_bridge(self):
        c = SeasonWeeklyClient()
        bridge = c.bridge = Mock()
        bridge.close.return_value = False
        self.assertIs(c.close(), False)
        self.assertIsNone(c.bridge)
        bridge.close.assert_called_once_with()

    def test_same_worker_waits_for_original_bridge_and_native_retirement(self):
        bridge = Mock()
        bridge.close.side_effect = [False, True]
        c = SimpleNamespace(bridge=bridge)
        def first_close():
            c.bridge = None
            return False
        c.close = Mock(side_effect=first_close)
        r = SimpleNamespace(close=Mock(side_effect=[False, True]))
        seen = []
        with patch('macroflow.services.weekly_native.time.sleep'):
            retire_weekly_resources(c, r, on_pending=lambda e: seen.append(threading.get_ident()))
        c.close.assert_called_once_with()
        self.assertEqual(bridge.close.call_count, 2)
        self.assertEqual(r.close.call_count, 2)
        self.assertTrue(seen)
        self.assertEqual(set(seen), {threading.get_ident()})

    def session(self, *, inflight, fail_once=False, native=True):
        entered, allow = threading.Event(), threading.Event()
        seen = []
        plugin = FakePlugin()
        count = [0]
        def retire():
            count[0] += 1
            seen.append(threading.get_ident())
            entered.set()
            if fail_once and count[0] == 1:
                raise RuntimeError('retirement failed')
            return allow.is_set()
        if native:
            plugin.native_rounds = SimpleNamespace(round=object() if inflight else None, close=retire, mode=None, step='待执行')
        else:
            plugin.client.close = Mock(side_effect=retire)
        session = WeeklySession()
        with patch('macroflow.services.weekly_session.ParticipationWeeklyPlugin', return_value=plugin):
            session.start(native=native)
            self.assertTrue(entered.wait(2))
        return session, plugin, entered, allow, seen

    def assert_waiting(self, session, plugin, allow, seen):
        worker = session._worker
        self.assertTrue(worker.is_alive())
        self.assertTrue(session.snapshot()['busy'])
        self.assertIs(session._plugin, plugin)
        self.assertNotIn('已释放', session.snapshot()['status'])
        with self.assertRaises(RuntimeError):
            session.start(native=True)
        before = time.monotonic()
        session.stop()
        self.assertLess(time.monotonic() - before, .2)
        self.assertTrue(worker.is_alive())
        allow.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(session.snapshot()['busy'])
        self.assertTrue(seen)
        self.assertEqual(set(seen), {worker.ident})

    def test_inflight_native_cancel_stays_busy_until_retired_and_remains_blocked(self):
        s, p, _, allow, seen = self.session(inflight=True)
        self.assert_waiting(s, p, allow, seen)
        self.assertTrue(s._blocked)
        self.assertFalse(s._cleanup_failed)
        with self.assertRaisesRegex(RuntimeError, '结果未确认'):
            s.start(native=True)

    def test_idle_native_false_then_success_can_restart_only_after_release(self):
        s, p, _, allow, seen = self.session(inflight=False)
        self.assert_waiting(s, p, allow, seen)
        self.assertFalse(s._blocked)
        self.assertFalse(s._cleanup_failed)
        replacement = FakePlugin()
        with patch('macroflow.services.weekly_session.ParticipationWeeklyPlugin', return_value=replacement):
            s.start()
            s._worker.join(2)
        self.assertFalse(s.snapshot()['busy'])

    def test_native_exception_still_retires_on_owner_and_retains_failure_fence(self):
        s, p, _, allow, seen = self.session(inflight=False, fail_once=True)
        self.assert_waiting(s, p, allow, seen)
        self.assertTrue(s._cleanup_failed)
        self.assertTrue(s._blocked)
        self.assertIn('释放曾失败', s.snapshot()['status'])

    def test_sync_only_explicit_false_does_not_pretend_retired(self):
        s, p, _, allow, seen = self.session(inflight=False, native=False)
        self.assert_waiting(s, p, allow, seen)
        self.assertFalse(s._cleanup_failed)
        self.assertFalse(s._blocked)

    def test_unowned_native_listener_entry_is_rejected_before_starting(self):
        plugin = ParticipationWeeklyPlugin(native=True)
        with self.assertRaisesRegex(ValueError, '单工作线程'):
            plugin.start()
        self.assertIsNone(plugin.listener)
        self.assertIsNone(plugin.client.bridge)

    def test_cli_uses_the_same_worker_retirement_in_finally(self):
        from tools.run_participation_weekly import main
        plugin = FakePlugin()
        plugin.snapshot = lambda: {'status': plugin.status}
        plugin.native_rounds = SimpleNamespace(close=Mock(side_effect=[False, False, True]))
        with patch('tools.run_participation_weekly.ParticipationWeeklyPlugin', return_value=plugin), \
             patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False), \
             patch('macroflow.services.weekly_native.time.sleep'):
            self.assertEqual(main(['--native']), 1)
        self.assertEqual(plugin.native_rounds.close.call_count, 3)

    def test_cli_retains_cleanup_error_even_when_later_retirement_succeeds(self):
        from tools.run_participation_weekly import main
        plugin = FakePlugin()
        plugin.snapshot = lambda: {'status': plugin.status}
        plugin.native_rounds = SimpleNamespace(close=Mock(side_effect=[RuntimeError('retire failed'), True]))
        with patch('tools.run_participation_weekly.ParticipationWeeklyPlugin', return_value=plugin), \
             patch('macroflow.execution.adventure_desktop.desktop_key_down', return_value=False), \
             patch('macroflow.services.weekly_native.time.sleep'):
            with self.assertRaisesRegex(RuntimeError, '原生资源释放曾失败'):
                main(['--native'])
        self.assertEqual(plugin.native_rounds.close.call_count, 2)

    def test_direct_native_close_does_not_create_another_cleanup_thread(self):
        plugin = ParticipationWeeklyPlugin(native=True)
        plugin.client.close = Mock()
        plugin.native_rounds._owner_thread = threading.get_ident() + 1
        with patch('threading.Thread') as thread:
            self.assertIs(plugin.close(), False)
        thread.assert_not_called()
        plugin.client.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
