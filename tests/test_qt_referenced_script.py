"""Background tests for running referenced scripts and the shared play path."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec, patch

from macroflow.core.models import MacroScript
from macroflow.services.playback import PlaybackService
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.context import AppContext


class _Emitter:
    def __init__(self):
        self.messages = []

    def emit(self, *args):
        self.messages.append(args)


def _playback():
    calls = {}
    playback = create_autospec(PlaybackService, instance=True)
    playback.running = False
    playback.player = SimpleNamespace()
    playback.start_script.return_value = True
    return playback, calls


def _context(playback, calls, *, bound=1234):
    ctx = SimpleNamespace(
        settings={"activate_target_enabled": True, "focus_mode_enabled": False},
        playback=playback,
        recording=SimpleNamespace(running=False),
        recovery=SimpleNamespace(phase="idle"),
        guard_service=SimpleNamespace(register_actions=lambda *a, **k: None,
                                      clear_keys=lambda: None, poll=lambda: None),
        _sound=lambda *args, **kwargs: None,
        interval_plugins=SimpleNamespace(arm_all=lambda: calls.setdefault("armed", True)),
        statusChanged=_Emitter(),
        bound_hwnd=bound,
    )
    ctx._append_log = lambda message: calls.setdefault("logs", []).append(message)
    ctx._play_script = lambda *a, **k: AppContext._play_script(ctx, *a, **k)
    ctx._apply_background_policy = AppContext._apply_background_policy.__get__(ctx)
    ctx._apply_execution_resolution = AppContext._apply_execution_resolution.__get__(ctx)
    ctx._fit_windows_to_screen = Mock()
    return ctx


class PlayScriptTests(unittest.TestCase):
    def setUp(self):
        self.focus_protection = self.enterContext(patch(
            'macroflow.execution.background_policy.set_game_focus_protection'))

    def test_f9_and_current_script_entry_share_the_checkbox_for_each_launch(self):
        session = ScriptSession(MacroScript(name="脚本", actions=[{"type": "delay", "ms": 10}]))
        ctx = SimpleNamespace(script_session=session, script_globals_enabled=False, _play_script=Mock(return_value=True),
            _save_current_script_for_run=Mock(), _append_log=Mock())
        ctx.start_script = AppContext.start_script.__get__(ctx)
        AppContext._hotkey_run_script(ctx)
        self.assertFalse(ctx._play_script.call_args.kwargs["include_global_modules"])
        ctx.script_globals_enabled = True
        self.assertTrue(ctx.start_script(start_index=2, single_action=True))
        run = ctx._play_script.call_args.kwargs
        self.assertTrue(run["include_global_modules"])
        self.assertEqual(run["start_index"], 2)
        self.assertTrue(run["single_action"])

    def test_disabling_globals_does_not_register_or_poll_standalone_guards(self):
        playback, calls = _playback()
        ctx = _context(playback, calls)
        script = MacroScript(name="脚本", actions=[{"type": "delay", "ms": 10}],
                             settings={"trigger": {"template": "t.png"}})
        self.assertTrue(AppContext._play_script(ctx, script, repeats=1, include_global_modules=False))
        playback.set_script_scope.assert_called_once_with(None, None)
        playback.set_script_guards.assert_called_once_with(None, None)
        playback.set_guard_poll.assert_called_once_with(None)
        self.assertFalse(playback.start_script.call_args.kwargs["enable_script_globals"])
        self.assertTrue(calls.get("armed"))

    def test_script_cannot_take_the_player_while_workflow_recovery_is_ready(self):
        playback, calls = _playback()
        ctx = _context(playback, calls)
        ctx.recovery.phase = "ready"
        self.assertFalse(AppContext._play_script(ctx, MacroScript(name="脚本"), repeats=1))
        playback.start_script.assert_not_called()

    def test_forwards_repeats_and_activation_settings(self):
        playback, calls = _playback()
        ctx = _context(playback, calls)
        script = MacroScript(name="引用脚本")
        script.actions = [{"type": "delay", "delay_ms": 10}]
        self.assertTrue(AppContext._play_script(ctx, script, repeats=3))
        playback.set_restart_handler.assert_called_once_with(None)
        playback.start_script.assert_called_once()
        args, kwargs = playback.start_script.call_args
        self.assertIs(args[0], script)
        self.assertEqual(kwargs["repeats"], 3)
        self.assertEqual(kwargs["script_name"], "引用脚本")
        self.assertEqual(kwargs["hwnd"], 1234)
        self.assertTrue(kwargs["activate_target"])
        self.assertIs(playback.player._background_no_focus, True)
        self.focus_protection.assert_called_once_with(False)
        ctx._fit_windows_to_screen.assert_not_called()
        self.assertFalse(playback.focus_enabled)
        self.assertTrue(calls.get("armed"))


class RunReferencedScriptTests(unittest.TestCase):
    def _ctx(self, *, running=False):
        playback = SimpleNamespace(running=running)
        recording = SimpleNamespace(running=False)
        ctx = SimpleNamespace(
            playback=playback, recording=recording, statusChanged=_Emitter(),
        )
        calls = []
        ctx._play_script = lambda script, **kwargs: calls.append((script, kwargs)) or True
        ctx._append_log = lambda message: None
        return ctx, calls

    def test_missing_file_reports_status(self):
        ctx, calls = self._ctx()
        self.assertFalse(AppContext.run_referenced_script(ctx, "no/such/script.json"))
        self.assertEqual(calls, [])
        self.assertIn("脚本不存在", ctx.statusChanged.messages[0][0])

    def test_busy_player_refuses(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "ref.json"
            path.write_text(json.dumps({"name": "ref", "actions": [{"type": "delay", "delay_ms": 1}]}), encoding="utf-8")
            ctx, calls = self._ctx(running=True)
            self.assertFalse(AppContext.run_referenced_script(ctx, str(path)))
        self.assertEqual(calls, [])

    def test_empty_script_is_refused(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "empty.json"
            path.write_text(json.dumps({"name": "empty", "actions": []}), encoding="utf-8")
            ctx, calls = self._ctx()
            self.assertFalse(AppContext.run_referenced_script(ctx, str(path)))
        self.assertEqual(calls, [])

    def test_runs_loaded_script_with_requested_repeats(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "ref.json"
            path.write_text(json.dumps({"name": "ref", "actions": [{"type": "delay", "delay_ms": 1}]}), encoding="utf-8")
            ctx, calls = self._ctx()
            self.assertTrue(AppContext.run_referenced_script(ctx, str(path), 4))
        self.assertEqual(len(calls), 1)
        script, kwargs = calls[0]
        self.assertEqual(script.name, "ref")
        self.assertEqual(kwargs["repeats"], 4)


if __name__ == "__main__":
    unittest.main()
