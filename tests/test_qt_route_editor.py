import unittest

from macroflow.ui.qt.action_editor import FIELDS, preview_handler, set_preview_handler
from macroflow.ui.qt.route_editor import mark_label, preview_payload, step_offset


class RouteEditorContractTests(unittest.TestCase):
    def test_route_fields_are_native_not_json(self):
        fields = FIELDS["ssjj_recording"]
        self.assertEqual([(field[0], field[2]) for field in fields], [("__route__", "custom")])

    def test_step_offset_defaults_and_clamps(self):
        self.assertEqual(step_offset({}), 0.0)
        self.assertEqual(step_offset({"recorded_at_ms": "1200"}), 1200.0)
        self.assertEqual(step_offset({"recorded_at_ms": -5}), 0.0)
        self.assertEqual(step_offset({"recorded_at_ms": "bad"}), 0.0)

    def test_mark_label_distinguishes_start_and_gap(self):
        mark = {"gap_ms": 800, "position": [1.4, 2.6, 3.0], "yaw": 90.0, "pitch": -2.5}
        self.assertIn("起点", mark_label(0, mark))
        self.assertIn("间隔 800 ms", mark_label(1, mark))
        self.assertIn("(1, 3, 3)", mark_label(1, mark))

    def test_preview_payload_starts_from_selected_mark_without_mutating(self):
        action = {"kind": "ssjj_recording", "marks": [{"gap_ms": 0}], "duration_ms": 10}
        payload, label = preview_payload(action, 2)
        self.assertEqual(payload["start_step_index"], 2)
        self.assertEqual(payload["marks"], action["marks"])
        self.assertNotIn("start_step_index", action)
        self.assertIn("第 3 个纠正点", label)
        self.assertEqual(preview_payload(action, -3)[0]["start_step_index"], 0)

    def test_preview_handler_roundtrip(self):
        seen = []
        set_preview_handler(lambda action, label: seen.append((action, label)))
        try:
            handler = preview_handler()
            self.assertIsNotNone(handler)
            handler({"kind": "delay"}, "试跑")
            self.assertEqual(seen, [({"kind": "delay"}, "试跑")])
        finally:
            set_preview_handler(None)
        self.assertIsNone(preview_handler())


if __name__ == "__main__":
    unittest.main()
