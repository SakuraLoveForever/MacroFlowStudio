"""普通角斗场扫荡窗口：状态、一次性/连续扫荡与日志。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout

from .widgets import Card, ghost_button, muted, primary_button, standard_button

MAX_LOG_LINES = 200


class NormalArenaWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self.service = context.normal_arena_service
        self.setWindowTitle('普通角斗场扫荡')
        self.resize(720, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        card = Card('运行状态')
        self.connection = QLabel('未挂接')
        self.floor = QLabel('—')
        self.result = QLabel('尚未扫荡')
        for caption, label in (('连接', self.connection), ('当前层', self.floor), ('上次结果', self.result)):
            row = QHBoxLayout()
            row.setSpacing(8)
            key = muted(caption)
            key.setMinimumWidth(64)
            row.addWidget(key)
            row.addWidget(label, 1)
            card.body_layout.addLayout(row)
        layout.addWidget(card)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.once_button = primary_button('扫荡一次', self._sweep_once)
        self.all_button = standard_button('连续扫荡', self._sweep_all)
        self.attach_button = standard_button('重新挂接', self._reattach)
        self.stop_button = ghost_button('停止', self._stop)
        for button in (self.once_button, self.all_button, self.attach_button, self.stop_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFont('Consolas', 9))
        self.log.setStyleSheet('background:#1e1f22;color:#c9d1d9;border:0;')
        layout.addWidget(self.log, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._poll)
        self.timer.start()
        self._poll()
        self.service.attach_async()

    def _append(self, text):
        self.log.appendPlainText(text)
        lines = self.log.blockCount()
        if lines > MAX_LOG_LINES:
            cursor = self.log.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            cursor.select(cursor.SelectionType.LineUnderCursor)
            cursor.removeSelectedText()
            cursor.deleteChar()

    def _poll(self):
        try:
            state = self.service.snapshot()
        except Exception as exc:
            self.connection.setText(f'状态不可用：{exc}')
            return
        self.connection.setText(
            f"已挂接 大厅 #{state['pid']} · 账号 {state['account']}"
            if state['connected'] and state['account'] else '未挂接')
        floor = state['floor']
        used, remaining = state['used'], state['remaining']
        self.floor.setText(
            f"第 {floor['floor']} 层（{floor['id']}） · 今日已扫 {used} / {state['raid_max']}"
            if floor is not None and used is not None else '—')
        self.result.setText(state['result'] or state['status'])
        busy = state['busy']
        for button in (self.once_button, self.all_button):
            button.setEnabled(not busy)
        self.stop_button.setEnabled(busy)

    def _sweep_once(self):
        self._start(1, 1)

    def _sweep_all(self):
        self._start(1, None)

    def _start(self, count, limit):
        try:
            self.service.sweep(count, limit=limit)
        except Exception as exc:
            self._append(f'[普通角斗场] 未能开始：{exc}')
            return
        self._append('[普通角斗场] 开始扫荡' if limit else '[普通角斗场] 开始连续扫荡')

    def _reattach(self):
        try:
            self.service.client.close()
        except Exception:
            pass
        self._append('[普通角斗场] 正在重新挂接大厅')
        self.service.attach_async()

    def _stop(self):
        self.service.stop()
        self._append('[普通角斗场] 已请求停止')

    def closeEvent(self, event):
        self.timer.stop()
        super().closeEvent(event)


def open_normal_arena_window(context, parent=None):
    window = getattr(context, 'normal_arena_window', None)
    if window is None:
        window = NormalArenaWindow(context, parent)
        context.normal_arena_window = window
    window.show()
    window.raise_()
    window.activateWindow()
    return window
