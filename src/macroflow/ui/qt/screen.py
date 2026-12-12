"""Native Qt screen pickers used by module/action editors.

These are ordinary translucent widgets: no Tk, no WebView, no animation loop.
They capture one drag (region) or one click (point) and close immediately.
"""
from __future__ import annotations

from contextlib import contextmanager
from ntpath import basename

from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QPainter, QPen, QWindow
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QMessageBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from macroflow.core.process_library import load_process_names
from macroflow.input.wininput import dwmapi, get_cursor_pos, get_virtual_screen_rect, WindowInfo, enum_windows
from macroflow.input.pointer_tools import capture_shortcuts
from .theme import PALETTE, app_font
from .widgets import primary_button, standard_button
from .widgets.dialog import fit_dialog


def virtual_geometry() -> QRect:
    rect = QRect()
    for screen in QGuiApplication.screens():
        rect = rect.united(screen.geometry())
    return rect if not rect.isNull() else QRect(0, 0, 1280, 720)


class _ScreenMask(QDialog):
    def __init__(self, tip: str, cursor: Qt.CursorShape) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setGeometry(virtual_geometry())
        self.setCursor(cursor)
        self.setMouseTracking(True)
        self.tip = tip
        self.origin = QPoint()
        self.current = QPoint()
        self.dragging = False
        self.result_rect = QRect()
        # 这个窗口带 WindowDoesNotAcceptFocus，键盘事件基本收不到，所以 Esc
        # 取消靠 50ms 轮询 GetAsyncKeyState，keyPressEvent 只是兜底。
        self._escape_timer = QTimer(self)
        self._escape_timer.setInterval(50)
        self._escape_timer.timeout.connect(self._cancel_on_escape)
        self.finished.connect(self._escape_timer.stop)
        self._escape_timer.start()

    def _cancel_on_escape(self):
        # This no-activate overlay cannot rely on receiving keyPressEvent.
        if capture_shortcuts()[1]:
            self.reject()

    def prompt_rect(self):
        margin = min(24, max(0, min(self.width(), self.height()) // 8))
        width = max(1, min(520, self.width() - margin * 2))
        metrics = QFontMetrics(app_font(10))
        text = metrics.boundingRect(QRect(0, 0, max(1, width - 32), 1000),
                                    Qt.TextWordWrap, self.tip)
        height = min(max(76, text.height() + 48), self.height() - margin * 2)
        return QRect(margin, margin, width, height)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(4, 10, 17, 168))
        if self.dragging:
            selection = QRect(self.origin, self.current).normalized()
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(selection, Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor(PALETTE.accent), 2))
            painter.drawRect(selection.adjusted(1, 1, -1, -1))
            painter.setPen(QColor(PALETTE.text))
            painter.setFont(app_font(10))
            painter.drawText(
                selection.adjusted(6, 6, -6, -6),
                Qt.AlignLeft | Qt.AlignTop,
                f"{selection.width()} × {selection.height()}",
            )
        box = self.prompt_rect()
        fill = QColor(PALETTE.sidebar)
        fill.setAlpha(242)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(PALETTE.border_strong), 1))
        painter.drawRoundedRect(box, 8, 8)
        painter.setPen(QColor(PALETTE.text))
        painter.setFont(app_font(10))
        painter.drawText(box.adjusted(16, 12, -16, -32),
                         Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop, self.tip)
        painter.setPen(QColor(PALETTE.muted))
        painter.setFont(app_font(9))
        painter.drawText(box.adjusted(16, box.height() - 28, -16, -8),
                         Qt.AlignVCenter | Qt.AlignLeft, "Esc 取消")

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        self.dragging = True
        self.native_origin = get_cursor_pos()
        self.origin = event.position().toPoint()
        self.current = self.origin
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.dragging:
            self.current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or not self.dragging:
            return
        self.dragging = False
        rect = QRect(self.origin, event.position().toPoint()).normalized()
        if rect.width() < 3 or rect.height() < 3:
            self.reject()
            return
        x1, y1 = self.native_origin
        x2, y2 = get_cursor_pos()
        self.result_rect = QRect(min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1))
        self.accept()

    def keyPressEvent(self, event) -> None:
        # 兜底路径：窗口偶尔能拿到焦点时（例如从模态对话框唤起）走这里。
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)


class _PointMask(_ScreenMask):
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        x, y = get_cursor_pos()
        self.result_rect = QRect(x, y, 1, 1)
        self.accept()

    def mouseMoveEvent(self, event) -> None:
        self.current = event.position().toPoint()
        self.update()


class _OffsetMask(_ScreenMask):
    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton or not self.dragging:
            return
        self.dragging = False
        end_x, end_y = get_cursor_pos()
        self.result_offset = [end_x - self.native_origin[0], end_y - self.native_origin[1]]
        self.accept()


def _window_depth(window: QWindow) -> int:
    depth = 0
    parent = window.transientParent()
    while parent is not None:
        depth += 1
        parent = parent.transientParent()
    return depth


