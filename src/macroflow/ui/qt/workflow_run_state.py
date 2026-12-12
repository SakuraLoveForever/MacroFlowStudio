"""Presentation state derived from the workflow's own playback events."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class WorkflowRunState:
    phase: str = "idle"
    run: int | None = None
    source_index: int | None = None
    position: str = ""
    detail: str = "工作流待执行。"
    hint: str = ""
    paused: bool = False
    pending_recovery: bool = False
    row: int = 0
    total: int = 0
    step_id: str = ""
    step_messages: dict[str, str] = field(default_factory=dict)

    @property
    def progress_percent(self) -> int:
        if self.phase == "completed":
            return 100
        return round(100 * self.row / self.total) if self.total else 0

    @property
    def active(self) -> bool:
        return self.phase in {"running", "paused", "recovering", "stopping"}

    def settle(self, worker_running: bool) -> bool:
        if self.phase != "stopping" or worker_running:
            return False
        self.phase = "stopped"
        self.detail = "已停止工作流。"
        return True

    def apply(self, event: dict, workflow_id: int) -> bool:
        if event.get("workflow_id") != workflow_id:
            return False
        kind = event.get("kind")
        run = event.get("workflow_run")
        if kind == "started" and run is not None:
            if self.run is not None and run <= self.run:
                return False
            self.run = run
            self.phase, self.detail, self.hint = "running", "正在准备工作流。", ""
            self.source_index, self.position = None, ""
            self.row, self.total = 0, 0
            self.step_id = ""
            self.step_messages.clear()
            self.paused = self.pending_recovery = False
            return True
        if kind == "workflow_stopping" and self.active and (run is None or run == self.run):
            self.phase, self.detail, self.hint = "stopping", "正在停止工作流并释放资源。", ""
            self.paused = self.pending_recovery = False
            return True
        if kind == "workflow_recovery" and run == self.run:
            if self.phase in {"completed", "stopping", "stopped"}:
                return False
            phase = event.get("phase", "recovering")
            handoff = bool(event.get("handoff", run is None))
            if self.pending_recovery and phase == "recovering" and not handoff:
                return False
            if phase == "running" and self.phase == "recovering" and not self.pending_recovery:
                self.phase = "paused" if self.paused else "running"
            elif phase in {"recovering", "failed"}:
                self.phase = phase
                self.pending_recovery = phase == "recovering" and handoff
                if phase == "failed":
                    self.paused = False
            else:
                return False
            self.detail = str(event.get("detail") or "")
            self.hint = str(event.get("hint") or (
                "F12 可取消待恢复任务。" if self.pending_recovery else ""
            ))
            return True
        if run is None or run != self.run or not self.active:
            return False
        if kind == "workflow_step" and self.phase != "stopping":
            self.source_index = event["source_index"]
            self.row, self.total = event["row"], event["total"]
            self.position = f'第 {self.row} 步 / 共 {self.total} 步 · {event["name"]}'
            self.step_id = event.get("step_id") or ""
            if self.step_id:
                self.step_messages[self.step_id] = str(event.get("text") or self.position)
            if self.phase == "recovering" and not self.pending_recovery:
                self.phase = "paused" if self.paused else "running"
                self.detail = self.hint = ""
        elif kind in {"progress", "status"} and self.phase in {"running", "paused"}:
            self.detail = str(event.get("text") or "")
        elif kind == "paused" and self.phase != "stopping":
            self.paused = bool(event.get("paused"))
            if self.phase != "recovering":
                self.phase = "paused" if self.paused else "running"
        elif kind == "finished" and (not self.pending_recovery or event.get("ok")):
            if self.phase == "stopping":
                return False  # The worker can still be unwinding after this event.
            self.phase = "completed" if event.get("ok") else "stopped" if event.get("stopped") else "failed"
            self.detail = str(event.get("detail") or (
                "工作流已完成。" if self.phase == "completed" else "工作流执行失败。"
            ))
            self.hint = ""
            self.paused = self.pending_recovery = False
        else:
            return False
        return True
