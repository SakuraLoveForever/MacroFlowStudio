"""The current battle's projected map, trajectory playback and route destination picker."""

from bisect import bisect_right
from math import ceil, floor, log10
import sys
from threading import Thread
from time import monotonic

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFrame, QGraphicsItem, QGraphicsSimpleTextItem, QGridLayout,
    QHBoxLayout, QLabel, QSizePolicy, QSlider, QTabBar, QVBoxLayout,
)

from macroflow.execution.ssjj_navigation_maps import (
    NAVIGATION_MAPS, load_navigation_map, read_navigation_map_image, resolve_navigation_surface,
)
from macroflow.execution.ssjj_rift_catalog import STAGES
from macroflow.execution.ssjj_rift_maps import MinimapProjection, load_rift_map
from .ssjj_rift_map_view import PLAN, RiftMapView
from .theme import PALETTE
from .widgets import muted, standard_button
from .widgets.dialog import fit_dialog


_NAVIGATION_NAMES = dict(NAVIGATION_MAPS)
_MAP_NAMES = {**_NAVIGATION_NAMES, **{stage.map_id: stage.name for stage in STAGES}}
_GRID_SIZE = 640
_TEAM_COLOR = '#91D7AA'


def _set_text(label, text):
    if label.text() != text:
        label.setText(text)


def _map_image(map_id, chart):
    try:
        if map_id in _NAVIGATION_NAMES:
            return QImage.fromData(read_navigation_map_image(map_id))
        return QImage(str(chart.image_path))
    except (OSError, ValueError):
        return QImage()


def _grid(points):
    xs, ys, _zs = zip(*points, strict=True)
    extent = max(2000, max(xs) - min(xs), max(ys) - min(ys))
    step = 10 ** floor(log10(extent / 5))
    low = tuple(floor(min(values) / step - 2) * step for values in (xs, ys))
    high = tuple(ceil(max(values) / step + 2) * step for values in (xs, ys))
    # Give both axes the same world scale and room around a single position.
    count = max(10, *(round((hi - lo) / step) for lo, hi in zip(low, high, strict=True)))
    low = tuple(lo - (count - round((hi - lo) / step)) // 2 * step
                for lo, hi in zip(low, high, strict=True))
    high = tuple(lo + count * step for lo in low)
    chart = MinimapProjection(None, (_GRID_SIZE, _GRID_SIZE), low, high, (0, 0, 0, 0))
    image = QImage(*chart.size, QImage.Format_RGB32)
    image.fill(QColor('#1A2129'))
    with QPainter(image) as painter:
        painter.setPen(QPen(QColor('#283747')))
        for index in range(1, count):
            pixel = round(index * _GRID_SIZE / count)
            painter.drawLine(pixel, 0, pixel, _GRID_SIZE)
            painter.drawLine(0, pixel, _GRID_SIZE, pixel)
    return chart, image


