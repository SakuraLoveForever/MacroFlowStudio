"""Native input shell and the actual editing menu used by migrated inputs."""
from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath, QRegion
from PySide6.QtWidgets import (QApplication, QGraphicsDropShadowEffect, QLineEdit, QMenu, QStyle,
                              QStyleOptionFrame, QStyleOptionMenuItem)

from ..controls import CHECK_ACCENT
from ..theme import tabler_icon


INPUT_STYLE = """
QLineEdit {
    background: rgba(255, 255, 255, 0.0605); color: white;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-bottom: 1px solid rgba(255, 255, 255, 0.5442);
    border-radius: 7px; padding: 0px 10px;
    selection-background-color: #6AD4E8; selection-color: #091219;
}
QLineEdit:hover { background: rgba(255, 255, 255, 0.0837); }
QLineEdit:focus {
    background: rgba(30, 30, 30, 0.7);
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}
QLineEdit:disabled {
    color: rgba(255, 255, 255, 92); background: rgba(255, 255, 255, 0.0419);
    border: 1px solid rgba(255, 255, 255, 0.0698);
}
"""

_INPUT_MENU_STYLE = """
QMenu {
    background: rgb(43, 43, 43); color: white;
    border: 1px solid rgba(255, 255, 255, 0.1); border-radius: 9px;
    margin: 8px 12px 20px 12px; padding: 6px 6px 7px 6px; font-size: 14px; icon-size: 14px;
}
QMenu::item { height: 28px; padding: 0px 10px; border: none; border-radius: 5px; }
QMenu::item:selected { background: rgba(255, 255, 255, 0.08); color: white; }
QMenu::item:pressed { background: rgba(255, 255, 255, 0.06); color: rgba(255, 255, 255, 0.7); }
QMenu::item:disabled { color: rgba(255, 255, 255, 0.4); }
"""


def input_menu_commands(text, selected, readonly, clipboard):
    if not text:
        return ['paste'] if clipboard and not readonly else []
    commands = ['copy'] if selected else []
    if not readonly:
        if selected:
            commands.insert(0, 'cut')
        if clipboard:
            commands.append('paste')
        commands.append('undo')
    return commands + ['selectAll']


class InputMenu(QMenu):
    def __init__(self, parent):
        super().__init__(parent)
        self.setStyleSheet(_INPUT_MENU_STYLE)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowFlag(Qt.NoDropShadowWindowHint)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 30))
        self.setGraphicsEffect(shadow)
        self._open_animation = QPropertyAnimation(self, b'pos', self)
        self._open_animation.setDuration(250)
        self._open_animation.setEasingCurve(QEasingCurve.OutQuad)
        self._open_animation.valueChanged.connect(self._reveal)
        self._open_animation.finished.connect(self.clearMask)

    def sizeHint(self):
        actions = self.actions()
        label_font = QFont(self.font())
        label_font.setPixelSize(14)
        shortcut_font = QFont(label_font)
        shortcut_font.setPixelSize(12)
        label_metrics, shortcut_metrics = QFontMetrics(label_font), QFontMetrics(shortcut_font)
        label = max((label_metrics.boundingRect(action.text()).width() for action in actions), default=0)
        shortcut = max((shortcut_metrics.horizontalAdvance(action.shortcut().toString(QKeySequence.NativeText))
                        for action in actions if not action.shortcut().isEmpty()), default=0)
        icon_space = 24 if any(not action.icon().isNull() for action in actions) else 0
        return QSize(40 + icon_space + label + (shortcut + 22 if shortcut else 0) + 26,
                     28 * len(actions) + 43)

    def _reveal(self, point):
        app = QApplication.instance()
        if app is not None and app.property('ui_reduce_motion'):
            self._open_animation.stop()
            self.move(self._open_animation.endValue())
            self.clearMask()
            return
        y = self._open_animation.endValue().y() - point.y()
        self.setMask(QRegion(0, y, self.width(), self.height()))

    def showEvent(self, event):
        super().showEvent(event)
        end = self.pos() - QPoint(12, 4)
        app = QApplication.instance()
        if app is not None and app.property('ui_reduce_motion'):
            self.move(end)
            return
        self._open_animation.setStartValue(end - QPoint(0, (self.height() + 5) // 2))
        self._open_animation.setEndValue(end)
        self._open_animation.start()

    def hideEvent(self, event):
        self._open_animation.stop()
        self.clearMask()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        frame = QStyleOptionFrame()
        frame.initFrom(self)
        frame.rect = self.rect()
        self.style().drawPrimitive(QStyle.PE_PanelMenu, frame, painter, self)
        for action in self.actions():
            option = QStyleOptionMenuItem()
            self.initStyleOption(option, action)
            option.rect = self.actionGeometry(action)
            option.text = action.text()
            self.style().drawControl(QStyle.CE_MenuItem, option, painter, self)
            if not action.shortcut().isEmpty():
                font = QFont(self.font())
                font.setPixelSize(12)
                painter.setFont(font)
                painter.setPen(QColor(255, 255, 255, 200))
                text = action.shortcut().toString(QKeySequence.NativeText)
                width = QFontMetrics(font).horizontalAdvance(text)
                rect = QRectF(option.rect.right() - width - 20, option.rect.top(), width, option.rect.height())
                painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, text)


class InputField(QLineEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('StudioInput')
        self.setFixedHeight(33)
        self.setAttribute(Qt.WA_MacShowFocusRect, False)
        self.setStyleSheet(INPUT_STYLE)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.hasFocus():
            return
        margins = self.contentsMargins()
        rect = QRectF(margins.left(), self.height() - 10,
                      self.width() - margins.left() - margins.right(), 10)
        outline = QPainterPath()
        outline.addRoundedRect(rect, 5, 5)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(QRectF(rect.left(), self.height() - 2, rect.width(), 2))
        painter.fillPath(outline, QColor(CHECK_ACCENT))

    def contextMenuEvent(self, event):
        clipboard = QApplication.clipboard().mimeData().hasText()
        commands = input_menu_commands(self.text(), bool(self.selectedText()), self.isReadOnly(), clipboard)
        if not commands:
            return
        start, length = self.selectionStart(), self.selectionLength()
        menu = InputMenu(self)
        names = {'cut': ('Cut', 'Ctrl+X', 'cut'), 'copy': ('Copy', 'Ctrl+C', 'copy'),
                 'paste': ('Paste', 'Ctrl+V', 'clipboard'), 'undo': ('Cancel', 'Ctrl+Z', 'arrow-back-up'),
                 'selectAll': ('Select all', 'Ctrl+A', None)}
        def invoke(command):
            if start >= 0:
                self.setSelection(start, length)
            getattr(self, command)()
        for command in commands:
            label, shortcut, icon = names[command]
            action = QAction(self.tr(label), menu)
            action.setShortcut(QKeySequence(shortcut))
            if icon:
                action.setIcon(tabler_icon(icon))
            action.triggered.connect(lambda checked=False, name=command: invoke(name))
            menu.addAction(action)
        try:
            menu.exec(event.globalPos())
        finally:
            menu.deleteLater()
