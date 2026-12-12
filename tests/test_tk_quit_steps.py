"""Quitting the Tk shell runs every cleanup step even when one of them fails."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from macroflow.ui.app.runtime.hotkeys import RuntimeHotkeysMixin


class _Root:
    def __init__(self, order: list[str]) -> None:
        self.order = order

    def destroy(self) -> None:
        self.order.append("destroy")


class QuitStepsTests(unittest.TestCase):
    def make_app(self, failing: set[str]):
        order: list[str] = []
        logs: list[str] = []

        def step(name: str, boom: bool = False):
            def run() -> None:
                order.append(name)
                if boom:
                    raise RuntimeError(f"{name} 失败")
            return run

        app = RuntimeHotkeysMixin.__new__(RuntimeHotkeysMixin)
        app.exiting = False
        app._cancel_workflow_recovery = step("recovery")
        app.recorder = SimpleNamespace(running=False)
        app.stop_recording = step("stop_recording")
        app._persist_workflow_draft = step("draft")
        app._finish_client_capture = step("capture")
        app.workflow_stop = mock.Mock()
        app.player = mock.Mock()
        app._stop_hotkey_script = step("hotkey_script")
        app._clear_global_guards = step("guards")
        app._shutdown_detection_worker = step("detection")
        app.cursor_tracking = False
        app._stop_cursor_tracking = step("cursor")
        app.input_guard = SimpleNamespace(stop=step("input", "input" in failing))
        app._hide_recording_mini = step("mini", "mini" in failing)
        app._stop_hotkeys = step("hotkeys", "hotkeys" in failing)
        app._stop_tray = step("tray", "tray" in failing)
        app._flush_log_dedup = step("flush")
        app.ui_queue = SimpleNamespace(flush=step("queue_flush"), close=step("queue_close"))
        app.root = _Root(order)
        app._log = logs.append
        return app, order, logs

    def test_a_failing_step_does_not_stop_the_rest(self) -> None:
        app, order, logs = self.make_app({"input", "tray"})
        app._quit_app()
        self.assertEqual(
            order,
            ["recovery", "draft", "capture", "hotkey_script", "guards", "detection",
             "input", "mini", "hotkeys", "tray", "flush", "queue_flush",
             "queue_close", "destroy"],
        )
        self.assertTrue(any("释放输入锁" in line for line in logs), logs)
        self.assertTrue(any("关闭托盘" in line for line in logs), logs)
        self.assertTrue(app.exiting)

    def test_a_second_close_does_nothing(self) -> None:
        app, order, _logs = self.make_app(set())
        app._quit_app()
        first = list(order)
        app._quit_app()
        self.assertEqual(order, first)


class PauseControlTests(unittest.TestCase):
    def test_a_dead_tray_does_not_break_the_pause_controls(self) -> None:
        from macroflow.ui.app.execution import ExecutionMixin

        app = ExecutionMixin.__new__(ExecutionMixin)
        app.worker = None
        app.workflow_stop = mock.Mock()
        app.player = mock.Mock()
        app.idle_panel_visible = False
        app.tray_icon = mock.Mock()
        app.tray_icon.update_menu.side_effect = RuntimeError("菜单句柄已失效")
        app._refresh_execution_pause_controls()


if __name__ == "__main__":
    unittest.main()