def _park_windows() -> list[tuple[QWidget, float]]:
    taken = [
        (widget, widget.windowOpacity())
        for widget in QApplication.topLevelWidgets()
        if widget.isVisible()
        and (window := widget.windowHandle()) is not None
        and window.isVisible()
    ]
    taken.sort(key=lambda item: _window_depth(item[0].windowHandle()))
    for widget, _opacity in reversed(taken):
        widget.setWindowOpacity(0.0)
    QGuiApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
    return taken


def _restore_windows(windows: list[tuple[QWidget, float]], parent: QWidget | None = None) -> None:
    for widget, opacity in windows:
        try:
            widget.setWindowOpacity(opacity)
        except RuntimeError:
            pass
    if parent is not None:
        try:
            owner = parent.window()
            owner.raise_()
            owner.activateWindow()
        except RuntimeError:
            pass


@contextmanager
def hidden_app_windows(parent: QWidget | None = None):
    parked = _park_windows()
    try:
        if dwmapi.DwmFlush() < 0:
            raise OSError("等待桌面画面刷新失败。")
        yield
    finally:
        _restore_windows(parked, parent)


def pick_region(parent: QWidget | None, tip: str) -> list[int] | None:
    parked = _park_windows()
    try:
        mask = _ScreenMask(tip, Qt.CrossCursor)
        accepted = mask.exec() == QDialog.Accepted
        if not accepted:
            return None
        rect = mask.result_rect
        return [rect.x(), rect.y(), rect.width(), rect.height()]
    finally:
        _restore_windows(parked, parent)


def pick_point(parent: QWidget | None, tip: str) -> list[int] | None:
    parked = _park_windows()
    try:
        mask = _PointMask(tip, Qt.PointingHandCursor)
        accepted = mask.exec() == QDialog.Accepted
        if not accepted:
            return None
        point = mask.result_rect.topLeft()
        return [point.x(), point.y()]
    finally:
        _restore_windows(parked, parent)


def pick_offset(parent: QWidget | None, tip: str) -> list[int] | None:
    parked = _park_windows()
    try:
        mask = _OffsetMask(tip, Qt.CrossCursor)
        return mask.result_offset if mask.exec() == QDialog.Accepted else None
    finally:
        _restore_windows(parked, parent)


def flash_region_hidden(parent: QWidget, region: list[int], duration_ms: int = 3000) -> bool:
    from macroflow.ui.detect_overlay import hide_overlay
    if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
        return False
    key = 'region-preview'
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(50)
    def cancel_on_escape():
        if capture_shortcuts()[1]:
            loop.quit()
    timer.timeout.connect(cancel_on_escape)
    with hidden_app_windows(parent):
        try:
            if not flash_region(region, '识别区域', duration_ms, key=key):
                return False
            timer.start()
            QTimer.singleShot(duration_ms, loop.quit)
            loop.exec()
        finally:
            timer.stop()
            hide_overlay(key)
    return True


def flash_region(region: list[int], label: str = "识图区域", duration_ms: int = 3000,
                 key: str = "") -> bool:
    try:
        x, y, width, height = (int(part) for part in region)
    except (TypeError, ValueError):
        return False
    if width <= 0 or height <= 0:
        return False
    from macroflow.ui.detect_overlay import show_overlay
    # key 是发起方收高亮块用的把手（全局模块的倒计时高亮每帧重画、命中后
    # hide_overlay(key)）；不带 key 的话那块高亮只能等自己过期。
    options = {"key": key} if key else {}
    return bool(show_overlay(x, y, width, height, label=label, duration_ms=duration_ms, **options))



