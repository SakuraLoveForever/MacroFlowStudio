"""复查（recheck）语义：命中先等一段时间，再次识别仍命中才触发。"""
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from macroflow.execution.player import MacroPlayer
from macroflow.ui.app.guards import GuardsMixin
from macroflow.ui.app.main import MacroFlowApp


def detect_result(detected):
    return (detected, {"x": 1, "y": 2, "width": 3, "height": 4,
                       "center_x": 2, "center_y": 3} if detected else None)


def make_guard(**overrides):
    guard = {
        "key": "<test>",
        "template": Path("images/a.png"),
        "threshold": 0.85,
        "interval_ms": 100,
        "recognize": "image",
        "recheck_enabled": True,
        "recheck_delay_ms": 2000,
        "cooldown_until": 0.0,
        "hold_enabled": False,
        "hold_ms": 0,
        "was_detected": False,
        "match_since": None,
        "match_data": None,
        "not_found_since": None,
        "trigger_kind": "success",
        "click": None,
        "jump_row": 0,
        "jump_action_id": "",
        "scope_action_ids": (),
    }
    guard.update(overrides)
    return guard


class RecheckWindowTests(unittest.TestCase):
    def make_app(self):
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.global_guards = {}
        app.guards_lock = __import__("threading").Lock()
        app.global_detect_cooldown_deadlines = {}
        app.global_detect_trigger_count = 0
        app._evaluating_guards = False
        app.exiting = False
        app._bound_hwnd = Mock(return_value=None)
        app._ui = lambda callback, *args: callback(*args)
        app._global_event = Mock()
        app._log = Mock()
        app.player = MacroPlayer()
        return app

    def evaluate(self, app, guard, detected, now):
        # 每次识别都返回同一结果：复查那一轮会识别两次（复查本身 + 放行确认）。
        def spy(self, guard, screen, origin):
            return detect_result(detected)

        # 守卫引擎的方法来自 GuardsMixin；给 MacroFlowApp 打补丁只是新增一个
        # 属性，self 的查找仍然走 MRO 找到原方法。
        with patch.object(GuardsMixin, "_guard_image_detect", spy):
            return app._evaluate_one_guard(guard, None, None, now)

    def test_recheck_window_restarts_after_the_target_disappears(self):
        # 目标第一次出现后消失、隔很久再出现：仍然要重新等一遍复查延迟，
        # 不能因为旧起点已经过时就当场触发。
        app = self.make_app()
        guard = make_guard()
        self.assertIsNone(self.evaluate(app, guard, True, 0.0))
        self.assertIn("recheck_started_at", guard)
        # 复查窗口没到期时本轮不做识别，也就看不到目标已经消失；窗口到期后的
        # 这一轮才会识别到「不在」，于是把起点清掉，重新开始算。
        self.assertIsNone(self.evaluate(app, guard, False, 1.0))
        self.assertIn("recheck_started_at", guard)
        self.assertIsNone(self.evaluate(app, guard, False, 2.5))
        self.assertNotIn("recheck_started_at", guard)
        # 目标又出现：这一轮只是重新开始复查，不是命中。
        self.assertIsNone(self.evaluate(app, guard, True, 100.0))
        self.assertIn("recheck_started_at", guard)
        # 等够延迟后再识别仍命中才触发。
        self.assertIsNone(self.evaluate(app, guard, True, 100.5))
        self.assertIsNotNone(self.evaluate(app, guard, True, 103.0))

    def test_recheck_stays_blocked_while_delay_runs(self):
        app = self.make_app()
        guard = make_guard()
        self.assertIsNone(self.evaluate(app, guard, True, 0.0))
        self.assertIsNone(self.evaluate(app, guard, True, 0.5))
        self.assertIsNone(self.evaluate(app, guard, True, 1.5))
        hit = self.evaluate(app, guard, True, 2.5)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["kind"], "success")


if __name__ == "__main__":
    unittest.main()
