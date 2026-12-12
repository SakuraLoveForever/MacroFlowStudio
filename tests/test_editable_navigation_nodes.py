from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.models import MacroScript
from macroflow.execution import ssjj_navigation_slots as slots, ssjj_node_route as routes
from macroflow.services.actions import action_summary, validate_action
from tools import ssjj_mojin_actions as actions


A, B, C, D = (0, 0, 10), (100, 0, 10), (100, 100, 10), (200, 0, 10)


def action(slot=2, nodes=(A, B, C), edges=((0, 1), (1, 2))):
    return {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': slot,
            'node_target': None, 'target': [], 'network_nodes': list(map(list, nodes)),
            'network_edges': list(map(list, edges))}


class EditableNavigationTests(TestCase):
    def test_all_slots_save_roundtrip_single_node_without_endpoint(self):
        with TemporaryDirectory() as folder, patch.object(slots, '_SLOT_DIR', Path(folder)):
            for slot in slots.ROUTE_SLOTS:
                saved = action(slot, (A,), ())
                self.assertEqual(validate_action(saved), [])
                self.assertIn('顺序行走', action_summary(saved)[1])
                slots.save_route_slot(47, slot, saved['network_nodes'], saved['network_edges'])
                self.assertEqual(slots.load_route_slot(47, slot, with_edges=True), ((A,), []))
                for suffix in ('.py', '.json'):
                    path = Path(folder) / f'route-{slot}{suffix}'
                    storage.save_script(MacroScript(name='route', actions=[saved]), path)
                    restored, = storage.load_script(path).actions
                    self.assertEqual(restored['node_target'], None)
                    self.assertEqual(actions._navigation_points(restored), (A, ()))
                route = routes.NodeRoute.from_action(saved, use_source=False)
                start = (-10, 0, 10)
                with patch.object(routes, '_checked_leg', return_value=[start, A]):
                    self.assertEqual(route.plan(47, start, A, Mock()), [start, A])

    def test_ordered_points_are_mandatory_despite_a_shortcut_to_last_node(self):
        saved = action(edges=((0, 1), (1, 2), (0, 2)))
        target, points = actions._navigation_points(saved)
        self.assertEqual((*points, target), (A, B, C))
        route = routes.NodeRoute.from_action(saved, use_source=False)
        with patch.object(routes, 'checked_walking_link', side_effect=lambda q, m, a, b: (a, b)):
            self.assertEqual(route.plan(47, A, A, Mock()), [A])
            self.assertEqual(route.plan(47, A, B, Mock()), [A, B])
            self.assertEqual(route.plan(47, B, C, Mock()), [B, C])

    def test_source_successor_order_and_current_entry_do_not_scan_unrelated_branches(self):
        graph = {10: A, 20: B, 30: C, 40: D}, [
            {'a': a, 'b': b, 'cost': -1, 'act': 0, 'dir': 1}
            for a, b in ((10, 30), (10, 20), (30, 10), (30, 40), (20, 40))]
        saved = action(1, (), ())
        with patch.object(routes, 'load_navigation_graph', return_value=graph):
            self.assertEqual(actions._navigation_points(saved, start=A), (D, (A, C)))
            self.assertEqual(actions._navigation_points(saved, start=B), (D, (B,)))

    def test_source_override_preserves_cost_direction_and_action_metadata(self):
        edges = [{'a': 0, 'b': 1, 'cost': 8, 'act': 0, 'dir': 1},
                 {'a': 1, 'b': 2, 'cost': 14, 'act': 7, 'dir': 0}]
        saved = action(1)
        saved['network_edges'] = edges
        self.assertEqual(validate_action(saved), [])
        with TemporaryDirectory() as folder, patch.object(slots, '_SLOT_DIR', Path(folder)):
            slots.save_route_slot(47, 1, saved['network_nodes'], edges)
            self.assertEqual(slots.load_route_slot(47, 1, with_edges=True), ((A, B, C), edges))
        with self.assertRaisesRegex(ValueError, '尚未支持的连线动作：7'):
            actions._navigation_points(saved, start=A)

    def test_source_entry_checks_nearest_candidates_and_keeps_directed_successor_order(self):
        graph = {0: A, 1: B, 2: C}, [
            {'a': 0, 'b': 1, 'cost': -1, 'act': 0, 'dir': 1},
            {'a': 1, 'b': 2, 'cost': -1, 'act': 0, 'dir': 1}]
        route = routes.NodeRoute.source(graph, None)
        start = (-1, 0, 10)

        def join(query, map_id, origin, target):
            if target == A:
                raise routes.OffMeshStart('unreachable nearest entry')
            return [origin, target]

        with patch.object(routes, '_checked_leg', side_effect=join) as check:
            self.assertEqual(route.ordered_points(start, map_id=47, query=Mock()), (B, C))
            self.assertEqual([call.args[-1] for call in check.call_args_list], [A, B])
        with (patch.object(routes, 'load_navigation_graph', return_value=graph),
              patch.object(actions, 'navigation_query', return_value=nullcontext(Mock())),
              patch.object(routes, '_checked_leg', side_effect=join)):
            self.assertEqual(actions._navigation_points(action(1, (), ()), start=start), (C, (B,)))

    def test_challenge_playback_walks_all_nodes_and_returns_without_station_attack(self):
        from macroflow.execution import ssjj_challenge_actions
        player = SimpleNamespace(_held_keys=set(), _held_buttons=set(), _created_challenge_battle=None)
        battle = Mock()
        battle.navigation_pose.return_value = SimpleNamespace(position=A)
        with (patch.object(actions, 'stop_mojin_aim'), patch.object(actions.attack, '_check_player_stop'),
              patch.object(ssjj_challenge_actions, 'challenge_battle_scope', return_value=nullcontext(battle))):
            actions.execute_mojin_action(player, action())
        self.assertEqual(battle.navigate_route.call_args.args[0], (A, B, C))
        self.assertFalse(battle.navigate_route.call_args.kwargs['allow_map_target'])
        self.assertFalse(battle.navigate_route.call_args.kwargs['start_from_nearest'])
        battle.navigate_and_fight.assert_not_called()

    def test_mojin_playback_keeps_ordered_nodes_without_dynamic_target_or_station_attack(self):
        from tests.test_ssjj_mojin_actions import EDGE, ORIGIN, frame
        player = SimpleNamespace(_held_keys=set(), _held_buttons=set(), _created_challenge_battle=None)
        saved = action(2, (ORIGIN, EDGE), ((0, 1),)) | {'map_id': 109000}
        plugin = SimpleNamespace(SnapshotChanged=RuntimeError)
        with (patch.object(actions, 'stop_mojin_aim'),
              patch.object(actions, '_open_battle', return_value=(Mock(pid=123), Mock(), frame(10), plugin)),
              patch.object(actions.attack.DodgePlanner, 'open', return_value=Mock()),
              patch.object(actions, 'battle_route_identity', return_value=('fixture',)),
              patch.object(actions.battle_map, 'route') as dynamic,
              patch.object(actions.attack, '_reach_platform') as reach,
              patch.object(actions.attack, 'run_attack') as attack):
            actions.execute_mojin_action(player, saved)
        self.assertEqual(reach.call_args.args[3], EDGE)
        self.assertEqual(reach.call_args.kwargs['waypoints'], (ORIGIN,))
        self.assertIsNone(reach.call_args.kwargs['map_route'])
        dynamic.assert_not_called()
        attack.assert_not_called()

    def test_existing_editor_enables_editing_for_three_slots_and_keeps_source_edges_on_move(self):
        from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor as Editor
        for slot in slots.ROUTE_SLOTS:
            fake = SimpleNamespace(_selected_node=B, _route_slot=slot, _network_nodes=(A, B), _network_result=((A, B), ((0, 1),)),
                                   _closed=False, map_view=Mock(chart=object()), _selecting_start=False,
                                   edit_button=Mock(), delete_button=Mock(), clear_button=Mock(), undo_button=Mock(),
                                   _editing_network=lambda: True, _editable_nodes=lambda: (A, B), _undo_points=None,
                                   preview_active=lambda: False)
            Editor._refresh_edit_controls(fake)
            fake.edit_button.setEnabled.assert_called_once_with(True)
            fake.delete_button.setEnabled.assert_called_once_with(True)
        edge = {'a': 0, 'b': 1, 'cost': 8, 'act': 7, 'dir': 1}
        fake._network_nodes, fake._saved_edges, fake._network_dirty, fake._terminal = (A, B), (edge,), False, B
        fake._validate = Mock()
        fake._route_edges = lambda: Editor._route_edges(fake)
        Editor._change_network_nodes(fake, (A, C), moved=(B, C))
        self.assertEqual(fake._terminal, C)
        self.assertEqual(fake._saved_edges, (edge,))
        self.assertEqual(fake._undo_points, (B, (A, B), (edge,), False, B))
