"""Workflow health monitoring and a headless, independent Windows watchdog."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback

CAPTURE_TIMEOUT = 30.0
HEARTBEAT_TIMEOUT = 60.0
STOP_TIMEOUT = 10.0
RELAUNCH_TIMEOUT = 30.0
# 恢复要求旧线程自己退出；请求过停止（STOP_TIMEOUT 已等够）还赖着就让独立看门狗
# 收尾，别把自动恢复永久卡在「等旧线程」。
RECOVERY_UNLOCK_TIMEOUT = 30.0
RECOVERY_REPLAY_PROGRESS_KEY = "_macroflow_recovery_replay_progress"
RECOVERY_MANUAL_ONLY_KEY = "_macroflow_recovery_manual_only"


class CaptureUnavailable(RuntimeError):
    """A persistent capture failure that a full workflow can recover from."""


class WorkflowHealth:
    def __init__(self, now: float):
        self.worker_at = now
        self.capture_failed_at = None

    def heartbeat(self, now: float) -> None:
        self.worker_at = now

    def capture(self, success: bool, now: float) -> None:
        if success:
            self.capture_failed_at = None
        elif self.capture_failed_at is None:
            self.capture_failed_at = now

    def reason(self, now: float) -> str | None:
        if now - self.worker_at >= HEARTBEAT_TIMEOUT:
            return "工作线程心跳超过 60 秒未更新"
        if self.capture_failed_at is not None and now - self.capture_failed_at >= CAPTURE_TIMEOUT:
            return "屏幕截图连续 30 秒失败"
        return None


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def workflow_replay_progress(snapshot: dict) -> tuple[int, int]:
    """Find the furthest raw row with a successfully consumed finite repeat."""
    steps = snapshot.get("steps")
    if isinstance(steps, list):
        for index in range(len(steps) - 1, -1, -1):
            step = steps[index]
            if not isinstance(step, dict) or step.get("kind") == "global_module" or step.get("unlimited"):
                continue
            original, remaining = step.get("original_repeats"), step.get("repeats")
            if type(original) is int and type(remaining) is int and 0 <= remaining < original:
                return index, original - remaining
    return -1, 0


def recovery_replay_checkpoint(snapshot: dict) -> tuple[int, int] | None:
    marker = snapshot.get(RECOVERY_REPLAY_PROGRESS_KEY)
    if not isinstance(marker, (list, tuple)) or len(marker) != 2:
        return None
    row, repeats = marker
    if type(row) is int and type(repeats) is int:
        if (row, repeats) == (-1, 0) or (row >= 0 and repeats > 0):
            return row, repeats
    return None


def _process_created_at(kernel, handle) -> int:
    """Read the raw creation FILETIME from an already-held process handle."""
    filetime_ptr = ctypes.POINTER(wintypes.FILETIME)
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, filetime_ptr, filetime_ptr, filetime_ptr, filetime_ptr]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
    if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                  ctypes.byref(kernel_time), ctypes.byref(user_time)):
        raise ctypes.WinError(ctypes.get_last_error())
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def _current_process_created_at() -> int:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    return _process_created_at(kernel, kernel.GetCurrentProcess())


def watchdog_action(state: dict, now: float, stop_requested_at: float | None) -> str:
    if state.get("phase") in {"cancelled", "finished"}:
        return "exit"
    if state.get("phase") == "relaunching":
        stop_at = state.get("stop_at")
        if type(stop_at) not in (int, float):
            return "exit"
        elapsed = now - stop_at
        if elapsed >= RELAUNCH_TIMEOUT:
            return "exit"
        return "restart" if elapsed >= STOP_TIMEOUT else "wait"
    acknowledged = (state.get("phase") in {"waiting_screen", "ready"}
                    and stop_requested_at is not None
                    and min(state["updated_at"], state["ui_at"]) > stop_requested_at)
    stop_at = state.get("stop_at", None if acknowledged else stop_requested_at)
    if stop_at is not None:
        return "restart" if now - stop_at >= STOP_TIMEOUT else "wait"
    clocks = [state["updated_at"], state["ui_at"]]
    if state.get("phase") == "running":
        clocks.append(state["worker_at"])
    return "stop" if now - min(clocks) >= HEARTBEAT_TIMEOUT else "wait"


class WorkflowSupervisor:
    """One supervisor per full workflow; old workers must exit before recovery."""

    def __init__(self, path: Path, command: list[str], *, worker, detector,
                 capture, paused, snapshot, stop, ready, waiting_screen=False,
                 handoff_ready=None, capture_suspended=None):
        self.path = path
        self.request_path = path.with_suffix(".stop")
        self.command = command
        self.worker = worker
        self.detector = detector
        self.capture_screen = capture
        self.capture_suspended = capture_suspended
        self.paused = paused
        self.snapshot = snapshot
        self.stop = stop
        self.ready = ready
        self.handoff_ready = handoff_ready or (lambda: True)
        now = time.monotonic()
        self.health = WorkflowHealth(now)
        self.ui_at = now
        self.phase = "waiting_screen" if waiting_screen else "running"
        self.stop_at = None
        self.cancelled = threading.Event()
        self._write_lock = threading.RLock()
        # 快照落盘节流：每轮 tick（每一秒）都会写，但同阶段同停表时刻没必要重复
        # 写同一个文件——看门狗每秒读一次，多写的那些只是白刷盘。
        self._saved_at = 0.0
        self._saved_stamp: tuple | None = None
        self._screen_successes = 0
        self._owner_created_at: int | None = None
        self.detector_pending_at = None
        self._worker_seen_alive = False
        self._stop_requested = False
        self.thread = threading.Thread(target=self._run, name="workflow-health", daemon=True)

    def heartbeat(self) -> None:
        self.health.heartbeat(time.monotonic())

    def ui_heartbeat(self) -> None:
        self.ui_at = time.monotonic()

    def _save(self, *, force: bool = False) -> bool:
        with self._write_lock:
            if self.phase == "finished":
                return False
            now = time.monotonic()
            stamp = (self.phase, self.cancelled.is_set(), self.stop_at)
            if not force and stamp == self._saved_stamp and now - self._saved_at < 1.0:
                # 磁盘上的 ui_at 比内存旧，说明界面心跳还没落盘：独立看门狗用这个
                # 时刻判活，必须补写一次。反过来（磁盘更新）只可能是读失败，照常跳过。
                try:
                    stored_ui_at = float(json.loads(self.path.read_text(encoding="utf-8"))["ui_at"])
                except (OSError, ValueError, KeyError, TypeError):
                    return False
                if stored_ui_at >= self.ui_at:
                    return False
            state = {
                "phase": "cancelled" if self.cancelled.is_set() else self.phase,
                "updated_at": time.monotonic(), "worker_at": self.health.worker_at,
                "ui_at": self.ui_at, "command": self.command,
                "owner_created_at": self._owner_created_at,
                "workflow": self.snapshot(),
            }
            if self.stop_at is not None and self.phase in {"recovering", "relaunching"}:
                state["stop_at"] = self.stop_at
            try:
                write_json(self.path, state)
            except OSError:
                if self._saved_stamp is None:
                    raise  # Arming requires an initial snapshot for the watchdog.
                # Windows can reject replace while the watchdog is reading the file.
                # Keep monitoring and retry from the last successful save.
                self._log_monitor_error()
                return False
            self._saved_stamp = stamp
            self._saved_at = now
            return True

    def cancel(self) -> None:
        self.cancelled.set()
        if self.phase == "finished":
            return
        # This small independent marker also works while the writer owns its lock.
        try:
            self.path.with_suffix(".cancel").touch()
            # 必须强写：tick 在 cancelled 后立刻返回，这里是最后一次机会把
            # phase=cancelled 落到盘上，被节流跳过就成了旧快照。
            self._save(force=True)
        except OSError:
            # Manual stop must still stop playback when the disk is unavailable.
            pass
        # 快照留着：这是「已取消」的最后一份状态，界面和测试还要读它，
        # 重启流程也靠它判断；下一次 arm 在同一目录新建文件时再收拾旧的。

    def finish(self) -> None:
        with self._write_lock:
            if self.phase == "running":
                self.phase = "finished"
            self._cleanup()

    def cleanup(self) -> None:
        """Drop this run's snapshot and markers (also used when arming fails)."""
        self._cleanup()

    def _cleanup(self) -> None:
        """正常结束的这一轮收拾自己的快照和标记：每跑一次工作流就新建一整套
        文件，没人删会一直堆在日志目录里。看门狗可能仍在读，删失败就当没删。"""
        for suffix in (".json", ".cancel", ".stop", ".tmp"):
            try:
                self.path.with_suffix(suffix).unlink()
            except OSError:
                pass

    def stop_thread(self) -> None:
        """让监视线程立刻退出，而不是留在 cancelled 里每秒空转。

        tick() 看到 cancelled 会直接返回，所以光 cancel() 这条常驻线程会一直
        活到进程结束；界面反复启动/停止工作流就会越积越多。线程没起来（arm 时
        就失败）时 join 立刻返回，不用特判。
        """
        if self.thread is threading.current_thread():
            return
        if self.thread.ident is not None:
            self.thread.join(2)

    def checkpoint(self) -> None:
        """State really changed (e.g. a step consumed a repeat): write it now.

        _save() 的节流只认 (phase, cancelled, stop_at)，工作流内容变了它看不见；
        一秒内连扣两行时第二行会被当成重复写跳过，watchdog 重启就少一行次数。
        """
        self._save(force=True)

    def start(self) -> None:
        self._owner_created_at = _current_process_created_at()
        self._save(force=True)
        self.thread.start()

    def _capture(self, now: float) -> bool:
        try:
            self.capture_screen()
        except Exception:
            self.health.capture(False, now)
            return False
        self.health.capture(True, now)
        return True

    def request(self, reason: str) -> None:
        with self._write_lock:
            if self.cancelled.is_set() or self.phase != "running" or self._stop_requested:
                return
            # 触发一次就够：tick 每秒都会再判一次「心跳失联」，不复位的话每拍都
            # 重写堆栈诊断、每拍都在已经停止的执行上再停一遍。
            self._stop_requested = True
            self.phase = "recovering"
            self.stop_at = time.monotonic()
            # Persist before any stop/diagnostic callback that might itself block.
            self._save()
        try:
            self.dump_stacks(reason)
        except OSError:
            self._log_monitor_error()
        if not self.cancelled.is_set():
            self.stop(reason)

    def request_relaunch(self) -> float | None:
        with self._write_lock:
            if self.cancelled.is_set() or self.phase != "running" or self.paused():
                return None
            self.phase = "relaunching"
            self.stop_at = time.monotonic()
            if self._save(force=True):
                return self.stop_at
            self.phase = "running"
            self.stop_at = None
            return None

    def resume_after_relaunch_failure(self) -> None:
        with self._write_lock:
            if self.cancelled.is_set() or self.phase != "relaunching":
                return
            self.phase = "running"
            self.stop_at = None
            self._save(force=True)

    def pause_relaunch(self) -> None:
        with self._write_lock:
            if self.cancelled.is_set() or self.phase != "relaunching":
                return
            # A watchdog already staging the resume may hold the old snapshot.
            try:
                self.path.with_suffix(".cancel").touch()
            except OSError:
                self._log_monitor_error()
            self.resume_after_relaunch_failure()

    def tick(self) -> None:
        # 取消之后只看屏幕：停止请求已经把旧线程按在那儿，屏幕一恢复就得起来，
        # 不能被「旧线程还在退出」卡住——旧线程退出可能比屏幕恢复还慢，
        # 卡在 waiting_screen 就再也没人把 phase 推到 ready。
        if self.cancelled.is_set():
            if self.phase == "waiting_screen":
                self._finish_waiting_screen()
            return
        if self.phase == "relaunching" and self.paused():
            self.pause_relaunch()
        now = time.monotonic()
        worker = self.worker()
        alive = worker is not None and worker.is_alive()
        if self.phase == "running":
            if alive:
                self._worker_seen_alive = True
            if not alive:
                if not self._worker_seen_alive:
                    # The UI arms supervision before starting the worker, so even
                    # an immediate capture exception can request recovery.
                    self._save()
                    return
                self.finish()
                return
            if self.paused() or (self.capture_suspended is not None and self.capture_suspended()):
                self.health.capture(True, now)
            else:
                self._capture(now)
            reason = self.health.reason(now)
            if self.detector_pending_at is not None and now - self.detector_pending_at >= HEARTBEAT_TIMEOUT:
                reason = "全局检测请求超过 60 秒未返回"
            if self.request_path.exists():
                reason = "独立看门狗检测到执行或界面心跳失联"
            if reason:
                self.request(reason)
        if self.phase == "recovering":
            detection = self.detector()
            detection_alive = detection is not None and detection.thread.is_alive()
            if not alive and not detection_alive:
                self.phase = "waiting_screen"
                self._screen_successes = 0
            elif now - self.stop_at >= RECOVERY_UNLOCK_TIMEOUT:
                # 停止请求已发出远超时限，旧线程仍不退：进程内放弃，「等重启」
                # 这一步必须留在 recovering 里，看门狗进程只认这个阶段，换名
                # 会把恢复彻底挂住。
                self._save()
                return
        if self.phase == "waiting_screen":
            self._screen_successes = self._screen_successes + 1 if self._capture(now) else 0
            # 旧线程及其后台资源都退出后，才能交给界面启动下一轮。
            if not alive and self.handoff_ready() and self._screen_successes >= 2:
                self.phase = "ready"
                self._save()
                self.ready(self)
        self._save()

    def _finish_waiting_screen(self) -> None:
        """恢复后（没有工作线程要等）屏幕一好就宣布就绪。"""
        now = time.monotonic()
        self._screen_successes = self._screen_successes + 1 if self._capture(now) else 0
        if self._screen_successes >= 2:
            self.phase = "ready"
            self._save()
            self.ready(self)

    def dump_stacks(self, reason: str) -> None:
        frames = sys._current_frames()
        stacks = [f"{time.strftime('%Y-%m-%d %H:%M:%S')} 自动恢复：{reason}\n"]
        for thread in threading.enumerate():
            frame = frames.get(thread.ident)
            if frame is not None:
                stacks.append(f"\n线程 {thread.name} ({thread.ident})\n" + "".join(traceback.format_stack(frame)))
        self.path.with_suffix(".diagnostic.log").write_text("".join(stacks), encoding="utf-8")

    def _log_monitor_error(self) -> None:
        try:
            self.path.with_suffix(".monitor-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass

    def _run(self) -> None:
        while not self.cancelled.wait(1):
            try:
                self.tick()
                if self.phase == "finished":
                    return
            except Exception:
                # The external watchdog will detect a stalled supervisor too.
                self._log_monitor_error()
                return


def _resume_payload(state: dict) -> dict | None:
    workflow = state.get("workflow")
    if not isinstance(workflow, dict):
        return None
    checkpoint = recovery_replay_checkpoint(workflow)
    progress = workflow_replay_progress(workflow)
    manual_only = workflow.get(RECOVERY_MANUAL_ONLY_KEY) is True
    if checkpoint is not None and progress <= checkpoint:
        manual_only = True
        progress = checkpoint
    if state.get("phase") == "relaunching":
        manual_only = False
    return {**workflow, RECOVERY_REPLAY_PROGRESS_KEY: list(progress), RECOVERY_MANUAL_ONLY_KEY: manual_only}


def run_watchdog(path: Path, pid: int, *, restart_command: list[str] | None = None) -> None:
    """Verify the snapshot owner against the held handle before any recovery action."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # SYNCHRONIZE | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel.OpenProcess(0x00100000 | 0x0001 | 0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    requested_at = None
    missing = 0
    resume = path.with_suffix(".resume.json")
    staged = False
    try:
        try:
            owner_created_at = _process_created_at(kernel, handle)
        except OSError:
            return

        def read_owned_state() -> dict | None:
            state = json.loads(path.read_text(encoding="utf-8"))
            stamp = state.get("owner_created_at") if isinstance(state, dict) else None
            # OpenProcess may have resolved a recycled PID before we acquired this handle.
            if type(stamp) is int and stamp == owner_created_at:
                return state
            return None

        while True:
            time.sleep(1)
            if path.with_suffix(".cancel").exists():
                return
            try:
                state = read_owned_state()
            except (OSError, ValueError):
                # 读不出来先别退场：write_json 是 .tmp + replace，替换那一瞬间
                # 读会撞上 OSError；软件被杀时看门狗本身也可能还没回过神。
                # 连续读不到才算这一轮真的收尾了（正常结束会连 .json 一起删）。
                missing = missing + 1
                if missing >= 3 or path.with_suffix(".cancel").exists() \
                        or kernel.WaitForSingleObject(handle, 0) != 0:
                    return
                continue
            if state is None:
                return
            missing = 0
            action = watchdog_action(state, time.monotonic(), requested_at)
            if action == "exit":
                return
            if kernel.WaitForSingleObject(handle, 0) == 0:
                # Unexpected process exit during an armed workflow also recovers.
                action = "restart"
            if action == "stop":
                requested_at = time.monotonic()
                path.with_suffix(".stop").write_text("stop", encoding="ascii")
            elif action == "restart":
                # Recheck cancellation at the last possible point before termination.
                try:
                    state = read_owned_state()
                except (OSError, ValueError):
                    # 快照读不出来：没有可重启的作业，不能一路走到 Popen。
                    # 进程还在的话这一轮恢复到此为止，界面那边会自己收尾。
                    return
                if state is None or state.get("phase") in {"cancelled", "finished"} \
                        or path.with_suffix(".cancel").exists():
                    return
                if state.get("phase") == "relaunching":
                    # An explicit relaunch can fall back while the owner is still
                    # running. Ensure the next process has its workflow first.
                    payload = _resume_payload(state)
                    if payload is None:
                        return
                    try:
                        write_json(resume, payload)
                        staged = True
                        state = read_owned_state()
                    except (OSError, ValueError):
                        return
                    if state is None or state.get("phase") != "relaunching":
                        return
                if kernel.WaitForSingleObject(handle, 0) != 0:
                    if path.with_suffix(".cancel").exists():
                        return
                    if watchdog_action(state, time.monotonic(), requested_at) != "restart":
                        if staged:
                            return
                        continue
                    if not kernel.TerminateProcess(handle, 1):
                        raise ctypes.WinError(ctypes.get_last_error())
                    if kernel.WaitForSingleObject(handle, 10000) != 0:
                        raise RuntimeError("旧软件进程未退出，取消自动启动")
                # Ordinary recovery takes the final checkpoint after exit. The
                # staged relaunch already has a complete snapshot and a stop fence.
                if not staged:
                    try:
                        state = read_owned_state()
                    except (OSError, ValueError):
                        return
                    if state is None or state.get("phase") in {"cancelled", "finished"} \
                            or path.with_suffix(".cancel").exists():
                        return
                    payload = _resume_payload(state)
                    if payload is None:
                        return
                    try:
                        write_json(resume, payload)
                    except (OSError, ValueError):
                        return
                if path.with_suffix(".cancel").exists():
                    return
                from subprocess import Popen, CREATE_NO_WINDOW
                env = {k: v for k, v in os.environ.items() if k not in {"_MEIPASS", "_MEIPASS2"}}
                if getattr(sys, "frozen", False):
                    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
                staged = False
                command = restart_command if restart_command is not None else state["command"]
                Popen([*command, "--recover-workflow", str(resume)],
                      env=env, creationflags=CREATE_NO_WINDOW)
                detail = ("重新打开软件与工作流，连续恢复未见进展，请手动运行。"
                          if payload[RECOVERY_MANUAL_ONLY_KEY]
                          else "重启软件并等待屏幕恢复。")
                path.with_suffix(".watchdog.log").write_text(
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')} 旧进程 {pid} 已退出，{detail}\n",
                    encoding="utf-8",
                )
                return
    finally:
        if staged:
            try:
                resume.unlink(missing_ok=True)
            except OSError:
                pass
        kernel.CloseHandle(handle)
