"""Weekly participation controls; native clicks require an explicit route choice."""
from __future__ import annotations

import json
from pathlib import Path

import psutil
import pywintypes
from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QRadioButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from macroflow.execution.weekly_routes import WeeklyRoutes, _surface
from macroflow.execution.adventure_recovery import game_processes
from .widgets.common import muted, primary_button, standard_button
from .widgets.plugin_dialog import fit_plugin_dialog


def route_ready(routes, modes):
    """Only the remaining modes need a route; unknown progress still requires one."""
    needed = {row['id'] for row in modes
              if row['target'] and (row['done'] is None or row['done'] < row['target'])}
    return bool(modes) and routes is not None and needed <= routes.modes


def table_values(row, routes):
    done = row['done']
    return (row['label'], f"{row['min_seconds'] / 60:g} 分钟",
            '待同步' if done is None else f"{done} / {row['target']}",
            row['reward'], '已标定' if routes and row['id'] in routes.modes else '未标定')


class WeeklyRouteCalibration(QDialog):
    """Explicit cursor sampling only; never dispatch mouse or keyboard input."""

    def __init__(self, modes, parent=None):
        super().__init__(parent)
        lobbies = game_processes({'airlobbypreloader.exe'})
        if len(lobbies) != 1:
            raise RuntimeError('请只保留一个已登录的游戏大厅')
        self.identity, self.surface = _surface(lobbies[0].pid)
        self.modes = list(modes)
        if not self.modes:
            raise ValueError('当前没有需要标定的模式')
        self.index, self.steps, self.recorded = 0, [], {}
        self.saved_path = None
        self.setWindowTitle('标定进房路线')
        self.resize(660, 274)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        self.heading = QLabel()
        self.heading.setObjectName('PageTitle')
        layout.addWidget(self.heading)
        tip = muted('从固定大厅页面开始，将鼠标移到目标按钮上，按回车记录坐标。\n'
                    '记录后自行进入下一页，直到最后一个参战按钮。标定不会自动点击。')
        tip.setWordWrap(True)
        layout.addWidget(tip)
        line = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        line.addWidget(self.summary, 1)
        line.addWidget(QLabel('点击后等待'))
        self.delay = QDoubleSpinBox()
        self.delay.setRange(0, 300)
        self.delay.setDecimals(1)
        self.delay.setValue(1)
        self.delay.setSuffix(' 秒')
        self.delay.setAccessibleName('点击后等待秒数')
        line.addWidget(self.delay)
        layout.addLayout(line)
        self.notice = muted('仅在本窗口获得键盘焦点时记录；不采集全局输入。')
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        self.undo_button = standard_button('撤销上一步', self.undo)
        actions.addWidget(self.undo_button)
        actions.addStretch()
        actions.addWidget(standard_button('取消', self.reject))
        self.next_button = primary_button('下一模式', self.next_mode)
        actions.addWidget(self.next_button)
        layout.addLayout(actions)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.capture_shortcut = QShortcut(QKeySequence(Qt.Key_Return), self)
        self.capture_shortcut.setContext(Qt.WindowShortcut)
        self.capture_shortcut.activated.connect(self.capture)
        self.cancel_shortcut = QShortcut(QKeySequence('F12'), self)
        self.cancel_shortcut.activated.connect(self.reject)
        self.refresh()

    def refresh(self):
        mode = self.modes[self.index]
        self.heading.setText(f"{self.index + 1} / {len(self.modes)}    {mode['label']}")
        last = f"；上一步 ({self.steps[-1]['x']}, {self.steps[-1]['y']})" if self.steps else ''
        self.summary.setText(f'已记录 {len(self.steps)} 步{last}')
        self.undo_button.setEnabled(bool(self.steps))
        self.next_button.setEnabled(bool(self.steps))
        self.next_button.setText('保存路线' if self.index == len(self.modes) - 1 else '下一模式')

    def capture(self):
        import win32gui
        try:
            _, surface = _surface(self.identity[0], self.identity, self.surface.hwnd,
                                  self.surface.client_size)
            x, y = win32gui.ScreenToClient(surface.hwnd, win32gui.GetCursorPos())
            if not 0 <= x < surface.client_size[0] or not 0 <= y < surface.client_size[1]:
                raise ValueError('鼠标不在大厅客户区内；本次未记录')
            self.steps.append(dict(x=x, y=y, wait=self.delay.value()))
            self.notice.setText('坐标已记录；请自行推进游戏页面。')
            self.refresh()
        except (RuntimeError, ValueError, OSError, psutil.Error, pywintypes.error) as exc:
            self.notice.setText(str(exc))

    def undo(self):
        if self.steps:
            self.steps.pop()
        self.refresh()

    def next_mode(self):
        if not self.steps:
            return
        self.recorded[str(self.modes[self.index]['id'])] = list(self.steps)
        if self.index < len(self.modes) - 1:
            self.index += 1
            self.steps = []
            self.notice.setText('请先回到相同的大厅起始页，再标定下一个模式。')
            self.refresh()
            return
        filename, _ = QFileDialog.getSaveFileName(self, '另存为新路线文件', '', 'JSON 路线 (*.json)')
        if not filename:
            return
        path = Path(filename)
        try:
            data = dict(version=1, client_size=list(self.surface.client_size), modes=self.recorded)
            with path.open('x', encoding='utf8') as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
                file.write('\n')
            WeeklyRoutes(path)
        except (OSError, ValueError) as exc:
            self.notice.setText(f'保存失败，未覆盖旧文件：{exc}')
            return
        self.saved_path = path
        self.accept()


class ParticipationWeeklyWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.context, self.session = context, context.weekly_session
        self.routes = None
        self.calibration = None
        self._closed = False
        self.setWindowTitle('周成就挂机')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        title = QHBoxLayout()
        heading = QLabel('周成就挂机')
        heading.setObjectName('PageTitle')
        title.addWidget(heading)
        title.addStretch()
        self.status = muted('尚未同步')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        title.addWidget(self.status, 1)
        layout.addLayout(title)
        top = QHBoxLayout()
        self.period = muted('本周任务 · 待同步')
        top.addWidget(self.period, 1)
        self.sync_button = standard_button('同步进度', self.sync)
        top.addWidget(self.sync_button)
        layout.addLayout(top)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['模式', '每场最低时长', '参与进度', '奖励', '进房路线'])
        self.table.setAccessibleName('本周三场成就进度')
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table, 1)
        routes = QHBoxLayout()
        routes.addWidget(QLabel('进房路线'))
        self.route_label = muted('尚未选择')
        self.route_label.setTextFormat(Qt.PlainText)
        routes.addWidget(self.route_label, 1)
        self.import_button = standard_button('导入路线', self.import_route)
        self.calibrate_button = standard_button('标定路线', self.calibrate)
        routes.addWidget(self.import_button)
        routes.addWidget(self.calibrate_button)
        layout.addLayout(routes)
        choices = QHBoxLayout()
        choices.addWidget(QLabel('运行方式'))
        self.tracking = QRadioButton('仅同步和领奖（无点击）')
        self.automatic = QRadioButton('自动进房并领奖（后台定点点击）')
        self.tracking.setChecked(True)
        self.automatic.toggled.connect(self.refresh)
        choices.addWidget(self.tracking)
        choices.addWidget(self.automatic)
        choices.addStretch()
        layout.addLayout(choices)
        self.notice = muted('进房尚不能保证全程无点击。无点击模式不会回退到坐标操作。运行中按 F12 停止。')
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.PlainText)
        layout.addWidget(self.notice)
        actions = QHBoxLayout()
        actions.addStretch()
        self.stop_button = standard_button('停止', self.stop)
        self.start_button = primary_button('开始挂机', self.start)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.start_button)
        layout.addLayout(actions)
        stored = context.settings.get('participation_weekly', {}).get('route_path')
        if stored:
            try:
                self.set_route(stored, persist=False)
            except (OSError, ValueError) as exc:
                self.notice.setText(f'上次路线不可用，请重新导入：{exc}')
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        context.playbackEvent.connect(self.playback_event, Qt.QueuedConnection)
        self.refresh()

    @Slot(dict)
    def playback_event(self, event):
        if not self._closed and event.get('kind') == 'stopped':
            self.stop()

    def set_route(self, path, *, persist=True):
        routes = WeeklyRoutes(path)
        self.routes = routes
        self.route_label.setText(Path(path).name)
        self.route_label.setToolTip(str(Path(path).resolve()))
        if persist:
            options = dict(self.context.settings.get('participation_weekly', {}))
            options['route_path'] = str(Path(path).resolve())
            self.context.settings['participation_weekly'] = options
            self.context.save_settings()
        self.refresh()

    def import_route(self):
        filename, _ = QFileDialog.getOpenFileName(self, '导入进房路线', '', 'JSON 路线 (*.json)')
        if filename:
            try:
                self.set_route(filename)
            except (OSError, ValueError) as exc:
                self.notice.setText(f'路线不可用：{exc}')

    def calibrate(self):
        try:
            modes = [row for row in self.session.snapshot()['modes'] if row['target']]
            dialog = WeeklyRouteCalibration(modes, self)
        except (RuntimeError, ValueError, OSError, psutil.Error, pywintypes.error) as exc:
            self.notice.setText(str(exc))
            return
        self.calibration = dialog
        def finished(result):
            self.calibration = None
            if result == QDialog.Accepted and dialog.saved_path:
                try:
                    self.set_route(dialog.saved_path)
                except (OSError, ValueError) as exc:
                    self.notice.setText(str(exc))
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()

    def sync(self):
        try:
            self.session.sync()
        except RuntimeError as exc:
            self.notice.setText(str(exc))
        self.refresh()

    def start(self):
        snapshot = self.session.snapshot()
        if self.automatic.isChecked() and not route_ready(self.routes, snapshot['modes']):
            self.notice.setText('请先标定或导入所有未完成模式的路线。')
            return
        try:
            self.session.start(routes=self.routes if self.automatic.isChecked() else None)
        except (RuntimeError, ValueError, OSError) as exc:
            self.notice.setText(str(exc))
        self.refresh()

    def stop(self):
        self.session.stop()
        if self.calibration is not None:
            self.calibration.reject()
        self.refresh()

    def refresh(self, *_):
        snapshot = self.session.snapshot()
        modes, running = snapshot['modes'], snapshot['running']
        occupied = running or snapshot.get('busy', False)
        self.status.setText(snapshot['status'])
        self.period.setText('本周任务 · ' + (snapshot['period'] or '待同步'))
        self.table.setRowCount(len(modes))
        for index, row in enumerate(modes):
            for column, text in enumerate(table_values(row, self.routes)):
                item = self.table.item(index, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(index, column, item)
                item.setText(text)
                item.setToolTip(text)
        self.sync_button.setEnabled(not occupied)
        self.import_button.setEnabled(not occupied)
        self.calibrate_button.setEnabled(not occupied and bool(modes))
        self.tracking.setEnabled(not occupied)
        self.automatic.setEnabled(not occupied)
        self.stop_button.setEnabled(occupied or self.calibration is not None)
        self.start_button.setEnabled(not occupied and bool(modes) and
                                     (not self.automatic.isChecked() or route_ready(self.routes, modes)))

    def cleanup(self):
        if not self._closed:
            self._closed = True
            self.timer.stop()
            self.stop()
            self.context.playbackEvent.disconnect(self.playback_event)
            if getattr(self.context, 'participation_weekly_window', None) is self:
                self.context.participation_weekly_window = None

    def done(self, result):
        self.cleanup()
        super().done(result)

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)


def open_participation_weekly_window(context, parent=None):
    window = getattr(context, 'participation_weekly_window', None)
    if window is None:
        window = ParticipationWeeklyWindow(context, parent)
        context.participation_weekly_window = window
        fit_plugin_dialog(window, width=660, height=454)
    window.show()
    window.raise_()
    window.refresh()
    return window
