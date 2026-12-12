import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import Qt

from macroflow.core import storage
from macroflow.services import app_preferences


KEY = 'execution_main_window_topmost'
ALWAYS_KEY = 'main_window_always_on_top'


class FakeWindow:
    def __init__(self, *, visible=True, minimized=False, enabled=True):
        self.context = SimpleNamespace(
            settings={KEY: enabled, 'execution_mini_enabled': False, 'mini_window_enabled': False},
            playback=SimpleNamespace(running=False), recording=SimpleNamespace(running=False),
            _pending_workflow_restart=0, recovery=SimpleNamespace(phase='idle'), log=Mock(),
        )
        self.state = Qt.WindowMinimized if minimized else Qt.WindowNoState
        self.visible = visible
        self.attributes = set()
        self.calls = []
        self.mini = None
        self.banner = Mock()
        self._update_controls = Mock()
        self._sync_activation_row = Mock()
        self._auto_minimized = False

    def windowState(self):
        return self.state

    def isVisible(self):
        return self.visible

    def isMinimized(self):
        return bool(self.state & Qt.WindowMinimized)

    def winId(self):
        return 123

    def testAttribute(self, attribute):
        return attribute in self.attributes

    def setAttribute(self, attribute, enabled=True):
        (self.attributes.add if enabled else self.attributes.discard)(attribute)

    def setWindowState(self, state):
        self.calls.append(('state', state))
        self.state = state

    def show(self):
        assert Qt.WA_ShowWithoutActivating in self.attributes
        self.calls.append('show_without_activating')
        self.visible = True

    def hide(self):
        self.calls.append('hide')
        self.visible = False

    def showMinimized(self):
        self.calls.append('minimize')
        self.state |= Qt.WindowMinimized


