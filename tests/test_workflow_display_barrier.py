"""Workflow display preparation and restoration with simulated displays."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from macroflow.core.models import Workflow
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow
from macroflow.input import wininput


STYLE = {'name': '1920×1080_100%', 'width': 1920, 'height': 1080, 'scale_percent': 100}
AREA = {'left': 0, 'top': 0, 'width': 1920, 'height': 1080}
DISPLAY = r'\\.\DISPLAY2'


class WorkflowDisplayRestoreTests(unittest.TestCase):
    initial = ((2520, 1680, 144), 200)
    running = ((1920, 1080, 60), 100)

    def setUp(self):
        self.mode, self.scale = self.initial
        self.device = DISPLAY
        self.playback = PlaybackService()
        self.workflow = Workflow(steps=[{'kind': 'module', 'repeats': 1}],
                                 start_resolution=dict(STYLE, refresh_rate=60))
        self.select_device = self.enterContext(patch.object(
            wininput, 'get_execution_display_device_name', side_effect=lambda: self.device))
        self.enterContext(patch.object(wininput, 'get_display_rect', return_value=AREA))
        self.enterContext(patch.object(wininput, 'get_display_resolution', side_effect=lambda _device: self.mode))
        self.enterContext(patch.object(wininput, 'get_display_scaling', side_effect=lambda _device: self.scale))
        self.write_mode = self.enterContext(patch.object(wininput, 'set_display_resolution', side_effect=self.set_mode))
        self.write_scale = self.enterContext(patch.object(wininput, 'set_display_scaling', side_effect=self.set_scale))
        self.enterContext(patch('macroflow.execution.player.window.time.sleep'))
        self.row = self.enterContext(patch('macroflow.services.workflow._run_module_step', side_effect=self.check_running))

    def set_mode(self, device, width, height, refresh):
        self.assertEqual(device, DISPLAY)
        self.mode = (width, height, refresh or self.mode[2])
        return True

    def set_scale(self, device, percent):
        self.assertEqual(device, DISPLAY)
        self.scale = percent
        return True

    def check_running(self, *_args):
        self.assertEqual((self.mode, self.scale), self.running)
        return True

    def run_workflow(self):
        return run_workflow(self.playback, self.workflow, test_mode=True, include_global_modules=False)

    def test_default_end_restores_the_initial_display_mode_and_scale(self):
        self.assertTrue(self.run_workflow()['ok'])
        self.row.assert_called_once()
        self.assertEqual((self.mode, self.scale), self.initial)

    def test_f12_still_restores_the_initial_display(self):
        def stop(*args):
            self.check_running(*args)
            self.playback.stop()
            return True

        self.row.side_effect = stop
        self.assertFalse(self.run_workflow()['ok'])
        self.assertEqual((self.mode, self.scale), self.initial)

    def test_partial_startup_change_is_rolled_back_when_scaling_fails(self):
        self.write_scale.side_effect = None
        self.write_scale.return_value = False
        with self.assertRaisesRegex(RuntimeError, '缩放'):
            self.run_workflow()
        self.row.assert_not_called()
        self.assertEqual((self.mode, self.scale), self.initial)
        self.assertEqual(self.write_mode.call_args_list,
                         [call(DISPLAY, 1920, 1080, 60), call(DISPLAY, 2520, 1680, 144)])

    def test_replay_reapplies_start_style_without_resolving_a_new_display(self):
        def play(service, *_args):
            self.check_running()
            if self.row.call_count == 1:
                self.mode, self.scale = ((2560, 1440, 120), 125)
                self.device = r'\\.\DISPLAY1'
                service._request_restart({'restart_workflow_restore_repeats': True})
            return True

        self.row.side_effect = play
        self.assertTrue(self.run_workflow()['ok'])
        self.select_device.assert_called_once()
        self.assertEqual(self.row.call_count, 2)
        self.assertEqual(self.write_mode.call_args_list,
                         [call(DISPLAY, 1920, 1080, 60)] * 2 + [call(DISPLAY, 2520, 1680, 144)])
        self.assertEqual((self.mode, self.scale), self.initial)

    def test_restore_uses_the_original_display_when_the_reference_window_closes(self):
        self.playback.player.execution_display = None
        signature = {'title': 'reference'}
        self.workflow.start_resolution['window'] = signature

        def close_window(*args):
            self.check_running(*args)
            reference.return_value = None
            return True

        self.row.side_effect = close_window
        with (patch('macroflow.execution.player.core.resolve_window_signature',
                    return_value=SimpleNamespace(hwnd=999)) as reference,
              patch.object(wininput, 'get_display_device_name_for_window', return_value=DISPLAY) as monitor):
            self.assertTrue(self.run_workflow()['ok'])
        reference.assert_called_once_with(signature)
        monitor.assert_called_once_with(999)
        self.assertEqual((self.mode, self.scale), self.initial)

    def test_missing_original_scale_prevents_startup_writes(self):
        self.scale = None
        with self.assertRaisesRegex(RuntimeError, '启动切换前'):
            self.run_workflow()
        self.write_mode.assert_not_called()
        self.write_scale.assert_not_called()
        self.row.assert_not_called()

    def test_explicit_end_applies_the_selected_style(self):
        self.workflow.end_resolution = {'width': 2560, 'height': 1440, 'refresh_rate': 120, 'scale_percent': 150}
        self.assertTrue(self.run_workflow()['ok'])
        self.assertEqual((self.mode, self.scale), ((2560, 1440, 120), 150))

    def test_resolution_change_that_resets_scaling_is_corrected(self):
        def set_mode(*args):
            self.scale = 125
            return self.set_mode(*args)

        self.scale = self.running[1]
        self.write_mode.side_effect = set_mode
        self.assertTrue(self.run_workflow()['ok'])
        self.assertEqual((self.mode, self.scale), (self.initial[0], self.running[1]))


class WorkflowDisplayBarrierTests(unittest.TestCase):
    def test_start_style_runs_before_first_row_and_again_before_full_recovery(self):
        playback = PlaybackService()
        events = []
        workflow = Workflow(steps=[{'kind': 'module', 'label': 'first', 'repeats': 1},
                                   {'kind': 'module', 'label': 'last', 'repeats': 1}],
                            start_resolution=STYLE)
        def play(service, step, *_args):
            events.append(step['label'])
            if step['label'] == 'last' and events.count('last') == 1:
                service._request_restart({'restart_workflow_restore_repeats': True})
            return True
        with (patch.object(type(playback.player), '_capture_display_style', return_value=(DISPLAY, STYLE)),
              patch.object(type(playback.player), '_set_display_resolution',
                           side_effect=lambda *_a, **_kw: events.append('display')),
              patch('macroflow.services.workflow._run_module_step', side_effect=play)):
            run_workflow(playback, workflow, include_global_modules=False)
        self.assertEqual(events, ['display', 'first', 'last', 'display', 'first', 'last', 'display'])

    def test_failed_scale_change_cannot_execute_first_workflow_row(self):
        playback = PlaybackService()
        workflow = Workflow(steps=[{'kind': 'module', 'repeats': 1}], start_resolution=STYLE)
        with patch.object(wininput, 'get_display_rect', return_value=AREA), \
                patch.object(wininput, 'get_display_resolution', return_value=(1920, 1080, 60)), \
                patch.object(wininput, 'get_display_scaling', return_value=150), \
                patch.object(wininput, 'set_display_scaling', return_value=False), \
                patch('macroflow.execution.player.window.time.sleep'), \
                patch('macroflow.services.workflow._run_module_step') as row:
            with self.assertRaisesRegex(RuntimeError, '缩放'):
                run_workflow(playback, workflow, test_mode=True, include_global_modules=False)
        row.assert_not_called()

    def test_driver_success_requires_readback_of_resolution_and_scale(self):
        player = PlaybackService().player
        player._wait = Mock()
        with patch.object(wininput, 'get_display_rect', return_value=AREA), \
                patch.object(wininput, 'get_display_resolution', return_value=(2560, 1440, 60)), \
                patch.object(wininput, 'get_display_scaling', return_value=150), \
                patch.object(wininput, 'set_display_resolution', return_value=True), \
                patch.object(wininput, 'set_display_scaling', return_value=True):
            with self.assertRaisesRegex(RuntimeError, '确认'):
                player._execute_action(dict(STYLE, type='set_resolution'), None)


if __name__ == '__main__':
    unittest.main()
