"""Task landing: streamlined auto-adventure execution & direct server protocol shortcuts."""
from __future__ import annotations

from collections import Counter
from itertools import islice
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from macroflow.core import storage
from macroflow.services import autoroute_defaults
from .motion import LivePulseDot
from .script_picker import script_choices
from .theme import tabler_icon
from .widgets.common import Card, LayoutButton, migrated_button
from .widgets.numeric import numeric_field


_SERVER_SHORTCUTS = (
    ('adventure', '⚡ 冒险扫荡', '直连冒险扫荡', '扫荡', True),
    ('rewards', '✦ 每日领奖', '签到 / 邮件', '领奖', False),
    ('homeland', '❖ 家园宝箱', '一键收菜开箱', '家园', False),
    ('warehouse', '▤ 仓库操作', '整理 / 背包', '背包', False),
    ('rift', '◈ 裂隙直连', '后台自动结算', '裂隙', False),
    ('room', '⛨ 一键建房', '难度 + 密码', '建房', False),
)


class TaskWorkbench(QScrollArea):
    def __init__(self, context, owner):
        super().__init__(owner)
        self.context = context
        self.owner = owner
        self._preset_session = None
        self._prepared_session = None
        self._presentation = None
        self._logs_dirty = True
        self._layout_density = None
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setObjectName('TaskWorkbench')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self.setWidget(content)
        self.column = QVBoxLayout(content)
        self.column.setSpacing(6)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        head = QVBoxLayout()
        head.setSpacing(2)
        title = QLabel('全自动冒险刷关 & 直连工作台')
        title.setObjectName('StudioTaskTitle')
        title.setWordWrap(True)
        subtitle = QLabel('自动索敌、自动攻击、最短路寻路与打红门均由脚本全自动完成')
        subtitle.setObjectName('PageSubtitle')
        subtitle.setWordWrap(True)
        head.addWidget(title)
        head.addWidget(subtitle)
        head_row.addLayout(head, 1)
        pill_route = QLabel('Dijkstra 最短路')
        pill_route.setObjectName('Chip')
        pill_cd = QLabel('武器冷却同步')
        pill_cd.setObjectName('WarmChip')
        self._head_pills = (pill_route, pill_cd)
        head_row.addWidget(pill_route, 0, Qt.AlignVCenter)
        head_row.addWidget(pill_cd, 0, Qt.AlignVCenter)
        self.column.addLayout(head_row)

        target_card = QFrame()
        target_card.setObjectName('StudioTargetBar')
        target = QHBoxLayout(target_card)
        target.setContentsMargins(12, 8, 12, 8)
        target.setSpacing(8)
        target_badge = QLabel('目标窗口')
        target_badge.setObjectName('Chip')
        target.addWidget(target_badge)
        self.window_label = QLabel()
        self.window_label.setAccessibleName('目标窗口')
        self.window_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.window_label.setMinimumWidth(32)
        target.addWidget(self.window_label, 1)
        self.window_button = migrated_button('选择窗口')
        self.window_button.setIcon(tabler_icon('device-desktop'))
        self.window_button.clicked.connect(owner._pick_target_window)
        target.addWidget(self.window_button)
        self.topmost_check = QCheckBox('窗口置顶')
        self.topmost_check.setChecked(bool(context.settings.get('main_window_always_on_top', False)))
        self.topmost_check.toggled.connect(owner._on_workbench_topmost)
        target.addWidget(self.topmost_check)
        self.column.addWidget(target_card)

        self.cards = QBoxLayout(QBoxLayout.LeftToRight)
        self.cards.setSpacing(12)

        # Left column: streamlined auto-adventure configuration + minimap red-door entry
        self.task_card = Card('全自动刷关编排', margins=10)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        self.preset_combo = QComboBox()
        self.preset_combo.setAccessibleName('任务预设')
        self.preset_combo.activated.connect(self._load_preset)
        self.save_button = migrated_button('保存预设')
        self.save_button.clicked.connect(self.save_preset)
        self.mode_combo = QComboBox()
        self.mode_combo.setAccessibleName('任务模式')
        self.mode_combo.setVisible(False)
        self.mode_buttons = QButtonGroup(self)
        self.mode_buttons.setExclusive(True)
        mode_strip = QWidget()
        mode_row = QHBoxLayout(mode_strip)
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(4)
        self._mode_btn_map: dict[str, QPushButton] = {}
        for idx, (label_text, value) in enumerate([('首次 + 循环', 'both'), ('仅首次', 'first'), ('仅循环', 'cycle')]):
            self.mode_combo.addItem(label_text, value)
            seg = QPushButton(label_text)
            seg.setObjectName('StudioSegmentBtn')
            seg.setCheckable(True)
            seg.setAutoDefault(False)
            seg.setCursor(Qt.PointingHandCursor)
            self.mode_buttons.addButton(seg, idx)
            self._mode_btn_map[value] = seg
            seg.clicked.connect(lambda _checked=False, index=idx: self.mode_combo.setCurrentIndex(index))
            mode_row.addWidget(seg, 1)
        self.mode_buttons.button(0).setChecked(True)
        self.mode_combo.currentIndexChanged.connect(
            lambda index: self.mode_buttons.button(index).setChecked(True)
            if self.mode_buttons.button(index) is not None else None
        )
        self.first_combo = QComboBox()
        self.first_combo.setAccessibleName('首次执行脚本')
        self.cycle_combo = QComboBox()
        self.cycle_combo.setAccessibleName('循环执行脚本')
        for combo in (self.preset_combo, self.first_combo, self.cycle_combo):
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            combo.setMinimumWidth(70)
            combo.setProperty('_layout_managed', True)
        grid.addWidget(QLabel('预设'), 0, 0)
        grid.addWidget(self.preset_combo, 0, 1)
        grid.addWidget(self.save_button, 0, 2)
        grid.addWidget(QLabel('模式'), 1, 0)
        grid.addWidget(mode_strip, 1, 1, 1, 2)
        for row, (label_text, combo) in enumerate((('首次', self.first_combo), ('循环', self.cycle_combo)), start=2):
            grid.addWidget(QLabel(label_text), row, 0)
            grid.addWidget(combo, row, 1)
            button = migrated_button('查看')
            button.setAccessibleName(f'查看{label_text}脚本')
            button.setToolTip(f'查看{label_text}执行脚本')
            button.clicked.connect(lambda _checked=False, selected=combo: self._view_script(selected))
            grid.addWidget(button, row, 2)

        self.repeats_spin = QSpinBox()
        self.repeats_spin.setRange(1, 999999)
        self.repeats_spin.setAccessibleName('循环执行次数')
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(0, 86400)
        self.timeout_spin.setAccessibleName('默认超时秒数')

        self.red_door_delay_spin = QSpinBox()
        self.red_door_delay_spin.setRange(0, 120)
        self.red_door_delay_spin.setAccessibleName('无怪后打红门延迟秒数')
        current_defaults = autoroute_defaults.get_defaults(context.settings)
        self.red_door_delay_spin.setValue(int(current_defaults['script'].get('RED_DOOR_NO_MOB_DELAY_SECONDS', 3)))
        self.red_door_delay_spin.valueChanged.connect(self._on_red_door_delay_changed)

        param_box = QFrame()
        param_box.setObjectName('StudioParamBox')
        param_col = QVBoxLayout(param_box)
        param_col.setContentsMargins(8, 5, 8, 5)
        param_col.setSpacing(3)

        param_grid = QGridLayout()
        param_grid.setHorizontalSpacing(6)
        param_grid.setVerticalSpacing(4)
        param_grid.addWidget(QLabel('循环次数'), 0, 0)
        param_grid.addWidget(numeric_field(self.repeats_spin, '轮'), 0, 1)
        param_grid.addWidget(QLabel('单轮超时'), 1, 0)
        param_grid.addWidget(numeric_field(self.timeout_spin, '秒'), 1, 1)
        timeout_hint = QLabel('0 = 不限')
        timeout_hint.setObjectName('Hint')
        param_grid.addWidget(timeout_hint, 1, 2)
        param_grid.addWidget(QLabel('打红门延迟'), 2, 0)
        param_grid.addWidget(numeric_field(self.red_door_delay_spin, '秒'), 2, 1)
        delay_hint = QLabel('默认 3s · 无怪开火')
        delay_hint.setObjectName('Hint')
        param_grid.addWidget(delay_hint, 2, 2)
        param_grid.setColumnStretch(3, 1)
        param_col.addLayout(param_grid)

        grid.addWidget(param_box, 4, 0, 1, 3)

        grid.setColumnStretch(1, 1)
        self.task_card.add(grid)

        self.configuration_hint = QLabel()
        self.configuration_hint.setObjectName('Hint')
        self.configuration_hint.setWordWrap(True)
        self.task_card.add(self.configuration_hint)

        builtin_note = QLabel('✓ 自动瞄准、自动攻击、最短路寻路与打门均已脚本内置')
        builtin_note.setObjectName('StudioHintBanner')
        builtin_note.setWordWrap(True)
        self.task_card.add(builtin_note)

        self.minimap_button = migrated_button('◆ 标注小地图节点与红门')
        self.minimap_button.setObjectName('StudioAccentButton')
        self.minimap_button.clicked.connect(lambda: self._trigger_shortcut('minimap'))
        self.task_card.add(self.minimap_button)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.initialize_button = migrated_button('初始化')
        self.initialize_button.clicked.connect(self.initialize)
        self.multitask_button = migrated_button('多任务')
        self.multitask_button.setIcon(tabler_icon('list-details'))
        self.multitask_button.clicked.connect(lambda: owner.select_page('workflows'))
        self.manage_button = migrated_button('管理')
        self.manage_button.setIcon(tabler_icon('layers-intersect'))
        self.manage_button.clicked.connect(lambda: owner.select_page('management'))
        self.plugins_button = migrated_button('插件')
        self.plugins_button.setIcon(tabler_icon('plug'))
        self.plugins_button.clicked.connect(lambda: owner.select_page('plugins'))
        for button in (self.initialize_button, self.multitask_button, self.manage_button, self.plugins_button):
            buttons.addWidget(button, 1)
        self.task_card.add(buttons)
        self.cards.addWidget(self.task_card, 3)

        # Right column: Direct Server Shortcuts + Status / Recent Logs
        self.feedback = QWidget()
        feedback_column = QVBoxLayout(self.feedback)
        feedback_column.setContentsMargins(0, 0, 0, 0)
        feedback_column.setSpacing(10)

        shortcuts_card = Card('后台直连服务器快捷方式', margins=8)
        shortcut_grid = QGridLayout()
        shortcut_grid.setHorizontalSpacing(6)
        shortcut_grid.setVerticalSpacing(6)
        self.shortcut_buttons: dict[str, QPushButton] = {}
        for idx, (key, title_text, sub_text, badge_text, hot) in enumerate(_SERVER_SHORTCUTS):
            btn = LayoutButton()
            btn.setObjectName('StudioShortcutCard')
            btn.setProperty('hot', hot)
            btn.setAccessibleName(title_text)
            btn.setMinimumHeight(56)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            inner = QHBoxLayout(btn)
            inner.setContentsMargins(8, 6, 8, 6)
            inner.setSpacing(5)
            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(2)
            lbl_title = QLabel(title_text)
            lbl_title.setObjectName('StudioShortcutTitle')
            lbl_sub = QLabel(sub_text)
            lbl_sub.setObjectName('StudioShortcutSub')
            lbl_title.setAttribute(Qt.WA_TransparentForMouseEvents)
            lbl_sub.setAttribute(Qt.WA_TransparentForMouseEvents)
            text_col.addWidget(lbl_title)
            text_col.addWidget(lbl_sub)
            lbl_badge = QLabel(badge_text)
            lbl_badge.setObjectName('StudioShortcutBadge')
            lbl_badge.setAttribute(Qt.WA_TransparentForMouseEvents)
            inner.addLayout(text_col, 1)
            inner.addWidget(lbl_badge, 0, Qt.AlignVCenter)
            btn.clicked.connect(lambda _checked=False, k=key: self._trigger_shortcut(k))
            shortcut_grid.addWidget(btn, idx // 2, idx % 2)
            self.shortcut_buttons[key] = btn
        shortcuts_card.add(shortcut_grid)
        feedback_column.addWidget(shortcuts_card)

        state_card = Card('执行状态与最近日志', margins=10)
        phase_row = QHBoxLayout()
        phase_row.setSpacing(6)
        self.status_pulse = LivePulseDot()
        self.execution_phase = QLabel('就绪')
        self.execution_phase.setObjectName('StudioPhase')
        self.execution_detail = QLabel('尚未启动任务')
        self.execution_detail.setObjectName('Hint')
        self.execution_detail.setTextFormat(Qt.PlainText)
        self.execution_detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        phase_row.addWidget(self.status_pulse)
        phase_row.addWidget(self.execution_phase)
        phase_row.addWidget(self.execution_detail, 1)
        state_card.add(phase_row)

        metrics_row = QGridLayout()
        metrics_row.setSpacing(8)
        repeats_tile = QFrame()
        repeats_tile.setObjectName('StudioMetricTile')
        repeats_tile.setMinimumHeight(56)
        repeats_tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        repeats_col = QVBoxLayout(repeats_tile)
        repeats_col.setContentsMargins(10, 7, 10, 7)
        repeats_col.setSpacing(2)
        repeats_lbl = QLabel('计划轮次')
        repeats_lbl.setObjectName('StudioMetricLabel')
        self.metric_repeats_value = QLabel('1 轮')
        self.metric_repeats_value.setObjectName('StudioMetricValue')
        repeats_col.addWidget(repeats_lbl)
        repeats_col.addWidget(self.metric_repeats_value)

        timeout_tile = QFrame()
        timeout_tile.setObjectName('StudioMetricTile')
        timeout_tile.setMinimumHeight(56)
        timeout_tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        timeout_col = QVBoxLayout(timeout_tile)
        timeout_col.setContentsMargins(10, 7, 10, 7)
        timeout_col.setSpacing(2)
        timeout_lbl = QLabel('单轮超时')
        timeout_lbl.setObjectName('StudioMetricLabel')
        self.metric_timeout_value = QLabel('0 秒（不限）')
        self.metric_timeout_value.setObjectName('StudioMetricValue')
        timeout_col.addWidget(timeout_lbl)
        timeout_col.addWidget(self.metric_timeout_value)

        door_tile = QFrame()
        door_tile.setObjectName('StudioMetricTile')
        door_tile.setMinimumHeight(56)
        door_tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        door_col = QVBoxLayout(door_tile)
        door_col.setContentsMargins(10, 7, 10, 7)
        door_col.setSpacing(2)
        door_lbl = QLabel('打红门延迟')
        door_lbl.setObjectName('StudioMetricLabel')
        self.metric_red_door_value = QLabel(f'{self.red_door_delay_spin.value()} 秒')
        self.metric_red_door_value.setObjectName('StudioMetricValue')
        door_col.addWidget(door_lbl)
        door_col.addWidget(self.metric_red_door_value)

        nav_tile = QFrame()
        nav_tile.setObjectName('StudioMetricTile')
        nav_tile.setMinimumHeight(56)
        nav_tile.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        nav_col = QVBoxLayout(nav_tile)
        nav_col.setContentsMargins(10, 7, 10, 7)
        nav_col.setSpacing(2)
        nav_lbl = QLabel('调度引擎')
        nav_lbl.setObjectName('StudioMetricLabel')
        nav_val = QLabel('CD + 最短路')
        nav_val.setObjectName('StudioMetricValue')
        nav_col.addWidget(nav_lbl)
        nav_col.addWidget(nav_val)

        metrics_row.addWidget(repeats_tile, 0, 0)
        metrics_row.addWidget(timeout_tile, 0, 1)
        metrics_row.addWidget(door_tile, 1, 0)
        metrics_row.addWidget(nav_tile, 1, 1)
        state_card.add(metrics_row)

        self.recent_logs = QLabel('暂无事件记录')
        self.recent_logs.setObjectName('StudioLogBox')
        self.recent_logs.setTextFormat(Qt.PlainText)
        self.recent_logs.setWordWrap(True)
        self.recent_logs.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.recent_logs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        state_card.add(self.recent_logs, 1)

        full_logs = migrated_button('查看完整日志')
        full_logs.clicked.connect(lambda: owner.select_page('logs'))
        state_card.add(full_logs)
        feedback_column.addWidget(state_card, 1)

        self.cards.addWidget(self.feedback, 2)
        self.column.addLayout(self.cards, 1)

        self._logs_timer = QTimer(self)
        self._logs_timer.setSingleShot(True)
        self._logs_timer.timeout.connect(self._flush_recent_logs)
        for sig_name, slot in (
            ('logAppended', self._queue_recent_logs),
            ('libraryChanged', self.refresh_choices),
            ('libraryRefreshChanged', self.refresh_window),
            ('bindingChanged', self.refresh_window),
            ('workflowChanged', self._sync_preset_session),
        ):
            sig = getattr(context, sig_name, None)
            if sig is not None:
                sig.connect(slot)
        self.mode_combo.currentIndexChanged.connect(self._configuration_changed)
        self.first_combo.currentIndexChanged.connect(self._configuration_changed)
        self.cycle_combo.currentIndexChanged.connect(self._configuration_changed)
        self.repeats_spin.valueChanged.connect(self._configuration_changed)
        self.timeout_spin.valueChanged.connect(self._configuration_changed)
        self.refresh_choices()
        self.refresh_window()

    def _trigger_shortcut(self, key: str) -> None:
        handler = getattr(self.owner, 'open_server_shortcut', None)
        if handler is not None:
            handler(key)

    def set_red_door_delay_seconds(self, seconds: int) -> None:
        clamped = max(0, min(120, int(seconds)))
        blocked = self.red_door_delay_spin.blockSignals(True)
        try:
            self.red_door_delay_spin.setValue(clamped)
        finally:
            self.red_door_delay_spin.blockSignals(blocked)
        if hasattr(self, 'metric_red_door_value'):
            self.metric_red_door_value.setText(f'{clamped} 秒')

    def _on_red_door_delay_changed(self, value: int) -> None:
        if hasattr(self, 'metric_red_door_value'):
            self.metric_red_door_value.setText(f'{int(value)} 秒')
        try:
            autoroute_defaults.save_defaults(
                self.context.settings,
                'script',
                {'RED_DOOR_NO_MOB_DELAY_SECONDS': int(value)},
            )
            autoroute_defaults.save_defaults(
                self.context.settings,
                'navigation',
                {'red_door_no_mob_delay_seconds': float(value)},
            )
        except Exception:
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow(self.owner.width())

    def _reflow(self, width):
        density = 'wide' if width >= 1100 else 'normal' if width >= 720 else 'compact'
        if density == self._layout_density:
            return
        self._layout_density = density
        margin = 24 if density == 'wide' else 16 if density == 'normal' else 12
        self.column.setContentsMargins(margin, margin, margin, margin)
        self.cards.setDirection(QBoxLayout.TopToBottom if density == 'compact' else QBoxLayout.LeftToRight)
        self.cards.setStretch(0, 0 if density == 'compact' else 3)
        self.cards.setStretch(1, 0 if density == 'compact' else 2)
        self.feedback.setMinimumWidth(0 if density == 'compact' else 200)
        if hasattr(self, '_head_pills'):
            for pill in self._head_pills:
                pill.setVisible(density != 'compact')

    def update_availability(self, can_change):
        preset = self._preset_session is self.context.workflow_session and self._preset_session is not None
        mode = self.mode_combo.currentData()
        editable = can_change and not preset
        self.preset_combo.setEnabled(can_change)
        self.mode_combo.setEnabled(editable)
        if hasattr(self, 'mode_buttons'):
            for button in self.mode_buttons.buttons():
                button.setEnabled(editable)
        self.first_combo.setEnabled(editable and mode != 'cycle')
        self.cycle_combo.setEnabled(editable and mode != 'first')
        self.repeats_spin.setEnabled(editable and mode != 'first')
        self.timeout_spin.setEnabled(editable)
        if hasattr(self, 'red_door_delay_spin'):
            self.red_door_delay_spin.setEnabled(can_change)
        configured = getattr(self.owner.workflows_page, 'can_run', True) if preset else bool(
            (mode != 'cycle' and self.first_combo.currentData()) or
            (mode != 'first' and self.cycle_combo.currentData()))
        self.save_button.setEnabled(can_change and configured)
        if preset:
            message = '此预设在多任务中编辑（脚本内自动索敌/寻路/打红门）。' if configured else '此预设没有可执行步骤；请在多任务中编辑。'
        else:
            message = ('配置已就绪。' if configured else
                       '选择首次或循环脚本后可运行、保存预设。')
        if not can_change:
            message = '任务执行或清理期间，配置暂不可更改。'
        self.configuration_hint.setText(message)
        self.save_button.setToolTip(message)
        if hasattr(self, 'metric_repeats_value'):
            self.metric_repeats_value.setText('1 轮' if mode == 'first' else f'{self.repeats_spin.value()} 轮')
            timeout_val = self.timeout_spin.value()
            self.metric_timeout_value.setText('0 秒（不限）' if timeout_val <= 0 else f'{timeout_val} 秒')
        if hasattr(self, 'metric_red_door_value') and hasattr(self, 'red_door_delay_spin'):
            self.metric_red_door_value.setText(f'{self.red_door_delay_spin.value()} 秒')

    def set_execution_state(self, phase, label, detail):
        presentation = phase, label, detail
        if presentation == self._presentation:
            return
        self._presentation = presentation
        if hasattr(self, 'status_pulse'):
            self.status_pulse.set_phase(phase)
        self.execution_phase.setText(label)
        self.execution_phase.setProperty('phase', phase)
        self.execution_phase.style().unpolish(self.execution_phase)
        self.execution_phase.style().polish(self.execution_phase)
        self.execution_detail.setText('尚未启动任务' if phase == 'idle' and not detail else detail)
        self.execution_detail.setToolTip(detail)

    def _queue_recent_logs(self, _line=''):
        self._logs_dirty = True
        if self.isVisible() and not self._logs_timer.isActive():
            self._logs_timer.start(80)

    def _flush_recent_logs(self):
        if not self.isVisible() or not self._logs_dirty:
            return
        # Read the existing bounded event store, never maintain a second log model.
        lines = list(islice(reversed(self.context.log_lines), 4))
        self.recent_logs.setText('\n'.join(line[:240] + ('…' if len(line) > 240 else '')
                                           for line in reversed(lines)) if lines else '暂无事件记录')
        self._logs_dirty = False

    def showEvent(self, event):
        super().showEvent(event)
        self._reflow(self.owner.width())
        if self._logs_dirty:
            self._queue_recent_logs()

    def refresh_window(self):
        self.window_label.setText(self.context.bound_title if self.context.bound_window else '未绑定窗口')
        self.window_label.setToolTip(self.window_label.text())
        running = bool(getattr(self.context, 'library_refresh_running', False))
        cancelling = bool(getattr(self.context, 'library_refresh_cancelling', False))
        saving = bool(getattr(self.context, 'script_save_running', False))
        committing = bool(getattr(self.context, 'script_save_committing', False))
        text = '正在提交' if committing else '取消中…' if cancelling else '取消保存' if saving else '取消刷新' if running else '初始化'
        self.initialize_button.setText(text)
        self.initialize_button.setToolTip(
            '正在提交脚本引用，请等待完成' if committing
            else '正在准备脚本保存，点击取消保存及索引刷新' if saving and not cancelling
            else '正在刷新资料库，点击取消' if running and not cancelling else text)
        self.initialize_button.setEnabled(not cancelling and (running or bool(self.context.bound_window)))

    def initialize(self):
        self.refresh_window()
        if self.context.library_refresh_running:
            self.context.cancel_library_refresh()
        else:
            self.context.start_library_refresh()

    def refresh_choices(self):
        scripts = script_choices(self.context.library, '')
        workflows = [item for item in self.context.library if item.kind == 'workflow']
        duplicate_names = Counter(item.name for item in workflows)
        presets = [(item.path, item.name if duplicate_names[item.name] == 1 else
                    f'{item.name} · {storage.display_path(Path(item.path))}') for item in workflows]
        for combo, kind in ((self.preset_combo, 'workflow'), (self.first_combo, 'script'),
                            (self.cycle_combo, 'script')):
            selected = combo.currentData()
            blocked = combo.blockSignals(True)
            combo.clear()
            combo.addItem('新建任务配置' if kind == 'workflow' else '不执行', None)
            for path, title in presets if kind == 'workflow' else scripts:
                combo.addItem(title, str(path))
                combo.setItemData(combo.count() - 1, str(path), Qt.ToolTipRole)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
            combo.blockSignals(blocked)
        if self._preset_session is self.context.workflow_session and self._preset_session is not None:
            self._set_preset_read_only(True)
        self.update_availability(self.owner._can_change_task())

    def _configuration_changed(self, *_args):
        self._preset_session = None
        self.preset_combo.setCurrentIndex(0)
        mode = self.mode_combo.currentData()
        self.first_combo.setEnabled(mode != 'cycle')
        self.cycle_combo.setEnabled(mode != 'first')
        self.repeats_spin.setEnabled(mode != 'first')
        self.owner._update_controls()

    def _load_preset(self, _index):
        path = self.preset_combo.currentData()
        if not path:
            self._preset_session = None
            self._set_preset_read_only(False)
            self.owner._update_controls()
            return
        if not self.owner._can_change_task():
            session = self.context.workflow_session
            selected = str(session.path) if session is not None and session.path else None
            self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(selected)))
            return
        if self.owner.workflows_page.open_path(path):
            self._preset_session = self.context.workflow_session
            self._set_preset_read_only(True)
            self.preset_combo.setCurrentIndex(self.preset_combo.findData(path))
            self.owner._show_task('workflow')
            self.owner._update_controls()
        else:
            session = self.context.workflow_session
            selected = str(session.path) if session is not None and session.path else None
            self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(selected)))

    def _set_preset_read_only(self, selected):
        for control in (self.mode_combo, self.first_combo, self.cycle_combo,
                        self.repeats_spin, self.timeout_spin):
            control.setEnabled(not selected)
            control.setToolTip('此预设在多任务中编辑。' if selected else '')
        for combo in (self.first_combo, self.cycle_combo):
            blocked = combo.blockSignals(True)
            combo.setPlaceholderText('在多任务中查看' if selected else '不执行')
            combo.setCurrentIndex(-1 if selected else 0)
            combo.blockSignals(blocked)

    def _sync_preset_session(self):
        if self._preset_session is not self.context.workflow_session:
            was_preset = self._preset_session is not None
            self._preset_session = None
            self.preset_combo.setCurrentIndex(0)
            if was_preset:
                self._set_preset_read_only(False)

    def _view_script(self, combo):
        path = combo.currentData()
        if path:
            self.owner.open_script_path(path)
        else:
            self.owner.select_page('scripts')

    @property
    def can_run(self):
        if self._preset_session is self.context.workflow_session and self._preset_session is not None:
            return getattr(self.owner.workflows_page, 'can_run', True)
        mode = self.mode_combo.currentData()
        return bool((mode != 'cycle' and self.first_combo.currentData()) or
                    (mode != 'first' and self.cycle_combo.currentData()))

    def prepare_workflow(self, name=None):
        if not self.owner._can_change_task() or not self.can_run:
            return False
        if not self.owner.workflows_page.confirm_discard():
            return False
        session = self.context.workflow_session
        if session is self._prepared_session and session is not None:
            session.checkpoint()
            session.workflow.steps.clear()
            if name is not None:
                session.workflow.name = name
        else:
            session = self.context.new_workflow(name or '任务预设')
        self._prepared_session = session
        mode = self.mode_combo.currentData()
        for combo, repeats, enabled in ((self.first_combo, 1, mode != 'cycle'),
                                         (self.cycle_combo, self.repeats_spin.value(), mode != 'first')):
            path = combo.currentData()
            if enabled and path:
                session.add_step({'kind': 'script', 'script': path, 'repeats': repeats,
                                  'timeout_seconds': self.timeout_spin.value()})
        self.owner.workflows_page._bind_session(session, warn=False)
        self.owner._show_task('workflow')
        return True

    def run_task(self):
        if not self.can_run:
            return False
        preset_active = self._preset_session is self.context.workflow_session and self._preset_session is not None
        if not preset_active and not self.prepare_workflow():
            return False
        return self.owner.workflows_page._run_all()

    def save_preset(self):
        if not self.owner._can_change_task() or not self.can_run:
            return
        if self._preset_session is self.context.workflow_session and self._preset_session is not None:
            self.owner.workflows_page._save()
            return
        name, accepted = QInputDialog.getText(self, '保存任务预设', '预设名称')
        if not accepted or not name.strip():
            return
        if not self.prepare_workflow(name.strip()):
            return
        try:
            saved = self.context.save_workflow()
        except (OSError, ValueError) as exc:
            self.owner.banner.show_message(str(exc), 'error')
            return
        self.refresh_choices()
        self.preset_combo.setCurrentIndex(self.preset_combo.findData(str(saved)))
        self._preset_session = self.context.workflow_session
        self.owner.banner.show_message(f'已保存预设：{saved.name}', 'info')
