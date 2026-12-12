"""Plugins start detection immediately without opening application windows."""
import unittest
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from tests.test_qt_background_start import make_page


class PluginDetectionStartTests(unittest.TestCase):
    def test_each_plugin_starts_without_its_obsolete_row_delay(self):
        calls = []
        workflow = Workflow(steps=[
            {'kind': 'plugin', 'plugin': plugin, 'before_ms': 20000}
            for plugin in (*BACKGROUND_GAME_PLUGINS, 'game_server', 'adventure_rooms',
                           'process_absence_restart')
        ])
        with patch('macroflow.services.workflow._wait_active',
                   side_effect=lambda _playback, seconds: calls.append(('wait', seconds))), \
                patch('macroflow.services.workflow._run_plugin_step',
                      side_effect=lambda _playback, step, *_: calls.append(('detect', step['plugin']))):
            result = run_workflow(PlaybackService(), workflow, include_global_modules=False)
        self.assertTrue(result['ok'])
        self.assertEqual([value for kind, value in calls if kind == 'wait'], [0] * 7)
        self.assertEqual([value for kind, value in calls if kind == 'detect'],
                         [*BACKGROUND_GAME_PLUGINS, 'game_server', 'adventure_rooms',
                          'process_absence_restart'])

    def test_stopping_before_the_row_never_starts_detection(self):
        playback = PlaybackService()
        playback.player.stop_event.set()
        workflow = Workflow(steps=[{'kind': 'plugin', 'plugin': 'lobby_popup_cleanup'}])
        with patch('macroflow.services.workflow._run_plugin_step') as detect:
            result = run_workflow(playback, workflow, include_global_modules=False)
        self.assertFalse(result['ok'])
        detect.assert_not_called()

    def test_immediate_run_starts_without_a_delay_and_can_be_cancelled_before_start(self):
        from macroflow.ui.qt.pages import plugins

        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                page = make_page()
                with patch.object(page.context.playback, 'start_background_job', return_value=True) as start, \
                        patch.object(plugins.time, 'sleep') as sleep, \
                        patch.object(plugins, 'get_plugin_settings', return_value={'wait_timeout_seconds': 20}), \
                        patch.object(plugins, 'run_background_game_action') as detect:
                    plugins.PluginsPage.run_background_game(page, 'lobby_popup_cleanup')
                    if cancel:
                        page._background_cancel['lobby_popup_cleanup'].set()
                    start.call_args.args[0]()
                sleep.assert_not_called()
                if cancel:
                    detect.assert_not_called()
                    self.assertEqual(page._background_status['lobby_popup_cleanup'], '已停止')
                else:
                    detect.assert_called_once()


if __name__ == '__main__':
    unittest.main()
