"""Shared page feedback and a fixed-height dock label with readable overflow."""
import time

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Slot
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QLabel, QSizePolicy

from ..theme import PALETTE


NOTICE_TONES = {'success': '已完成', 'error': '错误', 'warning': '警告', 'info': '提示'}


def notice_tone(tone):
    return 'error' if tone == 'danger' else tone if tone in NOTICE_TONES else 'info'


class NoticeReporter:
    """Send page feedback to the shell without adding a widget to its layout."""

    def __init__(self, context):
        self.context = context

    def show_message(self, text, tone='info', duration_ms=5000):
        self.context.report_notice(str(text), tone, duration_ms)


class NoticeState:
    """Hold a notice long enough to read its beginning, scrolling text and tail."""

    pixels_per_second = 40

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.status = ''
        self.notice = None
        self.tone = ''
        self.offset = self.overflow = 0
        self.started_at = self.expires_at = 0

    @property
    def active(self):
        return self.notice is not None

    @property
    def full_text(self):
        return f'{NOTICE_TONES[self.tone]} · {self.notice}' if self.active else self.status

    @property
    def text(self):
        return ' '.join(self.full_text.splitlines())

    def set_status(self, text):
        self.status = str(text)

    def show_notice(self, text, tone, duration_ms):
        self.notice = str(text)
        self.tone = notice_tone(tone)
        self.started_at = self.clock()
        self.expires_at = self.started_at + max(1000, int(duration_ms)) / 1000
        self.offset = self.overflow = 0

    def reflow(self, overflow):
        if not self.active:
            return
        self.overflow = max(0, overflow)
        self.offset = 0
        self.started_at = self.clock()
        # Read the head for one second and hold the tail for another second.
        if self.overflow:
            self.expires_at = max(self.expires_at,
                                  self.started_at + 2 + self.overflow / self.pixels_per_second)

    def advance(self):
        if not self.active:
            return
        now = self.clock()
        if now >= self.expires_at:
            self.notice = None
            self.tone = ''
            self.offset = self.overflow = 0
            return
        self.offset = min(self.overflow, max(0, now - self.started_at - 1) * self.pixels_per_second)


class DockNoticeLabel(QLabel):
    """Paint overflow inside the dock's existing space, without changing geometry."""

    def __init__(self, parent=None):
        self._state = NoticeState()
        self._shown_text = self._shown_full_text = self._shown_tone = ''
        self._timer = None
        super().__init__(parent)
        self.setTextFormat(Qt.PlainText)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._tick)

    def setText(self, text):
        self._state.set_status(text)
        self._refresh()

    @Slot(str, str, int)
    def show_notice(self, text, tone='info', duration_ms=5000):
        self._state.show_notice(text, tone, duration_ms)
        self._refresh()
        self._reflow()
        self._timer.start()

    def _refresh(self):
        text = self._state.text
        if text != self._shown_text:
            self._shown_text = text
            QLabel.setText(self, text)
        full_text = self._state.full_text
        if full_text != self._shown_full_text:
            self._shown_full_text = full_text
            self.setToolTip(full_text)
            self.setAccessibleName(full_text)
        tone = self._state.tone
        if tone != self._shown_tone:
            self._shown_tone = tone
            color = {'success': PALETTE.success, 'error': PALETTE.danger,
                     'warning': PALETTE.warning, 'info': PALETTE.accent}.get(tone)
            self.setStyleSheet(f'color: {color};' if color else '')
        self.update()

    def _reflow(self):
        width = self.fontMetrics().horizontalAdvance(self._state.text)
        self._state.reflow(width - self.contentsRect().width())

    def _tick(self):
        self._state.advance()
        self._refresh()
        if not self._state.active:
            self._timer.stop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._reflow()

    def paintEvent(self, event):
        if not self._state.active or not self._state.overflow:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        rect = self.contentsRect()
        painter.setClipRect(rect)
        painter.setPen(self.palette().color(QPalette.WindowText))
        width = self.fontMetrics().horizontalAdvance(self._state.text)
        painter.drawText(QRectF(rect.x() - self._state.offset, rect.y(), width, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine, self._state.text)
