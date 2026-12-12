"""Headless Qt context adapters backed by fake displays and windows."""
import unittest
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch


def check_queued_restore_worker():
    """Exercise real Qt queued delivery without a GUI application or native windows."""
    from PySide6.QtCore import QCoreApplication, Qt
    from macroflow.ui.qt.context import AppContext

    app = QCoreApplication([])
    owner = threading.get_ident()
    events = []
    saved = ('DISPLAY', {'name': 'Original'})

    class StopInitialization(Exception):
        pass

    # Run the production connection setup, stopping before services or timers start.
    context = AppContext.__new__(AppContext)
    with patch('macroflow.ui.qt.context.storage.ensure_dirs', side_effect=StopInitialization):
        try:
            AppContext.__init__(context)
        except StopInitialization:
            pass

    def rect(x, y, width, height):
        return SimpleNamespace(x=lambda: x, y=lambda: y, width=lambda: width, height=lambda: height)

    area = [rect(0, 0, 800, 600)]

    def gui_access():
        assert threading.get_ident() == owner, 'worker accessed a window'
        events.append('gui')

    def set_geometry(*values):
        gui_access()
        events.append(('fit', values))

    screen = SimpleNamespace(availableGeometry=lambda: area[0])
    window = SimpleNamespace(
        isVisible=lambda: (gui_access() or True), isMaximized=lambda: False,
        isFullScreen=lambda: False, screen=lambda: screen,
        geometry=lambda: rect(1500, 1000, 1200, 900), setGeometry=set_geometry,
    )
    fake_app = SimpleNamespace(topLevelWidgets=lambda: [window])

    def restore(device, action, *, interruptible):
        assert threading.get_ident() != owner
        assert context._execution_restore is None, 'state must be consumed first'
        assert (device, action, interruptible) == (*saved, False)
        events.append('restore')

    context.playback = Mock(running=False)
    context.playback.player._set_display_resolution.side_effect = restore
    context._append_log = lambda message: events.append(('log', message))
    context._plugin_round = False
    context._pending_workflow_restart = False
    context._user_stopped = False
    context.interval_plugins = Mock()
    context.guard_service = Mock()
    context.recovery = Mock(phase='idle')
    context._sound = Mock()
    context._workflow_run_options = {'old': True}
    failures = []
    forwarded = []
    context.playbackEvent.connect(forwarded.append, Qt.ConnectionType.DirectConnection)

    def run_worker(action):
        def run():
            try:
                action()
            except BaseException as exc:
                failures.append(exc)
        worker = threading.Thread(target=run)
        worker.start()
        worker.join(5)
        assert not worker.is_alive(), 'worker blocked waiting for GUI delivery'
        assert not failures, failures

    with patch('PySide6.QtWidgets.QApplication.instance', return_value=fake_app):
        context._execution_restore = saved
        event = {'kind': 'finished', 'ok': True, 'workflow_id': 'workflow', 'detail': 'done'}
        run_worker(lambda: context._on_playback_event(event))
        assert events == ['restore', ('log', '执行结束：恢复 Original 分辨率与缩放。'),
                          ('log', '[完成] done')], events
        context.interval_plugins.disarm_all.assert_called_once_with()
        context.playback.set_script_scope.assert_called_once_with(None, None)
        context.playback.set_script_guards.assert_called_once_with(None, None)
        context.playback.set_guard_poll.assert_called_once_with(None)
        context.playback.set_restart_handler.assert_called_once_with(None)
        context.guard_service.clear.assert_called_once_with()
        context.recovery.finish.assert_called_once_with()
        context._sound.assert_called_once_with('run_done')
        assert context._workflow_run_options == {}
        assert forwarded == [event], forwarded

        # Repeated finished/restore callbacks cannot enqueue a second fit.
        run_worker(context._restore_execution_resolution)
        area[0] = rect(-100, 40, 1000, 700)
        app.processEvents()
        assert events[-2:] == ['gui', ('fit', (-100, 40, 1000, 700))], events
        assert events.count('gui') == 2, events
        app.processEvents()
        assert events.count('gui') == 2, events

        events.clear()
        context._execution_restore = saved
        context.playback.player._set_display_resolution.side_effect = OSError('restore failed')
        run_worker(context._restore_execution_resolution)
        run_worker(context._restore_execution_resolution)
        app.processEvents()
        assert context._execution_restore is None
        assert events == [('log', '执行结束恢复分辨率失败：restore failed')], events

        # Intermediate rounds must not consume or restore the saved display state.
        events.clear()
        context._execution_restore = saved
        run_worker(lambda: context._on_playback_event({**event, 'last_run': False}))
        app.processEvents()
        assert context._execution_restore == saved
        assert events == [('log', '[完成] done')], events
        assert forwarded == [event, {**event, 'last_run': False}], forwarded

        # Explicit QueuedConnection must defer even when emitted on the receiver thread.
        events.clear()
        context._fitWindowsToScreenRequested.emit()
        assert events == [], events
        app.processEvents()
        assert events == ['gui', 'gui', ('fit', (-100, 40, 1000, 700))], events
        assert AppContext.staticMetaObject.indexOfSlot('_fit_windows_to_screen()') >= 0


