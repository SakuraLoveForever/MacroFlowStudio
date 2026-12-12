"""Exercise mini-window policy with fake controls, without constructing Qt windows."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macroflow.ui.qt.execution_mini import ExecutionMiniWindow


class ExecutionMiniVisibilityTests(unittest.TestCase):
    def window(self, recording=False):
        return SimpleNamespace(
            context=SimpleNamespace(settings={'execution_mini_enabled': False, 'mini_window_enabled': False}),
            _recording=recording, hide=Mock(), isVisible=lambda: True,
            title_label=Mock(), _clock_timer=Mock(), _collapse_timer=Mock(),
            _collapsed=False, _clock=Mock(**{'isValid.return_value': False}), clock_label=Mock(),
            _check_display_geometry=Mock(), _refresh_minimap=Mock(),
        )

    def test_queued_show_cannot_display_a_disabled_window(self):
        for recording in (False, True):
            with self.subTest(recording=recording):
                window = self.window(recording)
                window.title_label.setText.side_effect = AssertionError('disabled window entered display path')
                ExecutionMiniWindow.show_for(window, 'queued start')
                window.hide.assert_called_once()
                window.title_label.setText.assert_not_called()

    def test_setting_change_hides_an_existing_window_on_next_clock_tick(self):
        for recording in (False, True):
            with self.subTest(recording=recording):
                window = self.window(recording)
                ExecutionMiniWindow._tick_clock(window)
                window.hide.assert_called_once()
                window.clock_label.setText.assert_not_called()

    def test_recording_and_execution_switches_remain_independent(self):
        for recording, key in ((False, 'execution_mini_enabled'), (True, 'mini_window_enabled')):
            with self.subTest(recording=recording):
                window = self.window(recording)
                window.context.settings[key] = True
                ExecutionMiniWindow._tick_clock(window)
                window.hide.assert_not_called()
                window.clock_label.setText.assert_called_once_with('00:00')

    def test_recording_start_hides_shared_window_when_recording_display_is_disabled(self):
        from macroflow.ui.qt.app import MainWindow
        window = SimpleNamespace(
            context=SimpleNamespace(settings={'mini_window_enabled': False}), mini=Mock(),
            _move_away_for_task=Mock(), _ensure_mini=Mock(), _update_controls=Mock(),
        )
        MainWindow._on_recording_event(window, {'kind': 'recording_started'})
        window.mini.hide.assert_called_once()
        window._ensure_mini.assert_not_called()

    def test_runner_start_hides_existing_window_when_execution_display_is_disabled(self):
        from macroflow.ui.qt.runner import RunnerWindow
        window = SimpleNamespace(
            context=SimpleNamespace(settings={'execution_mini_enabled': False}), mini=Mock(),
            _execution_window=Mock(), navigation_minimap=Mock(),
            _auto_minimized=True, _update_controls=Mock(), _sync_activation_row=Mock(),
        )
        RunnerWindow._on_playback(window, {'kind': 'started'})
        window.mini.hide.assert_called_once()
        window.mini.show_for.assert_not_called()
