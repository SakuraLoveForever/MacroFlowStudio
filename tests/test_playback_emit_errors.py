"""A failing UI event handler is reported once and stops blocking the rest."""
from __future__ import annotations

import unittest

from macroflow.services.playback import PlaybackService


class EmitErrorTests(unittest.TestCase):
    def test_a_failing_kind_is_reported_once_and_other_kinds_still_flow(self) -> None:
        seen: list[dict] = []

        def handler(event: dict) -> None:
            if event["kind"] == "status":
                raise ValueError("标题栏炸了")
            seen.append(event)

        service = PlaybackService(on_event=handler)
        service._emit("status", text="执行中")
        service._emit("status", text="执行中")
        service._emit("log", text="还活着")

        logs = [event["text"] for event in seen if event["kind"] == "log"]
        self.assertEqual(len(logs), 2, seen)
        self.assertIn("还活着", logs)
        notes = [text for text in logs if text.startswith("界面事件 status 处理失败")]
        self.assertEqual(len(notes), 1, logs)
        self.assertIn("标题栏炸了", notes[0])

    def test_each_new_run_reports_the_same_failing_kind_again(self) -> None:
        seen: list[dict] = []

        def handler(event: dict) -> None:
            if event["kind"] == "status":
                raise ValueError("标题栏炸了")
            seen.append(event)

        service = PlaybackService(on_event=handler)
        service._emit("status", text="执行中")
        # 新一轮（_start 会清掉按轮去重的记录）：同一个故障要再报一次，
        # 否则用户第二次跑起来时界面一点提示都没有。
        service._emit_errors.clear()
        service._emit("status", text="执行中")

        notes = [event["text"] for event in seen
                 if str(event.get("text") or "").startswith("界面事件 status 处理失败")]
        self.assertEqual(len(notes), 2, seen)

    def test_start_clears_the_report_dedupe_set(self) -> None:
        service = PlaybackService(on_event=lambda event: None)
        service._emit_errors.add("status")

        self.assertTrue(service._start("测试", lambda: {"ok": True}))
        self.assertFalse(service._emit_errors)
        service.stop(wait=True)

    def test_a_healthy_run_emits_nothing_extra(self) -> None:
        seen: list[dict] = []
        service = PlaybackService(on_event=seen.append)
        service._emit("status", text="执行中")
        self.assertEqual(seen, [{"kind": "status", "text": "执行中"}])


if __name__ == "__main__":
    unittest.main()
