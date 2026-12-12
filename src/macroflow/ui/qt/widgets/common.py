"""Shared compact Qt controls."""
from __future__ import annotations

from math import ceil
from typing import Callable

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QTextOption
from PySide6.QtWidgets import (
    QFrame,
    QBoxLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QToolButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import CONTROL_HEIGHT, PALETTE, SPACE
from .numeric import numeric_field
from .flow import FlowLayout


_MIGRATED_BUTTON_STYLE = """
QPushButton {
    background: #1E2837; color: #F0F4FA;
    border: 1px solid #283446;
    border-top: 1px solid #334359;
    border-radius: 7px; padding: 5px 12px 6px 12px; outline: none; font-weight: 500;
}
QPushButton[studioHasIcon=true] { padding-left: 36px; }
QPushButton:hover { background: #233245; border-color: #586D88; }
QPushButton:pressed {
    color: #A3B1C6; background: #27384E;
    border-top: 1px solid #283446;
}
QPushButton:disabled {
    color: #8B9BB2; background: #171F2B;
    border: 1px solid #283446;
}
QPushButton[studioPrimary=true], QPushButton[studioPrimary=true]:hover {
    color: #091219; background: #6AD4E8; border: 1px solid #8CE0F0; font-weight: 600;
}
QPushButton[studioPrimary=true]:hover { background: #8CE0F0; }
QPushButton[studioPrimary=true]:pressed {
    color: #091219; background: #4EBCD2; border: 1px solid #4EBCD2;
}
QPushButton[studioPrimary=true]:disabled {
    color: #8B9BB2; background: #1E2837; border: 1px solid #283446;
}
"""


def migrated_button_style(extra=''):
    return _MIGRATED_BUTTON_STYLE + extra


def paint_tinted_icon(painter, icon, rect, color):
    """Tint the approved icon's alpha mask; preserve its source silhouette."""
    ratio = painter.device().devicePixelRatioF()
    pixmap = icon.pixmap(QSize(round(rect.width()), round(rect.height())), ratio)
    tint = QPainter(pixmap)
    tint.setCompositionMode(QPainter.CompositionMode_SourceIn)
    tint.fillRect(pixmap.rect(), QColor(color))
    tint.end()
    painter.drawPixmap(rect.toRect(), pixmap)


class PageButton(QPushButton):
    """Native button callbacks/menu with the migrated owners' existing presentation."""

    def __init__(self, text, parent=None, *, primary=False):
        super().__init__(text, parent)
        self._page_icon = QIcon()
        self._page_primary = primary
        self.setProperty('studioPrimary', primary)
        self.setProperty('studioHasIcon', False)
        if primary:
            self.setObjectName('Primary')
        self.setIconSize(QSize(16, 16))
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setAccessibleName(text)
        self.setStyleSheet(migrated_button_style())

    def setIcon(self, icon):
        self._page_icon = QIcon(icon)
        # Qt lays out the label only; project drawing owns the icon's old position.
        super().setIcon(QIcon())
        self.setProperty('studioHasIcon', not self._page_icon.isNull())
        self.style().unpolish(self)
        self.style().polish(self)
        self.updateGeometry()
        self.update()

    def icon(self):
        return self._page_icon

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._page_icon.isNull():
            return
        size = self.iconSize()
        minimum = self.minimumSizeHint().width()
        x = 12 + ((self.width() - minimum) // 2 if minimum > 0 else 0)
        if self.isRightToLeft():
            x = self.width() - size.width() - x
        rect = QRectF(x, (self.height() - size.height()) / 2, size.width(), size.height())
        painter = QPainter(self)
        opacity = (0.786 if self._page_primary else 0.3628) if not self.isEnabled() else 0.786 if self.isDown() else 1.0
        painter.setOpacity(opacity)
        paint_tinted_icon(painter, self._page_icon, rect,
                          '#091219' if self._page_primary and self.isEnabled() else '#F0F4FA')


def migrated_button(text, on_click=None, parent=None, *, primary=False, icon=None):
    button = PageButton(text, parent, primary=primary)
    if icon is not None:
        button.setIcon(icon)
    if on_click is not None:
        button.clicked.connect(on_click)
    return button


class PrimaryButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None, *,
                 horizontal_policy: QSizePolicy.Policy = QSizePolicy.Fixed):
        super().__init__(text, parent)
        self.setObjectName("Primary")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(CONTROL_HEIGHT)
        self.setSizePolicy(horizontal_policy, QSizePolicy.Fixed)
        self.setAccessibleName(text)


def primary_button(text: str, on_click: Callable | None = None,
                   parent: QWidget | None = None) -> QPushButton:
    button = PrimaryButton(text, parent)
    if on_click is not None:
        button.clicked.connect(on_click)
    return button


def standard_button(text: str, on_click: Callable | None = None,
                    parent: QWidget | None = None, *,
                    horizontal_policy: QSizePolicy.Policy = QSizePolicy.Fixed) -> QPushButton:
    button = QPushButton(text, parent)
    button.setCursor(Qt.PointingHandCursor)
    button.setMinimumHeight(CONTROL_HEIGHT)
    button.setSizePolicy(horizontal_policy, QSizePolicy.Fixed)
    button.setAccessibleName(text)
    if on_click is not None:
        button.clicked.connect(on_click)
    return button


def ghost_button(text: str, on_click: Callable | None = None,
                 parent: QWidget | None = None) -> QPushButton:
    button = standard_button(text, on_click, parent)
    button.setObjectName("Ghost")
    return button


def danger_button(text: str, on_click: Callable | None = None,
                  parent: QWidget | None = None) -> QPushButton:
    button = standard_button(text, on_click, parent)
    button.setObjectName("Danger")
    return button


def icon_button(text: str, tooltip: str, on_click: Callable | None = None,
                parent: QWidget | None = None) -> QPushButton:
    button = QPushButton(text, parent)
    button.setObjectName("Ghost")
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setCursor(Qt.PointingHandCursor)
    button.setFixedSize(CONTROL_HEIGHT, CONTROL_HEIGHT)
    if on_click is not None:
        button.clicked.connect(on_click)
    return button


def help_button(explanation: str, parent: QWidget | None = None) -> QToolButton:
    button = QToolButton(parent)
    button.setText("?")
    button.setObjectName("Help")
    button.setToolTip("查看说明")
    button.setAccessibleName("查看说明")
    button.setCursor(Qt.PointingHandCursor)
    button.setAutoRaise(True)
    button.setFixedSize(22, 22)
    button.clicked.connect(lambda: QMessageBox.information(button, "说明", explanation))
    return button


class ResponsiveRow(QWidget):
    """Text and content-sized actions, stacked only when their hints need it."""

    def __init__(self, words: QWidget, parent=None):
        super().__init__(parent)
        self.words = words
        words.setMinimumWidth(0)
        words.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.row = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(SPACE)
        self.row.addWidget(words, 1)
        self.action_box = QWidget()
        self.actions = FlowLayout(self.action_box)
        self.row.addWidget(self.action_box)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def event(self, event):
        if event.type() == QEvent.LayoutRequest and hasattr(self, "row"):
            self._reflow(self.width())
        return super().event(event)

    def _reflow(self, width):
        text_width = min(300, max(140, self.words.sizeHint().width()))
        actions_width = self.actions.sizeHint().width()
        stacked = width < text_width + actions_width + SPACE
        # 空间够时把按钮组锁成一行，同时保住左边内容的最小宽度：只锁一边会让
        # 另一侧被压到最小之后子控件溢出，按钮就盖在下拉框上了。
        words = self.words.layout()
        words_min = words.minimumSize().width() if words is not None else 0
        roomy = not stacked and width >= actions_width + words_min + SPACE
        self.action_box.setMinimumWidth(actions_width if roomy else 0)
        self.words.setMinimumWidth(words_min if roomy else 0)
        direction = QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight
        if self.row.direction() != direction:
            self.row.setDirection(direction)
            self.row.setStretch(0, 0 if stacked else 1)
        self.updateGeometry()


class PageHeader(ResponsiveRow):
    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None):
        words = QWidget()
        text_box = QVBoxLayout(words)
        text_box.setContentsMargins(0, 0, 0, 0)
        super().__init__(words, parent)
        text_box.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("PageTitle")
        self.title_label.setWordWrap(True)
        # It must be a child before setVisible(True), or Qt briefly shows a window.
        self.subtitle_label = QLabel(subtitle, words)
        self.subtitle_label.setObjectName("PageSubtitle")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(bool(subtitle))
        text_box.addWidget(self.title_label)
        text_box.addWidget(self.subtitle_label)

    def add_action(self, widget: QWidget, *, before: bool = False) -> None:
        if before and self.actions.count():
            self.actions.insertWidget(0, widget)
        else:
            self.actions.addWidget(widget)
        self._reflow(self.width())

    def set_title(self, text: str) -> None:
        self.title_label.setText(text)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))


