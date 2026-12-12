"""Native row selection and project-owned table painting."""
from PySide6.QtCore import QEvent, QItemSelectionModel, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QAbstractItemView, QStyle, QStyleOptionViewItem, QTableView

from ..controls import CHECK_ACCENT, ElidedTextDelegate, draw_check_indicator


class SelectionTableView(QTableView):
    """Checkbox edits and selected-row context menus preserve the selection."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover_row = self._pressed_row = -1
        self.setObjectName('StudioTable')
        self.setShowGrid(False)
        self.setMouseTracking(True)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.horizontalHeader().setHighlightSections(False)
        self.verticalHeader().setHighlightSections(False)
        self.verticalHeader().setDefaultSectionSize(38)

    def selectionCommand(self, index, event=None):
        if event is not None and event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            if event.button() == Qt.RightButton and self.selectionModel().isSelected(index):
                return QItemSelectionModel.NoUpdate
            if event.button() == Qt.LeftButton and index.data(Qt.CheckStateRole) is not None:
                delegate = self.itemDelegateForIndex(index)
                if delegate.check_rect(self.visualRect(index)).contains(event.position().toPoint()):
                    return QItemSelectionModel.NoUpdate
        return super().selectionCommand(index, event)

    def mouseMoveEvent(self, event):
        self._set_hover_row(self.indexAt(event.position().toPoint()).row())
        super().mouseMoveEvent(event)

    def _set_hover_row(self, row):
        if row == self._hover_row:
            return
        previous, self._hover_row = self._hover_row, row
        viewport = self.viewport()
        for changed in (previous, row):
            if changed >= 0:
                rect = QRect(0, self.rowViewportPosition(changed),
                             viewport.width(), self.rowHeight(changed)).intersected(viewport.rect())
                if not rect.isEmpty():
                    viewport.update(rect)

    def mousePressEvent(self, event):
        self._pressed_row = self.indexAt(event.position().toPoint()).row()
        super().mousePressEvent(event)
        self.viewport().update()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._pressed_row = -1
        self.viewport().update()

    def leaveEvent(self, event):
        self._set_hover_row(-1)
        super().leaveEvent(event)


class TableItemDelegate(ElidedTextDelegate):
    """Draw one clipped, rounded row, then let Qt draw cell content and focus."""

    @staticmethod
    def check_rect(rect):
        check = QRect(0, 0, 19, 19)
        check.moveCenter(rect.center())
        check.moveLeft(rect.left() + 15)
        return check

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.font = self.parent().font()
        option.fontMetrics = QFontMetrics(option.font)
        foreground = index.data(Qt.ForegroundRole)
        color = QBrush(foreground).color() if foreground is not None else QColor('white')
        option.palette.setColor(QPalette.Text, color)
        option.palette.setColor(QPalette.HighlightedText, color)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), size.height() + 4)

    def row_background(self, index, selected, hovered, pressed):
        background = index.data(Qt.BackgroundRole)
        if background is not None:
            return QBrush(background)
        alpha = (15 if pressed else 25 if hovered else 17) if selected else (9 if pressed else 12 if hovered else 0)
        return QBrush(QColor(255, 255, 255, alpha))

    def paint(self, painter, option, index):
        view = self.parent()
        content = QStyleOptionViewItem(option)
        self.initStyleOption(content, index)
        content.rect = content.rect.adjusted(0, 2, 0, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = view._hover_row == index.row()
        pressed = view._pressed_row == index.row()
        row_rect = QRect()
        for column in range(index.model().columnCount(index.parent())):
            if not view.isColumnHidden(column):
                row_rect = row_rect.united(view.visualRect(index.siblingAtColumn(column)))
        row_rect = QRectF(row_rect.adjusted(4, 2, -4, -2))
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.row_background(index, selected, hovered, pressed))
        painter.drawRoundedRect(row_rect, 5, 5)
        if selected and index.column() == 0 and view.horizontalScrollBar().value() == 0:
            marker = QRectF(row_rect)
            marker.setWidth(3)
            inset = round(marker.height() * (0.35 if pressed else 0.257))
            marker.adjust(0, inset, 0, -inset)
            painter.setBrush(QColor(CHECK_ACCENT))
            painter.drawRoundedRect(marker, 1.5, 1.5)
        style = view.style()
        if index.data(Qt.CheckStateRole) is not None:
            state = index.data(Qt.CheckStateRole)
            checked = state != Qt.Unchecked
            draw_check_indicator(painter, self.check_rect(option.rect), state,
                QColor(CHECK_ACCENT) if checked else QColor(0, 0, 0, 26),
                QColor(CHECK_ACCENT) if checked else QColor(255, 255, 255, 142))
            content.features &= ~QStyleOptionViewItem.HasCheckIndicator
        content.state &= ~(QStyle.State_Selected | QStyle.State_MouseOver | QStyle.State_Sunken)
        content.backgroundBrush = QBrush(Qt.NoBrush)
        style.drawControl(QStyle.CE_ItemViewItem, content, painter, view)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if index.data(Qt.CheckStateRole) is None:
            return super().editorEvent(event, model, option, index)
        flags = model.flags(index)
        if not (flags & Qt.ItemIsUserCheckable and flags & Qt.ItemIsEnabled
                and option.state & QStyle.State_Enabled):
            return False
        kind = event.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            if event.button() != Qt.LeftButton or not self.check_rect(option.rect).contains(event.position().toPoint()):
                return False
            if kind != QEvent.MouseButtonRelease:
                # Press still reaches Qt's row-selection/drag path; release edits once.
                return kind == QEvent.MouseButtonDblClick
        elif kind != QEvent.KeyPress or event.key() not in (Qt.Key_Space, Qt.Key_Select):
            return False
        state = Qt.Unchecked if index.data(Qt.CheckStateRole) == Qt.Checked else Qt.Checked
        return model.setData(index, state, Qt.CheckStateRole)
