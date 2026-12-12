"""F8 observed by the focus guard must behave like the ordinary hotkey path."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.ui.qt.context import VK_F8, VK_F9, VK_F7, AppContext


def make_context(*, running: bool, hotkey_running: bool = False):
    calls: list[str] = []
    hotkey_playback = SimpleNamespace(
        running=hotkey_running,
        toggle_pause=lambda: calls.append("hotkey-pause"),
    )
    fake = SimpleNamespace(
        playback=SimpleNamespace(running=running),
        hotkey_playback=hotkey_playback,
        hotkey_map={},
        _hotkey_pressed=set(),
        toggle_pause=lambda: calls.append("pause"),
        toggle_recording=lambda: calls.append("record"),
        emergency_stop=lambda: calls.append("stop"),
        desktopToggleRequested=Mock(),
    )
    return fake, calls


class FocusHotkeyTests(unittest.TestCase):
    def test_f8_pauses_only_while_something_is_running(self):
        fake, calls = make_context(running=True)
        AppContext._on_focus_hotkey(fake, VK_F8)
        self.assertEqual(calls, ["pause"])

    def test_f8_starts_recording_when_idle(self):
        fake, calls = make_context(running=False)
        AppContext._on_focus_hotkey(fake, VK_F8)
        self.assertEqual(calls, ["record"])

    def test_f8_pauses_a_hotkey_script_too(self):
        # 快捷键脚本跑在另一个播放器上，只看主播放器的话 F8 毫无反应。
        fake, calls = make_context(running=False, hotkey_running=True)
        AppContext._on_focus_hotkey(fake, VK_F8)
        self.assertEqual(calls, ["pause"])

    def test_held_f8_fires_once(self):
        # 钩子会把按住不放的自动重复当成新的 keydown 连发，不能一路暂停/继续。
        fake, calls = make_context(running=True)
        for _ in range(4):
            AppContext._on_focus_hotkey(fake, VK_F8)
        self.assertEqual(calls, ["pause"])

    def test_focus_guard_f11_release_requests_desktop_switch_without_other_actions(self):
        fake, calls = make_context(running=True)
        AppContext._on_focus_hotkey(fake, VK_F7)
        fake.desktopToggleRequested.emit.assert_called_once_with()
        self.assertEqual(calls, [])
        self.assertNotIn(VK_F7, fake._hotkey_pressed)

    def test_f9_runs_the_script_once(self):
        fake, calls = make_context(running=True)
        fake._hotkey_run_script = lambda: calls.append("script")
        for _ in range(3):
            AppContext._on_focus_hotkey(fake, VK_F9)
        self.assertEqual(calls, ["script"])


class OrdinaryHotkeyTests(unittest.TestCase):
    """普通热键路径（专注模式关闭时）的去重要和钩子那条一样。"""

    def make(self):
        calls: list[str] = []
        fake = SimpleNamespace(
            playback=SimpleNamespace(running=False),
            hotkey_map={},
            _hotkey_pressed=set(),
            emergency_stop=lambda: calls.append("stop"),
            toggle_pause=lambda: calls.append("pause"),
            toggle_recording=lambda: calls.append("record"),
            _hotkey_run_script=lambda: calls.append("script"),
            _hotkey_run_workflow=lambda: calls.append("workflow"),
            desktopToggleRequested=Mock(),
            _trigger_hotkey_script=lambda binding: calls.append("binding"),
            _append_log=lambda text: None,
        )
        return fake, calls

    def test_f11_requests_one_switch_per_press_and_release_even_without_a_plugin(self):
        fake, calls = self.make()
        fake.hotkey_map[VK_F7] = {'script': 'old_binding'}
        AppContext._on_hotkey_released(fake, VK_F7)  # No down event on this desktop.
        for count in (1, 2):
            for _ in range(4):
                AppContext._on_hotkey_pressed(fake, VK_F7)
            self.assertEqual(fake.desktopToggleRequested.emit.call_count, count - 1)
            AppContext._on_hotkey_released(fake, VK_F7)
            AppContext._on_hotkey_released(fake, VK_F7)
            self.assertEqual(fake.desktopToggleRequested.emit.call_count, count)
        self.assertEqual(calls, [])

    def test_held_f9_starts_the_script_once(self):
        fake, calls = self.make()
        for _ in range(4):
            AppContext._on_hotkey_pressed(fake, VK_F9)
        self.assertEqual(calls, ["script"])


if __name__ == "__main__":
    unittest.main()
