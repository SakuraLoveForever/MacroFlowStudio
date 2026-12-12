"""Shell and entry-point contracts without constructing Qt widgets."""
import ast
import re
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.ui.qt.app import MainWindow
from macroflow.ui.qt.theme import PALETTE, STYLESHEET, asset_path


class CompactShellTests(unittest.TestCase):
    def test_checked_box_uses_accent_with_a_white_check(self):
        rule = re.search(r'QCheckBox::indicator:checked\s*\{([^}]+)\}', STYLESHEET).group(1)
        self.assertIn('background: ' + PALETTE.accent_button, rule)
        self.assertIn('stroke="#fff"', asset_path('check.svg').read_text(encoding='utf-8'))

    def test_resolution_details_are_only_in_the_configuration_dialog(self):
        path = Path(__file__).parents[1] / 'src/macroflow/ui/qt/pages/settings.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        page = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == 'SettingsPage')
        self.assertFalse(any(isinstance(node, ast.Attribute) and node.attr == 'resolution_summary'
                             for node in ast.walk(page)))

    def test_shell_has_no_footer_or_periodic_cursor_reader(self):
        path = Path(__file__).parents[1] / 'src/macroflow/ui/qt/app.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        shell = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == 'MainWindow')
        self.assertNotIn('_tick_cursor', {item.name for item in shell.body if isinstance(item, ast.FunctionDef)})
        self.assertFalse(any(isinstance(node, ast.Attribute) and node.attr in
                             {'_cursor_timer', 'setStatusBar'} for node in ast.walk(shell)))

    def test_control_refresh_needs_no_global_recording_buttons(self):
        actions = {'暂停 / 继续': Mock(), '停止执行': Mock()}
        window = SimpleNamespace(context=SimpleNamespace(
            playback=SimpleNamespace(running=True), recording=SimpleNamespace(running=False)),
            _tray_actions=actions)
        MainWindow._update_controls(window)
        actions['停止执行'].setEnabled.assert_called_once_with(True)


class PluginStatusDoubleClickTests(unittest.TestCase):
    def test_timed_plugin_management_is_removed_from_the_plugin_page(self):
        path = Path(__file__).parents[1] / 'src/macroflow/ui/qt/pages/plugins.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        page = next(item for item in tree.body if isinstance(item, ast.ClassDef)
                    and item.name == 'PluginsPage')
        members = {node.name for node in page.body if isinstance(node, ast.FunctionDef)}
        self.assertFalse({'_build_interval_card', '_create_interval', '_edit_interval',
                          '_toggle_interval', '_delete_interval'} & members)
        self.assertNotIn('IntervalPluginTableModel', path.read_text(encoding='utf-8'))
