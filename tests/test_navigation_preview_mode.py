from copy import deepcopy
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_node_route
from macroflow.ui.qt import action_editor, navigation_action_map
from tests.test_navigation_start_preview import A, B, C, D, ORIGIN, Editor, editor_module, fake_editor, run_preview


def state(phase):
    fake = SimpleNamespace(_closed=False, _selecting_start=phase == 'picking',
                           _preview_start=None if phase == 'picking' else ORIGIN,
                           _preview_cancel=Event() if phase == 'planning' else None,
                           map_view=SimpleNamespace(dragging_node=False), _pending_lookup=None,
                           valid=Mock(return_value=True), validChanged=Mock(), save_selected_route=Mock())
    fake.preview_active = lambda: Editor.preview_active(fake)
    fake.can_save = lambda **options: Editor.can_save(fake, **options)
    return fake


class NavigationPreviewModeTests(TestCase):
    def test_selected_origin_has_end_preview_control_and_visible_hint_then_restores_controls(self):
        fake = state('selected')
        fake.start_button, fake.map_hint, fake.map_view = Mock(), Mock(), Mock()
        with patch.object(editor_module, 'QSignalBlocker', side_effect=lambda widget: nullcontext()):
            Editor._set_selecting_start(fake, False)
            fake.start_button.setText.assert_called_with('结束预览')
            self.assertIn('紫色', fake.map_hint.setText.call_args.args[0])
            self.assertIn('#C084FC', fake.map_hint.setStyleSheet.call_args.args[0])
            fake._preview_start = None
            Editor._set_selecting_start(fake, False)
            fake.start_button.setText.assert_called_with('选择起点')
            fake.map_hint.setStyleSheet.assert_called_with('')

    def test_picking_selected_planning_and_result_disable_both_save_rules(self):
        for phase in ('picking', 'selected', 'planning', 'result'):
            with self.subTest(phase=phase):
                fake = state(phase)
                Editor._settings_changed(fake)
                fake.validChanged.emit.assert_called_once_with(False)
                self.assertFalse(fake.can_save(require_route=False))
                fake.valid.assert_not_called()
                fake._preview_start, fake._selecting_start = None, False
                fake.valid.return_value = False
                self.assertFalse(fake.can_save())
                self.assertTrue(fake.can_save(require_route=False))
                fake.valid.return_value = True
                self.assertTrue(fake.can_save())

    def test_forced_save_does_nothing_in_both_dialog_modes_until_preview_ends(self):
        for defaults in (False, True):
            for phase in ('picking', 'selected', 'planning', 'result'):
                with self.subTest(defaults=defaults, phase=phase):
                    editor = state(phase)
                    apply = Mock() if defaults else None
                    action = {'type': 'ssjj_mojin_navigate', 'target': []}
                    fake = SimpleNamespace(kind='ssjj_mojin_navigate', mojin_position=editor,
                                           _navigation_defaults_apply=apply, _collect=Mock(return_value=action),
                                           banner=Mock(), accept=Mock(), action={'original': True})
                    action_editor.ActionDialog._save(fake)
                    fake._collect.assert_not_called()
                    editor.save_selected_route.assert_not_called()
                    if apply is not None:
                        apply.assert_not_called()
                    fake.accept.assert_not_called()
                    self.assertEqual(fake.action, {'original': True})
                    editor._preview_start, editor._selecting_start = None, False
                    action_editor.ActionDialog._save(fake)
                    (apply if apply is not None else editor.save_selected_route).assert_called_once()
                    fake.accept.assert_called_once()

    def test_preview_keeps_real_endpoint_nodes_and_dirty_edits_until_end_then_allows_save(self):
        fake = fake_editor(target=C)
        fake._pending_lookup, fake._selecting_start = None, False
        fake._network_dirty = True
        fake._editing_network = lambda: Editor._editing_network(fake)
        fake._change_network_nodes = lambda nodes, **options: Editor._change_network_nodes(fake, nodes, **options)
        fake._selected_node = None
        fake.delete_button, fake.clear_button, fake.undo_button = Mock(), Mock(), Mock()
        fake._undo_points = None
        before = deepcopy((fake.value(), Editor.saved_route_drafts(fake), fake._network_nodes,
                           fake._saved_edges, fake._network_dirty))
        Editor._refresh_edit_controls(fake)
        fake.edit_button.setEnabled.assert_called_with(False)
        fake.delete_button.setEnabled.assert_called_with(False)
        Editor._pick_terminal(fake, B)
        Editor._change_network_nodes(fake, (A, D))
        Editor._delete_selected_point(fake)
        self.assertEqual((fake.value(), Editor.saved_route_drafts(fake), fake._network_nodes,
                          fake._saved_edges, fake._network_dirty), before)
        with patch.object(editor_module, 'save_route_slot') as save:
            with self.assertRaisesRegex(ValueError, '结束预览'):
                Editor.save_selected_route(fake)
            save.assert_not_called()
            Editor._start_button_clicked(fake)
            self.assertFalse(fake.preview_active())
            self.assertTrue(fake.can_save())
            self.assertTrue(fake._network_dirty)
            Editor.save_selected_route(fake)
            save.assert_called_once_with(47, 2, before[2], before[3], red_doors=())

    def test_planned_path_is_purple_dashed_has_arrows_and_origin_ring(self):
        fake = SimpleNamespace(_plan_layer=None, scene=Mock(), _draw_line=Mock(), _draw_node=Mock(), _add_arrow=Mock())
        pixels = ((0, 0), (100, 50), (150, 80))
        with (patch.object(navigation_action_map, 'QGraphicsPathItem', return_value=Mock()),
              patch.object(navigation_action_map, 'QPainterPath', return_value=Mock())):
            navigation_action_map.NavigationActionMapView._draw_planned_route(fake, pixels)
        dark, line, arrows = fake._draw_line.call_args_list
        self.assertEqual(dark.args[4], navigation_action_map.Qt.DashLine)
        self.assertEqual(line.args[2].name(), '#c084fc')
        self.assertEqual(line.args[4], navigation_action_map.Qt.DashLine)
        self.assertEqual(arrows.args[2].name(), '#c084fc')
        self.assertEqual(fake._add_arrow.call_count, 2)
        self.assertEqual(fake._draw_node.call_args_list[0].args[3], 9)

    def test_saved_action_flags_preview_plans_without_confirming_arrival_or_mutating_snapshot(self):
        points = (A, B, C, D)
        edges = tuple({'a': a, 'b': b, 'cost': -1, 'act': flags[0] | flags[1], 'dir': 1,
                       'source_point_flags': list(flags)}
                      for a, b, flags in ((0, 1, (0, 6)), (1, 2, (6, 0)), (2, 3, (0, 5))))
        saved_edges = tuple({key: value for key, value in edge.items() if key != 'source_point_flags'} for edge in edges)
        fake = fake_editor()
        fake._network_nodes, fake._saved_edges, fake._network_result = points, saved_edges, (points, saved_edges)
        before = deepcopy(fake.value())
        with (patch.object(ssjj_node_route, 'load_navigation_graph', return_value=(dict(enumerate(points)), edges)),
              patch.object(ssjj_node_route.NodeRoute, 'confirm_arrival', side_effect=AssertionError('preview executed'))):
            run_preview(fake)
        fake.planResolved.emit.assert_called_once_with([ORIGIN, A, B, C, D])
        self.assertEqual(fake.value(), before)
