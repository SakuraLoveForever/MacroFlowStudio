"""Recipe selection and status for the background homeland workbench."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QListWidget, QListWidgetItem, QSizePolicy, QStackedWidget, QStyle,
    QStyleOptionComboBox, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from macroflow.execution.homeland import partition_recipes
from .controls import ElidedComboDelegate
from .theme import PALETTE
from .widgets import Card, danger_button, ghost_button, muted
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_scroll, set_plugin_action
from .homeland_status import duration_text, history_rows, recipe_status_text, time_text


_COMPACT_SIZE = QSize(626, 333)
_WORKBENCH_STATUS_SIZE = QSize(800, 540)
_RECIPE_POPUP_WIDTH = 492
_RECIPE_TEXT_ROLE = Qt.UserRole + 1
_WRAP = Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap | Qt.TextWrapAnywhere


def _recipe_materials(recipe):
    return '；'.join(f'{item["name"]} × {item["amount"]}' for item in recipe['materials'])


def _recipe_text(recipe):
    unlocked = recipe['unlocked']
    state = '待同步' if unlocked is None else '已解锁' if unlocked else '未解锁'
    return f'#{recipe["id"]} {recipe["name"]}', state, _recipe_materials(recipe)


def recipe_label(recipe):
    title, state, materials = _recipe_text(recipe)
    return f'{title}（{state}）— {materials}'


class _RecipeDelegate(ElidedComboDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = Qt.ElideNone

    @staticmethod
    def _lines(option, recipe_text, width):
        title, state, materials = recipe_text
        title_font = QFont(option.font)
        title_font.setBold(True)
        metrics = option.fontMetrics
        state_width = metrics.horizontalAdvance(state)
        width = max(1, width - 20)
        title_width = max(1, width - state_width - 12)
        title_height = QFontMetrics(title_font).boundingRect(QRect(0, 0, title_width, 0), _WRAP, title).height()
        title_height = max(title_height, metrics.height())
        materials = f'材料  {materials}'
        material_height = metrics.boundingRect(QRect(0, 0, width, 0), _WRAP, materials).height()
        return title_font, title_width, title_height, materials, material_height

    def sizeHint(self, option, index):
        recipe_text = index.data(_RECIPE_TEXT_ROLE)
        if recipe_text is None:
            return super().sizeHint(option, index)
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        view = self.parent().view()
        scrollbar = view.style().pixelMetric(QStyle.PM_ScrollBarExtent, None, view)
        viewport_width = view.width() - 2 * view.frameWidth() - scrollbar
        width = option.rect.width() if option.rect.width() > 0 else viewport_width
        _, _, title_height, _, material_height = self._lines(styled, recipe_text, width)
        return QSize(0, max(48, title_height + material_height + 14))

    def paint(self, painter, option, index):
        if isinstance(option.widget, QComboBox):
            combo = option.widget
            field = QStyleOptionComboBox()
            combo.initStyleOption(field)
            combo.style().drawControl(QStyle.CE_ComboBoxLabel, field, painter, combo)
            return
        recipe_text = index.data(_RECIPE_TEXT_ROLE)
        if recipe_text is None:
            super().paint(painter, option, index)
            return
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        styled.text = ''
        widget = styled.widget or self.parent()
        widget.style().drawControl(QStyle.CE_ItemViewItem, styled, painter, widget)
        title_font, title_width, title_height, materials, material_height = self._lines(
            styled, recipe_text, styled.rect.width())
        rect = styled.rect.adjusted(10, 6, -10, 0)
        title, state, _ = recipe_text
        enabled = bool(styled.state & QStyle.State_Enabled)
        selected = bool(styled.state & QStyle.State_Selected)
        state_color = PALETTE.accent if selected else PALETTE.success if state == '已解锁' else PALETTE.muted
        painter.save()
        painter.setFont(title_font)
        painter.setPen(QColor(PALETTE.text if enabled else PALETTE.muted))
        painter.drawText(QRect(rect.x(), rect.y(), title_width, title_height), _WRAP, title)
        painter.setFont(styled.font)
        painter.setPen(QColor(state_color))
        painter.drawText(QRect(rect.x(), rect.y(), rect.width(), title_height), Qt.AlignRight | Qt.AlignTop, state)
        painter.setPen(QColor(PALETTE.text_2 if enabled else PALETTE.muted))
        painter.drawText(QRect(rect.x(), rect.y() + title_height + 2, rect.width(), material_height), _WRAP, materials)
        painter.restore()


class _RecipeCombo(QComboBox):
    def __init__(self, accessible_name):
        super().__init__()
        self.setAccessibleName(accessible_name)
        self.setProperty('_layout_managed', True)
        self.setProperty('_fixed_content_width', True)
        self.setProperty('_popup_width_managed', True)
        self.setFixedWidth(96)
        self.setItemDelegate(_RecipeDelegate(self))
        self.view().setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view().setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)

    def add_recipe(self, recipe):
        self.addItem(recipe_label(recipe), recipe['id'])
        self.setItemData(self.count() - 1, _recipe_text(recipe), _RECIPE_TEXT_ROLE)

    def initStyleOption(self, option):
        super().initStyleOption(option)
        recipe_id = self.currentData()
        option.currentText = f'#{recipe_id}' if recipe_id is not None else self.currentText()

    def showPopup(self):
        view = self.view()
        popup = view.window()
        screen = self.screen().availableGeometry()
        margins = popup.contentsMargins()
        view.setFixedWidth(min(_RECIPE_POPUP_WIDTH, screen.width()) - margins.left() - margins.right())
        view.doItemsLayout()
        super().showPopup()
        right = self.mapToGlobal(QPoint(self.width(), 0)).x()
        left = min(max(screen.left(), right - popup.width()), screen.right() + 1 - popup.width())
        popup.move(left, popup.y())


def history_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.setMinimumHeight(150)
    return table


def update_history(table, rows):
    if getattr(table, '_history_rows', None) == rows:
        return
    table._history_rows = rows
    table.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        for column, value in enumerate(row):
            table.setItem(row_index, column, QTableWidgetItem(value))


class _WorkbenchStatusCard(Card):
    def __init__(self, slot):
        super().__init__(f'工作台 {slot}', '未启用', margins=10)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.header.layout().setContentsMargins(10, 6, 10, 6)
        self.details_label = muted('')
        self.details_label.setTextFormat(Qt.PlainText)
        self.details_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.error_label = muted('')
        for label in (self.hint_label, self.error_label):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(False)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.add(self.details_label)
        self.add(self.error_label)
        self.body_layout.addStretch()

    def refresh(self, row):
        title = f'#{row["recipe_id"]} {row["name"]}' if row is not None else '未启用'
        self.hint_label.setText(title)
        self.details_label.setText(recipe_status_text(row) if row is not None else '')
        self.details_label.setVisible(row is not None)
        error = row['status'] if row is not None and row['phase'] == 'failed' else ''
        summary = error.splitlines()[0] if error else ''
        self.error_label.setText(summary)
        self.error_label.setToolTip(error if error != summary else '')
        self.error_label.setVisible(bool(error))


class HomelandWindow(QDialog):
    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self.service = context.homeland_service
        self._recipe_states = None
        self.setWindowTitle('荣光号后台制作')
        layout = QVBoxLayout(self)
        body = QHBoxLayout()
        body.setSpacing(12)
        layout.addLayout(body, 1)
        self.navigation = QListWidget()
        self.navigation.setObjectName('DialogNavigation')
        self.navigation.setAccessibleName('荣光号页面')
        self.navigation.setFixedSize(104, 160)
        self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.navigation.setStyleSheet(f"""
            QListWidget#DialogNavigation::item:disabled {{
                padding-left: 5px; color: {PALETTE.muted}; font-weight: 600;
            }}
        """)
        body.addWidget(self.navigation, 0, Qt.AlignTop)

        content = QVBoxLayout()
        content.setSpacing(7)
        body.addLayout(content, 1)
        self.heading = QLabel()
        self.heading.setObjectName('PageTitle')
        self.run_indicator = muted('')
        header = QHBoxLayout()
        header.addWidget(self.heading, 1)
        header.addWidget(self.run_indicator)
        content.addLayout(header)
        self.workbench_hint = muted('两个工作台独立计时。选择后按已保存配方制作。')
        content.addWidget(self.workbench_hint)
        self._running_sections = (False, False)
        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        pages = []
        for group in ('工作台', '宝箱'):
            heading = QListWidgetItem(group, self.navigation)
            heading.setFlags(Qt.NoItemFlags)
            heading.setSizeHint(QSize(80, 24))
            for name in ('配方', '状态'):
                item = QListWidgetItem(name, self.navigation)
                item.setSizeHint(QSize(80, 24))
                item.setData(Qt.AccessibleTextRole, f'{group} {name}')
                item.setData(Qt.UserRole, (len(pages), f'{group}{name}'))
                scroll, page = plugin_scroll(spacing=8)
                page.setContentsMargins(0, 0, 0, 0)
                self.stack.addWidget(scroll)
                pages.append(page)
        selection, status, chest_selection, chest_status = pages

        self.recipe_combos, self.recipe_title_labels, self.summary_labels, self.detail_labels = [], [], [], []
        for slot in range(1, 3):
            card = Card(f'工作台 {slot}', '未启用')
            card.header.layout().setContentsMargins(12, 4, 12, 4)
            card.body_layout.setContentsMargins(12, 3, 12, 3)
            card.body_layout.setSpacing(2)
            combo = _RecipeCombo(f'荣光号工作台 {slot} 制作配方')
            card.title_label.setBuddy(combo)
            combo.currentIndexChanged.connect(self.refresh_details)
            combo.currentIndexChanged.connect(lambda _index, slot=slot: self.save_selection(slot))
            card.add_header_action(combo)
            self.recipe_combos.append(combo)
            title = QLabel()
            title.setObjectName('CardTitle')
            title.setTextFormat(Qt.PlainText)
            title.setWordWrap(True)
            detail = muted('')
            detail.setTextFormat(Qt.PlainText)
            card.add(title)
            card.add(detail)
            selection.addWidget(card)
            self.recipe_title_labels.append(title)
            self.summary_labels.append(card.hint_label)
            self.detail_labels.append(detail)
        locked_row = QHBoxLayout()
        locked_row.setContentsMargins(12, 0, 12, 0)
        locked_row.setSpacing(12)
        locked_label = muted('未解锁配方 · 仅查看')
        self.locked_combo = _RecipeCombo('荣光号未解锁配方')
        self.locked_combo.setToolTip('未解锁配方仅供查看，不能开始制作。')
        locked_label.setBuddy(self.locked_combo)
        locked_row.addWidget(locked_label, 1)
        locked_row.addWidget(self.locked_combo)
        selection.addLayout(locked_row)
        selection.addStretch(1)

        self.status_label = muted('')
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.history_table = history_table(['时间', '工作台 / 配方', '操作', '结果'])
        self.history_table.setMinimumHeight(208)
        self.history_table.setWordWrap(True)
        history_rows_header = self.history_table.verticalHeader()
        history_rows_header.setMinimumSectionSize(32)
        history_rows_header.setSectionResizeMode(QHeaderView.ResizeToContents)
        history_header = self.history_table.horizontalHeader()
        history_header.setStretchLastSection(False)
        for column, width in enumerate((113, 222, 91)):
            history_header.setSectionResizeMode(column, QHeaderView.Fixed)
            history_header.resizeSection(column, width)
        history_header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.history_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.history_table.setAccessibleName('工作台领取与制作历史')
        workbench_history = Card('领取与制作历史')
        workbench_history.body_layout.setContentsMargins(10, 12, 10, 12)
        workbench_history.add(self.history_table, 1)
        workbench_history.add(self.status_label)
        workbench_status = QHBoxLayout()
        workbench_status.setSpacing(10)
        self.workbench_status_cards = [_WorkbenchStatusCard(slot) for slot in (1, 2)]
        for card in self.workbench_status_cards:
            workbench_status.addWidget(card, 1)
        workbench_history.add(workbench_status)
        status.addWidget(workbench_history, 1)

        from .homeland_chest_panel import HomelandChestPanel
        self.chest_panel = HomelandChestPanel(context, chest_selection, chest_status)
        self.pause_button = danger_button('暂停制作', self.toggle_workbench)
        self.refresh_button = ghost_button('刷新', self.service.request_refresh)
        self.actions = QStackedWidget()
        self.actions.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        for refresh, pause in ((self.refresh_button, self.pause_button),
                               (self.chest_panel.refresh_button, self.chest_panel.pause_button)):
            controls = QWidget()
            row = QHBoxLayout(controls)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            row.addWidget(refresh)
            row.addWidget(pause)
            self.actions.addWidget(controls)
        footer = QHBoxLayout()
        footer.setSpacing(6)
        footer.addWidget(muted('关闭后继续 · F12 停止'), 1)
        footer.addWidget(self.actions)
        footer.addWidget(ghost_button('关闭', self.close))
        layout.addLayout(footer)

        self._automatic_size = None
        self.navigation.currentItemChanged.connect(self._select_page)
        self.navigation.setCurrentRow(1)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()
        self.service.request_refresh()
        fit_plugin_dialog(self, width=_COMPACT_SIZE.width(), height=_COMPACT_SIZE.height())
        self._automatic_size = self.size()

    def _select_page(self, item, _previous):
        if item is None:
            return
        data = item.data(Qt.UserRole)
        if data is None:
            return
        index, title = data
        was_workbench_status = self.stack.currentIndex() == 1
        self.stack.setCurrentIndex(index)
        self.actions.setCurrentIndex(index // 2)
        self.heading.setText(title)
        self.workbench_hint.setVisible(index == 0)
        self._update_run_indicator()
        workbench_status = index == 1
        if workbench_status != was_workbench_status and self.size() == self._automatic_size:
            size = _WORKBENCH_STATUS_SIZE if workbench_status else _COMPACT_SIZE
            fit_plugin_dialog(self, width=size.width(), height=size.height(), focus=False)
            self._automatic_size = self.size()

    def _update_run_indicator(self):
        active = self._running_sections[self.actions.currentIndex()]
        self.run_indicator.setText('● 自动制作已启用' if active else '未启用')
        style = f'color: {PALETTE.success};' if active else ''
        if self.run_indicator.styleSheet() != style:
            self.run_indicator.setStyleSheet(style)

    def start(self):
        try:
            self.service.start()
            self.service.start_listening()
        except (OSError, ValueError, RuntimeError) as exc:
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def toggle_workbench(self):
        state = self.service.snapshot()
        if state['running'] or state.get('resume_requested', False):
            self.service.stop_workbench()
            self.refresh()
        else:
            self.start()

    def refresh_details(self):
        for slot, (combo, title, detail) in enumerate(zip(
                self.recipe_combos, self.recipe_title_labels, self.detail_labels), 1):
            recipe = self.service.client.catalog.get(combo.currentData())
            title.setVisible(recipe is not None)
            if recipe is None:
                detail.setText('选择已解锁配方后自动运行。')
                detail.setToolTip('')
                continue
            materials = _recipe_materials(recipe)
            rewards = '；'.join(f'{item["name"]} × {item["num"]}' for item in recipe['rewards'])
            duration = duration_text(recipe['duration_ms'] / 1000)
            title.setText(recipe['name'])
            detail.setText(f'材料  {materials}\n产出  {rewards} · {duration}')
            detail.setToolTip(f'工作台 {slot} · #{recipe["id"]} {recipe["name"]}\n'
                              f'材料：{materials}\n产出：{rewards}\n每次用时：{duration}\n'
                              f'解锁条件：{recipe["unlock_description"]}')

    def save_selection(self, slot):
        choices = (self.service.snapshot()['selected_recipe_ids'] + [None, None])[:2]
        choices[slot - 1] = self.recipe_combos[slot - 1].currentData()
        try:
            self.service.set_recipes(choices)
            self.service.start_listening()
        except (OSError, ValueError, RuntimeError) as exc:
            self._recipe_states = None
            self.refresh()
            self.status_label.setText(str(exc))
            return
        self.refresh()

    def refresh(self):
        state = self.service.snapshot()
        self.chest_panel.refresh(state['chest'])
        recipes = state['recipes']
        selected_recipes = (state['selected_recipe_ids'] + [None, None])[:2]
        unlocked_recipes, locked_recipes = partition_recipes(recipes, last_unlocked=state.get('last_unlocked', ()))
        available = frozenset(row['id'] for row in unlocked_recipes)
        recipe_states = (tuple((row['id'], row['unlocked']) for row in recipes),
                         available, tuple(selected_recipes))
        if recipe_states != self._recipe_states:
            for combo, selected in zip(self.recipe_combos, selected_recipes):
                combo.blockSignals(True)
                combo.clear()
                combo.addItem('不启用', None)
                for recipe in recipes:
                    recipe_id = recipe['id']
                    if recipe_id in available or recipe_id == selected:
                        combo.add_recipe(recipe)
                        if recipe_id not in available:
                            combo.model().item(combo.count() - 1).setEnabled(False)
                index = combo.findData(selected)
                combo.setCurrentIndex(max(0, index))
                combo.blockSignals(False)
            self.locked_combo.clear()
            for recipe in locked_recipes:
                self.locked_combo.add_recipe(recipe)
            self._recipe_states = recipe_states
            self.refresh_details()
        for combo in self.recipe_combos:
            combo.setEnabled(True)
        active = state['running'] or state.get('resume_requested', False)
        self._running_sections = active, state['chest'].get('running', False)
        self._update_run_indicator()
        set_plugin_action(self.pause_button, '暂停制作' if active else '恢复制作', stopping=active)
        self.pause_button.setEnabled(True)
        self.refresh_button.setEnabled(not state['busy'])
        self.status_label.setText(state['status'])
        rows_by_slot = {row['slot']: row for row in state['workbench']}
        for slot, label in enumerate(self.summary_labels, 1):
            row = rows_by_slot.get(slot)
            self.workbench_status_cards[slot - 1].refresh(row)
            selected = selected_recipes[slot - 1]
            if row is None:
                summary = '未启用'
            elif state.get('persistence_error'):
                summary = '配方保存失败 · 当前选择暂留在本次运行中'
            elif selected != row['recipe_id']:
                summary = ('已保存新配方 · 当前配方完成并领取后生效' if selected is not None
                           else '已停用续造 · 当前配方仍在制作或待领取')
            elif not active:
                summary = '配方已保存 · 恢复自动制作后按状态继续'
            else:
                summary = f'预计完成：{time_text(row["ready_at"])} · ' + (
                    '待同步' if row['next_action_in'] is None else duration_text(row['next_action_in']))
            label.setText(summary)
        update_history(self.history_table, history_rows(state['history'], self.service.client.catalog))

    def dispose_panel(self):
        self._timer.stop()
        if self.context.homeland_window is self:
            self.context.homeland_window = None

    def closeEvent(self, event):
        self.dispose_panel()
        super().closeEvent(event)


def open_homeland_window(context, parent=None):
    window = getattr(context, 'homeland_window', None)
    if window is None:
        window = HomelandWindow(context, parent)
        context.homeland_window = window
    window.show()
    window.raise_()
    window.refresh()
    return window