class ExecutionMainWindowTests(unittest.TestCase):
    def policy(self, window, topmost=False, *, persistent=False):
        from macroflow.ui.qt import execution_window
        self.enterContext(patch.object(execution_window, 'QTimer', return_value=Mock()))
        self.enterContext(patch.object(execution_window, 'is_window_topmost', return_value=topmost))
        window.topmost = self.enterContext(patch.object(execution_window, 'set_window_topmost', return_value=True))
        policy = execution_window.ExecutionWindowPolicy(window, window.context, persistent=persistent)
        window._execution_window = policy
        return policy

    def test_always_on_top_defaults_off_and_persists_across_settings_reload(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, 'SETTINGS_PATH', Path(directory) / 'settings.json'):
            self.assertIs(storage.load_app_settings().get(ALWAYS_KEY), False)
            self.assertIs(app_preferences.set_preference(ALWAYS_KEY, True), True)
            self.assertIs(storage.load_app_settings()[ALWAYS_KEY], True)
            self.assertIs(app_preferences.get_preference(ALWAYS_KEY), True)

    def test_idle_pin_toggles_without_changing_visibility_or_window_state(self):
        for visible, minimized in ((True, False), (True, True), (False, False)):
            with self.subTest(visible=visible, minimized=minimized):
                window = FakeWindow(visible=visible, minimized=minimized)
                policy = self.policy(window, persistent=True)
                for enabled in (True, False):
                    window.context.settings[ALWAYS_KEY] = enabled
                    policy.refresh_topmost()
                    window.topmost.assert_called_with(123, enabled)
                    self.assertEqual(window.calls, [])

    def test_pinned_execution_and_recording_preserve_manual_minimize_and_tray(self):
        from macroflow.ui.qt.app import MainWindow
        for visible, minimized in ((True, False), (True, True), (False, False)):
            with self.subTest(visible=visible, minimized=minimized):
                window = FakeWindow(visible=visible, minimized=minimized, enabled=False)
                window.context.settings[ALWAYS_KEY] = True
                policy = self.policy(window, topmost=True, persistent=True)
                policy.handle({'kind': 'started'})
                window._move_away_for_task = lambda: MainWindow._move_away_for_task(window)
                MainWindow._on_recording_event(window, {'kind': 'recording_started'})
                policy.handle({'kind': 'stopped'})
                self.assertEqual(window.calls, [])
                self.assertEqual(window.visible, visible)
                self.assertEqual(window.isMinimized(), minimized)
                window.topmost.assert_called_with(123, True)

    def test_toggling_pin_during_execution_uses_latest_preference_on_stop(self):
        for execution_pin in (True, False):
            with self.subTest(execution_pin=execution_pin):
                window = FakeWindow(enabled=execution_pin)
                policy = self.policy(window, persistent=True)
                policy.handle({'kind': 'started'})
                window.context.settings[ALWAYS_KEY] = True
                policy.refresh_topmost()
                window.showMinimized()
                window.calls.clear()
                policy.handle({'kind': 'stopped'})
                self.assertEqual(window.calls, [])
                self.assertTrue(window.isMinimized())
                window.topmost.assert_called_with(123, True)

                policy.handle({'kind': 'started'})
                window.context.settings[ALWAYS_KEY] = False
                policy.refresh_topmost()
                window.topmost.assert_called_with(123, execution_pin)
                window.calls.clear()
                policy.handle({'kind': 'stopped'})
                self.assertEqual(window.calls, [])
                window.topmost.assert_called_with(123, False)

    def test_runner_ignores_the_studio_pin_preference(self):
        window = FakeWindow()
        window.context.settings[ALWAYS_KEY] = True
        policy = self.policy(window)
        policy.handle({'kind': 'started'})
        self.assertIn('show_without_activating', window.calls)
        policy.handle({'kind': 'stopped'})
        window.topmost.assert_called_with(123, False)

    def test_toggling_pin_during_recording_keeps_user_minimize_on_recording_finish(self):
        from macroflow.ui.qt.app import MainWindow
        window = FakeWindow()
        self.policy(window, persistent=True)
        MainWindow._move_away_for_task(window)
        self.assertTrue(window._auto_minimized)
        window.context.settings[ALWAYS_KEY] = True
        MainWindow._on_always_on_top_changed(window, True)
        window.context.settings[ALWAYS_KEY] = False
        MainWindow._on_always_on_top_changed(window, False)
        window.showNormal = Mock()
        window.setWindowTitle = Mock()
        window.current_key = lambda: 'scripts'
        window.calls.clear()
        MainWindow._restore_after_task(window)
        window.showNormal.assert_not_called()
        self.assertEqual(window.calls, [])
        self.assertFalse(window._auto_minimized)
        self.assertTrue(window.isMinimized())

    def test_default_is_enabled_and_false_roundtrips_through_preferences(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, 'SETTINGS_PATH', Path(directory) / 'settings.json'):
            self.assertIs(storage.load_app_settings().get(KEY), True)
            self.assertIs(app_preferences.get_preference(KEY), True)
            self.assertIs(app_preferences.set_preference(KEY, False), False)
            self.assertIs(storage.load_app_settings()[KEY], False)
            self.assertIs(app_preferences.get_preference(KEY), False)

    def test_studio_and_runner_use_the_same_nonactivating_policy(self):
        from macroflow.ui.qt import app, runner
        for entry in ('studio', 'runner'):
            with self.subTest(entry=entry):
                window = FakeWindow()
                window.navigation_minimap = Mock()
                policy = self.policy(window)
                module = app if entry == 'studio' else runner
                handle = app.MainWindow._on_playback_event if entry == 'studio' else runner.RunnerWindow._on_playback
                if entry == 'runner':
                    window.mini = Mock(**{'isVisible.return_value': False})
                with patch.object(module, 'QTimer', Mock(), create=True):
                    handle(window, {'kind': 'started', 'workflow_id': 17})
                    self.assertIn('show_without_activating', window.calls)
                    self.assertNotIn('minimize', window.calls)
                    window.topmost.assert_called_with(123, True)
                    window.topmost.reset_mock()
                    handle(window, {'kind': 'paused', 'paused': True})
                    window.topmost.assert_not_called()
                    window.context.playback.running = True
                    handle(window, {'kind': 'finished', 'workflow_id': 17, 'last_run': False})
                    policy._finish_when_idle()
                    window.topmost.assert_not_called()
                    handle(window, {'kind': 'finished', 'workflow_id': 17, 'last_run': True})
                    policy._finish_when_idle()
                    window.topmost.assert_not_called()
                    window.context.playback.running = False
                    policy._finish_when_idle()
                    window.topmost.assert_called_once_with(123, False)
                self.assertEqual([call.args[0] for call in window.navigation_minimap.handle_event.call_args_list], [
                    {'kind': 'started', 'workflow_id': 17},
                    {'kind': 'paused', 'paused': True},
                    {'kind': 'finished', 'workflow_id': 17, 'last_run': False},
                    {'kind': 'finished', 'workflow_id': 17, 'last_run': True},
                ])
                window.navigation_minimap.shutdown.assert_not_called()

    def test_stop_restores_hidden_minimized_and_original_topmost_states(self):
        for visible, state, topmost in ((True, Qt.WindowNoState, False), (False, Qt.WindowNoState, True),
                                       (True, Qt.WindowMinimized, False), (False, Qt.WindowMinimized, True),
                                       (True, Qt.WindowMaximized, False),
                                       (True, Qt.WindowMinimized | Qt.WindowMaximized, True)):
            with self.subTest(visible=visible, state=state, topmost=topmost):
                window = FakeWindow(visible=visible)
                window.state = state
                original_state = window.state
                policy = self.policy(window, topmost=topmost)
                policy.handle({'kind': 'started'})
                self.assertTrue(window.visible)
                self.assertFalse(window.isMinimized())
                self.assertFalse(window.testAttribute(Qt.WA_ShowWithoutActivating))
                window.context.playback.running = True
                policy.handle({'kind': 'stopped'})
                self.assertEqual(window.visible, visible)
                self.assertEqual(window.state, original_state)
                window.topmost.assert_called_with(123, topmost)

    def test_disabled_option_keeps_minimizing_and_recording_keeps_original_rule(self):
        from macroflow.ui.qt.app import MainWindow
        window = FakeWindow(enabled=False)
        policy = self.policy(window)
        policy.handle({'kind': 'started'})
        self.assertEqual(window.calls, ['minimize'])
        policy.handle({'kind': 'finished'})
        policy._finish_when_idle()
        self.assertFalse(window.isMinimized())
        window = FakeWindow(enabled=True)
        window._move_away_for_task = lambda: MainWindow._move_away_for_task(window)
        MainWindow._on_recording_event(window, {'kind': 'recording_started'})
        self.assertEqual(window.calls, ['minimize'])

    def test_intermediate_plugin_finish_and_workflow_restart_preserve_snapshot(self):
        window = FakeWindow()
        policy = self.policy(window)
        policy.handle({'kind': 'started'})
        window.topmost.reset_mock()
        window.context.playback.running = True
        policy.handle({'kind': 'finished', 'last_run': True})
        policy._finish_when_idle()
        window.context.playback.running = False
        window.context._pending_workflow_restart = 2
        policy._finish_when_idle()
        window.context._pending_workflow_restart = 0
        window.context.recovery.phase = 'recovering'
        policy._finish_when_idle()
        window.topmost.assert_not_called()
        policy.handle({'kind': 'started'})
        window.context.recovery.phase = 'idle'
        policy.handle({'kind': 'stopped'})
        window.topmost.assert_called_with(123, False)

    def test_real_segmented_playback_failure_restores_even_before_last_repeat(self):
        from macroflow.core.models import MacroScript
        from macroflow.services.playback import PlaybackService
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                window = FakeWindow(enabled=enabled)
                policy = self.policy(window)
                events = []
                def on_event(event):
                    events.append(dict(event))
                    policy.handle(event)
                service = PlaybackService(on_event=on_event)
                window.context.playback = service
                script = MacroScript(name='segmented failure', actions=[{'type': 'delay', 'ms': 1}])
                try:
                    with patch.object(service.player, 'play', side_effect=RuntimeError('simulated action failure')):
                        self.assertTrue(service.start_script(script, segment=(0, 0), segment_repeats=3,
                                                             activate_target=False))
                        self.assertTrue(service.wait(5))
                        service._thread.join(timeout=5)
                    self.assertFalse(service.running)
                    finished, = [event for event in events if event['kind'] == 'finished']
                    self.assertIs(finished['ok'], False)
                    self.assertIs(finished['last_run'], False)
                    self.assertFalse(any(event['kind'] == 'stopped' for event in events))
                    self.assertTrue(policy.timer.start.called)
                    policy._finish_when_idle()
                    self.assertIsNone(policy.original)
                    self.assertTrue(window.visible)
                    self.assertEqual(window.state, Qt.WindowNoState)
                    window.topmost.assert_called_with(123, False)
                finally:
                    service.shutdown()

    def test_native_topmost_changes_z_order_without_activating_or_changing_extended_style(self):
        from macroflow.input import wininput
        with (patch.object(wininput, 'is_window', return_value=True),
              patch.object(wininput.user32, 'GetAncestor', return_value=123),
              patch.object(wininput.user32, 'SetWindowPos', return_value=True) as position,
              patch.object(wininput.user32, 'SetWindowLongW') as style,
              patch.object(wininput.user32, 'GetWindowLongW', return_value=wininput.WS_EX_TOPMOST) as get_style,
              patch.object(wininput.user32, 'SetForegroundWindow') as foreground):
            self.assertTrue(wininput.is_window_topmost(123))
            get_style.return_value = 0
            self.assertFalse(wininput.is_window_topmost(123))
            for enabled, z_order in ((True, -1), (False, -2)):
                self.assertTrue(wininput.set_window_topmost(123, enabled))
                args = position.call_args.args
                self.assertEqual(args[1].value, z_order % (1 << 64))
                self.assertTrue(args[-1] & wininput.SWP_NOACTIVATE)
                self.assertFalse(args[-1] & wininput.SWP_NOZORDER)
            style.assert_not_called()
            foreground.assert_not_called()

    def test_setting_checkbox_defaults_checked_and_saves_immediately(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication, QCheckBox
            from macroflow.ui.qt.pages.settings import SettingsPage
            app = QApplication([])
            context = Mock(settings={}, library=[], bound_window=None, hotkey_bindings=[],
                           coordinate_recorder=Mock(active=False, path=None, last_position=None))
            page = SettingsPage(context)
            box, = [item for item in page.findChildren(QCheckBox)
                    if item.text() == '执行时保持主窗口显示并置顶']
            assert box.isChecked()
            box.setChecked(False)
            assert context.settings['execution_main_window_topmost'] is False
            context.save_settings.assert_called_once()
            assert not page.isVisible()
        ''')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code],
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                                capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
