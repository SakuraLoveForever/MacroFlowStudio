"""Weekly panel wiring through plain objects, without constructing Qt widgets."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from PySide6.QtCore import Qt
from macroflow.ui.qt.season_weekly_dialog import SeasonWeeklyWindow


class WeeklyPanelTests(unittest.TestCase):
    def fields(self):
        return SimpleNamespace(rows={
            3: (0, SimpleNamespace(checkState=lambda: Qt.Checked), SimpleNamespace(value=lambda: 2)),
            6: (1, SimpleNamespace(checkState=lambda: Qt.Unchecked), SimpleNamespace(value=lambda: 3)),
            19: (2, SimpleNamespace(checkState=lambda: Qt.Checked), SimpleNamespace(value=lambda: 3))},
            source=SimpleNamespace(currentData=lambda: False))

    def test_only_checked_modes_supply_their_requested_count(self):
        self.assertEqual(SeasonWeeklyWindow.options(self.fields()), ({3: 2, 19: 3}, False))

    def test_running_selection_change_applies_without_reopening_or_stopping(self):
        fields = self.fields()
        fields.options = SeasonWeeklyWindow.options.__get__(fields)
        fields.context = SimpleNamespace(settings={}, save_settings=Mock())
        fields.service = SimpleNamespace(snapshot=lambda: {'running': True})
        fields.start, fields.refresh = Mock(), Mock()
        SeasonWeeklyWindow.selection_changed(fields)
        self.assertEqual(fields.context.settings['season_weekly'],
                         {'counts': {'3': 2, '19': 3}, 'auto_read': False})
        fields.start.assert_called_once()
        fields.refresh.assert_not_called()


if __name__ == '__main__':
    unittest.main()
