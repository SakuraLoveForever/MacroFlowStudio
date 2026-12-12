"""Read-only preview of a saved recognition template."""
from math import ceil
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout

from macroflow.core.storage import resolve_path
from .widgets import ghost_button


def template_image_path(module: dict, modules: dict[str, dict]) -> Path:
    recognition = module
    if module.get('module_kind') == 'action':
        recognition = modules.get(str(module.get('recognition_key') or ''))
        if not recognition or recognition.get('module_kind') != 'recognition':
            raise ValueError('请先选择有效的识别模块')
    if recognition.get('recognize') != 'image':
        raise ValueError('只有图片识别可以预览模板')
    value = str(recognition.get('template') or '').strip()
    path = resolve_path(value)
    if not value or not path.is_file():
        raise FileNotFoundError('模板图片不存在，请重新选择或截图新建')
    return path


class TemplateImageDialog(QDialog):
    def __init__(self, parent, path: Path):
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModal)
        self.setWindowTitle('模板图片预览')
        self.resize(480, 448)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self.caption = QLabel()
        self.caption.setTextFormat(Qt.PlainText)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(self.picture)
        layout.addWidget(self.scroll, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(ghost_button('关闭', self.accept))
        layout.addLayout(footer)
        self.set_image(path)

    def set_image(self, path: Path) -> None:
        image = QImage(str(path))
        if image.isNull():
            raise ValueError('模板图片无法读取，请重新选择有效的图片')
        self._image = image
        self.caption.setText(f'{path.name} · {image.width()} × {image.height()} 像素')
        self._display_native_pixels()
        self.scroll.horizontalScrollBar().setValue(0)
        self.scroll.verticalScrollBar().setValue(0)

    def _display_native_pixels(self) -> None:
        pixmap = QPixmap.fromImage(self._image)
        # Match the window's DPI so one image pixel occupies one screen pixel.
        pixmap.setDevicePixelRatio(self.devicePixelRatioF())
        size = pixmap.deviceIndependentSize()
        self.picture.setPixmap(pixmap)
        self.picture.setFixedSize(ceil(size.width()), ceil(size.height()))

    def event(self, event):
        handled = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, '_image'):
            self._display_native_pixels()
        return handled


def open_template_image(parent: QDialog, path: Path) -> None:
    window = getattr(parent, '_template_image_window', None)
    if window is None:
        window = parent._template_image_window = TemplateImageDialog(parent, path)
        parent.finished.connect(window.close)
    else:
        window.set_image(path)
    window.show()
    window.raise_()
    window.activateWindow()
