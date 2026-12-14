"""Secondary window for a resident-service diagnosis report."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .theme import PALETTE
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


_TONE_STYLES = {
    "on": {"bg": "#0F2A23", "border": "#1F6B5A", "fg": "#5EEAD4", "dot": "#34D399"},
    "off": {"bg": "#131C29", "border": "#243247", "fg": "#94A3B8", "dot": "#64748B"},
    "info": {"bg": "#0F2536", "border": "#1E5878", "fg": "#7DD3FC", "dot": "#38BDF8"},
    "warn": {"bg": "#2B210D", "border": "#5E481A", "fg": "#FBBF24", "dot": "#FBBF24"},
    "danger": {"bg": "#2E1520", "border": "#6E2A3B", "fg": "#FDA4AF", "dot": "#FB7185"},
}


def _tone(tone) -> dict:
    return _TONE_STYLES.get(str(tone or "off"), _TONE_STYLES["off"])


class ToolsDiagnoseDialog(QDialog):
    """结构化诊断窗口：分类卡片 + 状态色 pill，一眼看清开/关与异常。"""

    def __init__(self, title: str, report=None, parent=None, *, provider=None) -> None:
        super().__init__(parent)
        self.setObjectName("ToolsDiagnose")
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self._provider = provider
        if not isinstance(report, dict) or not report:
            report = self._collect()
        self._report = report
        self._text = ""
        self.setStyleSheet(
            f"QDialog#ToolsDiagnose {{ background: {PALETTE.bg}; }}"
            "QScrollArea#ToolsScroll { background: transparent; border: none; }"
            "QWidget#ToolsBody { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }"
            "QScrollBar::handle:vertical { background: #2A3A52; border-radius: 4px; min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(14)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        self.eyebrow = QLabel("MICROCLIENT TOOLS  /  DIAGNOSTICS")
        self.eyebrow.setStyleSheet(f"color: {PALETTE.accent}; font-size: 8pt; font-weight: 700;")
        heading.addWidget(self.eyebrow)
        self.title_label = QLabel("微端窗口助手诊断")
        self.title_label.setStyleSheet(f"color: {PALETTE.text}; font-size: 17pt; font-weight: 700;")
        heading.addWidget(self.title_label)
        self.summary_detail = QLabel("")
        self.summary_detail.setWordWrap(True)
        self.summary_detail.setStyleSheet(f"color: {PALETTE.muted}; font-size: 9pt;")
        heading.addWidget(self.summary_detail)
        header.addLayout(heading, 1)
        self.summary_pill = QLabel("未安装")
        self.summary_pill.setAlignment(Qt.AlignCenter)
        self.summary_pill.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        header.addWidget(self.summary_pill, 0, Qt.AlignTop)
        root.addLayout(header)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("ToolsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.refresh_button = standard_button("刷新", self.refresh)
        self.refresh_button.setToolTip("重新读取微端目录、代理、进程、窗口和守护状态")
        footer.addWidget(self.refresh_button)
        footer.addWidget(ghost_button("复制全部", self._copy))
        self.status_label = QLabel("")
        self.status_label.setObjectName("Muted")
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        footer.addWidget(primary_button("关闭", self.accept))
        root.addLayout(footer)

        self._resize_done = False
        self._apply_report(self._report)

    # ---- internals -------------------------------------------------
    def _collect(self) -> dict:
        try:
            report = self._provider() if self._provider else {}
            return report if isinstance(report, dict) else {}
        except Exception as exc:  # noqa: BLE001 - 刷新失败也要显示原因
            message = f"刷新失败：{exc}"
            return {
                "title": "微端窗口助手诊断",
                "summary": {"value": "刷新失败", "tone": "danger", "detail": message},
                "sections": [],
                "lines": [message],
            }

    def _apply_report(self, report) -> None:
        self._report = report if isinstance(report, dict) else {}
        report = self._report
        lines = report.get("lines") or []
        self._text = "\n".join(str(line) for line in lines)
        title = str(report.get("title") or "微端窗口助手诊断")
        self.title_label.setText(title)
        summary = report.get("summary") or {}
        tone = _tone(summary.get("tone"))
        self.summary_pill.setText(str(summary.get("value") or "未知"))
        self.summary_pill.setStyleSheet(
            f"QLabel {{ background: {tone['bg']}; color: {tone['fg']}; border: 1px solid {tone['border']};"
            " border-radius: 13px; padding: 6px 14px; font-size: 10pt; font-weight: 700; }"
        )
        self.summary_detail.setText(str(summary.get("detail") or ""))

        old = self.scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        body = QWidget()
        body.setObjectName("ToolsBody")
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 8, 2)
        column.setSpacing(12)
        for section in report.get("sections") or []:
            column.addWidget(self._build_section(section))
        column.addStretch(1)
        self.scroll.setWidget(body)
        from time import strftime

        self.status_label.setText("更新于 " + strftime("%H:%M:%S"))
        if not self._resize_done:
            self._resize_done = True
            fit_dialog(self, scroll=self.scroll, width=760, height=660, focus=False)

    def _build_section(self, section: dict) -> QFrame:
        frame = QFrame()
        frame.setObjectName("ToolsSection")
        frame.setStyleSheet(
            "QFrame#ToolsSection { background: #121925; border: 1px solid #1E2A3C; border-radius: 12px; }"
        )
        column = QVBoxLayout(frame)
        column.setContentsMargins(14, 12, 14, 14)
        column.setSpacing(9)

        heading = QHBoxLayout()
        heading.setSpacing(8)
        accent = QFrame()
        accent.setFixedSize(3, 14)
        accent.setStyleSheet(f"background: {PALETTE.accent}; border: none; border-radius: 1px;")
        heading.addWidget(accent)
        title = QLabel(str(section.get("title") or ""))
        title.setStyleSheet(f"color: {PALETTE.text}; font-size: 10pt; font-weight: 700; background: transparent;")
        heading.addWidget(title)
        items = list(section.get("items") or [])
        if section.get("layout") == "toggles":
            enabled = sum(1 for item in items if item.get("tone") == "on")
            summary_text = f"{enabled} 开 / {len(items) - enabled} 关"
        else:
            summary_text = f"{len(items)} 项"
        count = QLabel(summary_text)
        count.setStyleSheet(f"color: {PALETTE.muted}; font-size: 8pt; background: transparent;")
        heading.addStretch(1)
        heading.addWidget(count)
        column.addLayout(heading)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        columns = 2
        for index, item in enumerate(items):
            grid.addWidget(self._build_card(item), index // columns, index % columns)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        column.addLayout(grid)
        return frame

    def _build_card(self, item: dict) -> QFrame:
        tone = _tone(item.get("tone"))
        card = QFrame()
        card.setObjectName("ToolsCard")
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        card.setStyleSheet(
            f"QFrame#ToolsCard {{ background: {tone['bg']}; border: 1px solid {tone['border']}; border-radius: 9px; }}"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(11, 9, 10, 9)
        row.setSpacing(9)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {tone['dot']}; font-size: 9pt; background: transparent; border: none;")
        row.addWidget(dot, 0, Qt.AlignTop)
        text_column = QVBoxLayout()
        text_column.setSpacing(2)
        label = QLabel(str(item.get("label") or ""))
        label.setWordWrap(True)
        label.setStyleSheet("color: #E6EDF7; font-size: 9pt; font-weight: 600; background: transparent; border: none;")
        text_column.addWidget(label)
        detail_text = str(item.get("detail") or "").strip()
        if detail_text:
            detail = QLabel(detail_text)
            detail.setWordWrap(True)
            detail.setStyleSheet(f"color: {PALETTE.muted}; font-size: 8pt; background: transparent; border: none;")
            text_column.addWidget(detail)
        row.addLayout(text_column, 1)
        pill = QLabel(str(item.get("value") or ""))
        pill.setAlignment(Qt.AlignCenter)
        pill.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        pill.setStyleSheet(
            f"QLabel {{ background: {tone['bg']}; color: {tone['fg']}; border: 1px solid {tone['border']};"
            " border-radius: 9px; padding: 2px 8px; font-size: 8pt; font-weight: 700; }"
        )
        row.addWidget(pill, 0, Qt.AlignTop)
        return card

    def refresh(self) -> str:
        """重新采集并重绘分类卡片；返回最新纯文本报告。"""
        self._apply_report(self._collect())
        return self._text

    def report(self) -> str:
        return self._text

    def _copy(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._text)


def show_tools_diagnosis(parent, title: str, report=None, *, provider=None) -> None:
    dialog = ToolsDiagnoseDialog(title, report, parent, provider=provider)
    dialog.exec()
    dialog.deleteLater()


def show_diagnosis(parent, title: str, lines=None, *, provider=None) -> None:
    dialog = DiagnoseDialog(title, lines, parent, provider=provider)
    dialog.exec()
    dialog.deleteLater()