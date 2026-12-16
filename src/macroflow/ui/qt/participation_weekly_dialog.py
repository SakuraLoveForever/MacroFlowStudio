"""Weekly participation controls; native communication never falls back to clicks."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QRadioButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .widgets.common import muted, primary_button, standard_button
from .widgets.plugin_dialog import fit_plugin_dialog


def table_values(row):
    done = row['done']
    progress = '待同步' if done is None else f"{done} / {row['target']}"
    return (row['label'], f"{row['min_seconds'] // 60} 分钟", progress,
            row['reward'], row['step'])


class ParticipationWeeklyWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.context, self.session = context, context.weekly_session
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
        self.table.setHorizontalHeaderLabels(['模式', '每场最低时长', '参与进度', '奖励', '当前步骤'])
        self.table.setAccessibleName('本周三场成就进度')
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table, 1)
        choices = QHBoxLayout()
        choices.addWidget(QLabel('运行方式'))
        self.tracking = QRadioButton('仅同步和领奖')
        self.automatic = QRadioButton('自动进房并领奖（原生通信）')
        self.tracking.setChecked(True)
        self.automatic.toggled.connect(self.refresh)
        choices.addWidget(self.tracking)
        choices.addWidget(self.automatic)
        choices.addStretch()
        layout.addLayout(choices)
        self.notice = muted('原生模式：允许注入；不识图、不发送键鼠，不回退到坐标点击。\n以真实结算和服务端进度确认完成；F12 停止。')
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
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        context.playbackEvent.connect(self.playback_event, Qt.QueuedConnection)
        self.refresh()

    @Slot(dict)
    def playback_event(self, event):
        if not self._closed and event.get('kind') == 'stopped':
            self.stop()

    def sync(self):
        try:
            self.session.sync()
        except RuntimeError as exc:
            self.notice.setText(str(exc))
        self.refresh()

    def start(self):
        try:
            if self.automatic.isChecked():
                self.session.start(native=True)
            else:
                self.session.start()
        except (RuntimeError, ValueError, OSError) as exc:
            self.notice.setText(str(exc))
        self.refresh()

    def stop(self):
        self.session.stop()
        self.refresh()

    def refresh(self, *_):
        snapshot = self.session.snapshot()
        modes, running = snapshot['modes'], snapshot['running']
        occupied = running or snapshot.get('busy', False)
        self.status.setText(snapshot['status'])
        self.period.setText('本周任务 · ' + (snapshot['period'] or '待同步'))
        self.table.setRowCount(len(modes))
        for index, row in enumerate(modes):
            for column, text in enumerate(table_values(row)):
                item = self.table.item(index, column)
                if item is None:
                    item = QTableWidgetItem()
                    self.table.setItem(index, column, item)
                item.setText(text)
                item.setToolTip(text)
        self.sync_button.setEnabled(not occupied)
        self.tracking.setEnabled(not occupied)
        self.automatic.setEnabled(not occupied)
        self.stop_button.setEnabled(occupied)
        self.start_button.setEnabled(not occupied and bool(modes))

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
