"""Deterministic external-worker completion contracts; no real Thread or sleep."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from macroflow.services import playback


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now


class FakeFinished:
    def __init__(self, clock, *, result=True, elapsed=0.0, on_wait=None):
        self.clock = clock
        self.result = result
        self.elapsed = elapsed
        self.on_wait = on_wait
        self.waits = []

    def wait(self, timeout):
        self.waits.append(timeout)
        self.clock.now += self.elapsed
        if self.on_wait is not None:
            self.on_wait()
        return self.result


class FakeWorker:
    def __init__(self, *, alive_after_join=False):
        self.alive = True
        self.alive_after_join = alive_after_join
        self.joins = []

    def join(self, timeout=None):
        self.joins.append(timeout)
        self.alive = self.alive_after_join

    def is_alive(self):
        return self.alive


class PlaybackWaitLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.current = object()
        self.enterContext(patch.object(playback, 'time', SimpleNamespace(monotonic=self.clock.monotonic)))
        self.enterContext(patch.object(playback, 'threading', SimpleNamespace(current_thread=lambda: self.current)))

    def service(self, worker=None, *, result=True, elapsed=0.0, on_wait=None, stopped=False):
        service = playback.PlaybackService.__new__(playback.PlaybackService)
        service._thread = worker
        service._finished = FakeFinished(self.clock, result=result, elapsed=elapsed, on_wait=on_wait)
        service.player = SimpleNamespace(stop_event=SimpleNamespace(is_set=lambda: stopped))
        return service

    @settings(max_examples=120, deadline=None, derandomize=True)
    @example(worker_kind='external', timeout_units=0, elapsed_units=0,
             alive_after_join=True, takeover=False, stopped=False)
    @example(worker_kind='external', timeout_units=16, elapsed_units=10,
             alive_after_join=False, takeover=False, stopped=False)
    @example(worker_kind='external', timeout_units=None, elapsed_units=0,
             alive_after_join=False, takeover=True, stopped=False)
    @given(worker_kind=st.sampled_from(['none', 'self', 'external']),
           timeout_units=st.one_of(st.none(), st.integers(0, 80)),
           elapsed_units=st.integers(0, 160), alive_after_join=st.booleans(),
           takeover=st.booleans(), stopped=st.booleans())
    def test_b095d34a_successful_event_uses_entry_worker_and_one_budget(
            self, worker_kind, timeout_units, elapsed_units,
            alive_after_join, takeover, stopped):
        # The Event succeeds. Entry worker identity is stable even if ownership changes.
        self.clock.now = 100.0
        self.current = object()
        entry = None if worker_kind == 'none' else FakeWorker(alive_after_join=alive_after_join)
        if worker_kind == 'self':
            self.current = entry
        replacement = FakeWorker()
        timeout = None if timeout_units is None else timeout_units / 8
        elapsed = elapsed_units / 8
        service = self.service(entry, elapsed=elapsed, stopped=stopped)
        if takeover:
            service._finished.on_wait = lambda: setattr(service, '_thread', replacement)
        result = service.wait(timeout)
        external = worker_kind == 'external'
        remaining = None if timeout is None else max(0.0, timeout - elapsed)
        self.assertEqual(
            (result, [] if entry is None else entry.joins, replacement.joins),
            (not alive_after_join if external else True, [remaining] if external else [], []))
        self.assertEqual(service._finished.waits, [timeout])
        self.assertIs(service._thread, replacement if takeover else entry)

    def test_completed_event_joins_external_worker_before_returning_true(self):
        worker = FakeWorker()
        service = self.service(worker)
        self.assertTrue(service.wait(2.0))
        self.assertEqual(service._finished.waits, [2.0])
        self.assertEqual(worker.joins, [2.0])
        self.assertFalse(worker.is_alive())

    def test_worker_still_alive_after_join_returns_false(self):
        worker = FakeWorker(alive_after_join=True)
        service = self.service(worker)
        self.assertFalse(service.wait(2.0))
        self.assertEqual(worker.joins, [2.0])
        self.assertTrue(worker.is_alive())

    def test_event_and_join_share_one_deadline(self):
        worker = FakeWorker()
        service = self.service(worker, elapsed=1.25)
        self.assertTrue(service.wait(2.0))
        self.assertEqual(service._finished.waits, [2.0])
        self.assertEqual(worker.joins, [0.75])

    def test_exhausted_event_budget_uses_zero_join_timeout(self):
        worker = FakeWorker(alive_after_join=True)
        service = self.service(worker, elapsed=2.5)
        self.assertFalse(service.wait(2.0))
        self.assertEqual(worker.joins, [0.0])

    def test_event_takeover_joins_only_entry_worker(self):
        original, replacement = FakeWorker(), FakeWorker()
        service = self.service(original)
        service._finished.on_wait = lambda: setattr(service, '_thread', replacement)
        self.assertTrue(service.wait(2.0))
        self.assertIs(service._thread, replacement)
        self.assertEqual(original.joins, [2.0])
        self.assertEqual(replacement.joins, [])
        self.assertTrue(replacement.is_alive())

    def test_no_worker_still_waits_for_event_success_or_timeout(self):
        for finished in (True, False):
            with self.subTest(finished=finished):
                service = self.service(result=finished, elapsed=2.0)
                self.assertIs(service.wait(2.0), finished)
                self.assertEqual(service._finished.waits, [2.0])

    def test_stopped_but_completed_job_can_still_return_true(self):
        worker = FakeWorker()
        service = self.service(worker, stopped=True)
        self.assertTrue(service.wait(2.0))
        self.assertEqual(worker.joins, [2.0])

    def test_unlimited_budget_uses_event_and_join_none(self):
        worker = FakeWorker()
        service = self.service(worker, elapsed=20.0)
        self.assertTrue(service.wait())
        self.assertEqual(service._finished.waits, [None])
        self.assertEqual(worker.joins, [None])

    def test_self_worker_preserves_event_success_without_join(self):
        worker = FakeWorker()
        self.current = worker
        service = self.service(worker)
        self.assertTrue(service.wait(2.0))
        self.assertEqual(service._finished.waits, [2.0])
        self.assertEqual(worker.joins, [])
        self.assertTrue(worker.is_alive())


if __name__ == '__main__':
    unittest.main()
