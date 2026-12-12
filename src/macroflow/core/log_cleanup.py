"""Log retention scheduling and worker lifecycle, independent of Qt."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

from macroflow.core.log_preferences import log_cleanup_due, log_preferences


class LogCleanupService:
    """Run cleanup off-thread and apply delivered results on the owning thread."""

    def __init__(self, settings: dict, store, *, finished: Callable[[float, str], None],
                 save_settings: Callable[[], None], report_error: Callable[[str], None]) -> None:
        self.settings = settings
        self.store = store
        self.finished = finished
        self.save_settings = save_settings
        self.report_error = report_error
        self.closing = False
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def check(self, *, now=None) -> None:
        if self.closing or not log_cleanup_due(self.settings, now=now):
            return
        if self.thread is not None and self.thread.is_alive():
            return
        days = log_preferences(self.settings)['cleanup_days']

        def cleanup():
            if self.stop_event.is_set():
                return
            error = ''
            try:
                self.store.cleanup_old_logs(days, stop_event=self.stop_event)
            except Exception as exc:
                error = str(exc)
            if self.closing or self.stop_event.is_set():
                return
            try:
                self.finished(time.time(), error)
            except RuntimeError:
                pass  # The owning Qt context may have been destroyed during shutdown.

        self.thread = threading.Thread(target=cleanup, name='MacroFlowLogCleanup', daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.closing = True
        self.stop_event.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

    def finish(self, finished_at: float, error: str) -> None:
        """Accept a result delivered by the UI bridge; workers never persist settings."""
        if self.closing:
            return
        if error:
            self.report_error(f'日志自动清理失败：{error}')
            return
        self.settings['log_last_cleanup_at'] = finished_at
        self.save_settings()
