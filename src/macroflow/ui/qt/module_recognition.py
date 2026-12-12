"""Cancellable desktop recognition for the module list and editor."""
from __future__ import annotations

import copy
import threading

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import isValid

from macroflow.services.module_probe import recognize_module_once
from .screen import hidden_app_windows


class _RecognitionTest(QObject):
    completed = Signal(object, object, object)
    stop_requested = Signal(object)

    def __init__(self, app):
        super().__init__(app)
        self._app = app
        self._cancel = None
        self._windows = None
        self._ready = False
        self._owner = None
        self._on_result = None
        self._on_cancel = None
        self.completed.connect(self._finish)
        self.stop_requested.connect(self._stop)
        app.aboutToQuit.connect(self.cancel)

    def start(self, owner, target, on_result, on_cancel, *, image_path=None):
        if self._cancel is not None:
            return False
        target = copy.deepcopy(target)
        self._owner = owner.window()
        cancel = self._cancel = threading.Event()
        self._on_result, self._on_cancel = on_result, on_cancel
        self._app.installEventFilter(self)
        try:
            if image_path is None:
                windows = hidden_app_windows(owner)
                windows.__enter__()
                self._windows = windows
            self._ready = True
            if cancel.is_set():
                self._finish(cancel, None, None)
            else:
                threading.Thread(target=self._run, args=(target, cancel, image_path),
                                 name='MacroFlowModuleRecognition', daemon=True).start()
        except Exception as exc:
            self._finish(cancel, None, exc)
        return True

    def _run(self, target, cancel, image_path):
        result = error = None
        try:
            result = recognize_module_once(target, image_path=image_path, cancel=cancel)
        except Exception as exc:  # surfaced by the owner unless the test was cancelled
            error = exc
        self.completed.emit(cancel, result, error)

    def cancel(self):
        cancel = self._cancel
        if cancel is not None:
            cancel.set()
            self.stop_requested.emit(cancel)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.KeyPress and event.key() == Qt.Key_F12
                and isinstance(watched, QWidget) and watched.window() is self._owner):
            self.cancel()
            return False  # Keep the normal F12 handlers independent of the test.
        if watched is self._owner and event.type() in (QEvent.Hide, QEvent.Close):
            self.cancel()
        return False

    def _restore(self):
        windows, self._windows = self._windows, None
        self._ready = False
        self._app.removeEventFilter(self)
        self._owner = None
        if windows is not None:
            windows.__exit__(None, None, None)

    def _stop(self, cancel):
        if cancel is not self._cancel or not self._ready:
            return
        notify, self._on_cancel = self._on_cancel, None
        self._on_result = None
        owner = self._owner
        self._restore()
        if notify is not None and isValid(owner):
            notify()

    def _finish(self, cancel, result, error):
        if cancel is not self._cancel:
            return
        notify = self._on_cancel if cancel.is_set() else self._on_result
        self._on_result = self._on_cancel = None
        owner = self._owner
        self._restore()
        self._cancel = None
        if notify is not None and isValid(owner):
            if cancel.is_set():
                notify()
            else:
                notify(result, error)


def start_recognition_test(owner, target, on_result, on_cancel, *, image_path=None):
    app = QApplication.instance()
    action_test = getattr(app, '_module_action_test', None)
    if action_test is not None and action_test.context is not None:
        return False
    if not hasattr(app, '_module_recognition_test'):
        app._module_recognition_test = _RecognitionTest(app)
    return app._module_recognition_test.start(owner, target, on_result, on_cancel, image_path=image_path)


def cancel_recognition_test():
    test = getattr(QApplication.instance(), '_module_recognition_test', None)
    if test is not None:
        test.cancel()