class WindowPickerDialog(QDialog):
    """Pick a live window, with saved processes available for pre-window targets."""

    def __init__(self, parent: QWidget | None = None, *, allow_saved_processes: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择窗口")
        self.selected: dict | None = None
        self._windows: list[WindowInfo] = []
        self._saved_names: list[str] = []
        self._saved_error = ""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        heading = QLabel("选择执行前要激活的窗口或已保存进程。" if allow_saved_processes else
                         "选择执行前要激活的窗口；刷新可重新读取当前窗口列表。")
        heading.setObjectName("Muted")
        heading.setWordWrap(True)
        layout.addWidget(heading)
        self.table = self._make_table(["窗口标题", "进程", "类名"])
        self.tabs = None
        self.saved_table = None
        if allow_saved_processes:
            self.saved_table = self._make_table(["进程", "状态"])
            header = self.saved_table.horizontalHeader()
            header.setSectionResizeMode(1, header.ResizeMode.Stretch)
            self.tabs = QTabWidget()
            self.tabs.addTab(self.table, "当前窗口")
            self.tabs.addTab(self.saved_table, "已保存进程")
            self.tabs.currentChanged.connect(self._update_selection)
        layout.addWidget(self.tabs if self.tabs is not None else self.table, 1)
        self.empty_label = QLabel()
        self.empty_label.setObjectName("Muted")
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)
        row = QHBoxLayout()
        row.addWidget(standard_button("刷新", self._reload))
        row.addStretch(1)
        row.addWidget(standard_button("取消", self.reject))
        self.choose_button = primary_button("选择", self._accept)
        self.choose_button.setEnabled(False)
        row.addWidget(self.choose_button)
        layout.addLayout(row)
        self._reload()
        fit_dialog(self, width=640, height=460)

    def _make_table(self, columns: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setWordWrap(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        for column in range(1, len(columns)):
            header.setSectionResizeMode(column, header.ResizeMode.ResizeToContents)
        table.doubleClicked.connect(lambda _index: self._accept())
        table.itemSelectionChanged.connect(self._update_selection)
        return table

    def _reload(self) -> None:
        try:
            self._windows = [info for info in enum_windows() if info.title]
        except Exception:
            self._windows = []
        self.table.clearSelection()
        self.table.setRowCount(len(self._windows))
        for row, info in enumerate(self._windows):
            exe = basename(info.process_path or "")
            values = (info.title, exe or "—", info.class_name)
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0 and info.process_path and str(info.process_path) != str(value):
                    item.setToolTip(str(info.process_path))
                self.table.setItem(row, column, item)
        if self._windows:
            self.table.selectRow(0)
        if self.saved_table is not None:
            active = {basename(info.process_path or "").casefold() for info in self._windows}
            self._saved_error = ""
            try:
                self._saved_names = [name for name in load_process_names() if name.casefold() not in active]
            except (OSError, ValueError) as exc:
                self._saved_names = []
                self._saved_error = f"读取进程名库失败：{exc}"
            self.saved_table.clearSelection()
            self.saved_table.setRowCount(len(self._saved_names))
            for row, name in enumerate(self._saved_names):
                self.saved_table.setItem(row, 0, QTableWidgetItem(name))
                self.saved_table.setItem(row, 1, QTableWidgetItem("已保存 · 当前无可选窗口"))
            if self._saved_names:
                self.saved_table.selectRow(0)
        self._update_selection()

    def _selection(self) -> tuple[bool, int]:
        saved = self.tabs is not None and self.tabs.currentWidget() is self.saved_table
        table = self.saved_table if saved else self.table
        rows = table.selectionModel().selectedRows()
        return saved, rows[0].row() if rows else -1

    def _update_selection(self) -> None:
        saved, row = self._selection()
        message = ""
        if saved:
            if 0 <= row < len(self._saved_names):
                message = f"已选 {self._saved_names[row]}，执行时按进程名匹配窗口。"
            elif not self._saved_names:
                message = self._saved_error or "暂无当前无可选窗口的已保存进程。"
        elif not self._windows:
            message = "暂无可选窗口，请打开目标程序后刷新。"
        self.empty_label.setText(message)
        self.empty_label.setVisible(bool(message))
        self.choose_button.setEnabled(row >= 0)

    def _accept(self) -> None:
        saved, row = self._selection()
        if saved:
            if 0 <= row < len(self._saved_names):
                self.selected = {"process_name": self._saved_names[row]}
                self.accept()
            return
        if not 0 <= row < len(self._windows):
            return
        info = self._windows[row]
        self.selected = {
            "title": info.title,
            "class_name": info.class_name,
            "process_path": info.process_path,
            "hwnd": int(info.hwnd),
        }
        self.accept()

class CoordinateFlashDialog(QDialog):
    """Flash a marker around an entered desktop coordinate (old Tk 坐标闪烁定位)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("坐标闪烁定位")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        screen = get_virtual_screen_rect()
        left, top = int(screen['left']), int(screen['top'])
        right = left + int(screen['width']) - 1
        bottom = top + int(screen['height']) - 1
        row = QHBoxLayout()
        self.x_spin = QSpinBox()
        self.x_spin.setRange(left, right)
        self.x_spin.setValue(max(left, min(right, 0)))
        self.y_spin = QSpinBox()
        self.y_spin.setRange(top, bottom)
        self.y_spin.setValue(max(top, min(bottom, 0)))
        for label, spin in (('X 坐标', self.x_spin), ('Y 坐标', self.y_spin)):
            column = QVBoxLayout()
            column.setSpacing(8)
            column.addWidget(QLabel(label))
            column.addWidget(spin)
            row.addLayout(column, 1)
        layout.addLayout(row)
        hint = QLabel("使用屏幕坐标，支持多显示器的负坐标。")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(QPushButton("关闭", clicked=self.reject))
        flash = QPushButton("闪烁定位")
        flash.setObjectName("Primary")
        flash.clicked.connect(self._flash)
        buttons.addWidget(flash)
        layout.addLayout(buttons)
        fit_dialog(self, width=440, height=300)

    def _flash(self) -> None:
        x, y = int(self.x_spin.value()), int(self.y_spin.value())
        screen = get_virtual_screen_rect()
        left, top = int(screen['left']), int(screen['top'])
        if not (left <= x < left + int(screen['width']) and top <= y < top + int(screen['height'])):
            QMessageBox.information(self, "坐标超出屏幕", "请输入当前显示器范围内的屏幕坐标。")
            return
        host = self.parentWidget()
        if host is not None:
            host.window().hide()
        flash_region([x - 14, y - 14, 28, 28], f"({x}, {y})", 3000)
        QTimer.singleShot(3200, lambda: host is not None and host.window().show())
