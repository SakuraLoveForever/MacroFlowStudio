"""Native checkbox behavior with Ink Jade spring-eased switch presentation."""
from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QCheckBox, QSizePolicy


class ToggleSwitch(QCheckBox):
    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self._position = 0.0
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setStyleSheet('QCheckBox { background: transparent; border: none; padding: 0; '
                          'font-size: 14px; font-weight: 400; min-height: 22px; }')
        self._motion = QPropertyAnimation(self, b'position', self)
        self._motion.setDuration(160)
        self._motion.setEasingCurve(QEasingCurve.OutBack)
        self.toggled.connect(self._animate_toggle)

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(56 + metrics.horizontalAdvance(self.text()), max(22, metrics.height()))

    def minimumSizeHint(self):
        return self.sizeHint()

    def hitButton(self, point):
        return self.rect().contains(point)

    def _get_position(self):
        return self._position

    def _set_position(self, value):
        if QApplication.instance().property('ui_reduce_motion'):
            self._motion.stop()
            self._position = float(self.isChecked())
        else:
            self._position = value
        self.update()

    position = Property(float, _get_position, _set_position)

    def _animate_toggle(self, checked):
        self._motion.stop()
        end = float(checked)
        if not self.isVisible() or QApplication.instance().property('ui_reduce_motion'):
            self._position = end
            self.update()
        else:
            self._motion.setStartValue(self._position)
            self._motion.setEndValue(end)
            self._motion.start()

    def hideEvent(self, event):
        self._motion.stop()
        self._position = float(self.isChecked())
        super().hideEvent(event)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def _colors(self):
        transparent = QColor(0, 0, 0, 0)
        if not self.isEnabled():
            if self.isChecked():
                return QColor(255, 255, 255, 41), transparent, QColor(255, 255, 255, 77)
            return transparent, QColor(255, 255, 255, 41), QColor(255, 255, 255, 96)
        if self.isChecked():
            color = QColor('#4EBCD2' if self.isDown() else '#8CE0F0' if self.underMouse() else '#6AD4E8')
            return color, color, QColor('#091219')
        fill = QColor(255, 255, 255, 18 if self.isDown() else 10) if self.isDown() or self.underMouse() else transparent
        return fill, QColor(255, 255, 255, 153), QColor(255, 255, 255, 201)

    def _track_rect(self):
        return QRectF(3, (self.height() - 22) / 2 + 1, 40, 20)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        fill, border, thumb = self._colors()
        painter.setPen(border)
        painter.setBrush(fill)
        painter.drawRoundedRect(self._track_rect(), 11, 11)
        painter.setPen(Qt.NoPen)
        painter.setBrush(thumb)
        painter.drawEllipse(QRectF(7 + 20 * self._position, (self.height() - 22) / 2 + 5, 12, 12))
        painter.setPen(QColor('white') if self.isEnabled() else QColor(255, 255, 255, 92))
        painter.setFont(self.font())
        painter.drawText(QRectF(56, 0, self.width() - 56, self.height()), Qt.AlignLeft | Qt.AlignVCenter, self.text())
