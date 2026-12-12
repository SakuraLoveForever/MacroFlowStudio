"""Read-only small maps for the Rift stage preview and current battle."""
from math import atan2, cos, degrees, radians, sin
import time

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
    QSizePolicy, QVBoxLayout, QWidget,
)

from macroflow.execution.ssjj_rift_catalog import CHAPTERS, STAGES
from macroflow.execution.ssjj_rift_maps import load_rift_map
from .theme import PALETTE
from .widgets import Card, muted, standard_button
from .widgets.common import hbox
from .widgets.dialog import fit_dialog, prepare_dialog


PLAN = '#59DCFB'
TRAIL = '#FFAF67'
CROSSING = '#EBCB74'
REFERENCE = '#B9CEE0'
_STALE_SECONDS = 2
_LIVE_MAP_SIZE = 320
_STAGES_BY_MAP = {stage.map_id: stage for stage in STAGES}
_REFERENCE_NAMES = {
    'plan': '离线参考路线',
    'archive': '旧图参考路线',
    'blocked': '仅地图与已知标记',
    'missing': '仅地图',
}


def _pen(color, width, *, dashed=False):
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    if dashed:
        pen.setStyle(Qt.DashLine)
    return pen


def _single_line(label):
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(False)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def _heading(text):
    label = QLabel(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class RiftMapView(QGraphicsView):
    zoomChanged = Signal(int)

    def __init__(self, parent=None, *, interactive=True):
        super().__init__(parent)
        self._interactive = interactive
        scene = QGraphicsScene(self)
        self.setScene(scene)
        self.setAccessibleName('次元裂隙小地图')
        self.setBackgroundBrush(QColor(PALETTE.sidebar))
        self.setFrameShape(QFrame.StyledPanel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        if interactive:
            self.setDragMode(QGraphicsView.ScrollHandDrag)
            self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self._background = scene.addPixmap(QPixmap())
        self._reference_item = scene.addPath(QPainterPath(), _pen(REFERENCE, 3, dashed=True))
        self._plan_item = scene.addPath(QPainterPath(), _pen(PLAN, 4))
        self._crossing_item = scene.addPath(QPainterPath(), _pen(CROSSING, 4, dashed=True))
        self._trail_item = scene.addPath(QPainterPath(), _pen(TRAIL, 5))

        start = QPainterPath()
        start.addEllipse(QRectF(-6, -6, 12, 12))
        exit_mark = QPainterPath()
        exit_mark.addEllipse(QRectF(-10, -10, 20, 20))
        exit_mark.moveTo(-4, 0)
        exit_mark.lineTo(4, 0)
        exit_mark.moveTo(0, -4)
        exit_mark.lineTo(0, 4)
        blocked = QPainterPath()
        blocked.moveTo(-6, -6)
        blocked.lineTo(6, 6)
        blocked.moveTo(-6, 6)
        blocked.lineTo(6, -6)
        diamond = QPainterPath()
        diamond.moveTo(0, -9)
        diamond.lineTo(9, 0)
        diamond.lineTo(0, 9)
        diamond.lineTo(-9, 0)
        diamond.closeSubpath()
        self._start_item = scene.addPath(start, _pen(PALETTE.text, 2), QBrush(QColor(PALETTE.shadow)))
        self._exit_item = scene.addPath(exit_mark, _pen(PLAN, 3), QBrush(QColor(PALETTE.shadow)))
        self._blocked_item = scene.addPath(blocked, _pen(PALETTE.danger, 4))
        self._player_item = scene.addPath(QPainterPath(), _pen(PALETTE.shadow, 2),
                                          QBrush(QColor(PALETTE.text)))
        self._placeholder = scene.addSimpleText('等待本局地图')
        self._placeholder.setBrush(QColor(PALETTE.muted))
        font = self._placeholder.font()
        font.setPixelSize(24)
        self._placeholder.setFont(font)
        self._paths = {}
        self._map_id = None
        self._zoom = 1.0
        self._reference_only = False
        self._reference_visible = False
        self._reference_data = None
        self.map_data = None
        self._image_ready = False
        self._position_path = start
        self._exit_path = exit_mark
        self._archive_exit_path = diamond
        self._arrow_path = QPainterPath()
        self._arrow_path.moveTo(12, 0)
        self._arrow_path.lineTo(-7, -8)
        self._arrow_path.lineTo(-3, 0)
        self._arrow_path.lineTo(-7, 8)
        self._arrow_path.closeSubpath()
        self._set_scene_size(550, 550)
        self._set_markers(None, None)
        if not interactive:
            self.setStyleSheet(f'border: 1px solid {PALETTE.border}; border-radius: 8px;')
            self.setFixedSize(_LIVE_MAP_SIZE, _LIVE_MAP_SIZE)
            self._fit()

    def sizeHint(self):
        return QSize(307, 307)

    def minimumSizeHint(self):
        return QSize(180, 180)

    @property
    def zoom_percent(self):
        return round(self._zoom * 100)

    def zoom(self, factor):
        if not self._interactive:
            return
        updated = min(5.0, max(1.0, self._zoom * factor))
        self.scale(updated / self._zoom, updated / self._zoom)
        self._zoom = updated
        self.zoomChanged.emit(self.zoom_percent)

    def reset_zoom(self):
        self._zoom = 1.0
        self._fit()
        self.zoomChanged.emit(self.zoom_percent)

    def _fit(self):
        if not self._interactive:
            bounds = self.contentsRect().adjusted(2, 2, -2, -2)
            scene = self.sceneRect()
            scale = min(bounds.width() / scene.width(), bounds.height() / scene.height())
            self.setTransform(QTransform.fromScale(scale, scale))
            return
        if min(self.viewport().width(), self.viewport().height()) > 4:
            self.resetTransform()
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)
            self.scale(self._zoom, self._zoom)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta and self._image_ready:
            self.zoom(1.25 ** (delta / 120))
        event.accept()

    def _set_scene_size(self, width, height):
        self.setSceneRect(0, 0, width, height)
        bounds = self._placeholder.boundingRect()
        self._placeholder.setPos((width - bounds.width()) / 2, (height - bounds.height()) / 2)

    def set_map(self, map_id):
        if map_id == self._map_id:
            return
        self._map_id = map_id
        data = load_rift_map(map_id) if map_id is not None else None
        image = QImage(str(data.image_path)) if data is not None else QImage()
        self._set_map_content(data, image, '等待本局地图' if map_id is None else '小地图资源未准备',
                              reference_data=data)

    def _set_map_content(self, data, image, placeholder, *, reference_data=None):
        self.map_data = data
        self._reference_data = reference_data
        width, height = data.size if data is not None else (550, 550)
        self._image_ready = not image.isNull() and image.width() >= width and image.height() >= height
        pixmap = QPixmap.fromImage(image.copy(0, 0, width, height)) if self._image_ready else QPixmap()
        self._background.setPixmap(pixmap)
        self._placeholder.setText(placeholder)
        self._placeholder.setVisible(not self._image_ready)
        self._set_scene_size(width, height)
        self._paths.clear()
        self._update_reference()
        self.set_navigation({})
        self.reset_zoom()

    def _draw_segments(self, item, segments):
        if self._paths.get(item) == segments:
            return
        self._paths[item] = segments
        path = QPainterPath()
        if self._image_ready:
            for segment in segments:
                if len(segment) < 2:
                    continue
                path.moveTo(*self.map_data.project(segment[0]))
                for point in segment[1:]:
                    path.lineTo(*self.map_data.project(point))
        item.setPath(path)

    def _mark(self, item, point):
        visible = self._image_ready and point is not None
        item.setVisible(visible)
        if visible:
            item.setPos(*self.map_data.project(point))

    def _set_markers(self, start, exit_point, *, blocked=None, position=None, yaw=None):
        self._mark(self._start_item, start)
        self._mark(self._exit_item, exit_point)
        self._mark(self._blocked_item, blocked)
        self._mark(self._player_item, position)
        if self._player_item.isVisible():
            self._player_item.setPath(self._position_path if yaw is None else self._arrow_path)
            if yaw is not None:
                angle = radians(yaw)
                x, y, z = position
                ahead = self.map_data.project((x + cos(angle), y + sin(angle), z))
                direction = degrees(atan2(ahead[1] - self._player_item.y(), ahead[0] - self._player_item.x()))
                self._player_item.setRotation(direction)

    def set_reference_visible(self, visible, *, reference_only=False):
        if (visible, reference_only) == (self._reference_visible, self._reference_only):
            return
        self._reference_visible = visible
        self._reference_only = reference_only
        self._update_reference()

    def _update_reference(self):
        data = self._reference_data
        reference = data.reference_segments if data is not None else ()
        crossing = data.reference_crossing if data is not None else ()
        archive = self._reference_only and data is not None and data.reference_kind == 'archive'
        self._exit_item.setPath(self._archive_exit_path if archive else self._exit_path)
        self._exit_item.setPen(_pen(CROSSING if archive else PLAN, 3))
        if self._reference_only:
            self._reference_item.setPen(_pen(CROSSING if archive else PLAN, 4, dashed=archive))
            self._draw_segments(self._reference_item, reference)
        else:
            self._reference_item.setPen(_pen(REFERENCE, 3, dashed=True))
            self._draw_segments(self._reference_item, (*reference, crossing))
        self._reference_item.setVisible(self._reference_visible)

    def set_navigation(self, snapshot):
        data = self._reference_data
        if self._reference_only and data is not None:
            self._draw_segments(self._plan_item, ())
            self._draw_segments(self._trail_item, ())
            self._draw_segments(self._crossing_item, (data.reference_crossing,))
            self._set_markers(data.reference_start, data.reference_target)
        else:
            self._draw_segments(self._plan_item, (snapshot.get('plan') or (),))
            self._draw_segments(self._trail_item, snapshot.get('trail') or ())
            self._draw_segments(self._crossing_item, (snapshot.get('crossing') or (),))
            self._set_markers(None, snapshot.get('exit'), blocked=snapshot.get('blocked'),
                              position=snapshot.get('position'), yaw=snapshot.get('yaw'))


class RiftMapDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('地图与路线')
        layout = QVBoxLayout(self)
        self.title_label = _heading('')
        self.kind_label = QLabel()
        self.kind_label.setStyleSheet(f'color: {PALETTE.accent};')
        layout.addWidget(hbox(self.title_label, 1, self.kind_label))
        self.detail_label = _single_line(muted(''))
        layout.addWidget(self.detail_label)
        self.map_view = RiftMapView()
        layout.addWidget(self.map_view, 1)
        controls = QHBoxLayout()
        self.legend = _single_line(muted(''))
        controls.addWidget(self.legend, 1)
        controls.addWidget(standard_button('−', lambda: self.map_view.zoom(.8)))
        self.zoom_label = QLabel('100%')
        controls.addWidget(self.zoom_label)
        controls.addWidget(standard_button('＋', lambda: self.map_view.zoom(1.25)))
        controls.addWidget(standard_button('复位', self.map_view.reset_zoom))
        controls.addWidget(standard_button('关闭', self.close))
        layout.addLayout(controls)
        self.map_view.zoomChanged.connect(lambda percent: self.zoom_label.setText(f'{percent}%'))
        prepare_dialog(self)
        self.findChild(QLabel, 'DialogTitle').hide()
        fit_dialog(self, width=574, height=690, focus=False)

    def _describe(self, map_id, name, kind, detail, legend):
        self.setWindowTitle(f'地图与路线 · {name}')
        self.title_label.setText(f'{name}   {map_id}')
        self.kind_label.setText(kind)
        self.detail_label.setText(detail)
        self.legend.setText(legend)

    def set_reference(self, map_id, name):
        self.map_view.set_map(map_id)
        self.map_view.set_reference_visible(True, reference_only=True)
        self.map_view.set_navigation({})
        self.map_view.reset_zoom()
        data = self.map_view.map_data
        kind = data.reference_kind if data is not None else 'missing'
        if kind == 'plan':
            points = sum(map(len, data.reference_segments))
            detail = f'历史同局坐标复算 · {points} 个路径点'
            if data.reference_drop_height is not None:
                detail += f' · 下降 {data.reference_drop_height}'
        elif kind == 'archive':
            detail = '旧图节点复算 · 实战撤离圈待核实'
        elif kind == 'blocked':
            detail = '历史起点与撤离圈已记录 · 无完整撤离路线'
        else:
            detail = '暂无可核实的离线路线'
        legend = ('白点 旧图起点 · 金色虚线 旧图路线' if kind == 'archive' else
                  '白点 起点 · 蓝圈 撤离圈 · 蓝线 参考')
        self._describe(map_id, name, _REFERENCE_NAMES[kind], detail, legend)

    def set_live(self, snapshot, name, reference, status):
        map_id = snapshot.get('map_id')
        if map_id is None:
            return
        self.map_view.set_map(map_id)
        self.map_view.set_reference_visible(reference)
        self.map_view.set_navigation(snapshot)
        self._describe(map_id, name, '本局地图', status, '青线 规划 · 橙线 已走 · 白箭头 角色')


class RiftLiveMapPage(QWidget):
    enlargeRequested = Signal()
    referenceChanged = Signal()

    def __init__(self):
        super().__init__()
        self.snapshot = {}
        self.stage_name = ''
        map_card = Card('本局地图')
        map_card.body_layout.setContentsMargins(15, 8, 15, 8)
        map_card.setFixedWidth(_LIVE_MAP_SIZE + 32)
        info = Card('运行信息', '等待本局地图')
        info.body_layout.setContentsMargins(12, 8, 12, 8)
        self.title_label = _single_line(info.hint_label)
        self.health_label = QLabel()
        info.add_header_action(self.health_label)
        self.map_view = RiftMapView(interactive=False)
        map_card.add(hbox(1, self.map_view, 1, spacing=0))
        self.reference_toggle = QCheckBox('叠加离线参考路线')
        self.reference_toggle.toggled.connect(self.map_view.set_reference_visible)
        self.reference_toggle.toggled.connect(self.referenceChanged)
        self.enlarge_button = standard_button('放大地图', self.enlargeRequested.emit)

        self._fields = {}
        for label in ('阶段', '路线进度', '高度 Z', '朝向', '本局重算'):
            value = _single_line(QLabel('—'))
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row = hbox(muted(label), value)
            row.layout().setStretch(1, 1)
            info.add(row)
            self._fields[label] = value
        self.reason_label = _single_line(muted(''))
        info.add(self.reason_label)
        details = QVBoxLayout()
        details.setSpacing(7)
        details.addWidget(info)
        details.addWidget(hbox(self.reference_toggle, 1, self.enlarge_button, spacing=8))
        legend = []
        for color, label in ((PLAN, '本局规划'), (TRAIL, '已走轨迹'), (PALETTE.text, '角色朝向')):
            key = QLabel(label)
            key.setStyleSheet(f'color: {color};')
            legend.append(key)
        details.addWidget(hbox(*legend, 1, spacing=6))
        crossing_key = QLabel('┄ 跨层段')
        crossing_key.setStyleSheet(f'color: {CROSSING};')
        blocked_key = QLabel('× 最近卡点')
        blocked_key.setStyleSheet(f'color: {PALETTE.danger};')
        details.addWidget(hbox(crossing_key, blocked_key, 1, spacing=6))
        details.addStretch(1)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(map_card, 0, Qt.AlignTop)
        layout.addLayout(details, 1)

    def refresh(self, snapshot, *, running, paused, status):
        if snapshot is not None:
            self.snapshot = snapshot
        data = self.snapshot
        map_id = data.get('map_id')
        stage = _STAGES_BY_MAP.get(map_id)
        self.stage_name = stage.name if stage is not None else str(map_id or '')
        title = stage.name if stage is not None else f'地图 {map_id}' if map_id is not None else '等待本局地图'
        self.title_label.setText(f'{CHAPTERS[stage.chapter_id]} · {title}' if stage else title)
        self.title_label.setToolTip(f'地图编号：{map_id}' if stage else '')
        self.map_view.set_map(map_id)
        self.map_view.set_navigation(data)
        self.reference_toggle.setEnabled(bool(self.map_view.map_data and self.map_view.map_data.reference_segments))
        self.enlarge_button.setEnabled(map_id is not None)

        position, yaw = data.get('position'), data.get('yaw')
        sampled_at, waypoint = data.get('sampled_at'), data.get('waypoint')
        if paused:
            health, color = '已暂停', PALETTE.warning
        elif map_id is None:
            health, color = '等待本局读数' if running else '未运行', PALETTE.muted
        elif not running or not data.get('active'):
            health, color = '本局已定格', PALETTE.muted
        elif sampled_at is None:
            health, color = '等待本局读数', PALETTE.muted
        elif snapshot is None or data.get('stale') or time.monotonic() - sampled_at > _STALE_SECONDS:
            health, color = '读数中断', PALETTE.warning
        else:
            health, color = '读数正常', PALETTE.success
        if health != self.health_label.text():
            self.health_label.setText(health)
            self.health_label.setStyleSheet(f'color: {color};')
        values = (data.get('phase') or status, f"{waypoint} / {len(data.get('plan') or ())} 个点" if waypoint else '—',
                  f'{position[2]:.1f}' if position is not None else '—',
                  f'{yaw:.1f}°' if yaw is not None else '—',
                  f"{data.get('replans', 0)} 次" if map_id is not None else '—')
        for label, value in zip(self._fields.values(), values):
            label.setText(value)
        reason = data.get('reason')
        self.reason_label.setText(f'重算原因 · {reason}' if reason else '')
        self.reason_label.setVisible(bool(reason))
