"""Approved weekly-task controls; all gameplay stays in the background service."""
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QSpinBox,
                              QTableWidget, QTableWidgetItem, QVBoxLayout, QTabWidget, QWidget)

from .homeland_dialog import history_table, update_history
from .widgets import ghost_button, primary_button
from .widgets.common import muted
from .widgets.dialog import fit_dialog


class SeasonWeeklyWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self.service = context.season_weekly_service
        self.setWindowTitle('赛季彩金 · 每周任务后台挂机')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(12)
        title = QLabel('赛季彩金 · 每周任务后台挂机')
        title.setObjectName('PageTitle')
        layout.addWidget(title)
        layout.addWidget(muted('先进入有房间列表的普通频道；读取本周任务或手动勾选，等待自然结算并核对进度。'))
        self.pages = QTabWidget()
        selection_page, status_page = QWidget(), QWidget()
        selection, status = QVBoxLayout(selection_page), QVBoxLayout(status_page)
        for column in (selection, status):
            column.setContentsMargins(0, 12, 0, 0)
            column.setSpacing(12)
        self.pages.addTab(selection_page, '任务与模式')
        self.pages.addTab(status_page, '运行状态')
        layout.addWidget(self.pages, 1)
        self.source = QComboBox()
        self.source.addItem('自动读取赛季彩金每周成就', True)
        self.source.addItem('手动选择模式与目标场次', False)
        state = self.service.snapshot()
        settings = context.settings.get('season_weekly', {})
        self.source.setCurrentIndex(0 if settings.get('auto_read', True) else 1)
        selection.addWidget(self.source)
        self.table = QTableWidget(len(state['modes']), 4)
        self.table.setHorizontalHeaderLabels(['模式', '目标场次', '已确认 / 目标', '状态'])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setColumnWidth(1, 95)
        self.table.setColumnWidth(2, 130)
        self.table.setColumnWidth(3, 210)
        from PySide6.QtWidgets import QHeaderView
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setMinimumHeight(245)
        selection.addWidget(self.table)
        self.rows = {}
        configured = {int(key): value for key, value in settings.get('counts', {}).items()}
        for row, mode in enumerate(state['modes']):
            mode_id = mode['id']
            item = QTableWidgetItem(mode['label'])
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if mode_id in configured else Qt.Unchecked)
            item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self.table.setItem(row, 0, item)
            count = QSpinBox()
            count.setProperty('_layout_managed', True)
            count.setRange(1, 999)
            count.setValue(configured.get(mode_id, 3))
            count.setAlignment(Qt.AlignCenter)
            count.setFixedHeight(24)
            count.setStyleSheet('QSpinBox { min-height: 0; padding: 0 6px; }')
            holder = QWidget()
            count_layout = QHBoxLayout(holder)
            count_layout.setContentsMargins(12, 3, 12, 3)
            count_layout.setSpacing(0)
            count_layout.addWidget(count, 0, Qt.AlignCenter)
            self.table.setCellWidget(row, 1, holder)
            for column in (2, 3):
                cell = QTableWidgetItem('待同步')
                cell.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                cell.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, column, cell)
            self.rows[mode_id] = row, item, count
            count.valueChanged.connect(self.selection_changed)
        selection.addWidget(muted('默认每模式 3 场；实际任务可能要求 5 分钟，按服务器任务条件执行。'))
        self.history = history_table(['时间', '操作', '结果'])
        status.addWidget(self.history, 1)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status_label)
        controls = QHBoxLayout()
        controls.addWidget(primary_button('开始后台挂机', self.start))
        controls.addWidget(ghost_button('停止', self.stop))
        controls.addStretch(1)
        controls.addWidget(ghost_button('关闭面板', self.close))
        layout.addLayout(controls)
        self.source.currentIndexChanged.connect(self.selection_changed)
        self.table.itemChanged.connect(self.selection_changed)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        fit_dialog(self, width=760, height=560)

    def options(self):
        return {mode_id: count.value() for mode_id, (_row, item, count) in self.rows.items()
                if item.checkState() == Qt.Checked}, bool(self.source.currentData())

    def selection_changed(self, *_):
        counts, auto_read = self.options()
        previous = dict(self.context.settings.get('season_weekly', {}))
        previous.update(counts={str(key): value for key, value in counts.items()}, auto_read=auto_read)
        self.context.settings['season_weekly'] = previous
        self.context.save_settings()
        if self.service.snapshot()['running']:
            self.start()
        else:
            self.refresh()

    def start(self):
        counts, auto_read = self.options()
        try:
            self.service.start(counts, auto_read=auto_read)
        except (ValueError, RuntimeError, OSError) as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def stop(self):
        self.service.stop()
        self.refresh()

    def refresh(self):
        state = self.service.snapshot()
        auto_read = bool(self.source.currentData())
        previous = self.table.blockSignals(True)
        try:
            for mode in state['modes']:
                if mode['id'] not in self.rows:
                    continue
                row, item, count = self.rows[mode['id']]
                count.setEnabled(not auto_read and item.checkState() == Qt.Checked)
                self.table.item(row, 2).setText(f"{mode['completed']} / {mode['target']}")
                self.table.item(row, 3).setText(str(mode['status']))
        finally:
            self.table.blockSignals(previous)
        self.status_label.setText(str(state['status']))
        update_history(self.history, [(datetime.fromtimestamp(row['at']).strftime('%m-%d %H:%M:%S'),
            str(row['kind']), str(row['detail'])) for row in reversed(state['history'])])

    def dispose_panel(self):
        self._timer.stop()
        if self.context.season_weekly_window is self:
            self.context.season_weekly_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_season_weekly_window(context, parent=None):
    window = getattr(context, 'season_weekly_window', None)
    if window is None:
        window = SeasonWeeklyWindow(context, parent)
        context.season_weekly_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
