"""Filled severity labels for the native log table."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter
from PySide6.QtWidgets import QStyleOptionViewItem
from .widgets.table import TableItemDelegate
from .theme import PALETTE


LOG_LEVEL_ROLE = Qt.ItemDataRole.UserRole + 1
LOG_LEVELS = {
    "info": ("信息", "#35526B", "#E9F4FE"),
    "success": ("完成", "#325943", "#E6F6EA"),
    "warning": ("警告", "#705025", "#FFF1D0"),
    "error": ("错误", "#753F3B", "#FFEDE9"),
}


class LogItemDelegate(TableItemDelegate):
    def row_background(self, index, selected, hovered, pressed):
        if selected:
            return QBrush(QColor(PALETTE.accent_soft))
        return super().row_background(index, selected, hovered, pressed)

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.font = self.parent().font()
        if index.column() == 1:
            option.text = ""

    def paint(self, painter, option, index):
        super().paint(painter, QStyleOptionViewItem(option), index)
        if index.column() != 1:
            return
        label, background, foreground = LOG_LEVELS[index.data(LOG_LEVEL_ROLE)]
        width = min(44, option.rect.width() - 12)
        height = min(21, option.rect.height() - 4)
        chip = QRectF(option.rect.x() + 7, option.rect.center().y() - height / 2, width, height)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(chip, 4, 4)
        painter.setFont(self.parent().font())
        painter.setPen(QColor(foreground))
        painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()
