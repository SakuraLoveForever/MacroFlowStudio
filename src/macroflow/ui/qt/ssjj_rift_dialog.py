"""Settings and status for the resident Rift run."""
from PySide6.QtCore import QRect, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLayout, QSizePolicy, QSpinBox,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidgetItem, QTabWidget, QVBoxLayout,
    QWidget,
)

from macroflow.execution.ssjj_rift_catalog import (
    CHAPTERS, CHAPTER_STAGES, rift_chapter_minutes, rift_chapter_selection, rift_run_selection,
)
from .controls import ElidedTextDelegate
from .homeland_dialog import history_table
from .ssjj_rift_map_view import RiftLiveMapPage, RiftMapDialog
from .theme import PALETTE
from .widgets import Card, danger_button, muted, primary_button, standard_button
from .widgets.common import hbox
from .widgets.plugin_dialog import fit_plugin_dialog


RIFT_TITLE = '次元裂隙'
_SETTINGS_KEY = 'ssjj_rift'
_PANEL_WIDTH, _PANEL_HEIGHT = 732, 534
_LOG_LEVEL_COLORS = {
    '信息': (PALETTE.accent, PALETTE.accent_soft),
    '重试': (PALETTE.warning, PALETTE.warning_soft),
    '成功': (PALETTE.success, PALETTE.success_soft),
    '停止': (PALETTE.muted, PALETTE.surface_hover),
    '错误': (PALETTE.danger, PALETTE.danger_soft),
}


def _rift_table(headers, row_height):
    table = history_table(headers)
    table.setObjectName('RiftTable')
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
    table.verticalHeader().setDefaultSectionSize(row_height)
    return table


class _LogLevelBadge(QStyledItemDelegate):
    def paint(self, painter, option, index):
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        level, item.text = item.text, ''
        item.widget.style().drawControl(QStyle.CE_ItemViewItem, item, painter, item.widget)
        foreground, background = _LOG_LEVEL_COLORS.get(level, _LOG_LEVEL_COLORS['信息'])
        badge = QRect(0, 0, 36, 18)
        badge.moveCenter(item.rect.center())
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(badge, 4, 4)
        painter.setFont(item.font)
        painter.setPen(QColor(foreground))
        painter.drawText(badge, Qt.AlignCenter, level)
        painter.restore()


def _snapshot(plugin):
    if plugin is None:
        return {}
    try:
        return plugin.snapshot()
    except (OSError, RuntimeError, ValueError) as exc:
        return {'status': f'读取状态失败：{exc}'}


def _status_text(state):
    if state.get('paused'):
        return '已暂停 · F8 继续'
    status = state.get('navigation_status') or state.get('status')
    if progress := state.get('test_progress'):
        if status and status not in ('就绪', progress):
            return f'{progress} · {status}'
        return str(progress)
    return str(status or '就绪')


def rift_status(plugin):
    return _status_text(_snapshot(plugin))


def _rift_active(plugin):
    return plugin is not None and (plugin.running or getattr(plugin, 'owns_game_resources', False))


def _rift_owner(context, preferred=None):
    standalone = getattr(context, 'rift_plugin', None)
    read_owners = getattr(context, '_rift_owners', None)
    owners = read_owners() if callable(read_owners) else ()
    active = next((plugin for plugin in owners if _rift_active(plugin)), None)
    if active is not None:
        return active
    if any(plugin is preferred for plugin in owners):
        return preferred
    return standalone if standalone is not None else next(iter(owners), None)


