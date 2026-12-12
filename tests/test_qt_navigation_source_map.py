import os
from pathlib import Path
import subprocess
import sys
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


class SourceTerminalLogicTests(unittest.TestCase):
    def test_successful_node_lookup_keeps_existing_banner_untouched(self):
        from macroflow.ui.qt import mojin_position_editor as ui

        point = (8205.97, 8940.22, 746.85)
        view = Mock(chart=Mock(unproject=Mock(return_value=point[:2])))
        view.face_contains.return_value = True
        editor = SimpleNamespace(
            _closed=False, _looking_up=False, _pending_lookup=None, _revision=0,
            _map_id=47, map_view=view, banner=Mock(), _refresh_target=Mock(),
            preview_active=lambda: False,
            _editing_network=Mock(return_value=True), _append_network_node=Mock(),
        )
        with patch.object(ui, 'Thread'):
            self.assertTrue(ui.MojinPositionEditor._look_up_map_point(editor, 120, 90, preview_start=False))
        editor.banner.show_message.assert_not_called()
        ui.MojinPositionEditor._surface_resolved(editor, editor._pending_lookup, (point,), '')
        self.assertFalse(editor._looking_up)
        self.assertIsNone(editor._pending_lookup)
        editor.banner.hide.assert_not_called()
        editor._append_network_node.assert_called_once_with(point)

    def test_browse_click_selects_only_a_visible_source_node_without_panning(self):
        from PySide6.QtCore import QPoint, QRect, Qt
        from macroflow.ui.qt.navigation_action_map import NavigationActionMapView as View

        layer = Mock()
        layer.isVisible.return_value = True
        node = Mock()
        node.parentItem.return_value = layer
        node.data.return_value = 0
        viewport = Mock()
        viewport.rect.return_value = QRect(0, 0, 100, 100)
        position = QPoint(20, 25)
        event = Mock()
        event.position.return_value.toPoint.return_value = position
        event.button.return_value = Qt.LeftButton
        view = SimpleNamespace(_left_press=position, _left_pan_from=None, _pressed_node=None,
                               _pressed_red_door=None, _marking_red_doors=False,
                               _source_layer=layer, _inserting_points=False, _picking_start=False, _picking_station=False,
                               viewport=Mock(return_value=viewport), dragging_node=False,
                               _move_left_gesture=Mock(), _reset_left_gesture=Mock(),
                               items=Mock(return_value=[node]), terminalClicked=Mock(),
                               mapToScene=Mock(return_value=position), pointClicked=Mock())
        view._emit_terminal_at = lambda point, target_layer: View._emit_terminal_at(view, point, target_layer)

        View.mouseReleaseEvent(view, event)
        view.terminalClicked.emit.assert_called_once_with(0)
        view.terminalClicked.emit.reset_mock()
        view._left_pan_from = position  # A completed pan doesn't select a node.
        View.mouseReleaseEvent(view, event)
        view._left_pan_from = None
        layer.isVisible.return_value = False
        View.mouseReleaseEvent(view, event)
        view.terminalClicked.emit.assert_not_called()
        layer.isVisible.return_value = True
        view._picking_start = True
        View.mouseReleaseEvent(view, event)
        view.pointClicked.emit.assert_called_once_with(20, 25)
        view.terminalClicked.emit.assert_not_called()

    def test_right_click_picks_the_nearest_active_node_in_screen_pixels(self):
        from PySide6.QtCore import QPoint, QRect, Qt
        from PySide6.QtWidgets import QApplication
        from macroflow.ui.qt.navigation_action_map import NavigationActionMapView as View

        pos = QPoint(50, 50)
        source, active = Mock(), Mock()
        source.isVisible.return_value = False

        def marker(key, x, y, *, layer=active):
            item = Mock()
            item.data.return_value = key
            item.parentItem.return_value = layer
            item.scenePos.return_value = QPoint(x, y)
            return item

        near = (2, 3, 4)
        items = [marker(None, 50, 50), marker(0, 50, 50, layer=source),
                 marker((1, 2, 3), 59, 50), marker(near, 56, 55)]
        viewport = Mock()
        viewport.rect.return_value = QRect(0, 0, 100, 100)
        view = SimpleNamespace(_right_press=pos, _source_layer=source, _network_layer=active,
                               items=Mock(return_value=items), terminalClicked=Mock(),
                               mapFromScene=lambda p: p, viewport=Mock(return_value=viewport))
        view._emit_terminal_at = lambda p, layer, **kwargs: View._emit_terminal_at(view, p, layer, **kwargs)
        event = Mock()
        event.button.return_value = Qt.RightButton
        event.position.return_value.toPoint.return_value = pos
        with patch.object(QApplication, 'startDragDistance', return_value=10):
            View.mouseReleaseEvent(view, event)
            view.terminalClicked.emit.assert_called_once_with(near)
            self.assertIsInstance(view.items.call_args.args[0], QRect)
            view.terminalClicked.emit.reset_mock()
            view._right_press = pos
            view.items.return_value = [marker(near, 61, 61)]  # Inside square lookup, outside circular radius.
            View.mouseReleaseEvent(view, event)
            view._right_press = pos - QPoint(12, 0)
            view.items.return_value = items
            View.mouseReleaseEvent(view, event)
        view.terminalClicked.emit.assert_not_called()

    def test_inactive_route_terminals_round_trip_with_the_action(self):
        from tempfile import TemporaryDirectory
        from macroflow.core import storage
        from macroflow.core.models import MacroScript
        from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor as Editor

        a, b = (1.0, 2.0, 3.0), (4.0, 5.0, 6.0)
        editor = SimpleNamespace(_stations=(), _station_drafts={},
                                 _map_id=47, _route_slot=2, _terminal=b, _network_nodes=None,
                                 _saved_edges=None, _network_dirty=False, _network_result=((a, b), ((0, 1),)),
                                 _slot_drafts={(47, 1): (0, None, None, False), (62, 1): (4, None, None, False)})
        editor._using_source_graph = lambda: editor._route_slot == 1 and editor._network_nodes is None
        Editor._remember_slot_draft(editor)  # A generated network is also retained when switching away.
        editor._route_slot = 3
        drafts = Editor.saved_route_drafts(editor)
        action = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': 3, 'node_target': 0, 'target': list(a),
                  'network_nodes': [list(a), list(b)], 'network_edges': [[1, 0]], 'route_drafts': drafts}
        with TemporaryDirectory() as folder:
            for suffix in ('.py', '.json'):
                with self.subTest(suffix=suffix):
                    path = Path(folder) / ('route' + suffix)
                    storage.save_script(MacroScript(name='route', actions=[action]), path)
                    saved, = storage.load_script(path, strict=True).actions
                    self.assertEqual(saved['target'], list(a))
                    self.assertEqual(saved['route_slot'], 3)
                    self.assertEqual(Editor._read_route_drafts(editor, saved['route_drafts']), {
                        (47, 1): (0, None, None, False), (47, 2): (b, (a, b), ((0, 1),), False),
                    })
        editor._map_id = 62
        self.assertEqual(Editor._read_route_drafts(editor, drafts), {})

    def test_saved_target_is_restored_only_on_the_matching_source_map(self):
        from macroflow.execution.ssjj_navigation import rounded_point
        from macroflow.execution.ssjj_navigation_planner import load_navigation_graph
        from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor

        graph = load_navigation_graph(47)
        goal = rounded_point(graph[0][55])
        for saved_goal, active_graph, explicit_goal, expected in (
            (goal, graph, None, 55),
            (goal, graph, 0, 0),
            ((8064.68, 5766.78, 388.62), graph, None, None),
            (goal, ({**graph[0], 98765: goal}, graph[1]), None, None),
        ):
            with self.subTest(saved_goal=saved_goal, explicit_goal=explicit_goal):
                editor = SimpleNamespace(_saved_source_target=(47, saved_goal), _route_slot=2,
                                         _source_graph=active_graph, _map_id=47, _terminal=explicit_goal)
                editor._using_source_graph = lambda: editor._route_slot == 1
                MojinPositionEditor._restore_source_terminal(editor)
                self.assertIsNotNone(editor._saved_source_target)
                editor._route_slot, editor._map_id = 1, 62
                MojinPositionEditor._restore_source_terminal(editor)
                self.assertIsNotNone(editor._saved_source_target)
                editor._map_id = 47
                MojinPositionEditor._restore_source_terminal(editor)
                self.assertIsNone(editor._saved_source_target)
                self.assertEqual(editor._terminal, expected)


