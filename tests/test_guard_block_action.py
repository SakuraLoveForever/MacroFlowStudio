import unittest
from unittest import mock

from macroflow.execution.player import MacroPlayer
from macroflow.execution.player.control import EndCurrentScriptRepeatRequest


class BlockInsideGuardHandlerTests(unittest.TestCase):
    def test_a_block_inside_a_handler_does_not_hang_the_round(self):
        player = MacroPlayer()
        player.on_log = lambda text: None
        player.on_status = lambda text: None
        player._handler_depth = 1
        with mock.patch.object(player, "_wait") as wait:
            with self.assertRaises(EndCurrentScriptRepeatRequest):
                player._execute_action({"type": "block"}, None)
        wait.assert_not_called()

    def test_a_block_outside_a_handler_still_waits_for_a_jump(self):
        player = MacroPlayer()
        player.on_log = lambda text: None
        player.on_status = lambda text: None

        def release():
            player._released = True
            raise EndCurrentScriptRepeatRequest()

        with mock.patch.object(player, "_poll_guards", side_effect=release):
            with self.assertRaises(EndCurrentScriptRepeatRequest):
                player._execute_action({"type": "block"}, None)
        self.assertTrue(player._released)


if __name__ == "__main__":
    unittest.main()
