"""Qt lifecycle for a real, single-run module diagnostic."""
import uuid

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from macroflow.services.module_test import start_module_test
from .screen import hidden_app_windows


class _ModuleActionTest(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.context = self.owner = self.windows = None
        self.label = ''
        self.on_result = self.on_cancel = None
        app.aboutToQuit.connect(self.cancel)

    def start(self, owner, context, obj, modules, *, key, on_result, on_cancel):
        recognition = getattr(self.app, '_module_recognition_test', None)
        if (self.context is not None or context.playback.running or context.recording.running
                or (recognition is not None and recognition._cancel is not None)):
            return False
        self.context, self.owner = context, owner.window()
        self.label = f'模块测试 · {obj.get("name") or key} · {uuid.uuid4().hex[:8]}'
        self.on_result, self.on_cancel = on_result, on_cancel
        stop_generation = context.playback.stop_generation
        context.playbackEvent.connect(self._event)
        self.app.installEventFilter(self)
        try:
            self.windows = hidden_app_windows(owner)
            self.windows.__enter__()
            # Parking processes queued events, including the global stop hotkey.
            if context.playback.stop_generation != stop_generation:
                target = self.owner
                self._restore()
                if isValid(target):
                    on_cancel()
                return True
            if not start_module_test(context.playback, obj, modules, key=key, label=self.label,
                                     hwnd=context.bound_hwnd):
                self._restore()
                return False
        except Exception:
            self._restore()
            raise
        return True

    def cancel(self):
        if self.context is not None:
            self.context.playback.stop()

    def eventFilter(self, watched, event):
        if (self.context is not None and isinstance(watched, QWidget)
                and watched.window() is self.owner):
            if event.type() == QEvent.KeyPress and event.key() == Qt.Key_F12:
                self.cancel()
            elif watched is self.owner and event.type() in (QEvent.Close, QEvent.Hide):
                self.cancel()
        return False

    def _restore(self):
        context, windows = self.context, self.windows
        self.context = self.owner = self.windows = None
        self.on_result = self.on_cancel = None
        self.app.removeEventFilter(self)
        if context is not None:
            context.playbackEvent.disconnect(self._event)
        if windows is not None:
            windows.__exit__(None, None, None)

    def _event(self, event):
        if event.get('kind') != 'finished' or event.get('label') != self.label:
            return
        owner, finished, cancelled = self.owner, self.on_result, self.on_cancel
        self._restore()
        if owner is None or not isValid(owner):
            return
        if event.get('stopped'):
            cancelled()
        elif event.get('ok'):
            finished((True, '模块已执行完成'), None)
        else:
            finished(None, RuntimeError(event.get('detail') or '模块执行失败'))


def start_module_action_test(owner, context, obj, modules, *, key='', on_result, on_cancel):
    if context is None:
        raise ValueError('当前编辑器没有可用的执行会话')
    app = QApplication.instance()
    if not hasattr(app, '_module_action_test'):
        app._module_action_test = _ModuleActionTest(app)
    return app._module_action_test.start(owner, context, obj, modules, key=key,
                                         on_result=on_result, on_cancel=on_cancel)
