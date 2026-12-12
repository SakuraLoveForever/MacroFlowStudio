"""Headless regressions for the navigation editor's visual-only engage range."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from hypothesis import example, given, settings, strategies as st

from macroflow.ui.qt import mojin_position_editor as editor_module
from macroflow.ui.qt.navigation_action_map import NavigationActionMapView
from tests.test_navigation_start_preview import A, B, C, ORIGIN, fake_editor


Editor = editor_module.MojinPositionEditor


class Button:
    def __init__(self, checked=False):
        self.checked = checked
        self.enabled = True

    def setEnabled(self, enabled):
        self.enabled = enabled

    def isEnabled(self):
        return self.enabled

    def setChecked(self, checked):
        self.checked = checked

    def isChecked(self):
        return self.checked


class PreviewView(SimpleNamespace):
    set_route_preview = NavigationActionMapView.set_route_preview
    _redraw_route_preview = NavigationActionMapView._redraw_route_preview


def range_editor(*, target=None, start=ORIGIN, checked=False, chart=True, closed=False):
    editor = fake_editor(target=target)
    editor._red_doors = []
    editor._preview_start = start
    editor._closed = closed
    editor._pending_lookup = None
    editor._selecting_start = False
    editor.circle_button = Button(checked)
    editor.start_button = Button()
    editor.axes = [Mock() for _ in range(3)]
    editor.point_count = Mock()
    editor.combat_hint = Mock()
    editor.map_view = PreviewView(chart=object() if chart else None, dragging_node=False,
                                  set_combat_stations=Mock(), set_red_doors=Mock(), _route_preview=None, _planned_endpoint=None,
                                  image=SimpleNamespace(isNull=lambda: True), redraw=Mock(),
                                  set_planned_route=Mock(), setToolTip=Mock(), clear_node_move=Mock())
    # Isolate offline map/network loading, not the range or preview logic under test.
    editor._refresh_source_graph = Mock()
    editor._restore_source_terminal = Mock()
    editor._refresh_network = Mock()
    editor._refresh_edit_controls = Mock()
    editor._settings_changed = Mock()
    editor._refresh_target = lambda: Editor._refresh_target(editor)
    editor._validate = lambda: Editor._validate(editor)
    return editor


class EngageCircleToggleTests(TestCase):
    @settings(max_examples=65, deadline=None)
    @example(target=A, start=None, chart=True, closed=False, steps=[('toggle', '300')])
    @example(target=None, start=None, chart=True, closed=False,
             steps=[('toggle', '300'), ('refresh', 'bad')])
    @given(target=st.sampled_from((None, A, B)), start=st.sampled_from((None, A, B)),
           chart=st.booleans(), closed=st.booleans(),
           steps=st.lists(st.tuples(st.sampled_from(('toggle', 'radius', 'refresh', 'finish')),
                                    st.sampled_from(('0', '1.5', '300', '900', 'bad', ''))),
                          min_size=1, max_size=12))
    def test_a1c7f950_visual_trace_preserves_navigation_and_same_signature_plan(
            self, target, start, chart, closed, steps):
        editor = range_editor(target=target, start=start, chart=chart, closed=closed)
        before = deepcopy((editor.value(), Editor.saved_route_drafts(editor), editor._terminal,
                           editor._network_nodes, editor._saved_edges, editor._network_dirty,
                           editor._slot_drafts))
        started = []

        def thread_boundary(**options):
            # Record scheduling, never execute the closure or construct a real Thread.
            return SimpleNamespace(start=lambda: started.append(options['name']))

        checked, radius_text = False, '300'
        with (patch.object(editor_module, 'Thread', side_effect=thread_boundary),
              patch.object(editor_module, 'navigation_query', side_effect=AssertionError('native navigation')),
              patch.object(editor_module, 'load_navigation_graph', side_effect=AssertionError('graph IO'))):
            editor._refresh_target()
            self.assertEqual(editor.circle_button.isEnabled(), not closed and chart)
            self.assertFalse(editor.circle_button.isChecked())
            self.assertEqual(editor.map_view._route_preview,
                             (target if chart and not closed else None, None))
            initial_plans = int(not closed and chart and start is not None)
            self.assertEqual(started, ['ssjj-navigation-preview'] * initial_plans)
            if editor._preview_cancel is not None:
                Editor._plan_resolved(editor, ())
            for operation, text in [*steps, ('finish', '300')]:
                if operation == 'toggle' and not closed and chart:
                    checked = not checked
                    editor.circle_button.setChecked(checked)
                elif operation == 'radius':
                    radius_text = text
                    editor.engage_distance = SimpleNamespace(text=lambda: radius_text)
                elif operation == 'finish':
                    closed, start = True, None
                    Editor.finish(editor)
                if operation != 'finish':
                    editor._refresh_target()
                if closed or not chart:
                    checked = False
                try:
                    value_radius = float(radius_text)
                except ValueError:
                    value_radius = None
                center = (target if target is not None else start if checked else None)
                if closed or not chart:
                    center = None
                distance = value_radius if checked else None
                self.assertEqual(editor.circle_button.isEnabled(), not closed and chart)
                self.assertEqual(editor.circle_button.isChecked(), checked)
                self.assertEqual(editor.map_view._route_preview, (center, distance))
                self.assertEqual(editor.value(), {**before[0], 'engage_distance': value_radius})
                self.assertEqual((Editor.saved_route_drafts(editor), editor._terminal,
                                  editor._network_nodes, editor._saved_edges, editor._network_dirty,
                                  editor._slot_drafts), before[1:])
                self.assertEqual(started, ['ssjj-navigation-preview'] * initial_plans)

    def setUp(self):
        self.blocker = patch.object(editor_module, 'QSignalBlocker', side_effect=lambda _button: nullcontext())
        self.thread = patch.object(editor_module, 'Thread')
        self.blocker.start()
        self.thread_mock = self.thread.start()
        self.addCleanup(self.blocker.stop)
        self.addCleanup(self.thread.stop)

    def test_map_without_terminal_or_network_keeps_toggle_enabled(self):
        editor = range_editor(start=None)
        editor._network_result = None
        editor._refresh_target()
        self.assertTrue(editor.circle_button.isEnabled())
        self.assertEqual(editor.map_view._route_preview, (None, None))

    def test_toggle_can_wait_for_a_point_without_inventing_a_center(self):
        editor = range_editor(start=None, checked=True)
        editor._refresh_target()
        self.assertTrue(editor.circle_button.isChecked())
        self.assertEqual(editor.map_view._route_preview, (None, 300))
        editor.map_view.redraw.assert_called_once_with([], engage_distance=300, mark_points=False)
        self.assertIsNone(editor._terminal)

    def test_no_terminal_uses_test_start_only_while_circle_is_on(self):
        editor = range_editor(checked=True)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (ORIGIN, 300))
        editor.map_view.redraw.assert_called_with([ORIGIN], engage_distance=300, mark_points=False)
        editor.circle_button.setChecked(False)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (None, None))
        editor.map_view.redraw.assert_called_with([], engage_distance=None, mark_points=False)

    def test_waiting_circle_appears_after_start_lookup_and_clears_when_preview_ends(self):
        editor = range_editor(start=None, checked=True)
        editor._refresh_target()
        editor._lookup_segment = None
        editor._pending_lookup = 1
        editor._selecting_start = True
        Editor._surface_resolved(editor, 1, (ORIGIN,), '')
        self.assertEqual(editor.map_view._route_preview, (ORIGIN, 300))
        self.assertTrue(editor.circle_button.isChecked())
        Editor._start_button_clicked(editor)
        self.assertEqual(editor.map_view._route_preview, (None, 300))
        editor.map_view.redraw.assert_called_with([], engage_distance=300, mark_points=False)
        self.assertTrue(editor.circle_button.isChecked())
        self.assertEqual(editor.value()['target'], [])

    def test_explicit_terminal_remains_the_center_instead_of_test_start(self):
        editor = range_editor(target=C, checked=True)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (C, 300))
        editor.circle_button.setChecked(False)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (C, None))

    def test_toggle_and_radius_redraw_do_not_change_action_network_or_restart_plan(self):
        editor = range_editor()
        before = deepcopy((editor.value(), Editor.saved_route_drafts(editor), editor._terminal,
                           editor._network_nodes, editor._saved_edges, editor._network_dirty))
        editor._refresh_target()
        self.assertEqual(self.thread_mock.call_count, 1)
        editor.circle_button.setChecked(True)
        editor._refresh_target()
        self.assertEqual((editor.value(), Editor.saved_route_drafts(editor), editor._terminal,
                          editor._network_nodes, editor._saved_edges, editor._network_dirty), before)
        editor.engage_distance = SimpleNamespace(text=lambda: '600')
        expected_value = {**before[0], 'engage_distance': 600}
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (ORIGIN, 600))
        self.assertEqual(editor.value(), expected_value)
        self.assertEqual(self.thread_mock.call_count, 1)
        self.assertEqual((Editor.saved_route_drafts(editor), editor._terminal, editor._network_nodes,
                          editor._saved_edges, editor._network_dirty), before[1:])

    def test_failed_plan_keeps_toggle_available_and_does_not_retry_on_toggle(self):
        editor = range_editor()
        editor._refresh_target()
        Editor._plan_resolved(editor, ())
        editor.map_hint.setText.assert_called_with('测试规划失败，请检查起点与节点动作。')
        self.assertTrue(editor.circle_button.isEnabled())
        editor.circle_button.setChecked(True)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (ORIGIN, 300))
        editor.circle_button.setChecked(False)
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (None, None))
        self.assertEqual(self.thread_mock.call_count, 1)
        self.assertIsNone(editor._terminal)

    def test_start_changes_move_the_circle_and_only_start_changes_replan(self):
        editor = range_editor(checked=True)
        editor._refresh_target()
        Editor._plan_resolved(editor, ())
        editor._preview_start = B
        editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview, (B, 300))
        self.assertEqual(self.thread_mock.call_count, 2)
        editor.circle_button.setChecked(False)
        editor._refresh_target()
        self.assertEqual(self.thread_mock.call_count, 2)
        self.assertEqual(editor.value()['target'], [])
        self.assertIsNone(editor.value()['node_target'])

    def test_finishing_disables_and_clears_the_circle(self):
        editor = range_editor(target=C, checked=True)
        editor._refresh_target()
        Editor.finish(editor)
        self.assertTrue(editor._closed)
        self.assertFalse(editor.circle_button.isEnabled())
        self.assertFalse(editor.circle_button.isChecked())
        self.assertEqual(editor.map_view._route_preview, (None, None))

    def test_no_map_or_closed_editor_disables_and_clears_checked_preview(self):
        for chart, closed in ((False, False), (True, True)):
            with self.subTest(chart=chart, closed=closed):
                editor = range_editor(target=A, checked=True, chart=chart, closed=closed)
                editor._refresh_target()
                self.assertFalse(editor.circle_button.isEnabled())
                self.assertFalse(editor.circle_button.isChecked())
                self.assertEqual(editor.map_view._route_preview, (None, None))
