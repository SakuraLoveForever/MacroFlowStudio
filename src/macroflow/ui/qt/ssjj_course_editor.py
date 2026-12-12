"""Edit a whole challenge's numbered stops on its calibrated minimap."""
from __future__ import annotations

import ast
from copy import deepcopy
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from macroflow.core import storage
from macroflow.execution.ssjj_navigation_maps import load_navigation_minimap, resolve_navigation_surface

from .navigation_action_map import NavigationActionMapView
from .widgets import Card, NoticeBanner, standard_button
from .widgets.dialog import fit_dialog
from .widgets.numeric import numeric_field


_COURSES = {'titan': (62, '1002:62', '泰坦实验室'),
            'jueming': (83, '1003:83', '绝命突袭'),
            'lost_city': (100, '1004:100', '失落之城')}
_TASKS = {'red_door': '打红门', 'clear': '清小怪', 'boss': 'Boss 战'}


def challenge_course_source(path):
    """Recognize the two native entry calls without executing a Python document."""
    if path is None or Path(path).suffix.casefold() != '.py':
        return None
    try:
        tree = ast.parse(Path(path).read_bytes())
    except (OSError, SyntaxError, ValueError):
        return None
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if len(functions) != 1 or functions[0].name != 'main':
        return None
    main = functions[0]
    for node in tree.body:
        if node is main:
            continue
        if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            return None
    if (len(main.args.args) != 1 or main.args.posonlyargs or main.args.kwonlyargs
            or main.args.vararg or main.args.kwarg or main.decorator_list):
        return None
    body = main.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) != 2:
        return None
    calls = []
    for expression in body:
        if not isinstance(expression, ast.Expr) or not isinstance(expression.value, ast.Call):
            return None
        call = expression.value
        if (not isinstance(call.func, ast.Attribute) or not isinstance(call.func.value, ast.Name)
                or call.func.value.id != main.args.args[0].arg):
            return None
        calls.append(call)
    create, run = calls
    if create.func.attr != 'create_room' or run.func.attr != 'run_challenge_course':
        return None
    if create.args or len(run.args) != 1:
        return None
    try:
        course = ast.literal_eval(run.args[0])
        options = {keyword.arg: ast.literal_eval(keyword.value) for keyword in create.keywords}
        run_options = {keyword.arg: ast.literal_eval(keyword.value) for keyword in run.keywords}
    except (ValueError, TypeError):
        return None
    if type(course) is not str or course not in _COURSES:
        return None
    if (len(run_options) != len(run.keywords) or set(run_options) - {'start_from_nearest'}
            or type(run_options.get('start_from_nearest', False)) is not bool):
        return None
    map_id, mode, title = _COURSES[course]
    if options.get('mode') != mode or options.get('channel', 'challenge') != 'challenge':
        return None
    return course, map_id, title


def replace_station_task(document, number, index, task):
    """Change only the chosen task, retaining authored route metadata."""
    stations = document.setdefault('stations', [])
    station = next((item for item in stations if item['number'] == number), None)
    if station is None:
        station = {'number': number, 'tasks': []}
        stations.append(station)
        order = {point['number']: index for index, point in enumerate(document.get('points', []))}
        stations.sort(key=lambda item: order.get(item['number'], len(order)))
    tasks = station.setdefault('tasks', [])
    if task is None:
        if index < len(tasks):
            tasks.pop(index)
    elif index < len(tasks):
        tasks[index] = deepcopy(task)
    else:
        tasks.append(deepcopy(task))


def insert_station_point(document, after_number, position):
    points = document['points']
    number = max((point['number'] for point in points), default=0) + 1
    index = next((i + 1 for i, point in enumerate(points) if point['number'] == after_number), len(points))
    points.insert(index, {'number': number, 'position': list(position)})
    stations = document.setdefault('stations', [])
    stations.append({'number': number, 'tasks': []})
    order = {point['number']: i for i, point in enumerate(points)}
    stations.sort(key=lambda station: order[station['number']])
    return number


