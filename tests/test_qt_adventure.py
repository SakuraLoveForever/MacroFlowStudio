"""Pure-logic tests for the Qt adventure room entry (no Qt widgets are created)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.adventure_plugin import AdventureRoomPlugin
from macroflow.services.private_desktop import PrivateDesktop
from macroflow.ui.qt.adventure_dialog import AdventureRoomWindow, known_chapter_ids
from macroflow.ui.qt.context import (
    AppContext,
    GAME_DESKTOP_CONSUME, GAME_DESKTOP_FALLTHROUGH, GAME_DESKTOP_TOGGLE,
    game_desktop_key_action,
)


def _plugin():
    return SimpleNamespace(display_desktop=object(), toggle_game_desktop=Mock(return_value="已显示战斗端"))


def _context(standalone, workflow=None):
    return SimpleNamespace(
        adventure_plugin=standalone, playback=SimpleNamespace(_adventure_plugin=workflow),
        _game_desktop_toggle_at=0.0, gameDesktopToggleRequested=Mock(), _append_log=Mock(),
    )


class GameDesktopKeyTests(unittest.TestCase):
    def test_falls_through_without_a_display_desktop(self) -> None:
        self.assertEqual(game_desktop_key_action(None, 0.0, 100.0), GAME_DESKTOP_FALLTHROUGH)

    def test_toggle_once_then_swallow_auto_repeat(self) -> None:
        desktop = object()
        self.assertEqual(game_desktop_key_action(desktop, 0.0, 10.0), GAME_DESKTOP_TOGGLE)
        self.assertEqual(game_desktop_key_action(desktop, 10.0, 10.3), GAME_DESKTOP_CONSUME)
        self.assertEqual(game_desktop_key_action(desktop, 10.0, 10.7), GAME_DESKTOP_TOGGLE)

    def test_f11_queues_the_workflow_or_standalone_owned_battle_desktop(self) -> None:
        for workflow in (False, True):
            with self.subTest(workflow=workflow):
                standalone = _plugin()
                active = _plugin() if workflow else standalone
                context = _context(standalone, active if workflow else None)
                desktop = active.display_desktop
                with patch("macroflow.ui.qt.context.time.monotonic", side_effect=[10.0, 10.3]):
                    self.assertTrue(AppContext.request_game_desktop_toggle(context))
                    self.assertTrue(AppContext.request_game_desktop_toggle(context))
                context.gameDesktopToggleRequested.emit.assert_called_once_with(active, desktop, True)
                AppContext._perform_game_desktop_toggle(context, active, desktop, True)
                active.toggle_game_desktop.assert_called_once_with(expected_desktop=desktop, target_visible=True)
                if workflow:
                    standalone.toggle_game_desktop.assert_not_called()

    def test_settings_and_plugin_button_control_the_same_workflow_or_standalone_desktop(self):
        for workflow in (False, True):
            with self.subTest(workflow=workflow):
                plugin = AdventureRoomPlugin(SimpleNamespace())
                plugin.private_desktop = True
                plugin._private_battle = Mock()
                plugin._private_battle_display_ready = True
                game = plugin._private_battle_desktop = Mock(visible=False)
                game.show.side_effect = lambda: setattr(game, 'visible', True)
                game.hide.side_effect = lambda: setattr(game, 'visible', False)
                context = _context(_plugin() if workflow else plugin, plugin if workflow else None)
                settings = PrivateDesktop(lambda: AppContext.game_desktop_target(context))
                dialog = SimpleNamespace(plugin=plugin, context=context)

                self.assertTrue(settings.toggle())
                game.show.assert_called_once_with()
                self.assertFalse(settings.toggle())
                game.hide.assert_called_once_with()
                AdventureRoomWindow._toggle_display_worker(dialog, plugin, game)
                self.assertTrue(settings.visible)
                self.assertEqual(game.show.call_count, 2)

    def test_f11_falls_through_when_battle_is_unavailable_even_with_a_lobby_desktop(self) -> None:
        plugin = _plugin()
        plugin.display_desktop = None
        plugin.recovery = SimpleNamespace(desktop=object())
        context = _context(_plugin(), plugin)
        with patch("macroflow.ui.qt.context.time.monotonic", return_value=10.0):
            self.assertFalse(AppContext.request_game_desktop_toggle(context))
        context.gameDesktopToggleRequested.emit.assert_not_called()

    def test_queued_f11_cannot_toggle_a_replacement_owner_or_desktop(self) -> None:
        active = _plugin()
        desktop = active.display_desktop
        replacement = _plugin()
        context = _context(_plugin(), active)
        context.playback._adventure_plugin = replacement
        AppContext._perform_game_desktop_toggle(context, active, desktop, True)
        context.playback._adventure_plugin = active
        active.display_desktop = object()
        AppContext._perform_game_desktop_toggle(context, active, desktop, True)
        active.toggle_game_desktop.assert_not_called()
        replacement.toggle_game_desktop.assert_not_called()

    def test_queued_f11_keeps_its_target_when_the_button_shows_the_same_desktop_first(self) -> None:
        plugin = AdventureRoomPlugin(SimpleNamespace())
        plugin.private_desktop = True
        plugin._private_battle = Mock()
        plugin._private_battle_display_ready = True
        desktop = plugin._private_battle_desktop = Mock(visible=False)
        desktop.show.side_effect = lambda: setattr(desktop, 'visible', True)
        desktop.hide.side_effect = lambda: setattr(desktop, 'visible', False)
        context = _context(plugin)
        dialog = SimpleNamespace(plugin=plugin, context=context)

        with patch('macroflow.ui.qt.context.time.monotonic', side_effect=[10.0, 11.0]):
            self.assertTrue(AppContext.request_game_desktop_toggle(context))
            AdventureRoomWindow._toggle_display_worker(dialog, plugin, desktop)
            AppContext._perform_game_desktop_toggle(
                context, *context.gameDesktopToggleRequested.emit.call_args.args)
            self.assertTrue(desktop.visible)
            desktop.show.assert_called_once()
            desktop.hide.assert_not_called()

            self.assertTrue(AppContext.request_game_desktop_toggle(context))
            AppContext._perform_game_desktop_toggle(
                context, *context.gameDesktopToggleRequested.emit.call_args.args)
            self.assertFalse(desktop.visible)
            desktop.hide.assert_called_once()


class ChapterCatalogTests(unittest.TestCase):
    def test_known_chapters_are_unique_positive_ids(self) -> None:
        keys = known_chapter_ids()
        self.assertEqual(keys, list(dict.fromkeys(keys)))
        self.assertTrue(all(isinstance(key, int) and key > 0 for key in keys))


class AdventureStatusTests(unittest.TestCase):
    def test_desktop_button_is_enabled_when_the_hidden_desktop_is_ready(self):
        dialog = Mock()
        for state, enabled in (({}, False), ({'game_desktop': True}, True),
                               ({'game_desktop': True, 'game_visible': True}, False)):
            with self.subTest(state=state):
                dialog.plugin.snapshot.return_value = state
                AdventureRoomWindow.refresh(dialog)
                dialog.display_button.setEnabled.assert_called_with(enabled)

    def test_desktop_button_queues_the_display_it_was_pressed_for(self):
        plugin = _plugin()
        dialog = Mock(plugin=plugin)
        with patch('macroflow.ui.qt.adventure_dialog.threading.Thread') as thread:
            AdventureRoomWindow.toggle_display(dialog)
        self.assertEqual(thread.call_args.kwargs['args'], (plugin, plugin.display_desktop))
        thread.return_value.start.assert_called_once()

    def test_desktop_button_only_shows_the_current_plugins_desktop(self):
        active = _plugin()
        current = _plugin()
        dialog = Mock(plugin=current)
        AdventureRoomWindow._toggle_display_worker(dialog, active, active.display_desktop)
        active.toggle_game_desktop.assert_not_called()
        AdventureRoomWindow._toggle_display_worker(dialog, current, current.display_desktop)
        current.toggle_game_desktop.assert_called_once_with(expected_desktop=current.display_desktop, target_visible=True)

    def test_wave_progress_uses_existing_plugin_status_text(self):
        dialog = Mock()
        state = {'status': '等待本局自然结算', 'wave_progress': '冒险波次 2/5'}
        AdventureRoomWindow._refresh_status(dialog, state, True)
        dialog.status.setText.assert_called_once_with('等待本局自然结算 · 冒险波次 2/5')


if __name__ == "__main__":
    unittest.main()
