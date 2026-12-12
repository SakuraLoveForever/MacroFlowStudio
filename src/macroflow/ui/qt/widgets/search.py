"""Native search decoration; owners retain all filtering and keyboard behavior."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import QHBoxLayout, QToolButton, QWidget

from ..theme import tabler_icon
from .input import InputField
from .common import paint_tinted_icon


_SEARCH_BUTTON_STYLE = """
QToolButton { padding: 0; margin: 0; border: none; border-radius: 4px; background: transparent; }
QToolButton:hover { background: rgba(255, 255, 255, 9); }
QToolButton:pressed { background: rgba(255, 255, 255, 6); }
"""


class SearchButton(QToolButton):
    def setIcon(self, icon):
        self._search_icon = QIcon(icon)
        super().setIcon(QIcon())
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        size = self.iconSize()
        rect = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      size.width(), size.height())
        painter = QPainter(self)
        painter.setOpacity(0.7 if self.isDown() else 1.0)
        paint_tinted_icon(painter, self._search_icon, rect, 'white')


class SearchField(InputField):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setTextMargins(0, 0, 59, 0)
        self._clear_button = SearchButton(self)
        self._clear_button.setIcon(tabler_icon("x"))
        self._clear_button.setFixedSize(29, 25)
        self._clear_button.setAccessibleName("清空搜索")
        self._clear_button.setToolTip("清空搜索")
        self._clear_button.clicked.connect(self.clear)
        search_button = SearchButton(self)
        search_button.setIcon(tabler_icon("search"))
        search_button.setFixedSize(31, 23)
        search_button.setAccessibleName("搜索")
        for button in (self._clear_button, search_button):
            button.setIconSize(QSize(10, 10))
            button.setFocusPolicy(Qt.TabFocus)
            button.setCursor(Qt.PointingHandCursor)
            button.setStyleSheet(_SEARCH_BUTTON_STYLE)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(3)
        row.addStretch(1)
        row.addWidget(self._clear_button, 0, Qt.AlignVCenter)
        row.addWidget(search_button, 0, Qt.AlignVCenter)
        self._clear_button.setVisible(False)
        self.textChanged.connect(self._update_clear_button)

    def _update_clear_button(self, text: str) -> None:
        self._clear_button.setVisible(bool(text) and self.hasFocus())

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._update_clear_button(self.text())

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._clear_button.setVisible(False)
