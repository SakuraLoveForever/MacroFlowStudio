"""Search existing workbench actions and inspect the current execution."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPalette
from PySide6.QtWidgets import (QDialog, QLabel, QListWidget, QListWidgetItem, QStyledItemDelegate,
                              QStyle, QStyleOptionViewItem, QVBoxLayout, QWidget)

from ..motion import animate_dialog_pop
from ..theme import FONT_FAMILY, PALETTE
from ..controls import CHECK_ACCENT
from .search import SearchField

from macroflow.services.actions import trace_action_text


_COMMAND_LIST_STYLE = """
QListWidget { background: transparent; border: none; outline: none;
              selection-background-color: transparent; alternate-background-color: transparent; padding: 4px; }
QListWidget::item { background: transparent; border: 0px; padding: 3px 11px; height: 35px; color: white; }
"""


@dataclass(frozen=True, slots=True)
class StudioCommand:
    key: str
    label: str
    category: str
    icon: QIcon


class CommandItemDelegate(QStyledItemDelegate):
    """Command rows keep their pixel font, breathing room and selection marker."""

    def __init__(self, parent):
        super().__init__(parent)
        self._pressed_row = -1
        parent.pressed.connect(self._press_row)
        parent.viewport().installEventFilter(self)

    def _press_row(self, index):
        self._pressed_row = index.row()
        self.parent().viewport().update()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress and event.button() == Qt.RightButton:
            self._pressed_row = self.parent().indexAt(event.position().toPoint()).row()
            self.parent().viewport().update()
            return True
        if event.type() == QEvent.MouseButtonRelease:
            self._pressed_row = -1
            self.parent().viewport().update()
            return event.button() == Qt.RightButton
        return False

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        font = index.data(Qt.FontRole)
        if font is None:
            font = QFont(FONT_FAMILY)
            font.setPixelSize(13)
        option.font = font
        option.fontMetrics = QFontMetrics(font)
        option.palette.setColor(QPalette.Text, QColor('white'))
        option.palette.setColor(QPalette.HighlightedText, QColor('white'))

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        return QSize(hint.width(), hint.height() + 4)

    def paint(self, painter, option, index):
        content = QStyleOptionViewItem(option)
        self.initStyleOption(content, index)
        content.rect = content.rect.adjusted(0, 2, 0, -2)
        selected = bool(content.state & QStyle.State_Selected)
        hovered = bool(content.state & QStyle.State_MouseOver)
        pressed = self._pressed_row == index.row()
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        if selected or hovered or pressed:
            if selected:
                painter.setBrush(QColor(PALETTE.accent_soft))
            else:
                alpha = 20 if pressed else 26
                painter.setBrush(QColor(255, 255, 255, alpha))
            painter.drawRoundedRect(QRectF(content.rect), 7, 7)
        if selected and self.parent().horizontalScrollBar().value() == 0:
            marker = QRectF(content.rect)
            marker.setWidth(3)
            inset = round(marker.height() * (0.35 if pressed else 0.257))
            marker.adjust(0, inset, 0, -inset)
            painter.setBrush(QColor(CHECK_ACCENT))
            painter.drawRoundedRect(marker, 1.5, 1.5)
        painter.restore()
        # Qt still draws icons, elision, text and focus, without a flat state fill.
        content.state &= ~(QStyle.State_Selected | QStyle.State_MouseOver)
        super().paint(painter, content, index)


class CommandPalette(QDialog):
    def __init__(self, commands: tuple[StudioCommand, ...], parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("命令面板")
        self.setObjectName("StudioCommandPalette")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(min(540, max(280, parent.width() - 32)), min(360, max(220, parent.height() - 32)))
        self._commands = commands
        self.command = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 10)
        layout.setSpacing(8)
        self.search = SearchField(self)
        self.search.setPlaceholderText("搜索命令、页面或动作")
        self.search.setAccessibleName("搜索命令")
        self.results = QListWidget(self)
        self.results.setStyleSheet(_COMMAND_LIST_STYLE)
        self.results.setItemDelegate(CommandItemDelegate(self.results))
        self.results.setMouseTracking(True)
        self.results.setAccessibleName("命令结果")
        self.empty = QLabel("没有匹配的命令", self)
        self.empty.setObjectName("Muted")
        self.hint = QLabel("↑↓ 选择   ·   Enter 执行   ·   Esc 关闭", self)
        self.hint.setObjectName("CommandPaletteHint")
        layout.addWidget(self.search)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.empty)
        layout.addWidget(self.hint)

        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        self.results.itemActivated.connect(self._choose)
        self.results.itemClicked.connect(self._choose)
        self._filter("")
        self.search.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        animate_dialog_pop(self)

    def _filter(self, query: str) -> None:
        terms = query.casefold().split()
        self.results.clear()
        for command in self._commands:
            search_text = f"{command.label} {command.category} {command.key}".casefold()
            if all(term in search_text for term in terms):
                item = QListWidgetItem(command.icon, f"{command.label}  ·  {command.category}")
                item.setData(Qt.UserRole, command.key)
                self.results.addItem(item)
        has_results = self.results.count() > 0
        self.results.setVisible(has_results)
        self.empty.setVisible(not has_results)
        if has_results:
            self.results.setCurrentRow(0)

    def _choose(self, item) -> None:
        if item is not None and self.command is None:
            self.command = item.data(Qt.UserRole)
            self.accept()

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self._choose(self.results.currentItem())
                return True
            if event.key() in (Qt.Key_Up, Qt.Key_Down) and self.results.count():
                delta = 1 if event.key() == Qt.Key_Down else -1
                row = (self.results.currentRow() + delta) % self.results.count()
                self.results.setCurrentRow(row)
                return True
        return super().eventFilter(watched, event)


@dataclass(slots=True)
class ScriptExecution:
    phase: str = "idle"
    detail: str = ""

    def apply(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "started":
            self.phase = "running"
            self.detail = str(event.get("text") or "准备执行")
        elif kind == "action_started" and self.phase in {"running", "paused"}:
            row = int(event.get("index", 0)) + 1
            total = int(event.get("total", 0))
            position = f"第 {row} / {total} 个动作" if total else f"第 {row} 个动作"
            if event.get("depth", 0):
                position = f"子脚本 · {position}"
            self.detail = f"{position} · {trace_action_text(event)}"
        elif kind == "paused" and self.phase in {"running", "paused"}:
            self.phase = "paused" if event.get("paused") else "running"
        elif kind == "finished" and event.get("last_run", True):
            if self.phase != "stopped":
                self.phase = "completed" if event.get("ok") else "failed"
            self.detail = str(event.get("detail") or "")
        elif kind == "stopped":
            self.phase, self.detail = "stopped", "执行已停止"
