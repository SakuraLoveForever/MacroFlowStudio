"""Sweep controls, classic mainline selection and server-confirmed progress."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QSizePolicy, QStackedWidget, QTabWidget, QVBoxLayout,
)

from macroflow.core import storage
from macroflow.services.adventure_mainline_selection import MainlineSelection

from .adventure_mainline_selection import MainlineSelectionFields
from .homeland_dialog import history_table, update_history
from .theme import PALETTE
from .widgets import Card, ghost_button, muted, primary_button
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_page, set_plugin_action

LEGACY_GROUPS = {'trial': '勇者试炼', 'forbidden': '禁区'}
GROUPS = {**LEGACY_GROUPS, 'mainline': '主线', 'normal_arena': '普通角斗场'}
ENDLESS_ZONE_CHOICES = {'solo': '单人挑战', 'multi': '多人挑战'}
GROUP_DETAILS = {
    'trial': '免费最多 3 次，确认后按本关 MAX 一次启动快扫。',
    'forbidden': '每关仅扫会员免费 3 次。',
    'mainline': '使用专家扫荡卡，每关按游戏 MAX 执行。',
    'normal_arena': '按已确认当前层依次扫荡，每日最多 10 次。',
}
DIFFICULTIES = {1: '普通', 2: '困难', 3: '噩梦', 6: '专家'}
MAINLINE_LEVELS_KEY = 'adventure_mainline_levels'
IDLE_SWEEP_STATUSES = {
    '逐关扫荡：先扫免费次数，勇者试炼再按 MAX 快速扫荡',
    '已同步全部已解锁关卡，点击开始扫荡',
}


def _saved_mainline_selection(settings):
    saved = settings.get(MAINLINE_LEVELS_KEY)
    level_ids = [level_id for level_id in saved if type(level_id) is int] if isinstance(saved, list) else ()
    return MainlineSelection(selected_level_ids=level_ids)


class AdventureSweepWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context, self.service = context, context.adventure_sweep_service
        self.setWindowTitle('冒险火力扫荡')
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        selection = plugin_page(self.tabs, '扫荡设置')
        running = plugin_page(self.tabs, '运行状态')
        state = self.service.snapshot()
        self._mainline_selection = _saved_mainline_selection(getattr(self.context, 'settings', {}))
        self.checks = {}
        self._footer_error = ''
        card = Card('扫荡范围')
        content = QGridLayout()
        content.setHorizontalSpacing(16)
        content.setVerticalSpacing(8)
        content.setColumnMinimumWidth(0, 125)
        content.setColumnStretch(1, 1)
        for index, (key, name) in enumerate(GROUPS.items()):
            check = QCheckBox(name)
            enabled = state['enabled'].get(key)
            if key == 'mainline':
                level_ids = state.get('mainline_level_ids')
                enabled = bool(self._mainline_selection.selected_level_ids() if level_ids is None else level_ids)
            check.setChecked(bool(enabled))
            self.checks[key] = check
            content.addWidget(check, index, 0)
            content.addWidget(muted(GROUP_DETAILS[key]), index, 1)
        zone_choices = QHBoxLayout()
        zone_choices.setSpacing(18)
        for key, name in ENDLESS_ZONE_CHOICES.items():
            check = QCheckBox(name)
            check.setAccessibleName(f'无尽战区{name}')
            check.setChecked(key in state.get('endless_zone_modes', ()))
            self.checks[key] = check
            zone_choices.addWidget(check)
        zone_choices.addStretch(1)
        zone_row = len(GROUPS)
        content.addWidget(QLabel('无尽战区'), zone_row, 0)
        content.addLayout(zone_choices, zone_row, 1)
        card.add(content)
        selection.addWidget(card)
        self.mainline_fields = MainlineSelectionFields(selection=self._mainline_selection)
        self.mainline_fields.setVisible(self.checks['mainline'].isChecked())
        self.checks['mainline'].toggled.connect(self.mainline_fields.setVisible)
        selection.addWidget(self.mainline_fields)
        for text in ('执行顺序：勇者试炼 → 禁区 → 主线 → 无尽战区 → 普通角斗场。',
                     '勇者试炼和禁区自动扫荡已解锁关卡，优先噩梦，其次困难、普通。',
                     '扫荡勇者试炼、禁区或无尽战区时，会员未生效则使用仓库里的「冒险会员卡（1天）」× 1。'):
            label = muted(text)
            label.setWordWrap(True)
            selection.addWidget(label)
        selection.addStretch(1)
        self.member_label = muted('')
        self.member_label.setTextFormat(Qt.PlainText)
        group_row = QHBoxLayout()
        group_row.setSpacing(6)
        self.group_buttons = QButtonGroup(self)
        self.progress_pages = QStackedWidget()
        self.progress_pages.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.progress_pages.setMinimumHeight(250)
        self.progress_tables = {}
        for index, (key, name) in enumerate(GROUPS.items()):
            button = ghost_button(name)
            button.setCheckable(True)
            button.setStyleSheet(f'QPushButton:checked {{background: {PALETTE.accent_soft}; '
                                 f'border-color: {PALETTE.accent_deep}; color: {PALETTE.accent};}}')
            self.group_buttons.addButton(button, index)
            group_row.addWidget(button)
            if index == 0:
                button.setChecked(True)
            if key in ('mainline', 'normal_arena'):
                headers = ['关卡 / 难度', '已扫 / MAX', '状态']
            else:
                headers = ['关卡 / 难度', '免费']
                if key == 'trial':
                    headers.append('快速')
                headers.extend(('合计', '状态'))
            table = history_table(headers)
            table.setAccessibleName(f'{name}运行进度')
            table.verticalHeader().setDefaultSectionSize(26)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
            self.progress_tables[key] = table
            self.progress_pages.addWidget(table)
        self.group_buttons.idClicked.connect(self.progress_pages.setCurrentIndex)
        group_row.addStretch(1)
        group_row.addWidget(self.member_label)
        progress_card = Card('扫荡进度')
        progress_card.add(group_row)
        progress_card.add(self.progress_pages, 1)
        running.addWidget(progress_card, 1)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumWidth(0)
        controls = QHBoxLayout()
        controls.addWidget(self.status_label, 1)
        controls.addWidget(ghost_button('刷新状态', self._request_refresh))
        controls.addWidget(ghost_button('关闭面板', self.close))
        self.start_button = primary_button('开始扫荡', self.toggle)
        controls.addWidget(self.start_button)
        layout.addLayout(controls)
        for check in self.checks.values():
            check.toggled.connect(self._scope_changed)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        fit_plugin_dialog(self, width=540, height=500)

    def toggle(self):
        state = self.service.snapshot()
        try:
            if state['running']:
                self.service.stop()
            elif not state['busy']:
                enabled = {key: self.checks[key].isChecked() for key in LEGACY_GROUPS}
                options = {}
                if self.checks['normal_arena'].isChecked():
                    options['normal_arena'] = True
                modes = tuple(key for key, check in self.checks.items()
                              if key in ENDLESS_ZONE_CHOICES and check.isChecked())
                if modes:
                    options['endless_zone_modes'] = modes
                mainline_checked = self.checks['mainline'].isChecked()
                if mainline_checked:
                    level_ids = self._mainline_selection.selected_level_ids()
                    if not level_ids:
                        raise ValueError('请选择至少一个主线关卡')
                    storage.update_app_settings(self.context.settings, {MAINLINE_LEVELS_KEY: list(level_ids)})
                    options['mainline_level_ids'] = level_ids
                if not any(enabled.values()) and not options:
                    return
                self.service.start(enabled, **options)
                if mainline_checked:
                    if self.tabs.currentIndex() == 0:
                        self.tabs.setCurrentIndex(1)
                    mainline_index = tuple(GROUPS).index('mainline')
                    self.group_buttons.button(mainline_index).setChecked(True)
                    self.progress_pages.setCurrentIndex(mainline_index)
            else:
                return
        except (OSError, RuntimeError, ValueError) as exc:
            self._footer_error = str(exc)
        else:
            self._footer_error = ''
        self.refresh()

    def _scope_changed(self, _checked=False):
        self._footer_error = ''
        self._refresh_footer(self.service.snapshot())

    def _request_refresh(self):
        self._footer_error = ''
        try:
            self.service.request_refresh()
        except (OSError, RuntimeError, ValueError) as exc:
            self._footer_error = str(exc)
        self.refresh()

    def _refresh_footer(self, state):
        running, busy = state['running'], state['busy']
        selected = any(check.isChecked() for check in self.checks.values())
        stopping = busy and not running
        status = state['status']
        if running:
            action = '停止扫荡'
        elif stopping:
            action = '停止中…'
        else:
            action = '开始扫荡'
        if not running and not busy:
            if not selected:
                status = '请选择扫荡范围' if status in IDLE_SWEEP_STATUSES else f'请选择扫荡范围\n{status}'
            if self._footer_error:
                status = self._footer_error
        self.status_label.setText(status)
        set_plugin_action(self.start_button, action, stopping=running or stopping)
        self.start_button.setEnabled(running or (not busy and selected))
        self.mainline_fields.setEnabled(not running and not busy)
        for check in self.checks.values():
            check.setEnabled(not running and not busy)

    def refresh(self):
        state = self.service.snapshot()
        self._refresh_footer(state)
        self.member_label.setText(state['member_status'])
        rows = {key: [] for key in GROUPS}
        for row in state['rows']:
            group = row['group']
            name = row['name'] + ' · ' + DIFFICULTIES[row['difficulty']]
            if group == 'mainline':
                count = f"{row['quick']} / {row['quick_target']}" if row['quick_target'] is not None else '待计算'
                rows[group].append([name, count, row['status']])
                continue
            values = [name, f"{row['free']} / 3"]
            if group == 'trial':
                values.append(f"{row['quick']} / {row['quick_target']}" if row['quick_target'] is not None else '待同步')
            values.extend((f"{row['free'] + row['quick']} / {row['target']}", row['status']))
            rows[group].append(values)
        arena = state.get('arena')
        if arena is not None:
            floor = arena['floor']
            name = f"第 {floor['floor']} 层" if floor is not None else '当前层待同步'
            count = f"{arena['used']} / {arena['raid_max']}" if arena['used'] is not None else '待同步'
            rows['normal_arena'].append([name, count, arena['result'] or arena['status']])
        for group, table in self.progress_tables.items():
            update_history(table, rows[group])

    def dispose_panel(self):
        self._timer.stop()
        if self.context.adventure_sweep_window is self:
            self.context.adventure_sweep_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_adventure_sweep_window(context, parent=None):
    window = getattr(context, 'adventure_sweep_window', None)
    if window is None:
        window = AdventureSweepWindow(context, parent)
        context.adventure_sweep_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
