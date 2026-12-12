"""Row-list recognition test: run the diagnostic and show an annotated frame."""
from __future__ import annotations

import threading

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget,
)

from macroflow.services.row_diagnostic import run_row_list_diagnostic
from macroflow.ui.qt.widgets.common import ghost_button, primary_button, standard_button
from .widgets.dialog import fit_dialog


def frame_qimage(array) -> QImage | None:
    """Copy a BGR numpy frame into a detached QImage."""
    if not isinstance(array, np.ndarray) or array.ndim < 2:
        return None
    height, width = int(array.shape[0]), int(array.shape[1])
    if array.ndim == 2:
        image = QImage(array.data, width, height, int(array.strides[0]),
                       QImage.Format_Grayscale8)
    else:
        image = QImage(array.data, width, height, int(array.strides[0]),
                       QImage.Format_BGR888)
    return image.copy()


def annotated_qimage(result: dict) -> QImage | None:
    """Draw every recognised cell (green hit / red miss) on the captured frame."""
    image = frame_qimage(result.get("image_array"))
    if image is None:
        return None
    origin_x, origin_y = (int(v) for v in (result.get("image_origin") or (0, 0)))
    painter = QPainter(image)
    try:
        font = QFont("Microsoft YaHei UI")
        font.setPointSize(8)
        painter.setFont(font)
        for cell in result.get("cells") or []:
            region = cell.get("region") or []
            if len(region) != 4:
                continue
            x = int(region[0]) - origin_x
            y = int(region[1]) - origin_y
            width = max(1, int(region[2]))
            height = max(1, int(region[3]))
            matched = bool(cell.get("matched"))
            color = QColor("#2EA8D8") if matched else QColor("#FF7287")
            painter.setPen(QPen(color, 2))
            painter.drawRect(x, y, width, height)
            label = str(cell.get("text") or "")
            if not label:
                continue
            metrics = painter.fontMetrics()
            text_width = min(metrics.horizontalAdvance(label) + 6, max(width, 80))
            top = y if y > 18 else y + height + 2
            painter.fillRect(x, top - 15, text_width, 15, QColor(8, 18, 31, 200))
            painter.setPen(QPen(color))
            painter.drawText(x + 3, top - 3, metrics.elidedText(label, Qt.ElideRight, max(10, text_width - 6)))
    finally:
        painter.end()
    return image


class RowListDiagnosticRunner(QObject):
    """Run one diagnostic pass off the UI thread and deliver the result."""

    finished = Signal(object, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.lines: list[str] = []
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, action: dict, *, hwnd: int | None, image_path: str | None) -> bool:
        if self.running:
            return False
        self.lines = []
        self._cancel.clear()
        action = dict(action or {})
        image_path = str(image_path or "") or None

        def worker() -> None:
            result = error = None
            try:
                result = run_row_list_diagnostic(
                    action, hwnd=hwnd, image_path=image_path,
                    result_sink=self.lines.append, cancel=self._cancel,
                )
            except Exception as exc:  # noqa: BLE001 - reported verbatim in the dialog
                error = exc
            self.finished.emit(result, error)

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        return True

    def cancel(self) -> None:
        self._cancel.set()


class RowListDiagnosticDialog(QDialog):
    def __init__(self, parent: QWidget | None, result: dict | None, error: Exception | None,
                 lines: list[str], subject: str = "列表逐行") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{subject}识别结果")
        self.resize(860, 620)
        self.result = dict(result or {})
        self.error = error
        self._image: QImage | None = None
        self._annotated = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        if error is not None:
            summary = f"识别失败：{error}"
        else:
            cells = self.result.get("cells") or []
            hits = sum(1 for cell in cells if cell.get("matched"))
            summary = f"识别完成：共 {len(cells)} 个格子，{hits} 个命中；未执行点击。"
        self.summary = QLabel(summary)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        toolbar = QHBoxLayout()
        self.show_cells = QCheckBox("显示格子与识别文字")
        self.show_cells.setChecked(True)
        self.show_cells.toggled.connect(self._refresh_image)
        toolbar.addWidget(self.show_cells)
        toolbar.addStretch(1)
        save = standard_button("保存图片")
        save.clicked.connect(self._save_image)
        toolbar.addWidget(save)
        layout.addLayout(toolbar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(self.picture)
        layout.addWidget(self.scroll, 3)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumBlockCount(4000)
        self.detail.setPlaceholderText("暂无诊断日志。")
        self.detail.setPlainText("\n".join(lines))
        layout.addWidget(self.detail, 2)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = primary_button("关闭")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._refresh_image()
        fit_dialog(self, width=860, height=620)

    def _refresh_image(self) -> None:
        if self.error is not None:
            self.picture.setText(f"识别失败：{self.error}")
            return
        self._image = annotated_qimage(self.result) if self.show_cells.isChecked() else frame_qimage(
            self.result.get("image_array"),
        )
        if self._image is None or self._image.isNull():
            self.picture.setText("没有可显示的截图。")
            return
        pixmap = QPixmap.fromImage(self._image)
        available = self.scroll.viewport().size()
        if available.width() > 80 and available.height() > 80:
            pixmap = pixmap.scaled(available, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.picture.setPixmap(pixmap)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_image()

    def _save_image(self) -> None:
        if self._image is None or self._image.isNull():
            QMessageBox.information(self, "没有图片", "本次诊断没有可保存的截图。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "保存识别结果", "row-list-diagnostic.png",
            "图片文件 (*.png);;所有文件 (*)",
        )
        if not path:
            return
        if not self._image.save(path):
            QMessageBox.warning(self, "保存失败", f"无法写入 {path}")


def test_row_list(parent: QWidget, action: dict, *, image_path: str | None = None) -> RowListDiagnosticRunner | None:
    """Start a non-clicking diagnostic and show the result when it finishes."""
    runner = RowListDiagnosticRunner(parent)
    window = parent.window()
    hidden = window.isVisible()
    if hidden:
        window.hide()

    def restore() -> None:
        if hidden:
            window.show()

    def finished(result, error) -> None:
        restore()
        if parent.isVisible():
            RowListDiagnosticDialog(parent, result, error, list(runner.lines)).exec()

    runner.finished.connect(finished)
    if not runner.start(action, hwnd=None, image_path=image_path):
        restore()
        return None
    return runner