class EntryRow(ResponsiveRow):
    """Compact entry with wrapping metadata and a separate action group."""

    def __init__(self, title: str, detail: str = "", parent=None):
        words = QWidget()
        text = QVBoxLayout(words)
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(3)
        title_label = QLabel(title)
        title_label.setWordWrap(True)
        title_label.setObjectName("BindingTitle")
        self.title_label = title_label
        text.addWidget(title_label)
        self.detail = muted(detail)
        self.detail.setMinimumWidth(0)
        text.addWidget(self.detail)
        super().__init__(words, parent)
        self.setContentsMargins(0, 2, 0, 2)


class Card(QFrame):
    def __init__(self, title: str = "", hint: str = "",
                 parent: QWidget | None = None, *, margins: int = SPACE):
        super().__init__(parent)
        self.setObjectName("Card")
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.outer.setSpacing(0)
        self.header = None
        self.title_label = None
        self.header_actions = None
        if title or hint:
            self.header = QFrame()
            self.header.setObjectName("CardHeader")
            header_layout = QHBoxLayout(self.header)
            header_layout.setContentsMargins(SPACE, 3, SPACE, 3)
            header_layout.setSpacing(SPACE)
            word_box = QWidget()
            words = QVBoxLayout(word_box)
            words.setContentsMargins(0, 0, 0, 0)
            words.setSpacing(2)
            self.title_label = QLabel(title)
            self.title_label.setObjectName("CardTitle")
            self.title_label.setWordWrap(True)
            words.addWidget(self.title_label)
            if hint:
                self.hint_label = QLabel(hint)
                self.hint_label.setObjectName("Hint")
                self.hint_label.setWordWrap(True)
                words.addWidget(self.hint_label)
            self.heading_row = ResponsiveRow(word_box)
            self.header_actions = self.heading_row.actions
            header_layout.addWidget(self.heading_row)
            self.outer.addWidget(self.header)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(margins, margins, margins, margins)
        self.body_layout.setSpacing(4)
        self.outer.addWidget(self.body, 1)

    def add(self, content: QWidget | QLayout, stretch: int = 0) -> QWidget | QLayout:
        if isinstance(content, QLayout):
            self.body_layout.addLayout(content, stretch)
        else:
            self.body_layout.addWidget(content, stretch)
        return content

    def add_header_action(self, widget: QWidget) -> None:
        if self.header_actions is not None:
            self.header_actions.addWidget(widget)


