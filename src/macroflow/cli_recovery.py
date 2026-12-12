"""Headless host for the existing workflow supervisor and Windows watchdog."""
from __future__ import annotations

from datetime import date
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from .core import storage
from .core.models import Workflow
from .execution.recovery import (
    RECOVERY_MANUAL_ONLY_KEY, RECOVERY_REPLAY_PROGRESS_KEY, recovery_replay_checkpoint,
)
from .services.recovery import RECOVERY_OPTIONS_KEY, RecoveryService, recovery_guard_options


CLI_CONTEXT_KEY = '_macroflow_cli_recovery'
_PENDING = {'recovering', 'waiting_screen', 'ready', 'relaunching'}


def watchdog_command() -> list[str]:
    return [sys.executable, '-u', '-m', 'macroflow.cli']


def spawn_watchdog(command):
    from subprocess import CREATE_NO_WINDOW, DEVNULL, Popen

    return Popen(command, cwd=storage.BASE_DIR, creationflags=CREATE_NO_WINDOW,
                 stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)


def _workspace_snapshot(path: Path, suffix: str, *, pid: int | None = None) -> Path:
    logs = storage.BASE_DIR.resolve() / 'logs'
    name = r'workflow_recovery_' + (str(pid) if pid is not None else r'[1-9][0-9]*')
    if not re.fullmatch(name + r'_[0-9a-f]{32}' + re.escape(suffix), path.name):
        raise ValueError('恢复文件名无效。')
    target = path.resolve(strict=True)
    if (target != path.absolute() or target.parent.parent != logs
            or date.fromisoformat(target.parent.name).isoformat() != target.parent.name
            or not target.is_file()):
        raise ValueError('恢复文件必须来自当前工作区的日志目录。')
    return target


def watchdog_main(path: str, pid_text: str) -> int:
    pid = int(pid_text)
    if pid <= 0 or pid != os.getppid():
        raise ValueError('看门狗只能监视启动它的进程。')
    target = _workspace_snapshot(Path(path), '.json', pid=pid)
    from .execution.recovery import run_watchdog

    run_watchdog(target, pid, restart_command=watchdog_command())
    return 0


def load_resume(path: str):
    source = _workspace_snapshot(Path(path), '.resume.json')
    snapshot = json.loads(source.read_text(encoding='utf-8'))
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('steps'), list):
        raise ValueError('工作流恢复快照格式无效。')
    options = recovery_guard_options(snapshot.get(RECOVERY_OPTIONS_KEY, {}))
    checkpoint = recovery_replay_checkpoint(snapshot)
    if RECOVERY_REPLAY_PROGRESS_KEY in snapshot and checkpoint is None:
        raise ValueError('工作流恢复进度无效。')
    manual_only = snapshot.get(RECOVERY_MANUAL_ONLY_KEY, False)
    context = snapshot.get(CLI_CONTEXT_KEY)
    if type(manual_only) is not bool or not isinstance(context, dict):
        raise ValueError('终端恢复选项无效。')
    if any(type(context.get(key)) is not bool for key in ('trace', 'save_logs')):
        raise ValueError('终端恢复日志选项无效。')
    if type(context.get('notify_feishu', False)) is not bool:
        raise ValueError('终端恢复飞书通知选项无效。')
    deadline, timeout = context.get('deadline'), context.get('timeout')
    if (deadline is None) != (timeout is None) or any(
            value is not None and (type(value) not in (int, float) or not 0 < value < math.inf)
            for value in (deadline, timeout)):
        raise ValueError('终端恢复时限无效。')
    try:
        workflow = Workflow.from_dict(snapshot)
    except (TypeError, AttributeError, OverflowError) as exc:
        raise ValueError('工作流恢复快照格式无效。') from exc
    return source, workflow, checkpoint, manual_only, options, context


