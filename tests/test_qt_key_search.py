"""Pure-background tests for the shared key/mouse action search helpers."""
from __future__ import annotations

import unittest

from macroflow.core.key_search import (
    key_action_matches,
    set_matching_key_action_delays,
)


def _key(name, vk, down=True):
    return {"type": "key", "name": name, "vk": vk, "down": down, "delay_ms": 0}


class KeyActionMatchesTests(unittest.TestCase):
    def test_state_filter(self):
        down = _key("A", 65, True)
        up = _key("A", 65, False)
        self.assertTrue(key_action_matches(down, "A", "down"))
        self.assertFalse(key_action_matches(down, "A", "up"))
        self.assertTrue(key_action_matches(up, "A", "up"))
        self.assertTrue(key_action_matches(down, "", "all"))

    def test_captured_key_does_not_match_mouse_actions(self):
        click = {"type": "click", "button": "left"}
        self.assertFalse(key_action_matches(click, "A", "all", query_kind="key"))
        self.assertTrue(key_action_matches(click, "左键", "all", query_kind="mouse"))
        self.assertFalse(key_action_matches(_key("A", 65), "A", "all", query_kind="mouse"))

    def test_press_state_covers_key_press(self):
        press = {"type": "key_press", "name": "SPACE", "vk": 32}
        self.assertTrue(key_action_matches(press, "SPACE", "press"))
        self.assertFalse(key_action_matches(press, "SPACE", "down"))

    def test_empty_query_only_matches_input_actions(self):
        self.assertFalse(key_action_matches({"type": "delay"}, "", "all"))


class SetMatchingDelaysTests(unittest.TestCase):
    def test_updates_only_matching_actions(self):
        actions = [
            _key("A", 65, True),
            {"type": "delay", "delay_ms": 500},
            _key("B", 66, True),
        ]
        changed = set_matching_key_action_delays(actions, "A", "down", 120)
        self.assertEqual(changed, [0])
        self.assertEqual(actions[0]["delay_ms"], 120)
        self.assertEqual(actions[1]["delay_ms"], 500)

    def test_empty_query_changes_nothing(self):
        actions = [_key("A", 65)]
        self.assertEqual(set_matching_key_action_delays(actions, " ", "all", 50), [])
        self.assertEqual(actions[0]["delay_ms"], 0)


if __name__ == "__main__":
    unittest.main()
