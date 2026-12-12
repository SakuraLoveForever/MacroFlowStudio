"""Draw source graphs, handpicked networks, and route previews on the minimap."""
from math import hypot

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QBitmap, QBrush, QColor, QPainterPath, QPen, QPolygonF, QRegion
from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsPathItem, QGraphicsSimpleTextItem, QGraphicsView

from .mojin_route_dialog import _MojinMapView
from .theme import PALETTE


_RIGHT_TERMINAL_RADIUS = 12  # Viewport pixels, independent of map zoom.


def map_face(image, chart):
    """A worker-safe predicate over a QImage copy; ignore padding beyond the chart."""
    width, height = chart.size
    pixels = image.copy(0, 0, width, height)

    def visible(x, y):
        ix, iy = round(x), round(y)
        return (0 <= ix < pixels.width() and 0 <= iy < pixels.height()
                and pixels.pixelColor(ix, iy).alpha() >= 128 and chart.unproject((x, y)) is not None)

    return visible


class NavigationActionMapView(_MojinMapView):
    terminalClicked = Signal(object)
    nodeSelected = Signal(object)
    redDoorClicked = Signal(str)
    redDoorPointClicked = Signal(float, float)
    segmentClicked = Signal(object, float, float)
    nodeDropped = Signal(object, float, float)
    nodeDraggingChanged = Signal(bool)

    def __init__(self):
        super().__init__(None, fill_frame=True)
        self.setMinimumHeight(300)
        self._plan_layer = self._source_layer = self._network_layer = self._red_door_layer = None
        self._planned_endpoint = self._route_preview = None
        self.face_contains = self._face_outline = None
        self._inserting_points = self._picking_start = self._marking_red_doors = False
        self._left_press = None
        self._left_pan_from = None
        self._right_press = None
        self._pressed_node = self._node_grab_offset = None
        self._pressed_red_door = None
        self._node_preview = self._drag_ring = None
        self._selected_node = self._selection_ring = None
        self._network_markers = {}
        self._network_edges = []
        self._network_segments = self._network_one_way = ()
        self._red_doors = ()

    def sizeHint(self):
        # Leave space for the insert toolbar in the action dialog's scroll viewport.
        size = super().sizeHint()
        size.setHeight(self.minimumHeight())
        return size

    def resizeEvent(self, event):
        if (self._inserting_points or self._picking_start) and not self.image.isNull():
            # Floor lookup feedback must not recenter the map during a pick.
            QGraphicsView.resizeEvent(self, event)
        else:
            super().resizeEvent(event)

    def set_chart(self, chart):
        self.set_selected_node(None)
        self.set_source_graph(None)
        self.set_network((), ())
        self.set_red_doors(())
        self._route_preview = None
        self.set_planned_route(())
        super().set_chart(chart)
        self.redraw(())
        self.face_contains = self._face_outline = None
        self._pan_from = self._right_press = None
        self._reset_left_gesture()

    def set_decoded_image(self, image):
        super().set_decoded_image(image)
        if self.chart is not None:
            self.face_contains = map_face(image, self.chart)
            width, height = self.chart.size
            self._face_outline = QPainterPath()
            if image.hasAlphaChannel():
                mask = image.copy(0, 0, width, height).createAlphaMask(Qt.ThresholdDither)
                self._face_outline.addRegion(QRegion(QBitmap.fromImage(mask)))
            else:
                self._face_outline.addRect(0, 0, width, height)
        self._update_map_cursor()

    def set_inserting_points(self, enabled):
        self._inserting_points = enabled
        self._reset_left_gesture()
        self.clear_node_move()

    def set_picking_start(self, enabled):
        self._picking_start = enabled
        self._right_press = None
        self._reset_left_gesture()

    def set_red_door_mode(self, enabled: bool) -> None:
        self._marking_red_doors = bool(enabled)
        self._reset_left_gesture()

    def set_red_doors(self, doors) -> None:
        self._red_doors = tuple(doors or ())
        if self._red_door_layer is not None:
            self.scene().removeItem(self._red_door_layer)
            self._red_door_layer = None
        if not self._red_doors or self.chart is None:
            return
        layer = self._red_door_layer = QGraphicsPathItem()
        layer.setZValue(4)
        self.scene().addItem(layer)
        diamond = QPainterPath()
        diamond.addPolygon(QPolygonF([QPointF(0, -7), QPointF(7, 0), QPointF(0, 7), QPointF(-7, 0), QPointF(0, -7)]))
        for idx, door in enumerate(self._red_doors, 1):
            pos = door.get('position') if isinstance(door, dict) else getattr(door, 'position', None)
            door_id = door.get('id') if isinstance(door, dict) else getattr(door, 'id', f'door-{idx}')
            if not pos or len(pos) < 2:
                continue
            px, py = self.chart.project(pos)
            marker = QGraphicsPathItem(diamond, layer)
            marker.setPen(QPen(QColor(PALETTE.danger), 2.0))
            marker.setBrush(QBrush(QColor('#3B1921')))
            marker.setPos(px, py)
            marker.setFlag(QGraphicsPathItem.ItemIgnoresTransformations)
            marker.setData(1, str(door_id))
            halo = QGraphicsEllipseItem(-11, -11, 22, 22, marker)
            halo.setPen(QPen(QColor(PALETTE.danger), 1.0, Qt.DashLine))
            halo.setBrush(QBrush(Qt.NoBrush))
            halo.setAcceptedMouseButtons(Qt.NoButton)
            caption = QGraphicsSimpleTextItem(f'红门#{idx}', marker)
            caption.setBrush(QBrush(QColor(PALETTE.danger)))
            font = caption.font()
            font.setPixelSize(10)
            caption.setFont(font)
            caption.setPos(9, -7)
            caption.setAcceptedMouseButtons(Qt.NoButton)

    def set_selected_node(self, point):
        self._selected_node = point
        if self._selection_ring is not None:
            self.scene().removeItem(self._selection_ring)
            self._selection_ring = None
        if (marker := self._network_markers.get(point)) is not None:
            self._selection_ring = self._draw_node(marker, 0, 0, 8,
                                                  QPen(QColor(PALETTE.accent), 2), QBrush(Qt.NoBrush))

    @property
    def dragging_node(self):
        return self._pressed_node is not None and self._node_preview is not None

    def _update_map_cursor(self):
        if self.image.isNull():
            self.viewport().unsetCursor()
        elif self._pan_from is not None or self._left_pan_from is not None or self.dragging_node:
            self.viewport().setCursor(Qt.ClosedHandCursor)
        else:
            self.viewport().setCursor(
                Qt.CrossCursor if (self._inserting_points or self._picking_start or self._marking_red_doors)
                else Qt.OpenHandCursor
            )

    def _reset_left_gesture(self, *, keep_node_preview=False):
        was_dragging = self.dragging_node
        self._left_press = self._left_pan_from = self._pressed_node = self._node_grab_offset = None
        self._pressed_red_door = None
        if was_dragging:
            if not keep_node_preview:
                self.clear_node_move()
            self.nodeDraggingChanged.emit(False)
        self._update_map_cursor()

    def clear_node_move(self):
        if self._node_preview is None:
            return
        point, _ = self._node_preview
        self._node_preview = None
        if self._drag_ring is not None:
            self.scene().removeItem(self._drag_ring)
            self._drag_ring = None
        if (marker := self._network_markers.get(point)) is not None:
            marker.setPos(*self.chart.project(point))
        self._draw_network_edges()

    def viewportEvent(self, event):
        if event.type() == QEvent.UngrabMouse:
            self._pan_from = self._right_press = None
            self._reset_left_gesture()
        return super().viewportEvent(event)

    def mousePressEvent(self, event):
        button = event.button()
        if button == Qt.RightButton:
            if not self.image.isNull() and not self._picking_start and self._left_press is None and self._pan_from is None:
                self._right_press = event.position().toPoint()
            event.accept()
            return
        self._right_press = None
        if button == Qt.LeftButton:
            if not self.image.isNull() and self._pan_from is None:
                self._left_press = event.position().toPoint()
                for item in self.items(self._left_press):
                    if self._red_door_layer is not None and item.parentItem() is self._red_door_layer and item.data(1):
                        self._pressed_red_door = str(item.data(1))
                        break
                if self._pressed_red_door is None and self._inserting_points and self._node_preview is None:
                    for item in self.items(self._left_press):
                        if (node := item.data(0)) is not None and self._network_markers.get(tuple(node)) is item:
                            self._pressed_node = tuple(node)
                            self._node_grab_offset = item.pos() - self.mapToScene(self._left_press)
                            break
                self._update_map_cursor()
            event.accept()
        elif button == Qt.MiddleButton and self._left_press is not None:
            event.accept()
        else:
            super().mousePressEvent(event)

    def _move_left_gesture(self, position):
        if self._pressed_node is not None:
            started = self.dragging_node
            if not started and (position - self._left_press).manhattanLength() < QApplication.startDragDistance():
                return
            point = self._pressed_node
            destination = self.mapToScene(position) + self._node_grab_offset
            self._node_preview = point, destination
            marker = self._network_markers[point]
            marker.setPos(destination)
            if not started:
                self._show_drag_ring(marker)
                self._draw_network_edges()
                self._update_map_cursor()
                self.nodeDraggingChanged.emit(True)
            return
        if self._left_pan_from is None:
            if (position - self._left_press).manhattanLength() < QApplication.startDragDistance():
                return
            self._left_pan_from = self._left_press
            self._update_map_cursor()
        self._pan_by(position - self._left_pan_from)
        self._left_pan_from = position

    def mouseMoveEvent(self, event):
        if self._right_press is not None:
            if (event.position().toPoint() - self._right_press).manhattanLength() >= QApplication.startDragDistance():
                self._right_press = None
            event.accept()
            return
        if self._left_press is not None:
            if event.buttons() & Qt.LeftButton:
                self._move_left_gesture(event.position().toPoint())
                event.accept()
                return
            self._reset_left_gesture()
        super().mouseMoveEvent(event)

    def _emit_terminal_at(self, position, layer, *, radius=0):
        if layer is None or not layer.isVisible():
            return
        area = QRect(position.x() - radius, position.y() - radius, 2 * radius + 1, 2 * radius + 1)
        items = self.items(area) if radius else self.items(position)
        nearest, best = None, radius * radius + 1
        for item in items:
            if item.parentItem() is not layer or (key := item.data(0)) is None:
                continue
            if not radius:
                nearest = key
                break
            delta = self.mapFromScene(item.scenePos()) - position
            distance = QPoint.dotProduct(delta, delta)
            if distance < best:
                nearest, best = key, distance
        if nearest is not None:
            self.terminalClicked.emit(nearest if type(nearest) is int else tuple(nearest))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.RightButton:
            press, self._right_press = self._right_press, None
            position = event.position().toPoint()
            event.accept()
            if (press is not None and self.viewport().rect().contains(position)
                    and (position - press).manhattanLength() < QApplication.startDragDistance()):
                layer = self._source_layer
                if layer is None or not layer.isVisible():
                    layer = self._network_layer
                self._emit_terminal_at(position, layer, radius=_RIGHT_TERMINAL_RADIUS)
            return
        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            self._update_map_cursor()
            return
        position = event.position().toPoint()
        click, drop, selected, door_id = False, None, None, None
        if self._left_press is not None:
            self._move_left_gesture(position)
            if self.viewport().rect().contains(position):
                if self.dragging_node:
                    drop = self._node_preview
                elif self._pressed_red_door is not None and self._left_pan_from is None:
                    door_id = self._pressed_red_door
                else:
                    selected = self._pressed_node
                    click = self._left_pan_from is None and self._pressed_node is None
        self._reset_left_gesture(keep_node_preview=drop is not None)
        event.accept()
        if door_id is not None:
            self.redDoorClicked.emit(door_id)
        elif drop is not None:
            node, destination = drop
            self.nodeDropped.emit(node, destination.x(), destination.y())
        elif selected is not None:
            self.nodeSelected.emit(selected)
        elif click:
            if self._marking_red_doors:
                point = self.mapToScene(position)
                self.redDoorPointClicked.emit(point.x(), point.y())
            elif self._inserting_points and (segment := self._segment_at(position)) is not None:
                point = self.mapToScene(position)
                self.segmentClicked.emit(segment, point.x(), point.y())
            elif self._inserting_points or self._picking_start:
                point = self.mapToScene(position)
                self.pointClicked.emit(point.x(), point.y())
            else:
                layer = self._source_layer
                self._emit_terminal_at(position, layer)

    def _segment_at(self, position):
        nearest, best = None, 8 ** 2
        for segment in self._network_segments:
            a, b = (QPointF(self.mapFromScene(QPointF(*self.chart.project(point)))) for point in segment)
            direction = b - a
            length_squared = QPointF.dotProduct(direction, direction)
            if not length_squared:
                continue
            t = max(0., min(1., QPointF.dotProduct(QPointF(position) - a, direction) / length_squared))
            delta = QPointF(position) - (a + direction * t)
            distance = QPointF.dotProduct(delta, delta)
            if distance < best:
                nearest, best = segment, distance
        return nearest

    def set_route_preview(self, target, *, engage_distance):
        self._route_preview = target, engage_distance
        self._redraw_route_preview()

    def _redraw_route_preview(self):
        if self._route_preview is None:
            return
        target, distance = self._route_preview
        self.redraw([target] if target is not None else [], engage_distance=distance, mark_points=False)
        if target is not None and self._planned_endpoint != tuple(target) and not self.image.isNull():
            marker = self._draw_node(None, *self.chart.project(target), 5,
                                     QPen(QColor(PALETTE.accent), 2), QBrush(QColor('#192124')))
            marker.setZValue(3)
            self.scene().addItem(marker)
            self._route_items.append(marker)

    def set_source_visible(self, visible):
        if self._source_layer is not None:
            self._source_layer.setVisible(visible)

    def set_source_graph(self, graph):
        if self._source_layer is not None:
            self.scene().removeItem(self._source_layer)
            self._source_layer = None
        if graph is None or self.chart is None:
            return
        nodes, edges = graph
        pixels = {node: self.chart.project(point) for node, point in nodes.items()}
        pixels = {node: pixel for node, pixel in pixels.items() if self.chart.unproject(pixel) is not None}
        if not pixels:
            return

        layer = self._source_layer = QGraphicsPathItem()
        layer.setZValue(1)  # Above the map, below the planned route.
        self.scene().addItem(layer)
        lines = QPainterPath(), QPainterPath()
        arrows = QPainterPath()
        for edge in edges:
            a, b = pixels.get(edge['a']), pixels.get(edge['b'])
            if a is None or b is None:
                continue
            path = lines[bool(edge['act'])]
            path.moveTo(*a)
            path.lineTo(*b)
            if edge['dir'] == 1:
                self._add_arrow(arrows, a, b)

        dark, edge_color, node_color = QColor('#192124'), QColor('#61B4C3'), QColor('#84E6F3')
        for style, path in zip((Qt.SolidLine, Qt.DashLine), lines, strict=True):
            if path.isEmpty():
                continue
            strokes = ((dark, 3), (edge_color, 1.5)) if style == Qt.SolidLine else ((edge_color, 1.5),)
            for color, width in strokes:
                self._draw_line(layer, path, color, width, style)
        if not arrows.isEmpty():
            item = QGraphicsPathItem(arrows, layer)
            item.setPen(QPen(Qt.NoPen))
            item.setBrush(QBrush(node_color))
            item.setAcceptedMouseButtons(Qt.NoButton)
        for node, (x, y) in pixels.items():
            marker = self._draw_node(layer, x, y, 3.5, QPen(dark, 2), QBrush(node_color))
            marker.setData(0, node)

    def set_network(self, nodes, segments, *, one_way=()):
        pixels = {tuple(point): self.chart.project(point) for point in nodes} if self.face_contains is not None else {}
        visible = {point: pixel for point, pixel in pixels.items() if self.face_contains(*pixel)}
        if self._pressed_node is not None and self._pressed_node not in visible:
            self._reset_left_gesture()
        if self._node_preview is not None and self._node_preview[0] not in visible:
            self.clear_node_move()
        if self._network_layer is not None:
            self.scene().removeItem(self._network_layer)
            self._network_layer = None
        self._selection_ring = None
        self._network_markers.clear()
        self._network_edges.clear()
        self._drag_ring = None
        self._network_segments, self._network_one_way = tuple(segments), tuple(one_way)
        if not visible:
            return
        layer = self._network_layer = QGraphicsPathItem(self._face_outline)
        layer.setPen(QPen(Qt.NoPen))
        layer.setFlag(QGraphicsPathItem.ItemClipsChildrenToShape)
        layer.setZValue(1)
        self.scene().addItem(layer)
        self._draw_network_edges()
        pen, brush = QPen(QColor('#192124'), 2), QBrush(QColor('#84E6F3'))
        for point, (x, y) in visible.items():
            marker = self._network_markers[point] = self._draw_node(layer, x, y, 3.5, pen, brush)
            marker.setData(0, point)
            marker.setZValue(1)
            if self._node_preview is not None and self._node_preview[0] == point:
                marker.setPos(self._node_preview[1])
                self._show_drag_ring(marker)

        self.set_selected_node(self._selected_node)

    def _show_drag_ring(self, marker):
        self._drag_ring = self._draw_node(marker, 0, 0, 8, QPen(QColor(PALETTE.accent), 2), QBrush(Qt.NoBrush))

    def _draw_network_edges(self):
        for item in self._network_edges:
            self.scene().removeItem(item)
        self._network_edges.clear()
        if (layer := self._network_layer) is None:
            return
        moving = self._node_preview[0] if self._node_preview is not None else None
        line = QPainterPath()
        drawn = set()
        for start, end in self._network_segments:
            if moving in (start, end):
                continue
            a, b = self.chart.project(start), self.chart.project(end)
            key = min((a, b), (b, a))
            if key in drawn:
                continue
            drawn.add(key)
            line.moveTo(*a)
            line.lineTo(*b)
        if not line.isEmpty():
            for color, width in (('#192124', 3), ('#61B4C3', 1.5)):
                self._network_edges.append(self._draw_line(layer, line, QColor(color), width))
        arrows = QPainterPath()
        for start, end in self._network_one_way:
            if moving not in (start, end):
                self._add_arrow(arrows, self.chart.project(start), self.chart.project(end))
        if not arrows.isEmpty():
            item = QGraphicsPathItem(arrows, layer)
            item.setPen(QPen(Qt.NoPen))
            item.setBrush(QBrush(QColor('#84E6F3')))
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._network_edges.append(item)

    @staticmethod
    def _add_arrow(path, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        if not (length := hypot(dx, dy)):
            return
        ux, uy = dx / length, dy / length
        size = min(8.0, length / 2)
        tx, ty = (a[0] + b[0]) / 2 + .375 * size * ux, (a[1] + b[1]) / 2 + .375 * size * uy
        bx, by = tx - size * ux, ty - size * uy
        half = size / 2
        path.moveTo(tx, ty)
        path.lineTo(bx - half * uy, by + half * ux)
        path.lineTo(bx + half * uy, by - half * ux)
        path.closeSubpath()

    @staticmethod
    def _draw_line(layer, path, color, width, style=Qt.SolidLine):
        line = QGraphicsPathItem(path, layer)
        pen = QPen(color, width, style, Qt.RoundCap, Qt.RoundJoin)
        pen.setCosmetic(True)
        line.setPen(pen)
        line.setAcceptedMouseButtons(Qt.NoButton)
        return line

    @staticmethod
    def _draw_node(layer, x, y, radius, pen, brush):
        marker = QGraphicsEllipseItem(-radius, -radius, 2 * radius, 2 * radius, layer)
        marker.setPen(pen)
        marker.setBrush(brush)
        marker.setPos(x, y)
        marker.setFlag(QGraphicsEllipseItem.ItemIgnoresTransformations)
        marker.setAcceptedMouseButtons(Qt.NoButton)
        return marker

    def set_planned_route(self, points):
        if self._plan_layer is not None:
            self.scene().removeItem(self._plan_layer)
            self._plan_layer = None
        previous_endpoint = self._planned_endpoint
        self._planned_endpoint = None
        if points and self.chart is not None:
            pixels = [self.chart.project(point) for point in points]
            if all(self.chart.unproject(pixel) is not None for pixel in pixels):
                self._planned_endpoint = tuple(points[-1])
                self._draw_planned_route(pixels)
        if self._planned_endpoint != previous_endpoint:
            self._redraw_route_preview()

    def _draw_planned_route(self, pixels):
        layer = self._plan_layer = QGraphicsPathItem()
        layer.setZValue(3)  # Keep the plan legible above the combat radius.
        self.scene().addItem(layer)
        accent, dark = QColor('#C084FC'), QColor('#192124')
        path = QPainterPath()
        path.moveTo(*pixels[0])
        for pixel in pixels[1:]:
            path.lineTo(*pixel)
        for color, width in ((dark, 6), (accent, 3)):
            self._draw_line(layer, path, color, width, Qt.DashLine)
        arrows = QPainterPath()
        for a, b in zip(pixels, pixels[1:]):
            self._add_arrow(arrows, a, b)
        arrow_item = self._draw_line(layer, arrows, accent, 1)
        arrow_item.setBrush(QBrush(accent))
        self._draw_node(layer, *pixels[0], 9, QPen(accent, 2), QBrush(Qt.NoBrush))
        for index, (x, y) in enumerate(pixels):
            endpoint = index in (0, len(pixels) - 1)
            self._draw_node(layer, x, y, 5 if endpoint else 3,
                            QPen(accent, 2 if endpoint else 1), QBrush(accent if index == 0 else dark))
