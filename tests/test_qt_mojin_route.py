import os
import subprocess
import sys
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core.external_plugins import ExternalPlugin
from macroflow.ui.qt.pages import plugins


class MojinMapGestureTests(unittest.TestCase):
    def make_view(self):
        from PySide6.QtCore import QPointF, QRect
        from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

        view = SimpleNamespace(
            fill_frame=False, image=Mock(isNull=Mock(return_value=False)),
            _pan_from=None, _point_press=None, _point_pan_from=None,
            viewport=Mock(return_value=Mock(rect=Mock(return_value=QRect(0, 0, 400, 300)))),
            pointClicked=Mock(), mapToScene=lambda point: QPointF(point), _pan_by=Mock(),
        )
        view._move_point_gesture = lambda point: _MojinMapView._move_point_gesture(view, point)
        view._reset_point_gesture = lambda: _MojinMapView._reset_point_gesture(view)
        return view

    def mouse(self, view, kind, x, y):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtWidgets import QApplication
        from macroflow.ui.qt.mojin_route_dialog import _MojinMapView

        event = Mock()
        event.position.return_value.toPoint.return_value = QPoint(x, y)
        event.button.return_value = Qt.LeftButton
        event.buttons.return_value = Qt.LeftButton if kind != 'release' else Qt.NoButton
        method = {'press': 'mousePressEvent', 'move': 'mouseMoveEvent', 'release': 'mouseReleaseEvent'}[kind]
        with patch.object(QApplication, 'startDragDistance', return_value=10):
            getattr(_MojinMapView, method)(view, event)

    def test_click_waits_for_release_and_preserves_selected_pixel(self):
        view = self.make_view()
        self.mouse(view, 'press', 80, 90)
        view.pointClicked.emit.assert_not_called()
        self.mouse(view, 'release', 82, 91)
        view.pointClicked.emit.assert_called_once_with(82.0, 91.0)
        view._pan_by.assert_not_called()

    def test_drag_never_adds_a_point_even_when_returning_to_start(self):
        from PySide6.QtCore import QPoint

        view = self.make_view()
        self.mouse(view, 'press', 80, 90)
        view.pointClicked.emit.assert_not_called()
        self.mouse(view, 'move', 120, 100)
        self.mouse(view, 'move', 80, 90)
        self.mouse(view, 'release', 80, 90)
        view.pointClicked.emit.assert_not_called()
        self.assertEqual([call.args[0] for call in view._pan_by.call_args_list],
                         [QPoint(40, 10), QPoint(-40, -10), QPoint(0, 0)])

        view._pan_by.reset_mock()
        self.mouse(view, 'press', 80, 90)
        self.mouse(view, 'release', 120, 100)
        view.pointClicked.emit.assert_not_called()
        view._pan_by.assert_called_once_with(QPoint(40, 10))


