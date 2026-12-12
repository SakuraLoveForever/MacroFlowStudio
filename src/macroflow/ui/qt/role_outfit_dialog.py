"""Batch outfit selection, per-role preview, and server results."""
from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QSizePolicy, QTabWidget, QTableWidgetItem, QVBoxLayout,
)

from macroflow.services.role_outfit import PRESET, PRESET_NAME, SLOTS
from .homeland_dialog import history_table, update_history
from .theme import PALETTE
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.dialog import fit_dialog
from .widgets.plugin_dialog import plugin_page

_PRESET_ITEMS = {
    'wing_property': '领主之翼 Lv3',
    'back': '史诗飞虎爪',
    'feet': '键盘琴滑板',
}
_STATUS = {
    'queued': ('等待换装', 'muted'),
    'already': ('已装备', 'success'),
    'unsupported': ('不适用', 'muted'),
    'success': ('成功', 'success'),
    'rejected': ('失败', 'danger'),
    'unknown': ('待核对', 'warning'),
    'unchanged': ('未生效', 'muted'),
    'not_sent': ('未执行', 'muted'),
}
_ISSUES = {'unsupported', 'rejected', 'unknown', 'unchanged', 'not_sent'}


def _plain_label(text='', role=''):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    if role:
        label.setObjectName(role)
    return label


