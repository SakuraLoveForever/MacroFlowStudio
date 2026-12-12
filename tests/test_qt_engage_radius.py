import os
import subprocess
import sys
import textwrap
import unittest


class EngageRadiusPreviewTests(unittest.TestCase):
    def run_qt(self, code):
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c', textwrap.dedent(code)],
            env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'),
            capture_output=True, text=True, encoding='utf-8', timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fill_frame_contains_and_centers_map_content_across_aspect_ratios(self):
        self.run_qt('''
            from math import isclose
            from pathlib import Path
            from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
            from PySide6.QtGui import QImage, QPainter, QResizeEvent
            from PySide6.QtWidgets import QApplication
            from macroflow.execution.ssjj_rift_maps import MinimapProjection
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

            app = QApplication([])
            for size, content in (((900, 600), (500, 50, 350, 200)),
                                  ((600, 900), (15, 400, 120, 450)),
                                  ((600, 600), (0, 0, 600, 600))):
                chart = MinimapProjection(Path('unused.png'), size, (0, 0), (3000, 4000), (0, 0, 0, 0))
                view = _MojinMapView(chart, fill_frame=True)
                image = QImage(*size, QImage.Format_ARGB32)
                image.fill(Qt.transparent)
                painter = QPainter(image)
                painter.fillRect(*content, Qt.white)
                painter.end()
                data = QBuffer()
                data.open(QIODevice.WriteOnly)
                assert image.save(data, 'PNG')
                view.set_image(data.data())
                bounds = QRectF(*content)
                assert (view._fit_bounds or QRectF(0, 0, *size)) == bounds
                # Hidden widgets need explicit resize delivery, never show().
                for width, height in ((446, 310), (310, 446), (310, 310), (800, 160), (160, 800)):
                    old_size = view.size()
                    view.resize(width + 2 * view.frameWidth(), height + 2 * view.frameWidth())
                    QApplication.sendEvent(view, QResizeEvent(view.size(), old_size))
                    assert (view.viewport().width(), view.viewport().height()) == (width, height)
                    for radius in (None, 1000, 1e308):
                        view.redraw([(2900, 100, 0)], engage_distance=radius)
                        view._fit()
                        shown = view.viewportTransform().mapRect(bounds)
                        assert -1e-6 <= shown.left() and shown.right() <= width + 1e-6, shown
                        assert -1e-6 <= shown.top() and shown.bottom() <= height + 1e-6, shown
                        assert abs(shown.center().x() - width / 2) <= 1, shown
                        assert abs(shown.center().y() - height / 2) <= 1, shown
                        assert isclose(view.transform().m11(), view.transform().m22())
                        assert isclose(shown.width() / shown.height(), bounds.width() / bounds.height())
                        expected = min((width - 2) / bounds.width(), (height - 2) / bounds.height())
                        assert isclose(view.transform().m11(), expected)
                    assert not view.isVisible()
        ''')

    def test_replacing_image_and_chart_drops_old_transparent_content_bounds(self):
        self.run_qt('''
            from pathlib import Path
            from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
            from PySide6.QtGui import QImage, QPainter
            from PySide6.QtWidgets import QApplication
            from macroflow.execution.ssjj_rift_maps import MinimapProjection
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

            app = QApplication([])
            chart = MinimapProjection(Path('unused.png'), (600, 400), (0, 0), (3000, 4000), (0, 0, 0, 0))
            view = _MojinMapView(chart, fill_frame=True)
            def load(image):
                data = QBuffer()
                data.open(QIODevice.WriteOnly)
                assert image.save(data, 'PNG')
                view.set_image(data.data())
            image = QImage(*chart.size, QImage.Format_ARGB32)
            image.fill(Qt.transparent)
            painter = QPainter(image)
            painter.fillRect(400, 100, 150, 200, Qt.white)
            painter.end()
            load(image)
            assert view._fit_bounds == QRectF(400, 100, 150, 200)
            opaque = QImage(*chart.size, QImage.Format_RGB32)
            opaque.fill(Qt.white)
            load(opaque)
            assert view._fit_bounds is None
            bounds = QRectF(0, 0, *chart.size)
            shown = view.viewportTransform().mapRect(bounds)
            viewport = QRectF(view.viewport().rect())
            assert viewport.contains(shown), shown
            assert abs(shown.center().x() - viewport.width() / 2) <= 1
            assert abs(shown.center().y() - viewport.height() / 2) <= 1
            load(image)
            image.fill(Qt.transparent)
            load(image)
            assert view._fit_bounds is None
            load(opaque)
            view.zoom = 3
            next_chart = MinimapProjection(Path('next.png'), (400, 300), (100, 200), (6000, 8000), (0, 0, 0, 0))
            view.set_chart(next_chart)
            assert view.zoom == 1 and view.image.isNull() and view._fit_bounds is None
            load(opaque)
            assert view.image.size().width() == 400 and view.image.size().height() == 300
            view.redraw([(3000, 4000, 0)], engage_distance=1e308)
            view._fit()
            shown = view.viewportTransform().mapRect(QRectF(0, 0, *next_chart.size))
            assert viewport.contains(shown), shown
            assert abs(shown.center().x() - viewport.width() / 2) <= 1
            assert abs(shown.center().y() - viewport.height() / 2) <= 1
            assert not view.isVisible()
        ''')

    def test_fit_preserves_plain_view_click_coordinates_wheel_zoom_and_middle_pan(self):
        self.run_qt('''
            from math import isclose
            from pathlib import Path
            from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QEvent
            from PySide6.QtGui import QMouseEvent, QPixmap, QWheelEvent
            from PySide6.QtWidgets import QApplication, QGraphicsScene, QGraphicsView
            from macroflow.execution.ssjj_rift_maps import MinimapProjection
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

            app = QApplication([])
            chart = MinimapProjection(Path('unused.png'), (600, 400), (0, 0), (3000, 4000), (0, 0, 0, 0))
            for fill_frame in (False, True):
                view = _MojinMapView(chart, fill_frame=fill_frame)
                view.image = QPixmap(*chart.size)
                view.redraw([])
                view._fit()
                if not fill_frame:
                    reference_scene = QGraphicsScene()
                    reference = QGraphicsView(reference_scene)
                    reference.setSceneRect(QRectF(0, 0, *chart.size))
                    reference.fitInView(reference.sceneRect(), Qt.KeepAspectRatio)
                    assert isclose(view.transform().m11(), reference.transform().m11()), (view.transform(), reference.transform())
                    assert view.horizontalScrollBarPolicy() == Qt.ScrollBarAsNeeded
                base = view.transform().m11()
                position = QPointF(view.viewport().rect().center())
                def wheel(delta):
                    event = QWheelEvent(position, position, QPoint(), QPoint(0, delta),
                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
                    view.wheelEvent(event)
                    assert event.isAccepted()
                wheel(120)
                assert isclose(view.zoom, 1.25) and isclose(view.transform().m11(), base * 1.25)
                wheel(12000)
                assert view.zoom == 5
                if fill_frame:
                    def mouse(kind, pos, button, buttons):
                        return QMouseEvent(kind, pos, pos, button, buttons, Qt.NoModifier)
                    view.mousePressEvent(mouse(QEvent.MouseButtonPress, position, Qt.MiddleButton, Qt.MiddleButton))
                    before = (view.horizontalScrollBar().value(), view.verticalScrollBar().value())
                    view.mouseMoveEvent(mouse(QEvent.MouseMove, position + QPointF(20, 15), Qt.NoButton, Qt.MiddleButton))
                    after = (view.horizontalScrollBar().value(), view.verticalScrollBar().value())
                    assert after == (before[0] - 20, before[1] - 15), (before, after)
                    view.mouseReleaseEvent(mouse(QEvent.MouseButtonRelease, position, Qt.MiddleButton, Qt.NoButton))
                    assert view._pan_from is None
                clicks = []
                view.pointClicked.connect(lambda x, y: clicks.append((x, y)))
                pixel = view.mapFromScene(QPointF(300, 200))
                expected = view.mapToScene(pixel)
                event = QMouseEvent(QEvent.MouseButtonPress, QPointF(pixel), QPointF(pixel),
                                    Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
                view.mousePressEvent(event)
                assert clicks == []
                event = QMouseEvent(QEvent.MouseButtonRelease, QPointF(pixel), QPointF(pixel),
                                    Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
                view.mouseReleaseEvent(event)
                assert clicks == [(expected.x(), expected.y())]
                assert abs(clicks[0][0] - 300) <= 1 / view.transform().m11()
                assert abs(clicks[0][1] - 200) <= 1 / view.transform().m22()
                wheel(-12000)
                assert view.zoom == 1 and isclose(view.transform().m11(), base)
                assert not view.isVisible()
        ''')

    def test_world_radius_projects_on_both_axes_and_follows_the_view_transform(self):
        self.run_qt('''
            from math import isclose
            from PySide6.QtGui import QPixmap
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsSimpleTextItem
            from macroflow.execution.ssjj_navigation_maps import load_navigation_map
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

            app = QApplication([])
            chart = load_navigation_map(47)
            target = (8195.79, 5865.86, 388.62)
            view = _MojinMapView(chart, fill_frame=True)
            view.image = QPixmap(*chart.size)
            view.resize(445, 324)
            view._fit()
            view.redraw([target], engage_distance=300)
            circles = [item for item in view.scene().items() if isinstance(item, QGraphicsEllipseItem)
                       and item.brush().color().alpha() < 255]
            assert len(circles) == 1, circles
            circle, = circles
            rect = circle.rect()
            center = chart.project(target)
            assert isclose(rect.center().x(), center[0]) and isclose(rect.center().y(), center[1])
            width, height = chart.size
            left, right, top, bottom = chart.margins
            rx = 300 * (width - left - right) / (chart.world_max[0] - chart.world_min[0])
            ry = 300 * (height - top - bottom) / (chart.world_max[1] - chart.world_min[1])
            assert isclose(rect.width(), 2 * rx) and isclose(rect.height(), 2 * ry), rect
            original = view.viewportTransform().mapRect(rect)
            assert isclose(original.width(), 2 * rx * view.transform().m11())
            view.scale(2, 2)
            zoomed = view.viewportTransform().mapRect(rect)
            assert isclose(zoomed.width(), original.width() * 2)
            assert isclose(zoomed.height(), original.height() * 2)
            texts = {item.text(): item for item in view.scene().items()
                     if isinstance(item, QGraphicsSimpleTextItem)}
            radius_label = texts['停路接战半径 300\\n选点预览']
            assert not radius_label.sceneBoundingRect().intersects(texts['终点'].sceneBoundingRect())
            assert not radius_label.sceneBoundingRect().intersects(texts['1'].sceneBoundingRect())
            assert not view.isVisible()
        ''')

    def test_nonuniform_projection_replaces_and_clears_the_optional_preview(self):
        self.run_qt('''
            from pathlib import Path
            from math import isclose
            from PySide6.QtGui import QPixmap
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsSimpleTextItem
            from macroflow.execution.ssjj_rift_maps import MinimapProjection
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

            app = QApplication([])
            chart = MinimapProjection(Path('unused.png'), (600, 400), (0, 0), (3000, 4000), (0, 0, 0, 0))
            view = _MojinMapView(chart)
            view.image = QPixmap(*chart.size)
            target = (1500, 2000, 0)
            def circles():
                return [item for item in view.scene().items() if isinstance(item, QGraphicsEllipseItem)
                        and item.brush().color().alpha() < 255]
            view.redraw([target], engage_distance=300)
            assert len(circles()) == 1
            assert isclose(circles()[0].rect().width(), 120)
            assert isclose(circles()[0].rect().height(), 60)
            view.redraw([target], engage_distance=1000)
            assert len(circles()) == 1
            assert isclose(circles()[0].rect().width(), 400)
            assert isclose(circles()[0].rect().height(), 200)
            texts = [item.text() for item in view.scene().items() if isinstance(item, QGraphicsSimpleTextItem)]
            assert '停路接战半径 1000\\n选点预览' in texts
            assert '停路接战半径 300\\n选点预览' not in texts
            for invalid in (None, 0, -1, float('nan'), float('inf'), '300', True):
                view.redraw([target], engage_distance=invalid)
                assert not circles(), invalid
            view.redraw([target], engage_distance=300)
            view.redraw([], engage_distance=300)
            assert len(view.scene().items()) == 1
            view.redraw([target])
            assert not circles()
            assert len(view.scene().items()) == 4
        ''')

    def test_large_finite_radius_keeps_qt_geometry_finite_on_both_supported_maps(self):
        self.run_qt('''
            from math import isfinite, isclose
            from sys import float_info
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsRectItem
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            from macroflow.execution.ssjj_navigation_maps import load_navigation_map
            small_chart = load_navigation_map(134010)
            small_target = tuple((lo + hi) / 2 for lo, hi in
                                 zip(small_chart.world_min, small_chart.world_max)) + (100,)
            for map_id, target in ((47, (8195.79, 5865.86, 388.62)),
                                   (109000, (7345.42, 6997.33, 746.56)),
                                   (134010, small_target)):
                action = action_defaults('ssjj_mojin_navigate')
                action.update(map_id=map_id, route_slot=3, target=list(target), node_target=0,
                              network_nodes=[list(target), [target[0] + 10, *target[1:]]], network_edges=[[1, 0]])
                editor = MojinPositionEditor(action)
                wait_for_qt(editor.valid)
                editor.circle_button.click()
                view = editor.map_view
                view.resize(445, 324)
                view._fit()
                def circles():
                    return [item for item in view.scene().items() if isinstance(item, (QGraphicsEllipseItem, QGraphicsRectItem))
                            and item.brush().color().alpha() < 255]
                for radius in (1e308, float_info.max):
                    editor.engage_distance.setText(repr(radius))
                    assert editor.valid(), (map_id, radius)
                    assert len(circles()) == 1, (map_id, radius)
                    circle, = circles()
                    for rect in (circle.rect(), circle.boundingRect(), circle.sceneBoundingRect(),
                                 view.viewportTransform().mapRect(circle.rect())):
                        values = (rect.x(), rect.y(), rect.width(), rect.height(), rect.right(), rect.bottom())
                        assert all(isfinite(value) for value in values), (map_id, radius, values)
                        assert rect.width() > 0 and rect.height() > 0, (map_id, radius, rect)
                    before = view.viewportTransform().mapRect(circle.rect())
                    view.scale(5, 5)
                    after = view.viewportTransform().mapRect(circle.rect())
                    assert isfinite(after.width()) and isfinite(after.height()), (map_id, radius, after)
                    assert isclose(after.width(), before.width() * 5)
                    assert isclose(after.height(), before.height() * 5)
                    view.scale(.2, .2)
                editor.engage_distance.setText('300')
                chart = view.chart
                width, _height = chart.size
                left, right, _top, _bottom = chart.margins
                expected = 600 * (width - left - right) / (chart.world_max[0] - chart.world_min[0])
                assert len(circles()) == 1 and isclose(circles()[0].rect().width(), expected)
                editor.circle_button.click()
                assert not circles()
                editor.finish()
                assert not editor.isVisible()
        ''')

    def test_action_circle_is_off_by_default_and_independent_of_manual_start(self):
        self.run_qt('''
            from math import isclose
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem
            from macroflow.execution.ssjj_navigation_planner import load_navigation_graph
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt import mojin_position_editor as editor_module
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            graph, _ = load_navigation_graph(47)
            start, last = graph[0], graph[55]
            action = {**action_defaults('ssjj_mojin_navigate'), 'map_id': 47}
            editor = editor_module.MojinPositionEditor(action)
            wait_for_qt(lambda: editor._source_graph is not None)
            view = editor.map_view

            def circles():
                return [item for item in view.scene().items() if isinstance(item, QGraphicsEllipseItem)
                        and item.brush().color().alpha() < 255]

            def assert_center(point):
                circle, = circles()
                expected = view.chart.project(point)
                assert all(isclose(a, b) for a, b in zip(circle.rect().center().toTuple(), expected))

            assert editor.circle_button.isEnabled() and not circles()
            view.terminalClicked.emit(55)
            before = editor.value()
            assert editor.circle_button.isEnabled() and not circles()
            editor.circle_button.click()
            assert_center(last)
            with patch.object(editor_module, 'resolve_navigation_surface', return_value=(start,)):
                editor.start_button.click()
                view.pointClicked.emit(*view.chart.project(start))
                wait_for_qt(lambda: view._plan_layer is not None)
            assert_center(last)
            plan = view._plan_layer
            editor.circle_button.click()
            assert not circles() and view._plan_layer is plan
            editor.circle_button.click()
            editor.start_button.click()
            assert view._plan_layer is None
            assert_center(last)
            assert editor.value() == before
            editor.finish()
            assert not editor.isVisible()
        ''')

    def test_editor_updates_distance_coordinates_and_map_without_stale_circles(self):
        self.run_qt('''
            from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsSimpleTextItem
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.mojin_position_editor import MojinPositionEditor
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            action = action_defaults('ssjj_mojin_navigate')
            action.update(map_id=47)
            editor = MojinPositionEditor(action)
            wait_for_qt(lambda: editor._source_graph is not None)
            editor._pick_terminal(55)
            editor.circle_button.click()
            def circles():
                return [item for item in editor.map_view.scene().items() if isinstance(item, QGraphicsEllipseItem)
                        and item.brush().color().alpha() < 255]
            def labels():
                return [item.text() for item in editor.map_view.scene().items()
                        if isinstance(item, QGraphicsSimpleTextItem)]
            assert len(circles()) == 1
            assert '停路接战半径 300\\n选点预览' in labels()
            editor.engage_distance.setText('1000')
            assert len(circles()) == 1
            assert '停路接战半径 1000\\n选点预览' in labels()
            pause_range = circles()[0].rect()
            editor.aim_distance.setText('2000')
            assert len(circles()) == 1
            assert circles()[0].rect() == pause_range
            assert '停路接战半径 1000\\n选点预览' in labels()
            editor._pick_terminal(54)
            assert circles()[0].rect().center().x() == editor.map_view.chart.project(editor.value()['target'])[0]
            for invalid in ('', 'not-a-number', 'nan', '-1', '0'):
                editor.engage_distance.setText(invalid)
                assert not circles(), invalid
            editor.engage_distance.setText('300')
            assert len(circles()) == 1
            editor.map_field.setCurrentIndex(editor.map_field.findData(109000))
            assert not circles()
            assert not any('接战半径' in text for text in labels())
            assert all(not axis.text() for axis in editor.axes)
            wait_for_qt(lambda: editor._source_graph is not None)
            chart = editor.map_view.chart
            goal = next(key for key, point in editor._source_graph[0].items()
                        if chart.unproject(chart.project(point)) is not None)
            editor._pick_terminal(goal)
            assert not circles() and not editor.circle_button.isChecked()
            editor.circle_button.click()
            assert len(circles()) == 1 and chart.project(editor.value()['target'])[0] == circles()[0].rect().center().x()
            editor.finish()
            assert not editor.isVisible()
        ''')
