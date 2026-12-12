"""Recorder lifecycle with plain callbacks for the Qt shell."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from macroflow.input.recorder import MacroRecorder


class RecordingService:
    def __init__(self, on_event: Callable[[dict[str, Any]], None] | None = None):
        self.on_event = on_event
        self.recorder = MacroRecorder()
        self._lock = threading.RLock()
        self._started_at = 0.0
        self._last_emit = 0.0

    def _emit(self, kind: str, **payload: Any) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"kind": kind, **payload})
        except Exception:
            pass

    @property
    def running(self) -> bool:
        return bool(self.recorder.running)

    @property
    def actions(self) -> list[dict]:
        return list(self.recorder.actions)

    @property
    def elapsed(self) -> float:
        return max(0.0, time.perf_counter() - self._started_at) if self.running else 0.0

    def start(self, *, mode: str = "absolute", target_hwnd: int | None = None,
              target_relative_enabled: bool = True,
              relative_requires_center_lock: bool = False,
              filter_vks: set[int] | None = None) -> None:
        with self._lock:
            if self.running:
                return
            self._started_at = time.perf_counter()
            self.recorder.start(
                mode=mode,
                target_hwnd=target_hwnd,
                target_relative_enabled=target_relative_enabled,
                relative_requires_center_lock=relative_requires_center_lock,
                filter_vks=filter_vks,
            )
            self._emit("recording_started", mode=mode)

    def set_filter_vks(self, filter_vks: set[int] | None) -> None:
        """正在录制时改绑定要立刻生效：recorder 拿到的是 start() 时的拷贝。

        不刷新的话，录制中新绑或解绑的键仍然按旧集合吞掉/录进去，录出来的
        脚本里就混进了不该有的按键。
        """
        if self.running:
            self.recorder.set_filter_vks(filter_vks)

    def stop(self, *, max_wait: float = 5.0) -> dict[str, Any]:
        with self._lock:
            if not self.running:
                return {"actions": [], "elapsed": self.elapsed, "unsupported_buttons": []}
            # recorder.stop() 第一件事就是落 running；下面的等待是给监听线程
            # 收尾留时间，不是判重入。
            self.recorder.stop()
            deadline = time.monotonic() + max_wait
            while self.running and time.monotonic() < deadline:
                time.sleep(0.02)
            actions = [dict(action) for action in list(self.recorder.actions) if isinstance(action, dict)]
            elapsed = self.elapsed
            self._emit("recording_stopped", actions=len(actions), elapsed=elapsed)
            return {
                "actions": actions,
                "elapsed": elapsed,
                "unsupported_buttons": sorted(getattr(self.recorder, "unsupported_buttons", set())),
                "limit_reached": bool(getattr(self.recorder, "limit_reached", False)),
            }

    def tick(self) -> dict[str, Any]:
        """Emit a throttled progress event; UI calls this only while recording."""
        now = time.perf_counter()
        if now - self._last_emit >= 0.25:
            self._last_emit = now
            self._emit("recording_progress", elapsed=self.elapsed,
                       actions=len(self.recorder.actions))
        return {"elapsed": self.elapsed, "actions": len(self.recorder.actions)}