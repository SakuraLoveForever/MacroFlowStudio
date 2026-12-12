import unittest

from macroflow.core.models import ACTION_ID_KEY, ensure_action_ids
from macroflow.services.script_import import expanded_action_range


def _rows(count=4):
    actions = [{"type": "delay", "ms": index * 10} for index in range(count)]
    ensure_action_ids(actions)
    return actions


class ScriptImportTests(unittest.TestCase):
    def test_copies_range_with_new_ids(self):
        source = _rows()
        copied = expanded_action_range(source, 2, 3)
        self.assertEqual([action["ms"] for action in copied], [10, 20])
        self.assertTrue(all(action[ACTION_ID_KEY] != source[1][ACTION_ID_KEY] for action in copied))
        self.assertEqual(source[1][ACTION_ID_KEY] != source[2][ACTION_ID_KEY], True)

    def test_rejects_inverted_or_out_of_range(self):
        source = _rows()
        for start, end in ((0, 2), (3, 2), (1, 9)):
            with self.assertRaises(ValueError):
                expanded_action_range(source, start, end)

    def test_migrates_legacy_row_jump_inside_range(self):
        source = [{"type": "jump", "jump_row": 2}, {"type": "delay", "ms": 10}]
        copied = expanded_action_range(source, 1, 2)
        self.assertEqual(copied[0]["jump_action_id"], copied[1][ACTION_ID_KEY])

    def test_rejects_jump_pointing_outside_range(self):
        source = [{"type": "jump", "jump_action_id": ""}, {"type": "delay"}]
        ensure_action_ids(source)
        source[0]["jump_action_id"] = source[1][ACTION_ID_KEY]
        with self.assertRaisesRegex(ValueError, "范围外"):
            expanded_action_range(source, 1, 1)
        self.assertEqual(len(expanded_action_range(source, 1, 2)), 2)


if __name__ == "__main__":
    unittest.main()
