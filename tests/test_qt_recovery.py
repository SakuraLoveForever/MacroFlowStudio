"""Pure background tests for the workflow recovery service (no UI windows)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macroflow.core.models import Workflow
from macroflow.services.recovery import RecoveryService


class _Player:
    def __init__(self) -> None:
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class _Playback:
    def __init__(self) -> None:
        self._thread = None
        self.paused = False
        self.player = _Player()
        self.last_no_focus_blocked = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


class RecoveryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.playback = _Playback()
        self.restarts = []
        self.restart_reasons = []
        self.logs = []
        self.statuses = []
        self.spawned = []
        self.service = RecoveryService(
            self.playback,
            command=lambda: ["python", "qt-main"],
            restart=self._restart,
            log=self.logs.append,
            status=self.statuses.append,
            spawn=self.spawned.append,
            capture=lambda: object(),
            detector=lambda: None,
        )
        self.patcher = mock.patch("macroflow.services.recovery.storage.BASE_DIR", self.base)
        self.patcher.start()

    def _restart(self, workflow: Workflow, reason: str) -> bool:
        self.restarts.append(workflow.name)
        self.restart_reasons.append(reason)
        return True

    def tearDown(self) -> None:
        self.service.cancel()
        self.patcher.stop()
        self.tmp.cleanup()

    def test_arm_writes_snapshot_and_spawns_one_watchdog(self) -> None:
        workflow = Workflow(name="恢复测试")
        self.assertTrue(self.service.arm(workflow))
        self.assertTrue(self.service.armed)
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.spawned[0][-3], "--watchdog")
        self.assertEqual(self.spawned[0][1], "qt-main")
        state_files = list((self.base / "logs").rglob("workflow_recovery_*.json"))
        self.assertEqual(len(state_files), 1)
        self.assertIn("恢复测试", state_files[0].read_text(encoding="utf-8"))

    def test_paused_worker_skips_capture_but_keeps_heartbeat_watch(self) -> None:
        from macroflow.execution import recovery

        clock = [100.0]
        self.playback.paused = True
        self.playback._thread = mock.Mock()
        self.playback._thread.is_alive.return_value = True
        capture = mock.Mock(side_effect=OSError("locked desktop"))
        self.service.capture_screen = capture
        with mock.patch.object(recovery.WorkflowSupervisor, "start"), \
                mock.patch.object(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            self.assertTrue(self.service.arm(Workflow()))
            supervisor = self.service._supervisor
            with mock.patch.object(supervisor, "dump_stacks"):
                for seconds in (0.0, recovery.CAPTURE_TIMEOUT + 1.0):
                    clock[0] += seconds
                    supervisor.heartbeat()
                    supervisor.tick()
                self.assertEqual(supervisor.phase, "running")
                capture.assert_not_called()

                # Resuming restores capture for active execution.
                self.playback.paused = False
                supervisor.tick()
                capture.assert_called_once_with()

                # A paused worker that stops sending heartbeats still needs recovery.
                self.playback.paused = True
                clock[0] += recovery.HEARTBEAT_TIMEOUT + 1.0
                supervisor.tick()
                self.assertEqual(supervisor.phase, "recovering")
                self.assertTrue(self.playback.player.stopped)

    def test_displayed_private_desktop_resets_the_running_capture_timeout(self) -> None:
        from macroflow.execution import recovery

        clock = [100.0]
        desktop = SimpleNamespace(visible=False)
        self.playback._thread = mock.Mock()
        self.playback._thread.is_alive.return_value = True
        capture = mock.Mock(side_effect=OSError("input desktop changed"))
        self.service.capture_screen = capture
        self.service.capture_suspended = lambda: desktop.visible

        with mock.patch.object(recovery.WorkflowSupervisor, "start"), \
                mock.patch.object(recovery, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            self.assertTrue(self.service.arm(Workflow()))
            supervisor = self.service._supervisor
            with mock.patch.object(supervisor, "dump_stacks"):
                supervisor.tick()
                capture.assert_called_once_with()
                desktop.visible = True
                clock[0] += 1.0
                supervisor.tick()
                clock[0] += recovery.CAPTURE_TIMEOUT + 1.0
                supervisor.heartbeat()
                supervisor.tick()
                self.assertEqual(supervisor.phase, "running")
                capture.assert_called_once_with()

                desktop.visible = False
                supervisor.tick()
                self.assertEqual(capture.call_count, 2)
                clock[0] += recovery.CAPTURE_TIMEOUT - 1.0
                supervisor.heartbeat()
                supervisor.tick()
                self.assertFalse(self.playback.player.stopped)
                clock[0] += 1.0
                supervisor.tick()
                self.assertTrue(self.playback.player.stopped)
                self.assertIn("屏幕截图连续 30 秒失败", self.logs[-1])

    def test_snapshot_keeps_only_frozen_workflow_guard_options(self) -> None:
        options = {"include_global_modules": False, "include_script_globals": True, "start_index": 2}
        workflow = Workflow(name="恢复设置")
        self.assertTrue(self.service.arm(workflow, run_options=options))
        options["include_global_modules"] = True
        supervisor = self.service._supervisor
        supervisor.checkpoint()
        snapshot = json.loads(supervisor.path.read_text(encoding="utf-8"))["workflow"]
        self.assertEqual(snapshot["_macroflow_recovery_options"], {
            "include_global_modules": False, "include_script_globals": True,
        })
        self.assertNotIn("_macroflow_recovery_options", workflow.to_dict())

    def test_rearming_replaces_the_previous_supervisor(self) -> None:
        # arm() 会先 cancel 旧的：两轮之间连跑时旧 supervisor 不能继续盯着。
        self.service.arm(Workflow(name="第一轮"))
        first = self.service._supervisor
        self.service.arm(Workflow(name="第二轮"))
        self.assertTrue(first.cancelled.is_set())
        self.assertIsNot(self.service._supervisor, first)
        self.assertEqual(len(self.spawned), 2)

    def test_cancel_disarms_and_blocks_restart(self) -> None:
        self.service.arm(Workflow(name="取消"))
        self.service.cancel()
        self.assertFalse(self.service.armed)
        self.assertEqual(self.restarts, [])

    def test_heartbeat_ignores_foreign_threads(self) -> None:
        self.service.arm(Workflow(name="心跳"))
        before = self.service._supervisor.health.worker_at
        self.service.heartbeat()
        self.assertEqual(self.service._supervisor.health.worker_at, before)
        self.service._supervisor.health.heartbeat = mock.Mock()
        import threading

        worker = threading.Thread(target=self.service.heartbeat)
        self.playback._thread = worker
        worker.start()
        worker.join(5)
        self.assertEqual(self.service._supervisor.health.heartbeat.call_count, 1)

    def test_cancel_stops_the_supervisor_thread(self) -> None:
        # tick() 见到 cancelled 就直接返回，光 cancel 会留一条常驻线程空转到
        # 进程结束；界面反复开停工作流就越积越多。
        self.service.arm(Workflow(name="线程"))
        supervisor = self.service._supervisor
        self.service.cancel()
        self.assertFalse(supervisor.thread.is_alive())

    def test_failed_arm_leaves_no_snapshot_behind(self) -> None:
        # 起不了看门狗的那一轮也不能留下快照文件：每次 arm 都新建一份，
        # 没人读又不删就一直在日志目录里堆积。
        def boom(_command):
            raise OSError("spawn failed")

        self.service.spawn = boom
        self.assertFalse(self.service.arm(Workflow(name="起不来")))
        self.assertEqual(list((self.base / "logs").rglob("workflow_recovery_*")), [])

    def test_restart_runs_only_while_armed(self) -> None:
        self.service.arm(Workflow(name="重启"), waiting_screen=True)
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()
        self.assertEqual(self.restarts, [])
        self.service.tick()
        self.assertEqual(self.restarts, ["重启"])
        self.assertEqual(self.restart_reasons, ["看门狗恢复了中断的工作流"])
        self.assertFalse(self.service.armed)
        self.service.tick()
        self.assertEqual(self.restarts, ["重启"])

    def test_recovery_requires_forward_progress_after_the_first_replay(self) -> None:
        workflow = Workflow(steps=[{'kind': 'script', 'original_repeats': 4, 'repeats': 3}])
        self.service.restart = lambda flow, reason: self._restart(flow, reason) and self.service.arm(flow)

        def fail():
            supervisor = self.service._supervisor
            supervisor.request("工作线程心跳失联")
            supervisor.tick()
            supervisor.tick()
            self.service.tick()

        self.assertTrue(self.service.arm(workflow))
        fail()
        self.assertEqual(len(self.restarts), 1)
        self.assertEqual(self.restart_reasons, ["工作线程心跳失联"])
        snapshot = json.loads(self.service._supervisor.path.read_text(encoding='utf-8'))['workflow']
        self.assertEqual(snapshot['_macroflow_recovery_replay_progress'], [0, 1])

        workflow.steps[0]['repeats'] = 2
        fail()
        self.assertEqual(len(self.restarts), 2)
        fail()
        self.assertEqual(len(self.restarts), 2)
        self.assertFalse(self.service.armed)
        self.assertTrue(any('没有新进展' in text for text in self.logs))

        self.assertTrue(self.service.arm(workflow, reset_replay_checkpoint=True))
        fail()
        self.assertEqual(len(self.restarts), 3)

    def test_restored_snapshot_uses_its_reserved_replay_before_checking_progress(self) -> None:
        workflow = Workflow(steps=[{'kind': 'script', 'original_repeats': 2, 'repeats': 1}])
        self.service.restart = lambda flow, _reason: self.restarts.append(flow.name) or self.service.arm(flow)
        self.assertTrue(self.service.arm(workflow, waiting_screen=True, replay_checkpoint=(0, 1)))
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()
        self.service.tick()
        self.assertEqual(len(self.restarts), 1)
        supervisor = self.service._supervisor
        supervisor.request("工作线程心跳失联")
        supervisor.tick()
        supervisor.tick()
        self.service.tick()
        self.assertEqual(len(self.restarts), 1)
        self.assertFalse(self.service.armed)

    def test_completed_repeat_is_checkpointed_only_for_the_supervised_document(self) -> None:
        from macroflow.ui.qt.context import AppContext

        workflow = Workflow(steps=[{"kind": "script", "original_repeats": 2, "repeats": 2}])
        self.assertTrue(self.service.arm(workflow))
        path = self.service._supervisor.path
        context = SimpleNamespace(recovery=self.service, playbackEvent=mock.Mock())
        workflow.steps[0]["repeats"] = 1
        AppContext._on_playback_event(context, {"kind": "step_changed", "workflow_id": 0})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["workflow"]["steps"][0]["repeats"], 2)
        AppContext._on_playback_event(context, {"kind": "step_changed", "workflow_id": id(workflow)})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["workflow"]["steps"][0]["repeats"], 1)

    def test_recovery_waits_for_adventure_owner_and_rechecks_screen(self) -> None:
        worker = mock.Mock()
        worker.is_alive.return_value = True
        adventure = SimpleNamespace(thread=worker, cleanup_pending=True, retry_cleanup=mock.Mock())
        self.playback._adventure_plugin = adventure
        self.service.capture_screen = mock.Mock(side_effect=[object(), object(), OSError(), object(), object()])
        self.assertTrue(self.service.arm(Workflow(name="等待冒险收尾")))
        supervisor = self.service._supervisor
        supervisor.request("屏幕截图失败")

        supervisor.tick()
        adventure.retry_cleanup.assert_not_called()
        worker.is_alive.return_value = False
        supervisor.tick()
        self.service.tick()

        self.assertEqual(self.restarts, [])
        self.assertEqual(self.service.phase, "waiting_screen")
        self.assertIs(self.playback._adventure_plugin, adventure)
        adventure.retry_cleanup.assert_called()

        adventure.cleanup_pending = False
        supervisor.tick()
        supervisor.tick()
        self.service.tick()
        self.assertEqual(self.restarts, [])
        supervisor.tick()
        self.service.tick()
        self.service.tick()
        self.assertEqual(self.restarts, ["等待冒险收尾"])

    def test_ready_recovery_keeps_ui_heartbeat_while_launch_is_busy(self) -> None:
        self.assertTrue(self.service.arm(Workflow(name="等待播放器"), waiting_screen=True))
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()
        self.service.can_restart = mock.Mock(return_value=False)
        self.playback._thread = mock.Mock()
        self.playback._thread.is_alive.return_value = True
        supervisor.ui_at = 0

        self.service.tick()

        self.assertGreater(supervisor.ui_at, 0)
        self.assertIs(self.service._supervisor, supervisor)
        self.assertEqual(self.restarts, [])
        self.playback._thread.is_alive.return_value = False
        self.service.tick()
        self.assertEqual(self.restarts, [])
        self.assertIs(self.service._supervisor, supervisor)
        self.service.can_restart.return_value = True
        self.service.tick()
        self.assertEqual(self.restarts, ["等待播放器"])

    def test_strict_no_focus_failure_cancels_ready_recovery_without_relaunch(self) -> None:
        self.assertTrue(self.service.arm(Workflow(name="后台绑定已停止"), waiting_screen=True))
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()
        self.assertEqual(supervisor.phase, "ready")

        self.playback.last_no_focus_blocked = True
        self.service.tick()
        self.service.tick()

        self.assertTrue(supervisor.cancelled.is_set())
        self.assertFalse(self.service.armed)
        self.assertEqual(self.restarts, [])

    def test_recovery_logs_when_launch_is_rejected(self) -> None:
        self.service.restart = mock.Mock(return_value=False)
        workflow = Workflow(name="未启动")
        self.assertTrue(self.service.arm(workflow, waiting_screen=True))
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()

        self.service.tick()
        self.service.tick()

        self.service.restart.assert_called_once_with(workflow, "看门狗恢复了中断的工作流")
        self.assertFalse(self.service.armed)
        self.assertTrue(any("未能启动" in message for message in self.logs))

    def test_manual_cancel_during_recovery_launch_suppresses_rejection_log(self) -> None:
        def reject(_workflow, _reason):
            self.service.cancel()
            return False

        self.service.restart = reject
        self.assertTrue(self.service.arm(Workflow(name="已取消"), waiting_screen=True))
        supervisor = self.service._supervisor
        supervisor.tick()
        supervisor.tick()

        self.service.tick()

        self.assertFalse(self.service.armed)
        self.assertEqual(self.logs, [])

    def test_stopped_worker_keeps_its_pending_recovery_until_screen_is_ready(self) -> None:
        from macroflow.ui.qt.context import AppContext
        from tests.test_qt_restart_action import make_context

        context = make_context()
        context.recovery = self.service
        context.statusChanged = mock.Mock()
        context.guard_service = mock.Mock()
        context._sound = mock.Mock()
        context.playback.set_script_scope = mock.Mock()
        context.playback.set_script_guards = mock.Mock()
        context.playback.set_guard_poll = mock.Mock()
        context.playback.set_restart_handler = mock.Mock()
        self.service.restart = lambda _workflow, _reason: self.restarts.append(dict(context._workflow_run_options))
        self.assertTrue(self.service.arm(Workflow(name="等待恢复")))
        supervisor = self.service._supervisor
        supervisor.request("屏幕截图失败")
        self.assertTrue(self.playback.player.stopped)

        AppContext._on_playback_event(context, {"kind": "finished", "ok": True})
        self.assertEqual(self.service.phase, "recovering")
        AppContext._on_playback_event(
            context, {"kind": "finished", "ok": False, "workflow_id": id(context.workflow_session.workflow)})
        self.assertEqual(self.service.phase, "recovering")
        supervisor.tick()
        supervisor.tick()
        self.service.tick()

        self.assertEqual(self.restarts, [{"start_index": 0, "test_mode": False}])
        self.assertFalse(self.service.armed)

    def test_recovery_notifies_once_when_replay_cannot_start(self) -> None:
        from macroflow.ui.qt.context import AppContext
        from tests.test_qt_restart_action import make_context

        context = make_context()
        context.recovery = self.service
        context.statusChanged = mock.Mock()
        context.guard_service = mock.Mock()
        context._sound = mock.Mock()
        context.playback.set_script_scope = mock.Mock()
        context.playback.set_script_guards = mock.Mock()
        context.playback.set_guard_poll = mock.Mock()
        context.playback.set_restart_handler = mock.Mock()
        workflow = context.workflow_session.workflow
        self.service.on_event = context._on_workflow_recovery_event
        self.service.restart = mock.Mock(return_value=False)
        self.assertTrue(self.service.arm(workflow))
        supervisor = self.service._supervisor

        with mock.patch("macroflow.ui.qt.context.notify_workflow_failure") as notify:
            supervisor.request("屏幕截图失败")
            AppContext._on_playback_event(context, {
                "kind": "finished", "ok": False, "workflow_id": id(workflow),
            })
            notify.assert_not_called()
            supervisor.tick()
            supervisor.tick()
            self.service.tick()
            self.service.tick()

        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0]["phase"], "failed")
        self.assertEqual(notify.call_args.args[0]["label"], workflow.name)

    def test_replay_events_are_forwarded_without_notifications(self) -> None:
        from macroflow.ui.qt.context import AppContext

        context = SimpleNamespace(_append_log=mock.Mock(), playbackEvent=mock.Mock())
        replay = {"kind": "workflow_restarted", "workflow_id": 7, "detail": "重新连接"}
        with mock.patch("macroflow.services.feishu_notifications.threading.Thread") as thread:
            AppContext._on_playback_event(context, replay)
        context.playbackEvent.emit.assert_called_once_with(replay)
        thread.assert_not_called()

    def test_fast_workflow_finishes_the_supervisor_started_for_it(self) -> None:
        from macroflow.ui.qt.context import AppContext
        from tests.test_qt_restart_action import make_context

        context = make_context()
        context.recovery = self.service
        context.workflow_session = SimpleNamespace(workflow=Workflow(name="空流程"), path=None)
        context.settings = {}
        context.bound_window = None
        context.statusChanged = mock.Mock()
        context.guard_service = mock.Mock()
        context._sound = mock.Mock()
        context.playback = mock.Mock(running=False, stop_generation=0, _adventure_plugin=None)

        def run(*_args, **_options):
            AppContext._on_playback_event(
                context, {"kind": "finished", "ok": True, "workflow_id": id(context.workflow_session.workflow)})
            return True

        context.playback.start_workflow.side_effect = run
        self.assertTrue(AppContext.start_workflow(context))
        self.assertEqual(self.service.phase, "finished")
        self.assertFalse(self.service._supervisor.path.exists())
        self.assertEqual(context.interval_plugins.method_calls,
                         [mock.call.arm_all(), mock.call.disarm_all()])


if __name__ == "__main__":
    unittest.main()


class RestoreSnapshotDirtyTests(unittest.TestCase):
    def test_restored_workflow_is_marked_unsaved(self):
        from macroflow.core.models import Workflow
        from macroflow.ui.qt.context import AppContext

        fake = AppContext.__new__(AppContext)
        fake.workflowChanged = SimpleNamespace(emit=lambda: None)
        session = AppContext.restore_workflow(fake, Workflow(name="中断的流程"))
        self.assertTrue(session.dirty)
        self.assertIs(fake.workflow_session, session)

    def restore_context(self):
        from macroflow.ui.qt.context import AppContext

        context = SimpleNamespace(
            playback=SimpleNamespace(stop_generation=7),
            recovery=mock.Mock(),
            workflowChanged=mock.Mock(),
            statusChanged=mock.Mock(),
            playbackEvent=mock.Mock(),
            _append_log=mock.Mock(),
        )
        context.restore_workflow = lambda workflow: AppContext.restore_workflow(context, workflow)
        context.arm_recovery = lambda workflow, **options: AppContext.arm_recovery(context, workflow, **options)
        context.recovery.arm.return_value = True
        return context

    def test_exhausted_watchdog_snapshot_restores_document_without_arming(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text(json.dumps({"name": "中断流程", "steps": [],
                                        "_macroflow_recovery_replay_progress": [-1, 0],
                                        "_macroflow_recovery_manual_only": True}), encoding="utf-8")
            with mock.patch("macroflow.ui.qt.context.notify_workflow_failure") as notify:
                session = AppContext.restore_recovery_file(context, str(path))
            self.assertFalse(path.exists())
        self.assertEqual(session.workflow.name, '中断流程')
        self.assertTrue(session.dirty)
        context.recovery.arm.assert_not_called()
        context.recovery.cancel.assert_called_once_with()
        notify.assert_not_called()
        status = context.playbackEvent.emit.call_args.args[0]
        self.assertEqual(status["phase"], "failed")
        context.statusChanged.emit.assert_called_once_with(status["detail"])
        context._append_log.assert_called_once_with(status["detail"])

    def test_restored_guard_flags_are_rearmed_and_used_for_replay(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()
        context.playback.prepare_workflow_restart = mock.Mock(return_value=True)
        context.playback.reset_workflow_runtime = mock.Mock()
        context.playback.player = SimpleNamespace(stop_event=mock.Mock(is_set=mock.Mock(return_value=False)))
        context.start_workflow = mock.Mock(return_value=True)
        flags = {"include_global_modules": True, "include_script_globals": False}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text(json.dumps({"steps": [], "_macroflow_recovery_options": flags}), encoding="utf-8")
            session = AppContext.restore_recovery_file(context, str(path))
            self.assertFalse(path.exists())
        context.recovery.arm.assert_called_once_with(
            session.workflow, waiting_screen=True, run_options=flags, replay_checkpoint=None)
        self.assertTrue(AppContext._recovery_restart(context, session.workflow))
        for name, value in flags.items():
            self.assertIs(context.start_workflow.call_args.kwargs[name], value)
        self.assertIn('自动恢复', context.start_workflow.call_args.kwargs['restart_reason'])

    def test_malformed_guard_flag_keeps_snapshot_and_does_not_arm(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text('{"steps": [], "_macroflow_recovery_options": {"include_script_globals": "false"}}',
                            encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "自动恢复.*布尔"):
                AppContext.restore_recovery_file(context, str(path))
            self.assertTrue(path.is_file())
        context.recovery.arm.assert_not_called()
        context.workflowChanged.emit.assert_not_called()

    def test_f12_during_recovery_document_publication_prevents_arming(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()

        def stop():
            context.playback.stop_generation += 1
            context.recovery.cancel()

        context.workflowChanged.emit.side_effect = stop
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text('{"name": "恢复", "steps": []}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "已取消"):
                AppContext.restore_recovery_file(context, str(path))
            self.assertTrue(path.is_file())
        context.recovery.arm.assert_not_called()

    def test_f12_during_recovery_arming_keeps_the_snapshot(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()

        def arm_after_stop(*args, **kwargs):
            context.playback.stop_generation += 1
            return True

        context.recovery.arm.side_effect = arm_after_stop
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text('{"name": "恢复", "steps": []}', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "已取消"):
                AppContext.restore_recovery_file(context, str(path))
            self.assertTrue(path.is_file())
        context.recovery.cancel.assert_called_once()

    def test_failed_snapshot_consumption_cancels_armed_recovery(self):
        from macroflow.ui.qt.context import AppContext

        context = self.restore_context()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.resume.json"
            path.write_text('{"name": "恢复", "steps": []}', encoding="utf-8")
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("snapshot in use")):
                with self.assertRaises(PermissionError):
                    AppContext.restore_recovery_file(context, str(path))
            self.assertTrue(path.is_file())
        context.recovery.cancel.assert_called_once()