class MojinRouteDialogTests(unittest.TestCase):
    def test_successful_floor_lookup_keeps_existing_banner_untouched(self):
        from macroflow.ui.qt import mojin_route_dialog as ui

        point = (8205.97, 8940.22, 746.85)
        dialog = SimpleNamespace(
            _looking_up=False, _closed=False, points=[], banner=Mock(),
            chart=Mock(unproject=Mock(return_value=point[:2])), _lookup=Mock(),
            _update_controls=Mock(), _refresh_points=Mock(),
        )
        with patch.object(ui, 'Thread'):
            ui.MojinRouteDialog._click_pixel(dialog, 120, 90)
        self.assertTrue(dialog._looking_up)
        dialog.banner.show_message.assert_not_called()
        ui.MojinRouteDialog._surface_resolved(dialog, (point,), '')
        self.assertEqual(dialog.points, [point])
        self.assertFalse(dialog._looking_up)
        dialog.banner.hide.assert_not_called()
        dialog._refresh_points.assert_called_once()

    def test_node_insertion_preserves_map_geometry_and_camera_through_lookup(self):
        code = textwrap.dedent('''
            from threading import Event
            from unittest.mock import patch
            from PySide6.QtCore import QEvent, QPointF, Qt
            from PySide6.QtGui import QMouseEvent, QResizeEvent
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import mojin_route_dialog as ui
            from macroflow.ui.qt.theme import apply_theme
            from tests.helpers.qt_events import wait_for_qt

            app = QApplication([])
            apply_theme(app)
            with patch.object(ui, 'load_mojin_route', return_value=None):
                dialog = ui.MojinRouteDialog()
            dialog.ensurePolished()
            view = dialog.map_view

            def settle_layout():
                old_view, old_viewport = view.size(), view.viewport().size()
                dialog.layout().invalidate()
                dialog.layout().setGeometry(dialog.rect())
                if view.size() != old_view:
                    QApplication.sendEvent(view, QResizeEvent(view.size(), old_view))
                if view.viewport().size() != old_viewport:
                    QApplication.sendEvent(view.viewport(), QResizeEvent(view.viewport().size(), old_viewport))

            settle_layout()
            for zoom in (1.0, 2.5):
                view.zoom = zoom
                view._fit()
                if zoom > 1:
                    view.centerOn(view.sceneRect().center() + QPointF(25, 20))
                    dialog.banner.show_message('上一条提示', 'warning', 60000)
                    settle_layout()
                    view.centerOn(view.sceneRect().center() + QPointF(25, 20))
                position = view.viewport().rect().center()
                pixel = view.mapToScene(position)
                xy = dialog.chart.unproject(pixel.toTuple())
                assert xy is not None
                point = (*xy, 0.0)
                before = view.viewportTransform(), view.geometry(), view.viewport().size()
                started, release = Event(), Event()

                def lookup(*_args):
                    started.set()
                    assert release.wait(5)
                    return (point,)

                with patch.object(ui, 'resolve_mojin_surface', side_effect=lookup):
                    try:
                        for kind, held in ((QEvent.MouseButtonPress, Qt.LeftButton),
                                           (QEvent.MouseButtonRelease, Qt.NoButton)):
                            event = QMouseEvent(kind, QPointF(position), QPointF(position),
                                                Qt.LeftButton, held, Qt.NoModifier)
                            if kind == QEvent.MouseButtonPress:
                                view.mousePressEvent(event)
                                assert not started.is_set()
                            else:
                                view.mouseReleaseEvent(event)
                        wait_for_qt(started.is_set)
                        settle_layout()
                        assert (view.viewportTransform(), view.geometry(), view.viewport().size()) == before
                        assert dialog.map_hint.text() == '正在确认所选位置的楼层…'
                    finally:
                        release.set()
                    wait_for_qt(lambda: not dialog._looking_up)
                    settle_layout()
                    assert (view.viewportTransform(), view.geometry(), view.viewport().size()) == before
                    assert len(dialog.points) == (1 if zoom == 1 else 2)
                    if zoom > 1:
                        assert not dialog.banner.isHidden() and dialog.banner.text() == '上一条提示'
            assert not dialog.isVisible()
            dialog.reject()
        ''')
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code],
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen'),
                                capture_output=True, text=True, encoding='utf-8', timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_map_draws_no_preset_marker(self):
        code = textwrap.dedent("""
            from PySide6.QtGui import QPixmap
            from PySide6.QtWidgets import QApplication, QGraphicsPixmapItem
            from macroflow.ui.qt.mojin_route_dialog import _MojinMapView, mojin_map

            app = QApplication([])
            view = _MojinMapView(mojin_map())
            view.image = QPixmap(*view.chart.size)
            view.redraw([])
            items = view.scene().items()
            assert len(items) == 1 and isinstance(items[0], QGraphicsPixmapItem), items
        """)
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                                capture_output=True, text=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plugin_page_no_longer_injects_the_mojin_script(self):
        """摸金战场是脚本，不再合成插件卡片，也不再有「路线编辑」按钮。"""
        different = plugins.PLUGINS_DIR / "user-copy.py"
        page = SimpleNamespace(
            external_layout=Mock(count=Mock(return_value=0)), _external_status={},
            _plugins=Mock(return_value=[ExternalPlugin(different, "其它插件", "")]),
            _run_external=Mock(), _reveal=Mock(),
        )
        with (patch.object(plugins, '_PluginRow', side_effect=lambda *_: Mock()) as rows,
              patch.object(plugins, 'standard_button') as buttons,
              patch.object(plugins, 'ghost_button')):
            plugins.PluginsPage._reload_external(page)
        self.assertEqual(rows.call_count, 1)
        self.assertNotIn('路线编辑', [call.args[0] for call in buttons.call_args_list])
        buttons.call_args_list[0].args[1]()
        self.assertEqual([call.args[0].path for call in page._run_external.call_args_list], [different])

    def test_route_editor_floor_choice_order_undo_and_cancel_without_showing(self):
        code = textwrap.dedent("""
            from unittest.mock import Mock, patch
            from PySide6.QtWidgets import QApplication
            from macroflow.ui.qt import mojin_route_dialog as ui

            app = QApplication([])
            ground = (8205.97, 8940.22, 746.85)
            end = (6090.91, 5549.29, 1325.97)
            with patch.object(ui, 'load_mojin_route', return_value=None):
                dialog = ui.MojinRouteDialog()
            assert dialog.points == []
            assert dialog.point_list.rowCount() == 0
            with patch.object(ui.QInputDialog, 'getItem', return_value=('2. Z 1325.97', True)) as choose:
                dialog._surface_resolved((ground, end), '')
            choose.assert_called_once()
            assert dialog.points == [end]
            dialog._surface_resolved((ground,), '')
            assert dialog.points == [end, ground]
            assert dialog.point_list.item(0, 1).text() == '途经点'
            assert dialog.point_list.item(1, 1).text() == '终点'
            dialog.undo_point()
            assert dialog.points == [end]
            assert not dialog.isVisible()
            with patch.object(ui, 'save_mojin_route', Mock()) as save:
                dialog.reject()
                save.assert_not_called()
                with patch.object(ui, 'load_mojin_route', return_value=(end,)):
                    saved = ui.MojinRouteDialog()
                saved.clear_points()
                saved.save_route()
                save.assert_called_once_with([])
        """)
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                                capture_output=True, text=True, encoding="utf-8", timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
