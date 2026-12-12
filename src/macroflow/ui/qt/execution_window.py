"""Keep Studio pinned or temporarily show an execution window without taking focus."""
from PySide6.QtCore import Qt, QTimer

from macroflow.execution.background_policy import private_desktop_enabled
from macroflow.execution.workspace_instance import companion_workspace
from macroflow.input.wininput import is_window_topmost, set_window_topmost


class ExecutionWindowPolicy:
    def __init__(self, window, context, *, persistent=False):
        self.window = window
        self.context = context
        self.persistent = persistent
        self.original = None
        self.timer = QTimer(window)
        self.timer.setSingleShot(True)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._finish_when_idle)

    @property
    def always_on_top(self):
        return self.persistent and bool(self.context.settings.get('main_window_always_on_top', False))

    def refresh_topmost(self):
        if self.always_on_top and self.original is not None:
            # From this point, manual minimize and tray changes belong to the user.
            self.original = (None, None, False)
        enabled = self.always_on_top or (self.original is not None
                                       and self.context.settings.get('execution_main_window_topmost', True))
        if not set_window_topmost(int(self.window.winId()), enabled):
            self.context.log('无法更新主窗口置顶状态。')

    def handle(self, event):
        kind = event.get('kind')
        if kind == 'started':
            if companion_workspace() is None and private_desktop_enabled(getattr(self.context, "settings", None) or {}):
                return
            if self.original is not None:
                return
            window = self.window
            if self.always_on_top:
                self.original = (None, None, False)
                return
            self.original = (window.windowState(), window.isVisible(), is_window_topmost(int(window.winId())))
            if self.context.settings.get('execution_main_window_topmost', True):
                self._apply_state(window.windowState() & ~Qt.WindowMinimized, True)
                if not set_window_topmost(int(window.winId()), True):
                    self.context.log('无法设置执行主窗口置顶。')
            elif window.isVisible() and not window.isMinimized():
                window.showMinimized()
        elif kind == 'stopped':
            self._restore()
        elif (kind == 'finished' and self.original is not None
              and (event.get('last_run', True) or event.get('ok') is False)):
            self.timer.start()

    def _finish_when_idle(self):
        if self.original is None:
            return
        context = self.context
        if (context.playback.running or getattr(context, '_plugin_round', False)
                or getattr(context, '_pending_workflow_restart', 0)
                or getattr(getattr(context, 'recovery', None), 'phase', None)
                in {'recovering', 'waiting_screen', 'ready', 'relaunching'}):
            self.timer.start()
            return
        self._restore()

    def _apply_state(self, state, visible):
        window = self.window
        attribute = window.testAttribute(Qt.WA_ShowWithoutActivating)
        window.setAttribute(Qt.WA_ShowWithoutActivating, True)
        try:
            window.setWindowState(state)
            (window.show if visible else window.hide)()
        finally:
            window.setAttribute(Qt.WA_ShowWithoutActivating, attribute)

    def _restore(self):
        self.timer.stop()
        if self.original is None:
            return
        state, visible, topmost = self.original
        self.original = None
        if state is not None and not self.always_on_top:
            self._apply_state(state, visible)
        if not set_window_topmost(int(self.window.winId()), self.always_on_top or topmost):
            self.context.log('无法恢复执行主窗口置顶状态。')
