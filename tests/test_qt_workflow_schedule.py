"""Backend tests for workflow loading, execution and duplication."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macroflow.core.models import Workflow
from macroflow.services import workflow as workflow_service
from macroflow.services.playback import PlaybackService


class LegacyWorkflowStartTests(unittest.TestCase):
    def test_old_start_times_do_not_delay_or_block_the_first_action(self) -> None:
        for saved_start in ("2099-01-01 08:00:00", "not a timestamp"):
            with self.subTest(saved_start=saved_start):
                workflow = Workflow.from_dict({
                    "start_at": saved_start,
                    "steps": [{"kind": "script", "action": {"type": "delay", "ms": 0}}],
                })
                playback = PlaybackService()
                playback.player.execution_display = None
                actions = []
                playback.player.on_action_start = actions.append

                def reject_scheduled_wait(_playback, seconds):
                    self.assertEqual(seconds, 0)

                with mock.patch.object(workflow_service, "_wait_active", reject_scheduled_wait):
                    result = workflow_service.run_workflow(playback, workflow)
                self.assertTrue(result["ok"])
                self.assertEqual(len(actions), 1)

    def test_resaving_an_old_workflow_omits_the_removed_start_time(self) -> None:
        workflow = Workflow.from_dict({"start_at": "2099-01-01 08:00:00", "name": "旧工作流"})
        saved = workflow.to_dict()
        self.assertEqual(saved["name"], "旧工作流")
        self.assertNotIn("start_at", saved)


class MissingScriptTests(unittest.TestCase):
    def _workflow(self, existing: Path) -> Workflow:
        workflow = Workflow(name="检查")
        workflow.steps = [
            {"kind": "script", "script": str(existing), "step_id": "s1"},
            {"kind": "script", "script": "src/definitely_missing_script_xyz.json", "step_id": "s2"},
            {"kind": "script", "script": "src/also_missing.json", "step_id": "s3", "enabled": False},
            {"kind": "module", "action": {"module_key": "k"}, "step_id": "s4"},
            {"kind": "script", "script": "", "step_id": "s5"},
        ]
        return workflow

    def test_reports_only_enabled_missing_script_rows(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            existing = Path(raw) / "ok.json"
            existing.write_text("{}", encoding="utf-8")
            rows = workflow_service.missing_script_rows(self._workflow(existing))
        self.assertEqual(rows, [2])

    def test_start_index_and_segment_limit_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            existing = Path(raw) / "ok.json"
            existing.write_text("{}", encoding="utf-8")
            workflow = self._workflow(existing)
            self.assertEqual(workflow_service.missing_script_rows(workflow, start_index=1), [2])
            self.assertEqual(workflow_service.missing_script_rows(workflow, segment_end=0), [])
            self.assertEqual(workflow_service.missing_script_rows(workflow, segment_end=1), [2])


class SaveWorkflowCopyTests(unittest.TestCase):
    def _workflow(self) -> Workflow:
        workflow = Workflow(name="原工作流")
        workflow.steps = [
            {"kind": "script", "script": "a.json", "step_id": "same"},
            {"kind": "script", "script": "b.json", "step_id": "same"},
        ]
        return workflow

    def test_copy_has_new_ids_and_unique_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            with mock.patch.object(workflow_service, "WORKFLOWS_DIR", folder):
                first = workflow_service.save_workflow_copy(self._workflow(), "副本")
                second = workflow_service.save_workflow_copy(self._workflow(), "副本")
            self.assertEqual(first.name, "副本.json")
            self.assertEqual(second.name, "副本 (2).json")
            from macroflow.core.storage import load_workflow

            copied = load_workflow(first)
            self.assertEqual(copied.name, "副本")
            ids = [step["step_id"] for step in copied.steps]
            self.assertTrue(all(ids))
            self.assertEqual(len(set(ids)), 2)

    def test_blank_name_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "名称不能为空"):
            workflow_service.save_workflow_copy(self._workflow(), "   ")


if __name__ == "__main__":
    unittest.main()
