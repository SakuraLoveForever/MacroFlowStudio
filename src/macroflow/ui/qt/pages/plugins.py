"""Plugin hub: background entry steps and external plugins.

Background actions use execution services and external plugins use the
local plugin directory.
"""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter

import os
import threading
import time

from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QHeaderView, QLineEdit, QSpinBox, QStackedWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget, QStyledItemDelegate, QStyle, QStyleOptionViewItem,
)

from macroflow.core import storage
from macroflow.core.external_plugins import ExternalPlugin, PLUGINS_DIR, discover_plugins
from macroflow.core.workflow_plugins import (
    BACKGROUND_GAME_PLUGINS, PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS, PLUGIN_WAIT_DEFAULT_SECONDS,
    PROCESS_ABSENCE_RESTART, plugin_wait_options, process_absence_config,
    visible_background_plugins,
)
from macroflow.execution.background_policy import no_focus_enabled
from macroflow.services import resident_services
from macroflow.services.plugin_settings import get_plugin_settings, save_plugin_settings, validate_plugin_settings
from macroflow.services.workflow import PLUGIN_LABELS
from macroflow.execution.adventure_recovery import SERVERS
from macroflow.execution.background_game_actions import run_background_game_action
from macroflow.execution.player import PlaybackStopped
from macroflow.execution.memory_plugin import plugin as memory_plugin
from ..adventure_dialog import open_adventure_window
from ..participation_weekly_dialog import open_participation_weekly_window
from ..rewards_dialog import open_rewards_window, reward_status_text
from ..homeland_dialog import open_homeland_window
from ..ssjj_rift_dialog import RIFT_TITLE, open_ssjj_rift_window, rift_status
from ..widgets.common import migrated_button
from ..widgets import Card, PageHeader, ghost_button, primary_button, standard_button
from ..widgets.category_pages import scroll_page
from ..widgets.common import danger_button, muted
from ..widgets.flow import FlowLayout
from ..widgets.numeric import CompactNumberField
from ..theme import PALETTE, tabler_icon


_CATEGORY_ROLE = Qt.UserRole + 1


class _PluginTree(QTreeWidget):
    """Keep native tree state, with a single click target for the whole group."""
    def selectionCommand(self, index, event=None):
        # Category focus is navigation, not a replacement plugin selection. This
        # also covers native Up/Down navigation, not only our mouse handler.
        if index.data(_CATEGORY_ROLE) is True:
            return QItemSelectionModel.NoUpdate
        return super().selectionCommand(index, event)

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item is not None and item.data(0, _CATEGORY_ROLE) is True and event.button() == Qt.LeftButton:
            self.setCurrentItem(item, 0, QItemSelectionModel.NoUpdate)
            item.setExpanded(not item.isExpanded())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if item is not None and item.data(0, _CATEGORY_ROLE) is True:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        item = self.currentItem()
        if item is not None and item.data(0, _CATEGORY_ROLE) is True:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_Left, Qt.Key_Right):
                item.setExpanded(key == Qt.Key_Right if key in (Qt.Key_Left, Qt.Key_Right)
                                 else not item.isExpanded())
                event.accept()
                return
        super().keyPressEvent(event)


class _PluginCategoryDelegate(QStyledItemDelegate):
    """Only group headers are custom painted; plugin cells retain Qt semantics."""
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if index.data(_CATEGORY_ROLE):
            size.setHeight(max(38, option.fontMetrics.height() + 18))
        return size

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        if not index.data(_CATEGORY_ROLE):
            if index.column() > 0:
                color = PALETTE.success if index.column() == 2 and index.data() == '就绪' else PALETTE.text_2
                opt.palette.setColor(QPalette.Text, QColor(color))
                opt.palette.setColor(QPalette.HighlightedText, QColor(color))
            super().paint(painter, opt, index)
            return
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        rect = opt.rect.adjusted(4, 6, -4, -2)
        hover = bool(opt.state & QStyle.State_MouseOver)
        focused = bool(opt.state & QStyle.State_HasFocus)
        painter.setBrush(QColor(PALETTE.surface_hover if hover else PALETTE.surface_alt))
        painter.setPen(QPen(QColor(PALETTE.accent if focused else PALETTE.border), 1))
        painter.drawRoundedRect(rect, 8, 8)
        painter.setPen(QPen(QColor(PALETTE.accent), 2))
        x, y = rect.left() + 12, rect.center().y()
        expanded = bool(opt.state & QStyle.State_Open)
        points = [(x-4,y-2),(x,y+2),(x+4,y-2)] if expanded else [(x-2,y-4),(x+2,y),(x-2,y+4)]
        painter.drawPolyline(QPolygonF([QPointF(a,b) for a,b in points]))
        font = opt.font
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(PALETTE.accent))
        label_rect = rect.adjusted(26, 0, -8, 0)
        painter.drawText(label_rect, Qt.AlignVCenter | Qt.AlignLeft,
                         opt.fontMetrics.elidedText(opt.text, Qt.ElideRight, label_rect.width()))
        painter.restore()


_RIFT_DESCRIPTION = '后台进房 · 自动导航到结算圈'

# 常驻插件卡片的次要按钮：按服务暴露的能力决定出现哪些，顺序固定。
RESIDENT_ACTIONS = (
    ("restore_window", "恢复窗口", "standard"),
    ("close_client", "结束微端", "danger"),
    ("diagnose", "诊断", "standard"),
)


def resident_action_specs(service, *, has_settings=False):
    """Return [(label, key, tone)] so the buttons can be tested without Qt."""
    specs = [(label, key, tone) for key, label, tone in RESIDENT_ACTIONS if key in service]
    if has_settings:
        specs.append(("设置", "settings", "standard"))
    return specs


class _CompactPluginLabel(QLabel):
    """Single-line status with its complete text available by hovering."""

    valueChanged = Signal(str)

    def __init__(self, value="", *, role="Muted"):
        super().__init__()
        self._value = ""
        self._full_value = ""
        self._custom_tooltip = ""
        self.setObjectName(role)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setText(value)

    def setText(self, text, *, tooltip=None):
        self._value = text.partition("\n")[0]
        self._full_value = tooltip if tooltip is not None else text
        self.setAccessibleName(self._full_value)
        self._elide()
        self.valueChanged.emit(self._full_value)

    def setToolTip(self, text):
        self._custom_tooltip = text
        self._elide()

    def _elide(self):
        width = min(self.contentsRect().width(), 220)
        visible = self.fontMetrics().elidedText(self._value, Qt.ElideRight, width)
        super().setText(visible)
        super().setToolTip(self._custom_tooltip or (self._full_value if self._full_value != visible else ""))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._elide()


def _option_row(card, label, control, *, unit=""):
    row = QHBoxLayout()
    row.setSpacing(8)
    if isinstance(label, str):
        label = QLabel(label)
        label.setBuddy(control.focusProxy() or control)
    row.addWidget(label, 1)
    row.addWidget(control)
    if unit:
        row.addWidget(muted(unit))
    card.add(row)


def _number_control(spin, label):
    control = CompactNumberField(spin)
    control.setFixedWidth(74)
    control.editor.setAccessibleName(label)
    return control


