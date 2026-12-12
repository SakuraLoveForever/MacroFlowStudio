"""On-demand desktop coordinate reader and drag-to-inspect finder."""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from macroflow.input.wininput import get_cursor_pos
from macroflow.input.pointer_tools import CoordinateRead, capture_shortcuts, inspect_pointer_window
from .widgets.dialog import fit_dialog


class CoordinateReader(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle('实时鼠标坐标')
        self.capture = CoordinateRead()
        self.copied = ''
        layout = QVBoxLayout(self)
        self.position_label = QLabel('移动鼠标读取坐标')
        self.position_label.setObjectName('BindingTitle')
        layout.addWidget(self.position_label)
        layout.addWidget(QLabel('Ctrl+C 复制坐标并退出 · Esc 取消'))
        stop = QPushButton('停止读取')
        stop.clicked.connect(self.reject)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(stop)
        layout.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._poll)
        fit_dialog(self, width=360, height=220)

    def start(self):
        self.timer.start()
        self.show()

    def _poll(self):
        copy, cancel = capture_shortcuts()
        text = self.capture.update(get_cursor_pos(), copy=copy, cancel=cancel)
        x, y = self.capture.position
        self.position_label.setText(f'X: {x}    Y: {y}')
        if text is not None:
            QGuiApplication.clipboard().setText(text)
            self.copied = text
            self.accept()
        elif not self.capture.active:
            self.reject()

    def done(self, result):
        self.timer.stop()
        self.capture.active = False
        super().done(result)


class WindowFinder(QPushButton):
    inspected = Signal(str)

    def __init__(self, parent=None):
        super().__init__('按住并拖到目标窗口', parent)
        self.setToolTip('按住左键拖到目标软件，松开读取进程名、标题、路径和窗口类。')
        self._reading = False

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._reading = True
            self.setCursor(Qt.CrossCursor)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._reading:
            self._reading = False
            self.unsetCursor()
            self.inspected.emit(inspect_pointer_window(*get_cursor_pos()))
        super().mouseReleaseEvent(event)
