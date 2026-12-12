"""Script run options, structured actions and handwritten Python editing."""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter

from ..widgets.numeric import ask_integer, numeric_field

import copy
import json
import os
from math import ceil
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QMimeData, QModelIndex, QObject, QPointF, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QPalette, QShortcut, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHeaderView,
    QMenu,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QFrame,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.core.external_plugins import PLUGINS_DIR, discover_plugins
from macroflow.core.modules import validate_executable_module_references
from macroflow.core.module_schema import resolve_bound_module
from macroflow.core.bundles import export_bundle, import_bundle
from macroflow.core.key_search import (
    key_action_matches,
    set_matching_key_action_delays,
)
from macroflow.core.models import (
    JUMP_TARGET_KEYS, NEXT_WORKFLOW_STEP_TARGET_ID, RECORDED_INPUT_STEPS_KEY,
    RECORDED_INPUT_TYPE, SCRIPT_START_TARGET_ID, ensure_action_ids, is_global_script,
)
from macroflow.services.activation import activation_settings, activation_signature
from macroflow.services.actions import (
    ACTION_GROUPS, ACTION_SPECS, HIDDEN_GROUP, action_row_index, action_summary,
)
from macroflow.services.script_import import expanded_action_range
from macroflow.services.session import ScriptSession, script_category_directory, script_session_category
from macroflow.services.autoroute_defaults import get_defaults, render_autoroute_source
from macroflow.execution.ssjj_room_catalog import adventure_difficulty_choices, adventure_difficulty_selection, room_entry
from macroflow.script_source import atomic_write
from ..action_editor import ActionDialog, ActionListEditor, set_record_hook
from ..document_files import open_document_in_notepad
from ..models import ActionFilterProxy, ActionTableModel
from ..mojin_entry import is_mojin_script
from ..ssjj_course_editor import CourseEditorDialog, challenge_course_source
from ..screen import WindowPickerDialog
from ..script_picker import NewScriptDialog, OpenScriptDialog, active_script_type, script_type_combo
from ..widgets.dialog import exec_editor, fit_dialog
from ..trigger_editor import TriggerConditionDialog, trigger_summary
from ..widgets.flow import FlowLayout
from ..widgets.common import hbox
from ..widgets.reorder_table import ReorderTableView
from ..widgets.row_run import RowRunDelegate
from ..widgets import Card, ghost_button, muted, primary_button, standard_button


_ACTION_CLIPBOARD_MIME = "application/x-macroflow-actions+json"


