"""F8 pauses all running services and the standalone adventure task."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from macroflow.ui.qt.context import AppContext, VK_F8


class GlobalPauseTests(unittest.TestCase):
    def context(self, running=True):
        plugin = SimpleNamespace(running=True, paused=False)
        plugin.set_paused = lambda value: setattr(plugin, 'paused', value)
        ctx = SimpleNamespace(adventure_plugin=plugin, interval_plugins=Mock(),
                              _hotkey_pressed=set(), toggle_recording=Mock())
        services = []
        for _ in range(2):
            service = SimpleNamespace(running=running, paused=False)
            service.pause = lambda service=service: (setattr(service, 'paused', True), ctx._sync_plugin_pause())
            service.resume = lambda service=service: (setattr(service, 'paused', False), ctx._sync_plugin_pause())
            services.append(service)
        ctx.playback, ctx.hotkey_playback = services
        ctx._sync_plugin_pause = lambda: AppContext._sync_plugin_pause(ctx)
        ctx.toggle_pause = lambda: AppContext.toggle_pause(ctx)
        return ctx

    def test_all_running_players_and_adventure_pause_and_resume_together(self):
        ctx = self.context()
        ctx.toggle_pause()
        self.assertTrue(ctx.playback.paused and ctx.hotkey_playback.paused and ctx.adventure_plugin.paused)
        ctx.interval_plugins.pause.assert_called()
        ctx.toggle_pause()
        self.assertFalse(ctx.playback.paused or ctx.hotkey_playback.paused or ctx.adventure_plugin.paused)
        ctx.interval_plugins.resume.assert_called()

    def test_f8_pauses_standalone_plugin_instead_of_starting_recording(self):
        ctx = self.context(running=False)
        AppContext._on_hotkey_pressed(ctx, VK_F8)
        self.assertTrue(ctx.adventure_plugin.paused)
        ctx.toggle_recording.assert_not_called()
        ctx._hotkey_pressed.clear()
        AppContext._on_hotkey_pressed(ctx, VK_F8)
        self.assertFalse(ctx.adventure_plugin.paused)

    def test_one_player_resuming_cannot_resume_plugins_while_other_is_paused(self):
        ctx = self.context()
        ctx.playback.paused = True
        ctx._sync_plugin_pause()
        self.assertTrue(ctx.adventure_plugin.paused)
