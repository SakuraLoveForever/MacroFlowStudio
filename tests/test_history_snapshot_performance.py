"""History transfers already detached Session snapshots without copying them again."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from macroflow.core import storage
from macroflow.core.models import MacroScript, Workflow
from macroflow.services.session import HISTORY_LIMIT, ScriptSession, WorkflowSession


def make_session(kind, size=3):
    def metadata(index):
        return {"tags": ["a", "b"], "geometry": {"point": [index, 2.5, -0.0]},
                "types": [True, False, 1, 1.0], "tuple": ({"nested": [index]},)}
    if kind == "script":
        data = MacroScript(name="history", actions=[dict(type="comment", text=f"row{i}",
            action_id=f"action-{i}", delay_ms=0, meta=metadata(i)) for i in range(size)],
            settings={"trigger": {}, "recorded_screen": {"width": 1920, "height": 1080},
                      "meta": metadata(0)}).to_dict()
        return ScriptSession(script=MacroScript.from_dict(data))
    data = Workflow(name="history", steps=[dict(kind="script", script="scripts/history-before.json",
        step_id=f"step-{i}", repeats=1, original_repeats=1, before_ms=0, repeat_interval_ms=1000,
        enabled=True, unlimited=False, timeout_seconds=0, meta=metadata(i)) for i in range(size)],
        start_resolution={"width": 1920}, end_resolution={"height": 1080},
        foreground_minimize_processes=["app.exe"]).to_dict()
    return WorkflowSession(workflow=Workflow.from_dict(data))


def rows(session):
    return session.actions if isinstance(session, ScriptSession) else session.steps


def update(session, marker):
    row = copy.deepcopy(rows(session)[len(rows(session)) // 2])
    row["text" if isinstance(session, ScriptSession) else "label"] = marker
    assert (session.update_action if isinstance(session, ScriptSession) else session.update_step)(len(rows(session)) // 2, row)
    return row


def encoded(value):
    """Keep key order, numeric type and signed-zero distinctions in assertions."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def mutable_ids(value):
    found = set()
    def walk(item):
        if isinstance(item, (dict, list, set)):
            if id(item) in found:
                return
            found.add(id(item))
            for child in item.values() if isinstance(item, dict) else item:
                walk(child)
        elif isinstance(item, tuple):
            for child in item:
                walk(child)
    walk(value)
    return found


