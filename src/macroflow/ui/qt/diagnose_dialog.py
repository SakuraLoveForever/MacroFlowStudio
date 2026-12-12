"""Secondary window for a resident-service diagnosis report."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout,
)

from .widgets.common import ghost_button, primary_button, standard_button
from .widgets.dialog import fit_dialog


class DiagnoseDialog(QDialog):
    """只读报告窗口：一行一条，可刷新、可整段复制，高度跟着行数走。"""

    def __init__(self, title: str, lines=None, parent=None, *,
                 provider: Callable[[], list[str]] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self._provider = provider
        rows = [str(line) for line in (lines or [])]
        if not rows and provider is not None:
            rows = self._collect()
        self._rows = rows
        self._text = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        self.view = QPlainTextEdit(self)
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setFont(QFont("Consolas", 10))
        layout.addWidget(self.view, 1)

        footer = QHBoxLayout()
        self.refresh_button = standard_button("刷新", self.refresh)
        self.refresh_button.setToolTip("重新读一遍微端目录、代理、进程和窗口状态")
        footer.addWidget(self.refresh_button)
        footer.addWidget(ghost_button("复制全部", self._copy))
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        footer.addWidget(primary_button("关闭", self.accept))
        layout.addLayout(footer)

        self._apply_rows(rows)
        fit_dialog(self, width=560, focus=False)
        self._resize_to_rows()

    # ---- internals -------------------------------------------------
    def _collect(self) -> list[str]:
        try:
            return [str(line) for line in (self._provider() if self._provider else [])]
        except Exception as exc:  # noqa: BLE001 - 刷新失败也要显示原因
            return [f"刷新失败：{exc}"]

    def _apply_rows(self, rows) -> None:
        self._rows = [str(line) for line in rows] or ["（没有诊断信息）"]
        self._text = "\n".join(self._rows)
        self.view.setPlainText(self._text)
        from time import strftime

        self.status_label.setText("更新于 " + strftime("%H:%M:%S"))

    def _resize_to_rows(self) -> None:
        line_height = self.view.fontMetrics().lineSpacing()
        height = min(max(line_height * len(self._rows) + 96, 200), 520)
        self.resize(self.width(), height)

    def refresh(self) -> str:
        """重新跑一遍诊断，报告与窗口高度一起更新；返回最新文本。"""
        self._apply_rows(self._collect())
        self._resize_to_rows()
        return self._text

    def report(self) -> str:
        return self._text

    def _copy(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._text)


def show_diagnosis(parent, title: str, lines=None, *, provider=None) -> None:
    dialog = DiagnoseDialog(title, lines, parent, provider=provider)
    dialog.exec()
    dialog.deleteLater()