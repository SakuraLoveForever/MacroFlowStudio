"""Single map-only top-level overlay owned by the execution UI, not its HUD."""
from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from macroflow.execution.navigation_minimap import navigation_snapshot
from macroflow.input import wininput
from .execution_mini import _playback_screen
from .navigation_minimap import NavigationMinimapPanel


def minimap_rect(area):
    """QScreen work areas and QWidget geometry are already in logical pixels."""
    return QRect(area.x() + 8, area.y() + area.height() - 248, 240, 240)


class NavigationMinimapOverlay(QWidget):
    def __init__(self, context, parent=None):
        # No native parent: hiding/minimizing the Studio or HUD must not hide this map.
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput,
        )
        self.context = context
        self._screen_owner = parent
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(240, 240)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.panel = NavigationMinimapPanel(self)
        layout.addWidget(self.panel)
        self._running = self._paused = False
        self._last_frame = None
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self.refresh)
        # Poll even while hidden: the first valid navigation frame makes us visible.
        self._timer.start()

    def _screen(self, frame):
        if frame.hwnd:
            device = wininput.get_display_device_name_for_window(frame.hwnd)
            screen = next((screen for screen in QApplication.screens() if screen.name() == device), None)
            if screen is not None:
                return screen
        return (_playback_screen(self.context.playback)
                or (self._screen_owner.screen() if self._screen_owner is not None else QApplication.primaryScreen()))

    def handle_event(self, event):
        kind = event.get('kind')
        if kind == 'started':
            self._running = True
            self._paused = False
            self._last_frame = None
            self.panel.render(None)
            self.hide()
        elif kind == 'paused':
            self._paused = bool(event.get('paused'))
        elif kind in ('finished', 'stopped', 'cancelled', 'error'):
            self._running = self._paused = False
            self._last_frame = None
            self.panel.render(None)
            self.hide()

    def refresh(self):
        frame = navigation_snapshot() if self._running else None
        if frame is not None and (self._paused or frame.phase == 'paused'):
            frame = self._last_frame
        if not self.panel.render(frame):
            self._last_frame = None
            self.hide()
            return
        self._last_frame = frame
        self.setGeometry(minimap_rect(self._screen(frame).availableGeometry()))
        if not self.isVisible():
            self.show()

    def shutdown(self):
        self._timer.stop()
        self._running = False
        self._last_frame = None
        self.panel.render(None)
        self.close()
