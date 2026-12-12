"""Shared file actions for Qt document editors."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QProcess

from macroflow.services.session import ScriptSession, WorkflowSession
from .widgets import NoticeBanner


def open_document_in_notepad(
    session: ScriptSession | WorkflowSession | None,
    banner: NoticeBanner,
    *,
    document_name: str,
    reopen_hint: str,
) -> None:
    if session is None:
        banner.show_message(f"请先打开{document_name}。", "warning")
        return
    path = session.path
    if path is None or session.dirty:
        banner.show_message(f"请先保存当前{document_name}，再用记事本编辑。", "warning")
        return

    try:
        if not path.is_file():
            raise FileNotFoundError(f"{document_name}文件不存在：{path}")
    except OSError as exc:
        banner.show_message(str(exc), "error", 6000)
        return

    open_file_in_notepad(path, banner, reopen_hint=reopen_hint)


def open_file_in_notepad(path: Path, banner: NoticeBanner, *, reopen_hint: str) -> bool:
    notepad = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"
    opened, _ = QProcess.startDetached(str(notepad), [str(path)])
    if not opened:
        banner.show_message("无法启动记事本。", "error", 6000)
        return False
    banner.show_message(reopen_hint, "info", 6000)
    return True