class NavigationSourceMapTests(unittest.TestCase):
    def run_qt(self, body):
        setup = '''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from threading import Event, get_ident
            from unittest.mock import patch

            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QImage, QMouseEvent, QResizeEvent
            from PySide6.QtWidgets import (QApplication, QGraphicsEllipseItem, QGraphicsPathItem,
                                           QGraphicsPixmapItem, QGraphicsSimpleTextItem)

            from macroflow.execution import ssjj_navigation_slots as presets
            from macroflow.execution.ssjj_navigation import rounded_point
            from macroflow.execution.ssjj_navigation_planner import load_navigation_graph
            from macroflow.execution.ssjj_rift_maps import MinimapProjection
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt import mojin_position_editor as editor_module
            from macroflow.ui.qt.navigation_action_map import NavigationActionMapView
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            preset_dir = TemporaryDirectory()
            presets._SLOT_DIR = Path(preset_dir.name)

            def make_editor(map_id):
                action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': map_id}
                editor = editor_module.MojinPositionEditor(action)
                assert not editor.isVisible()
                return editor

            def choose(editor, map_id):
                index = editor.map_field.findData(map_id)
                assert index >= 0
                editor.map_field.setCurrentIndex(index)

            def markers(layer):
                return [item for item in layer.childItems() if isinstance(item, QGraphicsEllipseItem)]

            def mouse(view, kind, xy=(120, 90), button=Qt.LeftButton):
                pos = QPointF(*xy)
                methods = {QEvent.MouseButtonPress: view.mousePressEvent,
                           QEvent.MouseMove: view.mouseMoveEvent,
                           QEvent.MouseButtonRelease: view.mouseReleaseEvent}
                changed = Qt.NoButton if kind == QEvent.MouseMove else button
                held = Qt.NoButton if kind == QEvent.MouseButtonRelease else button
                methods[kind](QMouseEvent(kind, pos, pos, changed, held, Qt.NoModifier))
        '''
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-B', '-c', textwrap.dedent(setup) + textwrap.dedent(body)],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plan_layer_draws_one_ordered_polyline_and_unnumbered_dots(self):
        self.run_qt('''
            chart = MinimapProjection(Path('unused.png'), (100, 100), (0, 0), (100, 100), (0, 0, 0, 0))
            view = NavigationActionMapView()
            view.set_chart(chart)
            image = QImage(100, 100, QImage.Format_RGB32)
            image.fill(Qt.black)
            view.set_decoded_image(image)
            points = [(10, 50, 1), (70, 50, 2), (70, 80, 3)]
            view.redraw([points[-1]], mark_points=False)
            view.set_planned_route(points)
            layer = view._plan_layer
            pixels = list(map(chart.project, points))
            assert [item.pos().toTuple() for item in markers(layer)] == [pixels[0], *pixels]
            paths = [item.path() for item in layer.childItems() if isinstance(item, QGraphicsPathItem)]
            assert len(paths) == 3  # Outline, foreground, and direction arrows.
            assert all([(p.elementAt(i).x, p.elementAt(i).y) for i in range(p.elementCount())] == pixels
                       for p in paths[:2])
            assert not any(isinstance(item, QGraphicsSimpleTextItem) for item in view.scene().items())
            image_item, = [item for item in view.scene().items() if isinstance(item, QGraphicsPixmapItem)]
            assert image_item.zValue() < layer.zValue()
            view.redraw([points[-1]], mark_points=False)
            assert view._plan_layer is layer and layer.isVisible()
            view.set_planned_route([(10, 50, 1), (110, 50, 2), (70, 80, 3)])
            assert view._plan_layer is None and layer.scene() is None  # Don't join across a missing point.
            view.set_planned_route(points)
            view.set_chart(None)
            assert view._plan_layer is None and not view.isVisible()
        ''')

    def test_drag_mode_and_insert_mode_distinguish_release_from_drag(self):
        self.run_qt('''
            view = NavigationActionMapView()
            chart = MinimapProjection(Path('unused.png'), (700, 550), (0, 0), (700, 550), (0, 0, 0, 0))
            view.set_chart(chart)
            image = QImage(*chart.size, QImage.Format_RGB32)
            view.set_decoded_image(image)
            view.redraw([])
            old_size = view.size()
            view.resize(340, 260)
            QApplication.sendEvent(view, QResizeEvent(view.size(), old_size))
            view.scale(3, 3)
            view.centerOn(350, 275)
            h, v = view.horizontalScrollBar(), view.verticalScrollBar()
            assert 50 < h.value() < h.maximum() - 50 and 50 < v.value() < v.maximum() - 50
            clicks = []
            view.pointClicked.connect(lambda x, y: clicks.append((x, y)))
            press, move, release = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease
            assert view.viewport().cursor().shape() == Qt.OpenHandCursor
            before = h.value(), v.value()
            mouse(view, press)
            mouse(view, move, (160, 110))
            mouse(view, release, (160, 110))
            assert (h.value(), v.value()) == (before[0] - 40, before[1] - 20)
            mouse(view, press)
            mouse(view, release)
            assert clicks == []

            view.set_inserting_points(True)
            assert view.viewport().cursor().shape() == Qt.CrossCursor
            mouse(view, press)
            assert clicks == []
            expected = view.mapToScene(QPointF(120, 90).toPoint())
            mouse(view, release)
            assert clicks == [(expected.x(), expected.y())]
            clicks.clear()
            before = h.value(), v.value()
            mouse(view, press)
            mouse(view, move, (160, 110))
            assert (h.value(), v.value()) == (before[0] - 40, before[1] - 20)
            mouse(view, move)
            mouse(view, release)
            assert (h.value(), v.value()) == before and clicks == []
            mouse(view, press)
            mouse(view, release, (160, 110))  # Release can be the first event past the drag threshold.
            assert (h.value(), v.value()) == (before[0] - 40, before[1] - 20) and clicks == []

            before = h.value(), v.value()
            mouse(view, press, button=Qt.MiddleButton)
            mouse(view, move, (100, 70), Qt.MiddleButton)
            mouse(view, release, (100, 70), Qt.MiddleButton)
            assert (h.value(), v.value()) == (before[0] + 20, before[1] + 20) and clicks == []
            assert view.viewport().cursor().shape() == Qt.CrossCursor
            mouse(view, press)
            view.set_inserting_points(False)
            mouse(view, release)
            assert clicks == [] and not view.isVisible()
        ''')

    def test_dragging_a_node_leaves_the_camera_and_other_edges_untouched(self):
        self.run_qt('''
            view = NavigationActionMapView()
            chart = MinimapProjection(Path('unused.png'), (700, 550), (0, 0), (700, 550), (0, 0, 0, 0))
            view.set_chart(chart)
            image = QImage(*chart.size, QImage.Format_RGB32)
            image.fill(Qt.black)
            view.set_decoded_image(image)
            view.redraw([])
            old = view.size()
            view.resize(454, 300)
            QApplication.sendEvent(view, QResizeEvent(view.size(), old))
            view.scale(2.5, 2.5)
            view.centerOn(350, 275)
            a, b, c = (310, 270, 10), (350, 275, 10), (390, 270, 10)
            edges = ((a, b), (b, c), (a, c))
            view.set_network((a, b, c), edges, one_way=((a, b),))
            press, move, release = QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease
            clicks, drops, drag_states = [], [], []
            view.pointClicked.connect(lambda *args: clicks.append(args))
            view.nodeDropped.connect(lambda *args: drops.append(args))
            view.nodeDraggingChanged.connect(drag_states.append)

            px, py = view.mapFromScene(QPointF(*chart.project(b))).toTuple()
            original_camera = view.viewportTransform()
            mouse(view, press, (px, py))
            mouse(view, move, (px + 40, py + 32))
            mouse(view, release, (px + 40, py + 32))
            assert view.viewportTransform() != original_camera and not drops
            assert view._network_markers[b].pos().toTuple() == chart.project(b)
            view.centerOn(350, 275)
            view.set_inserting_points(True)
            px, py = view.mapFromScene(QPointF(*chart.project(b))).toTuple()
            mouse(view, press, (px, py))
            mouse(view, release, (px, py))
            assert not clicks and not drops and not drag_states  # A click on a node doesn't add another.

            before = view.viewportTransform()
            origin = QPointF(*chart.project(b))
            offset = origin - view.mapToScene(QPointF(px, py).toPoint())
            dest = view.mapToScene(QPointF(px + 41, py + 35).toPoint()) + offset
            mouse(view, press, (px, py))
            mouse(view, move, (px + 41, py + 35))
            assert view.dragging_node and view.viewportTransform() == before and drag_states == [True]
            assert view._network_markers[b].pos() == dest
            assert view._drag_ring is not None
            paths = [item.path() for item in view._network_edges]
            assert len(paths) == 2
            assert all([(path.elementAt(i).x, path.elementAt(i).y) for i in range(path.elementCount())]
                       == [chart.project(a), chart.project(c)] for path in paths)
            # A background edge rebuild must not lose or retarget the gesture.
            view.set_network((a, b, c), edges, one_way=((a, b),))
            assert view._network_markers[b].pos() == dest and view.dragging_node
            mouse(view, release, (px + 41, py + 35))
            assert not view.dragging_node and drag_states == [True, False]
            assert drops == [(b, dest.x(), dest.y())] and not clicks
            assert view._network_markers[b].pos() == dest  # Keep the move preview while checking.
            view.clear_node_move()
            assert view._network_markers[b].pos() == origin and view._drag_ring is None
            assert len(view._network_edges) == 3 and view.viewportTransform() == before
            mouse(view, press, (px, py))
            mouse(view, move, (-20, -20))
            mouse(view, release, (-20, -20))
            assert len(drops) == 1 and view._node_preview is None and not clicks
            assert view._network_markers[b].pos() == origin and not view.isVisible()
        ''')

    def test_right_click_selects_only_an_existing_terminal_node(self):
        self.run_qt('''
            view = NavigationActionMapView()
            chart = MinimapProjection(Path('unused.png'), (700, 550), (0, 0), (700, 550), (0, 0, 0, 0))
            view.set_chart(chart)
            view.set_decoded_image(QImage(700, 550, QImage.Format_RGB32))
            view.redraw([])
            goals, clicks = [], []
            view.terminalClicked.connect(goals.append)
            view.pointClicked.connect(lambda *args: clicks.append(args))
            press, release = QEvent.MouseButtonPress, QEvent.MouseButtonRelease
            right = Qt.RightButton
            node = (350, 275, 10)
            view.set_network((node,), ())
            point = view.mapFromScene(QPointF(*chart.project(node))).toTuple()
            mouse(view, press, button=right)
            mouse(view, release, button=right)
            assert not goals and not clicks
            mouse(view, press, point, right)
            mouse(view, release, point, right)
            assert goals == [node] and not clicks
            view.set_picking_start(True)
            mouse(view, press, point, right)
            mouse(view, release, point, right)
            assert goals == [node]
            mouse(view, press, point)
            mouse(view, release, point)
            assert len(clicks) == 1
            view.set_chart(None)
            mouse(view, release, point, right)
            assert len(goals) == 1
        ''')

    def test_edit_toggle_fits_in_the_themed_action_dialog_without_scrolling(self):
        self.run_qt('''
            from PySide6.QtCore import QPoint
            from PySide6.QtWidgets import QScrollArea
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.theme import apply_theme

            apply_theme(app)
            dialog = ActionDialog(None, {**action_defaults('ssjj_mojin_navigate'), 'map_id': 62, 'route_slot': 3})
            dialog.resize(852, 498)  # Client area of the reported 852 × 528 window.
            editor = dialog.mojin_position
            scroll = dialog.findChild(QScrollArea)
            wait_for_qt(lambda: not editor._map_loading and not editor._source_graph_loading)
            assert editor.edit_button.isEnabled()
            for editing in (False, True):
                editor.edit_button.setChecked(editing)
                # Dispatch layout/resize events while the dialog stays hidden.
                for _ in range(2):
                    for widget in (dialog, scroll, scroll.viewport(), scroll.widget(), editor):
                        if layout := widget.layout():
                            layout.activate()
                        QApplication.sendEvent(widget, QResizeEvent(widget.size(), widget.size()))
                buttons = [editor.route_slots.button(slot) for slot in (1, 2)]
                assert [button.text() for button in buttons] == ['路线1', '路线2']
                assert all(button.geometry().bottom() < editor.map_view.geometry().top() for button in buttons)
                for button in [*buttons, editor.edit_button, editor.start_button, editor.circle_button]:
                    rect = button.rect().translated(button.mapTo(scroll.viewport(), QPoint()))
                    assert scroll.viewport().rect().contains(rect), (rect, scroll.viewport().rect())
                assert scroll.verticalScrollBar().value() == 0
            assert not dialog.isVisible()
            editor.finish()
        ''')

    def test_edit_mode_blocks_lookup_until_enabled_and_discards_pending_on_exit(self):
        self.run_qt('''
            editor = make_editor(62)
            editor.route_slots.button(2).click()
            assert not editor.edit_button.isEnabled()
            wait_for_qt(lambda: not editor._map_loading)
            assert editor.edit_button.isEnabled() and not editor.edit_button.isChecked()
            assert editor.edit_button.text() == '开启编辑模式'
            chart = editor.map_view.chart
            nodes, _ = load_navigation_graph(62)
            pixel = next(chart.project(node) for node in nodes.values()
                         if editor.map_view.face_contains(*chart.project(node)))
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=((20, 30, 40),)) as resolve:
                editor.map_view.pointClicked.emit(*pixel)
                resolve.assert_not_called()
                editor.edit_button.click()
                assert editor.edit_button.text() == '退出编辑模式'
                editor.map_view.pointClicked.emit(*pixel)
                wait_for_qt(lambda: not editor._looking_up)
                resolve.assert_called_once()
            assert editor.value()['network_nodes'] == [[20, 30, 40]] and editor.value()['target'] == []
            started, release = Event(), Event()

            def delayed(*_args):
                started.set()
                assert release.wait(5)
                return ((50, 60, 70),)

            with patch.object(editor_module, 'resolve_navigation_surface', side_effect=delayed):
                editor.map_view.pointClicked.emit(*pixel)
                try:
                    wait_for_qt(started.is_set)
                    editor.edit_button.click()
                    assert editor.edit_button.text() == '开启编辑模式'
                    assert not any(b.isEnabled() for b in (editor.delete_button, editor.clear_button, editor.undo_button))
                finally:
                    release.set()
                wait_for_qt(lambda: not editor._looking_up)
            assert editor.value()['network_nodes'] == [[20, 30, 40]] and editor.value()['target'] == []
            editor.edit_button.click()
            assert editor.delete_button.isEnabled() and editor.undo_button.isEnabled()
            choose(editor, 47)
            assert not editor.edit_button.isEnabled() and not editor.edit_button.isChecked()
            wait_for_qt(lambda: not editor._map_loading)
            assert editor.edit_button.isEnabled() and not editor.edit_button.isChecked()
            assert editor.value()['network_nodes'] == []
            editor.finish()
        ''')

    def test_placing_nodes_keeps_the_map_position_through_floor_lookup(self):
        self.run_qt('''
            from macroflow.ui.qt.theme import apply_theme

            apply_theme(app)
            editor = make_editor(47)
            editor.route_slots.button(2).click()
            editor.resize(836, 480)
            view = editor.map_view

            def settle_layout():
                old_view, old_viewport = view.size(), view.viewport().size()
                editor.layout().invalidate()
                editor.layout().setGeometry(editor.rect())
                if view.size() != old_view:
                    QApplication.sendEvent(view, QResizeEvent(view.size(), old_view))
                if view.viewport().size() != old_viewport:
                    QApplication.sendEvent(view.viewport(), QResizeEvent(view.viewport().size(), old_viewport))

            wait_for_qt(editor.edit_button.isEnabled)
            settle_layout()
            editor.edit_button.click()
            nodes, _ = load_navigation_graph(47)
            points = [rounded_point(nodes[index]) for index in (0, 1)]
            for zoom, point in zip((1.0, 2.5), points, strict=True):
                view.zoom = zoom
                view._fit()
                pixel = view.chart.project(point)
                if zoom > 1:
                    view.centerOn(pixel[0] + 50, pixel[1] - 20)
                pos = view.mapFromScene(QPointF(*pixel))
                assert view.viewport().rect().contains(pos)
                before, size, geometry = view.viewportTransform(), view.viewport().size(), view.geometry()
                started, release = Event(), Event()

                def resolve(*_args):
                    started.set()
                    assert release.wait(5)
                    return (point,)

                with patch.object(editor_module, 'resolve_navigation_surface', side_effect=resolve):
                    try:
                        mouse(view, QEvent.MouseButtonPress, pos.toTuple())
                        mouse(view, QEvent.MouseButtonRelease, pos.toTuple())
                        wait_for_qt(started.is_set)
                        settle_layout()
                        assert view.viewport().size() == size and view.geometry() == geometry
                        assert editor.point_count.text() == '查楼层…'
                        assert view.viewportTransform() == before, 'map moved while looking up the selected floor'
                    finally:
                        release.set()
                    wait_for_qt(lambda: not editor._looking_up)
                    settle_layout()
                    assert view.viewport().size() == size and view.geometry() == geometry
                    assert view.viewportTransform() == before
            assert editor.value()['network_nodes'] == list(map(list, points))
            wait_for_qt(lambda: editor._network_result is not None)
            assert view.viewportTransform() == before
            assert not editor.isVisible()
            editor.finish()
        ''')

    def test_node_move_validates_the_floor_preserves_order_and_can_be_undone(self):
        self.run_qt('''
            a = (3635.73, 7117.91, 388.62)
            b = (4961.81, 7157.13, 796.55)
            c = (6015.50, 7145.81, 967.74)
            lower, moved = (5440, 7146, 439.42), (5440, 7146, 967.74)
            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'route_slot': 2,
                      'target': list(b), 'node_target': 0, 'network_nodes': list(map(list, (b, c, a))),
                      'network_edges': [[0, 1], [1, 0], [0, 2], [2, 0]]}
            editor = editor_module.MojinPositionEditor(action)
            wait_for_qt(editor.valid)
            view = editor.map_view
            old = view.size()
            view.resize(454, 300)
            QApplication.sendEvent(view, QResizeEvent(view.size(), old))
            editor.edit_button.click()
            before = editor.value()
            origin = view.mapFromScene(QPointF(*view.chart.project(b))).toTuple()
            goal = view.mapFromScene(QPointF(*view.chart.project(moved))).toTuple()
            assert view.viewport().rect().contains(QPointF(*origin).toPoint())
            assert view.viewport().rect().contains(QPointF(*goal).toPoint())
            assert (QPointF(*goal) - QPointF(*origin)).manhattanLength() >= QApplication.startDragDistance()

            def drag():
                mouse(view, QEvent.MouseButtonPress, origin)
                mouse(view, QEvent.MouseMove, goal)
                assert view.dragging_node and '松开后检查楼层' in editor.map_hint.text()
                mouse(view, QEvent.MouseButtonRelease, goal)

            def unchanged():
                assert editor.value() == before and view._node_preview is None
                assert view._network_markers[b].pos().toTuple() == view.chart.project(b)

            with patch.object(editor_module, 'resolve_navigation_surface', return_value=()):
                drag()
                wait_for_qt(lambda: not editor._looking_up)
                unchanged()
                assert not editor.undo_button.isEnabled()
            with (patch.object(editor_module, 'resolve_navigation_surface', return_value=(lower, moved)),
                  patch.object(editor_module.QInputDialog, 'getItem', return_value=('', False))):
                drag()
                wait_for_qt(lambda: not editor._looking_up)
                unchanged()
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=(c,)):
                drag()
                wait_for_qt(lambda: not editor._looking_up)
                unchanged()
                assert editor.banner.text() == '落点已有节点。'

            started, released = Event(), Event()

            def resolve(*_args):
                started.set()
                assert released.wait(5)
                return lower, moved

            with (patch.object(editor_module, 'resolve_navigation_surface', side_effect=resolve) as lookup,
                  patch.object(editor_module.QInputDialog, 'getItem', return_value=('2. Z 967.74', True)) as pick):
                try:
                    drag()
                    wait_for_qt(started.is_set)
                    assert editor.value() == before and view._node_preview[0] == b
                    assert not editor.undo_button.isEnabled()
                finally:
                    released.set()
                wait_for_qt(lambda: not editor._looking_up and editor.valid())
                lookup.assert_called_once()
                pick.assert_called_once()
            assert editor.value()['network_nodes'] == list(map(list, (moved, c, a)))
            assert editor.value()['target'] == list(moved) and not view._node_preview
            assert editor.value()['node_target'] == 0
            assert moved in view._network_markers and b not in view._network_markers
            nodes, links = editor._network_result
            assert all(any(nodes[index] == moved for index in link) for link in links)
            editor.undo_button.click()
            wait_for_qt(editor.valid)
            unchanged()

            started.clear()
            released.clear()
            with patch.object(editor_module, 'resolve_navigation_surface', side_effect=resolve):
                try:
                    drag()
                    wait_for_qt(started.is_set)
                    editor.route_slots.button(1).click()
                    assert view._node_preview is None and not editor.edit_button.isChecked()
                finally:
                    released.set()
                wait_for_qt(lambda: not editor._looking_up)
            editor.route_slots.button(2).click()
            unchanged()
            assert not editor.isVisible()
            editor.finish()
        ''')

    def test_editing_generated_nodes_can_clear_and_restore_the_default(self):
        self.run_qt('''
            editor = make_editor(47)
            wait_for_qt(lambda: editor._source_graph is not None and editor.edit_button.isEnabled())
            raw_nodes, _ = editor._source_graph
            nodes = tuple(rounded_point(point) for point in raw_nodes.values())
            assert len(nodes) == 58
            delete, clear, undo = editor.delete_button, editor.clear_button, editor.undo_button
            assert not any(button.isEnabled() for button in (delete, clear, undo))
            editor.edit_button.click()
            wait_for_qt(lambda: editor._network_result is not None)
            original = editor._network_result
            assert editor.value()['network_nodes'] == list(map(list, nodes)) and not delete.isEnabled() and clear.isEnabled()
            editor._select_network_node(nodes[-1])
            assert delete.isEnabled()
            assert not undo.isEnabled()

            delete.click()
            assert editor.value()['network_nodes'] == [list(node) for node in nodes[:-1]]
            assert editor.value()['algorithm'] == 'dijkstra' and undo.isEnabled()
            undo.click()
            assert editor.value()['network_nodes'] == list(map(list, nodes)) and not undo.isEnabled()

            clear.click()
            assert editor.map_view._network_layer is None and editor.point_count.text() == '0 个节点'
            assert not editor.valid() and editor.value()['target'] == []
            editor.edit_button.click()
            assert not any(button.isEnabled() for button in (delete, clear, undo))
            QApplication.processEvents()
            assert editor.map_view._network_layer is None and editor._network_result is None
            editor.edit_button.click()
            assert undo.isEnabled() and not clear.isEnabled()
            undo.click()
            wait_for_qt(editor.valid)
            assert editor.valid() and clear.isEnabled()
            assert len(markers(editor.map_view._network_layer)) == len(nodes)
            moved = (5440, 7146, 967.74)
            assert moved not in nodes
            pixel = editor.map_view.chart.project(moved)
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=(moved,)):
                editor.map_view.nodeDropped.emit(nodes[0], *pixel)
                wait_for_qt(lambda: not editor._looking_up)
            assert editor.value()['network_nodes'] == [list(point) for point in (moved, *nodes[1:])]
            undo.click()
            assert editor.value()['network_nodes'] == list(map(list, nodes))
            assert original[0] == nodes
            editor.finish()
        ''')

    def test_generated_route_saves_the_same_node_graph_used_for_its_preview(self):
        self.run_qt('''
            from macroflow.execution.ssjj_handpicked_network import WalkingLink
            from macroflow.execution.ssjj_navigation_planner import navigation_query
            from macroflow.execution.ssjj_node_route import NodeRoute
            from macroflow.ui.qt.action_editor import ActionDialog

            src_nodes, src_edges = load_navigation_graph(47)
            walk = next(edge for edge in src_edges if edge['act'] == 0 and edge['a'] != edge['b'])
            start, target = rounded_point(src_nodes[walk['a']]), rounded_point(src_nodes[walk['b']])
            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'route_slot': 2}
            dialog = ActionDialog(None, action)
            editor, view = dialog.mojin_position, dialog.mojin_position.map_view
            wait_for_qt(editor.edit_button.isEnabled)
            editor.edit_button.click()
            with (patch.object(editor_module, 'build_handpicked_network',
                               return_value=((start, target), (WalkingLink(0, 1, (start, target), 100.0),))),
                  patch.object(editor_module, 'resolve_navigation_surface', side_effect=((start,), (target,), (start,)))):
                for pt in (start, target):
                    view.pointClicked.emit(*view.chart.project(pt))
                    wait_for_qt(lambda: not editor._looking_up)
                wait_for_qt(lambda: editor._network_result is not None)
                nodes, edges = editor._network_result
                editor.edit_button.click()
                assert editor.value()['target'] == [] and editor.value()['node_target'] is None
                view.terminalClicked.emit(target)
                assert editor.valid() and view._plan_layer is None and not editor.circle_button.isChecked()
                editor.start_button.click()
                view.pointClicked.emit(*view.chart.project(start))
                wait_for_qt(lambda: view._plan_layer is not None)
            result = dialog._collect()
            assert result['network_nodes'] == list(map(list, nodes)) and result['network_edges'] == list(map(list, edges))
            assert result['node_target'] == 1 and result['target'] == list(target)
            with navigation_query(47, lambda: None) as query:
                route = NodeRoute.from_action(result, use_source=False).plan(47, start, target, query)
            route_pixels = list(map(view.chart.project, route))
            assert [item.pos().toTuple() for item in markers(view._plan_layer)] == [route_pixels[0], *route_pixels]
            editor.start_button.click()
            dialog._save()
            reopened = ActionDialog(None, dialog.value())
            wait_for_qt(reopened.mojin_position.valid)
            assert reopened._collect() == result and reopened.mojin_position.map_view._plan_layer is None
            reopened.reject()
        ''')

    def test_route_slots_keep_separate_terminals_and_only_publish_the_active_preset(self):
        self.run_qt('''
            from macroflow.ui.qt.action_editor import ActionDialog

            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47}
            dialog = ActionDialog(None, action)
            editor = dialog.mojin_position
            buttons = editor.route_slots
            view = editor.map_view
            assert buttons.checkedId() == 1
            delete, clear, undo = editor.delete_button, editor.clear_button, editor.undo_button
            assert all(button.isEnabled() for button in (buttons.button(1), buttons.button(2)))
            assert not any(button.isEnabled() for button in (delete, clear, undo))
            wait_for_qt(lambda: not editor._map_loading and not editor._source_graph_loading)
            source = view._source_layer
            source_nodes, _ = load_navigation_graph(47)
            source_goal = next(iter(source_nodes))
            view.terminalClicked.emit(source_goal)
            assert editor.valid() and editor.value()['node_target'] == source_goal
            buttons.button(2).click()
            assert not source.isVisible() and view._network_layer is None and not editor.valid()

            nodes, _ = load_navigation_graph(47)
            first, second = [rounded_point(point) for point in list(nodes.values())[:2]]

            def pick_pair(a, b):
                delete, clear, undo = editor.delete_button, editor.clear_button, editor.undo_button
                wait_for_qt(editor.edit_button.isEnabled)
                editor.edit_button.click()
                if clear.isEnabled():
                    clear.click()
                with patch.object(editor_module, 'resolve_navigation_surface', side_effect=((a,), (b,))):
                    for point in (a, b):
                        view.pointClicked.emit(*view.chart.project(point))
                        wait_for_qt(lambda: not editor._looking_up)
                assert editor.value()['target'] == []
                assert editor.value()['network_nodes'] == [list(a), list(b)]
                wait_for_qt(lambda: editor._network_result is not None)
                assert editor._network_result[1]
                assert len(markers(view._network_layer)) == 2
                paths = [item.path() for item in view._network_layer.childItems()
                         if isinstance(item, QGraphicsPathItem)]
                endpoints = {view.chart.project(point) for point in (a, b)}
                assert len(paths) >= 2
                assert all(path.elementCount() == 2 and
                           {(path.elementAt(i).x, path.elementAt(i).y) for i in (0, 1)} == endpoints for path in paths[:2])
                editor._pick_terminal(b)
                assert editor.valid()
                assert delete.isEnabled() and clear.isEnabled() and undo.isEnabled()
                delete.click()
                assert editor.value()['network_nodes'] == [list(a)] and undo.isEnabled()
                undo.click()
                assert editor.value()['network_nodes'] == [list(a), list(b)]
                clear.click()
                assert editor.value()['network_nodes'] == [] and editor.value()['target'] == []
                assert not delete.isEnabled() and not clear.isEnabled() and undo.isEnabled()
                undo.click()
                assert editor.value()['network_nodes'] == [list(a), list(b)] and not undo.isEnabled()
                wait_for_qt(editor.valid)

            pick_pair(second, first)
            buttons.button(1).click()
            assert view._source_layer is source and source.isVisible() and editor.value()['network_nodes'] == []
            assert not any(button.isEnabled() for button in (delete, clear, undo))
            buttons.button(2).click()
            assert editor.edit_button.isEnabled() and not editor.edit_button.isChecked()
            assert editor.value()['network_nodes'] == [list(second), list(first)]
            wait_for_qt(editor.valid)
            dialog._save()
            assert dialog.value()['route_slot'] == 2 and dialog.value()['network_nodes'] == [list(second), list(first)]
            assert dialog.value()['target'] == list(first) and not dialog.value().get('waypoints')
            assert presets.load_route_slot(47, 2) == (second, first) and presets.load_route_slot(47, 1) == ()

            reopened = ActionDialog(None, dialog.value())
            assert reopened.mojin_position.route_slots.checkedId() == 2
            wait_for_qt(reopened.mojin_position.valid)
            assert reopened._collect() == dialog.value()
            restored = reopened.mojin_position
            restored.route_slots.button(1).click()
            wait_for_qt(restored.valid)
            assert restored.value()['node_target'] == source_goal
            restored.route_slots.button(2).click()
            assert restored.valid() and restored.value()['target'] == list(first)
            reopened.reject()

            fresh = ActionDialog(None, action)
            editor = fresh.mojin_position
            view = editor.map_view
            editor.route_slots.button(2).click()
            assert editor.value()['network_nodes'] == [list(second), list(first)]
            choose(editor, 62)
            assert editor.value()['network_nodes'] == []
            choose(editor, 47)
            wait_for_qt(lambda: not editor._map_loading)
            editor.edit_button.click()
            editor._select_network_node(first)
            editor.delete_button.click()
            assert editor.value()['network_nodes'] == [list(second)]
            editor.undo_button.click()
            assert editor.value()['network_nodes'] == [list(second), list(first)]
            editor._pick_terminal(second)
            fresh._save()
            assert presets.load_route_slot(47, 2) == (second, first)
        ''')

    def test_switching_slots_cancels_pending_point_and_failed_save_keeps_dialog_open(self):
        self.run_qt('''
            from macroflow.ui.qt.action_editor import ActionDialog

            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 62}
            dialog = ActionDialog(None, action)
            editor = dialog.mojin_position
            editor.route_slots.button(2).click()
            wait_for_qt(lambda: not editor._map_loading)
            editor.edit_button.click()
            started, release = Event(), Event()

            def delayed(*_args):
                started.set()
                assert release.wait(5)
                return ((10, 20, 30),)

            with patch.object(editor_module, 'resolve_navigation_surface', side_effect=delayed):
                try:
                    chart = editor.map_view.chart
                    nodes, _ = load_navigation_graph(62)
                    pixel = next(chart.project(node) for node in nodes.values()
                                 if editor.map_view.face_contains(*chart.project(node)))
                    editor.map_view.pointClicked.emit(*pixel)
                    wait_for_qt(started.is_set)
                    editor.route_slots.button(1).click()
                finally:
                    release.set()
                wait_for_qt(lambda: not editor._looking_up)
            assert editor.value()['network_nodes'] == [] and not editor.edit_button.isChecked()
            editor.route_slots.button(2).click()
            assert editor.value()['network_nodes'] == []
            editor.edit_button.click()
            from macroflow.execution.ssjj_handpicked_network import WalkingLink
            a, b = (10, 20, 30), (50, 60, 70)
            with patch.object(editor_module, 'build_handpicked_network', return_value=((a, b), (WalkingLink(0, 1, (a, b), 70),))):
                editor._append_network_node(a)
                editor._append_network_node(b)
                editor._pick_terminal(b)
                wait_for_qt(editor.valid)
            with patch.object(editor_module, 'save_route_slot', side_effect=OSError('read-only')):
                dialog._save()
            assert dialog.value() == action and not editor._closed
            assert presets.load_route_slot(62, 2) == ()
            dialog._save()
            assert editor._closed and presets.load_route_slot(62, 2) == (a, b)
        ''')

    def test_route_one_shows_the_full_real_source_graph_before_entering_coordinates(self):
        self.run_qt('''
            for map_id, node_count, edge_count in ((47, 58, 168), (62, 100, 93)):
                editor = make_editor(map_id)
                view = editor.map_view
                wait_for_qt(lambda: view._source_layer is not None)
                assert editor.value()['target'] == [] and view._plan_layer is None
                layer = view._source_layer
                assert layer.isVisible() and len(markers(layer)) == node_count
                solid = [item.path() for item in layer.childItems() if isinstance(item, QGraphicsPathItem)
                         and item.pen().style() == Qt.SolidLine]
                assert len(solid) == 2 and all(path.elementCount() == 2 * edge_count for path in solid)
                assert not any(isinstance(item, QGraphicsSimpleTextItem) for item in layer.childItems())
                for slot in (2, 1):
                    editor.route_slots.button(slot).click()
                    assert view._source_layer is layer and layer.isVisible() == (slot == 1)
                    assert editor.value()['target'] == []
                editor.finish()
        ''')

    def test_a_slow_source_graph_cannot_block_or_replace_the_next_map(self):
        self.run_qt('''
            main_thread = get_ident()
            started, release = Event(), Event()
            calls = []

            def graph(map_id):
                assert get_ident() != main_thread
                calls.append(map_id)
                if map_id == 62:
                    started.set()
                    assert release.wait(5)
                return load_navigation_graph(map_id)

            with patch.object(editor_module, 'load_navigation_graph', side_effect=graph):
                editor = make_editor(62)
                try:
                    wait_for_qt(started.is_set)
                    assert not editor.edit_button.isEnabled() and editor.map_view.chart is not None
                    choose(editor, 47)
                    wait_for_qt(lambda: not editor._map_loading)
                    assert editor.map_view.chart.size == (700, 550) and editor.map_view._source_layer is None
                    assert not editor.edit_button.isEnabled()
                finally:
                    release.set()
                wait_for_qt(lambda: editor.map_view._source_layer is not None)
                assert calls == [62, 47]
                assert len(markers(editor.map_view._source_layer)) == 58
                editor.finish()
        ''')

    def test_source_preview_uses_actual_selected_nodes_on_more_than_one_map(self):
        self.run_qt('''
            for map_id in (47, 62):
                nodes, edges = load_navigation_graph(map_id)
                walk = next(edge for edge in edges if edge['act'] == 0 and edge['a'] != edge['b'])
                start_node, end_node = (0, 55) if map_id == 47 else (walk['a'], walk['b'])
                start, goal = map(rounded_point, (nodes[start_node], nodes[end_node]))
                editor = make_editor(map_id)
                wait_for_qt(lambda: editor._source_graph is not None)
                view = editor.map_view
                assert view._plan_layer is None and editor.value()['target'] == [] and editor.value()['node_target'] is None
                view.terminalClicked.emit(end_node)
                assert view._plan_layer is None and editor.valid()
                before = editor.value()
                with patch.object(editor_module, 'resolve_navigation_surface', return_value=(start,)):
                    editor.start_button.click()
                    view.pointClicked.emit(*view.chart.project(start))
                    wait_for_qt(lambda: view._plan_layer is not None)
                layer = view._plan_layer
                positions = [item.pos().toTuple() for item in markers(layer)][1:]
                visible_nodes = {view.chart.project(rounded_point(node)) for node in nodes.values()}
                assert 1 < len(positions) < len(nodes) and all(point in visible_nodes for point in positions)
                assert positions[0] == view.chart.project(start) and positions[-1] == view.chart.project(goal)
                assert not any(isinstance(item, QGraphicsSimpleTextItem) for item in layer.childItems())
                assert layer.zValue() > view._source_layer.zValue() and editor.value() == before
                editor.algorithm_field.setCurrentIndex(editor.algorithm_field.findData('astar'))
                wait_for_qt(lambda: view._plan_layer is not None)
                astar = [item.pos().toTuple() for item in markers(view._plan_layer)][1:]
                assert astar[0] == positions[0] and astar[-1] == positions[-1]
                assert all(point in visible_nodes for point in astar) and editor.value()['algorithm'] == 'astar'
                editor.start_button.click()
                assert view._plan_layer is None and view._source_layer.isVisible()
                editor.finish()
        ''')

    def test_latest_map_wins_during_a_slow_minimap_read(self):
        self.run_qt('''
            main_thread = get_ident()
            started, release = Event(), Event()
            map_calls = []
            load_minimap = editor_module.load_navigation_minimap

            def minimap(map_id):
                assert get_ident() != main_thread
                map_calls.append(map_id)
                if map_id == 62:
                    started.set()
                    assert release.wait(8)
                return load_minimap(map_id)

            with patch.object(editor_module, 'load_navigation_minimap', side_effect=minimap):
                editor = make_editor(62)
                try:
                    wait_for_qt(started.is_set)
                    assert not editor.valid()
                    choose(editor, 83)
                    choose(editor, 47)
                    assert editor.map_view.chart is None and editor.map_view._plan_layer is None
                finally:
                    release.set()
                wait_for_qt(lambda: not editor._map_loading)
                assert map_calls == [62, 47], map_calls
                assert editor.map_view.chart.size == (700, 550)
                assert editor.value()['map_id'] == 47 and editor.value()['target'] == []
                editor.finish()
        ''')

    def test_manual_start_is_required_even_with_saved_waypoints_and_never_saved(self):
        self.run_qt('''
            from macroflow.ui.qt.action_editor import ActionDialog

            nodes, _ = load_navigation_graph(47)
            start, goal = nodes[0], nodes[55]
            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47, 'target': list(goal),
                      'waypoints': [list(start)]}
            dialog = ActionDialog(None, action)
            editor = dialog.mojin_position
            wait_for_qt(lambda: editor._source_graph is not None)
            view = editor.map_view
            assert editor.value()['target'] == [] and editor.value()['node_target'] is None
            view.terminalClicked.emit(55)
            before = dialog._collect()
            assert before['target'] == list(goal) and before['node_target'] == 55
            assert 'waypoints' not in before and view._plan_layer is None
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=(start,)) as lookup:
                view.pointClicked.emit(*view.chart.project(start))
                lookup.assert_not_called()
                editor.start_button.click()
                view.pointClicked.emit(*view.chart.project(start))
                wait_for_qt(lambda: view._plan_layer is not None)
            assert editor.start_button.text() == '结束预览' and dialog._collect() == before
            editor.route_slots.button(2).click()
            assert editor._preview_start is None and view._plan_layer is None
            editor.route_slots.button(1).click()
            assert {k: v for k, v in dialog._collect().items() if k != 'route_drafts'} == before and view._plan_layer is None
            choose(editor, 62)
            assert editor._preview_start is None and editor.value()['target'] == []
            dialog.reject()
        ''')

    def test_slow_plan_does_not_block_minimap_and_stale_results_never_draw(self):
        self.run_qt('''
            editor = make_editor(47)
            wait_for_qt(lambda: editor._source_graph is not None)
            nodes, _ = editor._source_graph
            start, goal = map(rounded_point, (nodes[0], nodes[55]))
            started, release = Event(), Event()
            main_thread = get_ident()

            def delayed(map_id, origin, target, query):
                assert get_ident() != main_thread and (map_id, origin, target) == (47, start, goal)
                started.set()
                assert release.wait(5)
                return [start, goal]  # Deliberately ignores cancellation.

            def start_preview():
                editor.start_button.click()
                editor.map_view.pointClicked.emit(*editor.map_view.chart.project(start))

            editor._pick_terminal(55)
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=(start,)):
                with patch.object(editor_module.NodeRoute, 'plan', side_effect=delayed) as plan:
                    try:
                        start_preview()
                        wait_for_qt(started.is_set)
                        editor.start_button.click()  # Clear while the worker is still running.
                        assert editor._preview_cancel.is_set()
                    finally:
                        release.set()
                    wait_for_qt(lambda: editor._preview_cancel is None)
                    assert editor.map_view._plan_layer is None and plan.call_count == 1
                # A second intentional selection of the same coordinate must retry.
                start_preview()
                wait_for_qt(lambda: editor.map_view._plan_layer is not None)
            editor.finish()
            assert editor.map_view._plan_layer is None
        ''')
