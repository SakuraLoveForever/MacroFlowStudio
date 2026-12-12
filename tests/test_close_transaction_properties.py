"""Generated close transactions use real ownership logic and fake OS identities."""
import unittest
from unittest.mock import patch

from hypothesis import example, given, settings, strategies as st

from macroflow.execution import process_close, workspace_instance
from macroflow.execution.player.control import PlaybackStopped
from tests import test_process_close_late_children as late


class CloseTransactionProperties(unittest.TestCase):
    @settings(max_examples=20, deadline=None)
    @example(child_at=3.4, grandchild_delay=.2, graceful=False)
    @example(child_at=.4, grandchild_delay=.2, graceful=True)
    @given(child_at=st.sampled_from([.4, 2.9, 3., 3.4, 3.6]),
           grandchild_delay=st.sampled_from([.05, .1, .2]), graceful=st.booleans())
    def test_late_owned_descendants_are_drained_through_the_complete_deadline(
            self, child_at, grandchild_delay, graceful):
        elapsed, killed, logs = late.ProcessCloseLateChildrenTests().run_close(
            child_at=child_at, grandchild_at=child_at + grandchild_delay,
            graceful_exit=graceful)
        pids = [pid for _, _, group, _ in killed for pid in group]
        self.assertCountEqual(pids if graceful else [pid for _, force, group, _ in killed if force for pid in group],
                              [10, 11, 12])
        for phase in (False, True):
            commanded = [pid for _, force, group, _ in killed if force is phase for pid in group]
            self.assertEqual(len(commanded), len(set(commanded)))
            self.assertTrue(set(commanded) <= {10, 11, 12})
        self.assertEqual(elapsed, 4.)
        for _, force, _, options in killed:
            if force:
                self.assertGreater(options['timeout'], 0)
                self.assertLessEqual(options['timeout'], 1.)
        self.assertTrue(logs[-1].startswith('已'))

    @settings(max_examples=10, deadline=None)
    @given(child_at=st.sampled_from([.4, 2.9, 3., 3.4]),
           grandchild_delay=st.sampled_from([.1, .2]))
    def test_surviving_late_grandchild_is_a_failure_not_success(self, child_at, grandchild_delay):
        with self.assertRaisesRegex(RuntimeError, '部分进程未结束 PID：12'):
            late.ProcessCloseLateChildrenTests().run_close(
                stubborn=True, child_at=child_at, grandchild_at=child_at + grandchild_delay)

    @settings(max_examples=12, deadline=None)
    @given(stop_at=st.sampled_from([.05, .1, 2.95, 3., 3.1, 3.95]))
    def test_stop_interrupts_grace_or_force_drain(self, stop_at):
        with self.assertRaises(PlaybackStopped):
            late.ProcessCloseLateChildrenTests().run_close(stop_at=stop_at)

    @settings(max_examples=20, deadline=None)
    @given(root_pid=st.integers(10, 100), reuse=st.booleans(),
           old_child=st.booleans(), foreign=st.booleans())
    def test_identity_age_pid_reuse_workspace_and_exclusion(self, root_pid, reuse, old_child, foreign):
        root = late.FakeProcess(root_pid, created=10.)
        root.alive = not reuse
        current = late.FakeProcess(root_pid, created=20.) if reuse else root
        child = late.FakeProcess(root_pid + 1, root_pid, 9. if old_child else 21.)
        guard = late.FakeProcess(root_pid + 2, root_pid, 22., 'GameMon64.des')
        guard_child = late.FakeProcess(root_pid + 3, guard.pid, 23.)
        unrelated = late.FakeProcess(root_pid + 4, 999, 24.)
        workspace = late.SimpleNamespace(desktop=late.SimpleNamespace(
            owns_process=lambda process: not foreign or process is root))
        with (patch.object(workspace_instance, 'current_workspace', return_value=workspace),
              patch.object(process_close.psutil, 'process_iter',
                           return_value=[current, child, guard, guard_child, unrelated]),
              patch.object(process_close.psutil, 'Process',
                           side_effect=AssertionError('unexpected native identity lookup'))):
            group = process_close.ClosingProcessGroup([root])
            expected = ([] if reuse else [root]) + ([] if reuse or old_child or foreign else [child])
            self.assertCountEqual(group.pending(), expected)