class CourseEditorDialog(QDialog):
    mapReady = Signal(object, str)
    surfaceReady = Signal(object, object, str)
    planReady = Signal(int, object, str)
    recordingUpdated = Signal(int, object, object)
    recordingFinished = Signal(int, object, str)

    def __init__(self, course, map_id, title, parent=None):
        super().__init__(parent)
        from macroflow.execution.ssjj_challenge_station_plan import load_station_document, seed_station_document

        self.course, self.map_id = course, map_id
        self.document = deepcopy(load_station_document(course, map_id=map_id) or seed_station_document(course))
        self._closed = self._loading = self._lookup_pending = False
        self._plan_revision = 0
        self._planning = False
        self._planned_legs = []
        self._record_stop = None
        self._record_revision = 0
        self._record_after = None
        self._observed_points = []
        self._observed_wave = None
        self._pick = None
        self.setWindowTitle(f'编辑自动寻路 · {title}')
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel(f'挑战 · {title}'))
        toolbar.addStretch(1)
        self.add_point = standard_button('＋ 在图上选点', lambda: self._set_pick('point'))
        toolbar.addWidget(self.add_point)
        self.remove_point = standard_button('删除选中点', self._remove_point)
        toolbar.addWidget(self.remove_point)
        self.record_button = standard_button('● 录制路线', self._toggle_recording)
        toolbar.addWidget(self.record_button)
        layout.addLayout(toolbar)
        columns = QHBoxLayout()
        columns.setSpacing(8)
        map_card = Card('小地图')
        self.map_view = NavigationActionMapView()
        self.map_view.setAccessibleName('关卡编号小地图')
        self.map_view.setMinimumHeight(375)
        self.map_view.pointClicked.connect(self._map_clicked)
        self.map_view.terminalClicked.connect(self._select_number)
        map_card.add(self.map_view)
        route_hint = QLabel('记录路线 · 点击编号编辑任务')
        route_hint.setObjectName('Muted')
        map_card.add(route_hint)
        columns.addWidget(map_card, 3)
        task_card = Card('到点任务')
        task_card.setMinimumWidth(300)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(['编号', '到点执行'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(self._selection_changed)
        task_card.add(self.table)
        fields = QWidget()
        self.form = QFormLayout(fields)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(6)
        self.required = QCheckBox('必经点')
        self.required.toggled.connect(self._required_changed)
        self.form.addRow(self.required)
        task_order = QHBoxLayout()
        self.task_order = QComboBox()
        self.task_order.currentIndexChanged.connect(self._load_task)
        task_order.addWidget(self.task_order, 1)
        task_order.addWidget(standard_button('＋', self._append_task))
        task_order.addWidget(standard_button('删除', self._remove_task))
        self.form.addRow('顺序', task_order)
        self.task_type = QComboBox()
        self.task_type.addItem('仅寻路', None)
        for key, label in _TASKS.items():
            self.task_type.addItem(label, key)
        self.task_type.currentIndexChanged.connect(self._type_changed)
        self.form.addRow('到点执行', self.task_type)
        self.target_button = standard_button('在小地图选红门', lambda: self._set_pick('target'))
        self.form.addRow('射击目标', self.target_button)
        self.target_z = QDoubleSpinBox()
        self.target_z.setRange(-1e7, 1e7)
        self.target_z.setDecimals(2)
        self.target_z.valueChanged.connect(self._target_height_changed)
        self.form.addRow('射击高度 Z', self.target_z)
        self.door_hint = QLabel('收到可攻击确认后开火，确认击破后继续寻路')
        self.door_hint.setWordWrap(True)
        self.door_hint.setObjectName('Muted')
        self.form.addRow(self.door_hint)
        self.clear_seconds = QDoubleSpinBox()
        self.clear_seconds.setRange(.1, float('inf'))
        self.clear_seconds.setSuffix(' 秒')
        self.clear_seconds.setValue(3)
        self.clear_seconds.valueChanged.connect(lambda value: self._change_task('no_mobs_seconds', value))
        self.form.addRow('持续无小怪', numeric_field(self.clear_seconds))
        self.boost_enabled = QCheckBox('Boss 前先拉加成一次')
        self.boost_enabled.toggled.connect(self._boost_changed)
        self.form.addRow(self.boost_enabled)
        self.before_script = QComboBox()
        self.before_script.addItem('请选择拉加成脚本', '')
        for path in sorted(storage.SCRIPTS_DIR.rglob('*.py')):
            self.before_script.addItem(path.stem, storage.display_path(path))
        self.before_script.currentIndexChanged.connect(self._script_changed)
        self.form.addRow('加成脚本', self.before_script)
        self.browse_script = standard_button('选择脚本文件…', self._browse_script)
        self.form.addRow(self.browse_script)
        self.boss_hint = QLabel('确认 Boss 出现后执行，收到本局结算后结束')
        self.boss_hint.setWordWrap(True)
        self.boss_hint.setObjectName('Muted')
        self.form.addRow(self.boss_hint)
        task_card.add(fields)
        columns.addWidget(task_card, 2)
        layout.addLayout(columns, 1)
        self.status = QLabel('点击小地图编号编辑到点任务')
        self.status.setObjectName('Muted')
        self.status.setWordWrap(True)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        self.save_button = buttons.addButton('保存路线', QDialogButtonBox.AcceptRole)
        self.save_button.setObjectName('Primary')
        self.save_button.clicked.connect(self._save)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self.mapReady.connect(self._map_ready)
        self.surfaceReady.connect(self._surface_ready)
        self.planReady.connect(self._plan_ready)
        self.recordingUpdated.connect(self._recording_updated)
        self.recordingFinished.connect(self._recording_finished)
        self.finished.connect(self._finish)
        self._refresh_points()
        self._start_map_load()
        fit_dialog(self, width=852, height=610)

    def _start_map_load(self):
        def read():
            try:
                chart, data = load_navigation_minimap(self.map_id)
                result, error = (chart, QImage.fromData(data)), ''
            except (OSError, RuntimeError, ValueError) as exc:
                result, error = None, str(exc)
            try:
                self.mapReady.emit(result, error)
            except RuntimeError:
                pass
        Thread(target=read, name='ssjj-course-map', daemon=True).start()

    def _toggle_recording(self):
        if self._record_stop is not None:
            self._record_stop.set()
            self.record_button.setEnabled(False)
            self.status.setText('正在结束录制并整理路线…')
            return
        self._record_revision += 1
        revision = self._record_revision
        self._record_stop = stopped = Event()
        point = self._point()
        self._record_after = point['number'] if point else None
        self.record_button.setText('■ 停止录制')
        self.add_point.setEnabled(False)
        self.remove_point.setEnabled(False)
        self.status.setText('正在连接当前地图的对局，连续采集点位…')

        def record():
            points, error = (), ''
            try:
                from importlib import import_module
                from macroflow.execution.memory_plugin import import_plugin
                from macroflow.execution.ssjj_challenge_recording import ChallengeRecorder

                plugin = import_plugin()
                pve = import_module(f'{plugin.__name__}.ssjj_pve')
                with plugin.SSJJReader() as reader:
                    recorder = ChallengeRecorder(reader, pve, self.map_id)
                    recorder.start()
                    last_update = 0
                    while not stopped.wait(.1):
                        sample = recorder.sample()
                        if sample is not None and (sample.markers or monotonic() - last_update >= .5):
                            last_update = monotonic()
                            self.recordingUpdated.emit(revision, recorder.points, recorder.wave)
                    points = recorder.stop()
            except Exception as exc:
                error = str(exc)
            try:
                self.recordingFinished.emit(revision, points, error)
            except RuntimeError:
                pass

        Thread(target=record, name='ssjj-course-recording', daemon=True).start()

    def _recording_updated(self, revision, points, wave):
        if self._closed or revision != self._record_revision:
            return
        self._observed_points = [point for point in points if point.markers]
        self._observed_wave = wave
        self.status.setText(f'录制中 · {len(points)} 个采样点' + (f' · 第 {wave} 波' if wave is not None else ' · 波次待识别'))
        self._draw_map()

    def _recording_finished(self, revision, points, error):
        if self._closed or revision != self._record_revision:
            return
        self._record_stop = None
        self.record_button.setEnabled(True)
        self.record_button.setText('● 录制路线')
        self.add_point.setEnabled(True)
        self.remove_point.setEnabled(True)
        if error:
            self.status.setText(f'录制未保存：{error}')
            return
        after = self._record_after
        for point in points:
            if point.on_ground:
                after = insert_station_point(self.document, after, point.position)
            if point.markers:
                self.document.setdefault('observations', []).append({
                    'position': list(point.position), 'wave': point.wave,
                    'markers': [{'kind': marker.kind, 'source': marker.source} for marker in point.markers],
                })
        self._observed_points = []
        self._refresh_points(after)
        self._replan()

    def _map_ready(self, result, error):
        if self._closed:
            return
        if result is not None:
            chart, image = result
            try:
                self.map_view.set_chart(chart)
                self.map_view.set_decoded_image(image)
            except ValueError as exc:
                error = str(exc)
        if error:
            self.banner.show_message(error, 'error')
        self._draw_map()
        if result is not None and not error:
            self._replan()

    def _replan(self):
        self._plan_revision += 1
        self._planned_legs = []
        self._draw_map()
        if not self._planning:
            self._launch_plan()

    def _launch_plan(self):
        from macroflow.execution.ssjj_challenge_station_plan import preview_station_legs

        self._planning = True
        revision, document = self._plan_revision, deepcopy(self.document)
        self.status.setText('正在重新规划编号之间的路线…')
        def plan():
            try:
                legs, error = preview_station_legs(self.course, document), ''
            except (OSError, RuntimeError, ValueError) as exc:
                legs, error = [], str(exc)
            try:
                self.planReady.emit(revision, legs, error)
            except RuntimeError:
                pass
        Thread(target=plan, name='ssjj-course-route', daemon=True).start()

    def _plan_ready(self, revision, legs, error):
        self._planning = False
        if self._closed:
            return
        if revision != self._plan_revision:
            self._launch_plan()
            return
        self._planned_legs = legs
        failures = [leg for leg in legs if leg.get('error')]
        if error:
            self.status.setText(f'路线尚未规划：{error}')
        elif failures:
            self.status.setText('未规划路段：' + '、'.join(f'#{leg["start"]} 到 #{leg["end"]}' for leg in failures))
        else:
            self.status.setText('编号之间的路线已重新规划')
        self._draw_map()

    def _point(self):
        row = self.table.currentRow()
        points = self.document['points']
        return points[row] if 0 <= row < len(points) else None

    def _station(self):
        point = self._point()
        return next((station for station in self.document['stations'] if point and station['number'] == point['number']), None)

    def _task(self):
        station, index = self._station(), self.task_order.currentIndex()
        tasks = station.get('tasks', []) if station else []
        return tasks[index] if 0 <= index < len(tasks) else None

    def _refresh_points(self, number=None):
        self._loading = True
        points = self.document['points']
        self.table.setRowCount(len(points))
        for row, point in enumerate(points):
            station = next((item for item in self.document['stations'] if item['number'] == point['number']), {})
            text = '、'.join(_TASKS.get(task['type'], task['type']) for task in station.get('tasks', [])) or '仅寻路'
            for column, value in enumerate((f'#{point["number"]:02}', text)):
                self.table.setItem(row, column, QTableWidgetItem(value))
            self.table.item(row, 0).setToolTip(' / '.join(f'{value:.2f}' for value in point['position']))
        if points:
            row = next((i for i, point in enumerate(points) if point['number'] == number), 0)
            self.table.setCurrentCell(row, 0)
        self._loading = False
        self._selection_changed()

    def _selection_changed(self, *_args):
        if self._loading:
            return
        self._loading = True
        point = self._point()
        self.required.setEnabled(point is not None)
        self.required.setChecked(bool(point and point.get('required')))
        self.task_order.clear()
        station = self._station()
        for index, task in enumerate(station.get('tasks', []) if station else []):
            self.task_order.addItem(f'{index + 1}. {_TASKS.get(task["type"], task["type"])}')
        self._loading = False
        self._load_task()
        self._draw_map()

    def _load_task(self, *_args):
        if self._loading:
            return
        self._loading = True
        task = self._task() or {}
        kind = task.get('type')
        self.task_type.setEnabled(self._point() is not None)
        self.task_type.setCurrentIndex(max(0, self.task_type.findData(kind)))
        self.clear_seconds.setValue(task.get('no_mobs_seconds', 3))
        enabled = bool(task.get('boost_enabled', False))
        self.boost_enabled.setChecked(enabled)
        script = task.get('before_script', '')
        index = self.before_script.findData(script)
        if script and index < 0:
            self.before_script.addItem(Path(script).stem, script)
            index = self.before_script.count() - 1
        self.before_script.setCurrentIndex(max(0, index))
        self.before_script.setEnabled(enabled)
        self.browse_script.setEnabled(enabled)
        target = self.document.get('targets', {}).get(task.get('target'))
        self.target_z.setValue(target[2] if target else 0)
        for widget in (self.target_button, self.target_z, self.door_hint):
            self._show_field(widget, kind == 'red_door')
        self._show_field(self.clear_seconds, kind == 'clear')
        for widget in (self.boost_enabled, self.before_script, self.browse_script, self.boss_hint):
            self._show_field(widget, kind == 'boss')
        self._loading = False
        self._draw_map()

    def _show_field(self, widget, visible):
        widget.setVisible(visible)
        label = self.form.labelForField(widget)
        if label is not None:
            label.setVisible(visible)

    def _type_changed(self):
        if self._loading or self._point() is None:
            return
        kind = self.task_type.currentData()
        task = {'type': kind}
        if kind == 'boss':
            task['boost_enabled'] = False
        if kind == 'clear':
            task['no_mobs_seconds'] = 3
        self._replace_task(task if kind else None)

    def _replace_task(self, task):
        point = self._point()
        if point is None:
            return
        index = max(0, self.task_order.currentIndex())
        replace_station_task(self.document, point['number'], index, task)
        self._refresh_points(point['number'])
        if self.task_order.count():
            self.task_order.setCurrentIndex(min(index, self.task_order.count() - 1))

    def _change_task(self, key, value):
        if self._loading or self._task() is None:
            return
        self._task()[key] = value

    def _append_task(self):
        point = self._point()
        if point is None:
            return
        station = self._station()
        count = len(station.get('tasks', [])) if station else 0
        replace_station_task(self.document, point['number'], count, {'type': 'clear', 'no_mobs_seconds': 3})
        self._refresh_points(point['number'])
        self.task_order.setCurrentIndex(count)

    def _remove_task(self):
        self._replace_task(None)

    def _required_changed(self, value):
        if not self._loading and self._point() is not None:
            self._point()['required'] = value
            self._replan()

    def _boost_changed(self, value):
        self._change_task('boost_enabled', value)
        self.before_script.setEnabled(value)
        self.browse_script.setEnabled(value)

    def _script_changed(self):
        self._change_task('before_script', self.before_script.currentData() or '')

    def _browse_script(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择拉加成脚本', str(storage.SCRIPTS_DIR), 'Python 脚本 (*.py)')
        if path:
            value = storage.display_path(Path(path))
            index = self.before_script.findData(value)
            if index < 0:
                self.before_script.addItem(Path(path).stem, value)
                index = self.before_script.count() - 1
            self.before_script.setCurrentIndex(index)

    def _set_pick(self, kind):
        self._pick = kind
        self.map_view.set_inserting_points(True)
        self.status.setText('在图上选择站位' if kind == 'point' else '在图上选择红门射击目标，并确认楼层')

    def _map_clicked(self, x, y):
        chart = self.map_view.chart
        if self._lookup_pending or self._pick is None or chart is None:
            return
        xy = chart.unproject((x, y))
        if xy is None:
            return
        kind = self._pick
        number = self._point()['number'] if self._point() else None
        task_index = self.task_order.currentIndex()
        if kind == 'target':
            task = self._task()
            if task is None or task.get('type') != 'red_door':
                return
            old = self.document.get('targets', {}).get(task.get('target'))
            height = old[2] if old is not None else self._point()['position'][2]
            self._surface_ready((kind, number, task_index), [(*xy, height)], '')
            return
        self._lookup_pending = True
        def lookup():
            try:
                points, error = resolve_navigation_surface(self.map_id, xy), ''
            except (OSError, RuntimeError, ValueError) as exc:
                points, error = (), str(exc)
            try:
                self.surfaceReady.emit((kind, number, task_index), points, error)
            except RuntimeError:
                pass
        Thread(target=lookup, name='ssjj-course-point', daemon=True).start()

    def _surface_ready(self, request, points, error):
        self._lookup_pending = False
        if self._closed:
            return
        if error or not points:
            self.banner.show_message(error or '此处没有可站立的位置', 'warning')
            return
        point = points[0]
        if len(points) > 1:
            labels = [f'Z {value[2]:.2f}' for value in points]
            choice, accepted = QInputDialog.getItem(self, '选择楼层', '该位置存在多个楼层', labels, 0, False)
            if not accepted:
                return
            point = points[labels.index(choice)]
        kind, number, index = request
        if kind == 'point':
            number = insert_station_point(self.document, number, point)
        else:
            station = next((item for item in self.document['stations'] if item['number'] == number), None)
            if station is None or not 0 <= index < len(station['tasks']):
                return
            if station['tasks'][index].get('type') != 'red_door':
                return
            key = f'door-{number}-{index + 1}'
            self.document.setdefault('targets', {})[key] = list(point)
            station['tasks'][index]['target'] = key
        self._pick = None
        self.map_view.set_inserting_points(False)
        self._refresh_points(number)
        if kind == 'target':
            self.task_order.setCurrentIndex(index)
            self.status.setText('射击目标已修改，保存路线后生效')
        else:
            self._replan()

    def _target_height_changed(self, value):
        if self._loading:
            return
        task = self._task()
        target = self.document.get('targets', {}).get(task.get('target')) if task else None
        if target is not None:
            target[2] = value
            self._draw_map()

    def _remove_point(self):
        point = self._point()
        if point is None:
            return
        self.document['points'].remove(point)
        self.document['stations'] = [item for item in self.document['stations'] if item['number'] != point['number']]
        self._refresh_points()
        self._replan()

    def _select_number(self, number):
        for row, point in enumerate(self.document['points']):
            if point['number'] == number:
                self.table.setCurrentCell(row, 0)
                break

    def _draw_map(self):
        if self.map_view.chart is None or self.map_view.image.isNull():
            return
        points = self.document['points']
        self.map_view.redraw((), mark_points=False)
        # A failed connector has no confirmed path to draw. The station markers
        # remain available so the user can choose another point or transition.
        route = QPainterPath()
        for leg in self._planned_legs:
            if leg.get('error'):
                continue
            for i, point in enumerate(leg.get('points', [])):
                pixel = self.map_view.chart.project(point)
                if i == 0:
                    route.moveTo(*pixel)
                else:
                    route.lineTo(*pixel)
        item = self.map_view.scene().addPath(route, QPen(QColor('#609ec2'), 2))
        item.setZValue(1)
        self.map_view._route_items.append(item)
        self.map_view.set_source_graph(({point['number']: tuple(point['position']) for point in points}, []))
        layer = self.map_view._source_layer
        if layer is not None:
            selected = self._point()
            unplanned = {leg['end'] for leg in self._planned_legs if leg.get('error')}
            for marker in layer.childItems():
                number = marker.data(0)
                if type(number) is int:
                    marker.setRect(-9, -9, 18, 18)
                    if selected and number == selected['number']:
                        marker.setPen(QPen(QColor('#fff1b0'), 2))
                        marker.setBrush(QBrush(QColor('#ad7840')))
                    elif number in unplanned:
                        marker.setPen(QPen(QColor('#f0a4a4'), 2))
                        marker.setBrush(QBrush(QColor('#703c43')))
                    label = self.map_view.scene().addSimpleText(f'{number:02}')
                    label.setParentItem(marker)
                    label.setBrush(QColor('#d8f0ff'))
                    bounds = label.boundingRect()
                    label.setPos(-bounds.width() / 2, -bounds.height() / 2)
        task = self._task()
        target = self.document.get('targets', {}).get(task.get('target')) if task else None
        if target:
            x, y = self.map_view.chart.project(target)
            item = self.map_view.scene().addPolygon(QPolygonF([QPointF(x, y - 6), QPointF(x + 6, y),
                                                              QPointF(x, y + 6), QPointF(x - 6, y)]),
                                                  QPen(QColor('#ffd9a2'), 1), QBrush(QColor('#ce8c51')))
            item.setZValue(4)
            self.map_view._route_items.append(item)
        annotations = list(self.document.get('observations', []))
        annotations.extend({'position': point.position, 'wave': point.wave,
                            'markers': [{'kind': marker.kind, 'source': marker.source} for marker in point.markers]}
                           for point in self._observed_points)
        for annotation in annotations:
            kinds = {marker['kind'] for marker in annotation.get('markers', [])}
            label = None
            if kinds.intersection(('door_active', 'door_inactive', 'door_break')):
                state = '已击破' if 'door_break' in kinds else '可攻击' if 'door_active' in kinds else '未激活'
                label = f'门事件 · {state} · 观测点'
            elif 'wave' in kinds and annotation.get('wave') is not None:
                label = f'第 {annotation["wave"]} 波 · 观测点'
            if label:
                text = self.map_view.scene().addSimpleText(label)
                text.setBrush(QColor('#ffd9a2'))
                text.setPos(*self.map_view.chart.project(annotation['position']))
                text.setZValue(5)
                text.setToolTip('来源：录制时的 PveMessageData，标注收到消息时的角色位置')
                self.map_view._route_items.append(text)

    def _save(self):
        from macroflow.execution.ssjj_challenge_station_plan import save_station_document
        if self._lookup_pending or self._planning or self._record_stop is not None:
            self.banner.show_message('请先结束录制并等待楼层查询和路线规划结束', 'warning')
            return
        try:
            save_station_document(self.course, self.document, map_id=self.map_id)
        except (OSError, RuntimeError, ValueError) as exc:
            self.banner.show_message(str(exc), 'error')
            return
        self.accept()

    def _finish(self, *_args):
        self._closed = True
        if self._record_stop is not None:
            self._record_stop.set()
