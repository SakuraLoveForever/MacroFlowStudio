"""Resuming a run that is not paused must not touch the focus lock."""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from macroflow.services.playback import PlaybackService


class ResumeGuardTests(unittest.TestCase):
    def make_service(self, paused: bool):
        service = PlaybackService()
        service.player._resume_event = threading.Event()
        if not paused:
            service.player._resume_event.set()
        service._focus_entered = True
        service._focus_lock_taken = True   # 这一轮的锁是它自己拿到的
        guard = mock.Mock()
        guard.active = True
        guard.set_paused.return_value = False   # 重新锁定会失败
        service._focus_guard = guard
        return service, guard

    def test_resume_while_running_keeps_going(self):
        service, guard = self.make_service(paused=False)
        service.stop = mock.Mock()
        service.resume()
        guard.set_paused.assert_not_called()
        service.stop.assert_not_called()

    def test_resume_after_pause_relocks_once(self):
        service, guard = self.make_service(paused=True)
        guard.set_paused.return_value = True
        service.resume()
        guard.set_paused.assert_called_once_with(False)
        self.assertFalse(service.paused)


class ResumeFocusCheckTests(unittest.TestCase):
    """恢复执行时要把「注入前确认目标窗口」重新装回守卫。"""

    def test_resume_puts_the_focus_check_back_on_the_guard(self):
        service = PlaybackService()
        service.player._resume_event = threading.Event()
        service._focus_entered = True
        service._focus_lock_taken = True
        guard = mock.Mock()
        guard.active = True
        guard.set_paused.return_value = True
        service._focus_guard = guard
        seen = []
        service.set_focus_guard(guard, before_input=seen.append)
        service.resume()
        installed = guard.set_before_input.call_args.args[0]
        self.assertIsNotNone(installed)
        installed()
        self.assertEqual(seen, [service.player])


class GuardPauseForwardingTests(unittest.TestCase):
    """守卫跟着这一轮的暂停/继续走，不能带着过期超时当场命中。"""

    def make_service(self):
        service = PlaybackService()
        service._focus_entered = False
        values = []
        service.set_guard_poll(lambda: None, values.append)
        return service, values

    def test_pause_and_resume_forward_to_the_guard(self):
        service, values = self.make_service()
        service.pause()
        service.resume()
        self.assertEqual(values, [True, False])

    def test_stopping_a_paused_run_releases_the_guard(self):
        # 暂停中按停：守卫那边还记着暂停，这一轮结束后没人复位，下一次转发的
        # 暂停/继续就都对不上。
        service, values = self.make_service()
        service.pause()
        service.stop()
        self.assertEqual(values, [True, False])

class FocusOwnershipTests(unittest.TestCase):
    """停止后重开新一轮时，旧线程收尾不能把新一轮刚拿到的锁解掉。"""

    def make_service(self):
        service = PlaybackService()
        guard = SimpleNamespace(active=False, set_before_input=lambda callback: None)

        def start():
            guard.active = True   # 真守卫在 start() 里才置 active
            return True

        def release():
            guard.active = False

        guard.start = start
        guard.block = lambda: True
        guard.stop = lambda: None
        guard.release = release
        service.set_focus_guard(guard)
        service.focus_enabled = True
        return service, guard

    def test_a_finishing_round_leaves_a_lock_it_never_took(self):
        service, guard = self.make_service()
        # 上一轮开始时锁上了，暂停中按 F12 时锁被收走，随后新一轮又重新锁上。
        service._focus_entered = True
        service._focus_lock_taken = False
        guard.active = True
        service._leave_focus()
        self.assertTrue(guard.active, "旧线程的收尾把新一轮的锁解掉了")

    def test_the_round_that_locked_still_releases_it(self):
        service, guard = self.make_service()
        assert service._enter_focus() is True
        self.assertTrue(guard.active)
        service._leave_focus()
        self.assertFalse(guard.active)


class PauseUnlockTests(unittest.TestCase):
    def make_service(self, unlocked: bool):
        service = PlaybackService()
        service._focus_entered = True
        service._focus_lock_taken = True   # 这一轮的锁是它自己拿到的
        guard = mock.Mock()
        guard.active = True
        guard.set_paused.return_value = unlocked
        service._focus_guard = guard
        service.stop = mock.Mock()
        return service, guard

    def test_pause_unlocks_the_keyboard(self):
        service, guard = self.make_service(unlocked=True)
        service.pause()
        guard.set_paused.assert_called_once_with(True)
        self.assertTrue(service.paused)
        service.stop.assert_not_called()

    def test_pause_stops_when_the_lock_cannot_be_released(self):
        # 解不开锁就不能假装暂停：键鼠还锁着，界面却说已暂停，只能靠 F12 逃。
        service, _guard = self.make_service(unlocked=False)
        service.pause()
        self.assertTrue(service.player.stop_event.is_set())
        # 播放器已落成暂停态，让那一轮自己从 wait_while_paused 里看到停止标记。
        self.assertTrue(service.player.paused)


if __name__ == "__main__":
    unittest.main()


class PauseNotificationTests(unittest.TestCase):
    def test_pause_and_resume_notify_the_timers(self):
        service = PlaybackService()
        seen = []
        service.on_paused = lambda: seen.append("paused")
        service.on_resumed = lambda: seen.append("resumed")
        service.player._resume_event = threading.Event()
        service.pause()
        service.resume()
        self.assertEqual(seen, ["paused", "resumed"])


if __name__ == "__main__":
    unittest.main()
