"""Session log files: event, execution-detail and global-module streams.

The Qt UI shows three consoles and keeps three files per session, matching the
old Tk client: MacroFlow_*.log (events, repeated lines merged),
MacroFlow_trace_*.log (one line per executed action) and
MacroFlow_global_*.log (workflow/script global-module events).
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from pathlib import Path

from macroflow.core import storage
from macroflow.core.log_preferences import LOG_CLEANUP_DAYS

EVENT_LOG_HEADER = (
    "# 事件日志：脚本/工作流边界、识别命中、输入与窗口状态变化、异常。\n"
    "# 30 秒内完全相同的消息合并成一行并标注次数；逐行执行细节见同目录 "
    "MacroFlow_trace_*.log。\n"
)
TRACE_LOG_HEADER = "# 执行明细：每执行一行脚本动作写一条；模块/识别内部细节以 “└ ” 开头。\n"
GLOBAL_LOG_HEADER = "# 全局模块：工作流全局与脚本全局的识别/触发/执行记录。\n"

DEDUP_WINDOW_MS = 30000


class SessionLogStore:
    """Write the three session logs and return the lines the console shows."""

    def __init__(self, logs_dir=None, *, now=None, clock=time.perf_counter) -> None:
        started = now or datetime.now()
        root = Path(logs_dir) if logs_dir else Path(storage.BASE_DIR) / "logs"
        self.root = root
        folder = root / started.strftime("%Y-%m-%d")
        stamp = started.strftime("%H-%M-%S-%f")[:-3] + "_" + str(os.getpid())
        self.directory = folder
        self.event_path = folder / ("MacroFlow_" + stamp + ".log")
        self.trace_path = folder / ("MacroFlow_trace_" + stamp + ".log")
        self.global_path = folder / ("MacroFlow_global_" + stamp + ".log")
        self._lock = threading.Lock()
        self._clock = clock
        self._dedup_text = ""
        self._dedup_line = ""
        self._dedup_count = 0
        self._dedup_since = 0.0

    def cleanup_old_logs(self, days: int, *, now=None, stop_event=None) -> list[Path]:
        """Remove expired log files below this log root, excluding this session."""
        if type(days) is not int or days not in LOG_CLEANUP_DAYS:
            raise ValueError('日志清理周期须为 1、3 或 7 天')
        if not self.root.exists() or self.root.is_symlink() or self.root.is_junction():
            return []
        root = self.root.resolve()
        protected = {path.resolve() for path in (self.event_path, self.trace_path, self.global_path)}
        cutoff = (time.time() if now is None else now) - days * 86400
        removed = []
        for directory, folders, files in os.walk(root, followlinks=False):
            if stop_event is not None and stop_event.is_set():
                return removed
            folders[:] = [name for name in folders
                          if not (Path(directory) / name).is_symlink()
                          and not (Path(directory) / name).is_junction()]
            for name in files:
                path = Path(directory) / name
                if path.suffix.lower() != '.log' or path.is_symlink():
                    continue
                try:
                    resolved = path.resolve()
                    if (not resolved.is_relative_to(root) or resolved in protected
                            or not path.is_file() or path.stat().st_mtime >= cutoff):
                        continue
                    if stop_event is not None and stop_event.is_set():
                        return removed
                    path.unlink()
                    removed.append(path)
                except FileNotFoundError:
                    continue
        return removed

    # ---- formatting ---------------------------------------------------
    @staticmethod
    def _stamp() -> str:
        return datetime.now().strftime("%H:%M:%S")

    @staticmethod
    def _cursor_text() -> str:
        try:
            from macroflow.input.wininput import get_cursor_pos

            x, y = get_cursor_pos()
        except Exception:  # noqa: BLE001 - headless use has no cursor
            return "[鼠标 ?,?]"
        return "[鼠标 " + str(x) + "," + str(y) + "]"

    def format_event(self, text: str) -> str:
        return "[" + self._stamp() + "] " + self._cursor_text() + " " + str(text).strip() + "\n"

    # ---- writers -------------------------------------------------------
    @staticmethod
    def _append(path: Path, header: str, text: str) -> None:
        if not text:
            return
        try:
            new_file = not path.exists()
            if new_file:
                path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as output:
                if new_file:
                    output.write(header)
                output.write(text)
        except OSError:
            pass

    def _pending(self) -> str:
        if self._dedup_count <= 1 or not self._dedup_text:
            return ""
        return ("    ↳ 上一行（" + self._dedup_line.strip() + "）重复 "
                + str(self._dedup_count - 1) + " 次，已合并\n")

    def event(self, text: str) -> str:
        """Append one event; repeats within 30s collapse into a count line."""
        message = str(text).strip()
        if not message:
            return ""
        line = self.format_event(message)
        now = self._clock()
        with self._lock:
            if (message == self._dedup_text
                    and (now - self._dedup_since) * 1000 < DEDUP_WINDOW_MS):
                self._dedup_count += 1
                self._dedup_line = line
                return ""
            pending = self._pending()
            self._dedup_text = message
            self._dedup_line = line
            self._dedup_count = 1
            self._dedup_since = now
            self._append(self.event_path, EVENT_LOG_HEADER, pending + line)
            return pending + line

    def trace(self, text: str, *, module_detail: bool = False) -> str:
        body = str(text).rstrip()
        if not body.strip():
            return ""
        line = ("└ " if module_detail else "") + body
        rendered = "[" + self._stamp() + "] " + line + "\n"
        with self._lock:
            self._append(self.trace_path, TRACE_LOG_HEADER, rendered)
        return rendered.rstrip("\n")

    def action_trace(self, event: dict, summary) -> str:
        """Render one executed action row for the execution-detail console."""
        try:
            index = int(event.get("index", 0)) + 1
            total = int(event.get("total", 0))
        except (TypeError, ValueError):
            index, total = 1, 0
        try:
            kind, detail, _delay = summary(event.get("action") or {})
        except Exception:  # noqa: BLE001 - a broken row must still show up
            kind, detail = "动作", ""
        depth = max(0, int(event.get("depth") or 0))
        script = str(event.get("script") or "")
        parts = [("行 " + str(index) + "/" + str(total)) if total else ("行 " + str(index)), kind]
        if detail:
            parts.append(str(detail))
        if script:
            parts.append("脚本[" + script + "]")
        try:
            elapsed = float(event.get("elapsed_ms") or 0)
            waited = float(event.get("waited_ms") or 0)
        except (TypeError, ValueError):
            elapsed = waited = 0.0
        if waited >= 100:
            parts.append("等待 " + str(round(waited)) + "ms")
        if elapsed >= 50:
            parts.append("耗时 " + str(round(elapsed)) + "ms")
        return self.trace("  " * depth + " · ".join(parts))

    def global_event(self, scope: str, text: str) -> str:
        scope_name = "workflow" if scope == "workflow" else "script"
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        line = stamp + " | " + str(text).strip() + "\n"
        with self._lock:
            self._append(self.global_path, GLOBAL_LOG_HEADER, "[" + scope_name + "] " + line)
        return line.rstrip("\n")

    def flush(self) -> None:
        with self._lock:
            pending = self._pending()
            if not pending:
                return
            self._dedup_text = ""
            self._dedup_count = 0
            self._append(self.event_path, EVENT_LOG_HEADER, pending)
