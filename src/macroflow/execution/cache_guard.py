"""Resident MicroClient cache guard: clean page cache when the client exits.

微端（CEF 内核）被强杀或加载失败后会残留页面缓存，下次启动停在「页面加载失败 / 错误代码 114」。
这里做成常驻守护：进程在时盯着，进程一退出就按规则清理 data_*、f_*、index 与 GPUCache，
Cookie 和 Local Storage 原样保留。守护线程与进程探测都可注入，测试不需要真的启动微端。
"""
from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


PROCESS_NAME = "MicroClient.exe"
CACHE_FILES = ("index",)
CACHE_PREFIXES = ("data_", "f_")
CACHE_DIRS = ("GPUCache",)
POLL_SECONDS = 1.0
SETTLE_SECONDS = 2.0


def profile_directory(local_appdata=None) -> Path:
    local = local_appdata if local_appdata is not None else os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "Wooduan" / "Microclient_64"


def cache_targets(profile) -> list[Path]:
    folder = Path(profile)
    if not folder.is_dir():
        return []
    targets = []
    for entry in sorted(folder.iterdir()):
        if entry.name in CACHE_FILES or entry.name.startswith(CACHE_PREFIXES) \
                or (entry.is_dir() and entry.name in CACHE_DIRS):
            targets.append(entry)
    return targets


def clear_cache(profile) -> list[str]:
    removed = []
    for target in cache_targets(profile):
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError:
            continue
        removed.append(target.name)
    return removed


def process_running(name: str = PROCESS_NAME) -> bool:
    """Return whether the client is running, without spawning a console window."""
    try:
        import psutil
    except ImportError:  # pragma: no cover - psutil ships with the app
        return _tasklist_running(name)
    try:
        for process in psutil.process_iter(["name"]):
            if str(process.info.get("name") or "").casefold() == name.casefold():
                return True
    except psutil.Error:
        return _tasklist_running(name)
    return False


def _tasklist_running(name: str) -> bool:
    import subprocess

    try:
        completed = subprocess.run(
            ("tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {name}"),
            capture_output=True, text=True, errors="replace", timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return any(line.upper().startswith(f'"{name.upper()}"') for line in completed.stdout.splitlines())


@dataclass
class GuardState:
    installed: bool = False
    running: bool = False
    cleaned_runs: int = 0
    removed_total: int = 0
    last_removed: list[str] = field(default_factory=list)
    last_clean: float = 0.0
    last_error: str = ""

    def snapshot(self) -> dict:
        return {
            "installed": self.installed,
            "running": self.running,
            "cleaned_runs": self.cleaned_runs,
            "removed_total": self.removed_total,
            "last_removed": list(self.last_removed),
            "last_clean": self.last_clean,
            "last_error": self.last_error,
        }


class CacheGuard:
    """Poll the client process; clean the profile once each time it exits."""

    def __init__(self, *, profile=None, process_name=PROCESS_NAME, running_probe=None,
                 sleep=time.sleep, settle_seconds=SETTLE_SECONDS, poll_seconds=POLL_SECONDS,
                 on_after_clean=None):
        self.profile = Path(profile) if profile is not None else None
        self.process_name = process_name
        self._running_probe = running_probe or (lambda: process_running(self.process_name))
        self._sleep = sleep
        self.settle_seconds = float(settle_seconds)
        self.poll_seconds = float(poll_seconds)
        self._on_after_clean = on_after_clean
        self.state = GuardState()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # ---- lifecycle ---------------------------------------------------
    def folder(self) -> Path:
        return self.profile or profile_directory()

    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def start(self) -> bool:
        with self._lock:
            if self.running:
                self.state.installed = True
                return False
            self._stop.clear()
            self.state.installed = True
            self._thread = threading.Thread(target=self._loop, name="MacroFlowCacheGuard", daemon=True)
            self._thread.start()
            self.state.running = True
            return True

    def stop(self) -> bool:
        with self._lock:
            self.state.installed = False
            self._stop.set()
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self.state.running = False
        return True

    # ---- work --------------------------------------------------------
    def clean_once(self) -> list[str]:
        removed = clear_cache(self.folder())
        self.state.cleaned_runs += 1
        self.state.removed_total += len(removed)
        self.state.last_removed = removed
        self.state.last_clean = time.time()
        return removed

    def _loop(self):
        was_running = False
        while not self._stop.is_set():
            try:
                current = bool(self._running_probe())
            except OSError as exc:
                self.state.last_error = str(exc)
                current = False
            if was_running and not current:
                if self.settle_seconds:
                    self._sleep(self.settle_seconds)
                try:
                    self.clean_once()
                    if self._on_after_clean is not None:
                        try:
                            self._on_after_clean()
                        except Exception:
                            pass
                except OSError as exc:
                    self.state.last_error = str(exc)
            was_running = current
            self._stop.wait(self.poll_seconds)
