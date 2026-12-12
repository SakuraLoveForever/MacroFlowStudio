"""Anti-occlusion failures are retried every interval and reported once."""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from macroflow.services import workflow as workflow_service


class _Playback:
    def __init__(self) -> None:
        self.player = mock.Mock()
        self.player.stop_event = threading.Event()
        self.player.paused = False


class ForegroundMinimizerTests(unittest.TestCase):
    def _run_for(self, minimizer, seconds: float) -> None:
        minimizer.start()
        time.sleep(seconds)
        minimizer.stop()
        minimizer._thread.join(2)

    def test_a_failing_minimize_is_reported_only_once(self) -> None:
        playback = _Playback()
        minimizer = workflow_service._ForegroundMinimizer(playback, ["notepad"], 200, None)
        calls = []

        def always_fails(*_args, **_kwargs):
            calls.append(1)
            raise RuntimeError("无法枚举窗口")

        with mock.patch(
            "macroflow.input.foreground_guard.minimize_listed_foreground",
            side_effect=always_fails,
        ), mock.patch.object(workflow_service, "_log") as log:
            self._run_for(minimizer, 0.9)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(log.call_count, 1, log.call_args_list)
        self.assertIn("无法枚举窗口", log.call_args.args[1])

    def test_recovering_reports_a_later_failure_again(self) -> None:
        playback = _Playback()
        minimizer = workflow_service._ForegroundMinimizer(playback, ["notepad"], 200, None)
        outcomes = [RuntimeError("第一轮失败"), "", RuntimeError("第二轮失败"), ""]

        def flaky(*_args, **_kwargs):
            outcome = outcomes.pop(0) if outcomes else ""
            if isinstance(outcome, Exception):
                raise outcome
            return ""

        with mock.patch(
            "macroflow.input.foreground_guard.minimize_listed_foreground",
            side_effect=flaky,
        ), mock.patch.object(workflow_service, "_log") as log:
            self._run_for(minimizer, 1.3)
        messages = [call.args[1] for call in log.call_args_list]
        self.assertEqual(len(messages), 2, messages)
        self.assertIn("第一轮失败", messages[0])
        self.assertIn("第二轮失败", messages[1])


if __name__ == "__main__":
    unittest.main()
