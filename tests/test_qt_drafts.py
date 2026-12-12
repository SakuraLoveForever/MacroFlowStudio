"""Draft persistence: a replaced or closed document must not come back on restart."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macroflow.core.models import Workflow
from macroflow.services.session import ScriptSession, WorkflowSession
from macroflow.ui.qt import context as context_module
from macroflow.ui.qt.context import AppContext


def make_context(settings: dict) -> AppContext:
    fake = AppContext.__new__(AppContext)
    fake.settings = settings
    fake.script_session = None
    fake.workflow_session = None
    fake.scriptChanged = SimpleNamespace(emit=lambda: None)
    fake.workflowChanged = SimpleNamespace(emit=lambda: None)
    fake.save_settings = lambda: fake.saved.append(True)
    fake.saved = []
    fake._pending_recovery_workflow = None
    fake.recovery = mock.Mock()
    fake._workflow_run_options = {}
    return fake


class RestoreDocumentsTests(unittest.TestCase):
    def test_malformed_drafts_fall_back_to_the_last_saved_documents(self):
        scratch = Path(".tmp/qt-draft-tests")
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            root = Path(folder).resolve()
            script = root / "script.json"
            workflow = root / "workflow.json"
            script.write_text(json.dumps(ScriptSession.new("saved script").script.to_dict()), encoding="utf-8")
            workflow.write_text(json.dumps(Workflow(name="saved workflow").to_dict()), encoding="utf-8")
            fake = make_context({
                "editor_draft": {"data": []},
                "last_script_path": str(script),
                "workflow_draft": {"data": []},
                "workflow_path": str(workflow),
            })

            AppContext._restore_documents(fake)

            self.assertNotIn("editor_draft", fake.settings)
            self.assertNotIn("workflow_draft", fake.settings)
            self.assertEqual(fake.script_session.path, script)
            self.assertEqual(fake.script_session.script.name, "saved script")
            self.assertFalse(fake.script_session.dirty)
            self.assertEqual(fake.workflow_session.path, workflow)
            self.assertEqual(fake.workflow_session.workflow.name, "saved workflow")
            self.assertFalse(fake.workflow_session.dirty)
            self.assertFalse(fake.saved)


class PersistDraftsTests(unittest.TestCase):
    def test_persist_drops_the_draft_of_a_document_that_is_gone(self):
        fake = make_context({"editor_draft": {"kind": "script"},
                             "workflow_draft": {"kind": "workflow"}})
        AppContext._persist_drafts(fake)
        self.assertNotIn("editor_draft", fake.settings)
        self.assertNotIn("workflow_draft", fake.settings)
        self.assertTrue(fake.saved)

    def test_persist_keeps_a_dirty_document_as_a_draft(self):
        fake = make_context({})
        fake.script_session = ScriptSession.new("脚本")
        fake.script_session.history.dirty = True
        AppContext._persist_drafts(fake)
        self.assertIn("editor_draft", fake.settings)

    def test_a_pending_recovery_workflow_never_becomes_the_draft(self):
        # 看门狗恢复的那份还没进界面时报废：草稿里要是存了它，下次启动
        # _restore_documents 会把它当当前文档放回编辑器，用户一保存就盖掉它。
        fake = make_context({"workflow_draft": {"kind": "workflow"}})
        pending = WorkflowSession(workflow=Workflow(name="被打断的"))
        pending.history.dirty = True
        fake.workflow_session = pending
        fake._pending_recovery_workflow = pending
        AppContext._persist_drafts(fake)
        self.assertNotIn("workflow_draft", fake.settings)
        # 界面接手之后（pending 清空）才正常写草稿。
        AppContext.adopt_recovery_workflow(fake)
        AppContext._persist_drafts(fake)
        self.assertIn("workflow_draft", fake.settings)


class ReplaceDocumentTests(unittest.TestCase):
    def test_opening_a_script_drops_the_previous_draft(self):
        fake = make_context({"editor_draft": {"kind": "script",
                                              "script": {"name": "旧脚本"}}})
        session = ScriptSession.new("新脚本")
        session.path = Path("scripts/新脚本.json")
        with mock.patch.object(context_module.ScriptSession, "load",
                               return_value=session):
            AppContext.open_script(fake, Path("scripts/新脚本.json"))
        self.assertNotIn("editor_draft", fake.settings)
        self.assertIs(fake.script_session, session)

    def test_new_script_drops_the_previous_draft(self):
        fake = make_context({"editor_draft": {"kind": "script"}})
        AppContext.new_script(fake, "未命名脚本")
        self.assertNotIn("editor_draft", fake.settings)

    def test_opening_a_workflow_drops_the_previous_draft(self):
        fake = make_context({"workflow_draft": {"kind": "workflow"}})
        session = WorkflowSession(workflow=Workflow(name="新流程"))
        session.path = Path("workflows/新流程.json")
        with mock.patch.object(context_module.WorkflowSession, "load",
                               return_value=session):
            AppContext.open_workflow(fake, Path("workflows/新流程.json"))
        self.assertNotIn("workflow_draft", fake.settings)

    def test_replacing_a_workflow_cancels_its_pending_recovery(self):
        for open_existing in (False, True):
            with self.subTest(open_existing=open_existing):
                fake = make_context({})
                old = fake.workflow_session = WorkflowSession.new("旧流程")
                new = WorkflowSession.new("新流程")
                new.path = Path("workflows/新流程.json")
                fake._workflow_run_options = {"test_mode": False}
                fake.recovery.cancel.side_effect = lambda: self.assertIs(fake.workflow_session, old)
                if open_existing:
                    with mock.patch.object(context_module.WorkflowSession, "load", return_value=new):
                        AppContext.open_workflow(fake, new.path)
                else:
                    AppContext.new_workflow(fake, "新流程")
                fake.recovery.cancel.assert_called_once()
                self.assertEqual(fake._workflow_run_options, {})


if __name__ == "__main__":
    unittest.main()
