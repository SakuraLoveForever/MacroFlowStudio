import threading
import unittest
from unittest import mock


class _FakePlayer:
    instances: list = []

    def __init__(self) -> None:
        self.on_ocr_engine_wait = None
        self.calls: list = []
        _FakePlayer.instances.append(self)

    def _diagnose_row_list_condition_click(self, action, hwnd, *, result_sink=None, image_path=None):
        self.calls.append({"action": action, "hwnd": hwnd, "image_path": image_path})
        if result_sink is not None:
            result_sink("第 1 行：命中")
        wait = bool(self.on_ocr_engine_wait()) if self.on_ocr_engine_wait else True
        return {"cells": [{"row": 0, "matched": True}], "engine_ready": wait}


class RowDiagnosticServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        _FakePlayer.instances.clear()
        patcher = mock.patch("macroflow.execution.player.MacroPlayer", _FakePlayer)
        patcher.start()
        self.addCleanup(patcher.stop)
        from macroflow.services.row_diagnostic import run_row_list_diagnostic

        self.run = run_row_list_diagnostic

    def test_forwards_action_and_sink(self) -> None:
        lines: list[str] = []
        result = self.run({"type": "row_list_condition_click"}, hwnd=42, result_sink=lines.append)
        self.assertEqual(lines, ["第 1 行：命中"])
        self.assertEqual(result["cells"][0]["row"], 0)
        self.assertEqual(_FakePlayer.instances[0].calls[0]["hwnd"], 42)
        self.assertIsNone(_FakePlayer.instances[0].calls[0]["image_path"])

    def test_empty_image_path_becomes_none(self) -> None:
        self.run({}, image_path="")
        self.assertIsNone(_FakePlayer.instances[0].calls[0]["image_path"])
        self.run({}, image_path="shots/list.png")
        self.assertEqual(_FakePlayer.instances[1].calls[0]["image_path"], "shots/list.png")

    def test_cancel_makes_engine_wait_fail(self) -> None:
        cancel = threading.Event()
        cancel.set()
        result = self.run({}, cancel=cancel)
        self.assertFalse(result["engine_ready"])

    def test_original_engine_wait_callback_is_restored(self) -> None:
        marker = lambda: True
        original = _FakePlayer.__init__

        def init(self):
            original(self)
            self.on_ocr_engine_wait = marker

        with mock.patch.object(_FakePlayer, "__init__", init):
            self.run({})
        self.assertIs(_FakePlayer.instances[0].on_ocr_engine_wait, marker)


if __name__ == "__main__":
    unittest.main()