class RoleOutfitWindow(QDialog):
    def __init__(self, service, parent=None):
        super().__init__(parent)
        self.service = service
        self.plan = None
        self._status_message = ''
        self.result = None
        self._options = {}
        self._preview_dialog = None
        self._recheck_message = ''
        self.setWindowTitle('角色一键换装 · MacroFlow Studio')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.connection = _plain_label(role='StatusText')
        self.connection.setContentsMargins(8, 0, 4, 0)
        self.tabs.setCornerWidget(self.connection, Qt.TopRightCorner)
        self._build_selection(plugin_page(self.tabs, '搭配设置', spacing=10))
        self._build_results(plugin_page(self.tabs, '换装结果', spacing=10))
        footer = QHBoxLayout()
        self.footer_status = muted('')
        self.footer_status.setTextFormat(Qt.PlainText)
        self.footer_status.setWordWrap(True)
        footer.addWidget(self.footer_status, 1)
        self.close_button = ghost_button('关闭', self._close_or_stop)
        self.apply_button = primary_button('应用换装', self._start)
        self.recheck_button = primary_button('重新核对装备状态', self._recheck)
        for button in (self.close_button, self.apply_button, self.recheck_button):
            button.setAutoDefault(False)
            button.setMinimumHeight(32)
            footer.addWidget(button)
        layout.addLayout(footer)
        self.tabs.currentChanged.connect(self._refresh_footer)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self.refresh()
        self.resize(768, 552)

    def _build_selection(self, page):
        preset_row = QHBoxLayout()
        preset_row.setSpacing(12)
        title = _plain_label('预设', 'SectionTitle')
        self.preset = QComboBox()
        self.preset.setAccessibleName('换装预设')
        self.preset.setMinimumWidth(164)
        self.preset.setMinimumHeight(28)
        self.preset.addItem('自定义')
        self.preset.addItem(PRESET_NAME, PRESET_NAME)
        self.preset.currentIndexChanged.connect(self._select_preset)
        title.setBuddy(self.preset)
        preset_row.addWidget(title)
        preset_row.addWidget(self.preset)
        preset_row.addWidget(muted('载入预设后，可单独取消勾选或更换装备。'), 1)
        page.addLayout(preset_row)

        self.checks = {}
        self.equipment = {}
        self.counts = {}
        self._wanted = dict.fromkeys(SLOTS)
        gear = Card(margins=12)
        options = QGridLayout()
        options.setHorizontalSpacing(16)
        options.setVerticalSpacing(4)
        options.setColumnMinimumWidth(0, 156)
        options.setColumnStretch(1, 1)
        options.setColumnMinimumWidth(2, 95)
        for column, text in enumerate(('部位', '选择仓库中的装备', '可佩戴角色')):
            heading = _plain_label(text, 'SectionTitle')
            if column == 2:
                heading.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            options.addWidget(heading, 0, column)
        for row, (slot, label) in enumerate(SLOTS.items(), 1):
            check = QCheckBox(label)
            equipment = QComboBox()
            equipment.setProperty('_layout_managed', True)
            equipment.setAccessibleName(f'{label}装备')
            equipment.setMinimumHeight(28)
            equipment.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            equipment.addItem('选择装备', None)
            count = _plain_label('—', 'Muted')
            count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.checks[slot] = check
            self.equipment[slot] = equipment
            self.counts[slot] = count
            options.addWidget(check, row, 0)
            options.addWidget(equipment, row, 1)
            options.addWidget(count, row, 2)
            options.setRowMinimumHeight(row, 37)
            check.toggled.connect(self._selection_edited)
            equipment.currentIndexChanged.connect(lambda _index, key=slot: self._item_changed(key))
        gear.add(options)
        page.addWidget(gear)

        preview = Card(margins=12)
        preview_row = QHBoxLayout()
        preview_row.addWidget(_plain_label('换装预览', 'SectionTitle'))
        self.preview_summary = _plain_label('请选择装备')
        self.preview_summary.setStyleSheet(f'color: {PALETTE.accent}')
        preview_row.addWidget(self.preview_summary, 1)
        self.preview_button = ghost_button('查看角色明细', self._show_preview)
        self.preview_button.setAutoDefault(False)
        preview_row.addWidget(self.preview_button)
        preview.add(preview_row)
        instruction = muted('同部位装备会替换。已穿目标装备或不适用时，只跳过该部位。')
        instruction.setWordWrap(True)
        preview.add(instruction)
        page.addWidget(preview)
        page.addStretch(1)

    def _build_results(self, page):
        summary_row = QHBoxLayout()
        self.result_heading = _plain_label('尚未换装', 'SectionTitle')
        self.result_counts = _plain_label(role='Muted')
        self.result_counts.setWordWrap(True)
        summary_row.addWidget(self.result_heading)
        summary_row.addWidget(self.result_counts, 1)
        page.addLayout(summary_row)

        self.result_cards = QGridLayout()
        self.result_cards.setSpacing(8)
        self.result_boxes = {}
        for index, slot in enumerate(SLOTS):
            box = Card(margins=10)
            name = _plain_label(role='CardTitle')
            value = _plain_label(role='Muted')
            value.setWordWrap(True)
            box.add(name)
            box.add(value)
            self.result_cards.addWidget(box, index // 3, index % 3)
            self.result_boxes[slot] = (box, name, value)
        page.addLayout(self.result_cards)

        filter_row = QHBoxLayout()
        filter_row.addWidget(_plain_label('角色明细', 'SectionTitle'), 1)
        self.result_filter = QComboBox()
        self.result_filter.setAccessibleName('筛选换装结果')
        self.result_filter.setMinimumWidth(160)
        self.result_filter.addItem('全部角色', False)
        self.result_filter.addItem('待核对或不适用', True)
        self.result_filter.currentIndexChanged.connect(self._render_results)
        filter_row.addWidget(self.result_filter)
        page.addLayout(filter_row)
        self.results_table = history_table(['角色'])
        self.results_table.setMinimumHeight(125)
        self.results_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.results_table.verticalHeader().setDefaultSectionSize(30)
        self.results_table.setAlternatingRowColors(True)
        page.addWidget(self.results_table, 1)
        self.result_note = muted('待核对表示未收到匹配回执。')
        self.result_note.setWordWrap(True)
        page.addWidget(self.result_note)

    def _select_preset(self):
        if self.preset.currentData() != PRESET_NAME:
            return
        self._status_message = ''
        for slot in SLOTS:
            self._wanted[slot] = PRESET.get(slot)
            with QSignalBlocker(self.checks[slot]):
                self.checks[slot].setChecked(slot in PRESET)
        self._fill_equipment()
        self.refresh()

    def _fill_equipment(self):
        for slot, combo in self.equipment.items():
            with QSignalBlocker(combo):
                combo.clear()
                combo.addItem('选择装备', None)
                for row in self._options.get(slot, ()):
                    combo.addItem(row['name'], row['tid'])
                selected = self._wanted[slot]
                index = combo.findData(selected)
                if selected is not None and index < 0:
                    label = _PRESET_ITEMS.get(slot) if selected == PRESET.get(slot) else None
                    suffix = '未持有或已过期' if self._ready else '仓库未同步'
                    combo.addItem(f'{label or "所选装备"}（{suffix}）', selected)
                    index = combo.count() - 1
                combo.setCurrentIndex(max(0, index))

    def _item_changed(self, slot):
        self._wanted[slot] = self.equipment[slot].currentData()
        self._selection_edited()

    def _selection_edited(self):
        self._status_message = ''
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(0)
        self.refresh()

    def selection(self):
        return {slot: self._wanted[slot] for slot in SLOTS
                if self.checks[slot].isChecked() and self._wanted[slot] is not None}

    def refresh(self):
        state = self.service.snapshot()
        if self._options != state['options'] or getattr(self, '_ready', None) != state['ready']:
            self._options = state['options']
            self._ready = state['ready']
            self._fill_equipment()
        self._state = state
        for slot in SLOTS:
            self.checks[slot].setEnabled(not state['running'])
            self.equipment[slot].setEnabled(self.checks[slot].isChecked() and not state['running'])
        self.preset.setEnabled(not state['running'])
        self.connection.setText('● 大厅已连接' if state['connected'] else '大厅未连接')
        self.connection.setStyleSheet(f'color: {PALETTE.success if state["connected"] else PALETTE.muted}')
        selection = self.selection()
        incomplete = any(check.isChecked() and self._wanted[slot] is None for slot, check in self.checks.items())
        self.plan = self.service.preview(selection)
        for slot in SLOTS:
            count = self.plan.counts.get(slot)
            self.counts[slot].setText(f'{count} 人' if count is not None else '—')
        if incomplete:
            self.preview_summary.setText('请为每个已勾选部位选择装备')
        elif self.plan.reason:
            self.preview_summary.setText(self.plan.reason)
        elif selection:
            self.preview_summary.setText(f'{self.plan.role_count} 个角色待换装 · {len(selection)} 个部位')
        else:
            self.preview_summary.setText('请选择装备')
        self.preview_button.setEnabled(bool(self.plan.rows))
        action = f'应用到 {self.plan.role_count} 个角色' if self.plan.role_count else '应用换装'
        self.apply_button.setText(action)
        self.apply_button.setAccessibleName(action)
        self.apply_button.setEnabled(state['ready'] and not state['running'] and not incomplete
                                     and not self.plan.reason and bool(self.plan.role_count))
        if self.result != state['result']:
            was_finished = self.result is not None and self.result['finished']
            self.result = state['result']
            if self.result and self.result['finished'] and not was_finished:
                self.result_filter.setCurrentIndex(int(any(row['status'] in _ISSUES for row in self.result['rows'])))
            self._render_results()
        self._refresh_footer()

    def _refresh_footer(self):
        state = getattr(self, '_state', None)
        if state is None:
            return
        result_page = self.tabs.currentIndex() == 1
        self.apply_button.setVisible(not result_page)
        self.recheck_button.setVisible(result_page)
        self.recheck_button.setEnabled(not state['running'] and self.result is not None
                                       and any(row['status'] == 'unknown' for row in self.result['rows']))
        close_text = '停止' if result_page and state['running'] else '关闭'
        self.close_button.setText(close_text)
        self.close_button.setAccessibleName(close_text)
        if state['running']:
            label = '正在换装，等待服务器回执'
        elif result_page and self.result:
            selected = set(self.result['selection'])
            by_role = {}
            for row in self.result['rows']:
                if row['status'] in ('success', 'already'):
                    by_role.setdefault(row['role_id'], set()).add(row['slot'])
            complete = sum(slots >= selected for slots in by_role.values()) if selected else 0
            label = f'{complete} 个角色已确认穿齐所选装备'
        else:
            label = state['reason'] or ('仓库与角色已同步' if state['ready'] else '等待大厅登录数据')
        self.footer_status.setText(self._status_message or label)

    def _close_or_stop(self):
        if self.tabs.currentIndex() == 1 and self._state['running']:
            self.service.stop()
            return
        self.close()

    def _show_preview(self):
        if not self.plan or not self.plan.rows:
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle('换装预览 · 角色明细')
        layout = QVBoxLayout(dialog)
        table = history_table(['角色', '部位', '当前装备', '目标装备', '预计操作'])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        update_history(table, [
            (row['role_name'], SLOTS[row['slot']], row['current_name'] or '空',
             row['item_name'], '替换' if row['status'] == 'queued' and row['current_name']
             else '装备' if row['status'] == 'queued' else _STATUS[row['status']][0])
            for row in self.plan.rows
        ], tooltips=True)
        layout.addWidget(table)
        close_button = ghost_button('关闭', dialog.close)
        close_button.setAutoDefault(False)
        layout.addWidget(close_button, alignment=Qt.AlignRight)
        fit_dialog(dialog, width=700, height=380)
        self._preview_dialog = dialog
        dialog.open()

    def _start(self):
        self._status_message = ''
        self._recheck_message = ''
        try:
            self.service.start(self.plan)
        except (OSError, ValueError, RuntimeError) as error:
            self._status_message = str(error)
            self.refresh()
            return
        self.tabs.setCurrentIndex(1)
        self.refresh()

    def _recheck(self):
        try:
            message = self.service.recheck()
        except (OSError, ValueError, RuntimeError) as error:
            message = str(error)
        self._recheck_message = message
        self.refresh()
        self._render_results()

    def _render_results(self):
        result = self.result
        selection = result['selection'] if result else {}
        rows = result['rows'] if result else ()
        slots = [slot for slot in SLOTS if slot in selection]
        waiting = any(row['status'] == 'unknown' for row in rows)
        self.result_note.setText((self._recheck_message or '待核对表示未收到匹配回执。') if waiting else '')
        self.result_heading.setText('换装中' if result and not result['finished']
                                    else '本轮换装结束' if result else '尚未换装')
        self.result_counts.setText(f'{len({row["role_id"] for row in rows})} 个角色 · {len(slots)} 个部位'
                                   if result else '')
        for slot, (box, item_label, summary) in self.result_boxes.items():
            selected = [row for row in rows if row['slot'] == slot]
            box.setVisible(bool(selected))
            if not selected:
                continue
            item_label.setText(selected[0]['item_name'])
            statuses = Counter(row['status'] for row in selected)
            labels = [('success', '已确认'), ('already', '已装备'), ('unknown', '待核对'),
                      ('unsupported', '不适用'), ('rejected', '失败'), ('unchanged', '未生效'),
                      ('not_sent', '未执行'), ('queued', '等待')]
            summary.setText('  '.join(f'{statuses[key]} {label}' for key, label in labels if statuses[key]))
            tone = PALETTE.warning if statuses['unknown'] or statuses['rejected'] else PALETTE.success
            summary.setStyleSheet(f'color: {tone}')
        grouped = {}
        for row in rows:
            grouped.setdefault((row['role_id'], row['role_name']), {})[row['slot']] = row
        if self.result_filter.currentData():
            grouped = {key: values for key, values in grouped.items()
                       if any(row['status'] in _ISSUES for row in values.values())}
        table = self.results_table
        table.setColumnCount(1 + len(slots))
        table.setHorizontalHeaderLabels(['角色', *(SLOTS[slot] for slot in slots)])
        table.setRowCount(len(grouped))
        for index, ((_, name), values) in enumerate(grouped.items()):
            table.setItem(index, 0, QTableWidgetItem(name))
            for column, slot in enumerate(slots, 1):
                row = values.get(slot)
                text, tone = _STATUS[row['status']] if row else ('—', 'muted')
                item = QTableWidgetItem(text)
                item.setForeground(QColor(getattr(PALETTE, tone)))
                if row and row['detail']:
                    item.setToolTip(row['detail'])
                table.setItem(index, column, item)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)


def open_role_outfit_window(context, parent=None):
    warehouse = getattr(context, 'warehouse_service', None)
    service = getattr(warehouse, 'outfit', None)
    if service is None:
        raise RuntimeError('角色一键换装尚未启用')
    window = getattr(context, 'role_outfit_window', None)
    if window is None:
        window = RoleOutfitWindow(service, parent)
        context.role_outfit_window = window
    window.refresh()
    window.show()
    window.raise_()
    return window
