from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.execution import ssjj_node_route as node_routes
from macroflow.ui.qt import mojin_position_editor as editor_module


Editor = editor_module.MojinPositionEditor
ORIGIN, A, B, C, D = (-10, 0, 10), (0, 0, 10), (100, 0, 10), (100, 100, 10), (200, 0, 10)
NODES, EDGES = (A, B, C), ((0, 1), (1, 2), (0, 2))


def fake_editor(*, target=None, source=False):
    graph = ({0: A, 1: B, 2: C, 3: D}, [
        {'a': a, 'b': b, 'act': 0, 'dir': 1, 'cost': -1}
        for a, b in ((0, 2), (0, 1), (2, 3), (1, 3))])
    fake = SimpleNamespace(
        _stations=(), _station_drafts={}, _station_editing=False, station_button=Mock(),
        _preview_start=ORIGIN, _terminal=target, _closed=False, _map_revision=1, _map_id=47,
        _route_slot=1 if source else 2, _network_nodes=None if source else NODES,
        _saved_edges=None if source else EDGES, _network_result=None if source else (NODES, EDGES),
        _network_dirty=False, _source_graph=graph, _preview_config=None, _preview_attempted=None,
        _preview_cancel=None, map_view=Mock(chart=object(), dragging_node=False), planResolved=Mock(), map_hint=Mock(),
        algorithm_field=SimpleNamespace(currentData=lambda: 'astar'),
        target_point=SimpleNamespace(currentData=lambda: 'feet'),
        engage_distance=SimpleNamespace(text=lambda: '300'), aim_distance=SimpleNamespace(text=lambda: '8000'),
        corridor_tolerance=SimpleNamespace(text=lambda: '65'),
        _slot_drafts={(47, 3): (None, (B, C), ((0, 1),), False)},
        _pending_lookup=1, _lookup_node=None, _lookup_segment=None, _lookup_preview_start=True, _selecting_start=True,
        _looking_up=True, edit_button=Mock(),
    )
    fake._using_source_graph = lambda: source
    fake._editable_nodes = lambda: fake._network_nodes or ()
    fake._terminal_point = lambda: Editor._terminal_point(fake)
    fake._network_ready = lambda: Editor._network_ready(fake)
    fake.value = lambda: Editor.value(fake)
    fake._refresh_plan_preview = lambda: Editor._refresh_plan_preview(fake)
    fake._set_selecting_start = lambda selecting: setattr(fake, '_selecting_start', selecting)
    fake._refresh_target = Mock()
    fake._validate = lambda: Editor._refresh_plan_preview(fake)
    fake.preview_active = lambda: Editor.preview_active(fake)
    fake.can_save = lambda **options: Editor.can_save(fake, **options)
    fake.valid = lambda: Editor.valid(fake)
    return fake


def run_preview(fake):
    with (patch.object(editor_module, 'Thread', side_effect=lambda **options: SimpleNamespace(start=options['target'])),
          patch.object(editor_module, 'navigation_query', return_value=nullcontext(Mock())),
          patch.object(node_routes, '_checked_leg', side_effect=lambda query, map_id, a, b: [a, b]),
          patch.object(node_routes, 'checked_walking_link', side_effect=lambda query, map_id, a, b: (a, b))):
        Editor._refresh_plan_preview(fake)
        if fake.planResolved.emit.called:
            Editor._plan_resolved(fake, fake.planResolved.emit.call_args.args[0])


class NavigationStartPreviewTests(TestCase):
    def test_no_endpoint_previews_every_saved_node_in_order_without_assigning_a_goal(self):
        fake = fake_editor()
        run_preview(fake)
        fake.planResolved.emit.assert_called_once_with([ORIGIN, A, B, C])
        self.assertEqual(fake.map_view.set_planned_route.call_args.args[0], [ORIGIN, A, B, C])
        self.assertIsNone(fake._terminal)
        self.assertEqual(fake.value()['target'], [])

    def test_source_no_endpoint_uses_checked_entry_and_saved_directed_successor_order(self):
        fake = fake_editor(source=True)
        run_preview(fake)
        fake.planResolved.emit.assert_called_once_with([ORIGIN, A, C, D])
        self.assertIsNone(fake._terminal)

    def test_explicit_endpoint_retains_existing_shortest_route(self):
        fake = fake_editor(target=C)
        with patch.object(node_routes.NodeRoute, 'ordered_points', side_effect=AssertionError('explicit goal changed')):
            run_preview(fake)
        fake.planResolved.emit.assert_called_once_with([ORIGIN, A, C])
        self.assertEqual(fake.value()['node_target'], 2)

    def test_simulated_start_does_not_change_value_drafts_nodes_or_slot_persistence(self):
        fake = fake_editor(target=C)
        fake._preview_start = None
        before = deepcopy((fake.value(), Editor.saved_route_drafts(fake), fake._network_nodes,
                           fake._saved_edges, fake._network_dirty, fake._slot_drafts))
        with patch.object(editor_module, 'save_route_slot') as save:
            Editor._surface_resolved(fake, 1, (ORIGIN,), '')
            self.assertEqual(fake._preview_start, ORIGIN)
            after = (fake.value(), Editor.saved_route_drafts(fake), fake._network_nodes,
                     fake._saved_edges, fake._network_dirty, fake._slot_drafts)
            self.assertEqual(after, before)
            with self.assertRaisesRegex(ValueError, '结束预览'):
                Editor.save_selected_route(fake)
            Editor._start_button_clicked(fake)
            Editor.save_selected_route(fake)
            save.assert_not_called()

    def test_clear_start_cancels_pending_preview_and_discards_its_result(self):
        fake = fake_editor()
        fake._selecting_start = False
        before = deepcopy((fake.value(), Editor.saved_route_drafts(fake), fake._network_dirty))
        with patch.object(editor_module, 'Thread'):
            Editor._refresh_plan_preview(fake)
        cancel = fake._preview_cancel
        self.assertIsNotNone(cancel)
        Editor._start_button_clicked(fake)
        self.assertTrue(cancel.is_set())
        self.assertIsNone(fake._preview_start)
        Editor._plan_resolved(fake, [ORIGIN, A, B, C])
        self.assertEqual(fake.map_view.set_planned_route.call_args.args[0], ())
        self.assertEqual((fake.value(), Editor.saved_route_drafts(fake), fake._network_dirty), before)
