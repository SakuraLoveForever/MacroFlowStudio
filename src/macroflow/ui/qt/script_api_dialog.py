"""脚本函数说明窗口：左侧分类列表，右侧签名 / 作用 / 用法。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QVBoxLayout,
)

from .script_api_reference import entries
from .widgets.common import ghost_button, primary_button
from .widgets.dialog import fit_dialog


class ScriptApiDialog(QDialog):
    """把 ctx 的可用函数按分类列出来，带搜索和示例。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("脚本函数说明")
        self.setWindowModality(Qt.WindowModal)
        self._entries = entries()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        self.search = QLineEdit(self)
        self.search.setPlaceholderText("搜索函数名或关键字，例如 navigate、摸金、页面")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        layout.addWidget(self.search)

        body = QHBoxLayout()
        body.setSpacing(10)
        self.list = QListWidget(self)
        self.list.setFixedWidth(220)
        self.list.currentItemChanged.connect(self._show_current)
        body.addWidget(self.list)

        self.detail = QPlainTextEdit(self)
        self.detail.setReadOnly(True)
        self.detail.setFont(QFont("Consolas", 10))
        body.addWidget(self.detail, 1)
        layout.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addWidget(ghost_button("复制用法", self._copy_usage))
        footer.addStretch(1)
        footer.addWidget(primary_button("关闭", self.accept))
        layout.addLayout(footer)

        self._fill()
        fit_dialog(self, width=860, height=560, focus=False)
        # fit_dialog 现在按内容收高，这里是固定两栏阅读窗口：给个下限，别缩成一条缝。
        self.resize(max(self.width(), 860), max(self.height(), 560))

    # ---- internals -------------------------------------------------
    def _fill(self) -> None:
        self.list.clear()
        first = None
        for title, rows in self._entries:
            header = QListWidgetItem(title)
            header.setFlags(Qt.NoItemFlags)
            header.setData(Qt.UserRole, None)
            font = header.font()
            font.setBold(True)
            header.setFont(font)
            self.list.addItem(header)
            for name, signature, summary, usage in rows:
                item = QListWidgetItem(f"  {name}")
                item.setData(Qt.UserRole, (name, signature, summary, usage))
                self.list.addItem(item)
                if first is None:
                    first = item
        if first is not None:
            self.list.setCurrentItem(first)

    def _apply_filter(self, text: str) -> None:
        keyword = text.strip().casefold()
        visible_header = None
        header_has_child = False
        for index in range(self.list.count()):
            item = self.list.item(index)
            payload = item.data(Qt.UserRole)
            if payload is None:
                if visible_header is not None:
                    visible_header.setHidden(not header_has_child)
                visible_header = item
                header_has_child = False
                continue
            name, signature, summary, usage = payload
            haystack = f"{name} {signature} {summary} {usage}".casefold()
            matched = not keyword or keyword in haystack
            item.setHidden(not matched)
            header_has_child = header_has_child or matched
        if visible_header is not None:
            visible_header.setHidden(not header_has_child)
        for index in range(self.list.count()):
            item = self.list.item(index)
            if not item.isHidden() and item.data(Qt.UserRole) is not None:
                self.list.setCurrentItem(item)
                break

    def _show_current(self, current, _previous=None) -> None:
        payload = current.data(Qt.UserRole) if current is not None else None
        if payload is None:
            self.detail.setPlainText("")
            return
        name, signature, summary, usage = payload
        blocks = [f"ctx.{name}()", "", signature, "", "作用", summary]
        if usage:
            blocks += ["", "用法", usage]
        self.detail.setPlainText("\n".join(blocks))

    def _copy_usage(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.detail.toPlainText())


def show_script_api(parent=None) -> None:
    dialog = ScriptApiDialog(parent)
    dialog.exec()
    dialog.deleteLater()