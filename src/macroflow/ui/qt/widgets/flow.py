# Copyright (C) 2013 Riverbank Computing Limited.
# Copyright (C) 2022 The Qt Company Ltd.
# SPDX-License-Identifier: BSD-3-Clause
"""Adapted from Qt's widgets/layouts/flowlayout example.

Source: https://github.com/pyside/pyside-setup/blob/dev/examples/widgets/layouts/flowlayout/flowlayout.py
Changes: explicit spacing/margins, hidden-item handling, full preferred sizes,
vertically centered rows.
See docs/licenses/qt-flowlayout-BSD-3-Clause.txt.
"""
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout


class FlowLayout(QLayout):
    """Content-sized controls which wrap instead of squeezing their labels."""

    def __init__(self, parent=None, *, spacing=6):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def insertWidget(self, index, widget):
        self.addWidget(widget)
        self._items.insert(index, self._items.pop())
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), measure=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect)

    def sizeHint(self):
        items = [item.sizeHint() for item in self._items if not item.isEmpty()]
        margins = self.contentsMargins()
        return QSize(sum(size.width() for size in items) + max(0, len(items) - 1) * self.spacing()
                     + margins.left() + margins.right(),
                     max((size.height() for size in items), default=0) + margins.top() + margins.bottom())

    def minimumSize(self):
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect, measure=False):
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height = area.x(), area.y(), 0
        line = []

        def place_line():
            if not measure:
                for entry, left, size in line:
                    top = y + (line_height - size.height()) // 2
                    entry.setGeometry(QRect(QPoint(left, top), size))

        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint().expandedTo(item.minimumSize())
            size.setWidth(max(item.minimumSize().width(), min(size.width(), area.width())))
            if item.hasHeightForWidth():
                size.setHeight(max(size.height(), item.heightForWidth(size.width())))
            if x + size.width() > area.right() + 1 and line_height:
                place_line()
                line.clear()
                x = area.x()
                y += line_height + self.spacing()
                line_height = 0
            line.append((item, x, size))
            x += size.width() + self.spacing()
            line_height = max(line_height, size.height())
        place_line()
        return y + line_height - rect.y() + margins.bottom()
