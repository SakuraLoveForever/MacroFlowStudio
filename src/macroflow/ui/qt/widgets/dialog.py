"""Shared, scoped presentation for secondary windows."""
from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QAbstractScrollArea, QAbstractSpinBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout, QFrame,
    QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QListWidget, QScrollArea, QSizePolicy,
    QLayout, QPushButton, QStackedWidget, QStyle, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ..theme import CONTROL_HEIGHT, PALETTE, SPACE, tabler_icon
from .common import migrated_button, paint_tinted_icon
from .input import InputMenu


class DialogPages(QWidget):
    """A compact tab strip above independently scrollable editor pages.

    旧版是左侧 124px 竖向导航：窗口至少占掉 124px 宽，内容页却常常只有半屏高，
    结果右下留一大块空白。现在页签放在标题下方，宽度全部还给内容。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(SPACE)
        self.navigation = QListWidget()
        self.navigation.setObjectName("DialogNavigation")
        self.navigation.setFlow(QListWidget.LeftToRight)
        self.navigation.setWrapping(False)
        self.navigation.setSpacing(2)
        self.navigation.setFixedHeight(CONTROL_HEIGHT + 6)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.stack = QStackedWidget()
        self.stack.setMinimumWidth(0)
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.navigation.currentRowChanged.connect(self.stack.setCurrentIndex)
        column.addWidget(self.navigation)
        column.addWidget(self.stack, 1)

    def _fit_tab(self, index, title):
        width = self.navigation.fontMetrics().horizontalAdvance(title) + 34
        self.navigation.item(index).setSizeHint(QSize(max(88, width), CONTROL_HEIGHT))

    def add_page(self, title):
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 4)
        column.setSpacing(SPACE)
        column.setAlignment(Qt.AlignTop)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        self.stack.addWidget(scroll)
        self.navigation.addItem(title)
        self._fit_tab(self.navigation.count() - 1, title)
        if self.navigation.currentRow() < 0:
            self.navigation.setCurrentRow(0)
        return column

    def set_page_visible(self, index, visible):
        self.navigation.item(index).setHidden(not visible)
        if not visible and self.stack.currentIndex() == index:
            for candidate in range(self.navigation.count()):
                if not self.navigation.item(candidate).isHidden():
                    self.navigation.setCurrentRow(candidate)
                    break

    def set_page_title(self, index, title):
        self.navigation.item(index).setText(title)
        self._fit_tab(index, title)

    def _current_body_height(self) -> int:
        scroll = self.stack.currentWidget()
        body = scroll.widget() if isinstance(scroll, QScrollArea) else scroll
        if body is None:
            return 240
        hint = body.sizeHint().height()
        if hint <= 0:
            hint = 240
        return min(hint + 8, 420)

    def sizeHint(self):
        """按当前页内容报高度：页签只留一行，正文多高窗口就多高（上限 420）。"""
        # QListWidget 的默认 sizeHint 很高（≈190），页签条实际固定成 CONTROL_HEIGHT+6，
        # 这里必须用实际高度，否则窗口又被撑出两百像素空白。
        return QSize(592, CONTROL_HEIGHT + 6 + SPACE + self._current_body_height())

def _dialog_stylesheet():
    from ..theme import PALETTE

    return f"""
    QDialog[secondary_ui="true"] {{background: {PALETTE.bg};}}
    QDialog[secondary_ui="true"] QLabel#DialogTitle {{
        border-bottom: 1px solid {PALETTE.border}; padding-bottom: 8px;
    }}
    QDialog[secondary_ui="true"] QScrollArea#DialogBody {{border: none; background: transparent;}}
    QDialog[secondary_ui="true"] QListWidget#DialogNavigation {{
        background: transparent; border: none; border-bottom: 1px solid {PALETTE.border};
        outline: none;
    }}
    QDialog[secondary_ui="true"] QListWidget#DialogNavigation::item {{
        padding: 0 4px; color: {PALETTE.text_2};
        border-bottom: 2px solid transparent;
    }}
    QDialog[secondary_ui="true"] QListWidget#DialogNavigation::item:hover {{
        color: {PALETTE.text};
    }}
    QDialog[secondary_ui="true"] QListWidget#DialogNavigation::item:selected {{
        background: transparent; color: {PALETTE.text};
        border-bottom: 2px solid {PALETTE.accent};
    }}
    """


def prepare_dialog(dialog):
    """Apply shared spacing and input policies to secondary dialogs."""
    from ..theme import _inside_calendar, apply_role_font
    from ..controls import compact_combo, compact_input

    layout = dialog.layout()
    if dialog.property("secondary_ui") is not True:
        dialog.setProperty("secondary_ui", True)
        dialog.setStyleSheet(dialog.styleSheet() + _dialog_stylesheet())
        title = dialog.findChild(QLabel, 'PageTitle')
        if title is None:
            title = QLabel(dialog.windowTitle())
            layout.insertWidget(0, title)
        title.setObjectName("DialogTitle")
        apply_role_font(title)
        title.setWordWrap(True)
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        if dialog.property('compact_module_editor') is not True:
            layout.setContentsMargins(14, 12, 14, 10)
            layout.setSpacing(SPACE + 2)
    for buttons in dialog.findChildren(QDialogButtonBox):
        for role, text in ((QDialogButtonBox.Ok, '确定'), (QDialogButtonBox.Save, '保存'),
                           (QDialogButtonBox.Cancel, '取消'), (QDialogButtonBox.Close, '关闭')):
            button = buttons.button(role)
            if button is not None:
                button.setText(text)
    for control in dialog.findChildren(QWidget):
        if _inside_calendar(control):
            continue
        if isinstance(control, (QLineEdit, QComboBox, QAbstractSpinBox)):
            if isinstance(control.parentWidget(), (QAbstractSpinBox, QComboBox)):
                continue
            if isinstance(control, QAbstractSpinBox) and not isinstance(control, QDateTimeEdit):
                if control.property('_layout_managed') is not True:
                    compact_input(control)
                    control.setMinimumHeight(CONTROL_HEIGHT)
                continue
            if not isinstance(control, QComboBox):
                control.setProperty('_layout_managed', True)
            if isinstance(control, QDateTimeEdit):
                control.setMinimumWidth(0)
                control.setMaximumWidth(240)
                control.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            control.setMinimumHeight(CONTROL_HEIGHT)
            if isinstance(control, QAbstractSpinBox):
                control.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
            elif isinstance(control, QComboBox):
                compact_combo(control)
    _align_forms(dialog)


def _align_field(field):
    """Keep form controls content-sized even when the surrounding column grows."""
    from ..theme import _inside_calendar
    from ..controls import compact_input

    for control in [field, *field.findChildren(QWidget)]:
        if _inside_calendar(control):
            continue
        if isinstance(control, (QComboBox, QLineEdit, QAbstractSpinBox)):
            compact_input(control)


def _align_forms(dialog):
    from .common import FormGrid

    compact_module = dialog.property('compact_module_editor') is True
    for form in dialog.findChildren(QFormLayout):
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.DontWrapRows if dialog.property('compact_forms') is True
                              else QFormLayout.WrapAllRows)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        if not compact_module:
            form.setHorizontalSpacing(SPACE)
            form.setVerticalSpacing(4)
        for row in range(form.rowCount()):
            item = form.itemAt(row, QFormLayout.LabelRole)
            if item is not None and isinstance(item.widget(), QLabel):
                label = item.widget()
                if not compact_module:
                    label.setMinimumWidth(0)
                label.setMaximumWidth(16777215)
                label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                label.setWordWrap(True)
                if not label.text():
                    label.hide()
    for grid in dialog.findChildren(FormGrid):
        for row in range(grid.rowCount()):
            item = grid.itemAtPosition(row, 0)
            if item is not None and isinstance(item.widget(), QLabel):
                label = item.widget()
                if not compact_module:
                    label.setMinimumWidth(0)
                label.setMaximumWidth(16777215)
                label.setWordWrap(True)


def fit_dialog(dialog, scroll=None, *, width=None, height=None, focus=True):
    prepare_dialog(dialog)
    if scroll is None:
        scroll = dialog.findChild(QScrollArea, 'DialogBody')
    layout = dialog.layout()
    last = layout.itemAt(layout.count() - 1)
    has_footer = last is not None and (last.layout() is not None
                                      or isinstance(last.widget(), QDialogButtonBox))
    if has_footer and isinstance(dialog, QWidget) and not dialog.findChild(QFrame, 'DialogSeparator'):
        separator = QFrame(dialog)
        separator.setObjectName('DialogSeparator')
        separator.setFrameShape(QFrame.HLine)
        separator.setFixedHeight(1)
        layout.insertWidget(layout.count() - 1, separator)
    dialog.ensurePolished()
    layout.activate()
    hint = layout.sizeHint()
    minimum = layout.minimumSize()
    available = dialog.screen().availableGeometry().size() - QSize(48, 80)
    preferred_width = max(hint.width(), minimum.width())
    plain_width = min(width if width is not None else min(preferred_width, 520), available.width())
    height_limit = min(height if height is not None else available.height(), available.height())
    if (scroll is None
            and dialog.findChild(DialogPages) is None
            and not dialog.findChildren(QAbstractScrollArea)
            and (layout.totalHeightForWidth(plain_width) if layout.hasHeightForWidth() else hint.height()) > height_limit):
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(SPACE)
        count = layout.count() - (2 if has_footer else 0) - 1
        for _index in range(count):
            item = layout.takeAt(1)
            if item.widget() is not None:
                widget = item.widget()
                visible = not widget.isHidden()
                column.addWidget(widget)
                widget.setVisible(visible)
            elif item.layout() is not None:
                child = item.layout()
                child.setParent(None)
                column.addLayout(child)
            else:
                column.addItem(item)
        scroll = QScrollArea()
        scroll.setObjectName("DialogBody")
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout.insertWidget(1, scroll, 1)
        layout.activate()
        hint = layout.sizeHint()
        preferred_width = max(hint.width(), layout.minimumSize().width())
    layout.setSizeConstraint(QLayout.SetNoConstraint)
    margins = layout.contentsMargins()
    content = None
    if scroll is not None:
        body = scroll.widget()
        body.layout().activate()
        content = body.sizeHint().expandedTo(body.minimumSizeHint()).expandedTo(body.minimumSize())
        frame = scroll.frameWidth() * 2
        natural_height = hint.height() - scroll.sizeHint().height() + content.height() + frame
        scrollbar = (scroll.style().pixelMetric(QStyle.PM_ScrollBarExtent)
                     if natural_height > min(720, available.height()) else 0)
        preferred_width = max(preferred_width, content.width() + frame + scrollbar
                              + margins.left() + margins.right())
    width = min(width if width is not None else min(preferred_width, 680 if scroll is not None else 520),
                available.width())
    chrome_height = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else hint.height()
    natural_height = chrome_height
    if scroll is not None:
        body_width = max(1, width - margins.left() - margins.right() - frame - scrollbar)
        body_height = body.heightForWidth(body_width) if body.hasHeightForWidth() else content.height()
        natural_height = chrome_height - scroll.sizeHint().height() + frame + body_height
        limit = min(height if height is not None else 720, available.height())
        if natural_height > limit and not scrollbar and body.hasHeightForWidth():
            body_width -= scroll.style().pixelMetric(QStyle.PM_ScrollBarExtent)
            natural_height = (chrome_height - scroll.sizeHint().height() + frame
                              + body.heightForWidth(max(1, body_width)))
    height_cap = min(natural_height, 720 if scroll is not None else available.height(),
                     available.height())
    if height is None:
        height = height_cap
    else:
        # 写死的 height 只当上限：
        # * 纯表单窗口（没有表格 / 树 / 地图这类自绘区域）完全按内容收；
        # * 带自绘区域的窗口最多砍到原高度的 70%，免得被压扁。
        self_painted = bool(dialog.findChildren(QAbstractItemView)
                            or dialog.findChildren(QAbstractScrollArea))
        floor = int(round(int(height) * 0.7)) if self_painted else 0
        height = max(min(int(height), height_cap), floor)
    dialog.resize(QSize(width, height))
    if focus and not dialog.windowFlags() & Qt.WindowDoesNotAcceptFocus:
        dialog.setFocusPolicy(Qt.StrongFocus)
        dialog.setFocus(Qt.OtherFocusReason)


class _EditorAnchor(QObject):
    def __init__(self, dialog, window):
        super().__init__(dialog)
        self.dialog = dialog
        self.window = window
        window.installEventFilter(self)
        self.place()

    def place(self):
        body = self.window.centralWidget() if hasattr(self.window, 'centralWidget') else self.window
        bounds = QRect(body.mapToGlobal(QPoint()), body.size()).adjusted(0, 39, 0, -33)
        width = min(354, bounds.width())
        self.dialog.setGeometry(bounds.right() - width + 1, bounds.top(), width, max(160, bounds.height()))

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Move, QEvent.Resize):
            self.place()
        return False


class _DrawerCloseButton(QPushButton):
    def paintEvent(self, event):
        super().paintEvent(event)
        size = self.iconSize()
        rect = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                      size.width(), size.height())
        painter = QPainter(self)
        paint_tinted_icon(painter, tabler_icon('x'), rect, PALETTE.text_2)


def exec_editor(dialog, source):
    """Present an existing lightweight editor at the workbench's right edge."""
    window = source.window()
    if not hasattr(window, 'centralWidget'):
        return dialog.exec()
    from ..theme import PALETTE

    previous_focus = QApplication.focusWidget()
    dialog.setProperty('editor_drawer', True)
    dialog.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
    dialog.setWindowModality(Qt.WindowModal)
    dialog.setMinimumSize(0, 0)
    dialog.layout().setSizeConstraint(QLayout.SetNoConstraint)
    dialog.layout().setContentsMargins(14, 12, 14, 10)
    for form in dialog.findChildren(QFormLayout):
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setVerticalSpacing(6)
    for combo in dialog.findChildren(QComboBox):
        combo.setMinimumWidth(0)
    dialog.setStyleSheet(dialog.styleSheet() + f'''
        QDialog[editor_drawer="true"] {{ background: {PALETTE.surface}; border-left: 1px solid {PALETTE.border_strong}; }}
        QDialog[editor_drawer="true"] QLabel#DialogTitle {{ border: none; padding-bottom: 4px; }}
    ''')
    title = dialog.findChild(QLabel, 'DialogTitle')
    if title is not None:
        title.setMinimumWidth(0)
        dialog.layout().removeWidget(title)
        header = QHBoxLayout()
        header.addWidget(title, 1)
        close = _DrawerCloseButton()
        close.setAccessibleName('关闭编辑')
        close.setFixedSize(28, 28)
        close.clicked.connect(dialog.reject)
        header.addWidget(close)
        dialog.layout().insertLayout(0, header)
    anchor = _EditorAnchor(dialog, window)
    context = getattr(window, 'context', None)
    settings = context.settings if context is not None else {}
    animation = None
    if not settings.get('ui_reduce_motion', False):
        animation = QPropertyAnimation(dialog, b'pos', dialog)
        animation.setDuration(150)
        animation.setEasingCurve(QEasingCurve.OutCubic)
        animation.setStartValue(dialog.pos() + QPoint(28, 0))
        animation.setEndValue(dialog.pos())
        animation.start()
    result = dialog.exec()
    if animation is not None:
        animation.stop()
    window.removeEventFilter(anchor)
    anchor.deleteLater()
    if previous_focus is not None:
        previous_focus.setFocus(Qt.OtherFocusReason)
    return result


