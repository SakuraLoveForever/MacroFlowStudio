"""Background contracts for the turn response stability gate."""
from types import SimpleNamespace
import unittest

from macroflow.execution.ssjj_navigation import _TurnFeedback


def sample(yaw, tick):
    return SimpleNamespace(yaw=yaw, client_time=tick)


class TurnFeedbackTests(unittest.TestCase):
    def test_small_jitter_after_a_real_turn_is_stable_across_angle_wrap(self):
        feedback = _TurnFeedback(sample(179.04, 0), 'yaw', 0)
        self.assertFalse(feedback.update(sample(-180.0, 1), .01))
        self.assertFalse(feedback.update(sample(179.997, 2), .04))
        self.assertTrue(feedback.update(sample(-179.997, 3), .07))
        self.assertEqual(feedback.angle, -179.997)

    def test_small_steps_that_keep_accumulating_do_not_settle(self):
        feedback = _TurnFeedback(sample(0, 0), 'yaw', 0)
        for tick in range(1, 101):
            self.assertFalse(feedback.update(sample(10 + tick * .02, tick), tick / 100))
        self.assertTrue(feedback.responded)

    def test_jitter_at_the_start_is_not_a_turn_response(self):
        feedback = _TurnFeedback(sample(10, 0), 'yaw', 0)
        for tick in range(1, 101):
            self.assertFalse(feedback.update(sample(10 + (tick % 2) * .006, tick), tick / 100))
        self.assertFalse(feedback.responded)

    def test_a_repeated_snapshot_is_not_a_fresh_stable_tick(self):
        feedback = _TurnFeedback(sample(10, 0), 'yaw', 0)
        current = sample(9.04, 1)
        self.assertFalse(feedback.update(current, .01))
        self.assertFalse(feedback.update(current, .1))
        self.assertFalse(feedback.update(current, 1.0))


if __name__ == '__main__':
    unittest.main()
