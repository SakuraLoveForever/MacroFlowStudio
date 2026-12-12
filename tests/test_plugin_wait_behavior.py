"""Wait budgets and cancellation use fake time and fake game processes only."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution import background_game_actions as actions, game_server
from tests.test_qt_background_start import make_page


class PluginWaitBehaviorTests(unittest.TestCase):
    def test_workflow_editor_keeps_only_each_finite_plugin_reference(self):
        from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
        from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

        for plugin in ('game_server', *BACKGROUND_GAME_PLUGINS):
            with self.subTest(plugin=plugin):
                spin = Mock()
                spin.value.return_value = 1
                dialog = SimpleNamespace(
                    _step={'config': {}}, kind_combo=Mock(), plugin_combo=Mock(),
                    enabled_check=Mock(), unlimited_check=Mock(),
                    repeats_spin=spin, before_spin=spin, interval_spin=spin,
                    server_spin=spin, plugin_wait_check=Mock(),
                    plugin_wait_timeout=Mock(), repeat_start_combo=Mock(),
                )
                dialog.kind_combo.currentData.return_value = 'plugin'
                dialog.plugin_combo.currentData.return_value = plugin
                dialog.plugin_wait_check.isChecked.return_value = True
                dialog.plugin_wait_timeout.value.return_value = 37
                dialog.repeat_start_combo.currentData.return_value = ''
                result = WorkflowStepDialog.step(dialog)
                self.assertNotIn('config', result)
                self.assertNotIn('before_ms', result)

    def test_immediate_run_forwards_wait_settings_to_the_worker(self):
        from macroflow.ui.qt.pages import plugins

        page = make_page()
        dialog = SimpleNamespace(page=Mock(), kind='lobby_adventure_open', _save=Mock(return_value=True))
        plugins.PluginSettingsPanel._start(dialog)
        dialog._save.assert_called_once()
        dialog.page.run_background_game.assert_called_once_with(dialog.kind)
        with patch.object(page.context.playback, 'start_background_job', return_value=True) as start, \
                patch.object(plugins, 'get_plugin_settings', return_value={
                    'wait_timeout_seconds': 37, 'block_until_success': True}), \
                patch.object(plugins, 'run_background_game_action') as run:
            plugins.PluginsPage.run_background_game(page, dialog.kind)
            start.call_args.args[0]()
        self.assertEqual(run.call_args.kwargs['wait_timeout_seconds'], 37)
        self.assertIs(run.call_args.kwargs['block_until_success'], True)

    def test_recognition_sleep_does_not_exceed_remaining_budget(self):
        clock = [0.0]

        def wait(seconds):
            clock[0] += seconds
            return True

        with patch.object(actions.time, 'monotonic', side_effect=lambda: clock[0]), \
                patch('psutil.process_iter', return_value=[
                    SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]), \
                patch.object(actions, 'AdventureRecovery'), \
                patch.object(actions, 'AdventureEntry') as entry:
            entry.return_value.find_surface.return_value = None
            result = actions.run_background_game_action(
                'lobby_adventure_open', stopped=lambda: False, wait=wait,
                progress=Mock(), wait_timeout_seconds=1)
        self.assertIs(result, False)
        self.assertEqual(clock[0], 1.0)

    def test_stop_during_process_lookup_does_not_attach(self):
        stopped = [False]

        def processes(*args):
            stopped[0] = True
            return [SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]

        with patch('psutil.process_iter', side_effect=processes), \
                patch.object(actions, 'AdventureRecovery') as recovery:
            actions.run_background_game_action(
                'lobby_adventure_open', stopped=lambda: stopped[0],
                wait=lambda seconds: True, progress=Mock())
        recovery.assert_not_called()

    def test_server_entry_waits_after_one_launch_until_native_confirmation(self):
        recovery = Mock(directory=Path('C:/game'), client_entry=Path('C:/game/client.exe'))
        wait = Mock(side_effect=lambda seconds: seconds == 0)
        with patch('psutil.process_iter', return_value=[]), \
                patch.object(game_server, 'AdventureRecovery', return_value=recovery), \
                patch.object(game_server, 'AdventureLoginCache'), \
                patch.object(game_server, 'launch_on_user_desktop', return_value=None) as launch:
            game_server.enter_game_server(1, stopped=lambda: False, wait=wait, progress=Mock())
        launch.assert_called_once()
        self.assertGreater(wait.call_args.args[0], 0)
        recovery.restart.assert_not_called()


if __name__ == '__main__':
    unittest.main()
