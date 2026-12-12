"""Keep the Qt application alive while owned desktops are being released."""

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer


class PrivateRiftQuitGuard(QObject):
    def __init__(self, window, retry_close, *, close_workspace=None):
        super().__init__(window)
        self._context = window.context
        self._retry_close = retry_close
        self._close_workspace = close_workspace
        self._app = QCoreApplication.instance()
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._resume)
        self._app.installEventFilter(self)

    def defer(self) -> bool:
        workspace_closed = self._close_workspace is None or self._close_workspace()
        if workspace_closed and not self._context.defer_private_rift_shutdown():
            self._timer.stop()
            return False
        if not self._timer.isActive():
            self._timer.start()
        return True

    def _resume(self) -> None:
        if not self.defer() and self._retry_close():
            self._app.quit()

    def eventFilter(self, watched, event):
        return (event.type() == QEvent.Type.Quit and watched is self._app and self.defer())