_CONFIRMATION_STYLE = """
QFrame#ConfirmationPanel {
    background: rgb(43, 43, 43); border: 1px solid rgb(58, 58, 58); border-radius: 10px;
}
QFrame#ConfirmationFooter {
    background: rgb(32, 32, 32); border: none; border-top: 1px solid rgb(29, 29, 29);
    border-bottom-left-radius: 8px; border-bottom-right-radius: 8px;
}
QLabel#ConfirmationTitle {
    background: transparent; color: white; border: none; padding: 0; font-size: 20px; font-weight: 400;
}
QLabel#ConfirmationText {
    background: transparent; color: white; border: none; padding: 0; font-size: 14px; font-weight: 400;
    selection-background-color: #6AD4E8; selection-color: #091219;
}
"""

_CONFIRM_CANCEL_STYLE = """
QPushButton {
    background: rgb(45, 45, 45); color: white; border: 1px solid rgb(48, 48, 48);
    border-top: 1px solid rgb(53, 53, 53); border-radius: 5px;
    padding: 5px 9px 6px 9px; font-size: 14px; font-weight: 400; outline: none;
}
QPushButton:hover { background: rgb(50, 50, 50); }
QPushButton:pressed {
    background: rgb(39, 39, 39); color: rgba(255, 255, 255, 0.63); border: 1px solid rgb(48, 48, 48);
}
QPushButton:disabled {
    background: rgb(59, 59, 59); color: rgba(255, 255, 255, 0.63); border: 1px solid rgb(80, 80, 80);
}
"""


