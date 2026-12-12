"""Closing parameters must not terminate a plugin owned by the workflow."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow


class AdventurePanelLifecycleTests(unittest.TestCase):
    def window(self, workflow):
        plugin = Mock()
        context = SimpleNamespace(playback=SimpleNamespace(_adventure_plugin=plugin if workflow else None),
                                  stop=Mock(), _append_log=Mock())
        return SimpleNamespace(plugin=plugin, context=context, stop=Mock(),
                               _timer=SimpleNamespace(stop=Mock()), banner=Mock(), refresh=Mock())

    def test_closing_workflow_settings_keeps_the_running_workflow(self):
        window = self.window(True)
        AdventureRoomWindow.dispose_panel(window)
        window.stop.assert_not_called()
        window._timer.stop.assert_called_once()

    def test_explicit_stop_uses_the_workflow_cancellation_path(self):
        window = self.window(True)
        AdventureRoomWindow.stop(window)
        window.context.stop.assert_called_once()
        window.plugin.stop.assert_not_called()

    def test_standalone_panel_still_stops_its_own_session_on_close(self):
        window = self.window(False)
        AdventureRoomWindow.dispose_panel(window)
        window.stop.assert_called_once()


if __name__ == '__main__':
    unittest.main()