class ContextResolutionAdapterTests(unittest.TestCase):
    def setUp(self):
        from macroflow.ui.qt.context import AppContext
        self.context_class = AppContext
        self.saved = ('DISPLAY', {'name': 'Original'})
        self.player = Mock()
        self.player._capture_display_style.return_value = self.saved
        self.context = SimpleNamespace(settings={'execution_resolution': '1280×720'},
                                       playback=SimpleNamespace(player=self.player),
                                       _fit_windows_to_screen=Mock(), _append_log=Mock())
        self.context._fitWindowsToScreenRequested = SimpleNamespace(emit=Mock())

    def test_apply_and_restore_once_use_real_adapters_with_fake_backend(self):
        with (patch('macroflow.execution.workspace_instance.current_workspace', return_value=None),
              patch('macroflow.services.workflow._apply_resolution') as apply):
            self.context_class._apply_execution_resolution(self.context)
        self.assertEqual(self.context._execution_restore, self.saved)
        apply.assert_called_once_with(self.context.playback, self.player._capture_display_style.call_args.args[0], '启动')
        self.player._set_display_resolution.side_effect = lambda *a, **kw: self.assertIsNone(self.context._execution_restore)
        self.context_class._restore_execution_resolution(self.context)
        self.context_class._restore_execution_resolution(self.context)
        self.player._set_display_resolution.assert_called_once_with(*self.saved, interruptible=False)
        self.context._fit_windows_to_screen.assert_called_once_with()
        self.context._fitWindowsToScreenRequested.emit.assert_called_once_with()

    def test_private_workspace_leaves_saved_state_and_monitor_untouched(self):
        self.context._execution_restore = self.saved
        with patch('macroflow.execution.workspace_instance.current_workspace', return_value=object()):
            self.context_class._apply_execution_resolution(self.context)
        self.assertEqual(self.context._execution_restore, self.saved)
        self.player._capture_display_style.assert_not_called()
        self.context._fit_windows_to_screen.assert_not_called()

    def test_early_failures_do_not_create_or_replace_restore_state(self):
        for saved in (None, self.saved):
            for name in ('', 'missing style', '1280×720'):
                with self.subTest(saved=saved, name=name):
                    if saved is None:
                        self.context.__dict__.pop('_execution_restore', None)
                    else:
                        self.context._execution_restore = saved
                    self.context.settings['execution_resolution'] = name
                    with (patch('macroflow.execution.workspace_instance.current_workspace', return_value=None),
                          patch('macroflow.services.workflow._apply_resolution', side_effect=OSError('change failed'))):
                        self.context_class._apply_execution_resolution(self.context)
                    self.assertEqual(getattr(self.context, '_execution_restore', None), saved)
                    self.assertEqual(hasattr(self.context, '_execution_restore'), saved is not None)

    def test_restore_failure_consumes_state_before_backend_and_does_not_retry(self):
        self.context._execution_restore = self.saved
        self.player._set_display_resolution.side_effect = OSError('restore failed')
        self.context_class._restore_execution_resolution(self.context)
        self.context_class._restore_execution_resolution(self.context)
        self.assertIsNone(self.context._execution_restore)
        self.player._set_display_resolution.assert_called_once_with(*self.saved, interruptible=False)
        self.context._append_log.assert_called_once_with('执行结束恢复分辨率失败：restore failed')
        self.context._fitWindowsToScreenRequested.emit.assert_not_called()

    def test_real_worker_queues_bound_slot_and_preserves_finish_semantics(self):
        # Isolate the core-only event loop so other suites can own their Qt application.
        result = subprocess.run(
            [sys.executable, '-c', 'from tests.test_qt_execution_resolution import '
             'check_queued_restore_worker; check_queued_restore_worker()'],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_screen_adapter_skips_hidden_maximized_fullscreen_and_unchanged_windows(self):
        def rect(x, y, width, height):
            return SimpleNamespace(x=lambda: x, y=lambda: y, width=lambda: width, height=lambda: height)

        screen = Mock()
        screen.availableGeometry.return_value = rect(-1920, 40, 1920, 1040)

        def widget(geometry, *, visible=True, maximized=False, fullscreen=False):
            return Mock(isVisible=Mock(return_value=visible), isMaximized=Mock(return_value=maximized),
                        isFullScreen=Mock(return_value=fullscreen), screen=Mock(return_value=screen),
                        geometry=Mock(return_value=rect(*geometry)))

        windows = [widget((-2000, 0, 2560, 1440)), widget((-1800, 50, 800, 600)),
                   widget((0, 0, 100, 100), visible=False),
                   widget((0, 0, 100, 100), maximized=True),
                   widget((0, 0, 100, 100), fullscreen=True)]
        app = Mock()
        app.topLevelWidgets.return_value = windows
        with patch('PySide6.QtWidgets.QApplication.instance', return_value=app):
            self.context_class._fit_windows_to_screen(self.context)
        windows[0].setGeometry.assert_called_once_with(-1920, 40, 1920, 1040)
        for window in windows[1:]:
            window.setGeometry.assert_not_called()

    def test_screen_adapter_uses_primary_when_widget_has_no_screen(self):
        def rect(x, y, width, height):
            return SimpleNamespace(x=lambda: x, y=lambda: y, width=lambda: width, height=lambda: height)

        screen = Mock()
        screen.availableGeometry.return_value = rect(0, 0, 1000, 800)
        window = Mock(isVisible=Mock(return_value=True), isMaximized=Mock(return_value=False),
                      isFullScreen=Mock(return_value=False), screen=Mock(return_value=None),
                      geometry=Mock(return_value=rect(900, 700, 500, 400)))
        app = Mock()
        app.primaryScreen.return_value = screen
        app.topLevelWidgets.return_value = [window]
        with patch('PySide6.QtWidgets.QApplication.instance', return_value=app):
            self.context_class._fit_windows_to_screen(self.context)
        window.setGeometry.assert_called_once_with(500, 400, 500, 400)
        app.primaryScreen.assert_called_once_with()

    def test_screen_adapter_does_nothing_without_app_or_available_screen(self):
        with patch('PySide6.QtWidgets.QApplication.instance', return_value=None):
            self.context_class._fit_windows_to_screen(self.context)
        window = Mock(isVisible=Mock(return_value=True), isMaximized=Mock(return_value=False),
                      isFullScreen=Mock(return_value=False), screen=Mock(return_value=None))
        app = Mock()
        app.primaryScreen.return_value = None
        app.topLevelWidgets.return_value = [window]
        with patch('PySide6.QtWidgets.QApplication.instance', return_value=app):
            self.context_class._fit_windows_to_screen(self.context)
        window.geometry.assert_not_called()
        window.setGeometry.assert_not_called()
