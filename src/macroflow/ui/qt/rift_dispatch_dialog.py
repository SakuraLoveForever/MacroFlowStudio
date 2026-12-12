"""Approved expedition overview. Closing it leaves the resident service running."""
from datetime import datetime
import math

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QHeaderView, QSizePolicy, QVBoxLayout

from .homeland_dialog import history_table, update_history
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_scroll, set_plugin_action


def dispatch_rows(state):
    result = []
    now = state.get('server_now')
    for index, row in enumerate(state['rows'], 1):
        finish = row.get('finish_at')
        stamp = datetime.fromtimestamp(finish).strftime('%m-%d %H:%M:%S') if finish else '待同步'
        if now is None or finish is None:
            status = '已保存 · 等待后台同步'
        else:
            remaining = max(0, math.ceil(finish - now))
            hours, rest = divmod(remaining, 3600)
            minutes, seconds = divmod(rest, 60)
            status = f'派遣中 · 剩余 {hours:02}:{minutes:02}:{seconds:02}' if remaining else '已完成 · 等待领取'
        result.append((str(index), row['name'], str(row['count']), stamp, status))
    return result


class RiftDispatchWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context, self.service = context, context.rift_dispatch_service
        self.setWindowTitle('次元裂隙 · 后台自动派遣')
        layout = QVBoxLayout(self)
        layout.addWidget(muted('从后面的关卡向前尝试，符合条件即派遣，完成后领取并继续派遣。'))
        scroll, column = plugin_scroll()
        teams = Card('当前队伍', '普通关卡每队 100 次，精英关卡按可用钥匙数且最多 100 次。条件不符或次数不足则跳过。')
        self.table = history_table(['队伍', '关卡', '次数', '预计完成时间', '运行状态'])
        self.table.setMinimumHeight(120)
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.table.verticalHeader().setDefaultSectionSize(26)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 52)
        self.table.setColumnWidth(2, 52)
        self.table.setColumnWidth(3, 140)
        teams.add(self.table, 1)
        column.addWidget(teams, 1)
        self.recent = muted('')
        self.recent.setTextFormat(Qt.PlainText)
        column.addWidget(self.recent)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setToolTip('关闭面板后继续派遣。软件重启后先同步保存的派遣记录，再继续领取和派遣。')
        layout.addWidget(scroll, 1)
        controls = QHBoxLayout()
        controls.addWidget(self.status_label, 1)
        controls.addWidget(ghost_button('刷新状态', self.service.request_refresh))
        self.start_button = primary_button('开始自动派遣', self.toggle)
        controls.addWidget(self.start_button)
        controls.addWidget(ghost_button('关闭面板', self.close))
        layout.addLayout(controls)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        fit_plugin_dialog(self, width=648, height=376)

    def toggle(self):
        try:
            if self.service.snapshot()['running']:
                self.service.stop()
            else:
                self.service.start()
        except (OSError, ValueError, RuntimeError) as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def refresh(self):
        state = self.service.snapshot()
        update_history(self.table, dispatch_rows(state))
        self.status_label.setText(state['status'])
        set_plugin_action(self.start_button, '停止自动派遣' if state['running'] else '开始自动派遣',
                          stopping=state['running'])
        if state['history']:
            last = state['history'][-1]
            self.recent.setText('最近记录：' + datetime.fromtimestamp(last['at']).strftime('%m-%d %H:%M:%S')
                                + '  ' + last['detail'])
        else:
            self.recent.setText('最近记录：待同步')

    def dispose_panel(self):
        self._timer.stop()
        if self.context.rift_dispatch_window is self:
            self.context.rift_dispatch_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_rift_dispatch_window(context, parent=None):
    window = getattr(context, 'rift_dispatch_window', None)
    if window is None:
        window = RiftDispatchWindow(context, parent)
        context.rift_dispatch_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
