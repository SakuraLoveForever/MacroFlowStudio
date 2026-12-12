"""Native source editor for handwritten Python scripts."""
from collections import defaultdict
from io import StringIO
import keyword
import token
import tokenize

from PySide6.QtCore import QRect, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFontDatabase, QFontMetrics, QKeySequence, QPainter, QShortcut, QSyntaxHighlighter,
    QTextCharFormat, QTextCursor, QTextDocument, QTextFormat,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QSizePolicy, QTextEdit, QToolButton, QWidget

from .theme import PALETTE, tabler_icon
from .widgets import Card, muted, primary_button, standard_button
from .widgets.flow import FlowLayout


_ACTION_BUTTON_LEFT = 4
_ACTION_BUTTON_SIZE = QSize(24, 20)
_ACTION_ICON_SIZE = QSize(16, 16)
_LINE_NUMBER_LEFT = _ACTION_BUTTON_LEFT + _ACTION_BUTTON_SIZE.width() + 4
_LINE_NUMBER_RIGHT_MARGIN = 7


def python_token_spans(text):
    """Return line-keyed spans in Qt's UTF-16 offsets, including multiline strings."""
    spans = defaultdict(list)
    lines = text.split('\n')
    try:
        for item in tokenize.generate_tokens(StringIO(text).readline):
            name = token.tok_name[item.type]
            role = ('keyword' if name == 'NAME' and keyword.iskeyword(item.string) else
                    'string' if name == 'STRING' or name.startswith(('FSTRING', 'TSTRING')) else
                    {'NUMBER': 'number', 'COMMENT': 'comment'}.get(name))
            if role is None:
                continue
            first, last = item.start[0] - 1, item.end[0] - 1
            for index in range(first, min(last + 1, len(lines))):
                line = lines[index]
                start = item.start[1] if index == first else 0
                end = item.end[1] if index == last else len(line)
                if end > start:
                    before = len(line[:start].encode('utf-16-le')) // 2
                    length = len(line[start:end].encode('utf-16-le')) // 2
                    spans[index].append((before, length, role))
    except (SyntaxError, tokenize.TokenError, UnicodeError):
        pass  # Retain the complete tokens before an unfinished edit.
    return spans


class _PythonHighlighter(QSyntaxHighlighter):
    def __init__(self, document):
        self.spans = {}
        self.styles = {}
        for role, color in (('keyword', PALETTE.special), ('string', PALETTE.success),
                            ('number', PALETTE.accent), ('comment', PALETTE.muted)):
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            self.styles[role] = style
        super().__init__(document)

    def refresh(self, text):
        self.spans = python_token_spans(text) if len(text) <= 512_000 else {}
        self.rehighlight()

    def highlightBlock(self, _text):
        for start, length, role in self.spans.get(self.currentBlock().blockNumber(), ()):
            self.setFormat(start, length, self.styles[role])


