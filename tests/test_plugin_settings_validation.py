"""Reject damaged persisted plugin values before normalization or registration."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core.workflow_plugins import plugin_wait_options, process_absence_config
from macroflow.services import plugin_settings


class PluginSettingsValidationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'plugins.json'
        replacement = patch.object(plugin_settings, 'PLUGIN_SETTINGS_PATH', self.path)
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_invalid_absence_values_are_rejected_before_rounding_and_preserve_file(self):
        plugin = 'process_absence_restart'
        valid = {'process_name': 'Game.exe', 'duration_ms': 90000}
        plugin_settings.save_plugin_settings(plugin, valid)
        previous = self.path.read_bytes()
        invalid = (True, False, 60000.9, 60000.0, '60000', None,
                   float('nan'), float('inf'), -1, 0, 86400001)
        for duration in invalid:
            with self.subTest(duration=duration):
                with self.assertRaises(ValueError):
                    plugin_settings.save_plugin_settings(plugin, {**valid, 'duration_ms': duration})
                self.assertEqual(self.path.read_bytes(), previous)
                self.path.write_text(json.dumps({plugin: {**valid, 'duration_ms': duration}}))
                with self.assertRaises(ValueError):
                    plugin_settings.get_plugin_settings(plugin)
                self.path.write_bytes(previous)

    def test_process_names_must_be_strings(self):
        for name in (123, True, None, [], {}):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    process_absence_config(name)
                with self.assertRaises(ValueError):
                    plugin_settings.save_plugin_settings('process_absence_restart', {'process_name': name})
                self.path.write_text(json.dumps({'process_absence_restart': {'process_name': name}}))
                with self.assertRaises(ValueError):
                    plugin_settings.get_plugin_settings('process_absence_restart')

    def test_raw_core_duration_is_an_integer(self):
        for duration in (True, 1.5, 60000.0, '60000', float('nan'), float('inf'), None):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                process_absence_config('Game.exe', duration)

    def test_wait_seconds_are_integers_without_truncation(self):
        plugin = 'lobby_popup_cleanup'
        plugin_settings.save_plugin_settings(plugin, {'wait_timeout_seconds': 20})
        previous = self.path.read_bytes()
        for value in (True, False, 1.9, 20.0, '20', None, float('nan'), float('inf')):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    plugin_wait_options({'wait_timeout_seconds': value})
                with self.assertRaises(ValueError):
                    plugin_settings.save_plugin_settings(plugin, {'wait_timeout_seconds': value})
                self.assertEqual(self.path.read_bytes(), previous)
                self.path.write_text(json.dumps({plugin: {'wait_timeout_seconds': value}}))
                with self.assertRaises(ValueError):
                    plugin_settings.get_plugin_settings(plugin)
                self.path.write_bytes(previous)

    def test_missing_process_name_can_be_displayed_but_cannot_be_registered(self):
        self.assertEqual(plugin_settings.get_plugin_settings('process_absence_restart'),
                         {'process_name': '', 'duration_ms': 60000})
        with self.assertRaises(ValueError):
            plugin_settings.save_plugin_settings('process_absence_restart', {})
        with self.assertRaises(ValueError):
            process_absence_config('')
        self.assertFalse(self.path.exists())

    def test_valid_integer_duration_is_rounded_up_and_trimmed(self):
        saved = plugin_settings.save_plugin_settings('process_absence_restart', {
            'process_name': ' Game.exe ', 'duration_ms': 90000})
        self.assertEqual(saved, {'process_name': 'Game.exe', 'duration_ms': 120000})
        for duration in (1, 60000, 86400000):
            self.assertEqual(process_absence_config('Game.exe', duration)['duration_ms'], duration)

    def test_legacy_dialog_converts_duration_variable_string_at_input_boundary(self):
        from macroflow.ui.dialogs.workflow_plugins import ProcessAbsencePluginDialog
        dialog = SimpleNamespace(process_name=Mock(), duration=Mock(), destroy=Mock())
        dialog.process_name.get.return_value = 'Game.exe'
        dialog.duration.get.return_value = '90000'
        ProcessAbsencePluginDialog._save(dialog)
        self.assertEqual(dialog.result['duration_ms'], 90000)
        dialog.destroy.assert_called_once_with()
