"""Internal row dragging; mutations remain in the page/session undo path."""
from PySide6.QtCore import QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QApplication, QTableView

from .table import SelectionTableView


def reorder_rows(items, rows, boundary):
    selected = sorted({row for row in rows if 0 <= row < len(items)})
    if not selected:
        return list(items), []
    boundary = max(0, min(boundary, len(items)))
    target = boundary - sum(row < boundary for row in selected)
    chosen = set(selected)
    remaining = [item for row, item in enumerate(items) if row not in chosen]
    remaining[target:target] = [items[row] for row in selected]
    return remaining, list(range(target, target + len(selected)))


class _RowReordering:
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.run_column = None
        self._press = QPoint()
        self._drag_rows = []

    def mousePressEvent(self, event):
        position = event.position().toPoint()
        self._press = None if self.indexAt(position).column() == self.run_column else position
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._press is not None and event.buttons() & Qt.LeftButton
                and (event.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance()):
            self._drag_rows = sorted(index.row() for index in self.selectionModel().selectedRows())
            if self._drag_rows:
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData('application/x-macroflow-rows', b'rows')
                drag.setMimeData(mime)
                drag.exec(Qt.MoveAction)
                self._drag_rows = []
                return
        super().mouseMoveEvent(event)

    def dragEnterEvent(self, event):
        if event.source() is self:
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.source() is self:
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.source() is not self or not self._drag_rows:
            event.ignore()
            return
        index = self.indexAt(event.position().toPoint())
        boundary = self.model().rowCount()
        if index.isValid():
            boundary = index.row() + int(event.position().y() > self.visualRect(index).center().y())
        self.rowsDropped.emit(self._drag_rows, boundary)
        event.acceptProposedAction()


class ReorderTableView(_RowReordering, QTableView):
    rowsDropped = Signal(list, int)


class ReorderSelectionTableView(_RowReordering, SelectionTableView):
    rowsDropped = Signal(list, int)