class _LineNumbers(QWidget):
    def __init__(self, code):
        super().__init__(code)
        self.code = code
        self.buttons = []
        self.action_icon = tabler_icon("settings-text")
        self.setStyleSheet(f'''
            QToolButton {{
                background: {PALETTE.surface_alt};
                border: 1px solid {PALETTE.border_strong};
                border-radius: 4px;
                padding: 0;
            }}
            QToolButton:hover, QToolButton:focus {{ border-color: {PALETTE.accent}; }}
        ''')

    def refresh_buttons(self):
        for button in self.buttons:
            button.hide()
            button.deleteLater()
        self.buttons.clear()
        by_line = defaultdict(list)
        for action in self.code.action_ranges:
            by_line[action.line].append(action)
        block = self.code.firstVisibleBlock()
        height = self.code.fontMetrics().height()
        button_height = _ACTION_BUTTON_SIZE.height()
        while block.isValid():
            top = round(self.code.blockBoundingGeometry(block).translated(self.code.contentOffset()).top())
            if top > self.height():
                break
            actions = by_line.get(block.blockNumber() + 1)
            if block.isVisible() and top + height >= 0 and actions:
                button = QToolButton(self)
                button.setIcon(self.action_icon)
                button.setIconSize(_ACTION_ICON_SIZE)
                button.setAccessibleName(f'编辑第 {block.blockNumber() + 1} 行动作参数')
                button.setToolTip('编辑动作参数')
                button.setGeometry(_ACTION_BUTTON_LEFT, top + (height - button_height) // 2,
                                   _ACTION_BUTTON_SIZE.width(), button_height)
                button.clicked.connect(lambda _checked=False, values=actions, widget=button: self.edit_actions(values, widget))
                button.show()
                self.buttons.append(button)
            block = block.next()

    def edit_actions(self, actions, button):
        if len(actions) == 1:
            self.code.actionRequested.emit(actions[0])
            return
        from macroflow.services.actions import action_kind_label

        menu = QMenu(self)
        for action in actions:
            menu.addAction(action_kind_label(action.action.get('type', '')),
                           lambda value=action: self.code.actionRequested.emit(value))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor(PALETTE.surface))
        painter.setFont(self.code.font())
        block = self.code.firstVisibleBlock()
        height = self.code.fontMetrics().height()
        number_width = self.width() - _LINE_NUMBER_LEFT - _LINE_NUMBER_RIGHT_MARGIN
        while block.isValid():
            top = round(self.code.blockBoundingGeometry(block).translated(self.code.contentOffset()).top())
            if top > event.rect().bottom():
                break
            if block.isVisible() and top + height >= event.rect().top():
                painter.setPen(QColor(PALETTE.text if block == self.code.textCursor().block() else PALETTE.muted))
                painter.drawText(_LINE_NUMBER_LEFT, top, number_width, height,
                                 Qt.AlignRight, str(block.blockNumber() + 1))
            block = block.next()


