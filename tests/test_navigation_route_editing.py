import unittest
from macroflow.ui.qt.navigation_route_editing import delete_route_node, insert_route_node
from macroflow.execution.ssjj_node_route import NodeRoute, directed_node_edges, validate_node_edges

A, B, C, D = (0., 0., 0.), (10., 0., 0.), (20., 0., 0.), (5., 3., 0.)


def edge(a, b, flags=(0, 0), roles=('walk', 'walk'), direction=1):
    return dict(a=a, b=b, cost=-1, act=flags[0] | flags[1], dir=direction,
                source_point_flags=list(flags), source_point_roles=list(roles))


class RouteTopologyTests(unittest.TestCase):
    def test_delete_middle_bridges_only_allowed_direction(self):
        nodes, edges = delete_route_node((A, B, C), (edge(0, 1), edge(1, 2, (0, 6), ('walk', 'gate'))), B)
        self.assertEqual(nodes, (A, C))
        self.assertEqual(tuple(directed_node_edges(edges)), ((0, 1),))
        route = NodeRoute.saved(nodes, edges, 1)
        self.assertEqual(route.point_role(1), 'gate')

    def test_bidirectional_delete_and_endpoint_delete(self):
        source = ((0, 1), (1, 0), (1, 2), (2, 1))
        nodes, edges = delete_route_node((A, B, C), source, B)
        self.assertEqual(set(edges), {(0, 1), (1, 0)})
        nodes, edges = delete_route_node((A, B, C), source, A)
        self.assertEqual(nodes, (B, C))
        self.assertEqual(set(edges), {(0, 1), (1, 0)})

    def test_insert_splits_reverse_links_and_preserves_direction_and_roles(self):
        nodes, edges = insert_route_node((A, B, C), (edge(0, 1, (6, 0), ('gate', 'walk'), 0), edge(1, 2)), D, (A, B))
        self.assertEqual(nodes, (A, D, B, C))
        self.assertEqual(set(directed_node_edges(edges)), {(0, 1), (1, 0), (1, 2), (2, 1), (2, 3)})
        route = NodeRoute.saved(nodes, edges, 3)
        self.assertEqual(route.point_role(0), 'gate')
        self.assertEqual(route.point_role(1), 'walk')
        validate_node_edges(nodes, edges)

    def test_flags_only_edge_split_keeps_gate_finish_roles_and_runtime_actions(self):
        from unittest.mock import Mock
        original = edge(0, 1, (6, 5), ('gate', 'finish'))
        del original['source_point_roles']
        before = NodeRoute.saved((A, B), (original,), 1)
        self.assertEqual((before.point_role(0), before.point_role(1)), ('gate', 'finish'))
        before_path = before.plan(47, A, B, Mock())
        self.assertEqual(before_path.gate_segments, ((0, 1),))
        self.assertTrue(before_path.terminal)
        nodes, edges = insert_route_node((A, B), (original,), D, (A, B))
        after = NodeRoute.saved(nodes, edges, 2)
        self.assertEqual(tuple(after.point_role(i) for i in range(3)), ('gate', 'walk', 'finish'))
        after_path = after.plan(47, A, B, Mock())
        self.assertEqual(after_path.gate_segments, ((0, 1),))
        self.assertTrue(after_path.terminal)
        self.assertEqual(edges[0]['source_point_roles'], ['gate', 'walk'])
        self.assertEqual(edges[1]['source_point_roles'], ['walk', 'finish'])

    def test_flags_only_append_and_delete_bridge_also_keep_roles(self):
        original = edge(0, 1, (0, 6), ('walk', 'gate'))
        del original['source_point_roles']
        nodes, edges = insert_route_node((A, B), (original,), C)
        self.assertEqual(NodeRoute.saved(nodes, edges, 2).point_role(1), 'gate')
        first = edge(0, 1, (6, 0), ('gate', 'walk'))
        last = edge(1, 2, (0, 5), ('walk', 'finish'))
        del first['source_point_roles']
        del last['source_point_roles']
        nodes, edges = delete_route_node((A, B, C), (first, last), B)
        route = NodeRoute.saved(nodes, edges, 1)
        self.assertEqual((route.point_role(0), route.point_role(1)), ('gate', 'finish'))

    def test_append_reuses_gate_role_at_old_endpoint(self):
        nodes, edges = insert_route_node((A, B), (edge(0, 1, (0, 6), ('walk', 'gate')),), C)
        self.assertEqual(edges[-1]['source_point_roles'], ['gate', 'walk'])
        self.assertEqual(edges[-1]['source_point_flags'], [6, 0])
        self.assertEqual(NodeRoute.saved(nodes, edges, 2).point_role(1), 'gate')

    def test_delete_gate_and_finish_nodes_removes_only_deleted_role(self):
        for flag, role in ((6, 'gate'), (5, 'finish')):
            with self.subTest(role=role):
                source = (edge(0, 1, (0, flag), ('walk', role)),
                          edge(1, 2, (flag, 5), (role, 'finish')))
                nodes, edges = delete_route_node((A, B, C), source, B)
                self.assertEqual(nodes, (A, C))
                self.assertEqual(tuple(directed_node_edges(edges)), ((0, 1),))
                route = NodeRoute.saved(nodes, edges, 1)
                self.assertEqual((route.point_role(0), route.point_role(1)), ('walk', 'finish'))
                self.assertEqual(edges[0]['source_point_flags'], [0, 5])
                nodes, edges = delete_route_node((A, B), source[:1], B)
                self.assertEqual((nodes, edges), ((A,), ()))

    def test_off_line_insert_splits_nearest_segment_not_last_node(self):
        far = (1000., 1000., 0.)
        original = ((0, 1), (1, 2), (2, 3))
        nodes, edges = insert_route_node((A, B, C, far), original, D)
        self.assertEqual(nodes, (A, D, B, C, far))
        self.assertEqual(set(edges), {(0, 1), (1, 2), (2, 3), (3, 4)})

    def test_endpoint_extension_uses_nearest_endpoint_and_preserves_direction(self):
        start, end = (-5., 0., 0.), (25., 0., 0.)
        for point, expected_nodes in ((start, (start, A, B, C)), (end, (A, B, C, end))):
            with self.subTest(point=point):
                nodes, edges = insert_route_node((A, B, C), ((0, 1), (1, 2)), point)
                self.assertEqual(nodes, expected_nodes)
                self.assertEqual(set(edges), {(0, 1), (1, 2), (2, 3)})
        nodes, edges = insert_route_node((A, B), (edge(0, 1, direction=0),), start)
        self.assertEqual(nodes, (start, A, B))
        self.assertEqual(set(directed_node_edges(edges)), {(0, 1), (1, 0), (1, 2), (2, 1)})

    def test_start_extension_and_split_keep_no_target_planner_in_route_order(self):
        from unittest.mock import patch
        start = (-5., 0., 0.)
        for source in (((0, 1), (1, 2)),
                       ((0, 1), (1, 0), (1, 2), (2, 1)),
                       (edge(0, 1), edge(1, 2))):
            with self.subTest(source=source):
                nodes, edges = insert_route_node((A, B, C), source, start)
                expected = (start, A, B, C)
                self.assertEqual(NodeRoute.saved(nodes, edges, None).ordered_points(start), expected)
                nodes, edges = insert_route_node(nodes, edges, D, (A, B))
                expected = (start, A, D, B, C)
                route = NodeRoute.saved(nodes, edges, None)
                self.assertEqual(route.ordered_points(start), expected)
                cursor, walked = start, [start]
                with patch('macroflow.execution.ssjj_node_route.checked_walking_link',
                           side_effect=lambda query, map_id, a, b: [a, b]):
                    for target in route.ordered_points(start):
                        leg = route.plan(47, cursor, target, None)
                        walked.extend(leg[1:])
                        cursor = target
                self.assertEqual(tuple(walked), expected)

    def test_off_line_insert_preserves_unrelated_branch_and_both_directions(self):
        far = (10., 100., 0.)
        source = ((0, 1), (1, 0), (1, 2), (2, 1), (1, 3), (3, 1))
        nodes, edges = insert_route_node((A, B, C, far), source, D)
        self.assertEqual(nodes, (A, D, B, C, far))
        self.assertEqual(set(edges), {(0, 1), (1, 0), (1, 2), (2, 1),
                                      (2, 3), (3, 2), (2, 4), (4, 2)})

    def test_insert_on_edge_only_action_keeps_action_once_without_inventing_node_roles(self):
        original = dict(a=0, b=1, cost=100, act=6, dir=0)
        nodes, edges = insert_route_node((A, B), (original,), D, (A, B))
        self.assertEqual(nodes, (A, D, B))
        self.assertEqual([item['act'] for item in edges], [6, 0])
        self.assertEqual([item['dir'] for item in edges], [0, 0])
        self.assertTrue(all('source_point_flags' not in item for item in edges))
        self.assertAlmostEqual(sum(item['cost'] for item in edges), 100)
        validate_node_edges(nodes, edges)

    def test_delete_edge_only_action_node_is_allowed(self):
        source = (dict(a=0, b=1, cost=-1, act=6, dir=1),
                  dict(a=1, b=2, cost=-1, act=0, dir=1))
        nodes, edges = delete_route_node((A, B, C), source, B)
        self.assertEqual(nodes, (A, C))
        self.assertEqual(edges[0]['act'], 0)
        validate_node_edges(nodes, edges)

    def test_async_floor_lookup_keeps_the_clicked_segment_until_resolution(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor as Editor
        fake = SimpleNamespace(_looking_up=True, _pending_lookup=7, _closed=False,
                               _lookup_node=None, _lookup_segment=(A, B), _lookup_preview_start=False,
                               map_view=Mock(), _editing_network=lambda: True, _insert_network_node=Mock())
        Editor._surface_resolved(fake, 7, (D,), '')
        fake._insert_network_node.assert_called_once_with(D, (A, B))
        self.assertIsNone(fake._lookup_segment)
        self.assertIsNone(fake._pending_lookup)

    def test_positive_imported_cost_is_split_not_duplicated(self):
        original = edge(0, 1)
        original['cost'] = 100
        _, edges = insert_route_node((A, B), (original,), D, (A, B))
        self.assertAlmostEqual(sum(item['cost'] for item in edges), 100)


class RouteMapGestureTests(unittest.TestCase):
    def run_qt(self, body):
        from tests.test_qt_navigation_source_map import NavigationSourceMapTests
        NavigationSourceMapTests.run_qt(self, body)

    def test_click_node_selects_and_line_click_requests_insert(self):
        self.run_qt('''
            chart = MinimapProjection(Path('unused.png'), (100, 100), (0, 0), (100, 100), (0, 0, 0, 0))
            view = NavigationActionMapView()
            view.set_chart(chart)
            image = QImage(100, 100, QImage.Format_RGB32)
            image.fill(Qt.black)
            view.set_decoded_image(image)
            a, b = (10., 50., 0.), (80., 50., 0.)
            view.set_network((a, b), ((a, b),))
            view.set_inserting_points(True)
            view.resize(400, 300)
            view.fitInView(view.sceneRect(), Qt.KeepAspectRatio)
            selected, inserted, appended = [], [], []
            view.nodeSelected.connect(selected.append)
            view.segmentClicked.connect(lambda segment, x, y: inserted.append((segment, x, y)))
            view.pointClicked.connect(lambda x, y: appended.append((x, y)))
            def click(point):
                pos = view.mapFromScene(QPointF(*point))
                mouse(view, QEvent.MouseButtonPress, pos.toTuple())
                mouse(view, QEvent.MouseButtonRelease, pos.toTuple())
            click(chart.project(a))
            assert selected == [a] and not appended
            click((45, 50))
            assert len(inserted) == 1 and inserted[0][0] == (a, b) and not appended
            click((45, 80))
            assert len(appended) == 1 and not view.isVisible()
        ''')

    def test_original_source_generated_and_saved_nodes_delete_reconnect_and_reopen(self):
        self.run_qt('''
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor as Editor
            from macroflow.execution.ssjj_node_route import directed_node_edges, NodeRoute
            a, b, c, d = (10., 50., 0.), (40., 50., 0.), (80., 50., 0.), (25., 60., 0.)
            chart = MinimapProjection(Path('unused.png'), (100, 100), (0, 0), (100, 100), (0, 0, 0, 0))
            image = QImage(100, 100, QImage.Format_RGB32)
            image.fill(Qt.black)
            source_edges = (dict(a=7,b=9,cost=-1,act=6,dir=1,source_point_flags=[0,6]),
                            dict(a=9,b=12,cost=-1,act=7,dir=1,source_point_flags=[6,5]))
            for slot in (1, 2):
                action = dict(type='ssjj_mojin_navigate', map_id=47, route_slot=slot,
                              node_target=9 if slot == 1 else 1, target=b)
                if slot == 2:
                    action.update(network_nodes=[a,b,c], network_edges=[(0,1),(1,2)])
                with patch.object(Editor, '_load_map'):
                    editor = Editor(action)
                editor.map_view.set_chart(chart)
                editor.map_view.set_decoded_image(image)
                editor._source_graph_revision = editor._map_revision
                if slot == 1:
                    editor._source_graph = ({7:a,9:b,12:c}, source_edges)
                    editor.map_view.set_source_graph(editor._source_graph)
                editor._refresh_target()
                editor.edit_button.setChecked(True)
                # Original source and generated points must be selectable through the actual gesture.
                editor.map_view.resize(400, 300)
                editor.map_view.fitInView(editor.map_view.sceneRect(), Qt.KeepAspectRatio)
                pos = editor.map_view.mapFromScene(QPointF(*chart.project(b)))
                mouse(editor.map_view, QEvent.MouseButtonPress, pos.toTuple())
                mouse(editor.map_view, QEvent.MouseButtonRelease, pos.toTuple())
                assert editor._selected_node == b, (slot, editor._selected_node)
                editor.delete_button.click()
                assert editor._network_nodes == (a,c), (slot, editor._network_nodes)
                assert editor._terminal is None
                assert (0,1) in tuple(directed_node_edges(editor._saved_edges))
                if slot == 1:
                    assert NodeRoute.saved(editor._network_nodes, editor._saved_edges,1).point_role(1) == 'finish'
                editor.undo_button.click()
                assert editor._editable_nodes() == (a,b,c)
                editor._append_network_node(d)
                assert editor._network_nodes == (a,d,b,c), (slot, editor._network_nodes)
                assert (0,1) in tuple(directed_node_edges(editor._saved_edges))
                assert (1,2) in tuple(directed_node_edges(editor._saved_edges))
                editor._select_network_node(b)
                editor.delete_button.click()
                editor.save_selected_route()
                saved = editor.value()
                editor.finish()
                with patch.object(Editor, '_load_map'):
                    reopened = Editor(dict(action, **saved))
                assert reopened._network_nodes == (a,d,c), (slot, reopened._network_nodes)
                assert list(directed_node_edges(reopened._saved_edges)) == list(directed_node_edges(saved['network_edges']))
                reopened.finish()
        ''')

    def test_editor_delete_insert_undo_and_persist(self):
        self.run_qt('''
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor
            a, b, c, d = (10., 50., 0.), (40., 50., 0.), (80., 50., 0.), (25., 50., 0.)
            action = dict(type='ssjj_mojin_navigate', map_id=47, route_slot=2,
                          network_nodes=[a,b,c], network_edges=[(0,1),(1,2)], node_target=2, target=c)
            with patch.object(MojinPositionEditor, '_load_map'):
                editor = MojinPositionEditor(action)
            chart = MinimapProjection(Path('unused.png'), (100, 100), (0, 0), (100, 100), (0, 0, 0, 0))
            editor.map_view.set_chart(chart)
            image = QImage(100, 100, QImage.Format_RGB32)
            image.fill(Qt.black)
            editor.map_view.set_decoded_image(image)
            editor._refresh_target()
            editor.edit_button.setChecked(True)
            assert not editor.delete_button.isEnabled()
            editor._select_network_node(b)
            assert editor.delete_button.isEnabled()
            editor.delete_button.click()
            assert editor._network_nodes == (a,c) and editor._saved_edges == ((0,1),)
            assert editor._terminal == c
            editor.undo_button.click()
            assert editor._network_nodes == (a,b,c)
            editor._insert_network_node(d, (a,b))
            assert editor._network_nodes == (a,d,b,c)
            assert set(editor._saved_edges) == {(0,1),(1,2),(2,3)}
            editor.save_selected_route()
            saved = editor.value()
            editor.finish()
            with patch.object(MojinPositionEditor, '_load_map'):
                reopened = MojinPositionEditor(dict(action, **saved))
            assert reopened._network_nodes == (a,d,b,c)
            assert reopened._terminal == c
            assert not hasattr(reopened, 'station_button')
            assert 'combat_stations' not in reopened.value()
            reopened.finish()
        ''')


if __name__ == '__main__':
    unittest.main()
