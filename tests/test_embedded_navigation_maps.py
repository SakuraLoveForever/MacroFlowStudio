"""Former embedded hosts now defer to one read-only, map-only overlay.

No QApplication/QWidget is constructed. Historical embedded-map contracts are
checked at their new owners instead of restoring deleted controls or cards.
"""
from copy import deepcopy
from inspect import getsource
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from hypothesis import example, given, settings, strategies as st
from PySide6.QtCore import QRect

from macroflow.ui.qt import execution_mini as mini, navigation_minimap as maps
from macroflow.ui.qt import navigation_minimap_overlay as overlay
from macroflow.ui.qt.pages.logs import LogsPage


FRAME = SimpleNamespace(map_id=100001, hwnd=None, phase='following', points=((0, 0, 0), (100, 0, 0)),
                        next_index=1, position=(20, 0, 0), yaw=0, leg=((20, 0, 0), (100, 0, 0)))


class EmbeddedNavigationMapTests(TestCase):
    def panel(self):
        # The old fake's missing _door_card was already broken at baseline.
        # Cards/status/empty text are no longer responsibilities of this panel.
        return SimpleNamespace(_frame=None, _map=Mock(calibrated=True))

    def window(self, context=None):
        panel = self.panel()
        panel.render = MethodType(maps.NavigationMinimapPanel.render, panel)
        visible = dict(value=False)
        window = SimpleNamespace(context=context, panel=panel, _running=True, _paused=False,
            _last_frame=None, _timer=Mock(), close=Mock(), setGeometry=Mock(),
            isVisible=lambda: visible['value'],
            show=Mock(side_effect=lambda: visible.update(value=True)),
            hide=Mock(side_effect=lambda: visible.update(value=False)),
            _screen=lambda frame: SimpleNamespace(availableGeometry=lambda: QRect(-1280, 0, 1280, 720)))
        for name in ('refresh', 'handle_event', 'shutdown'):
            setattr(window, name, MethodType(getattr(overlay.NavigationMinimapOverlay, name), window))
        return window

    def test_same_snapshot_does_not_redraw_and_finish_clears(self):
        panel = self.panel()
        for _ in range(2):
            self.assertTrue(maps.NavigationMinimapPanel.render(panel, FRAME))
        panel._map.render_route.assert_called_once_with(FRAME)
        self.assertIs(panel._frame, FRAME)
        self.assertFalse(maps.NavigationMinimapPanel.render(panel, None))
        self.assertIsNone(panel._frame)
        panel._map.clear_route.assert_called_once_with()

    def test_hidden_overlay_keeps_polling_to_discover_first_valid_frame(self):
        window = Mock()
        base = SimpleNamespace(__init__=Mock())
        with patch.object(overlay, 'super', return_value=base, create=True), \
             patch.object(overlay, 'QTimer') as timer, \
             patch.object(overlay, 'QVBoxLayout'), \
             patch.object(overlay, 'NavigationMinimapPanel'):
            overlay.NavigationMinimapOverlay.__init__(window, Mock(), parent=Mock())
        base.__init__.assert_called_once()
        timer.return_value.setInterval.assert_called_once_with(60)
        timer.return_value.timeout.connect.assert_called_once_with(window.refresh)
        timer.return_value.start.assert_called_once_with()
        window.show.assert_not_called()
        window = self.window()
        with patch.object(overlay, 'navigation_snapshot', side_effect=[None, FRAME]):
            window.refresh()
            self.assertFalse(window.isVisible())
            window.refresh()
        self.assertTrue(window.isVisible())
        window.panel._map.render_route.assert_called_once_with(FRAME)
        window._timer.stop.assert_not_called()

    def test_completion_hides_without_stopping_polling_and_shutdown_stops_it(self):
        window = self.window()
        with patch.object(overlay, 'navigation_snapshot', side_effect=[FRAME, None]):
            window.refresh()
            self.assertTrue(window.isVisible())
            window.refresh()
        self.assertFalse(window.isVisible())
        self.assertIsNone(window.panel._frame)
        window._timer.stop.assert_not_called()
        window.shutdown()
        window._timer.stop.assert_called_once_with()
        window.close.assert_called_once_with()

    def test_logs_have_no_map_toggle_or_duplicate_map_owner(self):
        source = getsource(LogsPage)
        for removed in ('NavigationMinimapPanel', 'minimap_button', '_toggle_minimap'):
            self.assertNotIn(removed, source)
        self.assertIn('layout.addWidget(self.table, 1)', source)

    @settings(max_examples=60, deadline=None)
    @example(presence=[False, True, True, False])
    @given(presence=st.lists(st.booleans(), min_size=1, max_size=20))
    def test_map_display_trace_leaves_shared_log_model_and_preferences_unchanged(self, presence):
        model = Mock(spec_set=('clear', 'set_filters', 'events'))
        model.events = [{'message': 'keep event', 'level': 'info'}]
        context = Mock(settings={'log_autoscroll': False, 'nested': {'unchanged': [1, 2]}})
        before = deepcopy((model.events, context.settings))
        window = self.window(context)
        with patch.object(overlay, 'navigation_snapshot', side_effect=[FRAME if item else None for item in presence]):
            for expected in presence:
                window.refresh()
                self.assertIs(window.isVisible(), expected)
                self.assertEqual((model.events, context.settings), before)
                self.assertEqual(model.mock_calls, [])
                self.assertEqual(context.mock_calls, [])
        window.setGeometry.assert_has_calls([call(QRect(-1272, 472, 240, 240))] * sum(presence))

    def test_overlay_does_not_expand_or_shrink_ordinary_hud(self):
        window = self.window()
        hud = SimpleNamespace(_recording=False)
        with patch.object(overlay, 'navigation_snapshot', side_effect=[FRAME, None]):
            window.refresh()
            self.assertEqual(mini.ExecutionMiniWindow._expanded_height(hud), 76)
            window.refresh()
        self.assertEqual(mini.ExecutionMiniWindow._expanded_height(hud), 76)
        source = getsource(mini.ExecutionMiniWindow)
        self.assertNotIn('NavigationMinimap', source)
        self.assertNotIn('map_button', source)

    def test_recording_or_edge_collapsed_hud_does_not_suppress_independent_map(self):
        for recording, collapsed in ((True, False), (False, True)):
            with self.subTest(recording=recording, collapsed=collapsed):
                window = self.window()
                hud = SimpleNamespace(_recording=False, _collapsed=collapsed, pause_button=Mock(),
                    _apply_density=Mock(), _reflow_for_display=Mock())
                mini.ExecutionMiniWindow.set_recording(hud, recording)
                with patch.object(overlay, 'navigation_snapshot', return_value=FRAME) as snapshot:
                    window.refresh()
                snapshot.assert_called_once_with()
                self.assertTrue(window.isVisible())
                self.assertEqual(mini.ExecutionMiniWindow._expanded_height(hud), 92 if recording else 76)
                hud.pause_button.setVisible.assert_called_once_with(not recording)

    def test_weapon_cooldown_or_progress_events_alone_never_display_map(self):
        window = self.window()
        with patch.object(overlay, 'navigation_snapshot', return_value=None):
            for event in (dict(kind='status', text='后台武器冷却同步'),
                          dict(kind='progress', text='冷却就绪'), dict(kind='started')):
                window.handle_event(event)
                window.refresh()
        window.show.assert_not_called()
        window.panel._map.render_route.assert_not_called()

    def test_no_door_weapon_cards_or_visible_text_are_owned_by_map_panel(self):
        source = getsource(maps)
        for removed in ('_door_card', '_cd_panel', 'QLabel', 'QProgressBar', 'addSimpleText',
                        '_position_caption', '_end_caption', 'setToolTip'):
            self.assertNotIn(removed, source)
        self.assertIn('self._placeholder.hide()', getsource(maps._NavigationMapView._set_map_content))

    def test_ordinary_hud_preserves_left_and_right_bottom_anchors_without_map_expansion(self):
        for corner, x in (('bottom_left', -1280), ('bottom_right', -288)):
            window = SimpleNamespace(_recording=False,
                context=SimpleNamespace(settings={'execution_mini_corner': corner}),
                _work_area=lambda: dict(left=-1280, top=0, width=1280, height=720))
            window._expanded_height = MethodType(mini.ExecutionMiniWindow._expanded_height, window)
            self.assertEqual(mini.ExecutionMiniWindow._corner_rect(window), QRect(x, 644, 288, 76))
            window._recording = True
            self.assertEqual(mini.ExecutionMiniWindow._corner_rect(window), QRect(x, 628, 288, 92))

    def test_panel_rendering_reads_only_supplied_frame_and_does_not_control_windows_or_game(self):
        panel = self.panel()
        with patch.object(maps, 'navigation_snapshot', side_effect=AssertionError('unexpected probe')):
            maps.NavigationMinimapPanel.render(panel, FRAME)
        panel._map.render_route.assert_called_once_with(FRAME)
        source = getsource(maps.NavigationMinimapPanel.render)
        for forbidden in ('show(', 'activate', 'process', 'send', 'wininput', 'context'):
            self.assertNotIn(forbidden, source)

    def test_single_overlay_ownership_does_not_add_global_controller_to_context(self):
        from macroflow.ui.qt.context import AppContext
        self.assertNotIn('NavigationMinimap(self)', getsource(AppContext))
        self.assertNotIn('_navigation_minimap', getsource(AppContext))
