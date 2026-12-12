"""Plugin entry waits use fake time and never start a visible application."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS, plugin_wait_options
from macroflow.execution import background_game_actions as actions
from macroflow.services import plugin_settings
from macroflow.services.playback import PlaybackService
from macroflow.services.workflow import _run_plugin_step
from macroflow.ui.qt.pages import plugins
from macroflow.ui.qt.workflow_editor import WorkflowStepDialog
from tests.test_qt_background_start import make_page


class PluginEntryWaitTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'))
        self.clock = 0.0
        self.cancelled = False
        self.messages = []
        self.lookups = []
        self.enterContext(patch.object(actions.time, 'monotonic', side_effect=lambda: self.clock))
        self.processes = self.enterContext(patch('psutil.process_iter', side_effect=self.discover))
        self.recovery = self.enterContext(patch.object(actions, 'AdventureRecovery'))

    def discover(self, *_):
        self.lookups.append(self.clock)
        return []

    def wait(self, seconds):
        self.clock += seconds
        return not self.cancelled

    def execute(self, kind='lobby_adventure_open', **settings):
        return actions.run_background_game_action(
            kind, stopped=lambda: self.cancelled, wait=self.wait, progress=self.messages.append,
            **plugin_wait_options({'wait_timeout_seconds': 1, **settings}))

    def test_disabled_entry_wait_starts_detection_immediately(self):
        self.assertIs(self.execute(), False)
        self.assertEqual(self.lookups[0], 0)
        self.assertEqual(self.clock, 1)
        self.assertEqual(plugin_settings.get_plugin_settings('lobby_adventure_open')['entry_wait_seconds'], 3)

    def test_each_plugin_waits_before_discovery_without_spending_detection_budget(self):
        for kind in BACKGROUND_GAME_PLUGINS:
            with self.subTest(kind=kind):
                self.clock = 0
                self.lookups.clear()
                self.assertIs(self.execute(kind, entry_wait_enabled=True), False)
                self.assertEqual(self.lookups[0], 3)
                self.assertEqual(self.clock, 4)
        self.recovery.assert_not_called()

    def test_stop_during_entry_wait_prevents_discovery(self):
        def stop(seconds):
            if seconds:
                self.cancelled = True
            self.clock += seconds
            return not self.cancelled

        with patch.object(self, 'wait', side_effect=stop):
            self.assertIsNone(self.execute(entry_wait_enabled=True))
        self.processes.assert_not_called()
        self.recovery.assert_not_called()

    def test_blocking_mode_still_waits_on_entry_before_completing(self):
        self.processes.side_effect = lambda *_: self.lookups.append(self.clock) or [
            SimpleNamespace(pid=7, name=lambda: 'AirLobbyPreloader.exe', is_running=lambda: True)]
        controller = Mock()
        controller.find_surface.return_value = SimpleNamespace(hwnd=5, client_size=(1024, 650))
        controller.click_surface.return_value = True
        with patch.object(actions, 'AdventureEntry', return_value=controller):
            self.assertIs(self.execute(entry_wait_enabled=True, block_until_success=True), True)
        self.assertEqual(self.lookups, [3])
        self.assertEqual(self.clock, 3)
        controller.click_surface.assert_called_once()
        controller._capture.assert_not_called()

    def test_wait_is_reapplied_on_each_entry(self):
        for _ in range(2):
            self.assertIs(self.execute(entry_wait_enabled=True, entry_wait_seconds=5), False)
        self.assertEqual(self.lookups[0], 5)
        self.assertEqual(self.lookups[4], 11)
        self.assertEqual(self.clock, 12)

    def test_settings_are_independent_and_reject_invalid_entry_waits(self):
        plugin_settings.save_plugin_settings('lobby_adventure_open', {
            'entry_wait_enabled': True, 'entry_wait_seconds': 7})
        plugin_settings.save_plugin_settings('lobby_popup_cleanup', {})
        saved = plugin_settings.get_plugin_settings('lobby_adventure_open')
        self.assertTrue(saved['entry_wait_enabled'])
        self.assertEqual(saved['entry_wait_seconds'], 7)
        self.assertFalse(plugin_settings.get_plugin_settings('lobby_popup_cleanup')['entry_wait_enabled'])
        for field, invalid in (('entry_wait_enabled', ('false', 0, None)),
                               ('entry_wait_seconds', (0, 3601, True, 1.5, 'bad'))):
            for value in invalid:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    plugin_settings.save_plugin_settings('lobby_adventure_open', {field: value})
        self.assertEqual(plugin_settings.get_plugin_settings('lobby_adventure_open'), saved)
        payload = json.loads(plugin_settings.PLUGIN_SETTINGS_PATH.read_text(encoding='utf-8'))
        self.assertEqual(payload['lobby_adventure_open']['entry_wait_seconds'], 7)

    def test_workflow_summary_describes_enabled_entry_wait(self):
        plugin_settings.save_plugin_settings('lobby_adventure_open', {
            'entry_wait_enabled': True, 'entry_wait_seconds': 7})
        dialog = SimpleNamespace(plugin_combo=Mock(), plugin_hint=Mock())
        dialog.plugin_combo.currentData.return_value = 'lobby_adventure_open'
        WorkflowStepDialog._plugin_changed(dialog)
        self.assertIn('进入插件时等待：7 秒', dialog.plugin_hint.setText.call_args.args[0])

    def test_workflow_pause_does_not_shorten_entry_wait(self):
        plugin_settings.save_plugin_settings('lobby_adventure_open', {
            'entry_wait_enabled': True, 'entry_wait_seconds': 3, 'wait_timeout_seconds': 1})
        playback = PlaybackService()
        paused = False

        def pause_once():
            nonlocal paused
            if self.clock >= .5 and not paused:
                self.clock += 100
                playback.player._total_pause_seconds += 100
                paused = True

        playback.player.wait_while_paused = pause_once
        with patch.object(playback.player.stop_event, 'wait', side_effect=lambda seconds: self.wait(seconds) and False):
            _run_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, None, 0)
        self.assertAlmostEqual(self.lookups[0], 103)
        self.assertAlmostEqual(self.clock, 104)

    def test_global_restart_during_entry_wait_prevents_discovery(self):
        plugin_settings.save_plugin_settings('lobby_adventure_open', {
            'entry_wait_enabled': True, 'entry_wait_seconds': 3})
        playback = PlaybackService()
        playback.player.guard_settle_ms = 0
        playback._restart_impl = Mock(return_value=True)
        guards = Mock()
        playback.set_guard_poll(guards.poll)
        guards.poll.side_effect = lambda **kwargs: (
            {'actions': [{'type': 'restart_workflow', 'restart_workflow_target_row': 1}]}
            if self.clock >= 1 else None)
        with patch.object(playback.player.stop_event, 'wait', side_effect=lambda seconds: self.wait(seconds) and False):
            _run_plugin_step(playback, {'plugin': 'lobby_adventure_open'}, guards, 0)
        self.processes.assert_not_called()
        playback._restart_impl.assert_called_once()
        self.assertTrue(all(not call.kwargs for call in guards.poll.call_args_list))

    def test_immediate_execution_uses_saved_entry_wait_and_excludes_pause(self):
        plugin_settings.save_plugin_settings('lobby_adventure_open', {
            'entry_wait_enabled': True, 'entry_wait_seconds': 3, 'wait_timeout_seconds': 1})
        playback = PlaybackService()
        paused = False

        def pause_once():
            nonlocal paused
            if self.clock >= .5 and not paused:
                self.clock += 100
                playback.player._total_pause_seconds += 100
                paused = True

        playback.player.wait_while_paused = pause_once
        page = make_page(playback)
        with patch.object(playback, 'start_background_job', return_value=True) as start, \
                patch.object(plugins.time, 'sleep', side_effect=lambda seconds: self.wait(seconds)):
            plugins.PluginsPage.run_background_game(page, 'lobby_adventure_open')
            start.call_args.args[0]()
        self.assertAlmostEqual(self.lookups[0], 103)
        self.assertAlmostEqual(self.clock, 104)
        self.assertEqual(page._background_status['lobby_adventure_open'], '未检测到，已跳过')


class PluginEntryWaitEditorTests(unittest.TestCase):
    def test_entry_wait_controls_default_toggle_and_roundtrip_without_visible_window(self):
        program = textwrap.dedent('''
            import tempfile
            from pathlib import Path
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QWidget
            from macroflow.core.workflow_plugins import BACKGROUND_GAME_PLUGINS
            from macroflow.services import plugin_settings
            from macroflow.ui.qt.pages.plugins import PluginSettingsPanel
            from macroflow.ui.qt.widgets.numeric import CompactNumberField
            app = QApplication([])
            page = QWidget()
            page.background_status = lambda kind: '就绪'
            with tempfile.TemporaryDirectory() as folder, patch.object(
                    plugin_settings, 'PLUGIN_SETTINGS_PATH', Path(folder) / 'plugins.json'):
                for kind in BACKGROUND_GAME_PLUGINS:
                    dialog = PluginSettingsPanel(page, kind)
                    field = next(field for field in dialog.findChildren(CompactNumberField)
                                 if field.spin is dialog.entry_wait_spin)
                    assert not dialog.entry_wait_check.isChecked()
                    assert dialog.entry_wait_spin.value() == 3
                    assert not field.editor.isEnabled() and not dialog.entry_wait_spin.isEnabled()
                    dialog.entry_wait_check.setChecked(True)
                    assert field.editor.isEnabled() and dialog.entry_wait_spin.isEnabled()
                    assert dialog.config()['entry_wait_seconds'] == 3
                    field.editor.setText('7')
                    assert dialog._save()
                    restored = PluginSettingsPanel(page, kind)
                    assert restored.entry_wait_check.isChecked()
                    assert restored.entry_wait_spin.value() == 7
                    restored.entry_wait_check.setChecked(False)
                    assert restored._save()
                    reopened = PluginSettingsPanel(page, kind)
                    assert not reopened.entry_wait_check.isChecked()
                    assert reopened.entry_wait_spin.value() == 7
                    assert not reopened.entry_wait_spin.isEnabled()
                    assert reopened.parentWidget() is page and not reopened.isWindow()
                    assert not reopened.isVisible()
        ''')
        result = subprocess.run([sys.executable, '-c', program], capture_output=True, text=True,
                                timeout=30, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen',
                                                'PYTHONPATH': os.pathsep.join(sys.path),
                                                'PYTHONIOENCODING': 'utf-8'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
