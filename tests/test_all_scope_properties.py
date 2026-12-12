"""Generated regressions for explicit historical fixes, without windows or input.

Mappings: baf9190a preserves positive fractional waits; a3155229 scopes workflow
events, preserves recovery handoff, and waits for worker cleanup before stopping.
Tests find counterexamples; passing finite examples is not a formal proof.
"""
from copy import deepcopy
import unittest

from hypothesis import given, settings, strategies as st

from macroflow.execution.timeline import PlaybackTimeline
from macroflow.ui.qt.workflow_run_state import WorkflowRunState


class HistoricalFixProperties(unittest.TestCase):
    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(microseconds=st.integers(min_value=1, max_value=499))
    def test_baf9190a_positive_fractional_wait_is_not_rounded_away(self, microseconds):
        elapsed, waits = [0.0], []

        def wait(seconds):
            waits.append(seconds)
            elapsed[0] += seconds

        timeline = PlaybackTimeline(now=lambda: elapsed[0], wait=wait)
        timeline.start()
        sample = timeline.wait_until(microseconds / 1000)
        self.assertEqual(len(waits), 1)
        self.assertAlmostEqual(waits[0], microseconds / 1_000_000, places=12)
        self.assertAlmostEqual(sample.actual_offset_ms, sample.planned_offset_ms, places=10)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(run=st.integers(min_value=1, max_value=10**9),
           delta=st.integers(min_value=1, max_value=10**6),
           kind=st.sampled_from(['started', 'progress', 'paused', 'finished', 'workflow_recovery', 'workflow_stopping']))
    def test_a3155229_stale_events_leave_all_fields_unchanged(self, run, delta, kind):
        state = WorkflowRunState()
        self.assertTrue(state.apply({'kind': 'started', 'workflow_id': 5, 'workflow_run': run}, 5))
        state.detail = 'current run'
        before = deepcopy(state)
        event = {'kind': kind, 'workflow_id': 5, 'workflow_run': run - delta,
                 'text': 'stale', 'paused': True, 'ok': True, 'handoff': True}
        self.assertFalse(state.apply(event, 5))
        self.assertEqual(state, before)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(run=st.integers(min_value=0, max_value=10**9),
           busy_checks=st.integers(min_value=0, max_value=50))
    def test_a3155229_stopping_waits_for_actual_worker_exit(self, run, busy_checks):
        state = WorkflowRunState()
        event = {'workflow_id': 5, 'workflow_run': run}
        state.apply(event | {'kind': 'started'}, 5)
        self.assertTrue(state.apply(event | {'kind': 'workflow_stopping'}, 5))
        before = deepcopy(state)
        for _ in range(busy_checks):
            self.assertFalse(state.settle(True))
            self.assertEqual(state, before)
        self.assertFalse(state.apply(event | {'kind': 'finished', 'ok': True}, 5))
        self.assertEqual(state, before)
        self.assertTrue(state.settle(False))
        self.assertEqual(state.phase, 'stopped')
        self.assertFalse(state.active)
        self.assertFalse(state.settle(False))

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(run=st.integers(min_value=0, max_value=10**9), text=st.text(max_size=80))
    def test_a3155229_pending_handoff_ignores_old_worker_failure(self, run, text):
        state = WorkflowRunState()
        event = {'workflow_id': 5, 'workflow_run': run}
        state.apply(event | {'kind': 'started'}, 5)
        state.apply(event | {'kind': 'workflow_recovery', 'handoff': True, 'detail': text}, 5)
        before = deepcopy(state)
        self.assertFalse(state.apply(event | {'kind': 'finished', 'ok': False, 'detail': 'old failure'}, 5))
        self.assertEqual(state, before)
        self.assertTrue(state.apply(event | {'kind': 'finished', 'ok': True}, 5))
        self.assertEqual(state.phase, 'completed')
        self.assertFalse(state.pending_recovery)


class InvariantBoundaryExamples(unittest.TestCase):
    def test_early_returning_wait_is_counterexample_to_unconditional_deadline(self):
        timeline = PlaybackTimeline(now=lambda: 0.0, wait=lambda seconds: None)
        timeline.start()
        sample = timeline.wait_until(1.0)
        self.assertEqual(sample.actual_offset_ms, 0.0)
        self.assertLess(sample.actual_offset_ms, sample.planned_offset_ms)

    def test_cancelled_wait_is_counterexample_to_unconditional_counter_equality(self):
        def cancel(seconds):
            raise InterruptedError('cancelled')

        timeline = PlaybackTimeline(now=lambda: 0.0, wait=cancel)
        timeline.start()
        with self.assertRaises(InterruptedError):
            timeline.wait_until(1.0)
        self.assertEqual(timeline.metrics.scheduled_count, 1)
        self.assertEqual(timeline.metrics.sent_count, 0)
