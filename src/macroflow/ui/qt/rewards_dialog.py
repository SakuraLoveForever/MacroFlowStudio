"""奖励一键领取：独立勾选，后台执行，选择自动保存。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QSizePolicy,
    QTabWidget, QVBoxLayout, QWidget,
)

from macroflow.services.rewards import DAILY_REWARD_OPTIONS, REWARD_OPTIONS
from .homeland_dialog import history_table, update_history
from .widgets import Card, danger_button, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_page


def _reward_status_rows(snapshot: dict) -> list[tuple[str, str]]:
    selected = snapshot['selection']
    if snapshot['pid'] is None:
        connection = snapshot['reason'] or '等待游戏大厅进程'
    else:
        connection = f"已挂接大厅 PID {snapshot['pid']}"
        if not snapshot['ready']:
            connection += '；' + (snapshot['reason'] or '等待大厅数据同步')
    rows = [('大厅', connection)]
    if selected['warehouse']:
        warehouse = snapshot['warehouse']
        uncertain = warehouse.get('uncertain', 0)
        if uncertain:
            text = warehouse.get('reason') or f"{uncertain} 个物品等待确认"
        elif warehouse['ready'] and not warehouse.get('live', False):
            text = (f"已知可开启 {warehouse['packs']} 个（库存未完整同步）"
                    if warehouse['packs'] else '库存待同步（缓存记录为空）')
        else:
            text = f"可开启 {warehouse['packs']} 个" if warehouse['ready'] else '等待同步'
        rows.append(('仓库礼包', text))
    if selected['adventure_log']:
        text = f"可领 {snapshot['event_count']} 条" if snapshot['ready'] else '等待同步'
        rows.append(('冒险日志', text))
    if selected['month_card']:
        month = snapshot['month_card']
        state = snapshot.get('month_state')
        text = ('今天已领' if state == 'done' or (month and month.get('ok'))
                else '本次无奖励' if state == 'empty'
                else '领取失败' if state == 'failed'
                else '等待领取' if snapshot['ready'] else '等待同步')
        rows.append(('月卡', text))
    if any(selected.get(key) for key in ('activity', 'weekly_tasks', 'weekly_chests')):
        rows.append(('活跃度', snapshot.get('task_note') or
                     ('等待领取' if snapshot['ready'] else '等待同步')))
    if selected.get('ether'):
        rows.append(('以钛', snapshot.get('ether_note') or '等待同步'))
    for key, (label, _) in DAILY_REWARD_OPTIONS.items():
        if selected.get(key):
            note = snapshot['daily_rewards'][key]['note']
            rows.append((label, note or ('等待领取' if snapshot['ready'] else '等待同步')))
    if snapshot.get('stop_reason') == 'failed':
        rows.append(('领取已停止', snapshot.get('stop_detail') or '请检查游戏中的领取结果'))
    elif snapshot['looping']:
        rows.append(('领取', f"领取中 · 已完成 {snapshot['cycles']} 轮"))
    return rows


def reward_status_text(snapshot: dict) -> str:
    parts = [f"已选 {sum(snapshot['selection'].values())} 项"]
    parts.extend(value if label in ('大厅', '领取') else f'{label}：{value}'
                 for label, value in _reward_status_rows(snapshot))
    return '；'.join(parts)


class RewardsWindow(QDialog):
    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.service = context.reward_service
        self.setWindowTitle('奖励一键领取')
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        selection = plugin_page(self.tabs, '领取内容')
        status = plugin_page(self.tabs, '运行状态')
        card = Card('领取内容', '只领取勾选的项目并自动保存选择。领取后关闭奖励弹窗，自选礼包保留，装备推荐选“以后再说”。')
        options = QGridLayout()
        options.setHorizontalSpacing(20)
        options.setVerticalSpacing(6)
        options.setColumnMinimumWidth(0, 224)
        options.setColumnStretch(1, 1)
        self.checks = {}
        for index, (key, (label, description)) in enumerate(REWARD_OPTIONS.items()):
            check = QCheckBox(label)
            check.setChecked(self.service.selection[key])
            check.toggled.connect(self._selection_changed)
            self.checks[key] = check
            options.addWidget(check, index, 0)
            options.addWidget(muted(description), index, 1)
        card.add(options)
        selection.addWidget(card)
        selection.addStretch(1)
        self.status_table = history_table(['项目', '本轮结果'])
        self.status_table.setMinimumHeight(105)
        self.status_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.status_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.status_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        result_card = Card('领取进度')
        result_card.add(self.status_table, 1)
        status.addWidget(result_card, 1)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        status.addWidget(self.status_label)
        footer = QHBoxLayout()
        self.footer_status = muted('')
        footer.addWidget(self.footer_status, 1)
        self.stop_button = danger_button('停止', self._stop_claim)
        footer.addWidget(self.stop_button)
        footer.addWidget(ghost_button('关闭面板', self.close))
        self.claim_button = primary_button('开始领取', self._toggle_claim)
        footer.addWidget(self.claim_button)
        layout.addLayout(footer)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        fit_plugin_dialog(self, width=560, height=436)

    def _selection_changed(self) -> None:
        try:
            self.context.set_reward_selection({key: check.isChecked()
                                               for key, check in self.checks.items()})
        except Exception as exc:
            self.status_label.setText(str(exc))
        self.refresh()

    def _stop_claim(self) -> None:
        self.service.stop_loop()
        self.status_label.setText('本轮结束后停止；点击开始领取可继续。')
        self.refresh()

    def _toggle_claim(self) -> None:
        if self.service.looping():
            self._stop_claim()
            return
        if self.service.busy():
            return
        try:
            self.service.request_claim()
        except Exception as exc:
            self.status_label.setText(str(exc))
        else:
            self.status_label.setText('已安排后台领取；等待大厅数据就绪。')
        self.refresh()

    def refresh(self) -> None:
        snapshot = self.service.snapshot()
        for message in snapshot['messages']:
            self.status_label.setText(message)
        update_history(self.status_table, _reward_status_rows(snapshot))
        looping, busy = snapshot['looping'], snapshot['busy']
        stopping = not looping and busy
        self.claim_button.setText('停止中…' if stopping else '领取中…' if looping else '开始领取')
        self.claim_button.setEnabled(not busy and not looping and any(snapshot['selection'].values()))
        self.claim_button.setVisible(not looping)
        self.stop_button.setEnabled(looping)
        self.stop_button.setVisible(looping)
        status = '停止中' if stopping else '领取中' if looping else '等待领取'
        self.footer_status.setText(f"{status} · 已选 {sum(snapshot['selection'].values())} 项")
        for key, check in self.checks.items():
            check.blockSignals(True)
            check.setChecked(snapshot['selection'][key])
            check.blockSignals(False)
            check.setEnabled(not looping and not busy)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        if self.context.reward_window is self:
            self.context.reward_window = None
        super().closeEvent(event)


def open_rewards_window(context, parent: QWidget | None = None) -> RewardsWindow:
    window = getattr(context, 'reward_window', None)
    if window is None:
        window = RewardsWindow(context, parent)
        context.reward_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
