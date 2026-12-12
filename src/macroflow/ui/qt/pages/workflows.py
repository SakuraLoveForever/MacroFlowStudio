"""Workflow authoring page: step table, native step editor and segmented runs."""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter
import json
import os
from pathlib import Path
import time

from PySide6.QtCore import (QEasingCurve, QEvent, QItemSelectionModel, QModelIndex, QPointF, QRectF,
                            QSequentialAnimationGroup, QTimer, Qt, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QScrollArea,
    QSizePolicy,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.ui.app.constants import SCRIPT_CATEGORY_LABELS
from macroflow.core.bundles import export_bundle, import_bundle
from macroflow.core.models import (
    DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS,
    Workflow,
    ensure_action_ids,
    ensure_workflow_step_ids,
)
from macroflow.services.plugin_settings import PLUGIN_KEYS
from macroflow.services.workflow import (
    PLUGIN_LABELS,
    adventure_cleanup_blocker,
    missing_script_rows,
    save_workflow_copy,
    workflow_step_label,
)
from macroflow.services.session import WorkflowSession
from macroflow.workflow_code import copy_workflow_source, render_workflow_source, save_workflow_source
from macroflow.workflow_preview import load_workflow_preview
from ..document_files import open_document_in_notepad, open_file_in_notepad
from ..controls import CHECK_ACCENT, PageCheckBox
from ..widgets.input import InputField
from ..models import WorkflowTableModel, WorkflowSectionProxy
from ..script_picker import MAINLINE_TYPE, chapter_choices, script_chapter
from ..theme import CONTROL_HEIGHT, PALETTE, tabler_icon
from ..workflow_run_state import WorkflowRunState
from ..widgets.table import SelectionTableView, TableItemDelegate
from ..widgets.reorder_table import ReorderSelectionTableView, reorder_rows
from ..widgets.row_run import RowRunDelegate
from ..widgets.flow import FlowLayout
from ..widgets.common import PageHeader, ResponsiveRow, migrated_button
from ..widgets.dialog import confirm_delete, exec_editor, fit_dialog
from ..widgets import (
    Card,
    danger_button,
    ghost_button,
    primary_button,
    standard_button,
)
from ..widgets.numeric import ask_integer, numeric_field
from ..action_editor import ACCOUNT_ALIAS_ROLE, ssjj_account_choices
from ..workflow_editor import (
    WorkflowStepDialog,
    build_global_action,
    build_module_action,
    new_account_login_step,
    new_plugin_step,
    new_script_step,
)


PYTHON_WORKFLOW_TEMPLATE = b'''from macroflow.workflow_code import action, workflow


def build_workflow():
    return workflow(action("delay", ms=1000))
'''


def step_module_key(step: dict) -> str:
    """Module object referenced by a module or global_module step."""
    config = step.get("config") if isinstance(step.get("config"), dict) else {}
    return str(config.get("module_key") or config.get("template") or "").strip()


def _workflow_button(text, callback=None, *, icon=None, primary=False):
    return migrated_button(text, callback, icon=icon, primary=primary)


class WorkflowItemDelegate(TableItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.font = self.parent().font()
        option.fontMetrics = QFontMetrics(option.font)

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.MouseButtonPress and index.data(Qt.CheckStateRole) is not None:
            # Selection belongs to the table. Qt still toggles its checkbox on release.
            return False
        return super().editorEvent(event, model, option, index)


class WorkflowTabs(QTabBar):
    """Native tab routing with the workflow's compact selected-tab marker."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._marker = self._marker_target = QRectF()
        self._marker_animation = QSequentialAnimationGroup(self)
        self._marker_phases = []
        for duration, first, second in ((200, (0.9, 0.1), (1.0, 0.2)),
                                        (400, (0.1, 0.9), (0.2, 1.0))):
            phase = QVariantAnimation(self)
            phase.setDuration(duration)
            curve = QEasingCurve(QEasingCurve.BezierSpline)
            curve.addCubicBezierSegment(QPointF(*first), QPointF(*second), QPointF(1, 1))
            phase.setEasingCurve(curve)
            phase.valueChanged.connect(self._set_marker)
            self._marker_animation.addAnimation(phase)
            self._marker_phases.append(phase)
        self.currentChanged.connect(self._animate_marker)

    def _motion_reduced(self):
        app = QApplication.instance()
        return app is not None and bool(app.property('ui_reduce_motion'))

    def _marker_rect(self, index):
        tab = self.tabRect(index)
        return QRectF(tab.left() + (tab.width() - 16) // 2, self.height() - 3, 16, 3)

    def _set_marker(self, rect):
        if self._motion_reduced():
            self._marker_animation.stop()
            rect = self._marker_target
        self._marker = QRectF(rect)
        self.update()

    def _animate_marker(self, index):
        target = self._marker_rect(index)
        if target == self._marker_target:
            return
        self._marker_animation.stop()
        self._marker_target = target
        if self._marker.isNull() or not self.isVisible() or self._motion_reduced():
            self._set_marker(target)
            return
        middle = self._marker.united(target)
        for phase, start, end in zip(self._marker_phases, (self._marker, middle), (middle, target)):
            phase.setStartValue(QRectF(start))
            phase.setEndValue(QRectF(end))
        self._marker_animation.start()

    def _settle_marker(self):
        self._marker_animation.stop()
        if self.currentIndex() >= 0:
            self._marker_target = self._marker_rect(self.currentIndex())
            self._set_marker(self._marker_target)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._settle_marker()

    def showEvent(self, event):
        super().showEvent(event)
        self._settle_marker()

    def hideEvent(self, event):
        self._settle_marker()
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        index = self.currentIndex()
        if index < 0:
            return
        marker = self._marker
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(CHECK_ACCENT))
        painter.drawRoundedRect(marker, 1.5, 1.5)


class WorkflowBatchDialog(QDialog):
    """Bulk edit of the per-step count/wait fields; unchecked fields stay as-is."""

    def __init__(self, step: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("统一设置工作流参数")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("只勾选需要统一的参数，未勾选项保持每行原值。"))

        self.repeats_check = QCheckBox("执行次数")
        self.repeats_spin = QSpinBox()
        self.repeats_spin.setRange(0, 999999)
        self.repeats_spin.setValue(int(step.get("repeats", 1) or 0))
        layout.addLayout(self._row(self.repeats_check, self.repeats_spin, "次"))

        self.before_check = QCheckBox("开始前等待")
        if step.get("kind") == "plugin":
            self.before_check.setEnabled(False)
            self.before_check.setToolTip("插件的检测延迟只能在插件页面修改。")
        self.before_spin = QSpinBox()
        self.before_spin.setRange(0, 86400000)
        self.before_spin.setSuffix(" ms")
        self.before_spin.setValue(int(step.get("before_ms", 0) or 0))
        layout.addLayout(self._row(self.before_check, self.before_spin, ""))

        self.interval_check = QCheckBox("重复间隔")
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(0, 86400000)
        self.interval_spin.setSuffix(" ms")
        self.interval_spin.setValue(
            int(step.get("repeat_interval_ms", DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS) or 0))
        layout.addLayout(self._row(self.interval_check, self.interval_spin, ""))

        self.unlimited_check = QCheckBox("不计次数（每次到达这一行都执行一次，不扣减）")
        layout.addWidget(self.unlimited_check)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(standard_button("取消", self.reject))
        buttons.addWidget(primary_button("应用", self.accept))
        layout.addLayout(buttons)
        fit_dialog(self, width=480)

    @staticmethod
    def _row(check: QCheckBox, spin: QSpinBox, unit: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addWidget(check)
        spin.setEnabled(False)
        check.toggled.connect(spin.setEnabled)
        row.addWidget(numeric_field(spin))
        row.addStretch(1)
        if unit:
            row.addWidget(QLabel(unit))
        return row

    def values(self) -> dict:
        result: dict = {}
        if self.repeats_check.isChecked():
            result["repeats"] = int(self.repeats_spin.value())
        if self.before_check.isChecked():
            result["before_ms"] = int(self.before_spin.value())
        if self.interval_check.isChecked():
            result["repeat_interval_ms"] = int(self.interval_spin.value())
        if self.unlimited_check.isChecked():
            result["unlimited"] = True
        return result


class WorkflowSettingsDialog(QDialog):
    def __init__(self, workflow: Workflow, settings: dict, run_options: dict,
                 segment_repeats: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("工作流设置")
        self.setProperty("compact_forms", True)
        self.foreground_names = list(workflow.foreground_minimize_processes)
        self.foreground_interval = workflow.foreground_minimize_interval_ms

        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setObjectName("DialogBody")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(0, 0, 6, 0)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        self.name_edit = InputField()
        self.name_edit.setText(workflow.name)
        self.name_edit.setPlaceholderText("工作流名称")
        form.addRow("名称", self.name_edit)
        # 分辨率统一在「设置 → 分辨率样式 → 执行时切换到 / 执行结束恢复」配置。
        self.segment_spin = QSpinBox()
        self.segment_spin.setRange(1, 9999)
        self.segment_spin.setSuffix(" 轮")
        self.segment_spin.setValue(segment_repeats)
        form.addRow("区间循环", numeric_field(self.segment_spin))

        self.test_check = PageCheckBox("测试模式（不扣次数）")
        self.globals_check = PageCheckBox("启用工作流全局检测")
        self.script_globals_check = PageCheckBox("启用脚本内全局检测")
        self.test_check.setChecked(run_options["test_mode"])
        self.globals_check.setChecked(run_options["include_global_modules"])
        self.script_globals_check.setChecked(run_options["include_script_globals"])
        for option in (self.test_check, self.globals_check, self.script_globals_check):
            form.addRow("", option)
        self.foreground_processes_button = _workflow_button("防遮挡进程", self._edit_foreground_processes)
        form.addRow("", self.foreground_processes_button)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(_workflow_button("取消", self.reject))
        buttons.addWidget(_workflow_button("应用", self.accept, primary=True))
        layout.addLayout(buttons)
        fit_dialog(self, scroll, width=408, height=min(360, parent.window().height() - 24))


    def _edit_foreground_processes(self) -> None:
        from ..process_names import ForegroundProcessesDialog

        dialog = ForegroundProcessesDialog(self, self.foreground_names, self.foreground_interval)
        if dialog.exec() == QDialog.Accepted:
            self.foreground_names = list(dialog.result_names)
            self.foreground_interval = int(dialog.result_interval)
        dialog.deleteLater()


class WorkflowsPage(QWidget):
    openScriptRequested = Signal(str)
    openLogRequested = Signal(str)
    runPresentationChanged = Signal()
    runAvailabilityChanged = Signal()
    nameChanged = Signal()
    roomSettingsRequested = Signal(str)

    def __init__(self, context, parent: QWidget | None = None, *, embedded: bool = False) -> None:
        super().__init__(parent)
        self.context = context
        self.embedded = embedded
        # 取不到就别自己造：context.new_workflow() 在这一行就发 workflowChanged，
        # 信号会同步调 _sync_from_context()，而它要的 session、model
        # 全都还没建，整页构造在这里炸掉。等 __init__ 末尾拿到 session 再绑。
        self.session: WorkflowSession | None = context.workflow_session
        self._source_preview = None
        self._previewed_workflow = None
        self._run_options = dict(test_mode=not embedded, include_global_modules=True,
                                 include_script_globals=bool(context.settings.get("partial_script_globals", True)))
        self._segment_repeats = 1
        self._run_state = WorkflowRunState()
        self.can_run = self.can_pause = self.can_stop = self.run_paused = False
        self._cleanup_blocked = False
        self._cleanup_retry_at = 0.0
        self.queue_preflight_result: dict | None = None
        self._table_positions = {}
        self._restoring_selection = False
        layout = QVBoxLayout(self)
        horizontal_margin = 10 if embedded else 8
        vertical_margin = 6 if embedded else 8
        layout.setContentsMargins(horizontal_margin, vertical_margin, horizontal_margin, vertical_margin)
        layout.setSpacing(5)

        self.file_menu = QMenu(self)
        for title, callback in (
            ("新建工作流", self._new), ("打开", self._open_dialog),
            ("打开所在目录", self.open_folder),
            ("用记事本编辑", self.open_in_notepad),
        ):
            self.file_menu.addAction(title, callback)
        self.save_action = self.file_menu.addAction("保存", self._save)
        for title, callback in (
            ("另存为", self._save_as),
            ("复制工作流", self._duplicate_workflow),
            ("导入包", self.import_bundle), ("导出包", self.export_bundle),
        ):
            self.file_menu.addAction(title, callback)
        if not embedded:
            self.file_menu.addSeparator()
            self.file_menu.addAction("工作流库", self._show_library)
            files = standard_button("文件")
            files.setMenu(self.file_menu)
            self.run_card = self._build_run_card(files)
            layout.addWidget(self.run_card)
        self.banner = NoticeReporter(context)
        body = QWidget()
        body_scroll = QScrollArea()
        self.queue_scroll = body_scroll
        body_scroll.setWidgetResizable(True)
        body_scroll.setFrameShape(QFrame.NoFrame)
        body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(body_scroll, 1)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        # QScrollArea must receive a body which already owns its layout.
        body_scroll.setWidget(body)
        run_details = self._build_run_details()
        if embedded:
            run_details.setParent(body)
            run_details.hide()
        else:
            layout.addWidget(run_details)
        if not embedded:
            self.library_dialog = QDialog(self)
            self.library_dialog.setWindowTitle("工作流库")
            self.library_dialog.resize(420, 560)
            library_layout = QVBoxLayout(self.library_dialog)
            library_layout.addWidget(self._build_library())
            fit_dialog(self.library_dialog, width=480, height=560)
        self.steps_card = self._build_steps()
        self.global_section = self._build_globals()
        if embedded:
            layout.addWidget(self._build_queue_heading())
        layout.addWidget(self._build_sections(), 1)
        if embedded:
            layout.addWidget(self._build_queue_add_form())
        self.source_hint = self._run_label("Hint", body)
        layout.addWidget(self.source_hint)

        self.model = WorkflowTableModel(self.session, context.module_objects, self)
        self.model.stepEnabledChanged.connect(self._on_step_enabled_changed)
        self.steps_proxy = WorkflowSectionProxy(False, self)
        self.globals_proxy = WorkflowSectionProxy(True, self)
        self.steps_proxy.setSourceModel(self.model)
        self.globals_proxy.setSourceModel(self.model)
        self.view.setModel(self.steps_proxy)
        self.global_view.setModel(self.globals_proxy)
        self.global_view.selectionModel().selectionChanged.connect(self._sync_global_selection)
        for signal in (self.globals_proxy.modelReset, self.globals_proxy.rowsInserted,
                       self.globals_proxy.rowsRemoved, self.globals_proxy.layoutChanged):
            signal.connect(self._sync_global_selection)
        self._active_view = self.view
        # 顶部进度条已移除：进度与当前步骤在表格和状态栏里看即可。
        global_header = self.global_view.horizontalHeader()
        global_header.setStretchLastSection(False)
        global_header.setSectionResizeMode(QHeaderView.ResizeToContents)
        global_header.setSectionResizeMode(2, QHeaderView.Stretch)
        for column in (1, 3, 4, WorkflowTableModel.RUN_COLUMN,
                       WorkflowTableModel.TIMEOUT_COLUMN, WorkflowTableModel.STATUS_COLUMN):
            self.global_view.setColumnHidden(column, True)
        self.view.horizontalHeader().setStretchLastSection(False)
        self.view.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for column in (0, 1, 3, 4, 5):
            self.view.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        for column in (WorkflowTableModel.TIMEOUT_COLUMN, WorkflowTableModel.STATUS_COLUMN):
            self.view.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        RowRunDelegate(self.view, WorkflowTableModel.RUN_COLUMN, after=2,
                       can_run=self._can_run_step_row, run=self._run_step_row)
        self._run_timer = QTimer(self)
        self._run_timer.setInterval(120)
        self._run_timer.timeout.connect(self._sync_run_controls)
        self.view.selectionModel().selectionChanged.connect(self._sync_run_controls)
        self.view.selectionModel().selectionChanged.connect(self.runPresentationChanged)
        if not embedded:
            self.context.libraryChanged.connect(self._refresh_library)
        if embedded:
            self.context.libraryChanged.connect(self._refresh_queue_catalog)
        self.context.libraryChanged.connect(self._refresh_source_preview)
        self.context.modulesChanged.connect(self._modules_changed)
        self.context.playbackEvent.connect(self._on_playback)
        self.context.recordingEvent.connect(self._sync_run_controls)
        self.context.libraryRefreshChanged.connect(self._sync_run_controls)
        self.context.pythonWorkflowBuildChanged.connect(self._sync_run_controls)
        self.context.workflowChanged.connect(self._sync_from_context)
        session = self.session or self.context.new_workflow()
        self._bind_session(session, warn=False)
        for view in (self.view, self.global_view):
            view.horizontalScrollBar().rangeChanged.connect(self._update_table_heights)
            for signal in (view.selectionModel().selectionChanged, view.selectionModel().currentChanged,
                           view.verticalScrollBar().valueChanged, view.horizontalScrollBar().valueChanged):
                signal.connect(lambda *_args, target=view: self._remember_table_state(target))
        if embedded:
            self.queue_scroll.viewport().installEventFilter(self)

    @property
    def run_state(self) -> WorkflowRunState:
        return self._run_state


    def _progress_rows(self, limit: int) -> tuple[int | None, list[tuple[int, str, str]]]:
        selection = self.view.selectionModel()
        selected = selection.currentIndex()
        selected_rows = selection.selectedRows()
        if not selected.isValid() or not selection.isRowSelected(selected.row()):
            selected = selected_rows[0] if selected_rows else QModelIndex()
        source = self.steps_proxy.mapToSource(selected).row() if selected.isValid() else None
        running = self._run_state.source_index
        active = selected if selected.isValid() else (
            self.steps_proxy.mapFromSource(self.model.index(running, 0)) if running is not None else QModelIndex())
        last_start = max(self.steps_proxy.rowCount() - limit, 0)
        start = min(max(active.row() - limit // 2, 0), last_start)
        rows = []
        for row in range(start, min(start + limit, self.steps_proxy.rowCount())):
            proxy = self.steps_proxy.index(row, 2)
            rows.append((self.steps_proxy.mapToSource(proxy).row(), str(row + 1), str(proxy.data() or "")))
        return source, rows

    def _select_progress_step(self, source_row: int) -> None:
        self.section_pivot.setCurrentIndex(0)
        self._select_row(source_row)

    def _progress_step_id(self, source_row: int | None) -> str:
        step = self.model.step_at(source_row) if source_row is not None else None
        return (step or {}).get("step_id") or ""

    def _open_progress_log(self) -> None:
        selected, _ = self._progress_rows(0)
        state = self._run_state
        step_id = self._progress_step_id(selected)
        if state.phase == "failed" and (selected is None or step_id == state.step_id) and state.detail:
            message = state.detail
        else:
            message = state.step_messages.get(step_id, "")
        self.openLogRequested.emit(message)

    def _failed_step_index(self) -> QModelIndex:
        state = self._run_state
        if state.phase != "failed" or not state.step_id:
            return QModelIndex()
        row = state.source_index
        if self._progress_step_id(row) != state.step_id:
            row = next((index for index, step in enumerate(self.model.steps())
                        if step.get("step_id") == state.step_id), None)
            if row is None:
                return QModelIndex()
        return self.steps_proxy.mapFromSource(self.model.index(row, WorkflowTableModel.RUN_COLUMN))

    def _retry_failed_step(self) -> None:
        index = self._failed_step_index()
        if index.isValid():
            self._run_step_row(index)

    def _sync_from_context(self) -> None:
        session = self.context.workflow_session
        if session is not None and session is not self.session:
            self._bind_session(session, warn=False)
        elif session is not None:
            self._refresh_model()

    # ---- construction -------------------------------------------------
    def _build_queue_heading(self) -> QWidget:
        region = QWidget()
        layout = QVBoxLayout(region)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.queue_header = PageHeader("未命名工作流")
        self.queue_header.title_label.setTextFormat(Qt.PlainText)
        self.queue_file_button = _workflow_button("文件", icon=tabler_icon("folder"))
        self.queue_file_button.setMenu(self.file_menu)
        self.queue_header.add_action(self.queue_file_button)
        self.queue_save_button = _workflow_button("保存")
        self.queue_save_button.clicked.connect(self._save)
        self.queue_header.add_action(self.queue_save_button)
        self.queue_import_button = _workflow_button("导入队列", icon=tabler_icon("download"))
        menu = QMenu(self.queue_import_button)
        menu.addAction("打开原生工作流 (.py / .json)", self._queue_open_native)
        menu.addAction("导入 MacroFlow 包 (.zip)", self.import_bundle)
        menu.addSeparator()
        menu.addAction("ZeusTool .ls2 离线预检", self._queue_inspect_ls2)
        self.queue_import_button.setMenu(menu)
        self.queue_header.add_action(self.queue_import_button)
        layout.addWidget(self.queue_header)
        strip = QWidget()
        actions = FlowLayout(strip, spacing=8)
        self.queue_document_state = QLabel()
        self.queue_document_state.setTextFormat(Qt.PlainText)
        self.queue_document_state.setAccessibleName("工作流文档状态")
        actions.addWidget(self.queue_document_state)
        self.queue_clear_button = _workflow_button("清空列表", self._queue_clear)
        self.queue_clear_button.setObjectName("Danger")
        self.queue_edit_button = _workflow_button("编辑选中", self._edit, icon=tabler_icon("pencil"))
        self.settings_button = _workflow_button("全局选项", self._open_settings, icon=tabler_icon("settings"))
        for button in (self.settings_button, self.queue_edit_button, self.queue_clear_button):
            actions.addWidget(button)
        layout.addWidget(strip)
        return region

    def _build_queue_add_form(self) -> QWidget:
        card = Card("添加任务", margins=8)
        self.queue_add_card = card
        self._queue_autoroutes = {}
        self._queue_chapter_selection = None
        self._queue_stage_selection = None
        fields = QGridLayout()
        self.queue_fields = fields
        fields.setHorizontalSpacing(8)
        fields.setVerticalSpacing(4)
        self.queue_kind = QComboBox()
        for key, label in (("script", "脚本"), ("module", "模块"), ("plugin", "插件"), ("account_login", "账号直登")):
            self.queue_kind.addItem(label, key)
        self.queue_category = QComboBox()
        self.queue_category.addItem("全部脚本", "")
        for key, label in SCRIPT_CATEGORY_LABELS.items():
            self.queue_category.addItem(label, key)
        self.queue_category_label = QLabel("分类")
        self.queue_chapter = QComboBox()
        self.queue_chapter_label = QLabel("章节")
        self.queue_stage = QComboBox()
        self.queue_stage.setAccessibleName("关卡")
        self.queue_stage_label = QLabel("关卡")
        self.queue_repeats = QSpinBox()
        self.queue_repeats.setRange(1, 999999)
        self.queue_repeats.setValue(1)
        self.queue_field_items = []
        self._queue_field_columns = 5
        for column, (label, field) in enumerate(((QLabel("任务类型"), self.queue_kind),
                                                (self.queue_category_label, self.queue_category),
                                                (self.queue_chapter_label, self.queue_chapter),
                                                (self.queue_stage_label, self.queue_stage),
                                                (QLabel("次数"), self.queue_repeats))):
            field.setAccessibleName(label.text())
            label.setBuddy(field)
            field.setMinimumHeight(CONTROL_HEIGHT)
            if isinstance(field, QComboBox):
                field.setProperty('_layout_managed', True)
                field.setMinimumWidth(100)
                field.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            control = numeric_field(field) if isinstance(field, QSpinBox) else field
            self.queue_field_items.append((label, control))
            fields.addWidget(label, 0, column)
            fields.addWidget(control, 1, column)
        fields.setColumnStretch(1, 1)
        fields.setColumnStretch(2, 1)
        fields.setColumnStretch(3, 2)
        card.add(fields)
        self.queue_choice = QComboBox()
        self.queue_choice.setProperty('_layout_managed', True)
        self.queue_choice.setAccessibleName("执行内容")
        self.queue_choice.setMinimumWidth(0)
        self.queue_choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.queue_choice.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.queue_choice_label = QLabel("版本")
        self.queue_choice_label.setBuddy(self.queue_choice)
        self.queue_choice.setMinimumWidth(180)
        choice_field = QWidget()
        choice_field_layout = QHBoxLayout(choice_field)
        choice_field_layout.setContentsMargins(0, 0, 0, 0)
        choice_field_layout.addWidget(self.queue_choice)
        choices = ResponsiveRow(choice_field)
        self.queue_config_button = _workflow_button("设置并加入", self._queue_configure)
        self.queue_config_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        choices.actions.addWidget(self.queue_config_button)
        self.queue_add_button = _workflow_button("加入", self._queue_add, icon=tabler_icon("plus"), primary=True)
        self.queue_add_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        choices.actions.addWidget(self.queue_add_button)
        row_height = max(CONTROL_HEIGHT, self.queue_choice.sizeHint().height(),
                         self.queue_config_button.sizeHint().height(),
                         self.queue_add_button.sizeHint().height())
        for control in (self.queue_choice, self.queue_config_button, self.queue_add_button):
            control.setFixedHeight(row_height)
        choice_group = QWidget()
        choice_layout = QVBoxLayout(choice_group)
        choice_layout.setContentsMargins(0, 0, 0, 0)
        choice_layout.setSpacing(4)
        choice_layout.addWidget(self.queue_choice_label)
        choice_layout.addWidget(choices)
        card.add(choice_group)
        self.queue_kind.currentIndexChanged.connect(self._refresh_queue_filters)
        self.queue_category.currentIndexChanged.connect(self._refresh_queue_filters)
        self.queue_chapter.currentIndexChanged.connect(self._refresh_queue_stages)
        self.queue_stage.currentIndexChanged.connect(self._refresh_queue_choices)
        self.queue_choice.currentIndexChanged.connect(self._sync_queue_controls)
        self._refresh_queue_catalog()
        return card

    def _refresh_queue_catalog(self, *_args) -> None:
        self._queue_autoroutes = {f"{stage.chapter}/{stage.name}": stage
                                  for stage in self.context.autoroute_catalog}
        category = self.queue_category.findData("autoroute")
        blocked = self.queue_category.blockSignals(True)
        if self._queue_autoroutes and category < 0:
            self.queue_category.addItem("自动跑图", "autoroute")
        elif not self._queue_autoroutes and category >= 0:
            self.queue_category.removeItem(category)
        self.queue_category.blockSignals(blocked)
        self._refresh_queue_filters()

    def _refresh_queue_filters(self, *_args) -> None:
        category = self.queue_category.currentData()
        chapters = []
        if self.queue_kind.currentData() == "script":
            if category == MAINLINE_TYPE:
                chapters = chapter_choices(self.context.library, MAINLINE_TYPE)
            elif category == "autoroute":
                chapters = list(dict.fromkeys(stage.chapter for stage in self._queue_autoroutes.values()))
        if self.queue_chapter.currentData() is not None:
            self._queue_chapter_selection = self.queue_chapter.currentData()
        selected = self._queue_chapter_selection
        blocked = self.queue_chapter.blockSignals(True)
        self.queue_chapter.clear()
        self.queue_chapter.setPlaceholderText("无章节")
        if chapters:
            self.queue_chapter.addItem("全部章节", "")
        for chapter in chapters:
            self.queue_chapter.addItem(chapter, chapter)
        self.queue_chapter.setCurrentIndex(max(0, self.queue_chapter.findData(selected)) if chapters else -1)
        if chapters:
            self._queue_chapter_selection = self.queue_chapter.currentData()
        self.queue_chapter.blockSignals(blocked)
        self._refresh_queue_stages()

    def _refresh_queue_stages(self, *_args) -> None:
        chapter = self.queue_chapter.currentData()
        if self.queue_stage.currentData() is not None:
            self._queue_stage_selection = self.queue_stage.currentData()
        selected = self._queue_stage_selection
        blocked = self.queue_stage.blockSignals(True)
        self.queue_stage.clear()
        self.queue_stage.setPlaceholderText("无关卡")
        if self.queue_kind.currentData() == "script" and self.queue_category.currentData() == "autoroute":
            for key, stage in self._queue_autoroutes.items():
                if not chapter or stage.chapter == chapter:
                    self.queue_stage.addItem(stage.name, key)
        self.queue_stage.setCurrentIndex(max(0, self.queue_stage.findData(selected))
                                         if self.queue_stage.count() else -1)
        if self.queue_stage.count():
            self._queue_stage_selection = self.queue_stage.currentData()
        self.queue_stage.blockSignals(blocked)
        self._refresh_queue_choices()

    def _refresh_queue_choices(self, *_args) -> None:
        selected = self.queue_choice.currentData()
        kind = self.queue_kind.currentData()
        self.queue_choice.blockSignals(True)
        self.queue_choice.clear()
        if kind == "script":
            category = self.queue_category.currentData()
            chapter = self.queue_chapter.currentData() if category == MAINLINE_TYPE else ""
            stage = self._queue_autoroutes.get(self.queue_stage.currentData())
            items = self.context.library
            if category == "autoroute":
                items = stage.native_choices if stage is not None else ()
            for item in items:
                if (item.kind == "script" and (not category or category == "autoroute" or item.category == category)
                        and (not chapter or script_chapter(item.name) == chapter)):
                    self.queue_choice.addItem(item.name or Path(str(item.path)).stem, str(item.path))
            for label, path in self._insertable_script_plugins():
                if not category and self.queue_choice.findData(path) < 0:
                    self.queue_choice.addItem(label, path)
        elif kind == "module":
            for key, obj in self.context.module_objects.items():
                if (obj.get("module_kind") == "action" and obj.get("enabled", True)
                        and obj.get("category") not in ("workflow_global", "script_global")):
                    self.queue_choice.addItem(str(obj.get("name") or key), key)
        elif kind == "account_login":
            for account_id, label, alias in ssjj_account_choices():
                self.queue_choice.addItem(label, account_id)
                self.queue_choice.setItemData(self.queue_choice.count() - 1, alias, ACCOUNT_ALIAS_ROLE)
        else:
            for key in PLUGIN_KEYS:
                self.queue_choice.addItem(PLUGIN_LABELS.get(key, key), key)
        index = self.queue_choice.findData(selected)
        self.queue_choice.setCurrentIndex(max(0, index) if self.queue_choice.count() else -1)
        autoroute = kind == "script" and self.queue_category.currentData() == "autoroute"
        self.queue_choice.setPlaceholderText("此关卡没有脚本版本" if autoroute else "此分类没有可用任务")
        self.queue_choice_label.setText(
            "版本" if autoroute else {"script": "脚本", "module": "模块", "plugin": "插件", "account_login": "账号"}[kind]
        )
        self.queue_choice.blockSignals(False)
        # The form is created before the model and run timer.
        if hasattr(self, "model"):
            self._sync_queue_controls()

    def _queue_step(self) -> dict | None:
        key = self.queue_choice.currentData()
        kind = self.queue_kind.currentData()
        if key is None or (kind != "account_login" and not key):
            return None
        if kind == "script":
            step = new_script_step(str(key))
        elif kind == "plugin":
            step = new_plugin_step(str(key))
        elif kind == "account_login":
            alias = str(self.queue_choice.currentData(ACCOUNT_ALIAS_ROLE) or "")
            step = new_account_login_step(str(key), account_alias=alias)
        else:
            step = {"kind": "module", "action": build_module_action(
                str(key), self.context.module_objects[str(key)], self.context.module_objects)}
        step["repeats"] = self.queue_repeats.value()
        return step

    def _queue_add(self) -> None:
        if self.session is None or self.session.is_python_source or not self._can_edit():
            return
        try:
            step = self._queue_step()
        except ValueError as exc:
            self.banner.show_message(f"添加失败：{exc}", "error", 6000)
            return
        if step is not None:
            self._insert_step(step, self._next_insert_index())

    def _queue_configure(self) -> None:
        if self.session is None or self.session.is_python_source or not self._can_edit():
            return
        if self.queue_kind.currentData() == "plugin":
            plugin = str(self.queue_choice.currentData() or "")
            if plugin:
                self.roomSettingsRequested.emit(plugin)
            return
        try:
            step = self._queue_step()
        except ValueError as exc:
            self.banner.show_message(f"步骤设置失败：{exc}", "error", 6000)
            return
        if step is None:
            return
        session = self.session
        dialog = WorkflowStepDialog(step, module_objects=self.context.module_objects,
                                    scripts=self._script_paths(), parent=self)
        if exec_editor(dialog, self) == QDialog.Accepted and self._can_edit() and session is self.session:
            self._insert_step(dialog.step(), self._next_insert_index())

    def _queue_clear(self) -> None:
        session = self.session
        if session is None or session.is_python_source or not self._can_edit() or not session.steps:
            return
        if not confirm_delete(self, "清空列表", f"清空当前工作流的全部 {len(session.steps)} 项？可撤销。"):
            return
        if session is self.session and self._can_edit():
            session.remove_indices(list(range(len(session.steps))))
            self._refresh_model()

    def _queue_open_native(self) -> bool:
        return self._open_dialog()

    def _queue_inspect_ls2(self) -> None:
        if not self._can_edit():
            return
        path, _ = QFileDialog.getOpenFileName(self, "ZeusTool .ls2 离线预检", "", "ZeusTool 队列 (*.ls2)")
        if not path:
            return
        from macroflow.execution.zeustool_queue import inspect_zeustool_queue

        try:
            report = inspect_zeustool_queue(Path(path))
        except (OSError, ValueError) as exc:
            self.queue_preflight_result = None
            self.banner.show_message(f"离线预检失败：{exc}", "error", 7000)
            return
        self.queue_preflight_result = report
        dialog = QDialog(self)
        dialog.setWindowTitle("ZeusTool 队列 · 离线预检")
        layout = QVBoxLayout(dialog)
        hint = QLabel(f"已检查 {report['row_count']} 项。原始 .ls2 保持原样；仅查看解析结果，不加入运行队列。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        labels = {"exact_adventure": "精确匹配冒险", "known_rift": "已识别裂隙",
                  "source_only": "仅原始记录", "unresolved": "待核对"}
        summary = QLabel("；".join(f"{labels.get(key, key)}：{value}" for key, value in report["summary"].items()))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        result = QPlainTextEdit()
        result.setReadOnly(True)
        result.setPlainText(json.dumps(report, ensure_ascii=False, indent=2))
        layout.addWidget(result)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("关闭")
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        fit_dialog(dialog, width=620, height=380)
        dialog.exec()
        dialog.deleteLater()

    def _sync_queue_controls(self, *_args) -> None:
        session = self.session
        editable = session is not None and not session.is_python_source and self._can_edit()
        self.queue_import_button.setEnabled(self._can_edit())
        clearable = editable and bool(session.steps)
        self.queue_clear_button.setEnabled(clearable)
        self.queue_clear_action.setEnabled(clearable)
        self.queue_save_button.setEnabled(editable)
        self.queue_settings_action.setEnabled(editable)
        self.queue_edit_button.setEnabled(editable and self._selected_row() is not None)
        for field in (self.queue_kind, self.queue_repeats):
            field.setEnabled(editable)
        self.queue_category.setEnabled(editable and self.queue_kind.currentData() == "script")
        self.queue_chapter.setEnabled(editable and bool(self.queue_chapter.count()))
        self.queue_stage.setEnabled(editable and bool(self.queue_stage.count()))
        self.queue_choice.setEnabled(editable and bool(self.queue_choice.count()))
        has_choice = self.queue_choice.currentData() is not None
        self.queue_add_button.setEnabled(editable and has_choice)
        self.queue_config_button.setEnabled(editable and has_choice)
        plugin = self.queue_kind.currentData() == "plugin"
        room = plugin and self.queue_choice.currentData() in ("adventure_rooms", "ssjj_rift")
        self.queue_config_button.setText("房间设置" if room
                                         else "插件设置" if plugin else "设置并加入")

    def _build_run_card(self, files: QWidget) -> QWidget:
        card = QWidget()
        row = FlowLayout(card, spacing=5)
        self.run_button = primary_button("运行", self._run_all)
        self.run_from_button = standard_button("从选中行运行", self._run_from)
        self.pause_button = standard_button("暂停", self.context.toggle_pause)
        self.stop_button = danger_button("停止 F12", self.context.stop)
        for button in (files, self.run_button, self.run_from_button, self.pause_button, self.stop_button):
            row.addWidget(button)
        self.run_badge = QLabel(card)
        self.run_badge.setTextFormat(Qt.PlainText)
        row.addWidget(self.run_badge)
        return card

    def _build_run_details(self) -> QWidget:
        details = QWidget()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        if self.embedded:
            self.run_badge = QLabel(details)
            self.run_badge.setTextFormat(Qt.PlainText)
            layout.addWidget(self.run_badge)
        self.run_position = self._run_label("BindingTitle", details)
        self.status_label = self._run_label("", details)
        self.run_hint = self._run_label("Hint", details)
        for label in (self.run_position, self.status_label, self.run_hint):
            layout.addWidget(label)
        self.run_details = details
        return details

    @staticmethod
    def _run_label(name: str, parent: QWidget) -> QLabel:
        label = QLabel(parent)
        label.setObjectName(name)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        policy = QSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        label.setSizePolicy(policy)
        return label

    def _build_sections(self) -> Card:
        panel = Card(margins=0)
        panel.setObjectName('StudioTablePanel')
        actions = FlowLayout(spacing=8) if self.embedded else QHBoxLayout()
        self.section_pivot = WorkflowTabs(panel)
        self.section_pivot.setObjectName("WorkflowSections")
        self.section_pivot.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Minimum)
        self.section_pivot.setExpanding(False)
        self.section_pivot.setDrawBase(False)
        self.section_pivot.setUsesScrollButtons(False)
        self.section_pivot.setElideMode(Qt.ElideNone)
        for title in ("步骤", "全局模块"):
            self.section_pivot.addTab(title)
        actions.addWidget(self.section_pivot)
        if not self.embedded:
            actions.addStretch(1)
        self.dirty_label = QLabel("未保存")
        self.dirty_label.setObjectName("Muted")
        if not self.embedded:
            actions.addWidget(self.dirty_label)
            self.settings_button = _workflow_button("全局选项", self._open_settings, icon=tabler_icon("settings"))
            actions.addWidget(self.settings_button)
        else:
            self.dirty_label.hide()
        self.step_controls = QWidget()
        self.step_controls.setLayout(self.steps_toolbar)
        if self.embedded:
            # Embedded queues already expose add and edit beside their real form/table.
            for index in (0, 1):
                self.steps_toolbar.itemAt(index).widget().hide()
        actions.addWidget(self.step_controls)
        self.sections = QStackedWidget()
        pages = {"steps": self.steps_card, "globals": self.global_section}
        for page in pages.values():
            self.sections.addWidget(page)
        self.sections.currentChanged.connect(
            lambda index: self.step_controls.setVisible(index == 0))
        self.section_pivot.currentChanged.connect(self._section_changed)
        self.section_pivot.setCurrentIndex(0)
        panel.add(actions)
        panel.add(self.sections, 1)
        return panel

    def _section_changed(self, index: int) -> None:
        route = ("steps", "globals")[index]
        page = self.steps_card if route == "steps" else self.global_section
        if self.sections.currentWidget() is not page:
            self.sections.setCurrentWidget(page)

    def _build_library(self) -> QWidget:
        card = Card("工作流库", "双击打开；打开前会提示保存未提交的修改。")
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索工作流")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter_library)
        card.add(self.search_edit)
        self.library_category = QComboBox()
        self.library_category.addItem("全部", "")
        for key, label in SCRIPT_CATEGORY_LABELS.items():
            self.library_category.addItem(label, key)
        self.library_category.currentIndexChanged.connect(self._filter_library)
        card.add(self.library_category)
        self.library_list = QListWidget()
        self.library_list.itemDoubleClicked.connect(lambda _item: self._open_selected())
        card.add(self.library_list, 1)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(standard_button("打开", self._open_selected))
        row.addWidget(ghost_button("刷新", self._refresh_library))
        row.addStretch(1)
        card.body_layout.addLayout(row)
        self._refresh_library()
        return card

    @staticmethod
    def _style_editor_table(view: SelectionTableView, name: str) -> None:
        view.setAccessibleName(name)
        view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        view.setItemDelegate(WorkflowItemDelegate(view))
        view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        view.setAlternatingRowColors(False)
        view.setWordWrap(False)
        view.verticalHeader().hide()
        view.verticalHeader().setMinimumSectionSize(24)
        view.horizontalHeader().setResizeContentsPrecision(24)
        view.setStyleSheet("""
            QTableView { border-radius: 8px; }
            QTableView::item { padding: 0px 12px; }
            QTableView::item:selected { background: transparent; }
            QTableView::indicator { width: 19px; height: 19px; }
            QHeaderView::section:horizontal { border-left: none; border-right: none; height: 23px; }
        """)

    def _build_steps(self) -> QWidget:
        steps = QWidget()
        layout = QVBoxLayout(steps)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.view = ReorderSelectionTableView()
        self._style_editor_table(self.view, "工作流步骤")
        self.view.rowsDropped.connect(self._drop_rows)
        self.view.doubleClicked.connect(self._step_double_clicked)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._step_context_menu)
        self.steps_toolbar = self._step_toolbar()
        layout.addWidget(self.view, 1)
        return steps

    def _build_globals(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.global_view = SelectionTableView()
        self._style_editor_table(self.global_view, "工作流全局模块")
        self.global_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.global_view.doubleClicked.connect(
            lambda index: self._global_action(self._step_double_clicked, index))
        self.global_view.setDragEnabled(False)
        self.global_view.setAcceptDrops(False)
        toolbar = FlowLayout(spacing=6)
        toolbar.addWidget(_workflow_button(
            "添加全局模块", lambda: self._global_action(
                lambda: self._choose_modules(global_modules=True)), icon=tabler_icon("plus")))
        self.global_select_button = _workflow_button("全选", self._toggle_global_selection)
        self.global_select_button.setEnabled(False)
        toolbar.addWidget(self.global_select_button)
        for label, callback, icon in (
            ("编辑", self._edit, tabler_icon("pencil")), ("启用 / 停用", self._toggle_steps, None),
            ("删除", self._delete, None),
        ):
            toolbar.addWidget(_workflow_button(
                label, lambda _checked=False, fn=callback: self._global_action(fn), icon=icon))
        layout.addLayout(toolbar)
        layout.addWidget(self.global_view, 1)
        self.globals_toolbar = toolbar
        return page

    def _sync_global_selection(self, *_args) -> None:
        count = self.globals_proxy.rowCount()
        selected = len(self.global_view.selectionModel().selectedRows())
        text = "取消全选" if count and selected == count else "全选"
        self.global_select_button.setText(text)
        self.global_select_button.setAccessibleName(text)
        self.global_select_button.setEnabled(
            count > 0 and self.session is not None and not self.session.is_python_source and self._can_edit())

    def _toggle_global_selection(self) -> None:
        count = self.globals_proxy.rowCount()
        selected = len(self.global_view.selectionModel().selectedRows())
        if count and selected == count:
            self.global_view.clearSelection()
        else:
            self.global_view.selectAll()

    def _global_action(self, callback, *args):
        self._active_view = self.global_view
        try:
            return callback(*args)
        finally:
            self._active_view = self.view


    def _show_library(self) -> None:
        self.library_dialog.show()
        self.library_dialog.raise_()
        self.library_dialog.activateWindow()

    # ---- session ------------------------------------------------------
    def _bind_session(self, session: WorkflowSession, *, warn: bool = True) -> None:
        if session is not self.session:
            self._table_positions.clear()
            self._run_state = WorkflowRunState()
            self._source_preview = None
        self.session = session
        if session.is_python_source and self._source_preview is None:
            self._read_source_preview(session)
        self._refresh_model()
        self._render_run_state()
        if warn and not session.is_python_source:
            self.banner.show_message("已打开工作流。记得保存修改。", "info", 3500)

    def _refresh_source_controls(self) -> None:
        session = self.session
        python_source = session.is_python_source
        self.source_hint.setVisible(python_source)
        self.save_action.setEnabled(not python_source)
        if not self.embedded:
            self.run_from_button.setVisible(not python_source)
        if python_source:
            _, note = self._displayed_source()
            hint = "只读预览 · 从「文件」菜单编辑 脚本源码"
            self.source_hint.setText(f"{hint}。{note}" if note else hint)

    def _update_header(self) -> None:
        steps = self.model.steps() if self.session.is_python_source is True else self.session.steps
        globals_count = sum(step.get('kind') == 'global_module' for step in steps)
        steps_count = len(steps) - globals_count
        self.section_pivot.setTabText(0, f"步骤 ({steps_count})")
        self.section_pivot.setTabText(1, f"全局模块 ({globals_count})")
        self.dirty_label.setVisible(self.session.dirty and not self.embedded)
        if self.embedded:
            self.queue_header.set_title(self.session.workflow.name)
            source = self.session.is_python_source
            state = "Python 源码 · 静态只读预览" if source else (
                "原生队列 · 未保存" if self.session.dirty or self.session.path is None else "原生队列 · 已保存")
            self.queue_document_state.setText(state)
            self.queue_header.set_subtitle("")
            self.queue_header.title_label.setToolTip(str(self.session.path or self.session.workflow.name))
        self._update_table_heights()
        self.runPresentationChanged.emit()

    def _update_table_heights(self, *_args) -> None:
        row_height = max(27 if self.width() < 600 else 29, self.view.fontMetrics().height() + 6)
        for view, proxy in ((self.view, self.steps_proxy), (self.global_view, self.globals_proxy)):
            view.verticalHeader().setDefaultSectionSize(row_height)
            count = proxy.rowCount()
            visible_rows = 1 if self.width() < 600 else 4
            height = view.horizontalHeader().sizeHint().height() + min(max(count, 1), visible_rows) * row_height
            bar = view.horizontalScrollBar()
            if view.horizontalScrollBarPolicy() != Qt.ScrollBarAlwaysOff and bar.maximum() > 0:
                height += bar.sizeHint().height()
            view.setMinimumHeight(height + view.frameWidth() * 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_table_heights()
        if self.embedded:
            self._reflow_queue()
        else:
            self.settings_button.setText('' if self.width() < 600 else '全局选项')
            if self.view.currentIndex().isValid():
                self.view.scrollTo(self.view.currentIndex(), QAbstractItemView.EnsureVisible)

    def event(self, event) -> bool:
        if (event.type() == QEvent.LayoutRequest and self.embedded
                and hasattr(self, "queue_field_items") and hasattr(self, "queue_settings_action")):
            self._reflow_queue()
        return super().event(event)

    def eventFilter(self, watched, event) -> bool:
        if self.embedded and watched is self.queue_scroll.viewport() and event.type() == QEvent.Resize:
            self._reflow_queue()
        return super().eventFilter(watched, event)

    def _reflow_queue(self) -> None:
        width = self.queue_scroll.viewport().width()
        compact = width < sum(control.sizeHint().width() for control in (
            self.queue_document_state, self.settings_button, self.queue_edit_button,
            self.queue_clear_button)) + 24
        self.settings_button.setVisible(not compact)
        self.queue_clear_button.setVisible(not compact)
        self.queue_settings_action.setVisible(compact)
        self.queue_clear_action.setVisible(compact)
        if hasattr(self, "step_undo_button"):
            narrow_steps = width < 840
            self.step_undo_button.setVisible(not narrow_steps)
            self.step_redo_button.setVisible(not narrow_steps)
            self.step_run_from_button.setVisible(not narrow_steps)
            self.step_undo_action.setVisible(narrow_steps)
            self.step_redo_action.setVisible(narrow_steps)
            self.step_run_from_action.setVisible(narrow_steps)
        header = self.view.horizontalHeader()
        order = (0, 1, 2, 3, 5, 6, 8, 4, 7) if header.length() > width else tuple(range(9))
        for visual, logical in enumerate(order):
            current = header.visualIndex(logical)
            if current != visual:
                header.moveSection(current, visual)
        self._reflow_queue_fields()

    def _reflow_queue_fields(self) -> None:
        width = self.queue_scroll.viewport().width() - sum(margins.left() + margins.right() for margins in (
            self.queue_scroll.widget().layout().contentsMargins(), self.queue_add_card.contentsMargins(),
            self.queue_add_card.body_layout.contentsMargins(), self.queue_fields.contentsMargins()))
        minimum = max(max(label.sizeHint().width(), control.minimumSizeHint().width(), control.minimumWidth())
                      for label, control in self.queue_field_items)
        spacing = self.queue_fields.horizontalSpacing()
        columns = max(1, min(5, (width + spacing) // (minimum + spacing)))
        if columns == self._queue_field_columns:
            return
        self._queue_field_columns = columns
        for column in range(5):
            self.queue_fields.setColumnStretch(column, 1 if column < columns else 0)
        for index, (label, control) in enumerate(self.queue_field_items):
            row, column = divmod(index, columns)
            self.queue_fields.addWidget(label, row * 2, column)
            self.queue_fields.addWidget(control, row * 2 + 1, column)

    def _remember_table_state(self, view) -> None:
        if self._restoring_selection:
            return
        proxy = view.model()
        selection = view.selectionModel()
        def identity(index):
            step = self.model.step_at(proxy.mapToSource(index).row()) if index.isValid() else None
            return (step or {}).get("step_id")
        top = view.rowAt(0)
        self._table_positions[view] = (
            [identity(index) for index in selection.selectedRows()],
            identity(selection.currentIndex()), identity(proxy.index(top, 0)),
            view.rowViewportPosition(top) if top >= 0 else 0,
            view.horizontalScrollBar().value(),
        )

    def _restore_table_state(self, view) -> None:
        saved = self._table_positions.get(view)
        if saved is None:
            return
        selected, current, top, offset, horizontal = saved
        proxy = view.model()
        selection = view.selectionModel()
        selection.clearSelection()
        selection.setCurrentIndex(QModelIndex(), QItemSelectionModel.NoUpdate)
        for row in range(proxy.rowCount()):
            index = proxy.index(row, 0)
            step = self.model.step_at(proxy.mapToSource(index).row())
            identity = (step or {}).get("step_id")
            if identity in selected:
                selection.select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
            if identity == current:
                selection.setCurrentIndex(index, QItemSelectionModel.NoUpdate)
            if identity == top:
                view.scrollTo(index, QAbstractItemView.PositionAtTop)
                bar = view.verticalScrollBar()
                bar.setValue(bar.value() - offset)
        view.horizontalScrollBar().setValue(horizontal)

    def _refresh_model(self) -> None:
        session = self.session
        self._restoring_selection = True
        try:
            if session.is_python_source:
                preview, _ = self._displayed_source()
                self.model.set_steps(preview.steps if preview is not None else [])
            else:
                self.model.set_session(session)
            for view in (self.view, self.global_view):
                self._restore_table_state(view)
        finally:
            self._restoring_selection = False
        self._refresh_source_controls()
        self.model.set_module_objects(self.context.module_objects)
        self._update_header()
        self._sync_run_controls()

    def _read_source_preview(self, session: WorkflowSession) -> None:
        self._source_preview = load_workflow_preview(
            session.path, self.context.module_objects, library=self.context.library)
        self._previewed_workflow = session.workflow

    def _displayed_source(self) -> tuple[Workflow | None, str]:
        if self.session.workflow is self._previewed_workflow:
            return self._source_preview
        return self.session.workflow, ""

    def _refresh_source_preview(self) -> None:
        session = self.session
        if session is not None and session.is_python_source and self._can_edit():
            self._read_source_preview(session)
            self._refresh_model()

    def _on_step_enabled_changed(self, _row: int) -> None:
        self.dirty_label.setVisible(self.session.dirty and not self.embedded)
        if self.embedded:
            self.queue_document_state.setText("原生队列 · 未保存")

    def _refresh_library(self, *_args) -> None:
        current = self.search_edit.text().strip().casefold()
        category = self.library_category.currentData() or ""
        self.library_list.clear()
        for item in self.context.library:
            if item.kind != "workflow":
                continue
            if category and (item.category or "level") != category:
                continue
            label = item.name or Path(str(item.path)).stem
            if current and current not in label.casefold() and current not in str(item.path).casefold():
                continue
            list_item = QListWidgetItem(label)
            list_item.setData(Qt.UserRole, str(item.path))
            self.library_list.addItem(list_item)

    def _filter_library(self, _text: str) -> None:
        self._refresh_library()

    def _modules_changed(self) -> None:
        self.model.set_module_objects(self.context.module_objects)
        if self.embedded:
            self._refresh_queue_choices()

    # ---- library actions ---------------------------------------------
    def _new(self) -> bool:
        if not self._can_edit() or not self.confirm_discard() or not self._can_edit():
            return False
        path, _ = QFileDialog.getSaveFileName(
            self, "新建工作流", str(storage.WORKFLOWS_DIR / "未命名工作流.json"),
            "工作流 (*.json)", options=QFileDialog.DontConfirmOverwrite,
        )
        if not path or not self._can_edit():
            return False
        target = Path(path if path.lower().endswith(".json") else f"{path}.json")
        try:
            if target.exists():
                raise FileExistsError(target)
            WorkflowSession.new(target.stem).save(target)
        except FileExistsError:
            self.banner.show_message(f"文件已存在，请选择另一个文件名：{target.name}", "warning", 6000)
            return False
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"新建工作流失败：{exc}", "error", 6000)
            return False
        self.context.refresh_library(workflow_path=target)
        try:
            self.context.open_workflow(target)
        except Exception as exc:
            self.banner.show_message(f"已保存 {target.name}，打开失败：{exc}", "warning", 6000)
            return False
        self.banner.show_message(f"已保存 {target.name}", "success", 4000)
        return True

    def _save_python_source(self, title: str, source: Path | None = None, *, convert: bool = False) -> bool:
        if source is not None:
            default = source.with_name(f"{source.stem} 副本.py")
        elif convert and self.session.path is not None:
            default = self.session.path.with_suffix(".py")
        else:
            name = self.session.workflow.name if convert else "未命名工作流"
            default = storage.WORKFLOWS_DIR / f"{storage.safe_name(name, 'workflow')}.py"
        path, _ = QFileDialog.getSaveFileName(
            self, title, str(default), "工作流 (*.py)", options=QFileDialog.DontConfirmOverwrite,
        )
        if not path or not self._can_edit():
            return False
        target = Path(path if path.lower().endswith(".py") else f"{path}.py")
        try:
            self.context._invalidate_library_refresh()
            if source is not None:
                copy_workflow_source(source, target)
            elif convert:
                content, metadata = render_workflow_source(self.session.workflow, target)
                save_workflow_source(target, content, metadata)
            else:
                save_workflow_source(target, PYTHON_WORKFLOW_TEMPLATE)
        except FileExistsError:
            self.banner.show_message(f"文件已存在，请选择另一个文件名：{target.name}", "warning", 6000)
            return False
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"{title}失败：{exc}", "error", 6000)
            return False
        self.context.refresh_library()
        try:
            session = self.context.open_workflow(target)
        except Exception as exc:
            self.banner.show_message(f"已保存 {target.name}，打开失败：{exc}", "warning", 6000)
            return False
        self._bind_session(session, warn=False)
        self.banner.show_message(f"已保存 {target.name}", "success", 4000)
        return True

    def _open_dialog(self) -> bool:
        if not self._can_edit():
            return False
        path, _ = QFileDialog.getOpenFileName(
            self, "打开工作流", str(storage.WORKFLOWS_DIR), "工作流 (*.py *.json)",
        )
        return bool(path) and self.open_path(path)

    def open_folder(self) -> None:
        session = self.session
        folder = session.path.parent if session is not None and session.path is not None else storage.WORKFLOWS_DIR
        try:
            os.startfile(str(folder))
        except OSError as exc:
            self.banner.show_message(f"无法打开工作流目录：{exc}", "error", 6000)

    def open_in_notepad(self) -> None:
        python_source = self.session is not None and self.session.is_python_source
        open_document_in_notepad(
            self.session, self.banner,
            document_name="工作流",
            reopen_hint=("在记事本中保存后，下次运行会读取最新内容。" if python_source else
                         "在记事本中保存后，请用「文件 → 打开」重新打开工作流以读取修改。"),
        )

    def _open_selected(self) -> None:
        item = self.library_list.currentItem()
        if item is None:
            return
        self.open_path(str(item.data(Qt.UserRole) or ""))

    def open_path(self, path: str | Path) -> bool:
        """Open a workflow and report whether the editor switched to it."""
        if not path or not self._can_edit():
            return False
        try:
            resolved = storage.resolve_path(path)
            if resolved.suffix.lower() == ".py":
                if not resolved.is_file():
                    raise FileNotFoundError(f"源码文件不存在：{resolved}")
            else:
                document = json.loads(resolved.read_text(encoding="utf-8"))
                if (not isinstance(document, dict) or not isinstance(document.get("steps"), list)
                        or any(not isinstance(step, dict) for step in document["steps"])):
                    raise ValueError("工作流 JSON 必须包含步骤数组。")
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"打开失败：{exc}", "error", 6000)
            return False
        if not self.confirm_discard() or not self._can_edit():
            return False
        try:
            session = self.context.open_workflow(path)
        except Exception as exc:
            self.banner.show_message(f"打开失败：{exc}", "error", 6000)
            return False
        self._bind_session(session)
        return True

    def restore(self, session: WorkflowSession) -> None:
        """Adopt a session restored from a watchdog snapshot.

        不弹横幅：提示语由 app.open_recovered_workflow 给。「有未保存修改」由
        context.restore_workflow 在登记时标脏，这里别再动 dirty，否则自动保存
        会把中断的那份写成草稿，抢在 --recover-workflow 前面。
        """
        self._bind_session(session, warn=False)

    def import_bundle(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        if not self._can_edit():
            self.banner.show_message("正在运行或录制，请先停止再导入。", "warning")
            return
        if self.session is not None and self.session.dirty and not self._save():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入脚本或工作流包", str(storage.BASE_DIR), "MacroFlow 导出包 (*.zip)")
        if not path or not self._can_edit():
            return
        if self.context.reject_script_reference_commit():
            return
        try:
            self.context._invalidate_library_refresh()
            kind, entry = import_bundle(Path(path))
            self.context.refresh_library()
            if kind == "workflow":
                self.context.open_workflow(entry)
            else:
                self.context.open_script(entry)
            self.banner.show_message("导入完成，可重新绑定本机窗口后执行。", "success", 6000)
            self.context.log(f"导入包：{path}；数据：{Path(entry).parent.parent}")
        except Exception as exc:
            self.banner.show_message(f"导入失败：{exc}", "error", 7000)

    def export_bundle(self) -> None:
        if self.context.reject_pending_script_save():
            return
        if not self._can_edit():
            self.banner.show_message("正在执行，请先停止再导出。", "warning")
            return
        if self.session.is_python_source:
            self.banner.show_message("工作流可通过「另存为」或「复制工作流」复制源码。导出包仅支持 JSON 工作流。",
                                     "info", 6000)
            return
        workflow = self.session.workflow
        target, _ = QFileDialog.getSaveFileName(
            self, "导出工作流包", str(storage.BASE_DIR / f"{workflow.name}.zip"),
            "MacroFlow 导出包 (*.zip)")
        if not target:
            return
        try:
            export_bundle(Path(target), workflow=workflow)
            self.banner.show_message("导出完成，已包含引用脚本、模块和图片。", "success", 6000)
            self.context.log(f"导出包：{target}")
        except Exception as exc:
            self.banner.show_message(f"导出失败：{exc}", "error", 7000)

    def confirm_discard(self) -> bool:
        if not self.session.dirty:
            return True
        answer = QMessageBox.question(
            self, "未保存的修改", "当前工作流有未保存修改，要先保存吗？",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        if answer == QMessageBox.Cancel:
            return False
        if answer == QMessageBox.Save:
            return self._save()
        return True

    def _save(self) -> bool:
        if self.session.is_python_source:
            self.banner.show_message("请在记事本或其他编辑器中保存 工作流。", "info", 4000)
            return False
        try:
            saved = self.context.save_workflow()
        except Exception as exc:
            self.banner.show_message(f"保存失败：{exc}", "error", 6000)
            return False
        self.banner.show_message(f"已保存 {saved.name}", "success", 4000)
        self._update_header()
        return True

    def _save_as(self) -> None:
        if self.session.is_python_source:
            self._save_python_source("另存为 工作流", self.session.path)
            return
        if self._can_edit():
            self._save_python_source("另存为 工作流", convert=True)

    # ---- workflow settings -------------------------------------------
    def _open_settings(self) -> None:
        session = self.session
        if session is None or session.is_python_source or not self._can_edit():
            return

        workflow = session.workflow
        dialog = WorkflowSettingsDialog(workflow, self.context.settings, self._run_options, self._segment_repeats, self)
        accepted = exec_editor(dialog, self) == QDialog.Accepted
        dialog.deleteLater()
        if not accepted or session is not self.session or workflow is not session.workflow or not self._can_edit():
            return

        name = dialog.name_edit.text()
        changes = {
            "name": (name.strip() or "未命名工作流") if name != workflow.name else name,
            "foreground_minimize_processes": dialog.foreground_names,
            "foreground_minimize_interval_ms": dialog.foreground_interval,
        }
        self._run_options = dict(test_mode=dialog.test_check.isChecked(),
                                 include_global_modules=dialog.globals_check.isChecked(),
                                 include_script_globals=dialog.script_globals_check.isChecked())
        self._segment_repeats = dialog.segment_spin.value()
        changed = {key: value for key, value in changes.items() if value != getattr(workflow, key)}
        if changed:
            session.checkpoint()
            for key, value in changed.items():
                setattr(workflow, key, value)
            self._update_header()
        if "name" in changed:
            self.nameChanged.emit()

    def _duplicate_workflow(self) -> None:
        if self.session.is_python_source:
            self._save_python_source("复制 工作流", self.session.path)
            return
        workflow = self.session.workflow
        name, ok = QInputDialog.getText(
            self, "复制为新工作流",
            "请输入新工作流的名称（原工作流保持不变）：",
            text=f"{workflow.name} 副本",
        )
        if not ok:
            return
        try:
            saved = save_workflow_copy(workflow, name)
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"复制失败：{exc}", "error", 5000)
            return
        # 副本刚由磁盘上那份导出，原件一个字没改：取完名字就把脏标记清掉，
        # 否则旧会话一直挂着「未保存修改」，自动保存还会把原件写成草稿。
        self.session.history.mark_saved()
        self.context.refresh_library()
        self.context.open_workflow(saved)
        self.banner.show_message(f"已复制为新工作流：{saved.name}", "success", 5000)

    def _step_double_clicked(self, index) -> None:
        if (self.session.is_python_source or not self._can_edit()
                or index.column() in (WorkflowTableModel.ENABLED_COLUMN, WorkflowTableModel.RUN_COLUMN)):
            return
        self._edit()

    def _open_process_library(self) -> None:
        from ..process_names import ProcessLibraryDialog

        ProcessLibraryDialog(self).exec()

    # ---- steps --------------------------------------------------------
    def _script_paths(self) -> list[str]:
        return [str(item.path) for item in self.context.library if item.kind == "script"]

    def _selected_rows(self) -> list[int]:
        view = self._active_view
        return sorted({view.model().mapToSource(index).row() for index in view.selectionModel().selectedRows()}) \
            if view.selectionModel() else []

    def _selected_row(self) -> int | None:
        rows = self._selected_rows()
        return rows[0] if rows else None

    def _choose_modules(self, *, global_modules: bool = False) -> None:
        if not self._can_edit():
            return
        modules = self.context.module_objects
        choices = [
            (str(obj.get("name") or key), key)
            for key, obj in modules.items()
            if obj.get("module_kind") == "action" and obj.get("enabled", True)
            and (obj.get("category") in ("workflow_global", "script_global")) == global_modules
        ]
        if not choices:
            self.banner.show_message("没有可添加的模块。", "info", 4000)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("添加全局模块" if global_modules else "添加模块")
        layout = QVBoxLayout(dialog)
        items = QListWidget(dialog)
        for label, key in sorted(choices):
            item = QListWidgetItem(label, items)
            item.setData(Qt.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
        layout.addWidget(items)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dialog)
        add_button = buttons.button(QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")

        def checked_keys() -> list[str]:
            checked = (items.item(row) for row in range(items.count()))
            return [item.data(Qt.UserRole) for item in checked if item.checkState() == Qt.Checked]

        def update_button() -> None:
            count = len(checked_keys())
            add_button.setText(f"添加 ({count})")
            add_button.setEnabled(count > 0)

        items.itemChanged.connect(update_button)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        update_button()
        fit_dialog(dialog, width=400, height=320)
        session = self.session
        if dialog.exec() == QDialog.Accepted and session is self.session and self._can_edit():
            self._insert_modules(checked_keys(), global_modules=global_modules)

    def _insert_modules(self, keys: list[str], *, global_modules: bool) -> None:
        modules = self.context.module_objects
        additions = []
        action_builder = build_global_action if global_modules else build_module_action
        for key in keys:
            if key not in modules:
                continue
            try:
                action = action_builder(key, modules[key], modules)
            except ValueError as exc:
                self.banner.show_message(f"添加模块失败：{exc}", "error", 6000)
                return
            ensure_action_ids([action])
            step = {
                "kind": "global_module" if global_modules else "module",
                "enabled": True, "repeats": 1, "original_repeats": 1, "before_ms": 0,
                "repeat_interval_ms": DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS,
                "unlimited": global_modules,
            }
            if global_modules:
                step.update(config=action, script="")
            else:
                step["action"] = action
            additions.append(step)
        if not additions:
            return
        self.session.checkpoint()
        row = self._selected_row()
        index = len(self.session.steps) if row is None else row + 1
        self.session.steps[index:index] = additions
        ensure_workflow_step_ids(self.session.steps)
        self._refresh_model()
        self._select_rows(list(range(index, index + len(additions))))

    def _add(self, kind: str) -> None:
        if not self._can_edit():
            return
        if kind == "script":
            step = new_script_step("")
            scripts = self._script_paths()
            if scripts:
                step["script"] = scripts[0]
        else:
            step = new_plugin_step()
        session = self.session
        row = self._selected_row()
        index = len(session.steps) if row is None else row + 1
        dialog = WorkflowStepDialog(step, module_objects=self.context.module_objects,
                                    scripts=self._script_paths(), parent=self)
        if exec_editor(dialog, self) != QDialog.Accepted or not self._can_edit() or session is not self.session:
            return
        self._insert_step(dialog.step(), index)

    def _insert_step(self, step: dict, index: int) -> None:
        self.session.add_step(step, index=index)
        self._refresh_model()
        self._select_row(index)

    def _next_insert_index(self) -> int:
        row = self._selected_row()
        return len(self.session.steps) if row is None else row + 1

    def _add_plugin_step(self, plugin: str) -> None:
        """从「＋」菜单直接插入一个插件步骤；参数仍到对应插件页里改。"""
        if self.session is None or not self._can_edit():
            return
        self._insert_step(new_plugin_step(plugin), self._next_insert_index())

    def _add_script_step(self, path: str) -> None:
        if self.session is None or not self._can_edit():
            return
        self._insert_step(new_script_step(path), self._next_insert_index())

    def _insertable_script_plugins(self) -> list[tuple[str, str]]:
        """plugins/ 下所有能插入的脚本插件，摸金只是其中一个，不再单列成两项。"""
        from macroflow.core.external_plugins import discover_plugins

        try:
            plugins = discover_plugins()
        except OSError:
            return []
        items: list[tuple[str, str]] = []
        seen: set[str] = set()
        for plugin in plugins:
            if str(getattr(plugin, "kind", "") or "") != "script":
                continue
            entry = getattr(plugin, "entry", None) or getattr(plugin, "path", None)
            if entry is None:
                continue
            path = storage.display_path(entry)
            if path in seen:
                continue
            seen.add(path)
            items.append((str(getattr(plugin, "name", "") or path), path))
        return items

    def _edit(self) -> None:
        if not self._can_edit():
            return
        session = self.session
        row = self._selected_row()
        if row is None or row >= len(session.steps):
            return
        view = self._active_view
        dialog = WorkflowStepDialog(session.steps[row], module_objects=self.context.module_objects,
                                    scripts=self._script_paths(), parent=self)
        if exec_editor(dialog, self) != QDialog.Accepted or not self._can_edit() or session is not self.session:
            return
        scroll = view.verticalScrollBar()
        position = scroll.value()
        session.update_step(row, dialog.step())
        self._refresh_model()
        index = view.model().mapFromSource(self.model.index(row, 0))
        if index.isValid():
            view.selectRow(index.row())
            scroll.setValue(position)
            view.scrollTo(index, QAbstractItemView.EnsureVisible)
            view.setFocus(Qt.OtherFocusReason)

    def _duplicate(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        index = self.session.duplicate_index(row)
        self._refresh_model()
        self._select_row(index)

    def _delete(self) -> None:
        session = self.session
        rows = self._selected_rows()
        if not rows:
            return
        if not confirm_delete(self, "删除步骤", f"删除选中的 {len(rows)} 行？"):
            return
        if not self._can_edit() or session is not self.session:
            return
        session.remove_indices(rows)
        self._refresh_model()

    def _visible_rows(self) -> list[int]:
        """当前视图里看得见的行，按显示顺序映射回工作流 steps 下标。"""
        proxy = self._active_view.model()
        return [proxy.mapToSource(proxy.index(row, 0)).row() for row in range(proxy.rowCount())]

    def _move(self, delta: int) -> None:
        # order 与 _selected_rows() 都是 steps 下标，只看当前视图那一段；全局模块区的
        # 按钮由 _global_action 把 _active_view 切成 global_view，所以天然只挪模块。
        order = self._visible_rows()
        picked = [row for row in self._selected_rows() if row in order]
        selected = sorted(order.index(row) for row in picked)
        if not selected:
            return
        if (delta < 0 and selected[0] == 0) or (delta > 0 and selected[-1] == len(order) - 1):
            return
        # boundary 是「去掉选中行之后」的位置：上移要落在前一行之后、下移要落在后一行之前。
        boundary = selected[0] - 1 if delta < 0 else selected[-1] + 1
        self._drop_rows(selected, boundary, order)

    def _drop_rows(self, rows, boundary, visible: list[int] | None = None):
        """rows/boundary 都是视图位置，落到 steps 上时按 visible 映射回真实下标。"""
        if self.session is None or self.session.is_python_source is True or self._run_state.active:
            return
        visible = self._visible_rows() if visible is None else visible
        group = [self.session.steps[row] for row in visible]
        steps, selected = reorder_rows(group, rows, boundary)
        if steps == group:
            return
        self.session.checkpoint()
        for source_row, step in zip(visible, steps):
            self.session.workflow.steps[source_row] = step
        self._refresh_model()
        # 回选按对象身份找真实下标：步骤段和全局模块行交错时，用 visible 顺序套
        # 下标会把选中落到别的行上。
        moved = {id(step) for step in steps[selected[0]:selected[0] + len(selected)]}
        self._select_rows([index for index, step in enumerate(self.session.workflow.steps)
                           if id(step) in moved])

    def _move_to_row(self) -> None:
        session = self.session
        rows = self._selected_rows()
        if session is None or not rows:
            return
        visible = self._visible_rows()
        selected = [visible.index(row) for row in rows if row in visible]
        if not selected or selected != list(range(selected[0], selected[-1] + 1)):
            self.banner.show_message("请选择连续的多行工作流任务后再移动。", "warning", 5000)
            return
        target, ok = ask_integer(
            self, "移动工作流任务", "将选中任务的第一行移到第几行？",
            selected[0] + 1, 1, max(1, len(visible) - len(selected) + 1),
        )
        if not ok or not self._can_edit() or session is not self.session:
            return
        boundary = target - 1 if target - 1 <= selected[0] else target - 1 + len(selected)
        self._drop_rows(selected, boundary, visible)

    def _batch_settings(self) -> None:
        session = self.session
        if session is None or session.is_python_source or not self._can_edit():
            return
        if not session.steps:
            self.banner.show_message("请先向工作流添加步骤。", "warning", 5000)
            return
        selected = self._selected_rows()
        rows = selected or self._visible_rows()
        if not rows:
            return
        dialog = WorkflowBatchDialog(session.steps[rows[0]], self)
        if dialog.exec() != QDialog.Accepted or not self._can_edit() or session is not self.session:
            return
        values = dialog.values()
        if not values:
            self.banner.show_message("没有勾选要统一的参数。", "warning", 5000)
            return
        session.checkpoint()
        for row in rows:
            step = session.steps[row]
            step.update({key: value for key, value in values.items()
                         if key != "before_ms" or step.get("kind") != "plugin"})
            if "repeats" in values:
                step["original_repeats"] = values["repeats"]
        self._refresh_model()
        self._select_rows(selected)
        self._update_header()
        self.banner.show_message(f"已统一设置 {len(rows)} 个步骤。", "success", 5000)

    def _batch_timeout(self) -> None:
        session = self.session
        if (session is None or session.is_python_source or not self._can_edit()
                or self._active_view is not self.view):
            return
        selected = self._selected_rows()
        rows = [row for row in selected
                if (session.steps[row].get("kind") or "script") in ("script", "module")]
        if not rows:
            return
        seconds, accepted = QInputDialog.getDouble(
            self, "设置超时时长", "选中脚本和模块的超时时长（秒，0 使用默认）：",
            float(session.steps[rows[0]].get("timeout_seconds", 0) or 0),
            0, 86400000, 3,
        )
        if not accepted or not self._can_edit() or session is not self.session:
            return
        session.checkpoint()
        for row in rows:
            if seconds > 0:
                session.steps[row]["timeout_seconds"] = seconds
            else:
                session.steps[row].pop("timeout_seconds", None)
        self._refresh_model()
        self._select_rows(selected)
        self._update_header()
        self.banner.show_message(f"已设置 {len(rows)} 个步骤的超时时长。", "success", 5000)

    def _toggle_steps(self) -> None:
        session = self.session
        if session is None:
            return
        rows = self._selected_rows()
        if not rows:
            self.banner.show_message("请先选择要启用或停用的步骤。", "warning", 5000)
            return
        enabled = not all(bool(session.steps[row].get("enabled", True)) for row in rows)
        session.checkpoint()
        for row in rows:
            session.steps[row]["enabled"] = enabled
        self._refresh_model()
        self._select_rows(rows)
        self._update_header()
        self.banner.show_message(
            f"已{'启用' if enabled else '停用'} {len(rows)} 个步骤。", "success", 5000)

    def _restore_counts(self) -> None:
        session = self.session
        if session is None:
            return
        session.checkpoint()
        for step in session.steps:
            if step.get('kind') != 'global_module' and not step.get("unlimited", False):
                step["repeats"] = int(step.get("original_repeats", step.get("repeats", 1)) or 1)
        self._refresh_model()
        self._update_header()
        self.banner.show_message("已恢复全部工作流计次。", "success", 5000)

    def _undo(self) -> None:
        if self.session.undo():
            self._refresh_model()
            self.nameChanged.emit()

    def _redo(self) -> None:
        if self.session.redo():
            self._refresh_model()
            self.nameChanged.emit()

    def _select_rows(self, rows: list[int]) -> None:
        if not self.model.rowCount() or not rows:
            return
        view = self._active_view
        proxy = view.model()
        selection = view.selectionModel()
        if selection is None:
            return
        from PySide6.QtCore import QItemSelection, QItemSelectionModel

        last = self.model.rowCount() - 1
        rows = sorted({max(0, min(int(row), last)) for row in rows})
        view.clearSelection()
        spans = QItemSelection()
        mapped = []
        for row in rows:
            index = proxy.mapFromSource(self.model.index(row, 0))
            if index.isValid():
                spans.select(index, proxy.index(index.row(), proxy.columnCount() - 1))
                mapped.append(index)
        selection.select(spans, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        if mapped:
            view.scrollTo(mapped[0])

    def _select_row(self, row: int) -> None:
        if not self.model.rowCount():
            return
        source = self.model.index(max(0, min(row, self.model.rowCount() - 1)), 0)
        for view in (self.view, self.global_view):
            index = view.model().mapFromSource(source)
            if index.isValid():
                view.selectRow(index.row())
                view.scrollTo(index)
                break

    # ---- execution ----------------------------------------------------
    def _can_edit(self) -> bool:
        return not (self.context.script_save_running is True
                    or self._run_state.active or self._cleanup_blocked
                    or self.context.playback.running or self.context.recording.running
                    or self.context.python_workflow_building is True)

    def _sync_run_controls(self, *_args) -> None:
        state = self._run_state
        playback = self.context.playback
        worker_running = playback.running is True
        building = self.context.python_workflow_building is True
        cleaning_up = False
        if not worker_running and state.phase != "idle":
            now = time.monotonic()
            retry = now >= self._cleanup_retry_at
            cleaning_up = adventure_cleanup_blocker(playback, retry_cleanup=retry) is not None
            if retry and cleaning_up:
                self._cleanup_retry_at = now + 1.0
        self._cleanup_blocked = cleaning_up
        busy = worker_running or cleaning_up
        if state.settle(busy):
            self._render_run_state()
        if busy and not self._run_timer.isActive():
            self._run_timer.start()
        elif not busy:
            self._run_timer.stop()

        can_edit = self._can_edit()
        can_start = self.session is not None and can_edit
        python_source = self.session is not None and self.session.is_python_source is True
        can_run = can_start and (python_source or self.steps_proxy.rowCount() > 0)
        can_interrupt = building or (state.active and state.phase != "stopping")
        can_pause = can_interrupt and worker_running
        current = self.can_run, self.can_pause, self.can_stop, self.run_paused
        next_state = can_run, can_pause, can_interrupt, state.paused
        self.can_run, self.can_pause, self.can_stop, self.run_paused = next_state
        if not self.embedded:
            self._sync_standalone_buttons(can_start and not python_source)
        self.file_menu.setEnabled(can_edit)
        can_edit_rows = can_edit and not python_source
        self.settings_button.setEnabled(can_edit_rows)
        for toolbar in (self.steps_toolbar, self.globals_toolbar):
            for index in range(toolbar.count()):
                toolbar.itemAt(index).widget().setEnabled(can_edit_rows)
        has_selection = (
            getattr(self, "_active_view", None) is not None
            and hasattr(self, "_selected_row")
            and self._selected_row() is not None
        )
        for attr in (
            "step_move_up_button",
            "step_move_down_button",
            "step_duplicate_button",
            "step_toggle_button",
            "step_delete_button",
        ):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setEnabled(can_edit_rows and has_selection)
        for attr in ("step_run_from_button", "step_run_from_action"):
            item = getattr(self, attr, None)
            if item is not None:
                item.setEnabled(can_start and has_selection)
        history = getattr(self.session, "history", None)
        can_undo = can_edit_rows and bool(getattr(history, "can_undo", True))
        can_redo = can_edit_rows and bool(getattr(history, "can_redo", True))
        for attr in ("step_undo_button", "step_undo_action"):
            item = getattr(self, attr, None)
            if item is not None:
                item.setEnabled(can_undo)
        for attr in ("step_redo_button", "step_redo_action"):
            item = getattr(self, attr, None)
            if item is not None:
                item.setEnabled(can_redo)
        self._sync_global_selection()
        self.view.setAcceptDrops(can_edit_rows)
        self.model.set_enable_editable(can_edit_rows)
        if self.embedded:
            self._sync_queue_controls()
        self.view.viewport().update()
        if next_state != current:
            self.runAvailabilityChanged.emit()

    def _sync_standalone_buttons(self, can_start: bool) -> None:
        can_run_from = can_start and self._selected_row() is not None
        self.run_button.setEnabled(self.can_run)
        self.run_from_button.setEnabled(can_run_from)
        retry_from_row = self._run_state.phase == "failed" and can_run_from
        for button, primary in ((self.run_button, not retry_from_row),
                                (self.run_from_button, retry_from_row)):
            style_name = "Primary" if primary else ""
            if button.objectName() != style_name:
                button.setObjectName(style_name)
                button.style().unpolish(button)
                button.style().polish(button)
        pause_text = "继续" if self.run_paused else "暂停"
        self.pause_button.setText(pause_text)
        self.pause_button.setAccessibleName(pause_text)
        self.pause_button.setEnabled(self.can_pause)
        self.stop_button.setEnabled(self.can_stop)

    def _render_run_state(self) -> None:
        state = self._run_state
        if state.phase == "idle":
            self.model.step_statuses.clear()
        elif state.step_id:
            self.model.step_statuses[state.step_id] = {
                "running": "运行中", "paused": "已暂停", "recovering": "恢复中",
                "stopping": "停止中", "completed": "已完成", "stopped": "已停止",
                "failed": "执行失败",
            }[state.phase]
        if self.model.rowCount():
            self.model.dataChanged.emit(self.model.index(0, WorkflowTableModel.STATUS_COLUMN),
                                        self.model.index(self.model.rowCount() - 1, WorkflowTableModel.STATUS_COLUMN),
                                        [Qt.DisplayRole])
        badge, color, hint = {
            "idle": ("等待运行", PALETTE.muted, ""),
            "running": ("运行中", PALETTE.accent, "F12 停止工作流。"),
            "paused": ("已暂停", PALETTE.warning, "可继续执行，或按 F12 停止。"),
            "recovering": ("恢复中", PALETTE.warning, "F12 可停止工作流。"),
            "stopping": ("停止中", PALETTE.warning, "等待当前执行收尾。"),
            "completed": ("已完成", PALETTE.success, ""),
            "stopped": ("已停止", PALETTE.muted, ""),
            "failed": ("执行失败", PALETTE.danger,
                       "可查看运行日志，处理问题后重新运行或从选中行运行。"),
        }[state.phase]
        if self.run_badge.property("runPhase") != state.phase:
            self.run_badge.setProperty("runPhase", state.phase)
            self.run_badge.setText(badge)
            self.run_badge.setStyleSheet(f"color: {color};")
        detail = state.detail if state.phase != "idle" else ""
        hint = state.hint or hint
        if state.phase == "failed" and self.session.is_python_source is True and not state.hint:
            hint = "可查看运行日志，处理问题后重新运行。"
        for label, text in ((self.run_position, state.position), (self.status_label, detail),
                            (self.run_hint, hint)):
            label.setText(text)
            label.setVisible(bool(text))
        self.run_details.setVisible(self.embedded is not True and bool(state.position or detail or hint))
        self.runPresentationChanged.emit()

    def _prepare_run(self, *, only_row: int | None = None) -> bool:
        if self.session is None:
            self.banner.show_message("请先打开或新建工作流。", "warning", 4000)
            return False
        if not self._can_edit():
            return False
        if self.session.is_python_source:
            return True
        if self.session.dirty and not self._save():
            return False
        missing = (missing_script_rows(self.session.workflow) if only_row is None else
                   missing_script_rows(self.session.workflow, only_row, only_row))
        if missing:
            rows = "、".join(str(self.steps_proxy.mapFromSource(self.model.index(row - 1, 0)).row() + 1)
                            for row in missing)
            self.banner.show_message(
                f"第 {rows} 行脚本不存在，执行时将跳过。", "warning", 6000)
            self.context.log(f"工作流缺失脚本：第 {rows} 行；这些行将在执行时跳过。")
        return True

    def _run_all(self) -> bool:
        if not self._prepare_run():
            return False
        if self.session.is_python_source is True:
            return self.context.start_workflow(
                include_script_globals=bool(self.context.settings.get("partial_script_globals", True)),
            )
        return self.context.start_workflow(start_index=0, **self._run_options)

    def _run_from(self, *, row: int | None = None) -> None:
        if row is None:
            row = self._selected_row()
        if row is None:
            self.banner.show_message("请先选择要开始执行的工作流步骤。", "info", 4000)
            return
        if not self._prepare_run():
            return
        if self.session.is_python_source is True:
            step = self.model.step_at(row)
            if step is not None:
                self.context.start_workflow(
                    start_index=row, start_step_id=step['step_id'], run_start_row=True,
                    include_script_globals=bool(self.context.settings.get("partial_script_globals", True)),
                )
            return
        self.context.start_workflow(start_index=row, run_start_row=True, **self._run_options)

    def _step_toolbar(self) -> FlowLayout:
        """Step controls: 常用操作全部并列成按钮，其余收进「更多」。"""
        toolbar = FlowLayout()
        toolbar.setSpacing(6)
        add_button = _workflow_button("添加")
        add_button.setToolTip("添加步骤")
        add_button.setAccessibleName("添加步骤")
        add_button.setFixedWidth(62)
        add_menu = QMenu(add_button)
        add_menu.addAction("添加脚本", lambda: self._add("script"))
        add_menu.addAction("添加模块", lambda: self._choose_modules())
        add_menu.addSeparator()
        for key in PLUGIN_KEYS:
            add_menu.addAction(f"插件 · {PLUGIN_LABELS.get(key, key)}",
                               lambda _checked=False, plugin=key: self._add_plugin_step(plugin))
        script_plugins = self._insertable_script_plugins()
        if script_plugins:
            add_menu.addSeparator()
            for label, path in script_plugins:
                add_menu.addAction(f"脚本 · {label}",
                                   lambda _checked=False, target=path: self._add_script_step(target))
        add_button.setMenu(add_menu)
        toolbar.addWidget(add_button)
        toolbar.addWidget(_workflow_button("编辑", self._edit, icon=tabler_icon("pencil")))

        self.step_move_up_button = _workflow_button("上移", lambda: self._move(-1), icon=tabler_icon("arrow-up"))
        self.step_move_down_button = _workflow_button("下移", lambda: self._move(1), icon=tabler_icon("arrow-down"))
        self.step_duplicate_button = _workflow_button("复制", self._duplicate, icon=tabler_icon("copy"))
        self.step_toggle_button = _workflow_button("启用 / 停用", self._toggle_steps)
        self.step_delete_button = _workflow_button("删除", self._delete)
        self.step_delete_button.setObjectName("Danger")
        self.step_undo_button = _workflow_button("撤销", self._undo)
        self.step_redo_button = _workflow_button("重做", self._redo)
        self.step_run_from_button = _workflow_button("从选中运行", self._run_from, icon=tabler_icon("player-play"))
        for button in (
            self.step_move_up_button,
            self.step_move_down_button,
            self.step_duplicate_button,
            self.step_toggle_button,
            self.step_delete_button,
            self.step_undo_button,
            self.step_redo_button,
            self.step_run_from_button,
        ):
            toolbar.addWidget(button)

        more_button = _workflow_button("更多")
        self.step_more_button = more_button
        more_menu = QMenu(more_button)
        more_menu.addAction("循环选中区间", self._run_segment)
        more_menu.addAction("统一设置", self._batch_settings)
        more_menu.addAction("恢复计次", self._restore_counts)
        self.step_undo_action = more_menu.addAction("撤销", self._undo)
        self.step_redo_action = more_menu.addAction("重做", self._redo)
        self.step_run_from_action = more_menu.addAction("从选中运行", self._run_from)
        self.step_undo_action.setVisible(False)
        self.step_redo_action.setVisible(False)
        self.step_run_from_action.setVisible(False)
        more_menu.addSeparator()
        more_menu.addAction("进程名库", self._open_process_library)
        if self.embedded:
            more_menu.addSeparator()
            self.queue_settings_action = more_menu.addAction("全局选项", self._open_settings)
            self.queue_clear_action = more_menu.addAction("清空列表", self._queue_clear)
        more_button.setMenu(more_menu)
        toolbar.addWidget(more_button)
        return toolbar

    def _step_context_menu(self, pos) -> None:
        if self.session is None or not self._can_edit():
            return
        python_source = self.session.is_python_source is True
        index = self.view.indexAt(pos)
        if python_source and not index.isValid():
            return
        if index.isValid() and not self.view.selectionModel().isSelected(index):
            self.view.setCurrentIndex(index)
        row = self.steps_proxy.mapToSource(index).row() if index.isValid() else self._selected_row()
        step = None
        path = ''
        if not python_source and row is not None and 0 <= row < len(self.session.workflow.steps):
            step = self.session.workflow.steps[row]
            if str(step.get("kind") or "script") == "script":
                path = str(step.get("script") or "").strip()
        menu = QMenu(self)
        menu.setStyleSheet('QMenu { padding: 4px; } QMenu::item { padding: 3px 16px 3px 8px; }')
        if path:
            opened = menu.addMenu("打开")
            opened.addAction("记事本", lambda: open_file_in_notepad(
                storage.resolve_path(path), self.banner,
                reopen_hint="在记事本中保存后，下次运行会读取最新内容。"))
            opened.addAction("新窗口", lambda: self.context.open_script_in_new_window(path, self.window()))
        run = menu.addMenu("运行")
        run.addAction("从此行开始", lambda: self._run_from(row=row))
        if not python_source:
            if path:
                run.addAction("仅此步骤", lambda: self._run_single_step(row, step))
            run.addAction("循环选中", self._run_segment)
            edit = menu.addMenu("编辑")
            if path:
                edit.addAction("脚本属性", lambda: self.context.edit_script_properties(path, self.window()))
            elif step is not None and str(step.get("kind") or "") in ("module", "global_module"):
                if step_module_key(step):
                    edit.addAction("模块属性", lambda: self._edit_referenced_module(step))
            rows = self._selected_rows()
            if rows:
                edit.addAction("统一设置", lambda: self._batch_settings())
                timeout = edit.addAction("设置超时", lambda: self._batch_timeout())
                timeout.setEnabled(any((self.session.steps[selected].get("kind") or "script")
                                       in ("script", "module") for selected in rows))
            edit.addAction("移到行", self._move_to_row)
        menu.exec(self.view.viewport().mapToGlobal(pos))

    def _can_run_step_row(self, index) -> bool:
        step = index.data(Qt.UserRole)
        if (self.session is None or not self._can_edit()
                or not step or not step.get("enabled", True)):
            return False
        kind = step.get("kind") or "script"
        if kind == "plugin":
            return step.get("plugin") in PLUGIN_LABELS
        return kind in ("script", "module") and bool(step.get("action") or step.get("script"))

    def _run_step_row(self, index) -> None:
        if not self._can_run_step_row(index):
            return
        row = self.steps_proxy.mapToSource(index).row()
        step = self.model.step_at(row)
        if not self._prepare_run(only_row=row):
            return
        if self.session.is_python_source:
            self.context.start_workflow(
                start_index=row, start_step_id=step["step_id"], single_step=True,
                include_script_globals=bool(self.context.settings.get("partial_script_globals", True)),
            )
        else:
            self.context.start_workflow(
                start_index=row, single_step=True,
                include_global_modules=self._run_options["include_global_modules"],
                include_script_globals=self._run_options["include_script_globals"],
            )

    def _run_single_step(self, row: int, step: dict) -> None:
        """Run one workflow step standalone, optionally repeated, without touching counts."""
        display_row = self.steps_proxy.mapFromSource(self.model.index(row, 0)).row() + 1
        name = f"第 {display_row} 行 · {workflow_step_label(step, self.context.module_objects)}"
        repeats, ok = ask_integer(
            self, "单独执行步骤", f"「{name}」执行几次？", 1, 1, 999)
        if not ok:
            return
        if not self._prepare_run():
            return
        self.context.start_workflow(
            start_index=row, segment=(row, row), segment_repeats=repeats,
            test_mode=True,
            include_global_modules=self._run_options["include_global_modules"],
            include_script_globals=self._run_options["include_script_globals"],
        )

    def _edit_referenced_module(self, step: dict) -> None:
        from ..module_editor import ModuleEditorDialog

        key = step_module_key(step)
        obj = self.context.module_objects.get(key)
        if obj is None:
            self.banner.show_message("模块对象已被移除，无法编辑。", "warning", 5000)
            return
        dialog = ModuleEditorDialog(self, obj, modules=self.context.module_objects, key=key,
                                    context=self.context,
                                    on_modules_changed=self.context.save_edited_modules)
        if dialog.exec() != QDialog.Accepted:
            return
        self.context.module_objects[key] = dialog.value()
        self.context.save_modules()
        config = dict(step.get("config") or {})
        config["module_key"] = key
        template = str(dialog.value().get("template") or "")
        if template:
            config["template"] = template
        step["config"] = config
        self.session.checkpoint()
        self._refresh_model()
        self.banner.show_message("模块已保存。", "success", 5000)

    def _run_segment(self) -> None:
        rows = self._selected_rows()
        if not rows:
            self.banner.show_message("先在表格里选择要循环的步骤区间。", "warning", 4000)
            return
        if not self._prepare_run():
            return
        self.context.start_workflow(
            start_index=rows[0], segment=(rows[0], rows[-1]),
            segment_repeats=self._segment_repeats, **self._run_options,
        )

    def _follow_running_row(self) -> None:
        """选中并滚到本轮的步骤，按真实源行跳过交错的全局模块。"""
        row = self._run_state.source_index
        if self.session is None:
            return
        steps = self.session.steps
        if row is None or not 0 <= row < len(steps) or steps[row].get("kind") == "global_module":
            return
        source = self.model.index(row, 0)
        view = self.view
        selection = view.selectionModel()
        if selection is None:
            return
        index = view.model().mapFromSource(source)
        if not index.isValid():
            return
        if selection.currentIndex().row() == index.row() and selection.isRowSelected(index.row()):
            return
        # 只换选中行，不碰 _active_view：正在跑的那行进不了编辑命令。
        view.selectRow(index.row())
        view.scrollTo(index)

    def _on_playback(self, event: dict) -> None:
        if self.session is None:
            return
        kind = str(event.get("kind") or "")
        workflow_id = id(self.session.workflow)
        state = self._run_state
        if kind == "workflow_step" and event.get("workflow_id") == workflow_id:
            event = {**event, "step_id": self._progress_step_id(event["source_index"])}
        if (kind == "step_changed" and event.get("workflow_id") == workflow_id
                and event.get("workflow_run") == state.run):
            self._refresh_model()
            self._follow_running_row()
        previous_step_id = state.step_id
        if state.apply(event, workflow_id):
            if kind == "started":
                self.model.step_statuses.clear()
            elif kind == "workflow_step" and previous_step_id and previous_step_id != state.step_id:
                self.model.step_statuses[previous_step_id] = "已结束"
            self._render_run_state()
            if kind == "workflow_step":
                self.context.log(str(event.get("text") or state.position))
                self._follow_running_row()
            self._sync_run_controls()
        elif kind in {"started", "finished", "stopped"}:
            self._sync_run_controls()
        if kind == "started" and not self._run_timer.isActive():
            self._run_timer.start()  # started is emitted before the worker begins.

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.embedded and hasattr(self, "queue_kind") and self.queue_kind.currentData() == "account_login":
            self._refresh_queue_choices()
