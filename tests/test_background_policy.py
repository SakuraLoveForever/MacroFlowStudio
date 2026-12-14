from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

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

    def test_native_background_folds_each_game_process_with_its_directory(self):
        client, lobby = Mock(), Mock()
        client.exe.return_value = 'C:/Game/MicroClient64/MicroClient.exe'
        lobby.exe.return_value = 'C:/Game/Lobby/AirLobbyPreloader.exe'
        with patch('macroflow.execution.adventure_recovery.game_processes',
                   return_value=[client, lobby]), \
                patch('macroflow.execution.adventure_recovery.minimize_game_windows') as minimize:
            self.assertEqual(policy.minimize_native_game_windows(), 2)
        self.assertEqual(minimize.call_count, 2)
        self.assertEqual([call.args[0] for call in minimize.call_args_list], [client, lobby])
        self.assertEqual([call.args[1].name for call in minimize.call_args_list],
                         ['MicroClient64', 'Lobby'])


if __name__ == '__main__':
    unittest.main()
