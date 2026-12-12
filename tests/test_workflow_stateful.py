"""Pure event-sequence regressions: no widgets, workers, screenshots or input."""
from copy import deepcopy
import unittest

from hypothesis import settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from macroflow.ui.qt.workflow_run_state import WorkflowRunState

WORKFLOW = 5


def event(kind, run, **values):
    return {"kind": kind, "workflow_id": WORKFLOW, "workflow_run": run, **values}


class WorkflowEventMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.state = WorkflowRunState()
        self.run = 0

    @rule()
    def restart(self):
        self.run += 1
        assert self.state.apply(event("started", self.run), WORKFLOW)
        assert self.state.phase == "running"
        assert not self.state.paused and not self.state.pending_recovery
        assert self.state.position == "" and self.state.step_messages == {}

    @precondition(lambda self: self.state.phase in {"running", "paused"})
    @rule(paused=st.booleans())
    def pause_or_resume(self, paused):
        assert self.state.apply(event("paused", self.run, paused=paused), WORKFLOW)
        assert self.state.phase == ("paused" if paused else "running")
        assert self.state.paused is paused

    @precondition(lambda self: self.state.phase in {"running", "paused"})
    @rule(handoff=st.booleans())
    def recover(self, handoff):
        paused = self.state.paused
        assert self.state.apply(event("workflow_recovery", self.run, handoff=handoff), WORKFLOW)
        assert self.state.phase == "recovering"
        assert self.state.pending_recovery is handoff
        assert self.state.paused is paused

    @precondition(lambda self: self.state.phase == "recovering" and not self.state.pending_recovery)
    @rule()
    def recovery_finishes(self):
        paused = self.state.paused
        assert self.state.apply(event("workflow_recovery", self.run, phase="running"), WORKFLOW)
        assert self.state.phase == ("paused" if paused else "running")

    @precondition(lambda self: self.state.active)
    @rule()
    def stop(self):
        assert self.state.apply(event("workflow_stopping", self.run), WORKFLOW)
        assert self.state.phase == "stopping"
        assert not self.state.paused and not self.state.pending_recovery

    @precondition(lambda self: self.state.phase == "stopping")
    @rule(worker_running=st.booleans())
    def cleanup(self, worker_running):
        assert self.state.settle(worker_running) is (not worker_running)
        assert self.state.phase == ("stopping" if worker_running else "stopped")

    @precondition(lambda self: self.state.phase in {"running", "paused", "recovering"}
                  and not self.state.pending_recovery)
    @rule()
    def timeout(self):
        assert self.state.apply(event("finished", self.run, ok=False, detail="execution timed out"), WORKFLOW)
        assert self.state.phase == "failed" and not self.state.active
        assert not self.state.paused and not self.state.pending_recovery

    @precondition(lambda self: self.state.phase in {"running", "paused", "recovering"})
    @rule()
    def complete(self):
        assert self.state.apply(event("finished", self.run, ok=True), WORKFLOW)
        assert self.state.phase == "completed" and not self.state.active
        assert self.state.progress_percent == 100

    @precondition(lambda self: self.state.phase in {"running", "paused", "recovering"}
                  and not self.state.pending_recovery)
    @rule(row=st.integers(1, 12), remaining=st.integers(0, 8))
    def step(self, row, remaining):
        assert self.state.apply(event("workflow_step", self.run, source_index=row - 1,
                                      row=row, total=row + remaining, name="offline step",
                                      step_id=f"step-{row}"), WORKFLOW)
        assert self.state.source_index == row - 1
        assert f"step-{row}" in self.state.step_messages

    @precondition(lambda self: self.run > 0)
    @rule(kind=st.sampled_from(["started", "paused", "progress", "finished", "workflow_recovery"]))
    def stale_event(self, kind):
        before = deepcopy(self.state)
        assert not self.state.apply(event(kind, self.run - 1, paused=True, ok=True, text="old"), WORKFLOW)
        assert self.state == before

    @precondition(lambda self: self.run > 0)
    @rule()
    def duplicate_start(self):
        before = deepcopy(self.state)
        assert not self.state.apply(event("started", self.run), WORKFLOW)
        assert self.state == before

    @rule(kind=st.sampled_from(["started", "paused", "progress", "finished", "workflow_recovery"]))
    def foreign_workflow(self, kind):
        before = deepcopy(self.state)
        foreign = {**event(kind, self.run + 1, ok=True, paused=True), "workflow_id": WORKFLOW + 1}
        assert not self.state.apply(foreign, WORKFLOW)
        assert self.state == before

    @invariant()
    def bounded_progress_and_terminal_controls(self):
        assert 0 <= self.state.progress_percent <= 100
        if self.state.phase in {"completed", "failed", "stopped"}:
            assert not self.state.active
            assert not self.state.paused and not self.state.pending_recovery


TestWorkflowEventSequences = WorkflowEventMachine.TestCase
TestWorkflowEventSequences.settings = settings(
    max_examples=40, stateful_step_count=40, deadline=None, derandomize=True, database=None,
)


class WorkflowSequenceRegressions(unittest.TestCase):
    def test_duplicate_start_preserves_paused_step(self):
        state = WorkflowRunState()
        state.apply(event("started", 1), WORKFLOW)
        state.apply(event("workflow_step", 1, source_index=2, row=3, total=4, name="task"), WORKFLOW)
        state.apply(event("paused", 1, paused=True), WORKFLOW)
        before = deepcopy(state)
        self.assertFalse(state.apply(event("started", 1), WORKFLOW))
        self.assertEqual(state, before)

    def test_timeout_restart_rejects_old_pause_and_finish(self):
        state = WorkflowRunState()
        for item in (event("started", 1), event("paused", 1, paused=True),
                     event("paused", 1, paused=False),
                     event("finished", 1, ok=False, detail="execution timed out")):
            self.assertTrue(state.apply(item, WORKFLOW))
        self.assertEqual(state.phase, "failed")
        self.assertTrue(state.apply(event("started", 2), WORKFLOW))
        for item in (event("paused", 1, paused=True), event("finished", 1, ok=True)):
            self.assertFalse(state.apply(item, WORKFLOW))
        self.assertEqual((state.phase, state.run, state.paused), ("running", 2, False))

    def test_cancelled_handoff_waits_for_cleanup_before_restart(self):
        state = WorkflowRunState()
        for item in (event("started", 1), event("paused", 1, paused=True),
                     event("workflow_recovery", 1, handoff=True), event("workflow_stopping", 1)):
            self.assertTrue(state.apply(item, WORKFLOW))
        self.assertFalse(state.apply(event("finished", 1, ok=True), WORKFLOW))
        self.assertFalse(state.settle(worker_running=True))
        self.assertTrue(state.active)
        self.assertTrue(state.settle(worker_running=False))
        self.assertFalse(state.active)
        self.assertTrue(state.apply(event("started", 2), WORKFLOW))
        self.assertFalse(state.apply(event("workflow_recovery", 1, handoff=True), WORKFLOW))
        self.assertEqual((state.phase, state.run), ("running", 2))


if __name__ == "__main__":
    unittest.main()
