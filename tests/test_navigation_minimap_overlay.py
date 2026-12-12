"""Map-only overlay contracts. No QApplication or QWidget is constructed."""
import ast
import importlib
import importlib.util
from inspect import getsource
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QRect

from macroflow.execution.navigation_minimap import navigation_scope
from macroflow.ui.qt import navigation_minimap as maps


ROOT = Path(__file__).resolve().parents[1]
QT = ROOT / 'src/macroflow/ui/qt'


def frame(**changes):
    return SimpleNamespace(**(dict(map_id=100001, hwnd=42, points=((0, 0, 0), (10, 0, 0)),
        planned_points=(), position=(1, 0, 0), next_index=1, phase='following') | changes))


class NavigationMinimapOverlayTests(TestCase):
    def overlay_module(self):
        name = 'macroflow.ui.qt.navigation_minimap_overlay'
        self.assertIsNotNone(importlib.util.find_spec(name), 'Dedicated single map overlay is missing')
        return importlib.import_module(name)

    def window(self):
        module = self.overlay_module()
        window = SimpleNamespace(_running=True, _paused=False, _last_frame=None,
            panel=Mock(), _timer=Mock(), hide=Mock(), show=Mock(), close=Mock(),
            setGeometry=Mock(), isVisible=Mock(return_value=False),
            _screen=Mock(return_value=SimpleNamespace(availableGeometry=lambda: QRect(-1920, 40, 1536, 824))))
        window.refresh = MethodType(module.NavigationMinimapOverlay.refresh, window)
        window.panel.render.side_effect = lambda observed: observed is not None
        return module, window

    def test_panel_contains_only_map_without_any_text_cards_or_extra_controls(self):
        source = getsource(maps)
        tree = ast.parse(source)
        forbidden = {'QLabel', 'QProgressBar', 'QPushButton', 'addSimpleText', 'QGraphicsSimpleTextItem'}
        calls = {node.func.id if isinstance(node.func, ast.Name) else node.func.attr
                 for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, (ast.Name, ast.Attribute))}
        self.assertFalse(calls & forbidden, calls & forbidden)
        # RiftMapView creates a placeholder; the derived view must suppress it
        # after every map-content update, not only at construction.
        self.assertIn('self._placeholder.hide()', getsource(maps._NavigationMapView._set_map_content))

    def test_fixed_logical_size_and_bottom_left_work_area_margin(self):
        module = self.overlay_module()
        for area in (QRect(0, 0, 1920, 1040), QRect(-1920, 40, 1536, 824),
                     QRect(2560, -1080, 1280, 1024), QRect(-1280, -720, 1024, 672)):
            with self.subTest(area=area):
                result = module.minimap_rect(area)
                self.assertEqual(result.getRect(), (area.x() + 8, area.y() + area.height() - 248, 240, 240))
                self.assertEqual(area.bottom() - result.bottom(), 8)

    def test_snapshot_alone_not_weapon_cooldown_or_idle_controls_display(self):
        module, window = self.window()
        with patch.object(module, 'navigation_snapshot', return_value=None):
            window.refresh()
        window.hide.assert_called_once_with()
        window.show.assert_not_called()
        window.panel.render.assert_called_once_with(None)
        observed = frame()
        with patch.object(module, 'navigation_snapshot', return_value=observed):
            window.refresh()
        window.panel.render.assert_called_with(observed)
        window.setGeometry.assert_called_once_with(QRect(-1912, 616, 240, 240))
        window.show.assert_called_once_with()

    def test_loading_or_invalid_map_frame_is_not_shown(self):
        module, window = self.window()
        window.panel.render.side_effect = None
        window.panel.render.return_value = False
        with patch.object(module, 'navigation_snapshot', return_value=frame()):
            window.refresh()
        window.hide.assert_called_once_with()
        window.show.assert_not_called()

    def test_pause_freezes_last_map_then_scope_completion_hides(self):
        module, window = self.window()
        original = frame()
        with patch.object(module, 'navigation_snapshot', return_value=original):
            window.refresh()
        window._paused = True
        with patch.object(module, 'navigation_snapshot', return_value=frame(phase='gate', position=(9, 0, 0))):
            window.refresh()
        window.panel.render.assert_called_with(original)
        with patch.object(module, 'navigation_snapshot', return_value=None):
            window.refresh()
        window.panel.render.assert_called_with(None)
        self.assertIsNone(window._last_frame)

    def test_terminal_events_hide_and_prevent_stale_snapshot_reshow(self):
        for kind in ('finished', 'stopped', 'cancelled', 'error'):
            with self.subTest(kind=kind):
                module, window = self.window()
                module.NavigationMinimapOverlay.handle_event(window, dict(kind=kind))
                self.assertFalse(window._running)
                with patch.object(module, 'navigation_snapshot', return_value=frame()):
                    window.refresh()
                window.show.assert_not_called()
                window.hide.assert_called()

    def test_empty_real_navigation_scope_does_not_show_and_exception_cleans_up(self):
        module, window = self.window()
        route = SimpleNamespace(map_id=100001, points=((0, 0, 0), (10, 0, 0)))
        sample = SimpleNamespace(position=(1, 0, 0), yaw=0)
        with self.assertRaisesRegex(RuntimeError, 'cancel'):
            with navigation_scope() as scope:
                window.refresh()
                window.show.assert_not_called()
                scope.plan(route, 42)
                scope.track(sample, 1, None)
                window.refresh()
                window.show.assert_called_once_with()
                raise RuntimeError('cancel')
        window.refresh()
        window.panel.render.assert_called_with(None)

    def test_screen_uses_target_device_before_execution_display_without_scaling_origin(self):
        module, window = self.window()
        selected = SimpleNamespace(name=lambda: r'\\.\DISPLAY2')
        window.context = SimpleNamespace(playback=Mock())
        window._screen_owner = SimpleNamespace(screen=Mock())
        with patch.object(module.wininput, 'get_display_device_name_for_window', return_value=r'\\.\DISPLAY2'), \
             patch.object(module.QApplication, 'screens', return_value=[selected]), \
             patch.object(module, '_playback_screen') as playback_screen:
            self.assertIs(module.NavigationMinimapOverlay._screen(window, frame()), selected)
        playback_screen.assert_not_called()
        execution = object()
        with patch.object(module, '_playback_screen', return_value=execution):
            self.assertIs(module.NavigationMinimapOverlay._screen(window, frame(hwnd=None)), execution)

    def test_main_hosts_own_one_map_independent_of_hud_and_private_helper(self):
        for name in ('app.py', 'runner.py'):
            source = (QT / name).read_text(encoding='utf-8')
            self.assertEqual(source.count('NavigationMinimapOverlay(self.context, parent=self)'), 1)
            self.assertIn('self.navigation_minimap.handle_event(event)', source)
            self.assertIn('self.navigation_minimap.shutdown()', source)
        for name in ('execution_mini.py', 'pages/logs.py', 'private_mini.py'):
            source = (QT / name).read_text(encoding='utf-8')
            self.assertNotIn('NavigationMinimapPanel', source)
            self.assertNotIn('NavigationMinimapOverlay', source)
        source = getsource(self.overlay_module().NavigationMinimapOverlay)
        self.assertIn('None,', source)  # Top-level window, no native parent minimization.
        self.assertIn('Qt.WindowDoesNotAcceptFocus', source)
        self.assertIn('Qt.WA_ShowWithoutActivating', source)
        self.assertIn('Qt.WindowTransparentForInput', source)
        self.assertNotIn('execution_mini_enabled', source)
        self.assertNotIn('activateWindow', source)
        self.assertNotIn('QCursor', source)

    def test_panel_rejects_incomplete_frame_and_freezes_scope_pause_without_qt_window(self):
        panel = SimpleNamespace(_frame=None, _map=Mock(calibrated=True))
        for invalid in (None, frame(points=()), frame(next_index=5), frame(next_index=None), frame(position=None)):
            self.assertFalse(maps.NavigationMinimapPanel.render(panel, invalid))
        observed = frame()
        self.assertTrue(maps.NavigationMinimapPanel.render(panel, observed))
        panel._map.render_route.assert_called_once_with(observed)
        self.assertTrue(maps.NavigationMinimapPanel.render(panel, frame(phase='paused')))
        panel._map.render_route.assert_called_once_with(observed)
        self.assertIs(panel._frame, observed)

    def test_shutdown_stops_polling_and_clears_unique_top_level_window(self):
        module, window = self.window()
        window._last_frame = frame()
        module.NavigationMinimapOverlay.shutdown(window)
        window._timer.stop.assert_called_once_with()
        window.panel.render.assert_called_once_with(None)
        window.close.assert_called_once_with()
        self.assertFalse(window._running)
        self.assertIsNone(window._last_frame)

    def test_existing_cli_shown_hud_owns_one_overlay_but_headless_entry_does_not(self):
        from macroflow.ui.qt import cli_execution_mini
        source = getsource(cli_execution_mini)
        self.assertEqual(source.count('NavigationMinimapOverlay('), 1)
        self.assertIn('self._navigation_minimap.handle_event(started)', source)
        self.assertIn('for window in (overlay, mini):', source)
        entry = (ROOT / 'src/macroflow/cli.py').read_text(encoding='utf-8')
        self.assertNotIn('NavigationMinimapOverlay', entry)

    def test_hidden_studio_and_runner_forward_events_even_with_hud_disabled(self):
        from macroflow.ui.qt import app, runner
        for host, owner, callback in ((app, app.MainWindow, '_on_playback_event'),
                                      (runner, runner.RunnerWindow, '_on_playback')):
            with self.subTest(host=host.__name__):
                module, overlay = self.window()
                overlay.handle_event = MethodType(module.NavigationMinimapOverlay.handle_event, overlay)
                window = SimpleNamespace(context=SimpleNamespace(settings={'execution_mini_enabled': False},
                    recording=SimpleNamespace(running=False)), mini=Mock(), _private_mini=None,
                    navigation_minimap=overlay, _scheduled_session=None, _execution_window=Mock(),
                    _update_controls=Mock(), _sync_activation_row=Mock(), _ensure_mini=Mock(),
                    isVisible=Mock(return_value=False))
                with patch.object(host, 'companion_workspace', return_value=object()), \
                     patch.object(app.QTimer, 'singleShot'):
                    getattr(owner, callback)(window, dict(kind='started'))
                with patch.object(module, 'navigation_snapshot', return_value=frame()):
                    overlay.refresh()
                overlay.show.assert_called_once_with()
                window.mini.show_for.assert_not_called()
                window._ensure_mini.assert_not_called()
                window.isVisible.assert_not_called()

    def test_real_context_stop_dismisses_map_before_worker_cleanup_with_stale_snapshot(self):
        from macroflow.ui.qt.context import AppContext
        module, window = self.window()
        window.handle_event = MethodType(module.NavigationMinimapOverlay.handle_event, window)
        context = SimpleNamespace(recovery=Mock(), playback=Mock(), playbackEvent=Mock(),
            interval_plugins=Mock(), _append_log=Mock())
        context.playbackEvent.emit.side_effect = window.handle_event
        observed = frame()
        with patch.object(module, 'navigation_snapshot', return_value=observed):
            window.refresh()
            window.show.reset_mock()
            def stop_worker():
                self.assertFalse(window._running)
                window.refresh()  # The worker still owns its last published frame.
                window.show.assert_not_called()
            context.playback.stop.side_effect = stop_worker
            AppContext.stop(context)
        context.playback.stop.assert_called_once_with()
        window.hide.assert_called()
        self.assertIsNone(window._last_frame)

    def test_pause_before_first_valid_frame_stays_hidden(self):
        module, window = self.window()
        window._paused = True
        with patch.object(module, 'navigation_snapshot', return_value=frame(phase='paused')):
            window.refresh()
        window.panel.render.assert_called_once_with(None)
        window.show.assert_not_called()

    def test_main_shutdown_cleans_map_even_if_ordinary_hud_shutdown_fails(self):
        from macroflow.ui.qt.app import MainWindow
        window = SimpleNamespace(_shutdown_done=False, _delay_timer=Mock(),
            _private_mini=None, mini=Mock(), navigation_minimap=Mock(), context=Mock(), tray=Mock())
        window.mini.shutdown.side_effect = RuntimeError('HUD failure')
        with self.assertRaisesRegex(RuntimeError, 'HUD failure'):
            MainWindow._shutdown(window)
        window.navigation_minimap.shutdown.assert_called_once_with()
        window.context.shutdown.assert_called_once_with()

    def test_cli_shown_hud_creates_one_map_and_disposes_both_windows_without_gui(self):
        from macroflow.ui.qt import cli_execution_mini as cli
        playback = SimpleNamespace(toggle_pause=Mock())
        with patch.object(cli, 'enable_per_monitor_dpi_awareness'):
            bridge = cli.CliExecutionMini({}, playback)
        with patch('PySide6.QtWidgets.QApplication') as application, \
             patch('macroflow.ui.qt.execution_mini.ExecutionMiniWindow') as mini, \
             patch('macroflow.ui.qt.navigation_minimap_overlay.NavigationMinimapOverlay') as overlay, \
             patch('macroflow.ui.qt.theme.apply_theme'):
            application.instance.return_value = None
            bridge.post(dict(kind='started', workflow_id=1, workflow_run=2))
            bridge.post(dict(kind='workflow_step', row=1, total=1))
            bridge.pump()
            mini.assert_called_once()
            overlay.assert_called_once_with(mini.call_args.args[0])
            overlay.return_value.handle_event.assert_called_once_with(
                dict(kind='started', workflow_id=1, workflow_run=2))
            bridge.post(dict(kind='stopped'))
            bridge.pump()
            overlay.return_value.handle_event.assert_called_with(dict(kind='stopped'))
            bridge.shutdown()
            overlay.return_value.shutdown.assert_called_once_with()
            mini.return_value.shutdown.assert_called_once_with()
            self.assertEqual(application.return_value.sendPostedEvents.call_count, 2)
