"""Capture process identities before closing a whole application group."""
from __future__ import annotations

import ctypes
import subprocess

import psutil

from . import workspace_instance


def _scoped_workspace():
    """Limit process-closing to the desktop in companion mode, not across restarts."""
    workspace = workspace_instance.current_workspace()
    if isinstance(workspace, workspace_instance.ExecutionWorkspace):
        return None
    return workspace


def named_processes(names: set[str]):
    """Match current identities, refreshing psutil's cached objects after PID reuse."""
    for process in psutil.process_iter():
        try:
            # Windows caches names/executables; process_iter does not check PID reuse.
            # Refresh before filtering so a new game under an old non-game PID is found too.
            if not process.is_running():
                process = psutil.Process(process.pid)
            if process.name().casefold() in names:
                yield process
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def terminate_named_processes(name: str) -> int:
    """Terminate exact image-name matches, without including their descendants."""
    wanted = name.strip().casefold()
    if not wanted:
        raise ValueError("关闭进程时必须指定进程名")
    targets = []
    workspace = _scoped_workspace()
    for process in named_processes({wanted}):
        try:
            if workspace is not None and not workspace.desktop.owns_process(process):
                continue
            process.terminate()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied as exc:
            raise RuntimeError(f"无法关闭进程 {name}：没有权限（PID {process.pid}）") from exc
        targets.append(process)
    if targets:
        _, alive = psutil.wait_procs(targets, timeout=3)
        if alive:
            raise RuntimeError(f"关闭进程 {name} 超时")
    return len(targets)


def include_descendants(processes: list[psutil.Process]) -> list[psutil.Process]:
    workspace = _scoped_workspace()
    if workspace is not None:
        processes = pending_targets(processes)
    targets = {process.pid: process for process in processes}
    for process in processes:
        try:
            targets.update((child.pid, child) for child in process.children(recursive=True)
                           if workspace is None or workspace.desktop.owns_process(child))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return list(targets.values())


def close_targets(names: list[str]) -> list[psutil.Process]:
    wanted = {name.strip().casefold() for name in names}
    roots = list(named_processes(wanted))
    return pending_targets(include_descendants(roots))


def pending_targets(processes: list[psutil.Process]) -> list[psutil.Process]:
    # Process.is_running also detects PID reuse, unlike checking an image name.
    targets = []
    workspace = _scoped_workspace()
    for process in processes:
        try:
            if (process.is_running() and process.name().casefold() not in {"gamemon.des", "gamemon64.des"}
                    and (workspace is None or workspace.desktop.owns_process(process))):
                targets.append(process)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            # Never close a process whose identity cannot be checked.
            continue
    return targets


class ClosingProcessGroup:
    """Keep captured identities while draining children spawned during close."""

    def __init__(self, processes):
        self.identities = {}
        self.reused_parents = set()
        for process in processes:
            try:
                self.identities[process.pid] = process, process.create_time()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

    def pending(self):
        # children(recursive=True) loses a grandchild when its parent exits.
        # Keep the original parent identity so a late orphan stays in this close.
        rows = {}
        for process in psutil.process_iter():
            try:
                if not process.is_running():
                    process = psutil.Process(process.pid)
                created = process.create_time()
                rows[process.pid] = process, created, process.ppid()
                owned = self.identities.get(process.pid)
                if owned is not None and owned[1] != created:
                    self.reused_parents.add(process.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        candidates = [
            row[0] for pid, row in rows.items()
            if pid not in self.identities and row[2] not in self.reused_parents
        ]
        while candidates:
            added = False
            for process in candidates[:]:
                _, created, parent_pid = rows[process.pid]
                parent = self.identities.get(parent_pid)
                if process.pid in self.identities or parent_pid in self.reused_parents:
                    candidates.remove(process)
                elif parent is not None and created >= parent[1]:
                    candidates.remove(process)
                    if pending_targets([process]):
                        self.identities[process.pid] = process, created
                        added = True
            if not added:
                break
        return pending_targets([process for process, _ in self.identities.values()])


def kill_targets(processes: list[psutil.Process], *, force: bool = False,
                 elevated: bool = False, timeout: float = 3.0) -> tuple[int, str]:
    processes = pending_targets(processes)
    if not processes:
        return 0, ""
    if elevated and _scoped_workspace() is not None:
        return -1, "私有桌面关闭动作不支持管理员权限重试"
    # Descendants are captured explicitly; /T would also kill excluded GameGuard children.
    command = ["taskkill"]
    for process in processes:
        command.extend(["/PID", str(process.pid)])
    if force:
        command.append("/F")
    if elevated:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "taskkill.exe", subprocess.list2cmdline(command[1:]), None, 0,
        )
        return (0, "") if result > 32 else (-1, "管理员授权失败或被取消")
    try:
        # With a hidden console, taskkill emits localized text in the Windows OEM code page.
        result = subprocess.run(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            encoding="oem", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=max(0.001, timeout),
        )
        return result.returncode, (result.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