class RecoveryRun:
    def __init__(self, playback, workflow, path, *, args, guard_options, deadline,
                 resolve_hwnd, on_event, log, wait_cleanup):
        self.playback = playback
        self.workflow = workflow
        self.path = path
        self.deadline = deadline
        self.guard_options = guard_options
        self.snapshot_context = {CLI_CONTEXT_KEY: {
            'trace': args.trace, 'save_logs': args.save_logs,
            'notify_feishu': args.notify_feishu,
            'timeout': args.timeout, 'deadline': deadline,
        }}
        self.resolve_hwnd = resolve_hwnd
        self.on_event = on_event
        self.log = log
        self.wait_cleanup = wait_cleanup
        self.failed = False
        self.started = False
        self.stop_status = 0
        self.generation = playback.stop_generation
        self.watchdogs = []
        self.service = RecoveryService(
            playback, command=watchdog_command, restart=self._restart,
            log=log, on_event=self._recovery_event, spawn=self._spawn,
            can_restart=lambda: self._stop_status() == 0,
        )

    def _spawn(self, command):
        self.watchdogs = [watchdog for watchdog in self.watchdogs if watchdog.poll() is None]
        watchdog = spawn_watchdog(command)
        self.watchdogs.append(watchdog)
        return watchdog

    def _stop_status(self) -> int:
        from .execution.adventure_desktop import VK_F12, desktop_key_down

        if not self.stop_status:
            if desktop_key_down(VK_F12) or self.generation != self.playback.stop_generation:
                self.stop_status = 130
            elif self.deadline is not None and time.monotonic() >= self.deadline:
                self.stop_status = 124
        return self.stop_status

    def _recovery_event(self, event: dict) -> None:
        if event.get('phase') == 'failed':
            self.failed = True
            event = {**event, 'label': self.workflow.name}
        self.on_event(event)

    def _arm(self, **options) -> bool:
        return self.service.arm(self.workflow, run_options=self.guard_options,
                                snapshot_context=self.snapshot_context, **options)

    def _start(self, *, reason=None) -> bool:
        hwnd = self.resolve_hwnd()
        if self._stop_status():
            return False
        self.started = self.playback.start_workflow(
            self.workflow, path=self.path, hwnd=hwnd, activate_target=False,
            restart_generation=self.generation, manual_start=reason is None,
            restart_reason=reason, **self.guard_options,
        )
        return self.started

    def _restart(self, workflow, reason: str) -> bool:
        if workflow is not self.workflow or self._stop_status():
            return False
        if not self.playback.prepare_workflow_restart(self.generation):
            return False
        self.playback.reset_workflow_runtime()
        if not self._arm() or self._stop_status():
            return False
        self.log('自动恢复：从工作流第 1 步继续，保留各步骤的剩余次数。')
        return self._start(reason=reason)

    def handle_event(self, event: dict) -> None:
        if event.get('kind') == 'step_changed':
            self.service.checkpoint(event.get('workflow_id'))

    def run(self, *, resume_source: Path | None = None, checkpoint=None) -> int:
        from subprocess import TimeoutExpired

        result = None
        self.playback.set_heartbeat(self.service.heartbeat)
        self.playback.on_adventure_attach_relaunch = self.service.relaunch_after_adventure_attach_failure
        try:
            result = self._run(resume_source, checkpoint)
            return result
        except KeyboardInterrupt:
            result = 130
            return result
        except RuntimeError as exc:
            self.log(f'工作流自动恢复失败：{exc}')
            return 1
        finally:
            try:
                if result in (0, 1):
                    self.service.finish()
                else:
                    self.service.cancel()
                    if result == 124:
                        self.log('达到工作流运行时限，正在停止。')
            finally:
                self.wait_cleanup(self.playback, request_stop=result not in (0, 1))
                deadline = time.monotonic() + 3
                for watchdog in self.watchdogs:
                    try:
                        watchdog.wait(timeout=max(0, deadline - time.monotonic()))
                    except TimeoutExpired:
                        self.log('看门狗仍在确认停止状态。')

    def _run(self, resume_source, checkpoint) -> int:
        if status := self._stop_status():
            return status
        self.resolve_hwnd()
        if resume_source is not None:
            if not self._arm(waiting_screen=True, replay_checkpoint=checkpoint):
                return 1
            if status := self._stop_status():
                return status
            resume_source.unlink()
            self.log('已接管工作流快照，等待屏幕恢复。按 F12 或 Ctrl+C 取消。')
        elif not self._arm(reset_replay_checkpoint=True) or not self._start():
            return self._stop_status() or 1
        while True:
            if status := self._stop_status():
                return status
            self.service.tick()
            if status := self._stop_status():
                return status
            if self.failed:
                return 1
            if self.started and not self.playback.running and self.service.phase not in _PENDING:
                if self.playback.player.stop_event.is_set():
                    return 130
                return 0 if self.playback.last_ok else 1
            remaining = 0.1 if self.deadline is None else min(0.1, max(0, self.deadline - time.monotonic()))
            time.sleep(remaining)
