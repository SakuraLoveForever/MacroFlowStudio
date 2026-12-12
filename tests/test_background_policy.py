from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.execution import background_policy as policy
from macroflow.execution import ssjj_navigation as navigation


class BackgroundPolicyTests(unittest.TestCase):
    def test_defaults_match_the_approved_blueprint(self):
        settings = {}
        self.assertFalse(policy.private_desktop_enabled(settings))
        self.assertTrue(policy.no_focus_enabled(settings))

    def test_toggles_read_the_saved_values(self):
        settings = {policy.PRIVATE_DESKTOP_KEY: True, policy.NO_FOCUS_KEY: False}
        self.assertTrue(policy.private_desktop_enabled(settings))
        self.assertFalse(policy.no_focus_enabled(settings))

    def test_apply_policy_pins_both_choices_on_one_player(self):
        player = SimpleNamespace()
        policy.apply_policy(player, {policy.PRIVATE_DESKTOP_KEY: True, policy.NO_FOCUS_KEY: False})
        self.assertTrue(policy.player_private_desktop(player))
        self.assertFalse(policy.player_no_focus(player))
        fresh = SimpleNamespace()
        self.assertFalse(policy.player_private_desktop(fresh))
        self.assertFalse(policy.player_no_focus(fresh))

    def test_navigation_reads_no_focus_from_the_started_run_not_global_settings(self):
        self.assertTrue(navigation._background_input_ready(SimpleNamespace(_background_no_focus=True)))
        self.assertFalse(navigation._background_input_ready(SimpleNamespace(_background_no_focus=False)))
        self.assertFalse(navigation._background_input_ready(SimpleNamespace()))
        self.assertFalse(navigation._background_input_ready(Mock(spec=[])))


if __name__ == '__main__':
    unittest.main()