class _BattleMapView(RiftMapView):
    pointClicked = Signal(float, float)

    def __init__(self):
        super().__init__()
        self.setAccessibleName('当前关卡地图')
        self.setFocusPolicy(Qt.NoFocus)
        self.calibrated = False
        self._identity = None
        self._picking = False
        self._teammate_markers = {}
        self._navigation_key = None
        self._teammate_points = None
        self.setFrameShape(QFrame.NoFrame)
        trail_pen = self._trail_item.pen()
        trail_pen.setColor(QColor(PALETTE.accent))
        self._trail_item.setPen(trail_pen)

    def set_picking(self, enabled):
        if enabled == self._picking:
            return
        self._picking = enabled
        self.setDragMode(self.NoDrag if enabled else self.ScrollHandDrag)
        if enabled:
            self.viewport().setCursor(Qt.CrossCursor)
        else:
            self.viewport().unsetCursor()

    def mousePressEvent(self, event):
        if self._picking and event.button() == Qt.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            self.pointClicked.emit(point.x(), point.y())
            event.accept()
        else:
            super().mousePressEvent(event)

    def render_snapshot(self, snapshot, *, bounds=(), teammates=()):
        map_id = snapshot.get('map_id')
        identity = (map_id, snapshot.get('battle_id'))
        if identity != self._identity:
            self._draw_teammates(())
            self._identity = identity
            self._navigation_key = None
            self._teammate_points = None
            try:
                chart = (load_navigation_map(map_id) if map_id in _NAVIGATION_NAMES
                         else load_rift_map(map_id)) if map_id is not None else None
            except (OSError, ValueError):
                chart = None
            image = _map_image(map_id, chart) if chart is not None else QImage()
            self._set_map_content(chart, image, '等待本局地图' if map_id is None else '等待角色坐标')
            self.calibrated = chart is not None and self._image_ready
        if map_id is not None and not self.calibrated:
            points = bounds or (*tuple(point for segment in snapshot.get('trail', ()) for point in segment),
                                *tuple(point for point in (snapshot.get('position'), snapshot.get('exit'))
                                       if point is not None), *snapshot.get('plan', ()),
                                *(point for _name, point in teammates))
            chart = self.map_data
            if points and (not self._image_ready or any(chart.unproject(chart.project(point)) is None
                                                       for point in points)):
                self._set_map_content(*_grid(points), '')
                self._navigation_key = None
                self._teammate_points = None
        navigation = tuple(snapshot.get(key) for key in ('position', 'yaw', 'exit', 'blocked',
                                                          'plan', 'trail', 'crossing'))
        if navigation != self._navigation_key:
            self.set_navigation(snapshot)
            self._navigation_key = navigation
        points = teammates if self._image_ready else ()
        if points != self._teammate_points:
            self._draw_teammates(points)
            self._teammate_points = points

    def _draw_teammates(self, teammates):
        positions = {}
        for name, point in teammates:
            pixel = self.map_data.project(point)
            if self.map_data.unproject(pixel) is not None:
                positions[name] = pixel
        scene = self.scene()
        for name in self._teammate_markers.keys() - positions.keys():
            scene.removeItem(self._teammate_markers.pop(name))
        for name, pixel in positions.items():
            mark = self._teammate_markers.get(name)
            if mark is None:
                mark = scene.addEllipse(-4, -4, 8, 8, QPen(QColor(PALETTE.shadow), 1),
                                        QBrush(QColor(_TEAM_COLOR)))
                mark.setFlag(QGraphicsItem.ItemIgnoresTransformations)
                mark.setAcceptedMouseButtons(Qt.NoButton)
                mark.setZValue(1)
                label = QGraphicsSimpleTextItem(mark)
                label.setText(QFontMetrics(label.font()).elidedText(name, Qt.ElideRight, 144))
                label.setBrush(QBrush(QColor(_TEAM_COLOR)))
                label.setAcceptedMouseButtons(Qt.NoButton)
                label.setPos(7, -label.boundingRect().height() / 2)
                self._teammate_markers[name] = mark
            if (mark.x(), mark.y()) != pixel:
                mark.setPos(*pixel)


class _MapCombo(QComboBox):
    def showPopup(self):
        # The drop-down is a separate top-level popup on Windows.
        popup = self.view().window()
        popup.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
        popup.setAttribute(Qt.WA_ShowWithoutActivating)
        super().showPopup()


def _replay_pose(replay, elapsed):
    index = max(0, bisect_right(replay, elapsed, key=lambda entry: entry[0]) - 1)
    _time, position, yaw, _gap = replay[index]
    trail = []
    for _time, point, _yaw, gap in replay[:index + 1]:
        if gap or not trail:
            trail.append([])
        trail[-1].append(point)
    return dict(position=position, yaw=yaw, trail=tuple(tuple(segment) for segment in trail))


def _route_identity(snapshot):
    map_id = snapshot.get('map_id')
    battle_id = snapshot.get('battle_id')
    token = snapshot.get('route_token')
    if (snapshot.get('active') and not snapshot.get('stale') and snapshot.get('position') is not None
            and map_id in _NAVIGATION_NAMES and battle_id is not None and token is not None):
        return map_id, battle_id, token
    return None


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes:02d}:{seconds:02d}'


