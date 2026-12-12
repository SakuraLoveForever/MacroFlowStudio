"""Automatic workflow recovery around the shared playback service.

One supervisor per full workflow: it watches the worker heartbeat, the screen
capture health and the independent watchdog process, then restarts the workflow
from step 1 with the remaining repeat counts after the old process is gone.
No window toolkit is imported here.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from macroflow.core import storage
from macroflow.core.image_match import capture_bgr
from macroflow.core.models import Workflow
from macroflow.execution.player import PlaybackStopped
from macroflow.execution.recovery import (
    RECOVERY_REPLAY_PROGRESS_KEY, RELAUNCH_TIMEOUT, WorkflowSupervisor, workflow_replay_progress,
)
from macroflow.services.workflow import adventure_cleanup_blocker

RECOVERY_OPTIONS_KEY = "_macroflow_recovery_options"
WATCHDOG_RESTART_REASON = "看门狗恢复了中断的工作流"


def recovery_guard_options(run_options: dict) -> dict[str, bool]:
    if not isinstance(run_options, dict):
        raise ValueError("自动恢复的运行选项格式无效")
    flags = {name: run_options.get(name, True)
             for name in ("include_global_modules", "include_script_globals")}
    if any(type(value) is not bool for value in flags.values()):
        raise ValueError("自动恢复的全局模块选项必须为布尔值")
    return flags


class RecoveryService:
    def __init__(
        self,
        playback,
        *,
        command: Callable[[], list[str]],
        restart: Callable[[Workflow, str], bool],
        log: Callable[[str], None] | None = None,
        status: Callable[[str], None] | None = None,
        on_event: Callable[[dict], None] | None = None,
        spawn: Callable[[list[str]], object] | None = None,
        capture: Callable[[], object] | None = None,
        detector: Callable[[], object] | None = None,
        can_restart: Callable[[], bool] | None = None,
        capture_suspended: Callable[[], bool] | None = None,
    ) -> None:
        self.playback = playback
        self.command = command
        self.restart = restart
        self.log = log or (lambda _text: None)
        self.status = status or (lambda _text: None)
        self.on_event = on_event or (lambda _event: None)
        self.spawn = spawn
        self.capture_screen = capture or capture_bgr
        self.capture_suspended = capture_suspended
        self.detector = detector or (lambda: None)
        self.can_restart = can_restart or (lambda: True)
        self._lock = threading.RLock()
        self._supervisor = None
        self._watchdog = None
        self._workflow: Workflow | None = None
        self._replay_checkpoint: tuple[int, int] | None = None
        self._resuming_snapshot = False
        self._restart_reason = ""
        self._generation = 0

    # ---- state --------------------------------------------------------
    @property
    def armed(self) -> bool:
        supervisor = self._supervisor
        return supervisor is not None and not supervisor.cancelled.is_set()

    @property
    def phase(self) -> str:
        supervisor = self._supervisor
        return str(supervisor.phase) if supervisor is not None else "idle"

    @property
    def workflow_run(self) -> int | None:
        return None if self._resuming_snapshot else getattr(self.playback, "workflow_run", None)

    # ---- lifecycle ----------------------------------------------------
    def arm(self, workflow: Workflow, *, waiting_screen: bool = False,
            run_options: dict | None = None, replay_checkpoint: tuple[int, int] | None = None,
            reset_replay_checkpoint: bool = False, snapshot_context: dict | None = None) -> bool:
        guard_options = recovery_guard_options(run_options if run_options is not None else {})
        # 上一次 arm 挂上了但没走到 finish（进程内异常、界面接管失败）时，
        # 那一套快照留在日志目录里没人删。每跑一次工作流新建一份，不清理会一直长。
        with self._lock:
            previous = self._supervisor
            generation = self._generation
        self.cancel(manual=False)
        if previous is not None:
            previous.cleanup()
        logs_dir = Path(storage.BASE_DIR) / "logs" / datetime.now().strftime("%Y-%m-%d")
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        path = logs_dir / f"workflow_recovery_{os.getpid()}_{uuid.uuid4().hex}.json"

        def snapshot() -> dict:
            payload = {**(snapshot_context or {}), **workflow.to_dict(), RECOVERY_OPTIONS_KEY: guard_options}
            if checkpoint is not None:
                payload[RECOVERY_REPLAY_PROGRESS_KEY] = checkpoint
            return payload

        supervisor = WorkflowSupervisor(
            path,
            list(self.command()),
            worker=lambda: self.playback._thread,
            detector=self.detector,
            capture=self.capture_screen,
            paused=lambda: self.playback.paused,
            snapshot=snapshot,
            stop=lambda reason: self._stop_for_recovery(supervisor, reason),
            ready=lambda _supervisor: None,  # The UI timer owns the restart.
            waiting_screen=waiting_screen,
            handoff_ready=self._handoff_ready,
            capture_suspended=self.capture_suspended,
        )
        with self._lock:
            if generation != self._generation:
                return False
            if reset_replay_checkpoint or waiting_screen:
                self._replay_checkpoint = replay_checkpoint
            checkpoint = self._replay_checkpoint
            self._resuming_snapshot = waiting_screen
            self._restart_reason = WATCHDOG_RESTART_REASON if waiting_screen else ""
            self._supervisor = supervisor
            self._workflow = workflow
        try:
            supervisor.start()
            if self.spawn is not None:
                watchdog = self.spawn([*self.command(), "--watchdog", str(path), str(os.getpid())])
                with self._lock:
                    if self._supervisor is supervisor:
                        self._watchdog = watchdog
        except Exception as exc:
            supervisor.cancel()
            supervisor.stop_thread()
            # 挂不上恢复就收拾这一套快照：留着也没人读，只会在日志目录里越堆
            # 越多（每跑一次工作流就新建一份）。
            supervisor.cleanup()
            with self._lock:
                if self._supervisor is supervisor:
                    self._supervisor = None
                    self._workflow = None
            self.log(f"无法启用工作流自动恢复：{exc}")
            return False
        return True

    def cancel(self, *, manual: bool = True) -> None:
        with self._lock:
            if manual:
                self._generation += 1
                self._replay_checkpoint = None
            supervisor = self._supervisor
            self._supervisor = None
            self._watchdog = None
            self._workflow = None
            self._resuming_snapshot = False
        if supervisor is not None:
            supervisor.cancel()
            supervisor.stop_thread()

    def finish(self) -> None:
        supervisor = self._supervisor
        if supervisor is None:
            return
        # 收尾时若已进入 recovering（看门狗已写下停止标记、正在等旧线程退出），
        # 只改 running→finished 是不够的：快照里仍是 recovering 且带旧 stop_at，
        # 看门狗到点就判 restart，会把正常结束的软件进程一起杀掉重拉。
        # 那种阶段必须直接取消，让看门狗读到 phase=cancelled 退出。
        if supervisor.phase != "running":
            self.cancel(manual=False)
            return
        supervisor.finish()
        supervisor.stop_thread()

    def tick(self) -> None:
        """UI-side heartbeat; call once per second from the event loop."""
        supervisor = self._supervisor
        if supervisor is None or supervisor.cancelled.is_set() or supervisor.phase == "finished":
            return
        if self.playback.last_no_focus_blocked is True:
            self.finish()
            return
        try:
            supervisor.ui_heartbeat()
        except Exception:
            pass
        if supervisor.phase == "ready":
            self._restart_after_recovery(supervisor)

    def heartbeat(self) -> None:
        """Worker-side heartbeat; other threads must not mask a stuck player."""
        supervisor = self._supervisor
        if supervisor is None or supervisor.cancelled.is_set():
            return
        if threading.current_thread() is not self.playback._thread:
            return
        try:
            supervisor.heartbeat()
        except Exception:
            pass

    def checkpoint(self, workflow_id: int | None) -> None:
        with self._lock:
            supervisor = self._supervisor
            if (supervisor is not None and self._workflow is not None
                    and workflow_id == id(self._workflow) and not supervisor.cancelled.is_set()):
                supervisor.checkpoint()

    def relaunch_after_adventure_attach_failure(self, workflow: Workflow, reason: str) -> None:
        """Wait for the existing watchdog, or return to the caller's row-one replay."""
        stopped = self.playback.player.stop_event
        with self._lock:
            supervisor, watchdog = self._supervisor, self._watchdog
            if (self._workflow is not workflow or supervisor is None or watchdog is None
                    or stopped.is_set() or threading.current_thread() is not self.playback._thread
                    or watchdog.poll() is not None or not self._handoff_ready()):
                return
            requested_at = supervisor.request_relaunch()
            if requested_at is None:
                return
        hint = "等待 MacroFlow 重启，再从工作流第 1 步执行 · F12 取消"
        self.playback._emit("status", text=hint)
        self.playback._emit("log", text=f"{reason}；{hint}。")
        self.playback._emit("workflow_recovery", detail=reason, hint=hint)
        # The watchdog must see the same expiry before it can terminate the owner.
        deadline = requested_at + RELAUNCH_TIMEOUT
        while True:
            if stopped.wait(.1) or supervisor.cancelled.is_set():
                if not supervisor.cancelled.is_set():
                    supervisor.cancel()
                raise PlaybackStopped()
            if self.playback.paused:
                supervisor.pause_relaunch()
            if watchdog.poll() is not None or time.monotonic() >= deadline:
                # After pause, give the watchdog time to observe the marker
                # before row-one replay rearms recovery and removes old files.
                if supervisor.phase == "relaunching":
                    supervisor.resume_after_relaunch_failure()
                    self.playback._emit("log", text="MacroFlow 未能重启，将从工作流第 1 步重跑。")
                return

    def pause_relaunch(self) -> None:
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.pause_relaunch()

    # ---- supervisor callbacks ----------------------------------------
    def _handoff_ready(self) -> bool:
        return adventure_cleanup_blocker(self.playback, retry_cleanup=True) is None

    def _stop_for_recovery(self, supervisor, reason: str) -> None:
        with self._lock:
            workflow = self._workflow
            if self._supervisor is not supervisor or workflow is None or supervisor.cancelled.is_set():
                return
            run = self.workflow_run
            self._restart_reason = reason
            self.playback.player.stop()
        self.status("自动恢复：等待旧线程退出及屏幕恢复 · F12 取消")
        self.log(f"工作流自动恢复：{reason}；已请求停止，等待旧线程退出及屏幕恢复。")
        self.on_event({"kind": "workflow_recovery", "workflow_id": id(workflow),
                       "workflow_run": run, "handoff": True,
                       "detail": reason, "hint": "等待旧线程退出及屏幕恢复 · F12 取消"})

    def _restart_after_recovery(self, supervisor) -> None:
        with self._lock:
            workflow = self._workflow
            if self._supervisor is not supervisor or workflow is None or supervisor.cancelled.is_set():
                return
            generation = self._generation
            run = self.workflow_run
            reason = self._restart_reason or "工作流自动恢复"
            if self.playback.running or not self.can_restart() or not self._handoff_ready():
                return
            current = workflow_replay_progress({"steps": workflow.steps})
            # The external watchdog already reserved the first replay in its snapshot.
            exhausted = (not self._resuming_snapshot and self._replay_checkpoint is not None
                         and current <= self._replay_checkpoint)
            if not self._resuming_snapshot and not exhausted:
                self._replay_checkpoint = current
            self._supervisor = None
            self._watchdog = None
            self._workflow = None
            self._resuming_snapshot = False
        supervisor.cancel()
        if generation != self._generation:
            return
        if exhausted:
            message = "工作流重跑后没有新进展，已停止自动恢复。"
            self.status(message)
            self.log(message)
            self.on_event({"kind": "workflow_recovery", "workflow_id": id(workflow),
                           "workflow_run": run, "phase": "failed", "detail": message})
            return
        if self.restart(workflow, reason) is False:
            with self._lock:
                still_current = generation == self._generation and self._supervisor is None
            if still_current:
                message = "工作流自动恢复未能启动，请检查当前执行状态后手动运行。"
                self.log(message)
                self.on_event({"kind": "workflow_recovery", "workflow_id": id(workflow),
                               "workflow_run": run, "phase": "failed", "detail": message})
