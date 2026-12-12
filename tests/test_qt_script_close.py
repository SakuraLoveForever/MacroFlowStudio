"""Pure-background checks for the script page close / undo-open stack."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from macroflow.services.session import ScriptSession
from macroflow.ui.qt.pages.scripts import ScriptsPage


class _Banner:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def show_message(self, text, tone="info", duration_ms=5000) -> None:
        self.messages.append(text)


class _Signal:
    def __init__(self) -> None:
        self.emitted = 0

    def emit(self) -> None:
        self.emitted += 1


class _Context:
    def __init__(self) -> None:
        self.script_session = None
        self.settings: dict = {"editor_draft": {"kind": "script"}}
        self.saved = 0
        self.logs: list[str] = []
        self.scriptChanged = _Signal()

    def save_settings(self) -> None:
        self.saved += 1

    def log(self, text) -> None:
        self.logs.append(text)


class _FakePage:
    close_script = ScriptsPage.close_script
    undo_open_script = ScriptsPage.undo_open_script
    _update_undo_open = ScriptsPage._update_undo_open
    _clear_closed_stack = ScriptsPage._clear_closed_stack

    def __init__(self, session=None) -> None:
        self.context = _Context()
        self.context.script_session = session
        self.banner = _Banner()
        self._closed_stack: list = []
        self.undo_open_button = SimpleNamespace(setEnabled=lambda value: setattr(
            self.undo_open_button, "enabled", bool(value)))
        self.undo_open_button.enabled = True
        self.shown: list = []

    def _session(self):
        return self.context.script_session

    def _confirm_discard(self) -> bool:
        return True

    def _show_session(self, session) -> None:
        self.shown.append(session)


def _session(name="怪物", actions=None) -> ScriptSession:
    session = ScriptSession.new(name)
    session.script.actions[:] = actions or []
    session.path = None
    return session


class ScriptCloseRestoreTests(unittest.TestCase):
    def test_close_keeps_shared_session_and_clears_draft(self) -> None:
        session = _session(actions=[{"type": "delay", "delay_ms": 120}])
        session.history.dirty = True
        page = _FakePage(session)
        page.close_script()
        self.assertIsNone(page.context.script_session)
        self.assertEqual(len(page._closed_stack), 1)
        self.assertIs(page._closed_stack[0], session)
        self.assertEqual(page._closed_stack[0].script.actions, session.script.actions)
        self.assertNotIn("editor_draft", page.context.settings)
        self.assertTrue(page.undo_open_button.enabled)
        self.assertIsNone(page.shown[-1])
        self.assertEqual(page.context.scriptChanged.emitted, 1)

    def test_undo_open_restores_document_and_flag(self) -> None:
        session = _session(actions=[{"type": "delay", "delay_ms": 5}])
        session.add_action({"type": "delay", "ms": 17})
        actions = session.snapshot()["actions"]
        history, buffer = session.history, session.source_buffer
        page = _FakePage(session)
        page.close_script()
        page.undo_open_script()
        restored = page.context.script_session
        self.assertIs(restored, session)
        self.assertIs(restored.history, history)
        self.assertIs(restored.source_buffer, buffer)
        self.assertEqual(restored.script.name, "怪物")
        self.assertTrue(restored.dirty)
        self.assertEqual(restored.script.actions, session.script.actions)
        self.assertEqual(page._closed_stack, [])
        self.assertFalse(page.undo_open_button.enabled)
        self.assertIs(page.shown[-1], restored)
        # 自动保存会按照有文档的状态重新写草稿；这里撤掉之后，关掉程序再开
        # 才不会把已经关掉的那份又放回来。
        self.assertNotIn("editor_draft", page.context.settings)
        self.assertTrue(restored.undo())
        self.assertEqual(len(restored.actions), 1)
        self.assertTrue(restored.redo())
        self.assertEqual(restored.actions, actions)

    def test_undo_open_asks_before_dropping_a_dirty_document(self) -> None:
        page = _FakePage(_session(actions=[{"type": "delay", "delay_ms": 9}]))
        page.close_script()
        page.context.script_session = _session(name="后来的")
        page._confirm_discard = lambda: False
        page.undo_open_script()
        self.assertEqual(page.context.script_session.script.name, "后来的")
        self.assertEqual(len(page._closed_stack), 1)
        self.assertTrue(page.undo_open_button.enabled)

    def test_stack_is_capped_and_undo_ignores_empty(self) -> None:
        page = _FakePage(None)
        page.undo_open_script()  # no stack: must not raise
        self.assertEqual(page.context.saved, 0)
        for _ in range(12):
            page.context.script_session = _session()
            page.close_script()
        self.assertEqual(len(page._closed_stack), 10)


if __name__ == "__main__":
    unittest.main()
