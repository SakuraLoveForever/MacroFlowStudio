"""Native DPI decoding must agree with the real workflow startup barrier."""
import ctypes
import unittest
from unittest.mock import patch

from macroflow.core.models import Workflow
from macroflow.input import wininput
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import run_workflow


class WorkflowNativeDpiTests(unittest.TestCase):
    def test_recommended_200_percent_display_reaches_100_before_any_row(self):
        for initial in (0, -3, -4):  # Current 200%, 125%, or already 100%.
            with self.subTest(initial=initial):
                state = {'current': initial}
                rows, writes = [], []

                def read(pointer):
                    packet = ctypes.cast(pointer, ctypes.POINTER(
                        wininput._DISPLAYCONFIG_SOURCE_DPI_SCALE_GET)).contents
                    packet.minScaleRel = -4
                    packet.curScaleRel = state['current']
                    packet.maxScaleRel = 2
                    return 0

                def write(pointer):
                    packet = ctypes.cast(pointer, ctypes.POINTER(
                        wininput._DISPLAYCONFIG_SOURCE_DPI_SCALE_SET)).contents
                    writes.append(packet.scaleRel)
                    state['current'] = packet.scaleRel
                    return 0

                def row(_service, step, *_args):
                    self.assertEqual(state['current'], -4)
                    rows.append(step['label'])
                    return True

                workflow = Workflow(
                    steps=[dict(kind='module', label=str(i), repeats=1) for i in range(1, 9)],
                    start_resolution=dict(name='1920x1080_100%', width=1920,
                                          height=1080, scale_percent=100))
                with patch.object(wininput, '_display_config_source_for_device',
                                  return_value=(wininput._LUID(), 0)), \
                        patch.object(wininput.user32, 'DisplayConfigGetDeviceInfo', side_effect=read), \
                        patch.object(wininput.user32, 'DisplayConfigSetDeviceInfo', side_effect=write), \
                        patch.object(wininput, 'get_display_rect',
                                     return_value=dict(left=0, top=0, width=1920, height=1080)), \
                        patch.object(wininput, 'get_display_resolution', return_value=(1920, 1080, 60)), \
                        patch('macroflow.execution.player.window.time.sleep'), \
                        patch('macroflow.services.workflow._run_module_step', side_effect=row):
                    run_workflow(PlaybackService(), workflow, include_global_modules=False)
                self.assertEqual(rows, list(map(str, range(1, 9))))
                self.assertEqual(writes, [] if initial == -4 else [-4, initial])


if __name__ == '__main__':
    unittest.main()
