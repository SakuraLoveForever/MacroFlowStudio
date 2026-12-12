"""A fixed-width execution button painted into each runnable table row."""
from PySide6.QtCore import QEvent, QPersistentModelIndex, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPolygon
from PySide6.QtWidgets import QHeaderView, QStyle, QStyledItemDelegate

from ..theme import PALETTE


class RowRunDelegate(QStyledItemDelegate):
    COLUMN_WIDTH = 24
    BUTTON_SIZE = 20

    def __init__(self, view, column, *, after, can_run, run):
        super().__init__(view)
        self._can_run = can_run
        self._run = run
        self._pressed = QPersistentModelIndex()
        view.run_column = column
        view.setItemDelegateForColumn(column, self)
        view.setMouseTracking(True)
        header = view.horizontalHeader()
        header.setMinimumSectionSize(min(header.minimumSectionSize(), self.COLUMN_WIDTH))
        header.setSectionResizeMode(column, QHeaderView.Fixed)
        header.resizeSection(column, self.COLUMN_WIDTH)
        header.moveSection(header.visualIndex(column), header.visualIndex(after) + 1)

    @classmethod
    def _button_rect(cls, rect):
        size = cls.BUTTON_SIZE
        button = QRect(0, 0, size, min(size, rect.height()))
        button.moveCenter(rect.center())
        return button

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        rect = self._button_rect(option.rect)
        enabled = self._can_run(index)
        hot = enabled and bool(option.state & (QStyle.State_MouseOver | QStyle.State_HasFocus))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor(PALETTE.accent if hot else PALETTE.border))
        painter.setBrush(QColor(PALETTE.accent_soft if hot else PALETTE.sidebar))
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 3, 3)
        center = rect.center()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(PALETTE.accent if enabled else PALETTE.border_strong))
        triangle = QPolygon([center + QPoint(-2, -5), center + QPoint(-2, 5), center + QPoint(5, 0)])
        painter.drawPolygon(triangle)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        kind = event.type()
        if kind == QEvent.KeyPress and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            if self._can_run(index) and not event.isAutoRepeat():
                self._run(index)
            return True
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            if event.button() != Qt.LeftButton:
                return False
            inside = self._button_rect(option.rect).contains(event.position().toPoint())
            if kind == QEvent.MouseButtonPress:
                self._pressed = (QPersistentModelIndex(index) if inside and self._can_run(index)
                                 else QPersistentModelIndex())
                # Qt asks the delegate before applying its native row selection.
                return False
            elif kind == QEvent.MouseButtonRelease:
                fire = self._pressed == index and inside and self._can_run(index)
                self._pressed = QPersistentModelIndex()
                if fire:
                    self._run(index)
                return fire
            return True
        return False

    def helpEvent(self, event, view, option, index):
        if self._can_run(index) and self._button_rect(option.rect).contains(event.pos()):
            return super().helpEvent(event, view, option, index)
        return False
