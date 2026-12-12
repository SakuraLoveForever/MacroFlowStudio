"""Closing a captured application also drains its late descendants."""
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from macroflow.execution import process_close, workspace_instance
from macroflow.execution.player import apps
from macroflow.execution.player.control import PlaybackStopped


class FakeProcess:
    def __init__(self, pid, parent=0, created=1., name='game.exe'):
        self.pid, self.parent, self.created, self.image = pid, parent, created, name
        self.alive = True

    def is_running(self):
        return self.alive

    def name(self):
        return self.image

    def ppid(self):
        return self.parent

    def create_time(self):
        return self.created

    def children(self, recursive=False):
        return []


class ProcessCloseLateChildrenTests(unittest.TestCase):
    def test_orphan_child_and_grandchild_stay_owned_after_the_parent_exits(self):
        root = FakeProcess(10)
        child = FakeProcess(11, 10, 2.)
        grandchild = FakeProcess(12, 11, 3.)
        root.alive = False
        with (patch.object(workspace_instance, 'current_workspace', return_value=None),
              patch.object(process_close.psutil, 'process_iter', return_value=[grandchild, child])):
            group = process_close.ClosingProcessGroup([root])
            self.assertCountEqual(group.pending(), [child, grandchild])

    def test_reused_parent_pid_older_child_and_gameguard_subtree_are_excluded(self):
        root = FakeProcess(10)
        replacement = FakeProcess(10, created=20., name='other.exe')
        foreign = FakeProcess(11, 10, 21.)
        old = FakeProcess(12, 10, .5)
        guard = FakeProcess(13, 10, 2., 'GameMon.des')
        guard_child = FakeProcess(14, 13, 3.)
        unrelated = FakeProcess(15, 88, 4.)
        root.alive = False
        with (patch.object(workspace_instance, 'current_workspace', return_value=None),
              patch.object(process_close.psutil, 'process_iter', return_value=[replacement, foreign, old, guard, guard_child, unrelated])):
            group = process_close.ClosingProcessGroup([root])
            self.assertEqual(group.pending(), [])
        root.alive = True
        with (patch.object(workspace_instance, 'current_workspace', return_value=None),
              patch.object(process_close.psutil, 'process_iter', return_value=[root, old, guard, guard_child, unrelated])):
            group = process_close.ClosingProcessGroup([root])
            self.assertEqual(group.pending(), [root])

    def test_workspace_rejects_foreign_late_children(self):
        root, foreign = FakeProcess(10), FakeProcess(11, 10, 2.)
        desktop = SimpleNamespace(owns_process=lambda process: process.pid == 10)
        with (patch.object(workspace_instance, 'current_workspace', return_value=SimpleNamespace(desktop=desktop)),
              patch.object(process_close.psutil, 'process_iter', return_value=[root, foreign])):
            group = process_close.ClosingProcessGroup([root])
            self.assertEqual(group.pending(), [root])

    def run_close(self, *, stubborn=False, stop_at=None, child_at=3., grandchild_at=3.1, graceful_exit=False):
        root, child, grandchild = FakeProcess(10), FakeProcess(11, 10, 2.), FakeProcess(12, 11, 3.)
        now, processes, killed, logs = [0.], [root], [], []
        player = SimpleNamespace(stop_event=Event(), _log_event=logs.append, _status=logs.append)
        def wait(milliseconds):
            now[0] = round(now[0] + milliseconds / 1000, 6)
            # Child appears on the final grace frame; grandchild only after force.
            if now[0] >= child_at and child not in processes:
                processes.append(child)
            if now[0] >= grandchild_at and grandchild not in processes:
                processes.append(grandchild)
            if stop_at is not None and now[0] >= stop_at:
                player.stop_event.set()
        player._wait = wait
        def kill(targets, *, force=False, **options):
            killed.append((now[0], force, [target.pid for target in targets], options))
            if force or graceful_exit:
                for target in targets:
                    if not stubborn or target is not grandchild:
                        target.alive = False
            return 0, ''
        def current_process(pid):
            for process in processes:
                if process.pid == pid and process.alive:
                    return process
            raise psutil.NoSuchProcess(pid)
        with (patch.object(apps, 'close_targets', return_value=[root]),
              patch.object(apps, 'kill_targets', side_effect=kill),
              patch.object(apps.time, 'perf_counter', side_effect=lambda: now[0]),
              patch.object(workspace_instance, 'current_workspace', return_value=None),
              patch.object(process_close.psutil, 'process_iter', side_effect=lambda: list(processes)),
              patch.object(process_close.psutil, 'Process', side_effect=current_process)):
            apps.AppsMixin._execute_close_app(player, {'name': 'game.exe'})
        return now[0], killed, logs

    def test_final_grace_frame_child_and_later_orphan_grandchild_are_force_closed(self):
        elapsed, killed, logs = self.run_close()
        self.assertLessEqual(elapsed, 4.)
        forced = [pid for _, force, pids, _ in killed if force for pid in pids]
        self.assertCountEqual(forced, [10, 11, 12])
        self.assertTrue(logs[-1].startswith('已强制结束'))

    def test_residual_owned_process_raises_instead_of_reporting_success(self):
        with self.assertRaisesRegex(RuntimeError, '12'):
            self.run_close(stubborn=True)

    def test_late_launcher_after_force_can_spawn_a_battle_after_its_own_exit(self):
        elapsed, killed, logs = self.run_close(child_at=3.4, grandchild_at=3.6)
        self.assertLessEqual(elapsed, 4.)
        forced = [pid for _, force, pids, _ in killed if force for pid in pids]
        self.assertCountEqual(forced, [10, 11, 12])
        self.assertTrue(all(0 < options['timeout'] <= 1. for _, force, _, options in killed if force))

    def test_graceful_root_exit_does_not_end_the_transaction_before_a_queued_child(self):
        elapsed, killed, logs = self.run_close(child_at=.4, grandchild_at=.6, graceful_exit=True)
        self.assertLessEqual(elapsed, 4.)
        self.assertCountEqual([pid for _, _, pids, _ in killed for pid in pids], [10, 11, 12])
        self.assertTrue(logs[-1].startswith('已结束'))

    def test_stop_interrupts_the_same_close_transaction_quickly(self):
        with self.assertRaises(PlaybackStopped):
            self.run_close(stop_at=.1)