class _PythonCodeEdit(QPlainTextEdit):
    actionRequested = Signal(object)

    def __init__(self):
        super().__init__()
        self.setAccessibleName('脚本源码')
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setProperty('_theme_fixed_font', True)
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        minimum_row_height = _ACTION_BUTTON_SIZE.height() + 2
        if QFontMetrics(font).height() < minimum_row_height:
            font.setPointSize(14)
            while QFontMetrics(font).height() < minimum_row_height:
                font.setPointSize(font.pointSize() + 1)
        self.setFont(font)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance('    '))
        self.action_ranges = []
        self.gutter = _LineNumbers(self)
        self.blockCountChanged.connect(self._size_gutter)
        self.updateRequest.connect(self._update_gutter)
        self.cursorPositionChanged.connect(self.highlight_current_line)
        self._size_gutter()

    def _size_gutter(self, *_args):
        number_width = self.fontMetrics().horizontalAdvance('9' * len(str(self.blockCount())))
        width = max(55, _LINE_NUMBER_LEFT + number_width + _LINE_NUMBER_RIGHT_MARGIN)
        self.setViewportMargins(width, 0, 0, 0)
        rect = self.contentsRect()
        self.gutter.setGeometry(QRect(rect.left(), rect.top(), width, rect.height()))
        self.gutter.refresh_buttons()

    def _update_gutter(self, rect, dy):
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())
        self.gutter.refresh_buttons()

    def set_action_ranges(self, actions):
        self.action_ranges = actions
        self.gutter.refresh_buttons()
        self.gutter.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_gutter()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.ControlModifier:
            self.zoomIn(event.angleDelta().y() // 120)
            self.setTabStopDistance(self.fontMetrics().horizontalAdvance('    '))
            self._size_gutter()
            event.accept()
            return
        super().wheelEvent(event)

    def highlight_current_line(self):
        cursor = self.textCursor()
        cursor.clearSelection()
        line = QTextEdit.ExtraSelection()
        line.cursor = cursor
        line.format.setProperty(QTextFormat.FullWidthSelection, True)
        line.format.setBackground(QColor(PALETTE.surface_alt))
        self.setExtraSelections([line])
        self.gutter.update()

    def keyPressEvent(self, event):
        if not self.isReadOnly() and not event.modifiers():
            cursor = self.textCursor()
            if event.key() == Qt.Key_Tab and not cursor.hasSelection():
                cursor.insertText(' ' * (4 - cursor.positionInBlock() % 4))
                return
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not cursor.hasSelection():
                line = cursor.block().text()
                indent = line[:len(line) - len(line.lstrip(' \t'))]
                cursor.insertText('\n' + indent)
                return
        super().keyPressEvent(event)


class PythonSourceEditor(Card):
    actionRequested = Signal(object)
    actionsChanged = Signal(object)

    def __init__(self, save, open_external):
        super().__init__(margins=10)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._buffer = None
        self._location = ''
        self._session = None
        self.toolbar = toolbar = FlowLayout()
        title = QLabel('脚本源码')
        title.setObjectName('CardTitle')
        toolbar.addWidget(title)
        self.state = muted('')
        toolbar.addWidget(self.state)
        self.edit_button = standard_button('编辑源码', self._toggle_editing)
        toolbar.addWidget(self.edit_button)
        self.add_action_button = standard_button('＋ 添加动作')
        toolbar.addWidget(self.add_action_button)
        self.find_button = standard_button('查找', self._open_find)
        self.external_button = standard_button('用 VS Code 打开', open_external)
        self.save_button = primary_button('保存  Ctrl+S', save)
        for button in (self.find_button, self.external_button, self.save_button):
            toolbar.addWidget(button)
        self.body_layout.addLayout(toolbar)
        self.location = muted('')
        self.location.setTextFormat(Qt.PlainText)
        self.location.setWordWrap(True)
        self.body_layout.addWidget(self.location)

        self.find_bar = QWidget()
        search = QHBoxLayout(self.find_bar)
        search.setContentsMargins(0, 0, 0, 0)
        self.query = QLineEdit()
        self.query.setPlaceholderText('查找文字')
        self.query.returnPressed.connect(self._find_next)
        self.query.textEdited.connect(lambda _text: self.find_status.clear())
        search.addWidget(self.query, 1)
        self.find_status = muted('')
        search.addWidget(self.find_status)
        search.addWidget(standard_button('上一个', lambda: self._find_next(back=True)))
        search.addWidget(standard_button('下一个', self._find_next))
        search.addWidget(standard_button('关闭', self._close_find))
        self.body_layout.addWidget(self.find_bar)
        self.find_bar.hide()

        self.code = _PythonCodeEdit()
        self.code.actionRequested.connect(self.actionRequested)
        self.code.setReadOnly(True)
        self.body_layout.addWidget(self.code, 1)
        self._highlighter = _PythonHighlighter(self.code.document())
        self._timer = QTimer(self, interval=180, singleShot=True)
        self._timer.timeout.connect(self._check_syntax)
        self.code.textChanged.connect(self._edited)
        self.code.cursorPositionChanged.connect(self._show_position)
        footer = QHBoxLayout()
        self.syntax = muted('')
        self.syntax.setTextFormat(Qt.PlainText)
        self.syntax.setWordWrap(True)
        self.position = muted('')
        self.position.setWordWrap(False)
        footer.addWidget(self.syntax, 1)
        footer.addWidget(self.position)
        self.body_layout.addLayout(footer)
        for key, command in ((QKeySequence.Save, save), (QKeySequence.Find, self._open_find)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(command)
        dismiss = QShortcut(QKeySequence('Esc'), self.find_bar)
        dismiss.setContext(Qt.WidgetWithChildrenShortcut)
        dismiss.activated.connect(self._close_find)
        self._refresh_controls()

    def bind(self, buffer, location, *, session=None):
        document_changed = buffer is not self._buffer
        self._session = session
        self._location = location
        self.location.setText(location)
        if document_changed or (buffer is not None and buffer.text != self.code.toPlainText()):
            self._buffer = buffer
            self._timer.stop()
            with QSignalBlocker(self.code):
                self.code.setPlainText(buffer.text if buffer is not None else '')
            if document_changed:
                self.code.setReadOnly(True)
            self.code._size_gutter()
            self.code.highlight_current_line()
            self._check_syntax()
        self._refresh_controls()
        self._show_position()

    def _toggle_editing(self):
        self.code.setReadOnly(not self.code.isReadOnly())
        self._refresh_controls()
        if not self.code.isReadOnly():
            self.code.setFocus()

    def refresh_source(self):
        """Apply a parameter edit as one undoable editor operation."""
        cursor = self.code.textCursor()
        position = cursor.position()
        cursor.beginEditBlock()
        cursor.select(QTextCursor.Document)
        cursor.insertText(self._buffer.text)
        cursor.endEditBlock()
        cursor.setPosition(min(position, len(self._buffer.text)))
        self.code.setTextCursor(cursor)
        self._check_syntax()
        self._refresh_controls()

    def _refresh_controls(self):
        buffer = self._buffer
        dirty = buffer is not None and buffer.dirty
        self.state.setText('● 未保存' if dirty else '已保存' if buffer is not None else '')
        self.state.setStyleSheet(f'color: {PALETTE.warning};' if dirty else '')
        edit_label = '编辑源码' if self.code.isReadOnly() else '结束编辑'
        self.edit_button.setText(edit_label)
        self.edit_button.setAccessibleName(edit_label)
        self.edit_button.setEnabled(buffer is not None)
        self.save_button.setEnabled(dirty)
        self.find_button.setEnabled(buffer is not None)
        self.external_button.setEnabled(bool(self._location))

    def _edited(self):
        if self._buffer is not None and (text := self.code.toPlainText()) != self._buffer.text:
            self._buffer.text = text
            self.code.set_action_ranges([])
            self.actionsChanged.emit([])
            self._refresh_controls()
            self.syntax.setText('检查中…')
            self._timer.start()

    def _check_syntax(self):
        if self._buffer is None:
            self.syntax.clear()
            self._highlighter.refresh('')
            self.code.set_action_ranges([])
            return
        text = self._buffer.text
        self._highlighter.refresh(text)
        try:
            compile(text, self._location or '<Python>', 'exec')
        except (SyntaxError, ValueError) as exc:
            self.code.set_action_ranges([])
            line = getattr(exc, 'lineno', None)
            column = getattr(exc, 'offset', None)
            where = f'第 {line} 行，第 {column or 1} 列：' if line else ''
            self.syntax.setText(f'{where}{getattr(exc, "msg", str(exc))}')
            self.syntax.setStyleSheet(f'color: {PALETTE.danger};')
        else:
            self.syntax.setText('语法检查通过')
            self.syntax.setStyleSheet(f'color: {PALETTE.success};')
            if self._session is not None:
                try:
                    actions = self._session.source_actions()
                except (OSError, SyntaxError, ValueError, TypeError) as exc:
                    actions = []
                    self.syntax.setText(str(exc))
                    self.syntax.setStyleSheet(f'color: {PALETTE.warning};')
                self.code.set_action_ranges(actions)
                self.actionsChanged.emit(actions)

    def _show_position(self):
        if self._buffer is None:
            self.position.clear()
            return
        cursor = self.code.textCursor()
        self.position.setText(f'行 {cursor.blockNumber() + 1}，列 {cursor.positionInBlock() + 1}'
                              f'   {self._buffer.encoding.upper()}   脚本')

    def _open_find(self):
        if self._buffer is not None:
            self.find_bar.show()
            self.query.setFocus()
            self.query.selectAll()

    def _close_find(self):
        self.find_bar.hide()
        self.code.setFocus()

    def _find_next(self, *, back=False):
        term = self.query.text()
        if not term:
            return
        flags = QTextDocument.FindBackward if back else QTextDocument.FindFlag(0)
        if not self.code.find(term, flags):
            previous = self.code.textCursor()
            self.code.moveCursor(QTextCursor.End if back else QTextCursor.Start)
            if not self.code.find(term, flags):
                self.code.setTextCursor(previous)
                self.find_status.setText('未找到')
                return
        self.find_status.clear()