class PluginSettingsPanel(QWidget):
    """Edit authoritative plugin parameters and optionally run a finite action."""

    cancelled = Signal()

    def __init__(self, page: "PluginsPage", kind: str) -> None:
        super().__init__(page)
        self.page = page
        self.kind = kind
        config = get_plugin_settings(kind)
        background = kind in BACKGROUND_GAME_PLUGINS
        self.title, description = BACKGROUND_GAME_PLUGINS.get(
            kind, (PLUGIN_LABELS[kind], "连续未检测到指定进程时重启。"))
        if kind == "game_server":
            description = "后台发送区服进入请求后继续工作流。"
        elif kind == "lobby_chat_collapse":
            description = "收起大厅右侧聊天面板，已收起时直接完成。"

        self.setObjectName("PluginSettings")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.description_label = muted(description)
        self.description_label.setTextFormat(Qt.PlainText)
        self.description_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.description_label)

        if background:
            self._add_wait_parameters(layout, config)
            layout.addWidget(self.wait_hint)
        elif kind == "game_server":
            options = Card("运行参数", margins=10)
            self.server_combo = QComboBox()
            for key, name in SERVERS.items():
                self.server_combo.addItem(name, key)
            self.server_combo.setCurrentIndex(max(0, self.server_combo.findData(config['server_id'])))
            self.server_combo.setAccessibleName("游戏区服")
            _option_row(options, "游戏区服", self.server_combo)
            layout.addWidget(options)
        elif kind == PROCESS_ABSENCE_RESTART:
            from ..process_names import ProcessNameField
            options = Card("运行参数", margins=10)
            self.process_edit = ProcessNameField(config['process_name'])
            self.process_edit.edit.setAccessibleName("监控进程")
            self.process_edit.setFocusProxy(self.process_edit.edit)
            _option_row(options, "监控进程", self.process_edit)
            self.minutes_spin = QSpinBox()
            self.minutes_spin.setRange(1, 1440)
            self.minutes_spin.setValue(max(1, config['duration_ms'] // 60000))
            _option_row(options, "连续缺失", _number_control(self.minutes_spin, "连续缺失（分钟）"), unit="分钟")
            layout.addWidget(options)

        self.saved_hint = muted("")
        self.saved_hint.setTextFormat(Qt.PlainText)
        self.saved_hint.hide()
        layout.addWidget(self.saved_hint)
        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.status_label = _CompactPluginLabel("供工作流步骤读取", role="StatusText")
        footer.addWidget(self.status_label, 1)
        footer.addWidget(ghost_button("取消", self.cancelled.emit))
        if background:
            self.stop_button = danger_button("停止", self._stop)
            self.stop_button.clicked.connect(self._refresh)
            footer.addWidget(self.stop_button)
        save_button = standard_button if background else primary_button
        check = migrated_button('预检参数')
        check.setIcon(tabler_icon("search"))
        check.setToolTip('验证当前参数，不保存，也不运行插件。')
        check.clicked.connect(self._check_parameters)
        footer.addWidget(check)
        footer.addWidget(save_button("保存参数", self._save))
        if background:
            self.run_button = primary_button("立即运行", self._start)
            self.run_button.clicked.connect(self._refresh)
            footer.addWidget(self.run_button)
            self._refresh()
            self._timer = QTimer(self)
            self._timer.setInterval(300)
            self._timer.timeout.connect(self._refresh)
            self._timer.start()
        layout.addLayout(footer)
        layout.addStretch(1)

    def _add_wait_parameters(self, layout, config):
        before = Card("运行前", margins=10)
        detection = Card("检测策略", margins=10)
        self.entry_wait_check = QCheckBox("进入插件时等待")
        self.entry_wait_check.setChecked(config["entry_wait_enabled"])
        self.entry_wait_spin = QSpinBox()
        self.entry_wait_spin.setRange(1, 3600)
        self.entry_wait_spin.setValue(config.get("entry_wait_seconds", PLUGIN_ENTRY_WAIT_DEFAULT_SECONDS))
        entry = _number_control(self.entry_wait_spin, "进入插件时等待（秒）")
        entry.setEnabled(self.entry_wait_check.isChecked())
        self.entry_wait_check.toggled.connect(entry.setEnabled)
        _option_row(before, self.entry_wait_check, entry, unit="秒")

        self.wait_timeout = QSpinBox()
        self.wait_timeout.setRange(PLUGIN_WAIT_DEFAULT_SECONDS, PLUGIN_WAIT_DEFAULT_SECONDS)
        self.wait_timeout.setValue(config.get("wait_timeout_seconds", PLUGIN_WAIT_DEFAULT_SECONDS))
        timeout = _number_control(self.wait_timeout, "检测时限（秒）")
        self.block_until_success = QCheckBox(f"持续检测并确认（最多 {PLUGIN_WAIT_DEFAULT_SECONDS // 60} 分钟）")
        self.block_until_success.setChecked(config["block_until_success"])
        self.block_until_success.setEnabled(False)
        timeout.setDisabled(self.block_until_success.isChecked())
        self.block_until_success.toggled.connect(timeout.setDisabled)
        detection.add(self.block_until_success)
        _option_row(detection, "检测时限", timeout, unit="秒")
        layout.addWidget(before)
        layout.addWidget(detection)

        self.wait_hint = muted("")
        self.wait_hint.setObjectName("Hint")
        self.block_until_success.toggled.connect(self._update_wait_hint)
        self.entry_wait_check.toggled.connect(self._update_wait_hint)
        self.entry_wait_spin.valueChanged.connect(self._update_wait_hint)
        self.wait_timeout.valueChanged.connect(self._update_wait_hint)
        self._update_wait_hint()

    def _refresh(self) -> None:
        status = self.page.background_status(self.kind)
        self.status_label.setText(status)
        running = status.startswith("运行")
        self.stop_button.setVisible(running)
        self.run_button.setVisible(not running)

    def _update_wait_hint(self, *_args) -> None:
        start = (f"等待 {self.entry_wait_spin.value()} 秒后检测" if self.entry_wait_check.isChecked()
                 else "立即检测")
        outcome = f"持续检测并确认，成功提前结束，{PLUGIN_WAIT_DEFAULT_SECONDS} 秒未成功则报告超时"
        self.wait_hint.setText(f"{start}，{outcome}。")

    def config(self) -> dict:
        for field in self.findChildren(CompactNumberField):
            field.commit()
        config = {}
        if self.kind in BACKGROUND_GAME_PLUGINS:
            config['wait_timeout_seconds'] = int(self.wait_timeout.value())
            config['block_until_success'] = self.block_until_success.isChecked()
            config['entry_wait_enabled'] = self.entry_wait_check.isChecked()
            config['entry_wait_seconds'] = int(self.entry_wait_spin.value())
        if self.kind == 'game_server':
            config['server_id'] = int(self.server_combo.currentData())
        elif self.kind == PROCESS_ABSENCE_RESTART:
            config.update(process_name=self.process_edit.value(),
                          duration_ms=int(self.minutes_spin.value()) * 60000)
        return config

    def _save(self) -> bool:
        try:
            save_plugin_settings(self.kind, self.config())
        except (OSError, TypeError, ValueError) as exc:
            self.saved_hint.setText(f"参数未保存，工作流继续使用上次保存的配置。{exc}")
            self.saved_hint.show()
            return False
        self.saved_hint.setText(
            "参数已保存；运行中的检测时限立即更新，其余操作参数在下一次执行时读取。"
            if self.kind in BACKGROUND_GAME_PLUGINS else "已保存参数。"
        )
        self.saved_hint.show()
        return True

    def _check_parameters(self) -> None:
        try:
            validate_plugin_settings(self.kind, self.config())
        except (TypeError, ValueError) as exc:
            self.saved_hint.setText(f'参数预检失败：{exc}')
        else:
            self.saved_hint.setText('参数预检通过。')
        self.saved_hint.show()

    def _start(self) -> None:
        if self._save():
            self.page.run_background_game(self.kind)

    def _stop(self) -> None:
        self.page.stop_background_game(self.kind)


class _PluginRow(QFrame):
    def __init__(self, title, status="就绪", key=None):
        super().__init__()
        self.key = key or title
        self.setObjectName("Card")
        fields = QVBoxLayout(self)
        fields.setContentsMargins(12, 12, 12, 12)
        fields.setSpacing(10)
        self.title_label = _CompactPluginLabel(title, role="BindingTitle")
        self.detail = _CompactPluginLabel(status)
        fields.addWidget(self.title_label)
        self.category_label = muted("")
        fields.addWidget(self.category_label)
        self.description_label = muted("")
        self.description_label.setWordWrap(True)
        self.description_label.setTextFormat(Qt.PlainText)
        fields.addWidget(self.description_label)
        fields.addWidget(self.detail)
        fields.addStretch(1)
        self.action_box = QWidget()
        self.actions = FlowLayout(self.action_box, spacing=5)

    def add_action(self, button):
        self.actions.addWidget(button)


def _plugin_group() -> tuple[QScrollArea, QVBoxLayout]:
    panel = QWidget()
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    rows = QVBoxLayout()
    rows.setSpacing(0)
    layout.addLayout(rows)
    layout.addStretch(1)
    return scroll_page(panel), rows


def _stop_tone(button, running):
    name = "Danger" if running else "Primary"
    if button.objectName() != name:
        button.setObjectName(name)
        button.style().unpolish(button)
        button.style().polish(button)


class PluginsPage(QWidget):
    pluginSelected = Signal(str)

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self._background_status: dict[str, str] = {}
        self._background_cancel: dict[str, threading.Event] = {}
        self._external_status: dict[str, str] = {}
        self._external_label: dict[str, str] = {}
        self._catalog_rows: dict[str, _PluginRow] = {}
        self._category_headers: dict[str, QTreeWidgetItem] = {}
        self._external_keys: set[str] = set()
        self.selected_plugin_key: str | None = None
        self._compact_layout: bool | None = None
        self._search_expanded: dict[str, bool] | None = None
        self._search_query = ""

        self._build_console()
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._refresh_status)
        self.context.playbackEvent.connect(self._on_playback_event)
        self._reload_external()
        self._refresh_status()

    def _build_console(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget()
        self.body.setMinimumWidth(0)
        self.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(16, 12, 16, 12)
        self.body_layout.setSpacing(12)
        self.scroll = scroll_page(self.body)
        layout.addWidget(self.scroll)
        self.header = PageHeader("插件")
        self.directory_button = ghost_button("插件目录", self._open_plugins_dir)
        self.refresh_button = ghost_button("刷新", self._reload_external)
        self.back_button = ghost_button("返回插件列表", self._close_plugin_settings)
        self.back_button.hide()
        self.header.add_action(self.directory_button)
        self.header.add_action(self.refresh_button)
        self.header.add_action(self.back_button)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索插件名称或说明")
        self.search_edit.setAccessibleName("搜索插件名称或说明")
        self.search_edit.setMinimumWidth(120)
        self.body_layout.addWidget(self.header)
        self.banner = NoticeReporter(self.context)
        self.catalog = QWidget()
        self.catalog.setMinimumWidth(0)
        self.catalog.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        catalog_layout = QVBoxLayout(self.catalog)
        catalog_layout.setContentsMargins(0, 0, 0, 0)
        catalog_layout.setSpacing(10)

        # Quick-launch Server Service Cards (Ink Obsidian Dark v2 matrix)
        quick_card = QFrame()
        quick_card.setObjectName("StudioHubCard")
        quick_col = QVBoxLayout(quick_card)
        quick_col.setContentsMargins(12, 10, 12, 10)
        quick_col.setSpacing(8)
        quick_head = QHBoxLayout()
        qbadge = QLabel("直连矩阵")
        qbadge.setObjectName("StudioHubBadge")
        qtitle = QLabel("后台直连服务器快捷服务（点击立即执行或配置参数）")
        qtitle.setObjectName("CardTitle")
        quick_head.addWidget(qbadge)
        quick_head.addWidget(qtitle, 1)
        quick_col.addLayout(quick_head)
        quick_grid = QGridLayout()
        quick_grid.setSpacing(8)
        self.quick_service_cards: dict[str, QFrame] = {}
        quick_specs = (
            ("adventure", "冒险扫荡直连", "一键扫荡主线/周常关卡", lambda: open_adventure_window(self.context, self)),
            ("rewards", "奖励与签到领取", "后台直连批量领奖与邮件", lambda: open_rewards_window(self.context, self)),
            ("homeland", "家园宝箱开启", "自动查询并直连开箱", lambda: open_homeland_window(self.context, self)),
            ("warehouse", "仓库与工坊管理", "装备拆解、合成与整理", None),
            ("ssjj_rift", "裂隙与乱斗派发", "自动匹配与后台调度", lambda: open_ssjj_rift_window(self.context, self)),
            ("normal_arena", "乱斗 / 扩展服务", "常规模式直连与插件参数", None),
        )
        for idx, (skey, stitle, sdesc, runner) in enumerate(quick_specs):
            tile = QFrame()
            tile.setObjectName("StudioPluginCard")
            tcol = QVBoxLayout(tile)
            tcol.setContentsMargins(10, 8, 10, 8)
            tcol.setSpacing(4)
            trow = QHBoxLayout()
            tlbl = QLabel(stitle)
            tlbl.setObjectName("CardTitle")
            st_pill = QLabel("就绪")
            st_pill.setObjectName("Chip")
            trow.addWidget(tlbl, 1)
            trow.addWidget(st_pill)
            tcol.addLayout(trow)
            tdesc = muted(sdesc)
            tcol.addWidget(tdesc)
            act_row = QHBoxLayout()
            act_row.setSpacing(6)
            if runner is not None:
                run_btn = migrated_button("立即打开", runner, primary=True)
                act_row.addWidget(run_btn)
            cfg_btn = standard_button("配置", lambda _c=False, key=skey: self.select_plugin(key))
            act_row.addWidget(cfg_btn)
            act_row.addStretch(1)
            tcol.addLayout(act_row)
            quick_grid.addWidget(tile, idx // 3, idx % 3)
            self.quick_service_cards[skey] = tile
        for col_idx in range(3):
            quick_grid.setColumnStretch(col_idx, 1)
        quick_col.addLayout(quick_grid)
        catalog_layout.addWidget(quick_card)

        self.filter_row = QBoxLayout(QBoxLayout.LeftToRight)
        self.filter_row.setSpacing(12)
        self.filter_row.addWidget(self.search_edit, 1)
        self.category_combo = QComboBox()
        self.category_combo.setAccessibleName("插件分类")
        self.category_combo.addItem("全部")
        self.filter_row.addWidget(self.category_combo)
        catalog_layout.addLayout(self.filter_row)
        self.panels = QBoxLayout(QBoxLayout.LeftToRight)
        self.panels.setSpacing(12)
        self.listing = QFrame()
        self.listing.setObjectName("Card")
        self.listing.setMinimumWidth(0)
        self.listing.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        listing_layout = QVBoxLayout(self.listing)
        listing_layout.setContentsMargins(0, 0, 0, 0)
        heading = QHBoxLayout()
        heading.setContentsMargins(10, 6, 10, 6)
        self.list_heading = muted("全部分类")
        heading.addWidget(self.list_heading, 1)
        listing_layout.addLayout(heading)
        self.plugin_list = _PluginTree()
        self.plugin_list.setAccessibleName("可选插件")
        self.plugin_list.setColumnCount(3)
        self.plugin_list.setHeaderLabels(["名称", "来源", "状态"])
        self.plugin_list.setHeaderHidden(True)
        self.plugin_list.setRootIsDecorated(False)
        self.plugin_list.setItemsExpandable(True)
        self.plugin_list.setExpandsOnDoubleClick(False)
        self.plugin_list.setMouseTracking(True)
        self.plugin_list.setItemDelegate(_PluginCategoryDelegate(self.plugin_list))
        self.plugin_list.setIndentation(16)
        self.plugin_list.setUniformRowHeights(False)
        self.plugin_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.plugin_list.setMinimumWidth(0)
        self.plugin_list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2):
            self.plugin_list.header().setSectionResizeMode(column, QHeaderView.Fixed)
        source_width = max(self.plugin_list.fontMetrics().horizontalAdvance(label)
                           for label in ("本地", "内置")) + 24
        self.plugin_list.setColumnWidth(1, source_width)
        self.plugin_list.setColumnWidth(2, 98)
        self.plugin_list.setStyleSheet(f"""
            QTreeWidget {{ border: none; background: {PALETTE.surface}; }}
            QTreeWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {PALETTE.divider}; }}
            QTreeWidget::item:selected {{ background: {PALETTE.accent_soft}; color: {PALETTE.accent}; }}
        """)
        listing_layout.addWidget(self.plugin_list, 1)
        self.panels.addWidget(self.listing, 1)
        self.detail_column = QWidget()
        self.detail_column.setMinimumWidth(0)
        self.detail_column.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.detail_layout = QVBoxLayout(self.detail_column)
        self.detail_layout.setContentsMargins(0, 0, 0, 0)
        self.detail_layout.setSpacing(12)
        self.details = QStackedWidget()
        self.details.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.details.setMinimumWidth(0)
        self.details.setMinimumHeight(100)
        self.empty_detail = muted("请选择插件")
        self.details.addWidget(self.empty_detail)
        self.detail_layout.addWidget(self.details, 1)
        self.panels.addWidget(self.detail_column, 1)
        catalog_layout.addLayout(self.panels, 1)
        self.action_panel = QFrame()
        self.action_panel.setObjectName("Card")
        footer = QVBoxLayout(self.action_panel)
        footer.setContentsMargins(10, 5, 10, 5)
        footer.setSpacing(6)
        self.selection_label = _CompactPluginLabel()
        footer.addWidget(self.selection_label, 1)
        self.action_stack = QStackedWidget()
        self.action_stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.action_stack.setMinimumWidth(0)
        self.empty_actions = QWidget()
        self.action_stack.addWidget(self.empty_actions)
        footer.addWidget(self.action_stack, 3)
        self.choose_button = primary_button("选择", self._choose_plugin)
        footer.addWidget(self.choose_button, 0, Qt.AlignLeft)
        self.detail_layout.addWidget(self.action_panel)
        self.plugin_list.currentItemChanged.connect(self._selection_changed)
        self.search_edit.textChanged.connect(self._filter_plugins)
        self.category_combo.currentTextChanged.connect(self._category_changed)
        self._populate_categories()
        self.content = QStackedWidget()
        self.content.addWidget(self.catalog)
        self.content.setMinimumWidth(0)
        self.content.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.body_layout.addWidget(self.content, 1)
        QWidget.setTabOrder(self.search_edit, self.category_combo)
        QWidget.setTabOrder(self.category_combo, self.plugin_list)
        # Layout insertion delivers events synchronously; register only after
        # both event-filter branches can access the fully assembled console.
        self.scroll.viewport().installEventFilter(self)
        self.action_stack.installEventFilter(self)
        self._reflow_console()

    def _populate_categories(self) -> None:
        for title, hint, build in (
            ("后台入口", "游戏大厅准备及冒险进房。打开插件查看执行逻辑并立即运行；工作流步骤在脚本页配置。",
             self._build_background_group),
            ("常驻与工具", "可单独运行，状态随后台更新。", self._build_resident_group),
            ("奖励与制作", "奖励、工作台和宝箱。", self._build_rewards_and_production_group),
            ("工作流设置", "区服、进程与连接检查。", self._build_workflow_group),
            ("本地插件", "本机插件目录中的扩展。鼠标悬停名称查看说明。", None),
        ):
            self.category_combo.addItem(title)
            self.category_combo.setItemData(self.category_combo.count() - 1, hint, Qt.ToolTipRole)
            if build is None:
                continue
            group = build()
            for row in group.findChildren(_PluginRow):
                self._add_catalog_row(row, title, hint)
            group.deleteLater()

    def _add_catalog_row(self, row, category, description=""):
        row.category = category
        row.description = row.title_label.toolTip() or description
        row.category_label.setText(category)
        row.description_label.setText(row.description)
        row.item = QTreeWidgetItem([row.title_label.accessibleName(),
                                   "本地" if category == "本地插件" else "内置",
                                   row.detail.accessibleName().partition("\n")[0]])
        row.item.setData(0, Qt.UserRole, row.key)
        row.item.setToolTip(0, row.description)
        row.item.setToolTip(2, row.detail.accessibleName())
        self._catalog_rows[row.key] = row
        self.details.addWidget(row)
        self.action_stack.addWidget(row.action_box)
        if category not in self._category_headers:
            heading = QTreeWidgetItem([category, "", ""])
            heading.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            heading.setData(0, _CATEGORY_ROLE, True)
            heading.setToolTip(0, "点击或按 Enter / Space 展开、收起分类")
            self.plugin_list.addTopLevelItem(heading)
            heading.setFirstColumnSpanned(True)
            heading.setExpanded(False)
            self._category_headers[category] = heading
        self._category_headers[category].addChild(row.item)
        row.detail.valueChanged.connect(lambda value, item=row.item: self._update_catalog_status(item, value))

    @staticmethod
    def _update_catalog_status(item, value):
        item.setText(2, value.partition("\n")[0])
        item.setToolTip(2, value)

    def _filter_plugins(self, *_args, select_first=True):
        query = self.search_edit.text().strip().casefold()
        category = self.category_combo.currentText()
        self.list_heading.setText("全部分类" if category == "全部" else category)
        if query and self._search_expanded is None:
            self._search_expanded = {title: item.isExpanded() for title, item in self._category_headers.items()}
        elif not query and self._search_expanded is not None:
            for title, item in self._category_headers.items():
                item.setExpanded(self._search_expanded.get(title, False))
            self._search_expanded = None
        visible = []
        for key, row in self._catalog_rows.items():
            matches = (category == "全部" or row.category == category) and (
                query in (row.title_label.accessibleName() + " " + row.description).casefold())
            row.item.setHidden(not matches)
            if matches:
                visible.append(key)
        for title, heading in self._category_headers.items():
            matches = any(self._catalog_rows[key].category == title for key in visible)
            heading.setHidden(not matches)
            if query and matches and query != self._search_query:
                heading.setExpanded(True)
        self._search_query = query
        if self.selected_plugin_key not in visible:
            item = self._catalog_rows[visible[0]].item if visible and select_first else None
            current = item
            if item is not None:
                heading = self._category_headers[self._catalog_rows[visible[0]].category]
                if not heading.isExpanded():
                    current = heading
            self.plugin_list.setCurrentItem(current)
            self._selection_changed(item)

    def _category_changed(self, category):
        if category == "本地插件":
            self._reload_external()
        self._filter_plugins()

    def _selection_changed(self, current, _previous=None):
        if current is not None and current.data(0, _CATEGORY_ROLE) is True:
            return
        self.selected_plugin_key = current.data(0, Qt.UserRole) if current else None
        # Refresh can replace an external item's model index. Restore its native
        # highlight independently of current/focus, without scrollTo expanding a
        # deliberately collapsed parent.
        if current is not None:
            self.plugin_list.selectionModel().select(
                self.plugin_list.indexFromItem(current),
                QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        else:
            self.plugin_list.clearSelection()
        row = self._catalog_rows.get(self.selected_plugin_key)
        empty_text = "请选择插件" if any(not entry.item.isHidden() for entry in self._catalog_rows.values()) else "没有匹配的插件"
        self.empty_detail.setText(empty_text)
        self.details.setCurrentWidget(row if row else self.empty_detail)
        self.action_stack.setCurrentWidget(row.action_box if row else self.empty_actions)
        self.selection_label.setText(f"{row.category} · {row.title_label.accessibleName()}" if row else empty_text)
        self.choose_button.setEnabled(row is not None)
        self._resize_actions()
        self._sync_tab_order(row)

    def _sync_tab_order(self, row):
        previous = self.plugin_list
        for button in row.action_box.findChildren(QPushButton) if row else ():
            QWidget.setTabOrder(previous, button)
            previous = button
        QWidget.setTabOrder(previous, self.choose_button)

    def _resize_actions(self):
        row = self._catalog_rows.get(self.selected_plugin_key)
        height = row.actions.heightForWidth(self.action_stack.width()) if row else 0
        self.action_stack.setFixedHeight(max(28, height))

    def _reflow_console(self):
        margin = 24 if self.width() >= 1000 else 12 if self.width() < 640 else 16
        self.body_layout.setContentsMargins(margin, 12, margin, 12)
        margins = self.body_layout.contentsMargins()
        width = self.scroll.viewport().width() - margins.left() - margins.right()
        self.header._reflow(width)
        search_width = max(self.search_edit.minimumWidth(), self.search_edit.minimumSizeHint().width())
        category_width = max(self.category_combo.minimumWidth(), self.category_combo.sizeHint().width())
        self.filter_row.setDirection(QBoxLayout.TopToBottom if
            width < search_width + category_width + self.filter_row.spacing() else QBoxLayout.LeftToRight)
        listing_width = max(280, self.listing.minimumWidth(), self.listing.minimumSizeHint().width())
        detail_width = max(250, self.detail_column.minimumWidth(), self.detail_column.minimumSizeHint().width())
        compact = width < listing_width + detail_width + self.panels.spacing()
        self.panels.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.plugin_list.setMinimumHeight(76 if compact else 180)
        # In the compact reading order actions stay next to the chosen list row;
        # longer descriptions remain below and are reachable by body scrolling.
        if compact != self._compact_layout:
            self._compact_layout = compact
            self.detail_layout.removeWidget(self.action_panel)
            self.detail_layout.insertWidget(0 if compact else 1, self.action_panel)
        self._resize_actions()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow_console()

    def eventFilter(self, watched, event):
        if watched is self.scroll.viewport() and event.type() == QEvent.Resize:
            self._reflow_console()
        elif watched is self.action_stack and event.type() == QEvent.Resize:
            self._resize_actions()
        return super().eventFilter(watched, event)

    def _capture_catalog_anchor(self):
        item = self.plugin_list.itemAt(QPoint(1, 1))
        category = next((title for title, heading in self._category_headers.items() if heading is item), None)
        return (item.data(0, Qt.UserRole) if item else None,
                self.plugin_list.visualItemRect(item).top() if item else 0,
                self.plugin_list.horizontalScrollBar().value(), category)

    def _restore_catalog_anchor(self, anchor):
        key, offset, horizontal, category = anchor
        row = self._catalog_rows.get(key)
        item = self._category_headers.get(category) if category is not None else row.item if row else None
        if row is not None and category is None:
            heading = self._category_headers[row.category]
            if not heading.isExpanded():
                item = heading
                offset = 0
        if item is not None and not item.isHidden():
            self.plugin_list.scrollToItem(item, QAbstractItemView.PositionAtTop)
            bar = self.plugin_list.verticalScrollBar()
            bar.setValue(bar.value() - offset)
        self.plugin_list.horizontalScrollBar().setValue(horizontal)

    def select_plugin(self, key: str) -> bool:
        """Reveal an existing entry without running it or saving an open editor."""
        row = self._catalog_rows.get(key)
        if row is None:
            return False
        self._close_plugin_settings()
        self.search_edit.clear()
        self.category_combo.setCurrentIndex(0)
        self._category_headers[row.category].setExpanded(True)
        self.plugin_list.setCurrentItem(row.item)
        self.plugin_list.scrollToItem(row.item)
        return True

    def _choose_plugin(self):
        if self.selected_plugin_key is not None:
            self.pluginSelected.emit(self.selected_plugin_key)
            self.banner.show_message(f"已选择 {self._catalog_rows[self.selected_plugin_key].title_label.accessibleName()}", "info", 2500)

    # ---- groups -------------------------------------------------------
    def _build_background_group(self) -> QScrollArea:
        group, rows = _plugin_group()
        # 工作流排布只从工作流页的「添加插件」进，插件页只负责立刻跑一次。
        entries = sorted(visible_background_plugins().items())
        for kind, (title, description) in entries:
            entry = _PluginRow(title, "就绪", kind)
            entry.title_label.setToolTip(description)
            entry.add_action(self._settings_button("打开", kind))
            rows.addWidget(entry)
            setattr(self, f"_bg_label_{kind}", entry.detail)
        entry = _PluginRow("冒险自动进房", "同步当前冒险大厅", "adventure")
        entry.title_label.setToolTip("设置关卡筛选与退出条件；F12 停止并返回大厅，F7 显示或隐藏游戏。")
        entry.add_action(standard_button(
            "打开", lambda: open_adventure_window(self.context, self)))
        rows.addWidget(entry)
        entry = _PluginRow("周成就挂机", "默认仅同步和领奖", "participation_weekly")
        entry.title_label.setToolTip(
            "读取本周三场任务与奖励；默认仅同步和领奖。自动进房须显式启用后台定点路线，F12 停止。")
        entry.add_action(standard_button(
            "打开", lambda: open_participation_weekly_window(self.context, self)))
        rows.addWidget(entry)
        return group

    def _build_workflow_group(self) -> QScrollArea:
        group, rows = _plugin_group()
        for kind, title, hint in (
            ('game_server', '后台选服进入游戏', '使用已配置的区服'),
            (PROCESS_ABSENCE_RESTART, PLUGIN_LABELS[PROCESS_ABSENCE_RESTART], '按工作流条件触发'),
        ):
            entry = _PluginRow(title, hint, kind)
            entry.title_label.setToolTip(hint)
            entry.add_action(self._settings_button("设置", kind))
            rows.addWidget(entry)
        enabled = self.context.disconnect_enabled
        disconnect = _PluginRow("战斗端断线检测", "已启用" if enabled else "已停用", "disconnect")
        self.disconnect_check = QCheckBox("启用")
        self.disconnect_check.setAccessibleName("启用战斗端断线检测")
        self.disconnect_check.setChecked(enabled)
        self.disconnect_check.setToolTip(
            "每 5 秒检查战斗端进程；启动宽限 60 秒，连续 3 次连接异常才结束战斗端。")
        self.disconnect_check.toggled.connect(self.context.set_disconnect_enabled)
        self.disconnect_check.toggled.connect(
            lambda value: disconnect.detail.setText("已启用" if value else "已停用"))
        disconnect.add_action(self.disconnect_check)
        rows.addWidget(disconnect)
        return group

    def _build_resident_group(self) -> QScrollArea:
        group, rows = _plugin_group()
        battle_map_entry = _PluginRow('本局地图与任务', '实时地图 · 本局回放', 'battle_map')
        battle_map_entry.add_action(standard_button('打开', lambda: self._open_resident_plugin('battle_map')))
        rows.addWidget(battle_map_entry)
        for kind, title in (('ssjj_rift', RIFT_TITLE),
                            ('rift_dispatch', '次元裂隙后台派遣'),
                            ('forever_land', '永恒之境自动采集'),
                            ('adventure_sweep', '冒险火力扫荡'),
                            ('collection_vouchers', '藏品大全'),
                            ('role_outfit', '角色一键换装'),
                            ('workshop', '改造工坊')):
            entry = _PluginRow(title, '就绪' if kind == 'ssjj_rift' else '尚未启用', kind)
            if kind == 'ssjj_rift':
                entry.title_label.setToolTip(_RIFT_DESCRIPTION)
            entry.add_action(standard_button(
                '打开', lambda _checked=False, key=kind: self._open_resident_plugin(key)))
            rows.addWidget(entry)
            setattr(self, f'_{kind}_label', entry.detail)
        return group

    def _build_rewards_and_production_group(self) -> QScrollArea:
        group, rows = _plugin_group()
        rows.addWidget(self._build_reward_row())
        rows.addWidget(self._build_homeland_row())
        return group

    def _open_resident_plugin(self, kind):
        if kind == 'battle_map':
            from macroflow.execution.ssjj_battle_map import battle_map
            from ..battle_map_dialog import BattleMapDialog

            window = getattr(self, '_battle_map_window', None)
            if window is None:
                from macroflow.execution.ssjj_teammate_follow import TeammateFollow

                follow = TeammateFollow(self.context.playback, busy=lambda: (
                    self.context._plugins_busy() or self.context._flash_relogin_blocked()))
                window = BattleMapDialog(self, snapshot=battle_map.snapshot, request_target=battle_map.request_target,
                                         replay_snapshot=battle_map.replay_snapshot, follow=follow)
                window.destroyed.connect(follow.stop)
                window.destroyed.connect(lambda: setattr(self, '_battle_map_window', None))
                self._battle_map_window = window
            window.show()
            window.raise_()
        elif kind == 'forever_land':
            from ..forever_land_dialog import open_forever_land_window
            open_forever_land_window(self.context, self)
        elif kind == 'adventure_sweep':
            from ..adventure_sweep_dialog import open_adventure_sweep_window
            open_adventure_sweep_window(self.context, self)
        elif kind == 'collection_vouchers':
            from ..collection_vouchers_dialog import open_collection_vouchers_window
            open_collection_vouchers_window(self.context, self)
        elif kind == 'rift_dispatch':
            from ..rift_dispatch_dialog import open_rift_dispatch_window
            open_rift_dispatch_window(self.context, self)
        elif kind == 'role_outfit':
            from ..role_outfit_dialog import open_role_outfit_window
            open_role_outfit_window(self.context, self)
        elif kind == 'workshop':
            from ..workshop_dialog import open_workshop_window
            open_workshop_window(self.context, self)
        elif kind == 'ssjj_rift':
            open_ssjj_rift_window(self.context, self)

    def _refresh_resident_plugins(self):
        for kind in ('forever_land', 'adventure_sweep', 'rift_dispatch'):
            service = getattr(self.context, f'{kind}_service', None)
            label = getattr(self, f'_{kind}_label', None)
            if service is not None and label is not None:
                status = str(service.snapshot()['status'])
                if kind == 'forever_land':
                    summary = status.partition('\n')[0].partition('；')[0].partition(' · ')[0]
                    summary = summary.replace('所选物品暂无未占领且已解锁的采集点，等待自动刷新', '暂无可用采集点')
                    label.setText(summary, tooltip=status)
                else:
                    label.setText(status)
        collection = getattr(self.context, 'collection_vouchers_service', None)
        collection_label = getattr(self, '_collection_vouchers_label', None)
        if collection is not None and collection_label is not None:
            collection_label.setText(collection.snapshot()['status'])
        outfit = getattr(getattr(self.context, 'warehouse_service', None), 'outfit', None)
        label = getattr(self, '_role_outfit_label', None)
        if outfit is not None and label is not None:
            state = outfit.snapshot()
            label.setText('正在换装' if state['running'] else state['reason'])
        workshop = getattr(self.context, 'workshop_service', None)
        label = getattr(self, '_workshop_label', None)
        if workshop is not None and label is not None:
            status, _active = workshop.power_snapshot()
            core = workshop.snapshot()
            summary = f'超能强化 · {status}'
            label.setText(summary, tooltip=f'生命核心 · {core["status"] or "待开始"}')
        label = getattr(self, '_ssjj_rift_label', None)
        if label is not None:
            status = rift_status(getattr(self.context, 'rift_plugin', None))
            label.setText(status)

    def _build_homeland_row(self) -> _PluginRow:
        row = _PluginRow('荣光号后台制作', '等待设置', 'homeland')
        row.title_label.setToolTip('按已启用的配方或宝箱材料自动检测、领取并续造。F12 可停止。')
        self.homeland_label = row.detail
        self.homeland_button = primary_button('开始领取', self._toggle_homeland)
        row.add_action(self.homeland_button)
        row.add_action(standard_button('设置', lambda: open_homeland_window(self.context, self)))
        return row

    def _toggle_homeland(self) -> None:
        service = self.context.homeland_service
        state = service.snapshot()
        if state['running'] or state.get('resume_requested', False) or state['chest']['running']:
            service.stop()
        elif state['busy'] or state['chest']['busy']:
            return
        else:
            settings = self.context.settings
            slots = settings.get('homeland_chest_slots', [None] * 5)
            errors = []
            if any(recipe_id is not None for recipe_id in state['selected_recipe_ids']):
                try:
                    service.start()
                    service.start_listening()
                except (OSError, ValueError, RuntimeError) as exc:
                    errors.append(str(exc))
            if any(slot is not None for slot in slots):
                try:
                    service.start_chest(slots)
                except (OSError, ValueError, RuntimeError) as exc:
                    errors.append(str(exc))
            if errors:
                self.banner.show_message('\n'.join(errors), 'error', 5000)
        self._refresh_homeland()

    def _refresh_homeland(self) -> None:
        service = getattr(self.context, 'homeland_service', None)
        label = getattr(self, 'homeland_label', None)
        if service is None or label is None:
            return
        state = service.snapshot()
        label.setText(state['status'] + '\n宝箱：' + state['chest']['status'])
        running = state['running'] or state.get('resume_requested', False) or state['chest']['running']
        stopping = not running and (state['busy'] or state['chest']['busy'])
        settings = self.context.settings
        selected = (any(recipe_id is not None for recipe_id in state['selected_recipe_ids'])
                    or any(slot is not None for slot in settings.get('homeland_chest_slots', [])))
        self.homeland_button.setText('停止中…' if stopping else '停止领取' if running else '开始领取')
        _stop_tone(self.homeland_button, running or stopping)
        self.homeland_button.setEnabled(not stopping and (running or selected))

    def _build_reward_row(self) -> _PluginRow:
        row = _PluginRow("奖励一键领取", "正在寻找游戏大厅进程", "rewards")
        row.title_label.setToolTip("仓库礼包、冒险日志、月卡、活跃度与以钛奖励，按勾选内容后台领取。")
        self.reward_label = row.detail
        self.reward_button = primary_button("停止领取", self._toggle_reward)
        row.add_action(self.reward_button)
        row.add_action(standard_button("领取设置", self._open_rewards))
        return row

    def _toggle_reward(self) -> None:
        service = getattr(self.context, "reward_service", None)
        if service is None:
            self.banner.show_message("领取插件未启动。", "error", 5000)
            return
        if service.looping():
            service.stop_loop()
            self.banner.show_message("本轮结束后停止；点击开始领取可继续。", "success", 5000)
        elif service.busy():
            return
        else:
            try:
                service.request_claim()
            except Exception as exc:
                self.banner.show_message(str(exc), "error", 5000)
            else:
                self.banner.show_message("已安排后台领取；等待大厅数据就绪。", "success", 5000)
        self._refresh_reward()
        self._refresh_homeland()
        self._refresh_resident_plugins()

    def _refresh_reward(self) -> None:
        service = getattr(self.context, "reward_service", None)
        label = getattr(self, "reward_label", None)
        if service is None or label is None:
            return
        snapshot = service.snapshot()
        label.setText(reward_status_text(snapshot))
        looping = snapshot["looping"]
        stopping = not looping and snapshot["busy"]
        self.reward_button.setText(
            "停止中…" if stopping else "停止领取" if looping else "开始领取")
        _stop_tone(self.reward_button, looping or stopping)
        self.reward_button.setEnabled(not stopping and (looping or any(snapshot['selection'].values())))
        self._status_timer.start()

    def _open_rewards(self) -> None:
        open_rewards_window(self.context, self)

    # ---- background ---------------------------------------------------
    def background_status(self, kind: str) -> str:
        return self._background_status.get(kind) or "就绪"

    def _settings_button(self, text: str, kind: str) -> QPushButton:
        button = standard_button(text)
        button.clicked.connect(lambda: self._open_background(kind, button))
        return button

    def _open_background(self, kind: str, trigger: QPushButton) -> None:
        editor = PluginSettingsPanel(self, kind)
        editor.cancelled.connect(self._close_plugin_settings)
        category = self._catalog_rows[kind].category
        self.header.set_title(editor.title)
        self.header.set_subtitle(f"插件 / {category} / {editor.title}")
        self.directory_button.hide()
        self.refresh_button.hide()
        self.back_button.show()
        self._settings_trigger = trigger
        self.search_edit.hide()
        self._settings_list_scroll = self.plugin_list.verticalScrollBar().value()
        self._settings_catalog_scroll = self.scroll.verticalScrollBar().value()
        editor_scroll = scroll_page(editor)
        self.content.addWidget(editor_scroll)
        self.content.setCurrentWidget(editor_scroll)
        self.scroll.verticalScrollBar().setValue(0)
        self.back_button.setFocus(Qt.OtherFocusReason)

    def _close_plugin_settings(self) -> None:
        editor_scroll = self.content.currentWidget()
        if editor_scroll is self.catalog:
            return
        self.content.setCurrentWidget(self.catalog)
        self.content.removeWidget(editor_scroll)
        editor_scroll.setParent(None)
        editor_scroll.deleteLater()
        self.header.set_title("插件")
        self.header.set_subtitle("")
        self.back_button.hide()
        self.directory_button.show()
        self.refresh_button.show()
        self.search_edit.show()
        self.plugin_list.verticalScrollBar().setValue(self._settings_list_scroll)
        self._settings_trigger.setFocus(Qt.OtherFocusReason)
        self.scroll.verticalScrollBar().setValue(self._settings_catalog_scroll)
        del self._settings_trigger

    def run_background_game(self, kind: str) -> None:
        config = get_plugin_settings(kind)
        adventure = getattr(self.context, 'adventure_plugin', None)
        if self.context._plugins_busy() or adventure is not None and adventure.running:
            self.banner.show_message("请先停止当前脚本或工作流，再运行后台插件。", "warning", 5000)
            return
        cancel = self._background_cancel.get(kind)
        if cancel is not None and not cancel.is_set() and self._background_status.get(kind, "").startswith("运行"):
            self.banner.show_message("这个后台插件已经在运行。", "warning", 5000)
            return
        flag = threading.Event()
        self._background_cancel[kind] = flag
        title = BACKGROUND_GAME_PLUGINS[kind][0]
        self._background_status[kind] = f"运行中 · {title}"
        self.context.log(f"插件 · {title}：开始后台执行")

        def progress(message: str) -> None:
            if flag.is_set():
                return
            self._background_status[kind] = f"运行中 · {message}"
            self.context.log(f"{title}：{message}")

        def wait(seconds: float) -> bool:
            deadline = time.monotonic() + max(0.0, float(seconds))
            while True:
                pause_started = time.monotonic()
                self.context.playback.player.wait_while_paused()
                deadline += time.monotonic() - pause_started
                if flag.is_set() or self.context.playback.player.stop_event.is_set():
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                time.sleep(min(0.05, remaining))

        def stopped() -> bool:
            return flag.is_set() or self.context.playback.player.stop_event.is_set()

        def execute() -> dict:
            try:
                if stopped():
                    self._background_status[kind] = "已停止"
                    return {'ok': False, 'detail': '已停止'}
                completed = run_background_game_action(
                    kind, stopped=stopped, wait=wait, progress=progress,
                    paused_seconds=lambda: self.context.playback.player._total_pause_seconds,
                    background=no_focus_enabled(self.context.settings),
                    **plugin_wait_options(config),
                )
                self._background_status[kind] = (
                    "已停止" if stopped() else "未检测到，已跳过" if completed is False else "完成")
                return {'ok': not stopped(), 'detail': self._background_status[kind]}
            except (InterruptedError, PlaybackStopped):
                self._background_status[kind] = "已停止"
                return {'ok': False, 'detail': '已停止'}
            except Exception as exc:  # noqa: BLE001 - surfaced on the card
                self._background_status[kind] = f"失败：{exc}"
                self.context.log(f"{title}失败：{exc}")
                raise
            finally:
                flag.set()

        if not self.context.playback.start_background_job(execute, label=f'插件 · {title}'):
            flag.set()
            self._background_status[kind] = '未启动：已有任务在执行'

    def stop_background_game(self, kind: str) -> None:
        flag = self._background_cancel.get(kind)
        if flag is None or flag.is_set():
            return
        flag.set()
        self.context.playback.stop()
        self._background_status[kind] = "已停止"

    def _refresh_background_labels(self) -> None:
        for kind in BACKGROUND_GAME_PLUGINS:
            label = getattr(self, f"_bg_label_{kind}", None)
            if label is not None:
                label.setText(self.background_status(kind))

    # ---- external plugins --------------------------------------------
    def _plugins(self):
        try:
            return discover_plugins()
        except OSError as exc:
            self.context.log(f"插件目录不可用：{exc}")
            return []

    def _reload_external(self) -> None:
        selected = self.selected_plugin_key
        current = self.plugin_list.currentItem()
        focused_category = next((title for title, heading in self._category_headers.items()
                                 if heading is current), None)
        anchor = self._capture_catalog_anchor()
        previous_row = self._catalog_rows.get(selected)
        focused = self.focusWidget()
        focused_action = (focused.text() if previous_row is not None and
                          focused in previous_row.action_box.findChildren(QPushButton) else None)
        self._resident_rows = {}
        self.plugin_list.blockSignals(True)
        for key in self._external_keys:
            row = self._catalog_rows.pop(key)
            self._category_headers[row.category].removeChild(row.item)
            self.details.removeWidget(row)
            self.action_stack.removeWidget(row.action_box)
            row.action_box.deleteLater()
            row.deleteLater()
        self._external_keys.clear()
        plugins = self._plugins()
        for plugin in plugins:
            service = resident_services.service(plugin.resident_service) if plugin.resident_service else None
            detail = resident_services.status_text(plugin.resident_service) if service else \
                self._external_status.get(str(plugin.path), "就绪")
            entry = _PluginRow(plugin.name, detail, str(plugin.path))
            description = (plugin.description or "").strip()
            if description != plugin.name.strip():
                entry.title_label.setToolTip(description)
            if service is not None:
                self._resident_rows[str(plugin.path)] = (entry, plugin)
                if not getattr(self.context, "_resident_services_started", False):
                    self.context._resident_services_started = True
                    try:
                        resident_services.ensure_all_started(plugins)
                    except OSError as exc:
                        self.context.log(f"常驻插件恢复失败：{exc}")
                installed = bool(service["installed"]())
                entry.add_action(primary_button(
                    "解除安装" if installed else "安装",
                    lambda _checked=False, p=plugin, s=service: self._toggle_resident(p, s),
                ))
                if "clean_now" in service:
                    entry.add_action(standard_button(
                        "立即清理", lambda _checked=False, s=service: self._clean_resident_now(s),
                    ))
                if "display_mode" in service:
                    entry.add_action(standard_button(
                        "画面模式", lambda _checked=False, s=service: self._switch_display_mode(s),
                    ))
                if "restore_window" in service:
                    entry.add_action(standard_button(
                        "恢复窗口", lambda _checked=False, s=service: self._restore_resident_window(s),
                    ))
                if "close_client" in service:
                    entry.add_action(danger_button(
                        "结束微端", lambda _checked=False, s=service: self._close_resident_client(s=s),
                    ))
                if "diagnose" in service:
                    entry.add_action(standard_button(
                        "诊断", lambda _checked=False, s=service, p=plugin: self._diagnose_resident(s, p),
                    ))
                if plugin.has_settings:
                    entry.add_action(standard_button(
                        "设置", lambda _checked=False, p=plugin: self._open_plugin_settings(p),
                    ))
            elif plugin.kind == "script":
                entry.add_action(standard_button(
                    "运行", lambda _checked=False, p=plugin: self._run_external(p),
                ))
                if plugin.has_settings:
                    entry.add_action(standard_button(
                        "设置", lambda _checked=False, p=plugin: self._open_plugin_settings(p),
                    ))

            elif plugin.kind == "memory":
                entry.add_action(standard_button("重新加载", self._reload_memory))
            entry.add_action(ghost_button("文件夹", lambda _checked=False, p=plugin: self._reveal(p)))
            self._add_catalog_row(entry, "本地插件", description)
            self._external_keys.add(entry.key)
        self._filter_plugins(select_first=selected is None)
        row = self._catalog_rows.get(selected)
        item = row.item if row is not None and not row.item.isHidden() else None
        if selected is not None:
            # Qt's currentChanged auto-scroll expands ancestors even when the
            # QTreeWidget signals are blocked. Keep focus on a visible heading,
            # and restore business selection/details independently of tree focus.
            current = self._category_headers.get(focused_category)
            if current is None or current.isHidden():
                current = item
                if row is not None and item is not None:
                    heading = self._category_headers[row.category]
                    if not heading.isExpanded():
                        current = heading
            self.plugin_list.setCurrentItem(current)
            self._selection_changed(item)
        self.plugin_list.blockSignals(False)
        self._restore_catalog_anchor(anchor)
        if focused_action is not None:
            current_row = self._catalog_rows.get(self.selected_plugin_key)
            buttons = current_row.action_box.findChildren(QPushButton) if current_row else ()
            target = next((button for button in buttons if button.text() == focused_action), self.plugin_list)
            target.setFocus(Qt.OtherFocusReason)

    def _toggle_resident(self, plugin, service) -> None:
        try:
            if service["installed"]():
                undone = service["uninstall"](plugin, self.context.settings) or {}
                closed = undone.get("closed") or 0
                note = f"（先结束了 {closed} 个微端进程）" if closed else ""
                self.banner.show_message(f"{plugin.name} 已解除安装{note}，后台守护已停止。", "info", 6000)
            else:
                result = service["install"](plugin, self.context.settings)
                result = result if isinstance(result, dict) else {}
                applied = result.get("applied", {})
                actions = list(applied.get("actions") or [])
                closed = result.get("closed") or 0
                if closed:
                    actions.insert(0, f"已强制关闭微端 {closed} 个进程")
                for action in actions:
                    self.context.log(f"安装：{action}")
                summary = "；".join(actions) if actions else "后台守护已启动"
                self.banner.show_message(f"{plugin.name} 已安装 · {summary}", "success", 9000)
        except Exception as exc:  # noqa: BLE001 - 失败必须让用户看见，不能被 Qt 槽吞掉
            import traceback

            self.context.log(f"{plugin.name} 安装/解除失败：{type(exc).__name__}: {exc}")
            for line in traceback.format_exc().splitlines()[-6:]:
                self.context.log(line)
            self.banner.show_message(
                f"{plugin.name} 操作失败：{type(exc).__name__}: {exc}", "error", 9000)
        self._reload_external()

    def _clean_resident_now(self, service) -> None:
        try:
            removed = service["clean_now"]()
            detail = "、".join(removed[:6]) + (" 等" if len(removed) > 6 else "")
            self.banner.show_message(
                f"已清理 {len(removed)} 项缓存：{detail}" if removed else "没有需要清理的微端缓存。",
                "success" if removed else "info", 5000)
        except OSError as exc:
            self.banner.show_message(f"清理失败：{exc}", "error", 6000)
        self._refresh_resident_services()

    def _diagnose_resident(self, service, plugin=None) -> None:
        title = f"{plugin.name} 诊断" if plugin is not None else "诊断"
        report_provider = service.get("diagnose_report")
        if report_provider is not None:
            try:
                report = report_provider()
            except (OSError, RuntimeError) as exc:
                self.banner.show_message(f"诊断失败：{exc}", "error", 6000)
                return
            for line in report.get("lines") or []:
                self.context.log(f"诊断：{line}")
            from ..diagnose_dialog import show_tools_diagnosis

            show_tools_diagnosis(self, title, report, provider=report_provider)
            return
        try:
            lines = service["diagnose"]()
        except (OSError, RuntimeError) as exc:
            self.banner.show_message(f"诊断失败：{exc}", "error", 6000)
            return
        for line in lines:
            self.context.log(f"诊断：{line}")
        from ..diagnose_dialog import show_diagnosis

        show_diagnosis(self, title, lines, provider=service["diagnose"])

    def _close_resident_client(self, *, s) -> None:
        try:
            closed = s["close_client"]()
        except (OSError, RuntimeError) as exc:
            self.banner.show_message(f"结束微端失败：{exc}", "error", 6000)
            return
        self.banner.show_message(
            f"已结束 {closed} 个微端进程（守卫拦截退出的情况下用它关游戏）。" if closed else "微端没有在运行。",
            "info", 5000)
        self._reload_external()

    def _switch_display_mode(self, service) -> None:
        try:
            result = service["display_mode"]()
        except (OSError, RuntimeError, ValueError) as exc:
            self.banner.show_message(f"切换画面模式失败：{exc}", "error", 6000)
            return
        self.context.log(f"画面模式：已切到 {result.get('label')}（{len(result.get('changed') or [])} 个游戏键，"
                         f"{len(result.get('dpi') or [])} 个 exe）")
        self.banner.show_message(
            f"画面模式已切到「{result.get('label')}」，重启游戏生效。", "success", 7000)
        self._refresh_resident_services()

    def _restore_resident_window(self, service) -> None:
        try:
            result = service["restore_window"]()
        except (OSError, RuntimeError) as exc:
            self.banner.show_message(f"恢复窗口失败：{exc}", "error", 6000)
            return
        if result.get("restored"):
            x, y, width, height = result["rect"]
            self.banner.show_message(f"窗口已还原为 {width}×{height}。", "success", 5000)
        else:
            self.banner.show_message(f"未恢复：{result.get('reason', '未知原因')}", "info", 5000)
        self._refresh_resident_services()

    def _refresh_resident_services(self) -> None:
        rows = getattr(self, "_resident_rows", None) or {}
        for _path, (entry, plugin) in rows.items():
            try:
                entry.detail.setText(resident_services.status_text(plugin.resident_service))
                service = resident_services.service(plugin.resident_service)
                button = entry.action_box.findChild(QPushButton, "Primary")
                if button is not None:
                    button.setText("解除安装" if service["installed"]() else "安装")
            except RuntimeError:
                continue

    def _open_plugin_settings(self, plugin) -> None:
        from ..plugin_config_dialog import open_plugin_config

        open_plugin_config(self, plugin)
        self._reload_external()

    def _open_plugins_dir(self) -> None:
        try:
            os.startfile(str(PLUGINS_DIR))
        except OSError as exc:
            self.banner.show_message(f"无法打开插件目录：{exc}", "error", 5000)

    def _reveal(self, plugin) -> None:
        target = plugin.path if plugin.path.is_dir() else plugin.path.parent
        try:
            os.startfile(str(target))
        except OSError as exc:
            self.banner.show_message(f"无法打开文件夹：{exc}", "error", 5000)

    def _run_external(self, plugin) -> None:
        label = f"插件 · {plugin.name}"
        path = str(plugin.path)
        previous = self._external_label.get(label)
        self._external_label[label] = path
        self._external_status[path] = "运行中…"
        started = self.context.run_external_plugin(plugin.entry or plugin.path, label)
        if not started:
            if previous is None:
                self._external_label.pop(label, None)
            else:
                self._external_label[label] = previous
            if previous != path:
                self._external_status[path] = "未启动：已有任务在执行"
        self._reload_external()

    def _reload_memory(self) -> None:
        try:
            memory_plugin.reload()
        except Exception as exc:  # noqa: BLE001 - plugin load errors are user-facing
            self.banner.show_message(f"内存插件重新加载失败：{exc}", "error", 5000)
            return
        self.banner.show_message("内存插件已重新加载。", "success", 5000)
        self._reload_external()

    def _on_playback_event(self, event: dict) -> None:
        if str(event.get("kind") or "") != "finished":
            return
        label = str(event.get("label") or "")
        path = self._external_label.pop(label, "")
        if not path:
            return
        self._external_status[path] = "完成" if event.get("ok") else f"结束：{event.get('detail') or '已停止'}"
        self._reload_external()

    # ---- shared -------------------------------------------------------
    def _refresh_status(self) -> None:
        if not self.isVisible():
            self._status_timer.stop()
            return
        self._refresh_background_labels()
        self._refresh_reward()
        self._refresh_homeland()
        self._refresh_resident_plugins()
        self._refresh_resident_services()

    def showEvent(self, event) -> None:
        self._status_timer.start()
        self._refresh_status()
        self._reload_external()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._status_timer.stop()
        super().hideEvent(event)
