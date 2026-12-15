"""Weekly plugin discovery and application cancellation without live game actions."""
import ast
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.ui.qt.context import AppContext


class WeeklyContextTests(unittest.TestCase):
    def context(self, active=False):
        return SimpleNamespace(
            weekly_session=Mock(running=active, busy=active),
            playback=SimpleNamespace(running=False, paused=False, _adventure_plugin=None),
            recording=SimpleNamespace(running=False), recovery=SimpleNamespace(phase='idle'),
            _pending_workflow_restart=0, _plugin_round=False, _hotkey_thread=None,
            adventure_plugin=None, statusChanged=Mock())

    def test_busy_provider_excludes_own_weekly_session_and_reads_owners(self):
        ctx = self.context(True)
        self.assertFalse(AppContext._weekly_other_busy(ctx))
        ctx.playback.running = True
        self.assertTrue(AppContext._weekly_other_busy(ctx))
        ctx.playback.running = False
        ctx.adventure_plugin = SimpleNamespace(running=False, owns_game_resources=True)
        self.assertTrue(AppContext._weekly_other_busy(ctx))
        ctx.adventure_plugin = None
        ctx.playback._adventure_plugin = SimpleNamespace(running=True, owns_game_resources=False)
        self.assertTrue(AppContext._weekly_other_busy(ctx))

    def test_private_rift_shutdown_owner_blocks_weekly_sync_until_released(self):
        ctx = self.context()
        owner = SimpleNamespace(running=False, navigation_active=False,
                                restore_pending=False, owns_game_resources=True)
        ctx._private_rift_quit_owners = (owner,)
        self.assertTrue(AppContext._rift_owns_input(ctx))
        self.assertTrue(AppContext._weekly_other_busy(ctx))
        owner.owns_game_resources = False
        self.assertFalse(AppContext._weekly_other_busy(ctx))
        owner.restore_pending = True
        self.assertTrue(AppContext._weekly_other_busy(ctx))
        owner.restore_pending = False
        owner.navigation_active = True
        self.assertTrue(AppContext._weekly_other_busy(ctx))
        ctx._private_rift_quit_owners = ()
        self.assertFalse(AppContext._weekly_other_busy(ctx))

    def test_weekly_cleanup_blocks_new_input_even_after_running_stops(self):
        ctx = self.context(False)
        ctx.weekly_session.busy = True
        self.assertTrue(AppContext._weekly_active(ctx))
        ctx.weekly_session.busy = False
        self.assertFalse(AppContext._weekly_active(ctx))

    def test_active_session_blocks_hotkey_without_starting_worker(self):
        ctx = self.context(True)
        AppContext._trigger_hotkey_script(ctx, {'enabled': True})
        ctx.statusChanged.emit.assert_called_once_with('请先停止周成就挂机。')
        self.assertFalse(hasattr(ctx, '_hotkey_lock'))

    def test_close_and_stop_route_to_weekly_lifecycle(self):
        ctx = self.context(True)
        AppContext.close_weekly_session(ctx)
        ctx.weekly_session.close.assert_called_once()
        # Keep the same execution harness as the existing stop-isolation tests.
        ctx = SimpleNamespace(
            recovery=Mock(), playback=Mock(), playbackEvent=Mock(),
            weekly_session=Mock(), interval_plugins=Mock(), _append_log=Mock())
        AppContext.stop(ctx)
        ctx.weekly_session.stop.assert_called_once()
        ctx.playback.stop.assert_called_once()

    def test_shutdown_has_explicit_weekly_cleanup_and_init_does_not_start(self):
        module = ast.parse(Path('src/macroflow/ui/qt/context.py').read_text('utf8'))
        cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == 'AppContext')
        init = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '__init__')
        calls = [n for n in ast.walk(init) if isinstance(n, ast.Call)]
        self.assertTrue(any(isinstance(n.func, ast.Name) and n.func.id == 'WeeklySession' for n in calls))
        self.assertFalse(any(isinstance(n.func, ast.Attribute) and n.func.attr in ('start', 'sync')
                             and isinstance(n.func.value, ast.Attribute)
                             and n.func.value.attr == 'weekly_session' for n in calls))
        shutdown = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'shutdown')
        self.assertIn('close_weekly_session', ast.unparse(shutdown))


class WeeklyEntryTests(unittest.TestCase):
    def test_offscreen_entry_opens_only_selected_plugin_and_is_searchable(self):
        code = """
from unittest.mock import Mock, patch
from PySide6.QtWidgets import QApplication
from macroflow.ui.qt.pages import plugins
app = QApplication([])
context = Mock(disconnect_enabled=False, settings={}, _resident_services_started=False)
with patch.object(plugins.PluginsPage, '_plugins', return_value=[]), patch.object(plugins.PluginsPage, '_refresh_status'), patch.object(plugins, 'open_participation_weekly_window') as opened:
    page = plugins.PluginsPage(context)
    opened.assert_not_called()
    context.weekly_session.start.assert_not_called()
    page.search_edit.setText('周成就')
    assert page.selected_plugin_key == 'participation_weekly'
    row = page._catalog_rows['participation_weekly']
    assert row.category == '后台入口'
    assert not row.item.isHidden()
    assert '默认' in row.detail.text()
    row.action_box.findChildren(plugins.QPushButton)[0].click()
    opened.assert_called_once_with(context, page)
    context.weekly_session.start.assert_not_called()
    assert not page.isVisible()
"""
        q = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                           encoding='utf8', timeout=60,
                           env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONUTF8='1'))
        self.assertEqual(q.returncode, 0, q.stdout + q.stderr)


if __name__ == '__main__':
    unittest.main()