class BattleMapDialog(QDialog):
    _surface_resolved = Signal(object, object, str)

    def __init__(self, parent=None, *, snapshot, request_target, replay_snapshot=None, follow=None):
        super().__init__(parent, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle('本局地图与任务')
        self._set_snapshot_sources(snapshot, replay_snapshot)
        self._request_target = request_target
        self._follow = follow
        self._route = None
        self._live = {}
        self._replay_snapshot = {}
        self._replay_bounds = ()
        self._play_started = None
        self._lookup = None
        self._query = None
        self._floor_lookup = None
        self._serial = 0
        self._closed = False
        self._teammate_battle = None
        self._teammate_selection = None
        self._teammate_names = None
        self.setObjectName('BattleMapDialog')
        self.setStyleSheet(f'''
            QDialog#BattleMapDialog {{ background: {PALETTE.bg}; }}
            QFrame#BattleMapToolbar, QFrame#BattleMapFooter {{
                background: {PALETTE.bg}; border: none;
            }}
            QFrame#BattleMapToolbar {{ border-bottom: 1px solid {PALETTE.border}; }}
            QFrame#BattleMapFooter {{ border-top: 1px solid {PALETTE.border}; }}
            QFrame#BattleMapPanel {{
                background: {PALETTE.surface}; border-left: 1px solid {PALETTE.border};
            }}
            QLabel#BattleMapState {{ color: {PALETTE.success}; }}
            QLabel#BattleMapCoordinate {{ color: {PALETTE.text}; font-family: Consolas; }}
            QLabel#BattleMapMessage {{
                background: {PALETTE.bg}; border: 1px solid {PALETTE.border};
                border-radius: 6px; padding: 7px;
            }}
            QTabBar::tab {{
                background: transparent; color: {PALETTE.muted};
                border: none; border-bottom: 2px solid transparent; padding: 9px 12px;
            }}
            QTabBar::tab:selected {{ color: {PALETTE.text}; border-bottom-color: {PALETTE.accent}; }}
            QTabBar::tab:hover {{ background: {PALETTE.surface_hover}; }}
            QTabBar::tab:disabled {{ color: {PALETTE.border_strong}; }}
        ''')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        toolbar = QFrame()
        toolbar.setObjectName('BattleMapToolbar')
        header = QHBoxLayout(toolbar)
        header.setContentsMargins(12, 0, 12, 0)
        header.setSpacing(12)
        self.mode_tabs = QTabBar()
        self.mode_tabs.setExpanding(False)
        self.mode_tabs.setAccessibleName('地图模式')
        self.mode_tabs.addTab('实时')
        self.mode_tabs.addTab('本局回放')
        header.addWidget(self.mode_tabs)
        self.map_name = QLabel()
        self.map_name.setTextFormat(Qt.PlainText)
        header.addWidget(self.map_name, 1)
        self.arm_button = standard_button('点地图改终点')
        self.arm_button.setCheckable(True)
        header.addWidget(self.arm_button, 0, Qt.AlignRight)
        layout.addWidget(toolbar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        map_panel = QGridLayout()
        map_panel.setContentsMargins(0, 0, 0, 0)
        self.map_view = _BattleMapView()
        map_panel.addWidget(self.map_view, 0, 0)
        floor_overlay = QHBoxLayout()
        floor_overlay.setContentsMargins(10, 10, 0, 0)
        self.floor_combo = _MapCombo()
        self.floor_combo.setEditable(False)
        self.floor_combo.setFocusPolicy(Qt.NoFocus)
        self.floor_combo.setAccessibleName('楼层')
        floor_overlay.addWidget(self.floor_combo)
        map_panel.addLayout(floor_overlay, 0, 0, Qt.AlignTop | Qt.AlignLeft)

        legend = QHBoxLayout()
        legend.setContentsMargins(12, 0, 12, 10)
        legend.setSpacing(14)
        for title, color in (('本人轨迹', PALETTE.accent), ('规划路线与终点', PLAN), ('队友位置', _TEAM_COLOR)):
            label = QLabel(title)
            label.setStyleSheet(f'color: {color}; background: {PALETTE.bg}; padding: 1px 4px;')
            if color == _TEAM_COLOR:
                self.team_legend = label
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            legend.addWidget(label)
        map_panel.addLayout(legend, 0, 0, Qt.AlignBottom | Qt.AlignLeft)
        body.addLayout(map_panel, 1)

        sidebar = QFrame()
        sidebar.setObjectName('BattleMapPanel')
        sidebar.setFixedWidth(236)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 14, 12, 12)
        sidebar_layout.setSpacing(10)
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        state_title = QLabel('本局状态')
        title_font = state_title.font()
        title_font.setBold(True)
        state_title.setFont(title_font)
        status_row.addWidget(state_title)
        self.current_state = QLabel()
        self.current_state.setObjectName('BattleMapState')
        self.current_state.setTextFormat(Qt.PlainText)
        self.current_state.setWordWrap(True)
        self.current_state.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.current_state.setMinimumWidth(0)
        self.current_state.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        status_row.addWidget(self.current_state, 1)
        sidebar_layout.addLayout(status_row)
        coordinate_row = QHBoxLayout()
        self.coordinate_values = []
        for axis in 'XYZ':
            column = QVBoxLayout()
            column.setSpacing(3)
            column.addWidget(muted(axis))
            value = QLabel('—')
            value.setObjectName('BattleMapCoordinate')
            value.setAccessibleName(f'{axis} 坐标')
            value.setFont(QFont('Consolas'))
            value.setTextFormat(Qt.PlainText)
            value.setMinimumWidth(0)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            column.addWidget(value)
            coordinate_row.addLayout(column, 1)
            self.coordinate_values.append(value)
        sidebar_layout.addLayout(coordinate_row)
        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        sidebar_layout.addWidget(divider)
        self.coordinates = muted('')
        self.coordinates.setObjectName('BattleMapMessage')
        self.coordinates.setWordWrap(True)
        self.coordinates.setTextFormat(Qt.PlainText)
        self.coordinates.setMinimumHeight(36)
        self.target_message = muted('')
        self.target_message.setTextFormat(Qt.PlainText)
        self.target_message.setWordWrap(True)
        sidebar_layout.addWidget(QLabel('跟随队友'))
        self.teammate_combo = _MapCombo()
        self.teammate_combo.setEditable(False)
        self.teammate_combo.setFocusPolicy(Qt.NoFocus)
        self.teammate_combo.setAccessibleName('队友')
        self.teammate_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.teammate_combo.setMinimumContentsLength(10)
        sidebar_layout.addWidget(self.teammate_combo)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.follow_button = standard_button('开始跟随')
        self.follow_button.setObjectName('Primary')
        self.follow_button.setEnabled(False)
        self.follow_button.setToolTip('选择队友后自动寻路后台跟随。再次点击停止。')
        self.first_person_button = standard_button('查看第一人称')
        self.first_person_button.setEnabled(False)
        self.first_person_button.setToolTip('待验证游戏原生观战入口后开放第一人称。')
        for button in (self.follow_button, self.first_person_button):
            button.setMinimumHeight(30)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        actions.addWidget(self.follow_button)
        actions.addWidget(self.first_person_button)
        sidebar_layout.addLayout(actions)
        self.show_teammates = QCheckBox('在地图显示队友位置')
        sidebar_layout.addWidget(self.show_teammates)
        sidebar_layout.addWidget(self.target_message)
        sidebar_layout.addStretch(1)
        sidebar_layout.addWidget(self.coordinates)
        body.addWidget(sidebar)
        layout.addLayout(body, 1)

        footer = QFrame()
        footer.setObjectName('BattleMapFooter')
        playback = QHBoxLayout(footer)
        playback.setContentsMargins(12, 7, 12, 7)
        playback.setSpacing(10)
        self.play_button = standard_button('播放', self._toggle_play)
        playback.addWidget(self.play_button)
        self.replay_slider = QSlider(Qt.Horizontal)
        self.replay_slider.setAccessibleName('本局回放时间轴')
        self.replay_slider.setRange(0, 0)
        playback.addWidget(self.replay_slider, 1)
        self.replay_time = muted('等待本局轨迹')
        playback.addWidget(self.replay_time)
        layout.addWidget(footer)

        self.mode_tabs.currentChanged.connect(self._mode_changed)
        self.arm_button.toggled.connect(self._arm_changed)
        self.map_view.pointClicked.connect(self._click_map)
        self.floor_combo.currentIndexChanged.connect(self._floor_selected)
        self.teammate_combo.currentIndexChanged.connect(self._remember_teammate)
        self.follow_button.clicked.connect(self._follow_clicked)
        self.show_teammates.toggled.connect(lambda _checked: self.refresh())
        self.replay_slider.valueChanged.connect(self._seek)
        self._surface_resolved.connect(self._surface_ready, Qt.QueuedConnection)
        self._update_floor_choices(())
        self._timer = QTimer(self)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self.refresh)
        self.refresh()
        self._timer.start()
        fit_dialog(self, width=865, height=486, focus=False)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        title = self.findChild(QLabel, 'DialogTitle')
        title.setContentsMargins(12, 0, 12, 0)
        title.setFixedHeight(38)

    def _set_snapshot_sources(self, snapshot, replay_snapshot):
        self._snapshot = snapshot
        self._get_replay_snapshot = replay_snapshot
        self._cached_replay_available = replay_snapshot is not None and bool((replay_snapshot() or {}).get('replay'))

    def showEvent(self, event):
        if sys.platform == 'win32':
            from macroflow.input.wininput import make_window_no_activate

            make_window_no_activate(int(self.winId()))
        super().showEvent(event)

    def done(self, result):
        self._closed = True
        if self._follow is not None:
            self._follow.stop()
        self._cancel_target()
        self._timer.stop()
        super().done(result)

    def refresh(self):
        self._live = self._snapshot() or {}
        route = _route_identity(self._live)
        if self._route != route:
            self._route = route
            self.arm_button.setChecked(False)
            self._cancel_target()
        live_mode = self.mode_tabs.currentIndex() == 0
        replay_available = self._cached_replay_available or bool(self._live.get('replay'))
        self._update_teammate_choices(live_mode)
        self.mode_tabs.setTabEnabled(1, not live_mode or replay_available)
        if live_mode:
            self._display(self._live)
        elif self._play_started is not None:
            start_time, start_value = self._play_started
            value = start_value + round(1000 * (monotonic() - start_time))
            self._set_playhead(value)
            if value >= self.replay_slider.maximum():
                self._pause_replay()
        can_pick = live_mode and route is not None and self.map_view.calibrated
        if not can_pick and self.arm_button.isChecked():
            self.arm_button.setChecked(False)
        self.arm_button.setEnabled(can_pick)
        self.play_button.setEnabled(not live_mode and self.replay_slider.maximum() > 0)
        self.replay_slider.setEnabled(self.play_button.isEnabled())
        if live_mode:
            self.replay_time.setText('切换到回放查看轨迹' if replay_available else '等待本局轨迹')

    def _display(self, frame):
        map_id = frame.get('map_id')
        position = frame.get('position')
        replaying = self.mode_tabs.currentIndex() == 1
        teammate_points = ()
        if not replaying and frame.get('active') and not frame.get('stale') and self.show_teammates.isChecked():
            teammate_points = tuple((name, point) for name, point in frame.get('teammates', ())
                                    if point is not None)
        self.map_view.render_snapshot(frame, bounds=self._replay_bounds if replaying else (), teammates=teammate_points)
        self.team_legend.setVisible(bool(self.map_view._teammate_markers))
        name = _MAP_NAMES.get(map_id, f'关卡 {map_id}')
        _set_text(self.map_name, name if map_id is not None else '等待进入关卡')
        if replaying:
            state = '本局回放'
        elif frame.get('stale'):
            state = frame.get('status') or '等待最新战斗坐标'
        elif not frame.get('active'):
            state = '本局已结束' if map_id is not None else frame.get('status') or '等待进入关卡'
        else:
            state = '路线移动' if frame.get('route_token') is not None else '本局进行中'
        _set_text(self.current_state, state)
        values = position if position is not None else (None, None, None)
        for label, value in zip(self.coordinate_values, values, strict=True):
            _set_text(label, '—' if value is None else f'{value:.1f}')
        lines = []
        if position is not None:
            if not self.map_view.calibrated:
                lines.append('坐标网格')
        if not replaying and (report := frame.get('route_status')):
            lines.append(str(report))
        if not replaying and self._follow is not None:
            follow = self._follow.state()
            if follow['battle_id'] == frame.get('battle_id') and follow['message']:
                lines.append(follow['message'])
        if not lines:
            selected = self._teammate_selection
            lines.append(f'{selected} 已选中' if selected and not replaying else state)
        _set_text(self.coordinates, '\n'.join(lines))

    def _remember_teammate(self, _index):
        selected = self.teammate_combo.currentData()
        if self._follow is not None and self._live.get('dead'):
            state = self._follow.state()
            if state['running'] and not self._follow.select(selected):
                selected = self._follow.state()['teammate']
                with QSignalBlocker(self.teammate_combo):
                    self.teammate_combo.setCurrentIndex(max(0, self.teammate_combo.findData(selected)))
        self._teammate_selection = selected
        self._update_follow_controls()

    def _follow_clicked(self):
        if self._follow is None:
            return
        if self._follow.state()['running']:
            self._follow.stop()
        else:
            self._follow.start(self._live.get('battle_id'), self._live.get('map_id'),
                               self._teammate_selection)
        self._update_follow_controls()

    def _update_follow_controls(self):
        if self._follow is None:
            return
        state = self._follow.state()
        live = self.mode_tabs.currentIndex() == 0 and self._live.get('active')
        running = state['running']
        if running and (not live or state['battle_id'] != self._live.get('battle_id')):
            self._follow.stop()
            running = False
        selected = self._teammate_selection
        available = any(name == selected and point is not None
                        for name, point in self._live.get('teammates', ()))
        text = '停止跟随' if running else '开始跟随'
        _set_text(self.follow_button, text)
        role = 'Danger' if running else 'Primary'
        if self.follow_button.objectName() != role:
            self.follow_button.setObjectName(role)
            self.follow_button.style().unpolish(self.follow_button)
            self.follow_button.style().polish(self.follow_button)
        self.follow_button.setAccessibleName(text)
        self.follow_button.setEnabled(running or bool(live and not self._live.get('stale') and selected and available))
        self.teammate_combo.setEnabled(bool(live and self._teammate_names
                                           and (not running or self._live.get('dead'))))

    def _update_teammate_choices(self, live_mode):
        battle = self._live.get('battle_id')
        if battle != self._teammate_battle:
            self._teammate_battle = battle
            self._teammate_selection = None
            self._teammate_names = None
        active = live_mode and self._live.get('active')
        names = ()
        if active and self._live.get('dead'):
            names = self._live.get('teammate_names', ())
        elif active and not self._live.get('stale'):
            names = tuple(name for name, _point in self._live.get('teammates', ()))
        if names != self._teammate_names:
            self._teammate_names = names
            with QSignalBlocker(self.teammate_combo):
                self.teammate_combo.clear()
                self.teammate_combo.addItem('选择队友' if names else '暂无可选队友')
                for name in names:
                    self.teammate_combo.addItem(name, name)
                self.teammate_combo.setCurrentIndex(max(0, self.teammate_combo.findData(self._teammate_selection)))
        self.teammate_combo.setEnabled(bool(names))
        self.show_teammates.setEnabled(live_mode)
        self._update_follow_controls()

    def _mode_changed(self, index):
        if index != 0 and self._follow is not None:
            self._follow.stop()
        self.arm_button.setChecked(False)
        self._cancel_target()
        self._pause_replay()
        if index == 1:
            if self._get_replay_snapshot is None:
                latest = self._snapshot() or {}
            else:
                latest = self._get_replay_snapshot() or {}
                self._cached_replay_available = bool(latest.get('replay'))
            self._replay_snapshot = (latest if latest.get('replay') else self._live).copy()
            self._replay_snapshot.pop('teammates', None)
            replay = self._replay_snapshot.get('replay', ())
            self._replay_bounds = tuple(sample[1] for sample in replay)
            with QSignalBlocker(self.replay_slider):
                self.replay_slider.setRange(0, ceil(replay[-1][0] * 1000) if replay else 0)
                self.replay_slider.setValue(0)
            self._draw_replay()
        else:
            self._replay_snapshot = {}
            self._replay_bounds = ()
            self.replay_slider.setRange(0, 0)
        self.refresh()

    def _draw_replay(self):
        replay = self._replay_snapshot.get('replay', ())
        if not replay:
            self.replay_time.setText('暂无本局轨迹')
            self._display(self._replay_snapshot)
            return
        elapsed = min(self.replay_slider.value() / 1000, replay[-1][0])
        frame = dict(map_id=self._replay_snapshot['map_id'], battle_id=self._replay_snapshot['battle_id'],
                     **_replay_pose(replay, elapsed))
        self._display(frame)
        self.replay_time.setText(f'{_clock(elapsed)} / {_clock(replay[-1][0])}')

    def _seek(self, _value):
        self._pause_replay()
        if self.mode_tabs.currentIndex() == 1:
            self._draw_replay()

    def _set_playhead(self, value):
        with QSignalBlocker(self.replay_slider):
            self.replay_slider.setValue(value)
        self._draw_replay()

    def _toggle_play(self):
        if self._play_started is not None:
            self._pause_replay()
        elif self.play_button.isEnabled():
            if self.replay_slider.value() >= self.replay_slider.maximum():
                self._set_playhead(0)
            self._play_started = monotonic(), self.replay_slider.value()
            self.play_button.setText('暂停')

    def _pause_replay(self):
        self._play_started = None
        self.play_button.setText('播放')

    def _arm_changed(self, enabled):
        if enabled and not self.arm_button.isEnabled():
            self.arm_button.setChecked(False)
            return
        self.map_view.set_picking(enabled)
        self.arm_button.setText('取消改终点' if enabled else '点地图改终点')
        self._cancel_target()
        if enabled:
            self.target_message.setText('点击地图选择新终点。')

    def _update_floor_choices(self, points):
        with QSignalBlocker(self.floor_combo):
            self.floor_combo.clear()
            self.floor_combo.addItem('选择楼层' if points else '楼层')
            for point in sorted(points, key=lambda point: point[2]):
                self.floor_combo.addItem(f'Z {point[2]:.2f}', point)
            self.floor_combo.setEnabled(bool(points))

    def _cancel_target(self):
        self._lookup = None
        self._floor_lookup = None
        self._update_floor_choices(())
        self.target_message.clear()

    def _can_submit(self, route):
        return (not self._closed and self.mode_tabs.currentIndex() == 0 and self.arm_button.isChecked()
                and self.map_view.calibrated and route == self._route
                and route == _route_identity(self._snapshot() or {}))

    def _click_map(self, x, y):
        route = self._route
        if route is None or not self._can_submit(route):
            return
        xy = self.map_view.map_data.unproject((x, y))
        if xy is None:
            return
        self._cancel_target()
        self._serial += 1
        self._lookup = self._serial, route, xy
        self.target_message.setText('正在确认所选位置的楼层…')
        self._start_lookup()

    def _start_lookup(self):
        if self._closed or self._query is not None or self._lookup is None:
            return
        if not self._can_submit(self._lookup[1]):
            self._cancel_target()
            return
        self._query = query = self._lookup
        _, route, xy = query

        def resolve():
            try:
                points, problem = resolve_navigation_surface(route[0], xy), ''
            except (OSError, RuntimeError, ValueError) as exc:
                points, problem = (), str(exc)
            try:
                self._surface_resolved.emit(query, points, problem)
            except RuntimeError:
                pass  # The map can be closed while the offline query runs.

        try:
            Thread(target=resolve, name='ssjj-battle-map-surface', daemon=True).start()
        except RuntimeError:
            self._surface_ready(query, (), '未能开始楼层查询，请重新选点。')

    def _surface_ready(self, query, points, problem):
        if query != self._query:
            return
        self._query = None
        if query != self._lookup:
            self._start_lookup()
            return
        self._lookup = None
        _, route, _xy = query
        if not self._can_submit(route):
            return
        if not points:
            self.target_message.setText(problem or '此处没有可站立的位置。')
        elif len(points) == 1:
            self._submit(route, points[0])
        else:
            self._floor_lookup = route
            self._update_floor_choices(points)
            self.target_message.setText('此处有多个楼层，请下拉选择。')

    def _floor_selected(self, _index):
        point, route = self.floor_combo.currentData(), self._floor_lookup
        if point is not None and route is not None:
            self._submit(route, tuple(point))

    def _submit(self, route, point):
        if not self._can_submit(route):
            return
        _, battle_id, token = route
        self.arm_button.setChecked(False)
        if self._request_target(battle_id, token, point):
            self.target_message.setText('已提交新终点，等待路线校验。')
        else:
            self.target_message.setText('当前路线已变化，请重新选点。')