class _ConfirmationText(QLabel):
    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setObjectName('ConfirmationText')
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)

    def _context_menu(self, point):
        selected = self.selectedText()
        menu = InputMenu(self)
        if selected:
            copy = QAction(self.tr('Copy'), menu)
            copy.setIcon(tabler_icon('copy'))
            copy.setShortcut(QKeySequence('Ctrl+C'))
            copy.triggered.connect(lambda: QApplication.clipboard().setText(selected))
            menu.addAction(copy)
        select_all = QAction(self.tr('Select all'), menu)
        select_all.setShortcut(QKeySequence('Ctrl+A'))
        select_all.triggered.connect(lambda: self.setSelection(0, len(self.text())))
        menu.addAction(select_all)
        try:
            menu.exec(self.mapToGlobal(point))
        finally:
            menu.deleteLater()


class _ConfirmationDialog(QDialog):
    """Parent-sized native mask for the existing stop and log-clear confirmations."""

    def __init__(self, parent, title, text, *, confirm_text):
        super().__init__(parent)
        self._owner = parent
        self._previous_focus = QApplication.focusWidget()
        self._closing_result = None
        self._completed = False
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet('QDialog { background: transparent; }')

        self._mask = QWidget(self)
        self._mask.setStyleSheet('background: rgba(0, 0, 0, 76); border: none;')
        self._panel = panel = QFrame(self)
        panel.setObjectName('ConfirmationPanel')
        panel.setStyleSheet(_CONFIRMATION_STYLE)
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(60)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 50))
        panel.setGraphicsEffect(shadow)
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        content = QVBoxLayout()
        content.setContentsMargins(24, 24, 24, 24)
        content.setSpacing(12)
        heading = QLabel(title, panel)
        heading.setObjectName('ConfirmationTitle')
        content.addWidget(heading, 0, Qt.AlignTop)
        content.addWidget(_ConfirmationText(text, panel), 0, Qt.AlignTop)
        column.addLayout(content, 1)
        footer = QFrame(panel)
        footer.setObjectName('ConfirmationFooter')
        footer.setFixedHeight(81)
        footer.setMinimumWidth(280)
        row = QHBoxLayout(footer)
        row.setContentsMargins(24, 24, 24, 24)
        row.setSpacing(12)
        confirm = migrated_button(confirm_text, self.accept, footer, primary=True)
        confirm.setAutoDefault(False)
        confirm.setDefault(False)
        confirm.setAttribute(Qt.WA_LayoutUsesWidgetRect)
        self._cancel = QPushButton('取消', footer)
        self._cancel.setStyleSheet(_CONFIRM_CANCEL_STYLE)
        self._cancel.setAttribute(Qt.WA_LayoutUsesWidgetRect)
        self._cancel.setDefault(True)
        self._cancel.clicked.connect(self.reject)
        row.addWidget(confirm, 1, Qt.AlignVCenter)
        row.addWidget(self._cancel, 1, Qt.AlignVCenter)
        column.addWidget(footer, 0, Qt.AlignBottom)
        panel.ensurePolished()
        panel.setFixedSize(panel.sizeHint())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(11, 11, 11, 11)
        outer.addStretch(1)
        outer.addWidget(panel, 0, Qt.AlignHCenter)
        outer.addStretch(1)

        self._opacity = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._opacity)
        self._animation = QPropertyAnimation(self._opacity, b'opacity', self)
        self._animation.finished.connect(self._complete)
        self._animation.valueChanged.connect(self._sync_motion)
        self.finished.connect(self._restore_focus)
        parent.installEventFilter(self)
        self._place()

    def _place(self):
        self.setGeometry(QRect(QPoint(), self._owner.size()))

    def resizeEvent(self, event):
        self._mask.setGeometry(self.rect())
        super().resizeEvent(event)

    def eventFilter(self, watched, event):
        if watched is self._owner:
            if event.type() in (QEvent.Resize, QEvent.Move):
                self._place()
            elif event.type() == QEvent.Close:
                self._previous_focus = None
                self._closing_result = QDialog.Rejected
                self._complete()
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        super().showEvent(event)
        self._cancel.setFocus(Qt.OtherFocusReason)
        if QApplication.instance().property('ui_reduce_motion'):
            self._opacity.setOpacity(1.0)
        else:
            self._animation.setDuration(200)
            self._animation.setEasingCurve(QEasingCurve.InSine)
            self._animation.setStartValue(0.0)
            self._animation.setEndValue(1.0)
            self._animation.start()

    def _sync_motion(self, _value):
        if QApplication.instance().property('ui_reduce_motion'):
            if self._closing_result is None:
                self._animation.stop()
                self._opacity.setOpacity(1.0)
            else:
                self._complete()

    def accept(self):
        self.done(QDialog.Accepted)

    def reject(self):
        self.done(QDialog.Rejected)

    def closeEvent(self, event):
        event.ignore()
        self.reject()

    def done(self, result):
        if self._closing_result is not None or self._completed:
            return
        self._closing_result = result
        self._panel.setGraphicsEffect(None)
        self._animation.stop()
        if QApplication.instance().property('ui_reduce_motion') or not self.isVisible():
            self._complete()
        else:
            self._animation.setDuration(100)
            self._animation.setEasingCurve(QEasingCurve.Linear)
            self._animation.setStartValue(self._opacity.opacity())
            self._animation.setEndValue(0.0)
            self._animation.start()

    def _complete(self):
        if self._closing_result is None or self._completed:
            return
        self._completed = True
        self._animation.stop()
        self._owner.removeEventFilter(self)
        QDialog.done(self, self._closing_result)

    def _restore_focus(self, _result):
        if self._previous_focus is not None and isValid(self._previous_focus):
            self._previous_focus.setFocus(Qt.OtherFocusReason)