class AdaptiveCards(QWidget):
    """Adaptive columns with content-height cards and optional expanding cards."""
    def __init__(self, cards, parent=None, *, minimum_column_width=480, expanding_cards=()):
        super().__init__(parent)
        self.cards = list(cards)
        self.expanding_cards = list(expanding_cards)
        self.minimum_column_width = minimum_column_width
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(SPACE)
        outer.setSizeConstraint(QLayout.SetNoConstraint)
        self.columns = []
        for _ in range(2):
            column = QWidget()
            layout = QVBoxLayout(column)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(SPACE)
            self.columns.append(column)
            outer.addWidget(column, 1)
        for card in self.cards:
            card.setSizePolicy(QSizePolicy.Preferred,
                               QSizePolicy.Expanding if card in self.expanding_cards else QSizePolicy.Maximum)
            card.installEventFilter(self)
        self.column_count = 0
        self._placements = []
        self._reflow(self.width())

    def _reflow(self, width):
        minimum = max([self.minimum_column_width] + [card.minimumSizeHint().width() for card in self.cards])
        count = 2 if width >= minimum * 2 + SPACE else 1
        heights = [0] * count
        placements = []
        column_width = max(1, (width - (count - 1) * SPACE) // count)
        for card in self.cards:
            column = min(range(count), key=heights.__getitem__)
            placements.append(column)
            height = card.heightForWidth(column_width) if card.hasHeightForWidth() else card.sizeHint().height()
            heights[column] += max(0, height, card.minimumHeight()) + SPACE
        if count == self.column_count and placements == self._placements:
            return
        self.column_count = count
        self._placements = placements
        for column in self.columns:
            layout = column.layout()
            while layout.count():
                layout.takeAt(0)
        for card, column in zip(self.cards, placements):
            self.columns[column].layout().addWidget(card, 1 if card in self.expanding_cards else 0)
            card.setVisible(True)
        for index, column in enumerate(self.columns):
            expanding = any(card in self.expanding_cards and placement == index
                            for card, placement in zip(self.cards, placements))
            column.layout().addStretch(0 if expanding else 1)
            column.setVisible(index < count)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.LayoutRequest and obj in self.cards:
            self._reflow(self.width())
        return False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(event.size().width())

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        # A two-column minimum must not stop the scroll area shrinking to one column.
        hint.setWidth(max((card.minimumSizeHint().width() for card in self.cards), default=0))
        return hint


class Chip(QLabel):
    def __init__(self, text: str = "", tone: str = "accent",
                 parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("DangerChip" if tone == "danger" else "Chip")
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def set_tone(self, tone: str) -> None:
        self.setObjectName("DangerChip" if tone == "danger" else "Chip")
        self.style().unpolish(self)
        self.style().polish(self)


class EmptyState(QWidget):
    def __init__(self, title: str = "还没有内容", detail: str = "",
                 action: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(4)
        heading = QLabel(title)
        heading.setObjectName("CardTitle")
        heading.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading)
        if detail:
            hint = QLabel(detail)
            hint.setObjectName("Muted")
            hint.setAlignment(Qt.AlignCenter)
            hint.setWordWrap(True)
            layout.addWidget(hint)
        if action is not None:
            layout.addWidget(action, 0, Qt.AlignHCenter)


class WrappedMessage(QTextEdit):
    """Selectable plain text that also wraps continuous values such as file paths."""

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self._text = ""
        self.setReadOnly(True)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setTabChangesFocus(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet("QTextEdit {background:transparent;border:none;padding:0;}")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        policy = QSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._text = text
        self.setPlainText(text)
        self.updateGeometry()

    def text(self) -> str:
        return self._text

    def sizeHint(self) -> QSize:
        return QSize(0, self.fontMetrics().lineSpacing())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def heightForWidth(self, width: int) -> int:
        document = self.document().clone()
        document.setDefaultTextOption(self.document().defaultTextOption())
        document.setTextWidth(max(1, width))
        return ceil(document.size().height())

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape):
            event.ignore()
            return
        super().keyPressEvent(event)


class NoticeBanner(QFrame):
    """Static result banner; it hides after the requested duration, no animation."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("NoticeBanner")
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 8, 5)
        row.setSpacing(8)
        self._tone = QLabel()
        self._tone.setStyleSheet("font-weight:600;")
        row.addWidget(self._tone, 0, Qt.AlignTop)
        self._message = WrappedMessage()
        row.addWidget(self._message, 1)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, tone: str = "info", duration_ms: int = 5000) -> None:
        colors = {
            "success": ("已完成", PALETTE.success_soft, PALETTE.success),
            "error": ("错误", PALETTE.danger_soft, PALETTE.danger),
            "warning": ("警告", PALETTE.warning_soft, PALETTE.warning),
            "info": ("提示", PALETTE.accent_soft, PALETTE.accent),
        }
        label, background, line = colors.get(tone, colors["info"])
        self._tone.setText(label)
        self._message.setText(text)
        self.setStyleSheet(
            f"QFrame#NoticeBanner {{background:{background};color:{PALETTE.text};"
            f"border:1px solid {PALETTE.border};border-left:3px solid {line};border-radius:4px;}}"
        )
        self.show()
        self._timer.start(max(1000, int(duration_ms)))
        self.raise_()

    def text(self) -> str:
        return self._message.text()


class FormGrid(QGridLayout):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setHorizontalSpacing(SPACE)
        self.setVerticalSpacing(4)
        self.setColumnStretch(1, 1)
        self._row = 0

    def add_row(self, label: str, field: QWidget, hint: str = "") -> int:
        row = self._row
        caption = QLabel(label)
        caption.setObjectName("Caption")
        caption.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        caption.setMinimumWidth(80)
        field.ensurePolished()
        caption.setMinimumHeight(min(field.sizeHint().height(), caption.fontMetrics().height() + SPACE))
        self.addWidget(caption, row, 0, Qt.AlignTop if hint else Qt.AlignVCenter)
        holder = QWidget()
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setSpacing(3)
        holder_layout.addWidget(numeric_field(field))
        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("Hint")
            hint_label.setWordWrap(True)
            holder_layout.addWidget(hint_label)
        self.addWidget(holder, row, 1)
        self._row += 1
        return row

    def add_full(self, widget: QWidget) -> int:
        row = self._row
        self.addWidget(widget, row, 0, 1, 2)
        self._row += 1
        return row


def separator(parent: QWidget | None = None) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("Divider")
    line.setFrameShape(QFrame.HLine)
    return line


def section_title(text: str, parent: QWidget | None = None) -> QLabel:
    label = QLabel(text, parent)
    label.setObjectName("SectionTitle")
    return label


def muted(text: str, parent: QWidget | None = None) -> QLabel:
    label = QLabel(text, parent)
    label.setObjectName("Muted")
    label.setWordWrap(True)
    return label


def hbox(*widgets: QWidget, spacing: int = SPACE, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QWidget:
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        if isinstance(widget, int):
            layout.addStretch(widget)
        elif isinstance(widget, QWidget):
            layout.addWidget(widget)
        else:
            layout.addLayout(widget)
    return box


class LayoutButton(QPushButton):
    """QPushButton sized by its inner child layout rather than an empty text label."""

    def __init__(self, parent: QWidget | None = None, *, min_height: int = 0) -> None:
        super().__init__(parent)
        self._min_layout_height = int(min_height)

    def sizeHint(self) -> QSize:
        layout = self.layout()
        base = self.minimumSize().expandedTo(QSize(0, self._min_layout_height))
        if layout is not None:
            return layout.sizeHint().expandedTo(base)
        return super().sizeHint().expandedTo(base)

    def minimumSizeHint(self) -> QSize:
        layout = self.layout()
        base = self.minimumSize().expandedTo(QSize(0, self._min_layout_height))
        if layout is not None:
            return layout.minimumSize().expandedTo(base)
        return super().minimumSizeHint().expandedTo(base)


def labeled(label: str, widget: QWidget, hint: str = "") -> QWidget:
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    text = QLabel(label)
    text.setObjectName("Caption")
    layout.addWidget(text)
    layout.addWidget(widget)
    if hint:
        note = QLabel(hint)
        note.setObjectName("Hint")
        note.setWordWrap(True)
        layout.addWidget(note)
    return box


class LayoutButton(QPushButton):
    """QPushButton sized by its inner child layout rather than an empty text label."""

    def __init__(self, parent: QWidget | None = None, *, min_height: int = 0) -> None:
        super().__init__(parent)
        self._min_layout_height = int(min_height)

    def sizeHint(self) -> QSize:
        layout = self.layout()
        base = self.minimumSize().expandedTo(QSize(0, self._min_layout_height))
        if layout is not None:
            return layout.sizeHint().expandedTo(base)
        return super().sizeHint().expandedTo(base)

    def minimumSizeHint(self) -> QSize:
        layout = self.layout()
        base = self.minimumSize().expandedTo(QSize(0, self._min_layout_height))
        if layout is not None:
            return layout.minimumSize().expandedTo(base)
        return super().minimumSizeHint().expandedTo(base)
