"""Approved gathering settings; closing the panel leaves its resident loop running."""
from datetime import datetime

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QTabWidget, QVBoxLayout,
)

from .homeland_dialog import history_table, update_history
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_page, set_plugin_action


class ForeverLandWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context, self.service = context, context.forever_land_service
        self.setWindowTitle('永恒之境 · 自动后台采集')
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        selection_layout = plugin_page(self.tabs, '采集设置')
        status_layout = plugin_page(self.tabs, '运行状态')
        card = Card('采集优先级', '按首选、备选 1、备选 2 的顺序查找，备选可留空。')
        self.reselect_button = primary_button('立即重选', self.request_reselect)
        self.reselect_button.setAutoDefault(False)
        self.reselect_button.setFixedWidth(107)
        card.add_header_action(self.reselect_button)
        card_layout = QGridLayout()
        card_layout.setHorizontalSpacing(16)
        card_layout.setVerticalSpacing(6)
        card_layout.setColumnStretch(0, 1)
        state = self.service.snapshot()
        combos = []
        for slot, (name, empty) in enumerate(
                (('首选物品', '请选择物品种类'), ('备选 1', '未设置'), ('备选 2', '未设置'))):
            item_label = QLabel(name)
            combo = QComboBox()
            combo.setProperty('_fixed_content_width', True)
            combo.setFixedWidth(206)
            combo.setAccessibleName(f'永恒之境{name}')
            item_label.setBuddy(combo)
            combo.addItem(empty, None)
            for row in state['categories']:
                combo.addItem(row['label'], row['key'])
            card_layout.addWidget(item_label, slot, 0)
            card_layout.addWidget(combo, slot, 1)
            combos.append(combo)
        self.category_combo = combos[0]
        self.fallback_combos = combos[1:]
        self.sync_selection(state)
        for combo in combos:
            combo.currentIndexChanged.connect(self.apply_selection)
        card.add(card_layout)
        selection_layout.addWidget(card)
        selection_layout.addWidget(muted('约每 15 秒复查。被抢后自动续采，关闭面板后继续运行。'))
        selection_layout.addStretch(1)
        self.history_table = history_table(['时间', '操作', '结果'])
        self.history_table.setMinimumHeight(105)
        self.history_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        history_card = Card('最近采集记录', '最多 100 条。')
        history_card.add(self.history_table, 1)
        status_layout.addWidget(history_card, 1)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        controls = QHBoxLayout()
        controls.addWidget(self.status_label, 1)
        self.pause_button = primary_button('继续自动采集', self.toggle_pause)
        controls.addWidget(self.pause_button)
        controls.addWidget(ghost_button('关闭面板', self.close))
        layout.addLayout(controls)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        fit_plugin_dialog(self, width=520, height=410)

    def sync_selection(self, state):
        keys = (state['category_key'], *state['fallback_keys'])
        for slot, combo in enumerate((self.category_combo, *self.fallback_combos)):
            others = keys[:slot] + keys[slot + 1:]
            with QSignalBlocker(combo):
                combo.setCurrentIndex(max(0, combo.findData(keys[slot])))
                combo.setEnabled(slot == 0 or keys[0] is not None)
                for index in range(1, combo.count()):
                    combo.model().item(index).setEnabled(combo.itemData(index) not in others)

    def apply_selection(self):
        key = self.category_combo.currentData()
        try:
            if key is None:
                self.service.clear_selection()
            else:
                self.service.start(key, fallback_keys=tuple(combo.currentData() for combo in self.fallback_combos))
        except (OSError, RuntimeError, ValueError) as exc:
            self.sync_selection(self.service.snapshot())
            self.status_label.setText(str(exc))
            return
        self.sync_selection(self.service.snapshot())
        self.refresh()

    def toggle_pause(self):
        state = self.service.snapshot()
        try:
            if state['paused']:
                self.service.resume()
            elif state['running']:
                self.service.pause()
            elif state['category_key'] is not None:
                self.service.start(state['category_key'], fallback_keys=state['fallback_keys'])
        except RuntimeError as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def request_reselect(self):
        self.service.request_reselect()
        self.refresh()

    def refresh(self):
        state = self.service.snapshot()
        self.status_label.setText(state['status'])
        reselect_text = '正在重选…' if state['reselecting'] else '立即重选'
        self.reselect_button.setText(reselect_text)
        self.reselect_button.setAccessibleName(reselect_text)
        self.reselect_button.setEnabled(state['can_reselect'])
        running = state['running'] and not state['paused']
        set_plugin_action(self.pause_button, '暂停自动采集' if running else '继续自动采集', stopping=running)
        rows = [(datetime.fromtimestamp(row['at']).strftime('%m-%d %H:%M:%S'),
                 '开始采集' if row['kind'] == 'started' else '提示', row['detail'])
                for row in reversed(state['history'])]
        update_history(self.history_table, rows)

    def dispose_panel(self):
        self._timer.stop()
        if self.context.forever_land_window is self:
            self.context.forever_land_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_forever_land_window(context, parent=None):
    window = getattr(context, 'forever_land_window', None)
    if window is None:
        window = ForeverLandWindow(context, parent)
        context.forever_land_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
