"""预览单行动作没有动专注模式的开关。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


class PreviewFocusTests(unittest.TestCase):
    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    def make_context(self, focus_setting: bool):
        from macroflow.ui.qt.context import AppContext

        calls = []
        def play_actions(actions, **kwargs):
            # 这一行模拟 play_actions 自己的做法：收锁前先把开关关掉。
            playback.focus_enabled = False
            calls.append(playback.focus_enabled)
            return True

        playback = SimpleNamespace(
            player=SimpleNamespace(),
            running=False,
            focus_enabled=focus_setting,
            play_actions=play_actions,
        )
        context = AppContext.__new__(AppContext)
        context.playback = playback
        context.recovery = SimpleNamespace(phase="idle")
        context.bound_window = None
        context.settings = {"focus_mode_enabled": focus_setting}
        context.interval_plugins = SimpleNamespace(arm_all=lambda: None)
        context._policy_logs = []
        context._append_log = context._policy_logs.append
        return context, playback, calls

    def test_preview_leaves_focus_mode_as_the_user_set_it(self):
        # play_actions 会关掉开关（插件块靠它不收走脚本的锁），预览之后要还原，
        # 否则这一轮剩下的执行就不再锁键鼠。
        from macroflow.ui.qt.context import AppContext
        context, playback, calls = self.make_context(focus_setting=True)
        self.assertTrue(AppContext.preview_action(context, {"type": "delay"}))
        # 预览本身不收锁（play_actions 里关的），收完之后开关还回用户设置。
        self.assertTrue(playback.focus_enabled)
        self.assertIs(playback.player._background_no_focus, True)
        self.focus_protection.assert_called_once_with(False)
        self.assertEqual(len(context._policy_logs), 1)

    def test_preview_with_focus_mode_off_stays_off(self):
        from macroflow.ui.qt.context import AppContext
        context, playback, _calls = self.make_context(focus_setting=False)
        AppContext.preview_action(context, {"type": "delay"})
        self.assertFalse(playback.focus_enabled)

    def test_preview_cannot_take_the_player_while_recovery_waits_for_screen(self):
        from macroflow.ui.qt.context import AppContext
        context, _, calls = self.make_context(focus_setting=False)
        context.recovery.phase = "waiting_screen"
        context.statusChanged = Mock()
        self.assertFalse(AppContext.preview_action(context, {"type": "delay"}))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
