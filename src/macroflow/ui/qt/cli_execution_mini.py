"""Deliver terminal playback events to the existing HUD on the Qt thread."""
from __future__ import annotations

import logging
from queue import Empty, SimpleQueue
from types import SimpleNamespace

from macroflow.core import storage
from macroflow.core.display_dpi import enable_per_monitor_dpi_awareness


class CliExecutionMini:
    def __init__(self, settings: dict, playback) -> None:
        enable_per_monitor_dpi_awareness()
        self._settings = settings
        self._playback = playback
        self._events: SimpleQueue[dict] | None = SimpleQueue()
        self._started: dict | None = None
        self._app = None
        self._mini = None
        self._navigation_minimap = None

    def _create_window(self) -> None:
        from PySide6.QtWidgets import QApplication

        from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
        from macroflow.ui.qt.navigation_minimap_overlay import NavigationMinimapOverlay
        from macroflow.ui.qt.theme import FONT_SCALE_KEY, apply_theme

        settings, playback = self._settings, self._playback
        app = QApplication.instance()
        if app is None:
            app = QApplication([])
            apply_theme(app, settings.get(FONT_SCALE_KEY))
        elif not isinstance(app, QApplication):
            raise RuntimeError('执行小窗需要 QApplication，不能复用 QCoreApplication')
        self._app = app

        context = SimpleNamespace(
            settings=settings, playback=playback, toggle_pause=playback.toggle_pause,
        )
        self._mini = ExecutionMiniWindow(context)
        self._navigation_minimap = NavigationMinimapOverlay(context)

    def post(self, event: dict) -> None:
        events = self._events
        if events is not None:
            events.put(event)

    def pump(self) -> None:
        events = self._events
        if events is None:
            return
        try:
            while True:
                try:
                    event = events.get_nowait()
                except Empty:
                    break
                kind = event.get('kind')
                if self._navigation_minimap is not None:
                    self._navigation_minimap.handle_event(event)
                if kind == 'started':
                    self._started = event
                    continue
                if kind in ('finished', 'stopped'):
                    self._started = None
                    if self._mini is not None:
                        self._mini.hide()
                    continue
                if kind == 'workflow_step' and self._started is not None:
                    # The first row follows the workflow's startup display changes.
                    started, self._started = self._started, None
                    if self._mini is None:
                        try:
                            self._create_window()
                        except (ImportError, OSError, RuntimeError) as error:
                            logging.getLogger(__name__).warning('执行小窗无法使用：%s', error)
                            self.shutdown()
                            return
                    self._navigation_minimap.handle_event(started)
                    self._mini.show_for(
                        str(started.get('text') or started.get('label') or '正在执行'),
                        '准备目标窗口', workflow_id=started.get('workflow_id'),
                        workflow_run=started.get('workflow_run'),
                    )
                if self._mini is not None and self._mini.isVisible():
                    self._mini.update_playback(event)
            if self._app is not None:
                self._app.processEvents()
        except Exception:
            logging.getLogger(__name__).exception('执行小窗更新失败')
            self.shutdown()

    def shutdown(self) -> None:
        if self._events is None:
            return
        self._events = None
        self._started = None
        self._playback = None
        app, self._app = self._app, None
        mini, self._mini = self._mini, None
        overlay, self._navigation_minimap = self._navigation_minimap, None
        if mini is None and overlay is None:
            return
        try:
            from PySide6.QtCore import QEvent

            # A manually pumped loop does not dispatch DeferredDelete events itself.
            for window in (overlay, mini):
                if window is not None:
                    window.shutdown()
                    window.deleteLater()
                    app.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        except Exception:
            logging.getLogger(__name__).exception('执行小窗关闭失败')
