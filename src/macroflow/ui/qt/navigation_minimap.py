"""Read-only graphical route canvas, with no window or execution ownership."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath
from PySide6.QtWidgets import QGraphicsItem, QGraphicsView, QSizePolicy, QVBoxLayout, QWidget

from macroflow.execution.navigation_minimap import navigation_snapshot
from .battle_map_dialog import _BattleMapView
from .ssjj_rift_map_view import PLAN, _pen
from .theme import PALETTE


AMBER = '#FFC570'
VISITED = '#EDF4FC'
GATE = '#FF9BA8'


def _cosmetic_pen(color, width, *, dashed=False):
    pen = _pen(color, width, dashed=dashed)
    pen.setCosmetic(True)
    return pen


class _NavigationMapView(_BattleMapView):
    def __init__(self):
        super().__init__()
        self.setAccessibleName('自动寻路小地图')
        self.setMinimumSize(0, 0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.setFocusPolicy(Qt.NoFocus)
        self.setInteractive(False)
        self.setDragMode(QGraphicsView.NoDrag)
        self._interactive = False
        self._placeholder.hide()
        self._background.setOpacity(.54)
        self._plan_item.setPen(_cosmetic_pen(PLAN, 2.5))
        self._crossing_item.setPen(_cosmetic_pen(AMBER, 2.5, dashed=True))
        self._visited = self.scene().addPath(QPainterPath(), _cosmetic_pen(VISITED, 2))
        self._nodes = self.scene().addPath(QPainterPath(), _cosmetic_pen(PLAN, 1.5),
                                          QBrush(QColor('#15202B')))
        self._next = self.scene().addEllipse(-5, -5, 10, 10, _pen(AMBER, 2),
                                            QBrush(QColor('#15202B')))
        diamond = QPainterPath()
        diamond.moveTo(0, -6)
        diamond.lineTo(6, 0)
        diamond.lineTo(0, 6)
        diamond.lineTo(-6, 0)
        diamond.closeSubpath()
        self._exit_path = diamond
        self._exit_item.setBrush(QColor(PLAN))
        for item in (self._next, self._exit_item, self._player_item):
            item.setFlag(QGraphicsItem.ItemIgnoresTransformations)
        for level, item in enumerate((self._visited, self._plan_item, self._crossing_item, self._nodes,
                                      self._next, self._exit_item, self._player_item), start=1):
            item.setZValue(level)
        self._crop_key = self._node_key = self._annotation_key = None
        self._annotations = []

    def _set_map_content(self, *args, **kwargs):
        super()._set_map_content(*args, **kwargs)
        # The shared battle-map base owns a text placeholder. Never expose it here.
        self._placeholder.hide()

    def _render_route(self, frame):
        index = frame.next_index
        planned = frame.planned_points or frame.points
        self.render_snapshot(dict(map_id=frame.map_id, plan=planned,
                                  exit=planned[-1], position=frame.position, yaw=frame.yaw,
                                  crossing=frame.leg), bounds=(*planned, frame.position))
        if not self.calibrated:
            self._clear_annotations()
            return
        self._exit_item.setPen(_pen('#15202B', 1))
        chart = self.map_data
        pose = chart.project(frame.position)
        crop_key = (chart, planned)
        if crop_key != self._crop_key or not self.sceneRect().contains(*pose):
            coordinates = [*map(chart.project, planned), pose]
            x, y = zip(*coordinates)
            width = max(max(x) - min(x) + 32, chart.size[0] * .36)
            height = max(max(y) - min(y) + 32, chart.size[1] * .36)
            self.setSceneRect(QRectF((max(x) + min(x) - width) / 2,
                                     (max(y) + min(y) - height) / 2, width, height))
            self._fit()
            self._crop_key = crop_key
        self._draw_segments(self._visited, frame.trail)
        self._mark(self._next, frame.points[index])
        scale = self.transform().m11()
        node_key = (crop_key, index, scale)
        if node_key != self._node_key:
            radius = 2.7 / scale
            nodes = QPainterPath()
            for point in planned[:-1]:
                x, y = chart.project(point)
                nodes.addEllipse(QRectF(x - radius, y - radius, 2 * radius, 2 * radius))
            self._nodes.setPath(nodes)
            self._node_key = node_key
        self._render_annotations(frame)

    def _clear_annotations(self):
        for item in self._annotations:
            self.scene().removeItem(item)
        self._annotations.clear()
        self._annotation_key = None

    def _render_annotations(self, frame):
        key = (self.map_data, frame.gates, frame.engagements)
        if key == self._annotation_key:
            return
        self._clear_annotations()
        for kind, records in (('gate', frame.gates), ('encounter', frame.engagements)):
            for record in records:
                gate = kind == 'gate'
                shape = QPainterPath()
                if gate:
                    shape.moveTo(0, -6)
                    shape.lineTo(6, 0)
                    shape.lineTo(0, 6)
                    shape.lineTo(-6, 0)
                    shape.closeSubpath()
                else:
                    shape.addEllipse(QRectF(-5, -5, 10, 10))
                color = GATE if gate else AMBER
                state = getattr(record, 'state', 'unknown')
                cleared = gate and (record.cleared or state == 'broken')
                if cleared:
                    color = PALETTE.success
                elif gate and state == 'inactive':
                    color = PALETTE.warning
                marker = self.scene().addPath(shape, _pen('#15202B', 1), QBrush(QColor(color)))
                marker.setFlag(QGraphicsItem.ItemIgnoresTransformations)
                marker.setPos(*self.map_data.project(record.position))
                marker.setZValue(12)
                if cleared:
                    marker.setOpacity(.55)
                self._annotations.append(marker)
        self._annotation_key = key

    def clear_route(self):
        self.render_snapshot(dict(map_id=None))
        self._crop_key = self._node_key = None
        self._clear_annotations()
        for item in (self._visited, self._nodes, self._next):
            item.hide()

    def render_route(self, frame):
        self._render_route(frame)
        for item in (self._visited, self._nodes, self._next):
            item.setVisible(self.calibrated)


class NavigationMinimapPanel(QWidget):
    """Map only. The owning overlay decides placement and visibility."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName('实时寻路小地图')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._map = _NavigationMapView()
        layout.addWidget(self._map)
        self._frame = None

    def render(self, frame):
        if (frame is None or not frame.points or frame.position is None
                or frame.next_index is None or not 0 <= frame.next_index < len(frame.points)):
            self._frame = None
            self._map.clear_route()
            return False
        if frame is self._frame or (frame.phase == 'paused' and self._frame is not None):
            return self._map.calibrated
        self._map.render_route(frame)
        self._frame = frame if self._map.calibrated else None
        return self._map.calibrated

    def refresh(self):
        return self.render(navigation_snapshot())
