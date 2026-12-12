from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QRect

from macroflow.execution.player.window import WindowMixin
from macroflow.input import wininput
from macroflow.ui.qt import execution_mini


class ExecutionMiniMonitorTests(TestCase):
    def test_uses_execution_monitor_work_area_even_when_parent_is_on_other_monitor(self):
        target = SimpleNamespace(
            geometry=lambda: QRect(-1536, -240, 1280, 720),
            availableGeometry=lambda: QRect(-1536, -214, 1280, 694),
        )
        other = SimpleNamespace(
            geometry=lambda: QRect(0, 0, 1920, 1080),
            availableGeometry=lambda: QRect(0, 0, 1920, 1040),
        )
        owner = SimpleNamespace(screen=lambda: other)
        player = WindowMixin()
        player.execution_display = 'auto'
        mini = SimpleNamespace(
            context=SimpleNamespace(playback=SimpleNamespace(player=player)),
            screen=owner.screen, _screen_owner=owner, _recording=False,
        )
        device = r'\\.\DISPLAY1'
        native_rect = dict(left=-1536, top=-240, width=2560, height=1440)
        selected = dict(left=-1536, top=-214, width=1280, height=694)
        fallback = dict(left=0, top=0, width=1920, height=1040)

        with (
            patch.object(wininput, 'get_execution_display_device_name', return_value=device),
            patch.object(wininput, 'get_display_rect', side_effect=lambda name: native_rect if name == device else None),
            patch.object(execution_mini.QApplication, 'screens', return_value=[other, target]) as screens,
        ):
            self.assertEqual(execution_mini.ExecutionMiniWindow._work_area(mini), selected)
            mini._recording = True
            self.assertEqual(execution_mini.ExecutionMiniWindow._work_area(mini), fallback)
            mini._recording = False
            screens.return_value = [other]
            self.assertEqual(execution_mini.ExecutionMiniWindow._work_area(mini), fallback)
