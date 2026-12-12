"""The internal Mojin plugin’s offline route editor."""
from threading import Thread
from math import hypot

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QGraphicsScene, QGraphicsView, QGridLayout, QHBoxLayout,
    QHeaderView, QInputDialog, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from macroflow.execution.mojin_route import (
    MAX_ROUTE_POINTS, load_mojin_route, mojin_map, read_mojin_map_image,
    resolve_mojin_surface, save_mojin_route,
)
from macroflow.execution.ssjj_navigation import rounded_point, valid_navigation_distance

from .mojin_entry import MOJIN_LABEL
from .theme import PALETTE
from .widgets import Card, NoticeBanner, primary_button, standard_button
from .widgets.common import muted


class _MojinMapView(QGraphicsView):
    pointClicked = Signal(float, float)

    def __init__(self, chart, parent=None, *, fill_frame=False):
        super().__init__(parent)
        self.chart = chart
        self.fill_frame = fill_frame
        self.image = QPixmap()
        self._fit_bounds = None
        self.zoom = 1.0
        self._pan_from = None
        self._point_press = self._point_pan_from = None
        self.empty_message = "小地图不可用"
        self._route_items = []
        self.setScene(QGraphicsScene(self))
        self.setSceneRect(0, 0, *(chart.size if chart is not None else (550, 550)))
        self.setAccessibleName("摸金战场小地图")
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(PALETTE.sidebar))
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if fill_frame:
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def set_chart(self, chart):
        self._reset_point_gesture()
        self.chart = chart
        self.image = QPixmap()
        self._fit_bounds = None
        self.zoom = 1.0
        self.setSceneRect(0, 0, *(chart.size if chart is not None else (550, 550)))
        self._fit()

    def sizeHint(self):
        return QSize(444, 444)

    def minimumSizeHint(self):
        return QSize(160, 160)

    def set_image(self, data):
        self.set_decoded_image(QImage.fromData(data))

    def set_decoded_image(self, image):
        width, height = self.chart.size
        if image.isNull() or image.width() < width or image.height() < height:
            raise ValueError("无法读取小地图图像。")
        self.image = QPixmap.fromImage(image.copy(0, 0, width, height))
        self._fit_bounds = None
        if self.fill_frame and self.image.hasAlphaChannel():
            content = QRegion(self.image.mask()).boundingRect()
            if not content.isEmpty():
                self._fit_bounds = QRectF(content)
        self._fit()

    def redraw(self, points, *, engage_distance=None, mark_terminal=True, mark_points=True):
        scene = self.scene()
        for item in self._route_items:
            scene.removeItem(item)
        self._route_items.clear()

        def add(item, layer=2):
            item.setZValue(layer)
            self._route_items.append(item)
            return item

        if self.image.isNull() or self.chart is None:
            label = add(scene.addSimpleText(self.empty_message))
            label.setBrush(QColor(PALETTE.muted))
            if self.fill_frame:
                label.setPos(self.sceneRect().center() - label.boundingRect().center())
            return
        add(scene.addPixmap(self.image), 0)
        pixels = [self.chart.project(point) for point in points]
        preview = bool(pixels) and valid_navigation_distance(engage_distance)
        if preview:
            x, y = pixels[-1]
            width, height = self.chart.size
            left, right, top, bottom = self.chart.margins
            scale_x = (width - left - right) / (self.chart.world_max[0] - self.chart.world_min[0])
            scale_y = (height - top - bottom) / (self.chart.world_max[1] - self.chart.world_min[1])
            covering_radius = max(hypot((px - x) / scale_x, (py - y) / scale_y)
                                  for px in (0, width) for py in (0, height))
            covers_scene = engage_distance >= covering_radius
            rx = 0 if covers_scene else engage_distance * scale_x
            ry = 0 if covers_scene else engage_distance * scale_y
            fill = QColor(PALETTE.accent)
            fill.setAlpha(32)
            # Qt's zero-width cosmetic pen avoids stroker overflow for large radii.
            pen = QPen(QColor(PALETTE.accent), 0)
            pen.setCosmetic(True)
            if covers_scene:
                # This is the exact intersection with the scene. The circle's
                # boundary lies outside it, so no replacement border is drawn.
                add(scene.addRect(QRectF(0, 0, width, height), QPen(Qt.NoPen), QBrush(fill)))
            else:
                add(scene.addEllipse(QRectF(x - rx, y - ry, rx * 2, ry * 2), pen, QBrush(fill)))
            caption = add(scene.addSimpleText(f"停路接战半径 {engage_distance:g}\n选点预览"))
            caption.setBrush(QColor(PALETTE.accent))
            bounds = caption.boundingRect()
            caption_x = x + max(rx, 12) + 16
            if caption_x + bounds.width() > width:
                caption_x = x - max(rx, 12) - 16 - bounds.width()
            if caption_x < 0:
                caption_x = x + 16 if x + 16 + bounds.width() <= width else x - 16 - bounds.width()
            caption.setPos(caption_x, max(0, min(y - bounds.height() / 2, height - bounds.height())))
        if len(pixels) > 1:
            path = QPainterPath()
            path.moveTo(*pixels[0])
            for pixel in pixels[1:]:
                path.lineTo(*pixel)
            add(scene.addPath(path, QPen(QColor(PALETTE.accent), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)))
        if not mark_points:
            return
        for index, (x, y) in enumerate(pixels, 1):
            terminal = mark_terminal and index == len(pixels)
            color = QColor(PALETTE.warning if terminal else PALETTE.accent)
            add(scene.addEllipse(QRectF(x - 12, y - 12, 24, 24), QPen(color, 2), QBrush(QColor(PALETTE.sidebar))))
            label = add(scene.addSimpleText(str(index)))
            label.setBrush(color)
            bounds = label.boundingRect()
            label.setPos(x - bounds.width() / 2, y - bounds.height() / 2)
            if terminal:
                role = add(scene.addSimpleText("终点"))
                role.setBrush(color)
                role.setPos(min(x + 16, self.chart.size[0] - role.boundingRect().width()),
                            y + 20 if preview else y - 11)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        self.resetTransform()
        viewport = self.viewport().rect()
        if not self.fill_frame or self.chart is None or viewport.isEmpty():
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
            self.scale(self.zoom, self.zoom)
            return

        world = QRectF(0, 0, *self.chart.size)
        bounds = self._fit_bounds or world
        horizontal = (viewport.width() - 2) / bounds.width()
        vertical = (viewport.height() - 2) / bounds.height()
        # Contain the complete map at its original aspect ratio; never crop to fill.
        scale = min(horizontal, vertical) * self.zoom
        self.scale(scale, scale)
        # Include the full centered viewport so transparent atlas padding does not shift the map.
        frame = QRectF(0, 0, viewport.width() / scale, viewport.height() / scale)
        frame.moveCenter(bounds.center())
        self.setSceneRect(world.united(frame))
        self.centerOn(bounds.center())

    def wheelEvent(self, event):
        if not self.image.isNull() and (delta := event.angleDelta().y()):
            zoom = min(5.0, max(1.0, self.zoom * 1.25 ** (delta / 120)))
            self.scale(zoom / self.zoom, zoom / self.zoom)
            self.zoom = zoom
        event.accept()

    def mousePressEvent(self, event):
        if self.fill_frame and event.button() == Qt.MiddleButton and not self.image.isNull():
            self._pan_from = event.position().toPoint()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton and not self.image.isNull():
            self._point_press = event.position().toPoint()
            event.accept()
        else:
            super().mousePressEvent(event)

    def _move_point_gesture(self, position):
        if self._point_pan_from is None:
            if (position - self._point_press).manhattanLength() < QApplication.startDragDistance():
                return
            self._point_pan_from = self._point_press
            self.viewport().setCursor(Qt.ClosedHandCursor)
        self._pan_by(position - self._point_pan_from)
        self._point_pan_from = position

    def _reset_point_gesture(self):
        if self._point_pan_from is not None:
            self.viewport().unsetCursor()
        self._point_press = self._point_pan_from = None

    def viewportEvent(self, event):
        if event.type() == QEvent.UngrabMouse:
            self._pan_from = None
            self._reset_point_gesture()
        return super().viewportEvent(event)

    def mouseMoveEvent(self, event):
        if self._point_press is not None:
            if event.buttons() & Qt.LeftButton:
                self._move_point_gesture(event.position().toPoint())
            else:
                self._reset_point_gesture()
            event.accept()
            return
        if self._pan_from is None:
            super().mouseMoveEvent(event)
            return
        position = event.position().toPoint()
        self._pan_by(position - self._pan_from)
        self._pan_from = position
        event.accept()

    def _pan_by(self, delta):
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        horizontal.setValue(horizontal.value() - delta.x())
        vertical.setValue(vertical.value() - delta.y())

    def mouseReleaseEvent(self, event):
        if self._point_press is not None and event.button() == Qt.LeftButton:
            position = event.position().toPoint()
            self._move_point_gesture(position)
            clicked = self._point_pan_from is None and self.viewport().rect().contains(position)
            self._reset_point_gesture()
            event.accept()
            if clicked:
                point = self.mapToScene(position)
                self.pointClicked.emit(point.x(), point.y())
            return
        if self._pan_from is not None and event.button() == Qt.MiddleButton:
            self._pan_from = None
            self.viewport().unsetCursor()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class _SurfaceLookup(QObject):
    resolved = Signal(object, str)


class MojinRouteDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(MOJIN_LABEL)
        self.chart = mojin_map()
        self.points = []
        self._looking_up = False
        self._closed = False
        self._lookup = _SurfaceLookup()
        screen = self.screen().availableGeometry().size()
        self.resize(QSize(816, 568).boundedTo(screen - QSize(24, 48)))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("路线编辑")
        title.setObjectName("CardTitle")
        top.addWidget(title)
        self.map_hint = muted("左键按顺序加点 · 滚轮缩放")
        top.addWidget(self.map_hint, 1)
        layout.addLayout(top)
        self.banner = NoticeBanner(self)
        layout.addWidget(self.banner)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.map_view = _MojinMapView(self.chart, self)
        body.addWidget(self.map_view, 4)
        sidebar = QVBoxLayout()
        sidebar.setSpacing(8)
        sidebar.addWidget(self._make_point_card(), 1)
        sidebar.addWidget(self._make_combat_card())
        body.addLayout(sidebar, 3)
        layout.addLayout(body, 1)

        footer = QHBoxLayout()
        footer.addWidget(muted("保存的路线供插件、脚本和工作流使用"), 1)
        footer.addWidget(standard_button("取消", self.reject))
        self.save_button = primary_button("保存路线", self.save_route)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

        self.map_view.pointClicked.connect(self._click_pixel)
        self._lookup.resolved.connect(self._surface_resolved)
        try:
            self.map_view.set_image(read_mojin_map_image(self.chart))
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"地图资源不可用：{exc}", "error")
        try:
            self.points = list(load_mojin_route() or ())
        except (OSError, ValueError) as exc:
            self.banner.show_message(str(exc), "error")
        self._refresh_points()

    def _make_point_card(self):
        card = Card("路线点")
        self.point_count = muted("")
        card.add_header_action(self.point_count)
        self.point_list = QTableWidget(0, 3)
        self.point_list.setHorizontalHeaderLabels(("顺序", "用途", "楼层"))
        self.point_list.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for index in (0, 2):
            self.point_list.horizontalHeader().setSectionResizeMode(index, QHeaderView.ResizeToContents)
        self.point_list.verticalHeader().hide()
        self.point_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.point_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.point_list.setSelectionMode(QAbstractItemView.NoSelection)
        card.add(self.point_list, 1)
        row = QHBoxLayout()
        self.undo_button = standard_button("撤销最后一点", self.undo_point)
        self.clear_button = standard_button("清空", self.clear_points)
        row.addWidget(self.undo_button)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        card.add(row)
        return card

    def _make_combat_card(self):
        card = Card("终点战斗")
        detail = QGridLayout()
        detail.setHorizontalSpacing(18)
        detail.setVerticalSpacing(6)
        for row, (title, value) in enumerate((
            ("目标", "先小怪，后 Boss"),
            ("瞄准", "默认瞄准脚部"),
            ("开火", "瞄准目标后按住左键"),
            ("后台升级", "暂无免开面板入口"),
        )):
            detail.addWidget(muted(title), row, 0)
            label = QLabel(value)
            label.setWordWrap(True)
            if row == 3:
                label.setStyleSheet(f"color:{PALETTE.warning}")
            detail.addWidget(label, row, 1)
        card.add(detail)
        priority = QLabel("攻击力升满 → 生命升满 → 移速")
        priority.setWordWrap(True)
        card.add(priority)
        return card

    def _refresh_points(self):
        self.map_view.redraw(self.points)
        self.point_count.setText(f"{len(self.points)} 个点")
        self.point_list.setRowCount(len(self.points))
        for index, point in enumerate(self.points):
            terminal = index == len(self.points) - 1
            for column, value in enumerate((str(index + 1), "终点" if terminal else "途经点", f"Z {point[2]:.2f}")):
                item = QTableWidgetItem(value)
                item.setToolTip(f"X {point[0]:.2f} · Y {point[1]:.2f} · Z {point[2]:.2f}")
                if terminal:
                    item.setForeground(QColor(PALETTE.warning))
                    item.setBackground(QColor(PALETTE.selection))
                self.point_list.setItem(index, column, item)
        self._update_controls()

    def _update_controls(self):
        self.map_hint.setText("正在确认所选位置的楼层…" if self._looking_up else "左键按顺序加点 · 滚轮缩放")
        editable = bool(self.points) and not self._looking_up
        self.undo_button.setEnabled(editable)
        self.clear_button.setEnabled(editable)
        self.save_button.setEnabled(not self._looking_up)

    def _click_pixel(self, x, y):
        if self._looking_up or self._closed:
            return
        if len(self.points) >= MAX_ROUTE_POINTS:
            self.banner.show_message(f"路线已达到 {MAX_ROUTE_POINTS} 个点。", "warning")
            return
        xy = self.chart.unproject((x, y))
        if xy is None:
            return
        self._looking_up = True
        self._update_controls()

        response = self._lookup

        def lookup():
            try:
                points = resolve_mojin_surface(xy)
            except (OSError, RuntimeError, ValueError) as exc:
                response.resolved.emit((), str(exc))
            else:
                response.resolved.emit(points, "")

        Thread(target=lookup, name="mojin-route-point", daemon=True).start()

    @Slot(object, str)
    def _surface_resolved(self, points, error):
        self._looking_up = False
        self._update_controls()
        if self._closed:
            return
        if error or not points:
            self.banner.show_message(error or "此处没有可站立的位置。", "warning")
            return
        index = 0
        if len(points) > 1:
            labels = [f"{index}. Z {point[2]:.2f}" for index, point in enumerate(points, 1)]
            choice, ok = QInputDialog.getItem(self, "选择楼层", "该位置有多个可站立的楼层", labels, 0, False)
            if not ok:
                return
            index = labels.index(choice)
        selected = rounded_point(points[index])
        if self.points and selected == self.points[-1]:
            self.banner.show_message("这个位置已经是最后一个点。", "warning")
            return
        self.points.append(selected)
        self._refresh_points()

    def undo_point(self):
        if self.points:
            self.points.pop()
            self._refresh_points()

    def clear_points(self):
        self.points.clear()
        self._refresh_points()

    def done(self, result):
        self._closed = True
        super().done(result)

    def save_route(self):
        if self._looking_up or self._closed:
            return
        try:
            save_mojin_route(self.points)
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"保存路线失败：{exc}", "error")
            return
        self.accept()