class ScriptRangeDialog(QDialog):
    """Pick a contiguous row range from a previewed source script."""

    def __init__(self, script_name: str, actions: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("插入脚本指定行")
        self.resize(760, 520)
        self._selection: tuple[int, int] | None = None
        self._count = len(actions)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{script_name} · 共 {self._count} 行"))
        hint = QLabel("点击起始行，再按 Shift 点击终止行；也可以直接输入行号。")
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        self.table = QTableWidget(self._count, 4)
        self.table.setHorizontalHeaderLabels(["行", "动作", "内容", "执行前延时"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        action_rows = action_row_index(actions)
        for row, action in enumerate(actions):
            kind, detail, delay = action_summary(action, action_rows=action_rows)
            for column, text in enumerate((str(row + 1), kind, detail, delay)):
                item = QTableWidgetItem(text)
                self.table.setItem(row, column, item)
        layout.addWidget(self.table, 1)
        range_row = QHBoxLayout()
        range_row.addWidget(QLabel("起始行"))
        self.start_spin = QSpinBox()
        self.start_spin.setRange(1, max(1, self._count))
        range_row.addWidget(self.start_spin)
        range_row.addWidget(QLabel("终止行"))
        self.end_spin = QSpinBox()
        self.end_spin.setRange(1, max(1, self._count))
        self.end_spin.setValue(max(1, self._count))
        range_row.addWidget(self.end_spin)
        range_row.addStretch(1)
        layout.addLayout(range_row)
        warning = QLabel("所选行若跳转到范围外的行，请扩大范围后再插入。")
        warning.setObjectName("Muted")
        layout.addWidget(warning)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(ghost_button("取消", self.reject))
        self.insert_button = primary_button("插入选中范围", self._accept)
        buttons.addWidget(self.insert_button)
        layout.addLayout(buttons)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.start_spin.valueChanged.connect(self._range_changed)
        self.end_spin.valueChanged.connect(self._range_changed)
        self._syncing = False
        fit_dialog(self, width=720, height=520)

    def _selection_changed(self) -> None:
        if self._syncing:
            return
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            return
        self._syncing = True
        try:
            self.start_spin.setValue(rows[0] + 1)
            self.end_spin.setValue(rows[-1] + 1)
        finally:
            self._syncing = False

    def _range_changed(self) -> None:
        if self._syncing:
            return
        start, end = self.start_spin.value(), self.end_spin.value()
        if start > end:
            return
        self._syncing = True
        try:
            self.table.clearSelection()
            for row in range(start - 1, end):
                self.table.selectRow(row)
        finally:
            self._syncing = False

    def _accept(self) -> None:
        start, end = self.start_spin.value(), self.end_spin.value()
        if not 1 <= start <= end <= self._count:
            self._selection = None
            return
        self._selection = (start, end)
        self.accept()

    def selection(self) -> tuple[int, int] | None:
        return self._selection


class _CaptureBridge(QObject):
    """Marshal input-hook callbacks onto the Qt thread."""

    captured = Signal(str, object)
    cancelled = Signal()


class _WrappedParametersDelegate(QStyledItemDelegate):
    """Wrap action details at word boundaries and within long continuous values."""

    @staticmethod
    def _layout(option, width):
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        text = option.text.replace("\r\n", "\n").replace("\n", "\u2028")
        layout = QTextLayout(text, option.font)
        layout.setTextOption(text_option)
        layout.beginLayout()
        height = 0.0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        return layout, height

    def sizeHint(self, option, index):
        if option.rect.width() <= 0:
            return super().sizeHint(option, index)
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        rect = option.widget.style().subElementRect(QStyle.SE_ItemViewItemText, option, option.widget)
        _, height = self._layout(option, rect.width())
        return QSize(option.rect.width(), ceil(height) + option.rect.height() - rect.height())

    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        style = option.widget.style()
        rect = style.subElementRect(QStyle.SE_ItemViewItemText, option, option.widget)
        layout, height = self._layout(option, rect.width())
        option.text = ""
        style.drawControl(QStyle.CE_ItemViewItem, option, painter, option.widget)
        role = QPalette.HighlightedText if option.state & QStyle.State_Selected else QPalette.Text
        painter.save()
        painter.setClipRect(rect, Qt.IntersectClip)
        painter.setPen(option.palette.color(role))
        layout.draw(painter, QPointF(rect.x(), rect.y() + max(0, (rect.height() - height) / 2)))
        painter.restore()


class _ScriptActionTable(ReorderTableView):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("脚本动作")
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setItemDelegateForColumn(2, _WrappedParametersDelegate(self))
        self.verticalHeader().setMinimumSectionSize(30)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

    def sizeHint(self):
        # The workspace allocates the remaining height to the table via its stretch.
        size = super().sizeHint()
        size.setHeight(self.minimumHeight())
        return size


class ScriptsPage(QWidget):
    openScriptRequested = Signal(str)
    nameChanged = Signal()

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.context = context
        self.category_filter = lambda: ""
        self._activation_signature: dict[str, str] | None = None
        self._action_times: dict[str, float] = {}
        self._closed_stack: list = []
        self._loading = False
        self._input_capturer = None
        self._key_query_kind = ""
        self._last_key_query = ""
        self.document_header = None
        self.available_width = self.width
        self._capture_bridge = _CaptureBridge(self)
        self._capture_bridge.captured.connect(self._apply_captured_search_input)
        self._capture_bridge.cancelled.connect(self._cancel_search_capture)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.banner = NoticeReporter(context)
        self.file_menu = QMenu(self)
        self.file_menu.addAction("打开脚本", self.open_dialog)
        self.file_menu.addAction("新建脚本", self.new_script)
        self.file_menu.addAction("新开窗口", self.context.open_new_window)
        self.file_menu.addAction("打开所在目录", self.open_folder)
        self.file_menu.addAction("用记事本编辑", self.open_in_notepad)
        self.file_menu.addSeparator()
        self.save_action = self.file_menu.addAction("保存", self.save)
        self.file_menu.addAction("另存为", self.save_as)
        self.record_action_menu = self.file_menu.addAction("开始 / 结束录制", self.toggle_recording)
        self.file_menu.addAction("关闭脚本", self.close_script)
        self.undo_open_button = self.file_menu.addAction("撤销关闭", self.undo_open_script)
        self.undo_open_button.setEnabled(False)
        self.file_menu.addSeparator()
        self.file_menu.addAction("导入包", self.import_bundle)
        self.file_menu.addAction("导出包", self.export_bundle)

        self.document_columns = QBoxLayout(QBoxLayout.TopToBottom)
        self.document_columns.setSpacing(16)
        layout.addLayout(self.document_columns)
        self.current_file = QLabel("未选择")
        self.current_file.setTextFormat(Qt.PlainText)
        self.current_file.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.current_file.setWordWrap(True)
        self.current_file.hide()
        self.mojin_route_button = primary_button("摸金路线编辑", self._edit_mojin_route)
        self.execution_panel = QWidget()
        self.execution_layout = QVBoxLayout(self.execution_panel)
        self.execution_layout.setContentsMargins(0, 0, 0, 0)
        self.execution_layout.setSpacing(8)
        self.execution_layout.addWidget(muted("执行选项"))
        self.execution_options = FlowLayout(spacing=8)
        self.execution_layout.addLayout(self.execution_options)
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setRange(1, 999999)
        self.repeat_spin.setValue(1)
        self.repeat_spin.setAccessibleName("运行次数")
        self.execution_options.addWidget(hbox(QLabel("次数"), numeric_field(self.repeat_spin), spacing=4))
        self.activate_target_check = QCheckBox("运行前激活目标窗口")
        self.activate_target_check.setToolTip("与设置中的「执行时前置窗口」共用。")
        self.activate_target_check.setChecked(bool(context.settings.get("activate_target_enabled", True)))
        self.activate_target_check.toggled.connect(self._set_target_activation)
        self.execution_options.addWidget(self.activate_target_check)
        self.execution_shortcuts = FlowLayout(spacing=8)
        self.execution_layout.addLayout(self.execution_shortcuts)

        self.source_file = QLabel()
        self.source_file.setTextFormat(Qt.PlainText)
        self.source_file.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.source_file.setMinimumWidth(0)
        self.source_file.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.source_file.setWordWrap(True)
        self.source_info = Card("脚本文档", margins=16)
        self.document_state = muted("")
        self.document_state.setAccessibleName("脚本文档状态")
        self.source_info.add(self.document_state)
        self.source_info.add(self.source_file)
        self.source_actions = FlowLayout(spacing=8)
        self.source_open_button = primary_button("打开源码编辑窗", self._open_source_window)
        self.source_properties_button = standard_button("脚本属性", self._open_script_properties)
        self.source_actions.addWidget(self.source_open_button)
        self.source_actions.addWidget(self.source_properties_button)
        self.source_actions.addWidget(self.mojin_route_button)
        self.source_info.add(self.source_actions)
        self.source_info.add(muted("在独立源码窗口中编辑、查找和保存脚本。"))
        self.document_columns.addWidget(self.source_info, 2)
        self.document_columns.addWidget(self.execution_panel, 1)
        self.python_editor = None
        self._source_window = None
        self._connected_source_windows = set()
        self.course_editor = Card()
        course_row = QHBoxLayout()
        self.course_label = QLabel()
        course_row.addWidget(self.course_label, 1)
        course_row.addWidget(standard_button('编辑编号与到点任务', self.edit_course))
        self.course_editor.add(course_row)
        layout.addWidget(self.course_editor)
        self.action_editor_scroll = self._build_action_editor()
        layout.addWidget(self.action_editor_scroll, 1)
        self.execution_layout.addWidget(self._action_footer)
        self.execution_layout.addStretch(1)
        layout.addStretch(1)
        self._source_ranges = []

        context.modulesChanged.connect(self._modules_changed)
        context.scriptChanged.connect(self._sync_from_context)
        context.statusChanged.connect(self._refresh_row_run_buttons)
        context.playbackEvent.connect(self._record_action_duration)
        context.recordingEvent.connect(self._refresh_row_run_buttons)
        context.pythonWorkflowBuildChanged.connect(self._refresh_row_run_buttons)
        set_record_hook(self._record_into_action)
        self._show_session(context.script_session)

    def _reflow_document_columns(self, width: int) -> None:
        required = (self.source_info.minimumSizeHint().width()
                    + self.execution_panel.sizeHint().width() + self.document_columns.spacing())
        # The approved large workspace uses columns; content/font hints may require more room.
        required = max(900, required)
        direction = QBoxLayout.LeftToRight if width >= required else QBoxLayout.TopToBottom
        if self.document_columns.direction() != direction:
            self.document_columns.setDirection(direction)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow_document_columns(self.available_width())

    def event(self, event) -> bool:
        if event.type() == QEvent.LayoutRequest and hasattr(self, "document_columns"):
            self._reflow_document_columns(self.available_width())
        return super().event(event)

    def _refresh_document_summary(self) -> None:
        session = self._session()
        location = storage.display_path(session.path) if session and session.path else "尚未保存到文件"
        self.current_file.setText(session.script.name if session else "未选择脚本")
        self.current_file.setToolTip(location if session else "")
        ScriptsPage._refresh_document_state(self)
        self.source_file.setText(location if session else "")
        self.source_file.setToolTip(location if session else "")
        if self.document_header is not None:
            self.document_header.set_title(session.script.name if session else "未选择脚本")
            self.document_header.title_label.setToolTip(location if session else "")

    def _refresh_document_state(self) -> None:
        """Update dirty/type text without rebinding the editor or laying out the heading."""
        session = self._session()
        kind = ("文本源码" if session and session.is_text_source else
                "逻辑源码" if session and session.is_python_logic_source else "原生脚本")
        state = "未保存" if session and (session.dirty or session.path is None) else "已保存"
        self.document_state.setText(f"{kind} · {state}" if session else "未选择脚本 · 从文件菜单打开或新建")

    def _build_action_editor(self) -> QScrollArea:
        body = QWidget()
        right_layout = QVBoxLayout(body)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(6)
        info_card = Card()
        info_row = FlowLayout()
        info_row.setSpacing(6)
        self.name_edit = QLineEdit()
        self.name_edit.setMaximumWidth(164)
        self.name_edit.setPlaceholderText("脚本名称")
        self.name_edit.editingFinished.connect(self._apply_name)
        info_row.addWidget(hbox(QLabel("名称"), self.name_edit))
        self.record_mode_combo = QComboBox()
        for label, value in (("自动", "auto"), ("绝对坐标", "absolute"), ("相对坐标", "relative")):
            self.record_mode_combo.addItem(label, value)
        self.record_mode_combo.setCurrentIndex(max(0, self.record_mode_combo.findData(str(self.context.settings.get("record_mode") or "auto"))))
        info_row.addWidget(hbox(QLabel("录制"), self.record_mode_combo))
        self.category_combo = script_type_combo(include_all=False)
        self.category_combo.setAccessibleName("脚本保存分类")
        self.category_combo.setToolTip("保存时写入对应分类目录。")
        self.category_combo.currentIndexChanged.connect(self._apply_category)
        info_row.addWidget(hbox(QLabel("分类"), self.category_combo))
        info_card.add(info_row)
        trigger_row = QGridLayout()
        trigger_row.setHorizontalSpacing(6)
        trigger_row.addWidget(QLabel("触发条件"), 0, 0)
        self.trigger_combo = QComboBox()
        self.trigger_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.trigger_combo.setMinimumContentsLength(12)
        self.trigger_combo.setToolTip(
            "选中模块后，脚本在工作流步骤中执行时会先监控该模块；"
            "识别成功才进入脚本，适合需要等待界面的脚本。")
        self.trigger_combo.currentIndexChanged.connect(self._apply_trigger)
        trigger_row.addWidget(self.trigger_combo, 0, 1)
        trigger_row.setColumnStretch(1, 1)
        self.trigger_edit_button = standard_button("配置触发条件", self.edit_trigger)
        self.trigger_edit_button.setToolTip("配置内嵌触发条件（模板/区域/持续时长），触发后执行脚本内的语句体。")
        trigger_row.addWidget(self.trigger_edit_button, 0, 2)
        info_card.add(trigger_row)
        activation_row = FlowLayout()
        self.activation_check = QCheckBox("启用执行前置窗口")
        self.activation_check.setToolTip(
            "执行前先激活指定窗口（例如游戏客户端），再按绑定的目标窗口执行动作。")
        self.activation_check.toggled.connect(self._apply_activation_toggle)
        activation_row.addWidget(self.activation_check)
        self.mojin_respawn_check = QCheckBox("复活后从本脚本第一条重跑")
        self.mojin_respawn_check.setToolTip("在同一局摸金战场内确认死亡后，等待复活并从本脚本第一条重跑。")
        self.mojin_respawn_check.toggled.connect(self._apply_mojin_respawn)
        activation_row.addWidget(self.mojin_respawn_check)
        info_card.add(activation_row)
        activation_controls = FlowLayout()
        self.activation_label = QLabel("跟随目标窗口")
        self.activation_label.setObjectName("Muted")
        self.activation_label.setWordWrap(True)
        self.activation_label.setMinimumWidth(0)
        activation_controls.addWidget(standard_button("选择窗口", self.pick_activation_window))
        activation_controls.addWidget(ghost_button("跟随目标", self.clear_activation_window))
        self.activation_interval = QSpinBox()
        self.activation_interval.setRange(0, 86400000)
        self.activation_interval.setToolTip("前置窗口激活与目标窗口激活之间的最小间隔。")
        self.activation_interval.editingFinished.connect(self._apply_activation_interval)
        activation_controls.addWidget(hbox(QLabel("间隔（ms）"), self.activation_interval))
        info_card.add(activation_controls)
        info_card.add(self.activation_label)
        self.info_section = info_card
        action_card = Card()
        filter_row = FlowLayout()
        self.action_search = QLineEdit()
        self.action_search.setPlaceholderText("筛选动作")
        self.action_search.setClearButtonEnabled(True)
        self.action_search.setFixedWidth(176)
        self.action_search.setProperty('_fixed_content_width', True)
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("全部类型", "")
        for group, kinds in ACTION_GROUPS.items():
            if group == HIDDEN_GROUP:
                continue
            for kind in kinds:
                self.kind_combo.addItem(f"{group} · {ACTION_SPECS[kind].label}", kind)
        filter_row.addWidget(self.action_search)
        self.kind_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.kind_combo.setMinimumContentsLength(9)
        filter_row.addWidget(self.kind_combo)
        self.key_state_combo = QComboBox()
        self.key_state_combo.addItem("全部", "all")
        self.key_state_combo.addItem("按下", "down")
        self.key_state_combo.addItem("抬起", "up")
        self.key_state_combo.addItem("Press", "press")
        self.key_state_combo.setToolTip("按输入状态筛选键盘/鼠标动作。")
        filter_row.addWidget(self.key_state_combo)
        self.key_capture_button = ghost_button("捕获键鼠", self.capture_key_search)
        self.key_capture_button.setToolTip("捕获下一个按键或鼠标键，跳到脚本中对应的输入动作。")
        filter_row.addWidget(self.key_capture_button)
        self.key_delay_button = ghost_button("设置匹配延迟", self.set_matching_delays)
        self.key_delay_button.setToolTip("把捕获的按键/鼠标动作的延迟批量改成同一个值。")
        filter_row.addWidget(self.key_delay_button)
        self.key_match_label = QLabel("")
        self.key_match_label.setObjectName("Muted")
        filter_row.addWidget(self.key_match_label)
        self.editor = ActionListEditor(
            "", actions=[], on_changed=self._actions_changed, insert_plugins=True,
            row_run=True, view=_ScriptActionTable(), filters=filter_row,
        )
        action_card.add(self.editor, 1)
        self.proxy = ActionFilterProxy(self)
        self.proxy.setSourceModel(self.editor.model)
        self.editor.view.setModel(self.proxy)
        RowRunDelegate(self.editor.view, ActionTableModel.RUN_COLUMN, after=3,
                       can_run=self._can_run_action_row, run=self._run_action_row)
        self.editor.view.doubleClicked.disconnect()
        self.editor.view.doubleClicked.connect(self._action_double_clicked)
        for button, callback in ((self.editor.edit_button, self.edit_action),
                                 (self.editor.up_button, lambda: self.move_selected(-1)),
                                 (self.editor.down_button, lambda: self.move_selected(1)),
                                 (self.editor.delete_button, self.remove_selected)):
            button.clicked.disconnect()
            button.clicked.connect(callback)
        self.editor.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.editor.view.customContextMenuRequested.connect(self._action_context_menu)
        for key, callback in (
            (QKeySequence.StandardKey.Copy, self.copy_selected),
            (QKeySequence.StandardKey.Paste, self.paste_actions),
            (QKeySequence("Ctrl+D"), self.duplicate_selected),
        ):
            shortcut = QShortcut(key, self.editor.view)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(callback)
        self.action_search.textChanged.connect(self._filter_changed)
        self.key_state_combo.currentIndexChanged.connect(lambda _index: self._filter_changed(self.action_search.text()))
        self.kind_combo.currentIndexChanged.connect(lambda _index: self.proxy.set_kind(str(self.kind_combo.currentData() or "")))
        more = standard_button("更多")
        more_menu = QMenu(more)
        for title, callback in (("复制", self.copy_selected), ("撤销", self.undo),
                                ("重做", self.redo), ("批量延迟", self.batch_delay),
                                ("插入片段", self.insert_range)):
            more_menu.addAction(title, callback)
        more.setMenu(more_menu)
        self.editor.toolbar.addWidget(more)
        right_layout.addWidget(action_card, 1)
        run_card = Card()
        run_row = QGridLayout()
        run_row.addWidget(standard_button("从选中行运行", self.run_from_selected), 0, 0)
        run_row.addWidget(standard_button("单步执行", self.run_single), 0, 1)
        run_row.addWidget(standard_button("单步×N", self.run_single_count), 1, 0)
        self.segment_spin = QSpinBox()
        self.segment_spin.setRange(1, 999999)
        self.segment_spin.setValue(1)
        self.segment_spin.setToolTip("只循环当前选中的连续动作片段。")
        run_row.addWidget(standard_button("循环选中片段", self.run_segment), 1, 1)
        run_row.addWidget(hbox(QLabel("片段次数"), numeric_field(self.segment_spin)), 2, 0)
        run_row.addWidget(standard_button("录制动作", self.record_action), 2, 1)
        run_card.add(run_row)

        footer = QWidget()
        self._action_footer = footer
        footer_row = FlowLayout(footer, spacing=8)
        footer_row.setContentsMargins(4, 0, 4, 0)
        self.action_count = muted("")
        footer_row.addWidget(self.action_count)
        self.action_duration = muted("")
        self.action_duration.hide()
        footer_row.addWidget(self.action_duration)
        self.editor.view.selectionModel().currentChanged.connect(self._refresh_action_duration)
        for caption, title, card, width in (
            ("脚本设置", "脚本信息与运行设置", info_card, 560),
            ("动作运行", "动作运行", run_card, 320),
        ):
            dialog = QDialog(self)
            dialog.setWindowTitle(title)
            dialog_layout = QVBoxLayout(dialog)
            dialog_scroll = QScrollArea()
            dialog_scroll.setObjectName("DialogBody")
            dialog_scroll.setWidgetResizable(True)
            dialog_scroll.setFrameShape(QFrame.NoFrame)
            dialog_scroll.setWidget(card)
            dialog_layout.addWidget(dialog_scroll, 1)
            buttons = QDialogButtonBox(QDialogButtonBox.Close)
            buttons.rejected.connect(dialog.close)
            dialog_layout.addWidget(buttons)
            button = ghost_button(caption)
            button.clicked.connect(
                lambda _checked=False, window=dialog, target_width=width:
                    self._show_options_dialog(window, target_width)
            )
            footer_row.addWidget(button)
            if caption == "脚本设置":
                self.script_settings_dialog = dialog
            else:
                self.action_run_dialog = dialog
        for signal in (self.proxy.modelReset, self.proxy.rowsInserted, self.proxy.rowsRemoved):
            signal.connect(self._refresh_action_count)
        self._refresh_action_count()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(body)
        return scroll

    def _show_options_dialog(self, dialog: QDialog, width: int) -> None:
        fit_dialog(dialog, width=width)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _refresh_action_count(self, *_args) -> None:
        total = self.editor.model.rowCount()
        shown = self.proxy.rowCount()
        self.action_count.setText(f"{total} 个动作" if shown == total else f"显示 {shown} / {total} 个动作")

    def _record_action_duration(self, event: dict) -> None:
        if event.get("kind") != "action_trace" or event.get("depth") != 0 or event.get("workflow_id") is not None:
            return
        session = self._session()
        if session is None or event.get("script") != session.script.name:
            return
        action_id = event["action"].get("action_id")
        if action_id:
            self._action_times[action_id] = event["elapsed_ms"]
            self._refresh_action_duration()

    def _refresh_action_duration(self, *_args) -> None:
        action = self.editor.model.action_at(self._current_source_row())
        duration = self._action_times.get((action or {}).get("action_id"))
        self.action_duration.setText(f"上次耗时 {duration:g} ms" if duration is not None else "")
        self.action_duration.setVisible(duration is not None)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        previous = self.activate_target_check.blockSignals(True)
        try:
            self.activate_target_check.setChecked(bool(self.context.settings.get("activate_target_enabled", True)))
        finally:
            self.activate_target_check.blockSignals(previous)

    def _set_target_activation(self, checked: bool) -> None:
        self.context.settings["activate_target_enabled"] = checked
        self.context.save_settings()

    def set_editable(self, editable: bool) -> None:
        session = self._session()
        for control in (self.repeat_spin, self.activate_target_check, self._action_footer,
                        self.mojin_route_button, self.course_editor):
            control.setEnabled(editable and session is not None)
        self.source_properties_button.setEnabled(editable and session is not None)

    @staticmethod
    def _source_document(session: ScriptSession | None) -> bool:
        if session is None or session.path is None:
            return False
        return getattr(session, "uses_source_editor", session.path.suffix.lower() in storage.SCRIPT_SOURCE_SUFFIXES)

    def _sync_from_context(self) -> None:
        session = self.context.script_session
        if session is not None and session is not getattr(self, "_shown_session", None):
            # 别的入口换了文档（关窗恢复、导入包），「撤销打开」栈里是旧文档的
            # 深拷贝，留着会把旧动作表塞回编辑器，整栈一起作废。
            self._clear_closed_stack()
            self._show_session(session)
        else:
            self._refresh_editor()
            self._sync_document_controls(session)

    # ---- documents -----------------------------------------------------
    def _session(self) -> ScriptSession | None:
        return self.context.script_session

    def _sync_document_controls(self, session: ScriptSession | None) -> None:
        location = storage.display_path(session.path) if session and session.path else (
            session.script.name if session else "未选择")
        self.current_file.setText(session.script.name if session else location)
        self.current_file.setToolTip(location if location != self.current_file.text() else "")
        mojin = session is not None and session.path is not None and is_mojin_script(str(session.path))
        self.mojin_route_button.setVisible(mojin)
        direct = self._source_document(session)
        self.action_editor_scroll.setVisible(False)
        course = challenge_course_source(session.path) if session is not None and not session.dirty else None
        self.course_editor.setVisible(course is not None)
        self.course_label.setText(f'整关挑战 · {course[2]} · 建房到结算' if course else '')
        python = session is not None
        self.source_info.setVisible(True)
        self.source_open_button.setEnabled(python)
        self.source_properties_button.setEnabled(python)
        self.source_file.setText(location if python else "")
        try:
            buffer = session.source_buffer if python else None
        except (OSError, SyntaxError, ValueError) as exc:
            buffer = None
            self.banner.show_message(f"打开源码失败：{exc}", "error", 5000)
        if session is not None and buffer is not None:
            window = self.context.script_editor_window(session, self.window())
            self._source_window = window
            self.python_editor = window.python_editor
            if window not in self._connected_source_windows:
                self._connected_source_windows.add(window)
                self.python_editor.actionsChanged.connect(
                    lambda actions, owner=window: self._source_actions_changed(actions)
                    if self._source_window is owner else None)
                self.python_editor.code.cursorPositionChanged.connect(
                    lambda owner=window: self._select_source_action()
                    if self._source_window is owner else None)
                self.python_editor.code.textChanged.connect(
                    lambda owner=window: self._refresh_document_summary()
                    if self._source_window is owner else None)
            window.refresh()
            self._source_actions_changed(self.python_editor.code.action_ranges)
        else:
            self._source_window = None
            self.python_editor = None
        self.save_action.setEnabled(session is not None and (not direct or buffer is not None))
        self.record_action_menu.setEnabled(session is not None and not direct)
        self._refresh_document_summary()

    def edit_course(self) -> None:
        session = self._session()
        course = challenge_course_source(session.path) if session is not None else None
        if course is None:
            return
        if self.context.playback.running or self.context.recording.running:
            self.banner.show_message('请先结束运行或录制，再编辑关卡编号', 'warning', 5000)
            return
        try:
            dialog = CourseEditorDialog(*course, parent=self)
            if dialog.exec() == QDialog.Accepted:
                self.banner.show_message('编号路线和到点任务已保存，下次整关运行时读取', 'success', 5000)
        except (OSError, RuntimeError, ValueError) as exc:
            self.banner.show_message(f'打开关卡编辑失败：{exc}', 'error', 6000)

    def _show_session(self, session: ScriptSession | None) -> None:
        if session is not getattr(self, "_shown_session", None):
            self._action_times.clear()
            self.action_duration.hide()
        self._shown_session = session
        self._sync_document_controls(session)
        self._loading = True
        try:
            if session is None or self._source_document(session):
                self.name_edit.setText("")
                self.mojin_respawn_check.setChecked(False)
                self.mojin_respawn_check.setEnabled(False)
                self._set_editor_actions([])
                self.editor.set_module_objects(self.context.module_objects)
                return
            self.name_edit.setText(session.script.name)
            self._sync_setting_combos(session)
            self.editor.set_module_objects(self.context.module_objects)
            self._set_editor_actions(session.actions)
        finally:
            self._loading = False

    def _refresh_editor(self) -> None:
        session = self._session()
        ScriptsPage._refresh_document_state(self)
        if session is not None and not self._source_document(session):
            self._set_editor_actions(session.actions)
        if session is not None and self.python_editor is not None:
            self.python_editor.bind(session.source_buffer, storage.display_path(session.path) if session.path else session.script.name,
                                    session=session)

    def _source_actions_changed(self, actions):
        self._source_ranges = actions
        session = self._session()
        native = session is not None and not session.is_python_logic_source
        self.python_editor.add_action_button.setEnabled(native)
        if native and actions:
            self._set_editor_actions([span.action for span in actions])
        self._select_source_action()

    def _set_editor_actions(self, actions: list[dict]) -> None:
        """Keep the hidden action workspace anchored to actions, not row numbers."""
        old = self.editor.model.actions()
        if old == actions:
            return
        view = self.editor.view
        selection = view.selectionModel()
        def identity(index):
            action = self.editor.model.action_at(self.proxy.mapToSource(index).row()) if index.isValid() else None
            return (action or {}).get("action_id")
        selected = {identity(index) for index in selection.selectedRows()}
        current = identity(selection.currentIndex())
        top_row = view.rowAt(0)
        top = identity(self.proxy.index(top_row, 0))
        offset = view.rowViewportPosition(top_row) if top_row >= 0 else 0
        horizontal = view.horizontalScrollBar().value()
        self.editor.set_actions(actions)
        for row in range(self.proxy.rowCount()):
            index = self.proxy.index(row, 0)
            action_id = identity(index)
            if action_id and action_id in selected:
                selection.select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
            if action_id and action_id == current:
                selection.setCurrentIndex(index, QItemSelectionModel.NoUpdate)
            if action_id and action_id == top:
                view.scrollTo(index, QAbstractItemView.PositionAtTop)
                bar = view.verticalScrollBar()
                bar.setValue(bar.value() - offset)
        view.horizontalScrollBar().setValue(horizontal)

    def _select_source_action(self):
        cursor = self.python_editor.code.textCursor()
        document = self.python_editor.code.document()
        first = document.findBlock(cursor.selectionStart()).blockNumber() + 1
        last = document.findBlock(cursor.selectionEnd()).blockNumber() + 1
        spans = [value for value in self._source_ranges if value.line <= last and value.end_line >= first]
        session = self._session()
        view = self.editor.view
        if session is None or session.is_python_logic_source or not spans:
            view.clearSelection()
            view.setCurrentIndex(QModelIndex())
            return
        view.clearSelection()
        for span in spans:
            index = self.proxy.mapFromSource(self.editor.model.index(span.index, 0))
            if index.isValid():
                view.selectionModel().select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
        current = self.proxy.mapFromSource(self.editor.model.index(spans[-1].index, 0))
        view.selectionModel().setCurrentIndex(current, QItemSelectionModel.NoUpdate)

    def _add_source_action(self):
        if self._source_window is not None:
            self._source_window._add_source_action()

    def _open_source_window(self):
        if self._source_window is not None:
            self._source_window.refresh()
            self._source_window.show()
            self._source_window.raise_()
            self._source_window.activateWindow()

    def _open_script_properties(self):
        if self._source_window is not None:
            self._source_window.open_properties()

    def adopt_document_replace(self) -> None:
        """The shell swapped ``context.script_session`` from outside; ask first."""
        self._confirm_discard()

    def _confirm_discard(self) -> bool:
        if self.context.reject_pending_script_save():
            return False
        session = self._session()
        if session is None or not session.dirty:
            return True
        if self._source_window is not None and self._source_window.session is session:
            return self._source_window.confirm_close()
        answer = QMessageBox.question(
            self, "未保存的脚本", "当前脚本有未保存的修改，先保存吗？",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save,
        )
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            return self.save()
        return True

    def new_script(self) -> bool:
        if self.context.playback.running or self.context.recording.running:
            self.banner.show_message("请先停止运行或录制。", "warning", 5000)
            return False
        context = self.context
        script_type = self.category_filter()
        dialog = NewScriptDialog(script_type, self)
        if dialog.exec() != QDialog.Accepted or not self._confirm_discard():
            return False
        if dialog.content_kind == 'autoroute':
            return self._new_autoroute(dialog.autoroute_mode, dialog.script_type)
        context.new_script(script_type=dialog.script_type)
        self.banner.show_message("已新建脚本。", "success", 5000)
        return True

    def _new_autoroute(self, mode: str, script_type: str) -> bool:
        from ..script_properties_dialog import ScriptPropertiesDialog
        from macroflow.services.script_properties import ScriptProperty
        from macroflow.execution.ssjj_navigation_planner import load_navigation_graph

        defaults = get_defaults(self.context.settings)
        script = defaults['script']
        try:
            entry = room_entry('adventure', mode)
            if entry is None or entry.transport != 'rpg':
                raise ValueError('请选择游戏目录中的冒险关卡。')
            try:
                adventure_difficulty_selection(mode, script['ROOM_DIFFICULTY'])
            except ValueError:
                def choose_difficulty(values):
                    adventure_difficulty_selection(mode, values['ROOM_DIFFICULTY'])
                    script.update(values)
                    return True

                choice = ScriptProperty('ROOM_DIFFICULTY', '难度', script['ROOM_DIFFICULTY'],
                                        adventure_difficulty_choices(mode))
                dialog = ScriptPropertiesDialog([choice], choose_difficulty, self.context.module_objects, self,
                                                title='本次跑图难度', hint='默认难度不适用于该关卡，请选择本次难度。',
                                                save_label='确定')
                try:
                    if dialog.exec() != QDialog.Accepted:
                        return False
                finally:
                    dialog.deleteLater()
            initial = storage.available_script_path(f'{entry.choice_label} 自动跑图', self._category_dir(script_type),
                                                    suffix='.py')
            selected, _ = QFileDialog.getSaveFileName(self, '新建自动跑图脚本', str(initial), '脚本 (*.py)',
                                                     options=QFileDialog.DontConfirmOverwrite)
            if not selected:
                return False
            path = Path(selected)
            if path.suffix.lower() != '.py':
                path = Path(str(path) + '.py')
            if path.exists():
                raise ValueError('请选择新的文件名，已有脚本保持原样。')
            navigation = defaults['navigation']
            if navigation.get('map_id') != entry.map_id:
                navigation.update(map_id=entry.map_id, target=[], node_target=None,
                                  network_nodes=[], network_edges=[])
                navigation.pop('route_drafts', None)
            if script['USE_CUSTOM_NAVIGATION']:
                dialog = ActionDialog(self, navigation, module_objects=self.context.module_objects)
                try:
                    if dialog.exec() != QDialog.Accepted:
                        return False
                    navigation = dialog.value()
                    if navigation['map_id'] != entry.map_id:
                        raise ValueError('寻路地图须与新建关卡一致。')
                finally:
                    dialog.deleteLater()
            elif load_navigation_graph(entry.map_id) is None:
                raise ValueError('该关卡没有可用的源路网，请在新建默认值中启用自建导航节点。')
            source = render_autoroute_source(mode, script, navigation)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, source.encode('utf-8'))
            self.context.refresh_library()
            self.context.open_script(path)
        except (OSError, SyntaxError, TypeError, ValueError) as exc:
            self.banner.show_message(f'新建自动跑图失败：{exc}', 'error', 6000)
            return False
        self.banner.show_message('已新建自动跑图脚本。', 'success', 5000)
        return True

    def open_folder(self) -> None:
        session = self._session()
        if session and session.path:
            folder = session.path.parent
        else:
            category = script_session_category(session, self.context.settings) if session else ""
            folder = self._category_dir(category) if category else storage.SCRIPTS_DIR
        try:
            os.startfile(str(folder))
        except OSError as exc:
            self.banner.show_message(f"无法打开脚本目录：{exc}", "error", 6000)

    def open_in_code(self) -> None:
        from macroflow.execution.python_editor import open_python_editor

        session = self._session()
        if session is None or session.path is None:
            return
        try:
            open_python_editor(session.path)
        except (RuntimeError, OSError) as exc:
            self.banner.show_message(f"打开外部编辑器失败：{exc}", "error", 5000)
            return
        if session.dirty:
            self.banner.show_message("外部编辑器打开的是磁盘上的版本，当前修改仍保留在 Studio。", "info", 6000)

    def open_in_notepad(self) -> None:
        session = self._session()
        if session is not None and session.path is None and not self.save():
            return
        reopen_hint = ("在记事本中保存后，下次运行会读取最新内容。" if session is not None and session.path is not None
                       and session.path.suffix.lower() in storage.SCRIPT_SOURCE_SUFFIXES
                       else "在记事本中保存后，请重新打开脚本以读取修改。")
        open_document_in_notepad(
            session, self.banner,
            document_name="脚本",
            reopen_hint=reopen_hint,
        )

    def close_script(self) -> None:
        """Close the editor but keep the document (with its undo history) restorable."""
        session = self._session()
        if session is None:
            return
        if not self._confirm_discard():
            return
        self._closed_stack.append(session)
        del self._closed_stack[:-10]
        self.context.script_session = None
        self.context.settings.pop("editor_draft", None)
        # 自动保存每 3 秒检查一次 dirty，直接把草稿清掉就够；这里不再另存标记。
        self.context.save_settings()
        self.context.scriptChanged.emit()
        self._show_session(None)
        self._update_undo_open()
        self.banner.show_message("已关闭脚本，可撤销打开。", "success", 5000)
        self.context.log("关闭脚本，可撤销打开")

    def undo_open_script(self) -> None:
        if not self._closed_stack:
            self._update_undo_open()
            return
        # 关掉之后又打开了/新建了别的脚本，栈里那份就不是「刚关闭的」了；
        # 直接顶掉当前文档等于把用户刚打开的东西扔掉。
        if not self._confirm_discard():
            return
        session = self._closed_stack.pop()
        self.context.script_session = session
        # 自动保存会把这份重新打开的文档写成 editor_draft，而草稿优先于
        # last_script_path：不撤掉的话关掉程序再开，回来的是旧的那份内容。
        self.context.settings.pop("editor_draft", None)
        if session.path is not None:
            self.context.settings["last_script_path"] = storage.display_path(session.path)
        self.context.save_settings()
        self.context.scriptChanged.emit()
        self._show_session(session)
        self._update_undo_open()
        self.banner.show_message("已撤销打开，恢复关闭前的脚本。", "success", 5000)

    def _clear_closed_stack(self) -> None:
        self._closed_stack.clear()
        self._update_undo_open()

    def _update_undo_open(self) -> None:
        self.undo_open_button.setEnabled(bool(self._closed_stack))

    def open_dialog(self) -> bool:
        context = self.context
        script_type = active_script_type(context.library, context.script_session, context.settings)
        dialog = OpenScriptDialog(context.library, script_type, self)
        if dialog.exec() != QDialog.Accepted or not dialog.selected_path:
            return False
        return self.open_path(dialog.selected_path)

    def open_path(self, path: str | Path) -> bool:
        if self.context.playback.running or self.context.recording.running:
            self.banner.show_message("请先停止运行或录制。", "warning", 5000)
            return False
        if not self._confirm_discard():
            return False
        try:
            self.context.open_script(path)
        except Exception as exc:  # noqa: BLE001 - malformed files are user data
            self.banner.show_message(f"打开失败：{exc}", "error", 5000)
            return False
        return True

    def select_action_id(self, action_id: str) -> None:
        """Select the action row with this id after opening a referenced script."""
        session = self._session()
        if session is None or self._source_document(session) or not action_id:
            return
        for row, action in enumerate(session.script.actions):
            if str(action.get("action_id") or "") == action_id:
                source = self.editor.model.index(row, 0)
                proxy_index = self.proxy.mapFromSource(source)
                if proxy_index.isValid():
                    self.proxy.set_text("")
                    self.kind_combo.setCurrentIndex(0)
                    self.editor.view.setCurrentIndex(proxy_index)
                    self.editor.view.scrollTo(proxy_index)
                return

    def save(self) -> bool:
        session = self._session()
        if session is None:
            return False
        was_source = self._source_document(session)
        if not was_source:
            self._apply_name()
        session.script.is_global = is_global_script(session.script.to_dict())
        def completed(saved):
            self._sync_saved_document(session, was_source)
            self.banner.show_message("脚本已保存。", "success", 5000)
        def failed(exc):
            self.banner.show_message(f"保存失败：{exc}", "error", 5000)
        # Pending is not success: save-before-navigation/export/run callers keep
        # the current document and do not continue until the user retries.
        return self.context.request_save_script(completed=completed, failed=failed, receiver=self) is True

    def import_bundle(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        if self.context.playback.running or self.context.recording.running:
            self.banner.show_message("正在运行或录制，请先停止再导入。", "warning")
            return
        if self._session() is not None and not self.save_if_dirty():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入脚本或工作流包", str(storage.BASE_DIR), "MacroFlow 导出包 (*.zip)")
        if not path:
            return
        if self.context.reject_script_reference_commit():
            return
        try:
            self.context._invalidate_library_refresh()
            kind, entry = import_bundle(Path(path))
            self.context.refresh_library()
            if kind == "script":
                self.open_path(entry)
            else:
                self.context.open_workflow(entry)
                self.context.workflowChanged.emit()
            self.banner.show_message("导入完成，可重新绑定本机窗口后执行。", "success", 6000)
            self.context.log(f"导入包：{path}；数据：{Path(entry).parent.parent}")
        except Exception as exc:
            self.banner.show_message(f"导入失败：{exc}", "error", 7000)

    def export_bundle(self) -> None:
        if self.context.reject_pending_script_save():
            return False
        session = self.context.script_session
        if session is None:
            self.banner.show_message("先打开或新建脚本再导出。", "warning")
            return
        if self.context.playback.running:
            self.banner.show_message("正在执行，请先停止再导出。", "warning")
            return
        if session._source_buffer is not None and session._source_buffer.dirty and not self.save():
            return
        if not self._source_document(session):
            self._apply_name()
        elif session.is_python_logic_source and session.dirty and not self.save():
            return
        target, _ = QFileDialog.getSaveFileName(
            self, "导出脚本包", str(storage.BASE_DIR / f"{session.script.name}.zip"),
            "MacroFlow 导出包 (*.zip)")
        if not target:
            return
        try:
            script = storage.load_script(session.path) if self._source_document(session) else session.script
            export_bundle(Path(target), script=script, script_path=session.path)
            self.banner.show_message("导出完成，已包含引用脚本、模块和图片。", "success", 6000)
            self.context.log(f"导出包：{target}")
        except Exception as exc:
            self.banner.show_message(f"导出失败：{exc}", "error", 7000)

    def save_as(self) -> None:
        session = self._session()
        if session is None:
            return
        was_source = self._source_document(session)
        if not was_source:
            self._apply_name()
        category = (active_script_type(self.context.library, session, self.context.settings)
                    if was_source else script_session_category(session, self.context.settings))
        initial = self._category_dir(category) / f"{session.script.name}.py"
        path, _ = QFileDialog.getSaveFileName(self, "脚本另存为", str(initial), "脚本 (*.py)")
        if not path:
            return
        if not path.lower().endswith(".py"):
            path += ".py"
        def completed(saved):
            self._sync_saved_document(session, was_source)
            self.banner.show_message("脚本已另存。", "success", 5000)
        self.context.request_save_script(
            path, completed=completed, receiver=self,
            failed=lambda exc: self.banner.show_message(f"另存失败：{exc}", "error", 5000))

    def _sync_saved_document(self, session: ScriptSession, was_source: bool) -> None:
        if was_source != self._source_document(session):
            # Converting a legacy text script opens its editable action plan.
            self._show_session(session)
        else:
            self._sync_document_controls(session)
            self._sync_category(session)

    # ---- settings ------------------------------------------------------
    def _sync_setting_combos(self, session: ScriptSession) -> None:
        self._sync_category(session)

        trigger = session.script.settings.get("trigger")
        active = trigger.get("module_key") if isinstance(trigger, dict) else ""
        active = str(active or "")
        inline = isinstance(trigger, dict) and bool(trigger) and not active
        self.trigger_combo.clear()
        self.trigger_combo.addItem("无（普通脚本）", "")
        for key, obj in self.context.module_objects.items():
            if obj.get("module_kind") != "action":
                continue
            try:
                bound = resolve_bound_module(obj, self.context.module_objects)
            except (TypeError, ValueError):
                continue
            if bound.get("recognize") not in ("image", "text"):
                continue
            self.trigger_combo.addItem(str(obj.get("name") or key), key)
        if inline:
            self.trigger_combo.addItem("内嵌触发条件（使用脚本内配置）", "__inline__")
        self.trigger_edit_button.setToolTip(
            f"{trigger_summary(trigger if isinstance(trigger, dict) else None)}\n"
            "配置内嵌触发条件（模板/区域/持续时长），触发后执行脚本内的语句体。")
        index = self.trigger_combo.findData("__inline__" if inline else active)
        if index < 0 and active:
            self.trigger_combo.addItem(f"缺失模块 {active}", active)
            index = self.trigger_combo.count() - 1
        self.trigger_combo.setCurrentIndex(max(0, index))

        enabled, signature, interval_ms = activation_settings(session.script.settings)
        self._activation_signature = dict(signature) if signature else None
        self.activation_check.setChecked(enabled)
        self.mojin_respawn_check.setEnabled(True)
        self.mojin_respawn_check.setChecked(session.script.settings.get("mojin_restart_on_respawn") is True)
        self._refresh_activation_label()
        self.activation_interval.setValue(interval_ms)

    def _apply_mojin_respawn(self, checked: bool) -> None:
        if self._loading or (session := self._session()) is None:
            return
        settings = session.script.settings
        if checked == (settings.get("mojin_restart_on_respawn") is True):
            return
        session.checkpoint()
        settings = session.script.settings
        if checked:
            settings["mojin_restart_on_respawn"] = True
        else:
            settings.pop("mojin_restart_on_respawn", None)
        ScriptsPage._refresh_document_state(self)

    def _apply_activation_toggle(self, checked: bool) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            return
        session.checkpoint()
        settings = session.script.settings
        settings["activation_window_enabled"] = bool(checked)
        settings["activation_window"] = dict(self._activation_signature) if self._activation_signature else None
        settings["activation_window_configured"] = True
        ScriptsPage._refresh_document_state(self)
        self._remember_activation_draft(settings)
        self._refresh_activation_label()

    def _apply_activation_interval(self) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            return
        try:
            seconds = self.activation_interval.value() / 1000
            if not 0 <= seconds <= 86400:
                raise ValueError
            interval_ms = round(seconds * 1000)
        except (TypeError, ValueError):
            current = int(session.script.settings.get("activation_window_interval_ms", 0) or 0)
            self.activation_interval.setValue(current)
            return
        current = int(session.script.settings.get("activation_window_interval_ms", 0) or 0)
        if interval_ms == current:
            return
        session.checkpoint()
        session.script.settings["activation_window_interval_ms"] = interval_ms
        ScriptsPage._refresh_document_state(self)
        self._remember_activation_draft(session.script.settings)

    def pick_activation_window(self) -> None:
        session = self._session()
        if session is None:
            return
        dialog = WindowPickerDialog(self, allow_saved_processes=True)
        if dialog.exec() != QDialog.Accepted:
            return
        signature = activation_signature(dialog.selected)
        if signature is None:
            return
        session.checkpoint()
        self._activation_signature = signature
        settings = session.script.settings
        settings["activation_window"] = dict(self._activation_signature)
        settings["activation_window_enabled"] = True
        settings["activation_window_configured"] = True
        ScriptsPage._refresh_document_state(self)
        self.activation_check.setChecked(True)
        self._remember_activation_draft(settings)
        self._refresh_activation_label()
        self.banner.show_message(f"已设置执行前置窗口：{self.activation_label.text()}", "success", 5000)

    def clear_activation_window(self) -> None:
        session = self._session()
        if session is None:
            return
        session.checkpoint()
        self._activation_signature = None
        settings = session.script.settings
        settings["activation_window"] = None
        settings["activation_window_enabled"] = False
        settings["activation_window_configured"] = True
        ScriptsPage._refresh_document_state(self)
        self.activation_check.setChecked(False)
        self._remember_activation_draft(settings)
        self._refresh_activation_label()
        self.banner.show_message("已清除执行前置窗口，执行时跟随目标窗口。", "info", 5000)

    def _refresh_activation_label(self) -> None:
        signature = self._activation_signature
        if not signature:
            self.activation_label.setText("跟随目标窗口")
            return
        title = signature.get("process_name") or signature.get("title", "")
        self.activation_label.setText(title if self.activation_check.isChecked() else f"{title}（已停用）")

    def _remember_activation_draft(self, settings: dict) -> None:
        self.context.settings["activation_window_draft_enabled"] = bool(
            settings.get("activation_window_enabled", False))
        signature = settings.get("activation_window")
        self.context.settings["activation_window_draft_signature"] = (
            dict(signature) if isinstance(signature, dict) else None)
        self.context.settings["activation_window_draft_interval_ms"] = int(
            settings.get("activation_window_interval_ms", 0) or 0)
        self.context.save_settings()

    def _category_dir(self, category: str) -> Path:
        return script_category_directory(self.context.settings, category)

    def _sync_category(self, session: ScriptSession) -> None:
        category = script_session_category(session, self.context.settings)
        previous = self.category_combo.blockSignals(True)
        try:
            self.category_combo.setCurrentIndex(self.category_combo.findData(category))
        finally:
            self.category_combo.blockSignals(previous)

    def _apply_category(self, _index: int) -> None:
        if self._loading:
            return
        session = self._session()
        key = str(self.category_combo.currentData() or "level")
        if session is None:
            return
        if script_session_category(session, self.context.settings) == key:
            return
        session.checkpoint()
        session.script.settings["category"] = key
        ScriptsPage._refresh_document_state(self)

    def _apply_trigger(self, _index: int) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            return
        key = str(self.trigger_combo.currentData() or "")
        if key == "__inline__":
            return
        current = session.script.settings.get("trigger")
        current_key = str(current.get("module_key") or "") if isinstance(current, dict) else ""
        if key == current_key:
            return
        session.checkpoint()
        if key:
            obj = self.context.module_objects.get(key) or {}
            session.script.settings["trigger"] = {
                "module_key": key,
                "name": str(obj.get("name") or key),
            }
        else:
            session.script.settings.pop("trigger", None)
        ScriptsPage._refresh_document_state(self)

    def edit_trigger(self) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        trigger = session.script.settings.get("trigger")
        dialog = TriggerConditionDialog(
            trigger if isinstance(trigger, dict) else None,
            self.context.module_objects, self,
        )
        if dialog.exec() == 0:
            return
        session.checkpoint()
        if dialog.result_trigger is None:
            session.script.settings.pop("trigger", None)
            self.banner.show_message("已清除触发条件。", "success", 5000)
        else:
            session.script.settings["trigger"] = dict(dialog.result_trigger)
            self.banner.show_message("触发条件已保存。", "success", 5000)
        ScriptsPage._refresh_document_state(self)
        session.script.is_global = is_global_script(session.script.to_dict())
        self._sync_setting_combos(session)

    def _apply_name(self) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            return
        name = self.name_edit.text().strip()
        if not name or name == session.script.name:
            return
        session.checkpoint()
        session.script.name = name
        self._sync_document_controls(session)
        self.nameChanged.emit()

    # ---- action editing ------------------------------------------------
    def _actions_changed(self, actions: list[dict]) -> None:
        if self._loading:
            return
        session = self._session()
        if session is None:
            return
        try:
            validate_executable_module_references(actions, self.context.module_objects)
        except ValueError as exc:
            self.banner.show_message(str(exc), "error", 5000)
            return
        session.checkpoint()
        session.script.actions = [dict(action) for action in actions]
        self._refresh_editor()

    def _current_source_row(self) -> int:
        index = self.editor.view.currentIndex()
        if not index.isValid():
            return -1
        source = index
        if self.editor.view.model() is self.proxy:
            source = self.proxy.mapToSource(index)
        return source.row()

    def edit_action(self) -> None:
        self._edit_action_at(self._current_source_row())

    def _edit_action_at(self, row: int) -> None:
        session = self._session()
        if session is None:
            return
        if row < 0 or row >= len(session.actions):
            self.banner.show_message("请先选择一个动作。", "warning", 5000)
            return
        action = dict(session.actions[row])
        dialog = ActionDialog(
            self, action, actions=session.actions,
            module_objects=self.context.module_objects,
        )
        lightweight = action.get('type') in {'delay', 'key_press', 'click', 'text', 'notice', 'turn'}
        result = exec_editor(dialog, self) if lightweight else dialog.exec()
        if result == QDialog.Accepted:
            view = self.editor.view
            scroll = view.verticalScrollBar()
            position = scroll.value()
            session.update_action(row, dialog.value())
            self._refresh_editor()
            self.banner.show_message("动作已更新。", "success", 5000)
            index = self.proxy.mapFromSource(self.editor.model.index(row, 0))
            if index.isValid():
                view.selectRow(index.row())
                scroll.setValue(position)
                view.scrollTo(index, QAbstractItemView.EnsureVisible)
                view.setFocus(Qt.OtherFocusReason)

    def _edit_source_action(self, span) -> None:
        if self._source_window is not None:
            self._source_window._edit_source_action(span)

    def _selected_source_rows(self) -> list[int]:
        rows = sorted({
            self.proxy.mapToSource(index).row()
            for index in self.editor.view.selectionModel().selectedRows()
        })
        if rows:
            return rows
        row = self._current_source_row()
        return [row] if row >= 0 else []

    def insert_range(self) -> None:
        """Copy a row range from another script into this one (with new ids)."""
        session = self._session()
        if session is None:
            self.banner.show_message("请先新建或打开一个脚本。", "warning", 5000)
            return
        selected, _filter = QFileDialog.getOpenFileName(
            self, "选择要插入指定行的脚本",
            str(storage.SCRIPTS_DIR) if storage.SCRIPTS_DIR.is_dir() else "",
            "MacroFlow 脚本 (*.json *.py *.txt);;所有文件 (*.*)",
        )
        if not selected:
            return
        path = Path(selected)
        try:
            source = storage.load_script(path)
            source_actions = [dict(action) for action in (source.actions or [])]
        except Exception as exc:  # noqa: BLE001 - surfaced to the banner
            self.banner.show_message(f"无法插入脚本：{path.name}：{exc}", "danger", 5000)
            return
        if not source_actions:
            self.banner.show_message(f"{path.name} 没有动作行。", "warning", 5000)
            return
        dialog = ScriptRangeDialog(path.name, source_actions, self)
        if dialog.exec() == 0:
            return
        span = dialog.selection()
        if span is None:
            return
        try:
            actions = expanded_action_range(source_actions, span[0], span[1])
        except ValueError as exc:
            self.banner.show_message(str(exc), "danger", 5000)
            return
        row = self._current_source_row()
        insert_at = len(session.actions) if row < 0 else row
        try:
            session.add_actions(actions, index=insert_at)
        except ValueError as exc:
            self.banner.show_message(f"无法插入脚本：{exc}", "error", 5000)
            return
        self._refresh_editor()
        self.banner.show_message(
            f"{path.name} 第 {span[0]}–{span[1]} 行，共 {len(actions)} 行"
            f"插入到第 {insert_at + 1} 行。", "success", 5000)

    def copy_selected(self) -> None:
        session = self._session()
        if session is None or self._source_document(session):
            return
        rows = self._selected_source_rows()
        if not rows:
            return
        actions = [session.actions[row] for row in rows]
        mime = QMimeData()
        mime.setData(_ACTION_CLIPBOARD_MIME, json.dumps(actions, ensure_ascii=False).encode("utf-8"))
        QGuiApplication.clipboard().setMimeData(mime)
        self.banner.show_message(f"已复制 {len(actions)} 个动作，按 Ctrl+V 粘贴。", "success", 5000)

    def paste_actions(self) -> None:
        session = self._session()
        if session is None or self._source_document(session):
            return
        mime = QGuiApplication.clipboard().mimeData()
        if mime is None or not mime.hasFormat(_ACTION_CLIPBOARD_MIME):
            return
        try:
            actions = json.loads(bytes(mime.data(_ACTION_CLIPBOARD_MIME)))
        except ValueError:
            actions = None
        if not isinstance(actions, list) or not actions or any(
            not isinstance(action, dict) or not isinstance(action.get("type"), str)
            for action in actions
        ):
            self.banner.show_message("剪贴板中的动作格式无效。", "error", 5000)
            return
        row = self._current_source_row()
        try:
            inserted = session.add_actions(actions, index=row + 1 if row >= 0 else None)
        except ValueError as exc:
            self.banner.show_message(f"无法粘贴动作：{exc}", "error", 5000)
            return
        self._refresh_editor()
        action_ids = set(session.action_rows()) | {SCRIPT_START_TARGET_ID, NEXT_WORKFLOW_STEP_TARGET_ID}
        pasted = session.actions[inserted:inserted + len(actions)]
        missing_target = any(
            (target := str(action.get(key) or "").strip()) and target not in action_ids
            for action in pasted for key in JUMP_TARGET_KEYS
        )
        if missing_target:
            self.banner.show_message(
                f"已粘贴 {len(actions)} 个动作，请重新选择缺失的跳转目标。", "warning", 5000,
            )
        else:
            self.banner.show_message(f"已粘贴 {len(actions)} 个动作。", "success", 5000)

    def duplicate_selected(self) -> None:
        session = self._session()
        if session is None:
            return
        rows = self._selected_source_rows()
        if not rows:
            return
        try:
            session.duplicate_indices(rows)
        except ValueError as exc:
            self.banner.show_message(f"无法复制动作：{exc}", "error", 5000)
            return
        self._refresh_editor()

    def move_selected(self, delta: int) -> None:
        session = self._session()
        if session is None:
            return
        rows = self._selected_source_rows()
        if not rows:
            return
        targets = session.move_actions(rows, delta)
        self._refresh_editor()
        selection = self.editor.view.selectionModel()
        selection.clearSelection()
        for row in targets:
            if 0 <= row < self.editor.model.rowCount():
                selection.select(
                    self.proxy.mapFromSource(self.editor.model.index(row, 0)),
                    QItemSelectionModel.Select | QItemSelectionModel.Rows,
                )

    def remove_selected(self) -> None:
        session = self._session()
        if session is None:
            return
        rows = self._selected_source_rows()
        if not rows:
            return
        session.remove_indices(rows)
        self._refresh_editor()
        errors = session.validation_errors()
        if errors:
            self.banner.show_message("已删除动作，但脚本仍有校验问题：" + errors[0], "warning", 5000)

    def undo(self) -> None:
        session = self._session()
        if session is None or not session.undo():
            return
        self._refresh_editor()
        self.name_edit.setText(session.script.name)
        self._sync_document_controls(session)
        self._sync_category(session)
        self.nameChanged.emit()

    def redo(self) -> None:
        session = self._session()
        if session is None or not session.redo():
            return
        self._refresh_editor()
        self.name_edit.setText(session.script.name)
        self._sync_document_controls(session)
        self._sync_category(session)
        self.nameChanged.emit()

    # ---- playback ------------------------------------------------------
    def run_all(self) -> bool:
        if self.context.playback.running or self.context.recording.running:
            return False
        repeats = int(self.repeat_spin.value())
        session = self._session()
        if session is not None and not session.is_python_logic_source:
            return self.context.start_script(repeats=repeats)
        if self._source_document(session):
            if session.dirty and not self.save_if_dirty():
                return False
            return self.context.run_referenced_script(
                session.path, repeats, include_global_modules=self.context.script_globals_enabled,
            )
        return self.save_if_dirty() and self.context.start_script(repeats=repeats)

    def run_from_selected(self) -> None:
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        row = self._current_source_row()
        if row < 0:
            self.banner.show_message("请先选择起始动作。", "warning", 5000)
            return
        if session.is_python_logic_source and not self.save_if_dirty():
            return
        self.context.start_script(start_index=row, repeats=int(self.repeat_spin.value()))

    def run_single_count(self) -> None:
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        row = self._current_source_row()
        if row < 0:
            row = 0
        count, ok = ask_integer(self, "重复执行该动作", "执行次数", 1, 1, 999999)
        if not ok:
            return
        self.context.start_script(start_index=row, single_action=True, repeats=int(count))

    def run_segment(self) -> None:
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        rows = self._selected_source_rows()
        if not rows:
            self.banner.show_message("请先选择要循环的动作片段。", "warning", 5000)
            return
        if session.is_python_logic_source and not self.save_if_dirty():
            return
        self.context.start_script(
            segment=(rows[0], rows[-1]),
            segment_repeats=int(self.segment_spin.value()),
        )

    def _refresh_row_run_buttons(self, *_args) -> None:
        self.editor.view.viewport().update()

    def _can_run_action_row(self, index) -> bool:
        return (self._session() is not None and bool(index.data(Qt.UserRole))
                and not (self.context.playback.running or self.context.recording.running
                         or self.context.python_workflow_building))

    def _run_action_row(self, index) -> None:
        row = self.proxy.mapToSource(index).row()
        action = self.editor.model.action_at(row)
        if action is not None and self._can_run_action_row(index):
            self.context.start_script(start_index=row, single_action=True,
                                      start_action_id=action.get("action_id"))

    def _action_double_clicked(self, index) -> None:
        if index.column() == ActionTableModel.RUN_COLUMN:
            return
        row = self.proxy.mapToSource(index).row()
        action = self.editor.model.action_at(row)
        if (action is not None and action.get('type') == 'python_script'
                and action.get('path') and PLUGINS_DIR.is_dir()):
            path = storage.resolve_path(action['path']).resolve()
            try:
                plugins = discover_plugins(PLUGINS_DIR)
            except OSError:
                plugins = ()
            plugin = next((plugin for plugin in plugins
                           if plugin.kind == 'script' and plugin.has_settings
                           and (plugin.entry or plugin.path).resolve() == path), None)
            if plugin is not None:
                from ..plugin_config_dialog import open_plugin_config

                open_plugin_config(self, plugin)
                return
        self._edit_action_at(row)

    def run_single(self) -> None:
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        row = self._current_source_row()
        if row < 0:
            row = 0
        self.context.start_script(start_index=row, single_action=True)

    def _edit_mojin_route(self) -> None:
        """从摸金战场脚本标题旁打开已保存路线。"""
        from ..mojin_route_dialog import MojinRouteDialog

        dialog = MojinRouteDialog(self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def batch_delay(self) -> None:
        session = self._session()
        rows = self._selected_source_rows()
        if session is None or not rows:
            self.banner.show_message("先在表格里选择要修改的动作。", "warning", 4000)
            return
        value, ok = ask_integer(
            self, "批量设置延迟", f"为选中的 {len(rows)} 个动作设置延迟（毫秒）",
            0, 0, 600000, 50)
        if not ok:
            return
        try:
            validate_executable_module_references(
                [session.actions[row] for row in rows], self.context.module_objects)
        except ValueError as exc:
            self.banner.show_message(f"无法批量修改延迟：{exc}", "error", 5000)
            return
        session.checkpoint()
        for row in rows:
            action = dict(session.actions[row])
            action["delay_ms"] = int(value)
            session.update_action(row, action)
        ScriptsPage._refresh_document_state(self)
        self.banner.show_message(f"已为 {len(rows)} 个动作设置延迟 {value} ms。", "success", 4000)

    def _action_context_menu(self, pos) -> None:
        index = self.editor.view.indexAt(pos)
        if index.isValid():
            self.editor.view.setCurrentIndex(index)
        session = self._session()
        if session is None:
            return
        row = self._current_source_row()
        menu = QMenu(self)
        menu.addAction("▶ 从此行开始运行", self.run_from_selected)
        menu.addAction("▶ 单独执行此动作", self.run_single_count)
        menu.addAction("▶ 循环执行选中的片段", self.run_segment)
        if row >= 0:
            menu.addSeparator()
            menu.addAction("＋ 在此行上方插入动作", lambda: self.editor.show_add_dialog(row))
            menu.addAction("＋ 在此行下方插入动作", lambda: self.editor.show_add_dialog(row + 1))
        if 0 <= row < len(session.actions):
            path = str(session.actions[row].get("script") or "").strip()
            if session.actions[row].get("type") == "script_ref" and path:
                menu.addSeparator()
                menu.addAction("✎ 在当前编辑器打开引用的脚本",
                               lambda: self.openScriptRequested.emit(path))
                menu.addAction("🗔 在新窗口打开引用的脚本",
                               lambda: self._open_reference_window(path))
                menu.addAction("▶ 单独执行引用的脚本",
                               lambda: self._run_reference_alone(path))
        menu.exec(self.editor.view.viewport().mapToGlobal(pos))

    def _open_reference_window(self, path: str) -> None:
        try:
            self.context.open_script_in_new_window(path)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            self.banner.show_message(f"无法新开窗口：{exc}", "error", 6000)
            return
        self.banner.show_message("已在新窗口打开引用的脚本。", "success", 5000)

    def _run_reference_alone(self, path: str) -> None:
        repeats, ok = ask_integer(
            self, "单独执行引用的脚本", "执行次数", 1, 1, 999999, 1)
        if not ok:
            return
        if not self.context.run_referenced_script(
            path, repeats, include_global_modules=self.context.script_globals_enabled,
        ):
            self.banner.show_message("无法开始执行，详见运行日志。", "warning", 5000)

    def save_if_dirty(self) -> bool:
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return False
        if not session.dirty and session.path is not None:
            return True
        return self.save()

    # ---- recording -----------------------------------------------------
    def toggle_recording(self) -> None:
        """Whole-script recording: the recording replaces the action list."""
        if self.context.recording.running:
            self.context.stop_recording()
            return
        session = self._session()
        if session is None or self._source_document(session):
            self.banner.show_message("请先打开或新建动作脚本。", "warning", 5000)
            return
        if not self.context.start_recording(
            str(self.record_mode_combo.currentData() or "auto"), from_ui=True,
        ):
            return
        self.banner.show_message("录制中… 再次点击或按 F8 结束时整份动作表按录制内容更新。", "info", 5000)

    def record_action(self) -> None:
        """Record one key/mouse segment and insert it as a single 录制动作 row."""
        session = self._session()
        if session is None:
            self.banner.show_message("请先打开脚本。", "warning", 5000)
            return
        if self._source_document(session):
            self.banner.show_message("请先打开或新建动作脚本。", "warning", 5000)
            return
        if self.context.playback.running or self.context.recording.running:
            self.banner.show_message("请先停止运行或结束现有录制。", "warning", 5000)
            return
        row = self._current_source_row()
        insert_at = len(session.actions) if row < 0 else row

        def done(steps: list[dict]) -> None:
            current = self._session()
            if current is not session:
                raise RuntimeError("录制期间切换了脚本，未修改当前脚本。")
            action = {"type": RECORDED_INPUT_TYPE, RECORDED_INPUT_STEPS_KEY: steps, "delay_ms": 0}
            session.add_action(action, index=insert_at)
            self._refresh_editor()

        self._record_into_action(done)

    def _record_into_action(self, on_recorded) -> bool:
        if self.context.recording.running or self.context.playback.running:
            return False
        return self.context.start_recording(
            str(self.record_mode_combo.currentData() or "auto"), insert=True,
            from_ui=True, on_recorded=on_recorded, log_label="已插入录制动作",
        )

    def _modules_changed(self) -> None:
        self.editor.set_module_objects(self.context.module_objects)
        self._show_session(self._session())

    def capture_key_search(self) -> None:
        from macroflow.input.input_guard import InputCapturer
        if self._input_capturer is not None:
            self._cancel_search_capture()
            return
        self._input_capturer = InputCapturer(
            self._capture_bridge.captured.emit, self._capture_bridge.cancelled.emit)
        if not self._input_capturer.start():
            self._cancel_search_capture()
            self.banner.show_message("无法启动按键捕获。", "error", 5000)
            return
        self.key_capture_button.setText("请按键 · Esc 取消")

    def _cancel_search_capture(self) -> None:
        capturer = self._input_capturer
        self._input_capturer = None
        if capturer is not None:
            capturer.stop()
        self.key_capture_button.setText("捕获键鼠")

    def _apply_captured_search_input(self, kind: str, value) -> None:
        from ..hotkeys import vk_to_key_name
        self._cancel_search_capture()
        self._key_query_kind = kind
        self._last_key_query = vk_to_key_name(int(value)) if kind == "key" else str(value)
        self.action_search.setText(self._last_key_query)
        self._filter_changed(self._last_key_query)
        self._select_key_matches()

    def _filter_changed(self, query: str) -> None:
        if query != self._last_key_query:
            self._key_query_kind = ""
        self.proxy.set_text(query)
        self.proxy.set_input_filter(self._key_query_kind, str(self.key_state_combo.currentData() or "all"))

    def _select_key_matches(self) -> None:
        session = self._session()
        if session is None:
            return
        query, state = self.action_search.text(), str(self.key_state_combo.currentData() or "all")
        selection = self.editor.view.selectionModel()
        selection.clearSelection()
        first = None
        count = 0
        for row, action in enumerate(session.actions):
            if not key_action_matches(action, query, state, query_kind=self._key_query_kind):
                continue
            index = self.proxy.mapFromSource(self.editor.model.index(row, 0))
            if index.isValid():
                selection.select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
                first = index if first is None else first
                count += 1
        self.key_match_label.setText(f"匹配输入：{count}")
        if first is not None:
            self.editor.view.scrollTo(first)

    def set_matching_delays(self) -> None:
        session = self._session()
        query = self.action_search.text().strip()
        if session is None or not query:
            self.banner.show_message("先输入或捕获要匹配的按键。", "warning", 5000)
            return
        state = str(self.key_state_combo.currentData() or "all")
        if not any(key_action_matches(action, query, state, query_kind=self._key_query_kind) for action in session.actions):
            self.banner.show_message("没有匹配的输入动作。", "warning", 5000)
            return
        delay, ok = ask_integer(self, "设置匹配延迟", "延迟（毫秒）", 0, 0, 2147483647)
        if not ok:
            return
        session.checkpoint()
        changed = set_matching_key_action_delays(session.actions, query, state, delay, query_kind=self._key_query_kind)
        self._refresh_editor()
        self._select_key_matches()
        self.banner.show_message(f"已修改 {len(changed)} 个动作的延迟。", "success", 5000)
