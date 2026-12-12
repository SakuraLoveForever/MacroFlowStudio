"""Five fixed material slots for the resident homeland chest loop."""
from collections import Counter

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QWidget

from macroflow.execution.homeland_chest import MATERIALS, MATERIAL_IDS
from .widgets import Card, danger_button, ghost_button, muted
from .widgets.plugin_dialog import set_plugin_action
from .homeland_status import chest_status_text, history_rows


class HomelandChestPanel:
    def __init__(self, context, settings_page, status_page):
        self.context, self.service = context, context.homeland_service
        materials = Card('宝箱材料', '材料槽 · 每槽 1 个，可重复选择')
        materials.body_layout.setContentsMargins(12, 7, 12, 7)
        state = self.service.snapshot()['chest']
        slots = state['slots']
        if not state['running'] and not state['busy']:
            slots = context.settings.get('homeland_chest_slots', slots)
        if not isinstance(slots, (list, tuple)) or len(slots) != 5:
            slots = [None] * 5
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.slots = []
        for index, tid in enumerate(slots):
            field = QWidget()
            field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            row = QHBoxLayout(field)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            label = QLabel(f'槽位 {index + 1}')
            label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            row.addWidget(label)
            combo = QComboBox()
            combo.setAccessibleName(f'宝箱材料槽 {index + 1}')
            label.setBuddy(combo)
            combo.setProperty('_layout_managed', True)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
            combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            combo.addItem('不使用', None)
            for material in MATERIALS:
                combo.addItem(material['name'], material['tid'])
            combo.setCurrentIndex(combo.findData(tid) if type(tid) is int and tid in MATERIAL_IDS else 0)
            combo.setMinimumWidth(0)
            combo.currentIndexChanged.connect(self.save_selection)
            row.addWidget(combo, 1)
            grid.addWidget(field, index // 2, index % 2)
            self.slots.append(combo)
        materials.add(grid)
        self.inventory_label = muted('')
        materials.add(self.inventory_label)
        materials.add(muted('选择后自动制作。材料不足时等待，保留所选材料。'))
        settings_page.addWidget(materials)
        settings_page.addStretch(1)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        from .homeland_dialog import history_table
        self.history_table = history_table(['时间', '操作', '结果'])
        self.history_table.setMinimumHeight(76)
        self.history_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.history_table.setAccessibleName('宝箱领取与制作历史')
        history = Card('领取与制作历史')
        history.add(self.history_table, 1)
        history.add(self.status_label)
        status_page.addWidget(history, 1)
        self.pause_button = danger_button('暂停制作', self.toggle_chest)
        self.refresh_button = ghost_button('刷新', self.service.request_refresh)

    def save_selection(self):
        # Store choices before starting as well; runtime resume state is saved by the service.
        self.context.settings['homeland_chest_slots'] = [combo.currentData() for combo in self.slots]
        self.context.save_settings()
        if any(combo.currentData() is not None for combo in self.slots):
            self.start()
        else:
            self.service.stop_chest()
            self.refresh(self.service.snapshot()['chest'])

    def start(self):
        try:
            self.service.start_chest([combo.currentData() for combo in self.slots])
        except (ValueError, RuntimeError, OSError) as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh(self.service.snapshot()['chest'])

    def toggle_chest(self):
        if self.service.snapshot()['chest']['running']:
            self.service.stop_chest()
            self.refresh(self.service.snapshot()['chest'])
        else:
            self.start()

    def refresh(self, state):
        from .homeland_dialog import update_history
        for combo in self.slots:
            combo.setEnabled(not state['unknown'])
        amounts = {row['tid']: row['amount'] for row in state['options']}
        counts = Counter(combo.currentData() for combo in self.slots if combo.currentData() is not None)
        names = {row['tid']: row['name'] for row in MATERIALS}
        score = sum(row['score'] * counts[row['tid']] for row in MATERIALS)
        details = '；'.join(f'{names[tid]} × {count} / 库存 {amounts[tid]}' for tid, count in counts.items())
        if not state['inventory_ready']:
            details = '库存待同步；' + details
        self.inventory_label.setText(f'材料合计 {sum(counts.values())} 个 · 积分 {score}\n{details}')
        running = state['running']
        set_plugin_action(self.pause_button, '暂停制作' if running else '恢复制作', stopping=running)
        self.pause_button.setEnabled(bool(counts) and not state['unknown'] and not (state['busy'] and not state['running']))
        self.refresh_button.setEnabled(not state['busy'])
        self.status_label.setText(chest_status_text(state))
        update_history(self.history_table, history_rows(state['history'], chest=True))
