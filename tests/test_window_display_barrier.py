"""Window-selected display styles must be confirmed before workflow rows run."""
from contextlib import ExitStack
import unittest
from unittest.mock import Mock, patch

from macroflow.core.models import Workflow
from macroflow.execution.player import core, window
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow


class WindowDisplayBarrierTests(unittest.TestCase):
    def setUp(self):
        self.playback = PlaybackService()
        self.player = self.playback.player
        self.player.execution_display = None
        self.player.on_resolution_monitor_request = lambda: 999
        self.player._wait = Mock()
        style = {'type': 'set_resolution', 'width': 1920, 'height': 1080, 'scale_percent': 100}
        self.workflow = Workflow(steps=[{'kind': 'module', 'repeats': 1}],
                                 start_resolution=style, end_resolution=style)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(window, 'is_window', return_value=True))
        self.stack.enter_context(patch.object(core.time, 'sleep'))
        self.row = self.stack.enter_context(patch('macroflow.services.workflow._run_module_step',
                                                 return_value=True))
        self.mode = (1280, 720, 60)
        self.scale = 150
        for module in (core, window):
            self.stack.enter_context(patch.object(module, 'get_display_resolution_for_window',
                                                 side_effect=lambda _hwnd: self.mode))
            self.stack.enter_context(patch.object(module, 'get_display_scaling_for_window',
                                                 side_effect=lambda _hwnd: self.scale))
        self.set_mode = self.stack.enter_context(patch.object(window, 'set_display_resolution_for_window',
                                                             return_value=True))
        self.set_scale = self.stack.enter_context(patch.object(window, 'set_display_scaling_for_window',
                                                              return_value=True))
        self.stack.enter_context(patch.object(core, 'get_playback_screen_rect',
                                             return_value={'left': 0, 'top': 0,
                                                           'width': 1920, 'height': 1080}))

    def run_workflow(self, *, test_mode=False):
        run_workflow(self.playback, self.workflow, test_mode=test_mode, include_global_modules=False)

    def test_scale_failure_blocks_first_workflow_row(self):
        self.mode = (1920, 1080, 60)
        self.set_scale.return_value = False
        with self.assertRaisesRegex(RuntimeError, '缩放'):
            self.run_workflow(test_mode=True)
        self.row.assert_not_called()

    def test_driver_success_without_readback_blocks_first_workflow_row(self):
        with self.assertRaisesRegex(RuntimeError, '确认'):
            self.run_workflow(test_mode=True)
        self.row.assert_not_called()

    def test_display_is_read_back_after_settling_before_first_row(self):
        events = []
        def settle(_seconds):
            events.append('settle')
            if len(events) == 2:
                self.mode, self.scale = (1920, 1080, 60), 100
        core.time.sleep.side_effect = settle
        def row(*_args, **_kwargs):
            self.assertEqual((self.mode, self.scale), ((1920, 1080, 60), 100))
            events.append('row')
            return True
        self.row.side_effect = row
        self.run_workflow()
        self.assertEqual(events, ['settle', 'settle', 'row'])


if __name__ == '__main__':
    unittest.main()