class _ChapterPage(QWidget):
    selectionChanged = Signal()
    mapRequested = Signal(int, str)

    def __init__(self, chapter_name, stages, enabled, selected, minutes):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        card = Card('关卡设置')
        card.body_layout.setContentsMargins(12, 8, 12, 8)
        card.body_layout.setSpacing(8)
        self.chapter_enabled = QCheckBox(f'启用{chapter_name}')
        self.chapter_enabled.setProperty('statusControl', True)
        self.chapter_enabled.setChecked(enabled)
        card.add_header_action(self.chapter_enabled)
        card.add_header_action(muted('按游戏关卡顺序'))

        self.stage_table = _rift_table(['关卡', '剩余挑战次数', '地图与路线'], 27)
        self.stage_table.setFixedHeight(192)
        self.stage_table.setRowCount(len(stages))
        columns = self.stage_table.horizontalHeader()
        columns.setStretchLastSection(False)
        columns.setSectionResizeMode(0, QHeaderView.Stretch)
        for column, width in ((1, 116), (2, 98)):
            columns.setSectionResizeMode(column, QHeaderView.Fixed)
            self.stage_table.setColumnWidth(column, width)
        self._stage_items = {}
        self._quota_items = {}
        for index, stage in enumerate(stages):
            name = QTableWidgetItem(stage.name)
            name.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            name.setCheckState(Qt.Checked if stage.difficulty_id in selected else Qt.Unchecked)
            self.stage_table.setItem(index, 0, name)
            self._stage_items[stage.difficulty_id] = name
            quota = QTableWidgetItem('待同步')
            quota.setForeground(QColor(PALETTE.muted))
            self.stage_table.setItem(index, 1, quota)
            self._quota_items[stage.map_id] = (quota, stage.challenge_limit)
            button = standard_button('地图', lambda _checked=False, stage=stage:
                                     self.mapRequested.emit(stage.map_id, stage.name))
            button.setAccessibleName(f'查看{stage.name}地图')
            button.setStyleSheet('padding-top: 0; padding-bottom: 0; min-height: 18px; max-height: 18px;')
            button.setFixedSize(80, 20)
            self.stage_table.setCellWidget(index, 2, hbox(1, button, 1, spacing=0))
        card.add(self.stage_table)

        selection = QHBoxLayout()
        selection.setSpacing(6)
        self.select_all_button = standard_button('全选', lambda: self._set_all(True))
        self.clear_button = standard_button('清空', lambda: self._set_all(False))
        self.selection_label = muted('')
        self.test_button = standard_button('测试本章')
        selection.addWidget(self.select_all_button)
        selection.addWidget(self.clear_button)
        selection.addWidget(self.selection_label)
        selection.addWidget(self.test_button)
        selection.addStretch(1)
        wait_label = muted('单局等待（分钟）')
        self.stay_minutes = QSpinBox()
        self.stay_minutes.setRange(1, 60)
        self.stay_minutes.setProperty('_layout_managed', True)
        self.stay_minutes.setAccessibleName(wait_label.text())
        self.stay_minutes.setFixedSize(62, 28)
        self.stay_minutes.setValue(minutes)
        selection.addWidget(hbox(wait_label, self.stay_minutes, spacing=8))
        card.add(selection)
        layout.addWidget(card)
        layout.addStretch(1)
        self.stage_table.itemChanged.connect(self.selectionChanged)
        self.chapter_enabled.toggled.connect(self.selectionChanged)

    def difficulty_ids(self):
        return [key for key, item in self._stage_items.items() if item.checkState() == Qt.Checked]

    def _set_all(self, checked):
        with QSignalBlocker(self.stage_table):
            for item in self._stage_items.values():
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.selectionChanged.emit()

    def refresh(self, running, remaining):
        self.chapter_enabled.setEnabled(not running)
        self.stay_minutes.setEnabled(not running)
        self.test_button.setEnabled(not running)
        editable = not running and self.chapter_enabled.isChecked()
        for control in (self.select_all_button, self.clear_button):
            control.setEnabled(editable)
        self.selection_label.setText(f'已选 {len(self.difficulty_ids())} 关')
        with QSignalBlocker(self.stage_table):
            flags = Qt.ItemIsSelectable
            if editable:
                flags |= Qt.ItemIsEnabled | Qt.ItemIsUserCheckable
            for item in self._stage_items.values():
                if item.flags() != flags:
                    item.setFlags(flags)
            for map_id, (item, maximum) in self._quota_items.items():
                count = remaining.get(map_id)
                known = type(count) is int and 0 <= count <= maximum
                text = f'{count} / {maximum}' if known else '待同步'
                if item.text() != text:
                    item.setText(text)
                    color = PALETTE.muted if not known else PALETTE.warning if count == 0 else PALETTE.text
                    item.setForeground(QColor(color))


class RiftNavigationWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self._error = ''
        self._log_plugin = None
        self._log_entries = ()
        self._was_running = False
        self._map_dialog = None
        self._map_dialog_live = False
        self._map_owner = None
        self.setWindowTitle(RIFT_TITLE)
        self.setAttribute(Qt.WA_DeleteOnClose)
        preferences = context.settings.get(_SETTINGS_KEY)
        if not isinstance(preferences, dict):
            preferences = {}
        selection = rift_chapter_selection(preferences)
        minutes = rift_chapter_minutes(preferences)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('RiftPages')
        self.tabs.setStyleSheet(f'''
            QTabWidget#RiftPages::pane {{
                background: transparent; border: none; border-top: 1px solid {PALETTE.border}; top: 0;
            }}
            QTableWidget#RiftTable {{
                border-radius: 8px; gridline-color: {PALETTE.border};
            }}
            QTableWidget#RiftTable::item {{ padding: 1px 6px; }}
            QTableWidget#RiftTable QHeaderView::section {{ padding: 4px 8px; }}
        ''')
        layout.addWidget(self.tabs, 1)
        self.chapter_pages = {}
        for chapter_id, name in CHAPTERS.items():
            enabled, selected = selection[chapter_id]
            page = _ChapterPage(name, CHAPTER_STAGES[chapter_id], enabled, selected, minutes[chapter_id])
            self.chapter_pages[chapter_id] = page
            self.tabs.addTab(page, name)
            page.selectionChanged.connect(self._selection_changed)
            page.mapRequested.connect(self._open_reference_map)
            page.stay_minutes.valueChanged.connect(self._selection_changed)
            page.test_button.clicked.connect(lambda _checked=False, chapter=chapter_id: self.start_test(chapter))
        self.live_page = RiftLiveMapPage()
        self.live_page.enlargeRequested.connect(self._open_live_map)
        self.live_page.referenceChanged.connect(self._refresh_live_map_dialog)
        self.tabs.addTab(self.live_page, '运行状态')
        self.log_page = self._make_log_page()
        self.tabs.addTab(self.log_page, '运行日志')

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.start_button = primary_button('开始跑图', self.start)
        self.stop_button = danger_button('停止（F12）', self.stop)
        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        controls.addWidget(self.status_label, 1)
        controls.addWidget(self.stop_button)
        controls.addWidget(standard_button('关闭', self.close))
        controls.addWidget(self.start_button)
        layout.addLayout(controls)

        self.tabs.currentChanged.connect(self.refresh)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        layout.setSizeConstraint(QLayout.SetNoConstraint)
        fit_plugin_dialog(self, width=_PANEL_WIDTH, height=_PANEL_HEIGHT, focus=False)
        layout.setContentsMargins(16, 12, 16, 10)
        layout.setSpacing(8)
        layout.setSizeConstraint(QLayout.SetMinimumSize)
        layout.activate()

    def _map_window(self, live):
        if self._map_dialog is None:
            self._map_dialog = RiftMapDialog(self)
        self._map_dialog_live = live
        self._map_dialog.setAttribute(Qt.WA_ShowWithoutActivating, self._was_running)
        return self._map_dialog

    def _open_reference_map(self, map_id, name):
        dialog = self._map_window(live=False)
        dialog.set_reference(map_id, name)
        dialog.show()
        dialog.raise_()

    def _open_live_map(self):
        if not self.live_page.snapshot.get('map_id'):
            return
        dialog = self._map_window(live=True)
        self._refresh_live_map_dialog()
        dialog.map_view.reset_zoom()
        dialog.show()
        dialog.raise_()

    def _refresh_live_map_dialog(self):
        if self._map_dialog is None or not self._map_dialog_live:
            return
        page = self.live_page
        self._map_dialog.set_live(page.snapshot, page.stage_name, page.reference_toggle.isChecked(),
                                  page.health_label.text())

    def _make_log_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        card = Card('运行记录', '按级别标记运行信息、重试、成功、停止和错误。')
        table = self.log_table = _rift_table(['时间', '级别', '运行记录'], 29)
        table.setAccessibleName('次元裂隙运行日志')
        table.setWordWrap(False)
        table.setVerticalScrollMode(QAbstractItemView.ScrollPerItem)
        columns = table.horizontalHeader()
        columns.setSectionResizeMode(0, QHeaderView.Fixed)
        columns.setSectionResizeMode(1, QHeaderView.Fixed)
        columns.setSectionResizeMode(2, QHeaderView.Stretch)
        table.setColumnWidth(0, 81)
        table.setColumnWidth(1, 60)
        table.setItemDelegateForColumn(1, _LogLevelBadge(table))
        table.setItemDelegateForColumn(2, ElidedTextDelegate(table))
        card.add(table, 1)
        layout.addWidget(card, 1)
        return page

    def _refresh_logs(self, plugin):
        entries = plugin.log_entries() if plugin is not None else ()
        previous = self._log_entries
        same_plugin = plugin is self._log_plugin
        if same_plugin and entries == previous:
            return
        table = self.log_table
        bar = table.verticalScrollBar()
        position = bar.value()
        following = not same_plugin or position == bar.maximum()
        if not same_plugin or not previous or not entries or entries[-1][0] < previous[-1][0]:
            removed = len(previous)
            incoming = entries
        else:
            removed = sum(sequence < entries[0][0] for sequence, *_ in previous)
            incoming = [entry for entry in entries if entry[0] > previous[-1][0]]
        table.setUpdatesEnabled(False)
        try:
            if removed == len(previous):
                table.setRowCount(0)
            else:
                for _ in range(removed):
                    table.removeRow(0)
            first = table.rowCount()
            table.setRowCount(first + len(incoming))
            for row, (_, stamp, level, message) in enumerate(incoming, first):
                time_item = QTableWidgetItem(stamp)
                time_item.setForeground(QColor(PALETTE.muted))
                table.setItem(row, 0, time_item)
                table.setItem(row, 1, QTableWidgetItem(level))
                table.setItem(row, 2, QTableWidgetItem(message))
        finally:
            table.setUpdatesEnabled(True)
        if following:
            table.scrollToBottom()
        else:
            bar.setValue(max(0, position - removed))
        self._log_plugin, self._log_entries = plugin, entries

    def _preferences(self):
        return {
            'chapters': {str(chapter_id): {'enabled': page.chapter_enabled.isChecked(),
                                          'difficulty_ids': page.difficulty_ids(),
                                          'stay_minutes': page.stay_minutes.value()}
                         for chapter_id, page in self.chapter_pages.items()},
        }

    def _persist(self, preferences):
        self.context.settings[_SETTINGS_KEY] = preferences
        self.context.save_settings()

    def _selection_changed(self, *_args):
        self._error = ''
        try:
            self._persist(self._preferences())
        except (OSError, ValueError) as exc:
            self._error = f'保存设置失败：{exc}'
        self.refresh()

    def start(self):
        self._error = ''
        try:
            preferences = self._preferences()
            selected, minutes = rift_run_selection(preferences)
            self._persist(preferences)
            self.context.start_standalone_rift(selected, chapter_minutes=minutes)
        except (OSError, RuntimeError, ValueError) as exc:
            self._error = str(exc)
        self.refresh()

    def start_test(self, chapter_id):
        self._error = ''
        try:
            minutes = self.chapter_pages[chapter_id].stay_minutes.value()
            self.context.start_standalone_rift(None, chapter_minutes={chapter_id: minutes}, test_chapter=chapter_id)
        except (OSError, RuntimeError, ValueError) as exc:
            self._error = str(exc)
        self.refresh()

    def stop(self):
        plugin = getattr(self.context, 'rift_plugin', None)
        if plugin is None:
            return
        self._error = ''
        try:
            plugin.stop()
        except (OSError, RuntimeError, ValueError) as exc:
            self._error = str(exc)
        self.refresh()

    def refresh(self):
        standalone = getattr(self.context, 'rift_plugin', None)
        plugin = _rift_owner(self.context, self._map_owner)
        running = _rift_active(plugin)
        started = running and not self._was_running
        self._was_running = running
        state = _snapshot(plugin)
        remaining = state.get('remaining_by_map') or {}
        enabled = [page for page in self.chapter_pages.values() if page.chapter_enabled.isChecked()]
        self.start_button.setEnabled(not running and any(page.difficulty_ids() for page in enabled))
        self.stop_button.setEnabled(bool(standalone is not None and standalone.running))
        self.start_button.setVisible(not running)
        self.stop_button.setVisible(running)
        for page in self.chapter_pages.values():
            page.refresh(running, remaining)
        status = self._error or _status_text(state)
        navigation = state.get('navigation_map')
        if plugin is not self._map_owner and not running and self.live_page.snapshot:
            navigation = None
        if navigation is not None:
            self._map_owner = plugin
        self.live_page.refresh(navigation, running=running, paused=bool(state.get('paused')), status=status)
        summary = status
        if running and self.live_page.stage_name and not self._error and not state.get('paused'):
            summary = f'当前关卡 · {self.live_page.stage_name}'
        elif status == '就绪':
            summary = '游戏顺序 · 勾选即时保存'
            status += f' · 已启用 {len(enabled)} 个章节'
        self.status_label.setText(summary)
        self.status_label.setToolTip(status if status != summary else "")
        if started:
            with QSignalBlocker(self.tabs):
                self.tabs.setCurrentWidget(self.live_page)
        if self._map_dialog_live and self._map_dialog.isVisible():
            self._refresh_live_map_dialog()
        if self.tabs.currentWidget() is self.log_page:
            self._refresh_logs(plugin)

    def dispose_panel(self):
        self._timer.stop()
        if getattr(self.context, 'ssjj_rift_window', None) is self:
            self.context.ssjj_rift_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_ssjj_rift_window(context, parent=None):
    window = getattr(context, 'ssjj_rift_window', None)
    if window is None:
        window = RiftNavigationWindow(context, parent)
        context.ssjj_rift_window = window
    window.setAttribute(Qt.WA_ShowWithoutActivating, _rift_active(_rift_owner(context)))
    window.show()
    window.raise_()
    window.refresh()
    return window
