"""Adaptive category navigation for the native settings workspace."""
from math import ceil

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QListView, QListWidget, QListWidgetItem, QScrollArea, QSizePolicy, QStackedWidget, QWidget,
)

from ..theme import PALETTE


class CategoryPages(QWidget):
    def __init__(self, accessible_name: str) -> None:
        super().__init__()
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setMinimumWidth(0)
        self.body_layout = QBoxLayout(QBoxLayout.LeftToRight, self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(12)
        self._compact = False
        self._current_row = -1
        self._content_scroll_positions = {}
        self._navigation_offset = 0
        self._reflowing = False
        self.navigation = QListWidget()
        self.navigation.setObjectName("CategoryNavigation")
        self.navigation.setAccessibleName(accessible_name)
        self.navigation.setMinimumWidth(0)
        self.navigation.setMovement(QListView.Static)
        self.navigation.setResizeMode(QListView.Adjust)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setStyleSheet(f"""
            QListWidget#CategoryNavigation {{
                background: {PALETTE.surface}; border: 1px solid {PALETTE.border};
                border-radius: 5px; padding: 5px;
            }}
            QListWidget#CategoryNavigation::item {{
                padding: 0 8px; border-left: 2px solid transparent; color: {PALETTE.muted};
            }}
            QListWidget#CategoryNavigation::item:hover {{
                background: {PALETTE.surface_hover}; color: {PALETTE.text};
            }}
            QListWidget#CategoryNavigation::item:selected {{
                background: {PALETTE.accent_soft}; border-left-color: {PALETTE.accent};
                color: {PALETTE.accent};
            }}
        """)
        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.navigation.currentRowChanged.connect(self._show_page)
        self.body_layout.addWidget(self.navigation)
        self.body_layout.addWidget(self.stack, 1)
        self.scroll = scroll_page(self.body)
        self.scroll.setAccessibleName(accessible_name + "工作区")
        self.scroll.viewport().installEventFilter(self)
        self.body.installEventFilter(self)
        outer.addWidget(self.scroll)

    def _capture_scroll_position(self) -> None:
        if self._current_row < 0:
            return
        if self._compact:
            position = self.scroll.verticalScrollBar().value()
            # None denotes the workspace top, while an integer is relative to
            # the form's top. Negative values retain a partially scrolled nav.
            position = position - self._navigation_offset if position else None
        else:
            position = self.stack.currentWidget().verticalScrollBar().value() or None
        self._content_scroll_positions[self._current_row] = position

    def _restore_scroll_position(self) -> None:
        if self._current_row < 0:
            return
        position = self._content_scroll_positions.get(self._current_row)
        if self._compact:
            target = position + self._navigation_offset if position is not None else 0
            self.scroll.verticalScrollBar().setValue(max(0, target))
        else:
            self.stack.currentWidget().verticalScrollBar().setValue(max(0, position or 0))

    def _show_page(self, index: int) -> None:
        self._capture_scroll_position()
        self._current_row = index
        self.stack.setCurrentIndex(index)
        self._reflow(preserve_position=False)

    def eventFilter(self, watched, event):
        if ((watched is self.scroll.viewport() and event.type() == QEvent.Resize)
                or (watched is self.body and event.type() == QEvent.LayoutRequest)):
            self._reflow()
        return super().eventFilter(watched, event)

    def _reflow(self, *, preserve_position: bool = True) -> None:
        # Body/range updates can synchronously resize the scroll viewport. Do not
        # capture an intermediate position while a saved category is restoring.
        if self._reflowing:
            return
        self._reflowing = True
        viewport_width = self.scroll.viewport().width()
        try:
            if preserve_position:
                self._capture_scroll_position()
            margins = self.body_layout.contentsMargins()
            width = max(1, self.scroll.viewport().width() - margins.left() - margins.right())
            metrics = self.navigation.fontMetrics()
            count = self.navigation.count()
            items = [self.navigation.item(i) for i in range(count)]
            item_width = max((metrics.horizontalAdvance(item.text()) + 32 for item in items), default=142)
            item_height = max(32, metrics.height() + 16)
            item_size = QSize(0, item_height)
            for item in items:
                if item.sizeHint() != item_size:
                    item.setSizeHint(item_size)
            # Keep a readable form column. The independent viewport is never enlarged
            # by the current page's content minimum or the navigation's grid size.
            compact = width < max(640, item_width + 360 + self.body_layout.spacing())
            current = self.stack.currentWidget()
            self._compact = compact
            self.body_layout.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
            self.navigation.setFlow(QListView.LeftToRight if compact else QListView.TopToBottom)
            self.navigation.setWrapping(compact)
            self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            if compact:
                navigation_width = max(1, width - 2 * self.navigation.frameWidth())
                columns = max(1, min(4, count or 1, navigation_width // item_width))
                self.navigation.setMinimumWidth(0)
                self.navigation.setMaximumWidth(16777215)
                self.navigation.setGridSize(QSize(navigation_width // columns, item_height))
                self.navigation.setFixedHeight(ceil(count / columns) * item_height + 12)
            else:
                self.navigation.setMinimumHeight(0)
                self.navigation.setMaximumHeight(16777215)
                self.navigation.setFixedWidth(max(142, item_width + 12))
                self.navigation.setGridSize(QSize())
            height = 0
            if compact and current is not None:
                content = current.widget()
                height = max(content.sizeHint().height(), content.minimumSizeHint().height())
                if content.hasHeightForWidth():
                    height = max(height, content.heightForWidth(width))
            if current is not None:
                current.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff if compact else Qt.ScrollBarAsNeeded)
            self.stack.setMinimumHeight(height)
            # Synchronously lay out the outer scroll body before restoring a saved
            # category position. No timer or delayed synthetic feedback is needed.
            self.body_layout.activate()
            body_height = max(self.scroll.viewport().height(), self.body_layout.minimumSize().height())
            if compact:
                self._navigation_offset = self.navigation.height() + self.body_layout.spacing()
            self.body.resize(self.scroll.viewport().width(), body_height)
            self._restore_scroll_position()
        finally:
            self._reflowing = False
        if self.scroll.viewport().width() != viewport_width:
            self._reflow(preserve_position=False)

    def add_page(self, title: str, body: QScrollArea, *, hint: str = "") -> None:
        item = QListWidgetItem(title)
        item.setSizeHint(QSize(0, max(32, self.navigation.fontMetrics().height() + 16)))
        item.setToolTip(hint)
        self.stack.addWidget(body)
        self.navigation.addItem(item)


def scroll_page(body: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(body)
    return scroll
