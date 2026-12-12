"""Read-only graphical annotations for the map-only overlay."""
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QGraphicsItem
from macroflow.ui.qt import navigation_minimap as maps


def frame(**changes):
    values = dict(map_id=100001, points=((0, 0, 0), (100, 0, 0)), next_index=1,
                  planned_points=((0, 0, 0), (100, 0, 0), (100, 100, 0)),
                  position=(20, 4, 0), yaw=0, leg=((20, 4, 0), (100, 0, 0)),
                  trail=(((0, 0, 0), (20, 4, 0)),), gates=(), engagements=(),
                  phase='following')
    return SimpleNamespace(**(values | changes))


class NavigationAnnotationViewTests(TestCase):
    def view(self):
        chart = SimpleNamespace(size=(100, 100), project=lambda point: point[:2])
        view = SimpleNamespace(map_data=chart, _image_ready=True, calibrated=True, _crop_key=None,
            _node_key=None, _annotation_key=None, _annotations=[], _exit_item=Mock(),
            _visited=Mock(), _next=Mock(), _nodes=Mock(),
            render_snapshot=Mock(), setSceneRect=Mock(), _fit=Mock(),
            _draw_segments=Mock(), _mark=Mock(), transform=lambda: SimpleNamespace(m11=lambda: 1),
            sceneRect=lambda: QRectF(-50,-50,200,200), scene=Mock(return_value=Mock()))
        view._render_annotations=MethodType(maps._NavigationMapView._render_annotations, view)
        view._clear_annotations=MethodType(maps._NavigationMapView._clear_annotations, view)
        return view

    def test_full_plan_and_measured_trail_do_not_infer_travel_from_waypoints(self):
        view = self.view()
        observed = frame()
        maps._NavigationMapView._render_route(view, observed)
        snapshot = view.render_snapshot.call_args.args[0]
        self.assertEqual(snapshot['plan'], observed.planned_points)
        self.assertEqual(snapshot['exit'], observed.planned_points[-1])
        view._draw_segments.assert_called_once_with(view._visited, observed.trail)
        self.assertNotEqual(observed.trail[0], observed.points[:observed.next_index])

    def test_gate_and_encounter_markers_are_cached_and_use_confirmed_data(self):
        gate = SimpleNamespace(number=2, position=(100, 0, 0), cleared=False)
        encounter = SimpleNamespace(number=1, position=(20, 4, 0), radius=300., alive=3)
        view = self.view()
        scene = view.scene.return_value
        observed = frame(gates=(gate,), engagements=(encounter,))
        maps._NavigationMapView._render_annotations(view, observed)
        self.assertEqual(scene.addPath.call_count, 2)
        scene.addSimpleText.assert_not_called()
        paths = scene.addPath.return_value
        self.assertIn((QGraphicsItem.ItemIgnoresTransformations,), [c.args for c in paths.setFlag.call_args_list])
        created = scene.addPath.call_count
        maps._NavigationMapView._render_annotations(view, observed)
        self.assertEqual(scene.addPath.call_count, created)
        paths.setPos.assert_any_call(100, 0)
        paths.setPos.assert_any_call(20, 4)
        self.assertEqual(len(view._annotations), 2)

    def test_same_annotations_are_reprojected_when_the_map_chart_changes(self):
        gate = SimpleNamespace(number=1, position=(100, 0, 0), cleared=False)
        observed = frame(gates=(gate,))
        view = self.view()
        scene = view.scene.return_value
        maps._NavigationMapView._render_annotations(view, observed)
        old = tuple(view._annotations)
        view.map_data = SimpleNamespace(project=lambda point: (point[0] * 2, point[1] * 2))
        maps._NavigationMapView._render_annotations(view, observed)
        self.assertEqual(scene.addPath.call_count, 2)
        scene.removeItem.assert_called_once_with(old[0])
        scene.addPath.return_value.setPos.assert_called_with(200, 0)

    def test_clear_removes_annotations_and_does_not_leak_to_next_route(self):
        view = self.view()
        maps._NavigationMapView._render_annotations(view, frame(
            gates=(SimpleNamespace(number=1,position=(100,0,0),cleared=True),)))
        scene = view.scene.return_value
        scene.addSimpleText.assert_not_called()
        scene.addPath.return_value.setOpacity.assert_called_once_with(.55)
        maps._NavigationMapView.clear_route(view)
        self.assertEqual(view._annotations, [])
        self.assertIsNone(view._annotation_key)
        scene.removeItem.assert_called()
        view.render_snapshot.assert_called_with(dict(map_id=None))

    def test_missing_map_removes_old_annotations_before_returning(self):
        view = self.view()
        view._annotations = [Mock()]
        view._annotation_key = ('old-map',)
        view._image_ready = False
        view.calibrated = False
        maps._NavigationMapView._render_route(view, frame(map_id=47))
        self.assertEqual(view._annotations, [])
        self.assertIsNone(view._annotation_key)

    def test_ordinary_frames_without_full_plan_keep_local_plan_only(self):
        view = self.view()
        observed = frame(planned_points=(), trail=())
        maps._NavigationMapView._render_route(view, observed)
        self.assertEqual(view.render_snapshot.call_args.args[0]['plan'], observed.points)
        view._draw_segments.assert_called_once_with(view._visited, ())

    def test_gate_states_keep_existing_graphical_colors_without_labels(self):
        for state, cleared, color in (('active', False, maps.GATE),
                ('inactive', False, maps.PALETTE.warning),
                ('broken', True, maps.PALETTE.success)):
            with self.subTest(state=state):
                view = self.view()
                maps._NavigationMapView._render_annotations(view, frame(gates=(SimpleNamespace(
                    number=1, position=(100, 0, 0), state=state, cleared=cleared),)))
                scene = view.scene.return_value
                self.assertEqual(scene.addPath.call_args.args[2].color().name().upper(), color.upper())
                scene.addSimpleText.assert_not_called()
