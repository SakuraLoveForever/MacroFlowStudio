"""Native 60fps PySide6 motion primitives with reduced-motion fallback."""
from __future__ import annotations

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QDialog, QGraphicsOpacityEffect, QWidget

from .theme import PALETTE


_ACTIVE_PULSE_PHASES = frozenset({"running", "recording", "recovering"})


def reduce_motion_enabled() -> bool:
    app = QApplication.instance()
    return bool(app is not None and app.property("ui_reduce_motion"))


class SlidingNavIndicator(QWidget):
    """Vertical 3px Ice Jade pill that glides smoothly along the navigation rail."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedWidth(3)
        self._target_y = 0
        self._pill_height = 18
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_step)
        self.hide()

    def _on_step(self, value) -> None:
        self.move(self.x(), int(value))

    def move_to(self, target: QWidget | None, *, animate: bool = True) -> None:
        parent = self.parentWidget()
        if target is None or parent is None or target.isHidden():
            self._anim.stop()
            self.hide()
            return
        top_left = target.mapTo(parent, target.rect().topLeft())
        pill_h = max(14, min(22, round(target.height() * 0.56)))
        target_y = top_left.y() + max(0, (target.height() - pill_h) // 2)
        target_x = max(0, top_left.x())
        self._pill_height = pill_h
        self.setFixedSize(3, pill_h)
        if not self.isVisible():
            self.move(target_x, target_y)
            self.show()
            self.raise_()
            return
        self.raise_()
        if not animate or reduce_motion_enabled() or not parent.isVisible():
            self._anim.stop()
            self.move(target_x, target_y)
            return
        self._anim.stop()
        self.move(target_x, self.y())
        self._anim.setStartValue(self.y())
        self._anim.setEndValue(target_y)
        self._anim.start()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(PALETTE.accent))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 1.5, 1.5)


class LivePulseDot(QWidget):
    """Status core dot with subtle 1800ms breathing halo for active execution."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._phase = "idle"
        self._pulse = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(1800)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setLoopCount(-1)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)
        self._anim.valueChanged.connect(self._on_pulse)

    def sizeHint(self) -> QSize:
        return QSize(16, 16)

    def _on_pulse(self, value) -> None:
        self._pulse = float(value)
        self.update()

    def _phase_color(self) -> QColor:
        if self._phase in {"running", "completed"}:
            return QColor(PALETTE.success)
        if self._phase in {"recording", "failed"}:
            return QColor(PALETTE.danger)
        if self._phase in {"paused", "recovering", "stopping"}:
            return QColor(PALETTE.warning)
        return QColor(PALETTE.muted)

    def set_phase(self, phase: str) -> None:
        normalized = str(phase or "idle").strip().casefold()
        self._phase = normalized
        if normalized in _ACTIVE_PULSE_PHASES and self.isVisible() and not reduce_motion_enabled():
            if self._anim.state() != QAbstractAnimation.Running:
                self._anim.start()
        else:
            self._anim.stop()
            self._pulse = 0.0
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._phase in _ACTIVE_PULSE_PHASES and not reduce_motion_enabled():
            if self._anim.state() != QAbstractAnimation.Running:
                self._anim.start()

    def hideEvent(self, event) -> None:
        self._anim.stop()
        self._pulse = 0.0
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        color = self._phase_color()
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        if self._phase in _ACTIVE_PULSE_PHASES and not reduce_motion_enabled():
            halo = QColor(color)
            halo_alpha = round(95 * (1.0 - self._pulse))
            halo.setAlpha(max(18, halo_alpha))
            radius = 3.5 + 4.0 * self._pulse
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))
        painter.setBrush(color)
        painter.drawEllipse(QRectF(cx - 3.5, cy - 3.5, 7.0, 7.0))


def animate_page_enter(widget: QWidget | None) -> None:
    """Gentle 180ms opacity crossfade when switching visible pages."""
    if widget is None or not widget.isVisible() or reduce_motion_enabled():
        if widget is not None and widget.graphicsEffect() is not None:
            widget.setGraphicsEffect(None)
        return
    prev_anim = getattr(widget, "_ink_enter_anim", None)
    if prev_anim is not None:
        prev_anim.stop()
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(180)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    widget._ink_enter_anim = anim

    def _cleanup() -> None:
        if getattr(widget, "_ink_enter_anim", None) is anim:
            widget._ink_enter_anim = None
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_cleanup)
    anim.start(QAbstractAnimation.DeleteWhenStopped)


def animate_dialog_pop(dialog: QDialog | None) -> None:
    """Crisp 150ms fade-in for floating dialogs like CommandPalette."""
    if dialog is None or reduce_motion_enabled():
        return
    anim = QPropertyAnimation(dialog, b"windowOpacity", dialog)
    anim.setDuration(150)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    dialog._ink_pop_anim = anim
    anim.start(QAbstractAnimation.DeleteWhenStopped)
