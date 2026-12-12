"""Workflow recovery without windows, input injection, or live screenshots."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import tempfile
import threading
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.helpers.core import add_src_to_path

add_src_to_path()


class WorkflowRecoveryTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution.recovery import WorkflowHealth, watchdog_action
        self.Health = WorkflowHealth
        self.action = watchdog_action

    def test_continuous_capture_failure_requests_recovery_after_30_seconds(self):
        health = self.Health(0)
        health.capture(False, 0)
        health.heartbeat(29)
        self.assertIsNone(health.reason(29))
        health.heartbeat(30)
        self.assertIn("截图", health.reason(30))

    def test_successful_capture_resets_failure_duration(self):
        health = self.Health(0)
        health.capture(False, 0)
        health.capture(True, 29)
        health.capture(False, 30)
        health.heartbeat(59)
        self.assertIsNone(health.reason(59))

    def test_long_wait_with_worker_heartbeat_is_healthy(self):
        health = self.Health(0)
        for now in range(1, 600):
            health.heartbeat(now)
            self.assertIsNone(health.reason(now))
        self.assertIn("心跳", health.reason(660))

    def test_watchdog_requests_stop_before_terminating(self):
        state = {"phase": "running", "updated_at": 100, "worker_at": 0, "ui_at": 100}
        self.assertEqual(self.action(state, 100, None), "stop")
        self.assertEqual(self.action(state, 109, 100), "wait")
        self.assertEqual(self.action(state, 110, 100), "restart")

    def test_waiting_for_unlock_does_not_require_worker_heartbeat(self):
        state = {"phase": "waiting_screen", "updated_at": 100, "worker_at": 0, "ui_at": 100}
        self.assertEqual(self.action(state, 100, None), "wait")
        state["updated_at"] = state["ui_at"] = 161
        self.assertEqual(self.action(state, 161, None), "wait")
        self.assertEqual(self.action(state, 161, 100), "wait")

    def test_cancelled_or_finished_runs_never_restart(self):
        for phase in ("cancelled", "finished"):
            self.assertEqual(self.action({"phase": phase}, 1000, 0), "exit")

    def test_replay_progress_uses_furthest_counted_raw_row_and_completed_repeats(self):
        from macroflow.execution.recovery import workflow_replay_progress

        steps = [
            {"kind": "script", "original_repeats": 9, "repeats": 0},
            {"kind": "global_module", "original_repeats": 9, "repeats": 0},
            {"kind": "plugin", "original_repeats": 3, "repeats": 1},
            {"kind": "script", "unlimited": True, "original_repeats": 9, "repeats": 0},
            {"kind": "script", "original_repeats": 2, "repeats": -1},
            {"kind": "script", "original_repeats": True, "repeats": 0},
            None,
        ]
        self.assertEqual(workflow_replay_progress({"steps": steps}), (2, 2))
        self.assertEqual(workflow_replay_progress({"steps": steps[3:]}), (-1, 0))

    def test_replay_checkpoint_rejects_malformed_and_noncanonical_markers(self):
        from macroflow.execution.recovery import RECOVERY_REPLAY_PROGRESS_KEY, recovery_replay_checkpoint

        for invalid in (None, [], [True, 1], [0, False], [0, 0], [-1, 1], [-2, 0], [0, 1.5], "0,1"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(recovery_replay_checkpoint({RECOVERY_REPLAY_PROGRESS_KEY: invalid}))
        self.assertEqual(recovery_replay_checkpoint({RECOVERY_REPLAY_PROGRESS_KEY: [-1, 0]}), (-1, 0))
        self.assertEqual(recovery_replay_checkpoint({RECOVERY_REPLAY_PROGRESS_KEY: (2, 1)}), (2, 1))


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        from macroflow.execution.recovery import WorkflowSupervisor
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.detector = Mock()
        self.detector.thread.is_alive.return_value = True
        self.capture = Mock()
        self.ready = Mock()
        self.stop = Mock()
        self.supervisor = WorkflowSupervisor(
            Path(self.folder.name) / "state.json", ["python"],
            worker=lambda: self.worker, detector=lambda: self.detector,
            capture=self.capture, paused=lambda: False, snapshot=lambda: {"steps": []},
            stop=self.stop, ready=self.ready,
        )
        self.addCleanup(self.supervisor.stop_thread)
        self.addCleanup(self.supervisor.cancel)

    def test_supervisor_records_creation_stamp_in_initial_and_updated_snapshots(self):
        creation_stamp = 0x01DBABCD12345678
        with patch("macroflow.execution.recovery._current_process_created_at", return_value=creation_stamp), \
                patch.object(self.supervisor.thread, "start"):
            self.supervisor.start()
        initial = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.supervisor.checkpoint()
        updated = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.assertEqual(initial["owner_created_at"], creation_stamp)
        self.assertEqual(updated["owner_created_at"], creation_stamp)

    def test_checkpoint_writes_every_time_within_the_throttle_window(self):
        """一秒内连扣两行次数时，第二次 checkpoint 不能被重复写节流吞掉。"""
        steps = {"steps": [{"repeats": 2}]}
        self.supervisor.snapshot = lambda: steps
        self.supervisor.start = Mock()
        self.supervisor.checkpoint()
        stored = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["workflow"]["steps"][0]["repeats"], 2)
        steps["steps"][0]["repeats"] = 1
        self.supervisor.checkpoint()
        stored = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["workflow"]["steps"][0]["repeats"], 1)

    def test_f8_withdraws_pending_relaunch_from_watchdog(self):
        from macroflow.execution.recovery import STOP_TIMEOUT, watchdog_action

        self.supervisor.paused = Mock(return_value=False)
        with patch.object(self.supervisor.thread, 'start'):
            self.supervisor.start()
        self.assertIsNotNone(self.supervisor.request_relaunch())
        path = self.supervisor.path
        armed = json.loads(path.read_text(encoding='utf-8'))
        when_due = armed['stop_at'] + STOP_TIMEOUT
        self.assertEqual(watchdog_action(armed, when_due, None), 'restart')

        self.supervisor.paused.return_value = True
        self.supervisor.tick()
        withdrawn = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(withdrawn['phase'], 'running')
        self.assertNotIn('stop_at', withdrawn)
        self.assertEqual(watchdog_action(withdrawn, when_due, None), 'wait')
        self.assertTrue(path.with_suffix('.cancel').exists())
        self.assertFalse(self.supervisor.cancelled.is_set())
        self.assertIsNone(self.supervisor.request_relaunch())

    def test_cancelled_state_reaches_disk_even_right_after_a_tick(self):
        """tick 之后 cancel：取消是最后一次写盘机会，不能被节流吞掉。"""
        self.supervisor.start = Mock()
        self.supervisor.tick()
        self.supervisor.cancel()
        stored = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["phase"], "cancelled")

    def test_newer_ui_heartbeat_is_written_even_within_the_throttle_window(self):
        """磁盘上的 ui_at 比内存旧时，节流必须补写，独立看门狗才看得出界面还活着。"""
        self.supervisor.start = Mock()
        self.supervisor.checkpoint()
        before = json.loads(self.supervisor.path.read_text(encoding="utf-8"))["ui_at"]
        self.supervisor.ui_heartbeat()
        self.supervisor._saved_at = time.monotonic()
        self.assertGreater(self.supervisor.ui_at, before)
        self.supervisor._save()
        stored = json.loads(self.supervisor.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["ui_at"], self.supervisor.ui_at)

    def test_waits_for_both_old_threads_and_screen_before_restart(self):
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")
        self.worker.is_alive.return_value = False
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")
        self.detector.thread.is_alive.return_value = False
        self.capture.side_effect = OSError("desktop locked")
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "waiting_screen")
        self.capture.side_effect = None
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "waiting_screen")
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "ready")

    def test_private_desktop_does_not_mask_a_stale_heartbeat_or_screen_recovery(self):
        self.supervisor.capture_suspended = lambda: True
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.stop.assert_called_once_with("工作线程心跳超过 60 秒未更新")
        self.capture.assert_not_called()

        self.worker.is_alive.return_value = False
        self.detector.thread.is_alive.return_value = False
        self.capture.side_effect = OSError("input desktop changed")
        self.supervisor.tick()
        self.capture.assert_called_once_with()
        self.assertEqual(self.supervisor.phase, "waiting_screen")
        self.ready.assert_not_called()

    def test_a_stalled_heartbeat_stops_the_run_only_once(self):
        # tick 每秒都判一次心跳失联；每拍都重写诊断、再停一遍已经停止的执行，
        # 停不下来的那一轮里会一秒刷一个诊断文件。
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.supervisor.tick()
        self.supervisor.tick()
        self.assertEqual(self.stop.call_count, 1)
        self.assertFalse(self.supervisor.path.with_suffix(".diagnostic.log").read_text(encoding="utf-8") == "")
        diagnostics = self.supervisor.path.with_suffix(".diagnostic.log")
        first = diagnostics.stat().st_mtime_ns
        self.supervisor.tick()
        self.assertEqual(diagnostics.stat().st_mtime_ns, first)

    def test_ready_waits_for_the_old_thread_to_exit(self):
        # 屏幕先恢复、旧线程后退出：不能先把 phase 置成 ready，否则 ready()
        # 里「仍在运行」的判断会把重启丢掉，之后也没有第二次机会。
        self.supervisor.phase = "waiting_screen"
        self.supervisor.tick()
        self.supervisor.tick()
        self.ready.assert_not_called()
        self.assertEqual(self.supervisor.phase, "waiting_screen")
        self.worker.is_alive.return_value = False
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "ready")
        self.ready.assert_called_once()

    def test_stalled_worker_leaves_the_restart_to_the_watchdog(self):
        # 停止请求发出去很久、旧线程仍不退出：进程内等不出来，phase 必须留在
        # recovering 让看门狗进程重启，而不是掉进 waiting_screen 干等。
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")
        self.supervisor.stop_at -= 31
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")
        self.ready.assert_not_called()

    def test_cancelled_run_keeps_watching_the_screen_until_it_is_back(self):
        # 看门狗已经杀掉进程（cancelled），但屏幕还黑着：不能就这么算就绪，
        # 也不能永远不宣布——恢复的那一轮就停在 waiting_screen 里每秒看一眼。
        self.supervisor.cancel()
        self.supervisor.phase = "waiting_screen"
        self.capture.side_effect = OSError("desktop locked")
        self.supervisor.tick()
        self.supervisor.tick()
        self.ready.assert_not_called()
        self.assertEqual(self.supervisor.phase, "waiting_screen")
        self.capture.side_effect = None
        self.supervisor.tick()
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "ready")
        self.ready.assert_called_once()

    def test_successful_completion_disarms_recovery(self):
        self.supervisor.tick()
        self.worker.is_alive.return_value = False
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "finished")
        self.supervisor.request("late failure")
        self.assertEqual(self.supervisor.phase, "finished")

    def test_finishing_removes_the_snapshot_and_its_markers(self):
        # 每跑一次工作流就新建一套快照文件；正常结束时不删，日志目录会一直长。
        # 取消的那一份要留着（界面和重启流程要读），所以这里走正常结束。
        self.supervisor.start()
        for suffix in (".cancel", ".stop", ".tmp"):
            self.supervisor.path.with_suffix(suffix).write_text("x", encoding="ascii")
        self.assertTrue(self.supervisor.path.exists())
        self.supervisor.finish()
        for suffix in ("", ".cancel", ".stop", ".tmp"):
            self.assertFalse(self.supervisor.path.with_suffix(suffix).exists())

    def test_supervisor_can_be_armed_before_worker_starts(self):
        self.worker.is_alive.return_value = False
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "running")
        self.worker.is_alive.return_value = True
        self.supervisor.tick()
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")


class RecoveryFinishTests(unittest.TestCase):
    """结束一次执行时不能把已进入 recovering 的看门狗留在重启判定里。"""

    def setUp(self):
        from macroflow.execution.recovery import WorkflowSupervisor
        from macroflow.services.recovery import RecoveryService
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.worker = Mock()
        self.worker.is_alive.return_value = True
        self.supervisor = WorkflowSupervisor(
            Path(self.folder.name) / "state.json", ["python"],
            worker=lambda: self.worker, detector=lambda: None,
            capture=lambda: None, paused=lambda: False, snapshot=lambda: {"steps": []},
            stop=lambda reason: None, ready=lambda monitor: None,
        )
        self.service = RecoveryService(
            Mock(_thread=None, paused=False), command=lambda: ["python"], restart=lambda: True,
        )
        self.service._supervisor = self.supervisor
        self.path = self.supervisor.path

    def test_manual_end_while_recovering_cancels_the_watchdog(self):
        # 看门狗已经写下停止标记、正在等旧线程退出时，用户按 F12 结束：
        # 只把 running 改成 finished 是不够的，快照仍是 recovering 且带 10 秒
        # 前的 stop_at，看门狗到点就会连进程一起杀掉重拉。
        self.supervisor.health.worker_at -= 61
        self.supervisor.tick()
        self.assertEqual(self.supervisor.phase, "recovering")
        self.service.finish()
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(state["phase"], "cancelled")
        self.assertTrue(self.path.with_suffix(".cancel").exists())
        from macroflow.execution.recovery import watchdog_action
        self.assertEqual(watchdog_action(state, time.monotonic() + 60, None), "exit")

    def test_rearming_drops_the_previous_snapshot(self):
        # 上一轮的快照没走到 finish（进程内异常、界面接管失败）就留在日志目录，
        # 每跑一次工作流长一份。重新 arm 时必须收拾掉。
        self.supervisor.start()
        old = self.path
        self.assertTrue(old.exists())
        self.service.arm(Mock(to_dict=lambda: {"steps": []}))
        self.assertFalse(old.exists())
        self.assertTrue(self.service._supervisor.path.exists())

    def test_normal_completion_still_marks_the_run_finished(self):
        self.supervisor.tick()
        self.worker.is_alive.return_value = False
        self.service.finish()
        self.assertEqual(self.supervisor.phase, "finished")
        self.assertFalse(self.path.with_suffix(".cancel").exists())

    def test_explicit_relaunch_falls_back_when_watchdog_exits(self):
        from macroflow.core.models import Workflow
        from macroflow.execution.recovery import RELAUNCH_TIMEOUT, STOP_TIMEOUT, watchdog_action

        workflow = Workflow(steps=[{"kind": "script", "original_repeats": 1, "repeats": 1}])
        stopped = Mock()
        stopped.is_set.return_value = False
        stopped.wait.return_value = False
        self.service.playback.player.stop_event = stopped
        self.service.playback._thread = threading.current_thread()
        self.service.playback._adventure_plugin = None
        watchdog = Mock()
        self.service.spawn = Mock(return_value=watchdog)
        with patch('macroflow.services.recovery.storage.BASE_DIR', self.folder.name):
            self.assertTrue(self.service.arm(workflow, replay_checkpoint=(-1, 0), reset_replay_checkpoint=True))
        self.addCleanup(self.service.cancel)
        path = self.service._supervisor.path

        def poll():
            state = json.loads(path.read_text(encoding='utf-8'))
            if state['phase'] == 'running':
                return None
            self.assertEqual(state['phase'], 'relaunching')
            self.assertEqual(watchdog_action(state, state['stop_at'] + STOP_TIMEOUT - .1, None), 'wait')
            self.assertEqual(watchdog_action(state, state['stop_at'] + STOP_TIMEOUT, None), 'restart')
            self.assertEqual(watchdog_action(state, state['stop_at'] + RELAUNCH_TIMEOUT, None), 'exit')
            return 1

        watchdog.poll.side_effect = poll
        self.service.relaunch_after_adventure_attach_failure(workflow, '连续挂接失败')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['phase'], 'running')
        self.assertEqual(self.service.phase, 'running')

    def test_explicit_relaunch_expires_or_falls_back_when_the_snapshot_cannot_be_written(self):
        from macroflow.core.models import Workflow

        workflow = Workflow(steps=[{"kind": "script"}])
        stopped = self.service.playback.player.stop_event
        stopped.is_set.return_value = stopped.wait.return_value = False
        self.service.playback._thread = threading.current_thread()
        self.service.playback._adventure_plugin = None
        watchdog = Mock(poll=lambda: None)
        self.service.spawn = Mock(return_value=watchdog)
        with patch('macroflow.services.recovery.storage.BASE_DIR', self.folder.name):
            self.assertTrue(self.service.arm(workflow))
        self.addCleanup(self.service.cancel)
        path = self.service._supervisor.path

        with patch('macroflow.execution.recovery.write_json', side_effect=OSError('read-only')):
            self.service.relaunch_after_adventure_attach_failure(workflow, '连续挂接失败')
        self.assertEqual(self.service.phase, 'running')
        stopped.wait.assert_not_called()

        with patch('macroflow.services.recovery.RELAUNCH_TIMEOUT', 0):
            self.service.relaunch_after_adventure_attach_failure(workflow, '连续挂接失败')
        stopped.wait.assert_called_once_with(.1)
        self.assertEqual(self.service.phase, 'running')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['phase'], 'running')

    def test_explicit_relaunch_records_f12_cancellation_before_returning(self):
        from macroflow.core.models import Workflow
        from macroflow.execution.player import PlaybackStopped

        workflow = Workflow(steps=[{"kind": "script"}])
        self.service.playback.player.stop_event.is_set.return_value = False
        self.service.playback.player.stop_event.wait.return_value = True
        self.service.playback._thread = threading.current_thread()
        self.service.playback._adventure_plugin = None
        self.service.spawn = Mock(return_value=Mock(poll=lambda: None))
        with patch('macroflow.services.recovery.storage.BASE_DIR', self.folder.name):
            self.assertTrue(self.service.arm(workflow))
        self.addCleanup(self.service.cancel)
        path = self.service._supervisor.path
        with self.assertRaises(PlaybackStopped):
            self.service.relaunch_after_adventure_attach_failure(workflow, '连续挂接失败')
        self.assertTrue(path.with_suffix('.cancel').exists())
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['phase'], 'cancelled')


class RecoveryIntegrationTests(unittest.TestCase):
    def _make_packaged_runner(self):
        from macroflow.ui.app.runner import MacroFlowRunner
        from tests.helpers.core import FakeVar

        app = MacroFlowRunner.__new__(MacroFlowRunner)
        app.worker = None
        app.exiting = False
        app.player = Mock()
        app.workflow_name_var = FakeVar()
        app.workflow_test_mode_var = FakeVar(False)
        app._ui = lambda callback, *args: callback(*args)
        for method in ("rebuild_workflow_tree", "_persist_workflow_draft", "_log", "_set_status",
                       "_pulse_workflow_recovery", "_clear_global_guards", "_clear_global_detect_cooldowns"):
            setattr(app, method, Mock())
        return app

    def test_player_updates_heartbeat_during_a_long_pause(self):
        from macroflow.execution.player import MacroPlayer
        beats = []
        player = MacroPlayer()
        player.on_heartbeat = lambda: beats.append(True)
        player.pause()
        thread = threading.Thread(target=player.wait_while_paused)
        thread.start()
        threading.Event().wait(0.25)
        player.resume()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(len(beats), 2)

    def test_manual_stop_cancels_pending_recovery_first(self):
        from macroflow.ui.app.main import MacroFlowApp
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._cancel_workflow_recovery = Mock()
        app.recorder = Mock(running=False)
        app.workflow_stop = threading.Event()
        app.player = Mock()
        app.hotkey_player = None
        for method in ("_refresh_execution_pause_controls", "_clear_global_detect_cooldowns",
                       "_clear_global_guards", "_leave_focus_mode", "_finish_execution_visibility",
                       "_set_status", "_log", "_sound"):
            setattr(app, method, Mock())
        app.worker = None
        app.stop_all()
        app._cancel_workflow_recovery.assert_called_once()
        self.assertTrue(app.workflow_stop.is_set())

    def test_queued_restart_cannot_revive_a_cancelled_workflow(self):
        from macroflow.ui.app.main import MacroFlowApp
        app = MacroFlowApp.__new__(MacroFlowApp)
        recovery = Mock()
        recovery.cancelled = threading.Event()
        recovery.cancelled.set()
        app._workflow_recovery = recovery
        app.run_workflow = Mock()
        app._restart_recovered_workflow(recovery)
        app.run_workflow.assert_not_called()

    def test_restart_restores_counts_and_skips_initial_schedule(self):
        from macroflow.ui.app.main import MacroFlowApp
        from macroflow.core.models import Workflow
        from macroflow.execution.recovery import WorkflowSupervisor
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.workflow = Workflow(steps=[{"repeats": 0, "original_repeats": 2},
                                      {"repeats": 3, "original_repeats": 5}])
        app.player = Mock()
        app._clear_global_guards = Mock()
        app.rebuild_workflow_tree = Mock()
        app._persist_workflow_draft = Mock()
        app.worker = None
        app.exiting = False
        app._clear_global_detect_cooldowns = lambda: None
        app._log = lambda text: None
        runs = []
        app.run_workflow = lambda **options: runs.append((app._automatic_restarting, options))
        with tempfile.TemporaryDirectory() as folder:
            recovery = WorkflowSupervisor(
                Path(folder) / "state.json", ["python"], worker=lambda: None,
                detector=lambda: None, capture=lambda: None, paused=lambda: False,
                snapshot=app.workflow.to_dict, stop=lambda reason: None, ready=lambda monitor: None,
            )
            app._workflow_recovery = recovery
            app._restart_recovered_workflow(recovery)
        self.assertEqual(runs, [(True, {"suppress_start_sound": True})])
        self.assertEqual([step["repeats"] for step in app.workflow.steps], [2, 5])
        app.player.reset_workflow_runtime.assert_called_once()
        self.assertTrue(recovery.cancelled.is_set())

    def test_f12_during_restart_preparation_prevents_new_run(self):
        from macroflow.core.models import Workflow
        from macroflow.ui.app.main import MacroFlowApp
        from macroflow.execution.recovery import WorkflowSupervisor
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.worker = None
        app.exiting = False
        app.workflow = Workflow()
        app.player = Mock()
        app._clear_global_guards = Mock()
        app.rebuild_workflow_tree = Mock()
        app._persist_workflow_draft = Mock()
        app._clear_global_detect_cooldowns = lambda: None
        app._log = lambda text: app._cancel_workflow_recovery()
        app.run_workflow = Mock()
        with tempfile.TemporaryDirectory() as folder:
            recovery = WorkflowSupervisor(
                Path(folder) / "state.json", ["python"], worker=lambda: None,
                detector=lambda: None, capture=lambda: None, paused=lambda: False,
                snapshot=lambda: {}, stop=lambda reason: None, ready=lambda monitor: None,
            )
            app._workflow_recovery = recovery
            app._restart_recovered_workflow(recovery)
        app.run_workflow.assert_not_called()

    def test_tray_quit_cancels_without_waiting_for_ui(self):
        from macroflow.ui.app.main import MacroFlowApp
        app = MacroFlowApp.__new__(MacroFlowApp)
        app._ui = lambda *args: None  # simulate an unresponsive Tk queue
        recovery = Mock()
        app._workflow_recovery = recovery
        app._tray_exit()
        recovery.cancel.assert_called_once()

    def test_f12_during_startup_restore_prevents_arming(self):
        from macroflow.ui.app.main import MacroFlowApp
        from tests.helpers.core import FakeVar
        app = MacroFlowApp.__new__(MacroFlowApp)
        app.workflow_name_var = FakeVar()
        app.workflow_test_mode_var = FakeVar(False)
        app.rebuild_workflow_tree = lambda: None
        app._persist_workflow_draft = app._cancel_workflow_recovery
        app._log = lambda text: None
        app._arm_workflow_recovery = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "resume.json"
            path.write_text(json.dumps({"name": "w", "steps": []}), encoding="utf-8")
            app._restore_recovery_workflow(path)
            self.assertTrue(path.exists())
        self.assertEqual(app._recovery_cancel_generation, 1)
        app._arm_workflow_recovery.assert_not_called()

    def test_packaged_runner_adopts_manual_only_document_without_arming(self):
        from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY

        app = self._make_packaged_runner()
        app._arm_workflow_recovery = Mock()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "resume.json"
            path.write_text(json.dumps({
                "name": "recover me",
                "steps": [{"kind": "script", "original_repeats": 3, "repeats": 2}],
                RECOVERY_MANUAL_ONLY_KEY: True, RECOVERY_REPLAY_PROGRESS_KEY: [0, 1],
            }), encoding="utf-8")
            app._restore_recovery_workflow(path)
            self.assertFalse(path.exists())
        self.assertEqual(app.workflow.name, "recover me")
        self.assertEqual(app.workflow.steps[0]["repeats"], 2)
        app._persist_workflow_draft.assert_called_once()
        app._arm_workflow_recovery.assert_not_called()
        self.assertIn("手动运行", app._log.call_args.args[0])

    def test_packaged_runner_keeps_checkpoint_across_automatic_rearm(self):
        from macroflow.execution.recovery import RECOVERY_REPLAY_PROGRESS_KEY, WorkflowSupervisor

        app = self._make_packaged_runner()
        app.run_workflow = Mock(side_effect=lambda **_kwargs: app._arm_workflow_recovery())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "resume.json"
            app.session_log_path = path.with_name("session.log")
            path.write_text(json.dumps({
                "steps": [{"kind": "script", "original_repeats": 3, "repeats": 2}],
                RECOVERY_REPLAY_PROGRESS_KEY: [0, 1],
            }), encoding="utf-8")
            with patch.object(WorkflowSupervisor, "start", WorkflowSupervisor.checkpoint), \
                    patch("macroflow.ui.app.recovery.spawn_new_instance"):
                app._restore_recovery_workflow(path)
                waiting = app._workflow_recovery
                waiting_payload = json.loads(waiting.path.read_text(encoding="utf-8"))["workflow"]
                self.assertEqual(waiting_payload[RECOVERY_REPLAY_PROGRESS_KEY], [0, 1])
                waiting.ready(waiting)
                rearmed = app._workflow_recovery
                rearmed_payload = json.loads(rearmed.path.read_text(encoding="utf-8"))["workflow"]
                self.assertEqual(rearmed_payload[RECOVERY_REPLAY_PROGRESS_KEY], [0, 1])
                self.assertEqual(rearmed_payload["steps"][0]["repeats"], 3)
                rearmed.ready(rearmed)
                self.assertTrue(rearmed.cancelled.is_set())
                app.run_workflow.assert_called_once_with(suppress_start_sound=True)
                self.assertIn("未见进展", app._log.call_args.args[0])

                app._cancel_workflow_recovery()
                app._arm_workflow_recovery()
                manual_payload = json.loads(app._workflow_recovery.path.read_text(encoding="utf-8"))["workflow"]
                self.assertNotIn(RECOVERY_REPLAY_PROGRESS_KEY, manual_payload)


@unittest.skipUnless(sys.platform == "win32", "Windows process-handle watchdog")
class HeadlessWatchdogTests(unittest.TestCase):
    """Use only background Python helpers, never launch the software UI."""

    owner_created_at = 0x01DBABCD12345678

    def _watchdog_kernel(self, created_at=None):
        if created_at is None:
            created_at = self.owner_created_at
        kernel = Mock()
        kernel.OpenProcess.return_value = 1

        def get_process_times(_handle, created, *_times):
            created._obj.dwHighDateTime = created_at >> 32
            created._obj.dwLowDateTime = created_at & 0xFFFFFFFF
            return True

        kernel.GetProcessTimes.side_effect = get_process_times
        return kernel

    def _target_created_at(self, target):
        from macroflow.execution.recovery import _process_created_at

        return _process_created_at(ctypes.WinDLL("kernel32", use_last_error=True), int(target._handle))

    def test_current_process_stamp_matches_independently_opened_windows_handle(self):
        from macroflow.execution.recovery import _current_process_created_at, _process_created_at

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x1000, False, os.getpid())
        self.assertTrue(handle)
        try:
            self.assertEqual(_current_process_created_at(), _process_created_at(kernel, handle))
        finally:
            kernel.CloseHandle(handle)

    def test_watchdog_reopens_document_without_autorun_after_same_progress_recurs(self):
        from macroflow.execution.recovery import (
            RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, run_watchdog, write_json,
        )

        guard_options = {"include_global_modules": False, "include_script_globals": True}
        workflow = {"steps": [{"kind": "script", "original_repeats": 3, "repeats": 3}],
                    "_macroflow_recovery_options": guard_options}
        with tempfile.TemporaryDirectory() as folder:
            for index, (remaining, checkpoint, manual_only) in enumerate([
                    (3, [-1, 0], False), (2, [0, 1], False), (2, [0, 1], True)]):
                path = Path(folder) / f"state-{index}.json"
                now = time.monotonic()
                workflow["steps"][0]["repeats"] = remaining
                write_json(path, {"phase": "recovering", "stop_at": now - 11,
                                  "updated_at": now, "worker_at": now, "ui_at": now,
                                  "owner_created_at": self.owner_created_at,
                                  "workflow": workflow, "command": ["python"]})
                kernel = self._watchdog_kernel()
                kernel.WaitForSingleObject.side_effect = [258, 258, 0]
                with patch("ctypes.WinDLL", return_value=kernel), patch("time.sleep"), \
                        patch("subprocess.Popen") as launch:
                    run_watchdog(path, 123)
                kernel.TerminateProcess.assert_called_once_with(1, 1)
                self.assertEqual(launch.call_count, 1)
                payload = path.with_suffix(".resume.json")
                self.assertEqual(launch.call_args.args[0], ["python", "--recover-workflow", str(payload)])
                workflow = json.loads(payload.read_text(encoding="utf-8"))
                self.assertEqual(workflow[RECOVERY_REPLAY_PROGRESS_KEY], checkpoint)
                self.assertIs(workflow[RECOVERY_MANUAL_ONLY_KEY], manual_only)
                self.assertEqual(workflow["_macroflow_recovery_options"], guard_options)
            self.assertIn("未见进展", path.with_suffix(".watchdog.log").read_text(encoding="utf-8"))

    def test_explicit_relaunch_autoruns_with_the_same_progress(self):
        from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, run_watchdog, write_json

        checkpoint = [0, 1]
        workflow = {'steps': [{'kind': 'script', 'original_repeats': 3, 'repeats': 2}],
                    RECOVERY_REPLAY_PROGRESS_KEY: checkpoint}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.json'
            now = time.monotonic()
            write_json(path, {'phase': 'relaunching', 'stop_at': now - 11,
                              'updated_at': now, 'worker_at': now, 'ui_at': now,
                              'owner_created_at': self.owner_created_at,
                              'workflow': workflow, 'command': ['python']})
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]
            def terminate(*_args):
                path.unlink()  # The explicit payload survives a lost final snapshot.
                return True

            kernel.TerminateProcess.side_effect = terminate
            with patch('ctypes.WinDLL', return_value=kernel), patch('time.sleep'), \
                    patch('subprocess.Popen') as launch:
                run_watchdog(path, 123)
            kernel.TerminateProcess.assert_called_once_with(1, 1)
            payload = path.with_suffix('.resume.json')
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0], ['python', '--recover-workflow', str(payload)])
            recovered = json.loads(payload.read_text(encoding='utf-8'))
            self.assertFalse(recovered[RECOVERY_MANUAL_ONLY_KEY])
            self.assertEqual(recovered[RECOVERY_REPLAY_PROGRESS_KEY], checkpoint)

    def test_explicit_relaunch_requires_staged_resume_before_terminating_the_owner(self):
        from macroflow.execution.recovery import run_watchdog, write_json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.json'
            now = time.monotonic()
            write_json(path, {'phase': 'relaunching', 'stop_at': now - 11,
                              'updated_at': now, 'worker_at': now, 'ui_at': now,
                              'owner_created_at': self.owner_created_at,
                              'workflow': {}, 'command': ['python']})
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.return_value = 258
            with patch('ctypes.WinDLL', return_value=kernel), patch('time.sleep'), \
                    patch('macroflow.execution.recovery.write_json', side_effect=OSError('read-only')), \
                    patch('subprocess.Popen') as launch:
                run_watchdog(path, 123)
            kernel.TerminateProcess.assert_not_called()
            launch.assert_not_called()

    def test_f8_after_resume_staging_leaves_owner_alive(self):
        from macroflow.execution import recovery

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.json'
            paused = Mock(return_value=False)
            worker = Mock()
            worker.is_alive.return_value = True
            supervisor = recovery.WorkflowSupervisor(
                path, ['python'], worker=lambda: worker, detector=lambda: None,
                capture=lambda: None, paused=paused, snapshot=lambda: {'steps': []},
                stop=Mock(), ready=Mock(),
            )
            with patch.object(recovery, '_current_process_created_at', return_value=self.owner_created_at), \
                    patch.object(supervisor.thread, 'start'):
                supervisor.start()
            requested_at = supervisor.request_relaunch()
            resume = path.with_suffix('.resume.json')
            kernel = self._watchdog_kernel()

            def check_owner(*_args):
                if kernel.WaitForSingleObject.call_count == 2:
                    self.assertTrue(resume.exists())
                    paused.return_value = True
                    supervisor.pause_relaunch()
                return 258

            kernel.WaitForSingleObject.side_effect = check_owner
            with patch('ctypes.WinDLL', return_value=kernel), patch('time.sleep'), \
                    patch('time.monotonic', return_value=requested_at + recovery.STOP_TIMEOUT), \
                    patch('subprocess.Popen') as launch:
                recovery.run_watchdog(path, 123)
            kernel.TerminateProcess.assert_not_called()
            launch.assert_not_called()
            self.assertFalse(resume.exists())
            self.assertEqual(supervisor.phase, 'running')

    def test_explicit_relaunch_keeps_staged_resume_if_launch_fails_after_exit(self):
        from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, run_watchdog, write_json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'state.json'
            now = time.monotonic()
            write_json(path, {'phase': 'relaunching', 'stop_at': now - 11,
                              'updated_at': now, 'worker_at': now, 'ui_at': now,
                              'owner_created_at': self.owner_created_at,
                              'workflow': {'steps': [{'kind': 'script'}]}, 'command': ['python']})
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]
            with patch('ctypes.WinDLL', return_value=kernel), patch('time.sleep'), \
                    patch('subprocess.Popen', side_effect=OSError('could not start')):
                with self.assertRaisesRegex(OSError, 'could not start'):
                    run_watchdog(path, 123)
            recovered = json.loads(path.with_suffix('.resume.json').read_text(encoding='utf-8'))
            self.assertFalse(recovered[RECOVERY_MANUAL_ONLY_KEY])
            self.assertEqual(recovered['steps'], [{'kind': 'script'}])

    def test_reused_pid_never_terminates_or_relaunches(self):
        from macroflow.execution.recovery import run_watchdog, write_json

        for replacement_alive in (True, False):
            with self.subTest(replacement_alive=replacement_alive), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "state.json"
                now = time.monotonic()
                write_json(path, {"phase": "recovering", "stop_at": now - 11,
                                  "updated_at": now, "worker_at": now, "ui_at": now,
                                  "owner_created_at": self.owner_created_at,
                                  "workflow": {}, "command": ["python"]})
                kernel = self._watchdog_kernel(self.owner_created_at + 1)
                kernel.WaitForSingleObject.side_effect = [258, 258, 0] if replacement_alive else [0, 0]
                with patch("ctypes.WinDLL", return_value=kernel), patch("time.sleep"), \
                        patch("subprocess.Popen") as launch:
                    run_watchdog(path, 123)
                kernel.CloseHandle.assert_called_once_with(1)
                kernel.TerminateProcess.assert_not_called()
                self.assertEqual(launch.call_count, 0)
                self.assertFalse(path.with_suffix(".resume.json").exists())

    def test_unknown_process_creation_time_never_terminates_or_relaunches(self):
        from macroflow.execution.recovery import run_watchdog, write_json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            now = time.monotonic()
            write_json(path, {"phase": "recovering", "stop_at": now - 11,
                              "updated_at": now, "worker_at": now, "ui_at": now,
                              "owner_created_at": self.owner_created_at,
                              "workflow": {}, "command": ["python"]})
            kernel = self._watchdog_kernel()
            kernel.GetProcessTimes.side_effect = None
            kernel.GetProcessTimes.return_value = False
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]
            with patch("ctypes.WinDLL", return_value=kernel), patch("time.sleep"), \
                    patch("subprocess.Popen") as launch:
                run_watchdog(path, 123)
            kernel.CloseHandle.assert_called_once_with(1)
            kernel.TerminateProcess.assert_not_called()
            self.assertEqual(launch.call_count, 0)

    def test_failed_resume_write_does_not_relaunch(self):
        """resume 文件写不出来就没有可恢复的作业：不能把软件拉起来空等。"""
        from macroflow.execution import recovery as module
        entry = Path(__file__).resolve().parents[1] / "src/macroflow/ui/app/__main__.py"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            marker = Path(folder) / "relaunched.txt"
            target = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                now = time.monotonic()
                module.write_json(path, {
                    "phase": "recovering", "stop_at": now - 11,
                    "updated_at": now, "worker_at": now, "ui_at": now,
                    "owner_created_at": self._target_created_at(target),
                    "workflow": {"name": "recover", "steps": []},
                    "command": [sys.executable, "-c",
                                f"open({str(marker)!r},'w').close()"],
                })
                # 让 resume 写不出来：同名的 .resume.json 是个目录。
                path.with_suffix(".resume.json").mkdir()
                watcher = subprocess.run(
                    [sys.executable, str(entry), "--watchdog", str(path), str(target.pid)],
                    capture_output=True, timeout=10,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertIsNotNone(target.poll())
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(marker.exists())
                self.assertEqual(watcher.returncode, 0,
                                 watcher.stderr.decode(errors="replace"))
            finally:
                if target.poll() is None:
                    target.terminate()
                target.wait(timeout=5)

    def test_stuck_helper_exits_before_recovery_payload_is_launched(self):
        from macroflow.execution.recovery import RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, write_json
        entry = Path(__file__).resolve().parents[1] / "src/macroflow/ui/app/__main__.py"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            result = Path(folder) / "result.json"
            target = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                writer = (
                    "import json,sys; from pathlib import Path; "
                    "from macroflow.execution.recovery import write_json; "
                    "payload=json.loads(Path(sys.argv[-1]).read_text(encoding='utf-8')); "
                    "write_json(Path(sys.argv[1]),payload)"
                )
                workflow = {"name": "recover", "steps": [{"repeats": 3}]}
                now = time.monotonic()
                write_json(path, {
                    "phase": "recovering", "stop_at": now - 11,
                    "updated_at": now, "worker_at": now, "ui_at": now,
                    "owner_created_at": self._target_created_at(target),
                    "workflow": workflow,
                    "command": [sys.executable, "-c", writer, str(result)],
                })
                watcher = subprocess.run(
                    [sys.executable, str(entry), "--watchdog", str(path), str(target.pid)],
                    capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(watcher.returncode, 0, watcher.stderr.decode(errors="replace"))
                self.assertIsNotNone(target.poll())
                deadline = time.monotonic() + 5
                while not result.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(json.loads(result.read_text()), {
                    **workflow, RECOVERY_REPLAY_PROGRESS_KEY: [-1, 0], RECOVERY_MANUAL_ONLY_KEY: False,
                })
            finally:
                if target.poll() is None:
                    target.terminate()
                target.wait(timeout=5)

    def test_cancelled_watchdog_does_not_terminate_its_target(self):
        from macroflow.execution.recovery import write_json
        entry = Path(__file__).resolve().parents[1] / "src/macroflow/ui/app/__main__.py"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            target = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                write_json(path, {"phase": "cancelled", "owner_created_at": self._target_created_at(target)})
                watcher = subprocess.run(
                    [sys.executable, str(entry), "--watchdog", str(path), str(target.pid)],
                    capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(watcher.returncode, 0, watcher.stderr.decode(errors="replace"))
                self.assertIsNone(target.poll())
            finally:
                target.terminate()
                target.wait(timeout=5)

    def test_vanished_snapshot_does_not_kill_or_relaunch(self):
        # 正常结束时快照会被收拾掉；看门狗此刻读到「文件不存在」只说明作业已
        # 收尾，不能把它当重启信号去杀进程、拉起新实例。
        from macroflow.execution.recovery import run_watchdog, write_json
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            now = time.monotonic()
            write_json(path, {"phase": "recovering", "stop_at": now - 11,
                              "updated_at": now, "worker_at": now, "ui_at": now,
                              "owner_created_at": self.owner_created_at,
                              "workflow": {}, "command": ["python"]})
            kernel = self._watchdog_kernel()
            # 目标活着（258）→ 终止 → 进程退出（0）；快照在终止那一刻消失。
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]

            def drop_snapshot(*_args):
                path.unlink()
                return True
            kernel.TerminateProcess.side_effect = drop_snapshot
            with patch("ctypes.WinDLL", return_value=kernel), \
                    patch("time.sleep"), patch("subprocess.Popen") as launch:
                run_watchdog(path, 123)
            launch.assert_not_called()
            self.assertFalse(path.with_suffix(".resume.json").exists())

    def test_fresh_recovery_state_prevents_unnecessary_process_restart(self):
        from macroflow.execution.recovery import run_watchdog

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            now = time.monotonic()
            clocks = {"updated_at": now, "worker_at": now, "ui_at": now,
                      "owner_created_at": self.owner_created_at}
            states = [dict(clocks, phase="recovering", stop_at=now - 11),
                      dict(clocks, phase="ready"), dict(clocks, phase="finished")]
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]
            with patch("ctypes.WinDLL", return_value=kernel), patch("time.sleep"), \
                    patch.object(Path, "read_text", side_effect=map(json.dumps, states)), \
                    patch("subprocess.Popen") as launch:
                run_watchdog(path, 123)

            kernel.TerminateProcess.assert_not_called()
            launch.assert_not_called()

    def test_one_unreadable_snapshot_does_not_disarm_the_watchdog(self):
        # write_json 是 .tmp + replace：看门狗正好在 replace 那一瞬间读，会撞上
        # OSError。旧实现把这一次失败当「作业已收尾」直接退场，此后进程被锁屏
        # 卡死就没有人重启了。要连读不到 3 次才算收尾。
        from macroflow.execution.recovery import (
            RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, run_watchdog, write_json,
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            now = time.monotonic()
            workflow = {"steps": [], "_macroflow_recovery_options": {"include_global_modules": False}}
            write_json(path, {"phase": "running", "updated_at": now,
                              "worker_at": now, "ui_at": now,
                              "owner_created_at": self.owner_created_at,
                              "workflow": workflow, "command": ["python"]})
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.return_value = 0
            reads = {"count": 0}
            real_read_text = Path.read_text
            def read_text(self_path, *args, **kwargs):
                if self_path == path:
                    reads["count"] += 1
                    if reads["count"] == 1:
                        raise OSError("replace in progress")
                return real_read_text(self_path, *args, **kwargs)

            with patch("ctypes.WinDLL", return_value=kernel), \
                    patch("time.sleep"), patch("subprocess.Popen") as launch, \
                    patch.object(Path, "read_text", read_text):
                run_watchdog(path, 123)
            # 第一次读失败被容忍，第二次读到了 running + 进程已退出 → 该重启。
            launch.assert_called_once()
            self.assertEqual(json.loads(path.with_suffix(".resume.json").read_text(encoding="utf-8")), {
                **workflow, RECOVERY_REPLAY_PROGRESS_KEY: [-1, 0], RECOVERY_MANUAL_ONLY_KEY: False,
            })

    def test_cancel_during_termination_prevents_late_launch(self):
        from macroflow.execution.recovery import run_watchdog, write_json
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            now = time.monotonic()
            write_json(path, {"phase": "recovering", "stop_at": now - 11,
                              "updated_at": now, "worker_at": now, "ui_at": now,
                              "owner_created_at": self.owner_created_at,
                              "workflow": {}, "command": ["python"]})
            kernel = self._watchdog_kernel()
            kernel.WaitForSingleObject.side_effect = [258, 258, 0]
            def cancel_during_terminate(*args):
                path.with_suffix(".cancel").touch()
                return True
            kernel.TerminateProcess.side_effect = cancel_during_terminate
            with patch("ctypes.WinDLL", return_value=kernel), \
                    patch("time.sleep"), patch("subprocess.Popen") as launch:
                run_watchdog(path, 123)
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