def confirmation_dialog(parent, title, text, *, confirm_text):
    return _ConfirmationDialog(parent, title, text, confirm_text=confirm_text)


def _delete_confirmation(parent: QWidget, title: str, text: str) -> QDialog:
    from .common import WrappedMessage, danger_button, ghost_button

    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    layout.addWidget(WrappedMessage(text), 1)

    footer = QHBoxLayout()
    footer.addStretch(1)
    cancel = ghost_button("取消", dialog.reject)
    footer.addWidget(cancel)
    footer.addWidget(danger_button("删除", dialog.accept))
    layout.addLayout(footer)
    fit_dialog(dialog, width=340, height=144, focus=False)
    cancel.setDefault(True)
    cancel.setFocus(Qt.OtherFocusReason)
    return dialog


def open_delete_confirmation(parent: QWidget, title: str, text: str, *, on_finished) -> QDialog:
    """Return to the triggering menu before showing its deletion confirmation."""
    dialog = _delete_confirmation(parent, title, text)

    def finished(result):
        try:
            on_finished(result == QDialog.Accepted)
        finally:
            dialog.deleteLater()

    dialog.finished.connect(finished)
    QTimer.singleShot(0, dialog, dialog.open)
    return dialog


def confirm_delete(parent: QWidget, title: str, text: str) -> bool:
    """Confirm a deletion, with Cancel as the default and escape action."""
    dialog = _delete_confirmation(parent, title, text)
    confirmed = dialog.exec() == QDialog.Accepted
    dialog.deleteLater()
    return confirmed