class HistorySnapshotPerformanceTests(unittest.TestCase):
    def assert_disjoint(self, session):
        live = vars(session.script if isinstance(session, ScriptSession) else session.workflow)
        owners = [mutable_ids(item) for item in (live, *session.history._undo, *session.history._redo)]
        for index, owner in enumerate(owners):
            for other in owners[index + 1:]:
                self.assertFalse(owner.intersection(other))

    def test_real_update_undo_redo_do_not_deepcopy_whole_documents_but_keep_row_copy(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                row = copy.deepcopy(rows(session)[1])
                row["text" if kind == "script" else "label"] = "edited"
                whole, row_copies = [], []
                original = copy.deepcopy
                def counted(value, *args, **kwargs):
                    if isinstance(value, dict) and ("actions" in value or "steps" in value):
                        whole.append(value)
                    if value is row:
                        row_copies.append(value)
                    return original(value, *args, **kwargs)
                with patch.object(copy, "deepcopy", side_effect=counted):
                    self.assertTrue((session.update_action if kind == "script" else session.update_step)(1, row))
                    self.assertTrue(session.undo())
                    self.assertTrue(session.redo())
                self.assertEqual(len(whole), 0)
                self.assertEqual(len(row_copies), 1)

    def test_real_session_paths_transfer_fresh_snapshots_between_stack_owners(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                snapshots = []
                original = session.snapshot
                def capture():
                    snapshot = original()
                    snapshots.append(snapshot)
                    return snapshot
                with patch.object(session, "snapshot", side_effect=capture):
                    update(session, "A")
                    self.assertIs(session.history._undo[-1], snapshots[-1])
                    popped = session.history._undo[-1]
                    self.assertTrue(session.undo())
                    self.assertIs(session.history._redo[-1], snapshots[-1])
                    self.assertNotIn(id(popped), [id(item) for item in (*session.history._undo, *session.history._redo)])
                    self.assertTrue(session.redo())
                    self.assertIs(session.history._undo[-1], snapshots[-1])
                self.assert_disjoint(session)

    def test_full_roundtrip_keeps_types_order_ids_and_nested_stack_isolation(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                initial = encoded(session.snapshot())
                update(session, "A")
                first = encoded(session.snapshot())
                update(session, "B")
                second = encoded(session.snapshot())
                self.assertTrue(session.undo())
                self.assertEqual(encoded(session.snapshot()), first)
                self.assert_disjoint(session)
                before = encoded([session.history._undo, session.history._redo])
                rows(session)[0]["meta"]["tuple"][0]["nested"].append(999)
                self.assertEqual(encoded([session.history._undo, session.history._redo]), before)
                self.assertTrue(session.undo())
                self.assertEqual(encoded(session.snapshot()), initial)
                self.assert_disjoint(session)
                self.assertTrue(session.redo())
                self.assertTrue(session.redo())
                self.assertEqual(encoded(session.snapshot()), second)
                self.assertIsInstance(rows(session)[0]["meta"]["tuple"], tuple)
                self.assert_disjoint(session)

    def test_row_input_mutations_after_add_and_update_never_pollute_live_or_history(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                row = copy.deepcopy(rows(session)[0])
                row.pop("action_id" if kind == "script" else "step_id")
                (session.add_action if kind == "script" else session.add_step)(row)
                before = encoded([session.snapshot(), session.history._undo])
                row["meta"]["tags"].append("caller-only")
                self.assertEqual(encoded([session.snapshot(), session.history._undo]), before)
                supplied = update(session, "changed")
                before = encoded([session.snapshot(), session.history._undo])
                supplied["meta"]["geometry"]["point"].append(999)
                self.assertEqual(encoded([session.snapshot(), session.history._undo]), before)
                self.assert_disjoint(session)

    def test_from_draft_checkpoint_detaches_history_from_the_draft_and_live_model(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                draft = make_session(kind).to_draft()
                session = (ScriptSession if kind == "script" else WorkflowSession).from_draft(draft)
                update(session, "restored edit")
                self.assertFalse(mutable_ids(draft).intersection(mutable_ids(session.history._undo)))
                self.assert_disjoint(session)
                before = encoded(session.history._undo)
                draft["data"]["actions" if kind == "script" else "steps"][0]["meta"]["tags"].append("draft-only")
                self.assertEqual(encoded(session.history._undo), before)
                self.assertTrue(session.undo())
                self.assertTrue(session.redo())
                self.assert_disjoint(session)

    def test_empty_stacks_mark_saved_and_new_edit_redo_invalidation(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                before = encoded(session.snapshot())
                self.assertFalse(session.undo())
                self.assertFalse(session.redo())
                self.assertFalse(session.dirty)
                self.assertEqual(encoded(session.snapshot()), before)
                update(session, "A")
                self.assertTrue(session.dirty)
                session.mark_saved()
                self.assertFalse(session.dirty)
                self.assertTrue(session.undo())
                self.assertTrue(session.dirty)
                self.assertTrue(session.history.can_redo)
                update(session, "B")
                self.assertFalse(session.redo())
                self.assertFalse(session.history.can_redo)
                self.assert_disjoint(session)

    def test_205_checkpoints_keep_only_200_with_correct_undo_redo_boundaries(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind, 1)
                expected = []
                for index in range(205):
                    expected.append(encoded(session.snapshot()))
                    update(session, str(index))
                final = encoded(session.snapshot())
                self.assertEqual(len(session.history._undo), HISTORY_LIMIT)
                self.assertEqual(HISTORY_LIMIT, 200)
                self.assertEqual(sum(session.undo() for _ in range(201)), 200)
                self.assertEqual(encoded(session.snapshot()), expected[5])
                self.assertEqual(sum(session.redo() for _ in range(201)), 200)
                self.assertEqual(encoded(session.snapshot()), final)
                self.assert_disjoint(session)

    def test_reference_remap_visits_both_stacks_without_aliasing_live_state(self):
        for kind in ("script", "workflow"):
            with self.subTest(kind=kind):
                session = make_session(kind)
                if kind == "script":
                    session.script.actions[0].update(type="script_ref", script="scripts/history-before.json")
                update(session, "A")
                update(session, "B")
                self.assertTrue(session.undo())
                before = encoded(session.snapshot())
                replacements = {storage.resolve_path("scripts/history-before.json").resolve(): "scripts/history-after.json"}
                session.history.remap_script_references(replacements)
                self.assertEqual(encoded(session.snapshot()), before)
                self.assertNotIn("history-before.json", encoded([session.history._undo, session.history._redo]))
                self.assertIn("history-after.json", encoded(session.history._undo))
                self.assertIn("history-after.json", encoded(session.history._redo))
                # The document-move coordinator remaps the live model as well as history.
                storage.remap_script_references(vars(session.script if kind == "script" else session.workflow), replacements)
                self.assertTrue(session.undo())
                self.assertTrue(session.redo())
                self.assertNotIn("history-before.json", encoded(session.snapshot()))
                self.assert_disjoint(session)

    def test_dirty_source_buffer_is_synchronized_before_checkpoint_then_reconciled_on_undo_redo(self):
        scratch = Path(__file__).resolve().parents[1] / ".tmp/perf-next-20261129/history-implementation/tests"
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as folder:
            path = Path(folder) / "source.py"
            path.write_text("from macroflow.script_code import sequence, wait\ndef build_script():\n"
                            "    return sequence(wait(11), settings={})\n", encoding="utf-8")
            session = ScriptSession.load(path)
            buffer = session.source_buffer
            buffer.text = buffer.text.replace("wait(11)", "wait(22)")
            session.checkpoint()
            self.assertEqual(session.actions[0]["ms"], 22)
            self.assertEqual(session.history._undo[-1]["actions"][0]["ms"], 22)
            update_row = dict(session.actions[0], ms=33)
            session.update_action(0, update_row)
            self.assertIn("wait(33", session.source_buffer.text)
            self.assertTrue(session.undo())
            self.assertEqual(session.actions[0]["ms"], 22)
            self.assertIn("wait(22", session.source_buffer.text)
            self.assertTrue(session.redo())
            self.assertEqual(session.actions[0]["ms"], 33)
            self.assertIn("wait(33", session.source_buffer.text)
            self.assert_disjoint(session)


if __name__ == "__main__":
    unittest.main()
