"""ZeusTool 对齐后新增的 ctx 便捷方法：只校验发出的动作，不碰真实游戏。"""
import unittest
from pathlib import Path

from macroflow.execution.python_script import ScriptContext


class FakeConnection:
    def __init__(self):
        self.calls = []
        self.result = None

    def send(self, payload):
        self.calls.append(payload)

    def recv(self):
        return True, self.result


class ContextZeusToolTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.ctx = ScriptContext(self.connection, Path.cwd())

    def last_action(self):
        method, data = self.connection.calls[-1]
        self.assertEqual(method, "action")
        return data["action"]

    def test_attack_point_uses_fixed_target_and_milliseconds(self):
        self.ctx.attack_point(1.5, 2.5, 3.5, map_id=83, duration_ms=3000)
        action = self.last_action()
        self.assertEqual(action["type"], "ssjj_challenge_aim")
        self.assertEqual(action["fixed_target"], [1.5, 2.5, 3.5])
        self.assertEqual(action["fixed_duration_ms"], 3000)
        self.assertEqual(action["map_id"], 83)
        self.assertNotIn("seconds", action)

    def test_attack_point_keeps_seconds_and_required_origin(self):
        self.ctx.attack_point(0, 1, 2, map_id=100028, seconds=3, required_origin=(0, 1, 2))
        action = self.last_action()
        self.assertEqual(action["seconds"], 3)
        self.assertEqual(action["required_origin"], [0.0, 1.0, 2.0])
        self.assertNotIn("fixed_duration_ms", action)

    def test_attack_point_needs_a_duration(self):
        with self.assertRaises(ValueError):
            self.ctx.attack_point(0, 1, 2, map_id=83)

    def test_stop_attack_releases_the_left_button(self):
        self.ctx.stop_attack()
        action = self.last_action()
        self.assertEqual(action["type"], "mouse_button")
        self.assertEqual(action["button"], "left")
        self.assertFalse(action["down"])

    def test_position_reads_the_map_and_coordinates(self):
        self.connection.result = {"map_id": 47, "target": [1.0, 2.0, 3.0]}
        self.assertEqual(self.ctx.position(), {"map_id": 47, "target": [1.0, 2.0, 3.0]})
        self.assertEqual(self.connection.calls[-1], ("position", {}))

    def test_wait_mobs_absent_and_turn_payloads(self):
        self.ctx.wait_mobs_absent(duration_ms=2500)
        self.assertEqual(self.last_action(), {"type": "ssjj_wait_mobs_absent", "duration_ms": 2500})
        self.ctx.turn(0, -120, steps=4, duration_ms=20)
        action = self.last_action()
        self.assertEqual(action["type"], "turn")
        self.assertEqual((action["dx"], action["dy"], action["steps"], action["duration_ms"]),
                         (0, -120, 4, 20))


if __name__ == "__main__":
    unittest.main()