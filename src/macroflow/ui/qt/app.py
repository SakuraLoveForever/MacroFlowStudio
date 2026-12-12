"""Studio shell with a single page stack and shared controls."""
from __future__ import annotations

import re
import sys
from collections import Counter
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QWidgetAction,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.execution.background_policy import private_desktop_enabled
from macroflow.execution.workspace_instance import companion_workspace, current_workspace
from macroflow.ui.app.constants import APP_NAME, APP_VERSION
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
from macroflow.ui.qt.navigation_minimap_overlay import NavigationMinimapOverlay
from macroflow.ui.qt.execution_window import ExecutionWindowPolicy
from macroflow.ui.qt.private_mini import PrivateMiniBridge
from macroflow.ui.qt.pages.logs import LogsPage
from macroflow.ui.qt.pages.modules import ModulesPage
from macroflow.ui.qt.pages.plugins import PluginsPage
from macroflow.ui.qt.pages.scripts import ScriptsPage
from macroflow.ui.qt.pages.settings import SettingsPage
from macroflow.ui.qt.pages.workflows import WorkflowsPage
from macroflow.ui.qt.quit_guard import PrivateRiftQuitGuard
from macroflow.ui.qt.screen import virtual_geometry
from macroflow.ui.qt.script_picker import (MAINLINE_TYPE, active_script_type, chapter_choices,
                                           refresh_script_combo, script_choices, script_type_combo)
from macroflow.ui.qt.theme import FONT_SCALE_KEY, PALETTE, app_icon, apply_theme, tabler_icon
from macroflow.ui.qt.motion import LivePulseDot, SlidingNavIndicator, animate_page_enter
from macroflow.ui.qt.management_hub import ManagementHubPage
from macroflow.ui.qt.task_workbench import TaskWorkbench
from macroflow.ui.qt.widgets.dock_notice import DockNoticeLabel, NoticeReporter
from macroflow.ui.qt.widgets.common import PageHeader, migrated_button, migrated_button_style
from macroflow.ui.qt.widgets.numeric import numeric_field
from macroflow.ui.qt.widgets.search import SearchField
from macroflow.ui.qt.widgets.flow import FlowLayout
from macroflow.ui.qt.widgets.dialog import confirmation_dialog
from macroflow.ui.qt.widgets.studio_panels import CommandPalette, ScriptExecution, StudioCommand


DEFAULT_SIZE = QSize(1080, 660)
MIN_SIZE = QSize(600, 312)
NAV_ITEMS = (
    ("home", "任务工作台"), ("workflows", "多任务"), ("scripts", "脚本"),
    ("modules", "动作模块"), ("plugins", "插件"), ("management", "管理"),
    ("logs", "运行日志"), ("settings", "软件设置"),
)
NAV_ICONS = (
    tabler_icon("home"), tabler_icon("align-left"), tabler_icon("braces"), tabler_icon("layout-grid"),
    tabler_icon("external-link"), tabler_icon("layout-grid"), tabler_icon("history"), tabler_icon("settings"),
)
NAV_SHORT_LABELS = dict(home='工作台', workflows='多任务', scripts='脚本', modules='模块',
                        plugins='插件', management='管理', logs='日志')
MANAGEMENT_ITEMS = (
    ("library", "脚本库"), ("debug", "脚本调试"), ("recording", "脚本录制"),
    ("accounts", "生死狙击多账号直登"),
    ("presets", "预设与存档"), ("repository", "脚本仓库"), ("editor", "简易编辑"),
    ("recognition", "图像识别修正"), ("coordinates", "坐标修正"),
    ("rooms", "房间设置"), ("task_rooms", "任务房间设置"),
    ("delay", "延迟启动"), ("logs", "脚本运行记录"), ("modules", "动作模块"),
)
TASK_PAGES = {"scripts": "script", "workflows": "workflow"}
PHASE_LABELS = {
    "idle": "就绪", "running": "运行中", "paused": "已暂停", "recording": "录制中",
    "recovering": "恢复中", "stopping": "停止中", "completed": "已完成", "failed": "执行失败",
    "stopped": "已停止",
}
TASK_BUTTON_STYLE = f"""
QPushButton[studioHasIcon="true"] {{ padding: 4px 6px 4px 31px; }}
QPushButton[studioHasIcon="false"] {{ padding: 4px 5px; }}
QPushButton#StudioStop:enabled {{
    color: {PALETTE.danger};
    background: {PALETTE.danger_soft};
    border: 1px solid {PALETTE.danger};
}}
QPushButton#StudioStop:enabled:hover {{ background: {PALETTE.danger_fill}; }}
"""


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext, parent: QWidget | None = None, *, startup=None):
        super().__init__(parent)
        self.context = context
        self._startup = startup
        self._quitting = False
        self._shutdown_done = False
        self._scheduled_session = None
        self._scheduled_snapshot = None
        self._delay_timer = QTimer(self)
        self._delay_timer.setSingleShot(True)
        self._delay_timer.timeout.connect(self._run_delayed_task)
        # 录制期间为了不挡住要操作的窗口而移开主界面；结束后按这里记下的
        # 状态放回桌面（Tk 版见 src/macroflow/ui/app/tray.py 的 _hide_main_to_tray）。
        self._auto_minimized = False
        self._execution_window = ExecutionWindowPolicy(self, context, persistent=True)
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())

        self.setCentralWidget(self._build_workbench())
        if startup is not None:
            startup.complete('workbench')
        self.pages: dict[str, QWidget] = {}
        self._last_status = ""
        self._build_pages()
        self._quit_guard = PrivateRiftQuitGuard(self, self.quit_app, close_workspace=self._close_private_desktop)
        # 小窗按需创建，见 _ensure_mini：两个开关都关着时不建窗口。
        self.mini: ExecutionMiniWindow | None = None
        self._private_mini: PrivateMiniBridge | None = None
        self.navigation_minimap = NavigationMinimapOverlay(self.context, parent=self)
        self._build_tray()
        if startup is not None:
            startup.complete('tray')
        self._wire()
        if startup is not None:
            startup.complete('wiring')
        self._restore_geometry()
        if startup is not None:
            startup.complete('geometry')
        self._update_controls()
        if startup is not None:
            startup.complete('controls')
        self.select_page("home")
        self._workspace = current_workspace()
        if self._workspace is not None:
            self.select_page("settings")
            self.settings_page.open_private_desktop_settings()
            self._workspace_timer = QTimer(self)
            self._workspace_timer.setInterval(100)
            self._workspace_timer.timeout.connect(self._poll_workspace)
            self._workspace_timer.start()
        if startup is not None:
            startup.complete('selection')
        if not context.start_hotkeys():
            context.log("[热键] 全局按键监听不可用，F8/F9/F12 仅在窗口内生效。")
        context.log("工作台已就绪。选择脚本后点击运行。")
        if startup is not None:
            startup.complete('hotkeys')

    # ---- construction -------------------------------------------------
    def _build_workbench(self) -> QWidget:
        self._execution_kind = ""
        self._current_route = "home"
        self._script_execution = ScriptExecution()
        root = QWidget()
        root.setObjectName("AppRoot")
        shell = QVBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        shelf = QFrame()
        shelf.setObjectName("StudioTopShelf")
        self.shelf = shelf
        shelf.setMinimumHeight(44)
        shelf_layout = QHBoxLayout(shelf)
        shelf_layout.setContentsMargins(14, 0, 14, 0)
        shelf_layout.setSpacing(8)
        self.back_button = migrated_button("返回任务")
        self.back_button.setIcon(tabler_icon("arrow-left"))
        self.back_button.clicked.connect(lambda: self.select_page("home"))
        self.back_button.hide()
        self.studio_brand_badge = QLabel()
        self.studio_brand_badge.setObjectName("StudioBrandBadge")
        self.studio_brand_badge.setFixedSize(24, 24)
        self.studio_brand_badge.setAlignment(Qt.AlignCenter)
        self.studio_brand_badge.setPixmap(tabler_icon("activity").pixmap(14, 14))
        self.studio_brand = QLabel("MacroFlow Studio")
        self.studio_brand.setObjectName("StudioBrandTitle")
        self.breadcrumb_sep = QLabel("/")
        self.breadcrumb_sep.setObjectName("StudioBreadcrumbSep")
        self.page_breadcrumb = QLabel("")
        self.page_breadcrumb.setObjectName("Muted")
        self.command_button = migrated_button("搜索命令、脚本或直连工具  Ctrl+K")
        self.command_button.setObjectName("StudioCommandPill")
        self.command_button.setIcon(tabler_icon("search"))
        self.command_button.setAccessibleName("搜索命令，Ctrl+K")
        self.command_button.setToolTip("搜索命令（Ctrl+K）")
        self.command_button.setMinimumWidth(210)
        self.command_button.setMaximumWidth(320)
        self.command_button.clicked.connect(self._open_command_palette)
        self.command_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.command_shortcut.activated.connect(self._open_command_palette)
        self.phase_label = QLabel()
        self.phase_label.setObjectName("StudioPhase")
        shelf_layout.addWidget(self.back_button)
        shelf_layout.addWidget(self.studio_brand_badge, 0, Qt.AlignVCenter)
        shelf_layout.addWidget(self.studio_brand, 0, Qt.AlignVCenter)
        shelf_layout.addWidget(self.breadcrumb_sep, 0, Qt.AlignVCenter)
        shelf_layout.addWidget(self.page_breadcrumb)
        shelf_layout.addStretch(1)
        shelf_layout.addWidget(self.command_button)
        shelf_layout.addStretch(1)
        self.conn_pill = QLabel("○ 未绑定窗口")
        self.conn_pill.setObjectName("StudioConnPill")
        self.settings_button = migrated_button("软件设置")
        self.settings_button.setIcon(tabler_icon("settings"))
        self.settings_button.clicked.connect(lambda: self.select_page("settings"))
        self.management_button = migrated_button("返回管理中心")
        self.management_button.setIcon(tabler_icon("arrow-left"))
        self.management_button.setAccessibleName("返回管理中心")
        self.management_button.clicked.connect(lambda: self.select_page("management"))
        self.management_button.hide()
        shelf_layout.addWidget(self.management_button)
        shelf_layout.addWidget(self.conn_pill, 0, Qt.AlignVCenter)
        shelf_layout.addWidget(self.settings_button)
        self.phase_label.hide()
        shell.addWidget(shelf)

        body = QHBoxLayout()
        body.setSpacing(0)
        self.navigation = self._build_navigation()
        body.addWidget(self.navigation)
        content = QWidget()
        content.setObjectName("PageRoot")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self.banner = NoticeReporter(self.context)
        self.stack = QStackedWidget()
        # Hidden pages must not impose their editor's minimum size on this page.
        self.stack.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        content_layout.addWidget(self.stack, 1)
        body.addWidget(content, 1)
        shell.addLayout(body, 1)
        self.dock = self._build_dock()
        shell.addWidget(self.dock)
        return root

    def _build_dock(self) -> QWidget:
        dock = QFrame()
        dock.setObjectName("StudioDock")
        dock.setMinimumHeight(54)
        dock_column = QVBoxLayout(dock)
        dock_column.setContentsMargins(0, 0, 0, 0)
        dock_column.setSpacing(0)
        self.dock_progress = QProgressBar()
        self.dock_progress.setObjectName("StudioDockProgress")
        self.dock_progress.setRange(0, 100)
        self.dock_progress.setValue(0)
        self.dock_progress.setTextVisible(False)
        dock_column.addWidget(self.dock_progress)
        row = QHBoxLayout()
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(8)
        dock_column.addLayout(row)
        self.dock_pulse = LivePulseDot(dock)
        row.addWidget(self.dock_pulse)
        self.dock_phase_pill = QLabel("就绪")
        self.dock_phase_pill.setObjectName("StudioPhase")
        row.addWidget(self.dock_phase_pill)
        self.dock_status = DockNoticeLabel()
        self.dock_status.setObjectName("StudioDockStatus")
        self.dock_status.setTextFormat(Qt.PlainText)
        self.dock_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.run_detail = self.dock_status
        row.addWidget(self.dock_status, 1)
        self.run_strip = QFrame()
        self.run_strip.setObjectName("StudioRunStrip")
        progress_layout = QHBoxLayout(self.run_strip)
        progress_layout.setContentsMargins(6, 3, 6, 3)
        self.run_progress = QProgressBar()
        self.run_progress.setObjectName("StudioRunProgress")
        self.run_progress.setRange(0, 100)
        self.run_progress.setTextVisible(False)
        self.run_progress.setFixedSize(76, 4)
        progress_layout.addWidget(self.run_progress)
        row.addWidget(self.run_strip)
        self.dock_logs_button = migrated_button("日志")
        self.dock_logs_button.setIcon(tabler_icon("activity"))
        self.dock_logs_button.clicked.connect(lambda: self.select_page("logs"))
        self.task_run_button = migrated_button("运行", primary=True)
        self.task_run_button.setObjectName("StudioRunButton")
        self.task_run_button.setIcon(tabler_icon("player-play"))
        self.task_run_button.clicked.connect(self.run_current)
        self.task_pause_button = migrated_button("暂停")
        self.task_pause_button.setIcon(tabler_icon("player-pause"))
        self.task_pause_button.clicked.connect(self.toggle_pause)
        self.dock_stop_button = migrated_button("停止 F12")
        self.dock_stop_button.setIcon(tabler_icon("square"))
        self.dock_stop_button.setObjectName("StudioStop")
        self.dock_stop_button.clicked.connect(self._confirm_stop)
        for button in (self.dock_logs_button, self.task_pause_button, self.dock_stop_button):
            button.setStyleSheet(migrated_button_style(TASK_BUTTON_STYLE))
            button.setMinimumHeight(30)
            row.addWidget(button)
        self.task_run_button.setMinimumHeight(30)
        # Keep Play Run right after Logs so its order matches execution flow.
        row.insertWidget(row.indexOf(self.dock_logs_button) + 1, self.task_run_button)
        return dock

    def _build_pages(self) -> None:
        self.scripts_page = ScriptsPage(self.context)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('scripts')
        self.scripts_page.openScriptRequested.connect(self.open_script_path)
        self.workflows_page = WorkflowsPage(self.context, embedded=True)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('workflows')
        self.workflows_page.openScriptRequested.connect(self.open_script_path)
        self.modules_page = ModulesPage(self.context)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('modules')
        self.modules_page.openScriptRequested.connect(self.open_script_reference)
        from .action_editor import set_region_hook
        from .template_regions import TemplateRegionsDialog

        set_region_hook(lambda: self._manage_template_regions(TemplateRegionsDialog))
        self.plugins_page = PluginsPage(self.context)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('plugins')
        scripts_workspace = self._build_scripts_workspace()
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('script_workspace')
        self.workflows_page.roomSettingsRequested.connect(self._open_room_plugin_settings)
        self.logs_page = LogsPage(self.context)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('logs')
        self.settings_page = SettingsPage(self.context)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('settings')
        from .pages.ssjj_accounts import SSJJAccountsPage
        self.task_workbench = TaskWorkbench(self.context, self)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('tasks')
        self.accounts_page = SSJJAccountsPage(self.context, self)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('accounts')
        self.management_hub = ManagementHubPage(self)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('management')
        self.management_hub.toolSelected.connect(self.open_management_tool)
        self.management_hub.schedule_button.clicked.connect(self._schedule_task)
        self.management_hub.cancel_schedule_button.clicked.connect(self._cancel_delayed_task)
        self.management_tools = self._build_management_tools()
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('management_tools')
        self.management_hub.delay_seconds.valueChanged.connect(self.delay_seconds.setValue)
        self.delay_seconds.valueChanged.connect(self.management_hub.delay_seconds.setValue)
        self.pages.update(home=self.task_workbench, management=self.management_hub,
                          accounts=self.accounts_page,
                          scripts=scripts_workspace, workflows=self.workflows_page,
                          modules=self._scroll(self.modules_page), plugins=self.plugins_page,
                          logs=self.logs_page, settings=self.settings_page,
                          delay=self.management_tools)
        for page in dict.fromkeys(self.pages.values()):
            self.stack.addWidget(page)
        if getattr(self, '_startup', None) is not None:
            self._startup.complete('pages')

    @staticmethod
    def _scroll(content: QWidget) -> QScrollArea:
        viewport = QScrollArea()
        viewport.setFrameShape(QFrame.NoFrame)
        viewport.setWidgetResizable(True)
        viewport.setWidget(content)
        return viewport

    def _build_scripts_workspace(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        self.scripts_content_layout = layout
        layout.setContentsMargins(12, 10, 12, 9)
        layout.setSpacing(6)
        self.script_document_header = PageHeader("未选择脚本")
        self.scripts_page.document_header = self.script_document_header
        self.task_heading = self.script_document_header.title_label
        self.task_heading.setTextFormat(Qt.PlainText)
        self.task_file_button = migrated_button("文件")
        self.task_file_button.setIcon(tabler_icon("folder"))
        self.task_file_button.setAccessibleName("脚本文件")
        self.script_save_button = migrated_button("保存")
        self.script_save_button.setAccessibleName("保存脚本")
        save_slot = getattr(self.scripts_page, "save", None)
        if save_slot is not None:
            self.script_save_button.clicked.connect(save_slot)
        self.refresh_tasks_button = migrated_button("刷新")
        self.refresh_tasks_button.setIcon(tabler_icon("refresh"))
        self.refresh_tasks_button.clicked.connect(self._toggle_library_refresh)
        for button in (self.task_file_button, self.script_save_button, self.refresh_tasks_button):
            self.script_document_header.add_action(button)
            button.setStyleSheet(migrated_button_style(TASK_BUTTON_STYLE))
        layout.addWidget(self.script_document_header)
        picker = QWidget()
        picker_row = QGridLayout(picker)
        self._picker_stacked = None
        self.task_picker_row = picker_row
        picker_row.setContentsMargins(0, 0, 0, 0)
        picker_row.setSpacing(6)
        self.script_type_combo = script_type_combo(include_all=True)
        self.scripts_page.category_filter = self.script_type_combo.currentData
        self.script_type_combo.currentIndexChanged.connect(self._script_filter_changed)
        picker_row.addWidget(self.script_type_combo, 0, 0)
        self.script_chapter_combo = QComboBox()
        self.script_chapter_combo.setProperty("_layout_managed", True)
        self.script_chapter_combo.setMinimumWidth(96)
        self.script_chapter_combo.setAccessibleName("主线章节")
        self.script_chapter_combo.setToolTip("主线脚本按章节筛选，例如工业、玛雅。")
        self.script_chapter_combo.currentIndexChanged.connect(self._script_filter_changed)
        self.script_chapter_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.script_chapter_combo.setMinimumContentsLength(6)
        picker_row.addWidget(self.script_chapter_combo, 0, 1)
        self.task_combo = QComboBox()
        self.task_combo.setProperty("_layout_managed", True)
        self.task_combo.setMinimumWidth(180)
        self.task_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.task_combo.setMinimumContentsLength(18)
        self.task_combo.setAccessibleName("选择脚本")
        self.task_combo.activated.connect(self._select_task)
        picker_row.addWidget(self.task_combo, 0, 2)
        picker_row.setColumnStretch(2, 1)
        self.refresh_tasks_button.setToolTip("刷新")
        self.refresh_tasks_button.setAccessibleName("刷新")

        # The selectors scroll with the document; execution controls keep their original objects.
        picker.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.script_globals_check = QCheckBox("启用全局模块")
        self.script_globals_check.setChecked(True)
        self.script_globals_check.setToolTip("启动脚本时读取此选项。取消勾选会跳过脚本全局检测与触发条件。")
        self.script_globals_check.toggled.connect(self._set_script_globals)
        options = getattr(self.scripts_page, "execution_options", None)
        if options is not None:
            options.addWidget(self.script_globals_check)
        self.recording_button = migrated_button("开始 / 结束录制")
        self.recording_button.clicked.connect(self.toggle_recording)
        self.recording_button.setAccessibleName("开始或结束整份脚本录制")
        self.recording_button.setToolTip("结束录制时，整份动作表按录制内容更新。F8 保留原业务语义。")
        shortcuts = getattr(self.scripts_page, "execution_shortcuts", None)
        if shortcuts is not None:
            shortcuts.addWidget(self.recording_button)
        self.debug_button = migrated_button("单步执行")
        run_single = getattr(self.scripts_page, "run_single", None)
        if run_single is not None:
            self.debug_button.clicked.connect(run_single)
        self.debug_button.setAccessibleName("单步执行脚本动作")
        if shortcuts is not None:
            shortcuts.addWidget(self.debug_button)
        toolbar = QWidget()
        toolbar.setObjectName("StudioTaskToolbar")
        toolbar.setAttribute(Qt.WA_StyledBackground)
        toolbar_layout = QVBoxLayout(toolbar)
        self.task_toolbar_layout = toolbar_layout
        toolbar_layout.setContentsMargins(0, 0, 0, 1)
        toolbar_layout.setSpacing(6)
        toolbar_layout.addWidget(picker)
        self.task_toolbar = toolbar
        layout.addWidget(toolbar)

        self.task_editors = {"script": self.scripts_page, "workflow": self.workflows_page}
        layout.addWidget(self.scripts_page, 1)
        self.scripts_scroll = self._scroll(content)
        self.scripts_page.available_width = lambda: (
            self.scripts_scroll.viewport().width() - self.scripts_content_layout.contentsMargins().left()
            - self.scripts_content_layout.contentsMargins().right())
        toolbar.installEventFilter(self)
        self.scripts_scroll.viewport().installEventFilter(self)

        self._show_task("script")
        # 构造期可能被测试用最小 stub 调用：这两个钩子允许缺失。
        sync_chapter = getattr(self, "_sync_script_chapter", None)
        if sync_chapter is not None:
            sync_chapter()
        reflow = getattr(self, "_schedule_task_toolbar_reflow", None)
        if reflow is not None:
            reflow()
        return self.scripts_scroll

    def _set_script_globals(self, checked: bool) -> None:
        self.context.script_globals_enabled = checked

    def _task_session(self, kind: str):
        return self.context.workflow_session if kind == "workflow" else self.context.script_session

    def _refresh_task_picker(self) -> None:
        if self.task_kind == "script":
            self._refresh_script_choices()
            self.scripts_page._refresh_document_summary()
        else:
            self._refresh_workflow_choices()
            session = self.context.workflow_session
            heading = session.workflow.name if session is not None else '工作流'
            self.task_heading.setText(heading)
            self.task_heading.setToolTip(heading)
        self._update_controls()

    def _refresh_script_choices(self) -> None:
        library = self.context.library
        session = self.context.script_session
        current_type = active_script_type(library, session, self.context.settings)
        script_type = self.script_type_combo.currentData() or ""
        previous_session = getattr(self, "_last_picker_session", None)
        previous_category = getattr(self, "_last_picker_category", "")
        follows_saved_move = current_type != previous_category and script_type == previous_category
        if session is not previous_session or follows_saved_move:
            if current_type and current_type != script_type:
                previous = self.script_type_combo.blockSignals(True)
                try:
                    self.script_type_combo.setCurrentIndex(self.script_type_combo.findData(current_type))
                finally:
                    self.script_type_combo.blockSignals(previous)
                script_type = current_type
        self._last_picker_session = session
        self._last_picker_category = current_type
        chapter = str(self.script_chapter_combo.currentData() or "")
        choices = script_choices(library, script_type, session, current_type, chapter=chapter)
        self.task_choices = [("script", path) for path, _ in choices]
        active = ("script", session.path) if session is not None else None
        index = self.task_choices.index(active) if active in self.task_choices else -1
        refresh_script_combo(self.task_combo, choices, index)
        self.task_combo.setToolTip(str(session.path) if index >= 0 and session.path else "")

    def _script_filter_changed(self, _index: int = -1) -> None:
        self._sync_script_chapter()
        if self.task_kind == "script":
            self._refresh_script_choices()
        self._schedule_task_toolbar_reflow()

    def _reflow_task_toolbar(self) -> None:
        margins = self.scripts_content_layout.contentsMargins()
        content_width = self.scripts_scroll.viewport().width() - margins.left() - margins.right()
        reflow_doc = getattr(self.scripts_page, "_reflow_document_columns", None)
        if reflow_doc is not None:
            reflow_doc(content_width)
        width = content_width - sum(margins.left() + margins.right() for margins in (
            self.task_toolbar_layout.contentsMargins(), self.task_picker_row.contentsMargins()))
        required = sum(max(control.minimumWidth(), control.minimumSizeHint().width()) for control in (
            self.script_type_combo, self.script_chapter_combo, self.task_combo)) + self.task_picker_row.spacing() * 2
        stacked = width < required
        if stacked == self._picker_stacked:
            return
        self._picker_stacked = stacked
        self.task_picker_row.addWidget(self.task_combo, 1 if stacked else 0, 0 if stacked else 2,
                                      1, 2 if stacked else 1)
        for column in range(3):
            self.task_picker_row.setColumnStretch(column, int(column == (1 if stacked else 2)))

    def _schedule_task_toolbar_reflow(self) -> None:
        self._reflow_task_toolbar()

    def eventFilter(self, watched, event) -> bool:
        try:
            if (watched is self.task_toolbar or watched is self.scripts_scroll.viewport()) and event.type() in (
                    QEvent.Resize, QEvent.LayoutRequest):
                self._reflow_task_toolbar()
            if (hasattr(self, "management_scroll") and event.type() in (QEvent.Resize, QEvent.LayoutRequest)
                    and (watched is self.management_scroll.viewport() or watched is self.management_body)):
                self._reflow_management_tools()
        except RuntimeError:
            return False
        return super().eventFilter(watched, event)

    def _sync_script_chapter(self) -> None:
        """主线才可用；控件位置固定，切换类型时只改可用状态与选项。"""
        mainline = str(self.script_type_combo.currentData() or "") == MAINLINE_TYPE
        self.script_chapter_combo.setEnabled(mainline)
        previous = str(self.script_chapter_combo.currentData() or "")
        blocked = self.script_chapter_combo.blockSignals(True)
        try:
            self.script_chapter_combo.clear()
            if not mainline:
                self.script_chapter_combo.addItem("—", "")
                self.script_chapter_combo.setCurrentIndex(0)
                return
            self.script_chapter_combo.addItem("全部章节", "")
            for chapter in chapter_choices(self.context.library, MAINLINE_TYPE):
                self.script_chapter_combo.addItem(chapter, chapter)
            self.script_chapter_combo.setCurrentIndex(max(0, self.script_chapter_combo.findData(previous)))
        finally:
            self.script_chapter_combo.blockSignals(blocked)

    def _refresh_workflow_choices(self) -> None:
        entries = {(item.kind, item.path): item.name for item in self.context.library
                   if item.kind == "workflow"}
        active = self.context.workflow_session
        active_key = ("workflow", active.path) if active is not None else None
        if active is not None:
            entries[active_key] = active.workflow.name
        captions = {}
        for key, name in entries.items():
            path = key[1]
            if path is None:
                label = "工作流 · 草稿"
            else:
                label = "工作流" if path.suffix.casefold() == ".py" else "工作流"
            captions[key] = f"{name} · {label}"

        self.task_choices = list(captions)
        duplicate_count = Counter(captions.values())
        texts = []
        for key, caption in captions.items():
            _, path = key
            if duplicate_count[caption] > 1 and path is not None:
                # The active document's name can match another file in this folder.
                location = path if key == active_key and entries[key] != path.stem else path.parent
                caption += f" · {storage.display_path(location)}"
            texts.append(caption)
        selected = self.task_choices.index(active_key) if active_key in captions else -1
        previous = self.task_combo.blockSignals(True)
        try:
            self.task_combo.clear()
            self.task_combo.addItems(texts)
            self.task_combo.setCurrentIndex(selected)
            self.task_combo.setToolTip(str(active.path) if active is not None and active.path else "")
        finally:
            self.task_combo.blockSignals(previous)

    def _show_task(self, kind: str) -> None:
        if getattr(self, 'task_kind', None) == kind:
            return
        self.task_kind = kind
        self.scripts_page.setVisible(kind == 'script')
        caption = "工作流" if kind == "workflow" else "脚本"
        self.task_combo.setAccessibleName(f"选择{caption}")
        self.task_combo.setPlaceholderText(f"请选择{caption}")
        self.script_globals_check.setVisible(kind == "script")
        self.script_type_combo.setVisible(kind == "script")
        self.script_chapter_combo.setVisible(kind == "script")
        self.task_file_button.setMenu(self.task_editors[kind].file_menu)
        self._refresh_task_picker()

    def _change_task(self, kind: str, change) -> bool:
        if not self._can_change_task():
            self._refresh_task_picker()
            self.banner.show_message("请等当前任务结束后再切换脚本。", "warning")
            return False
        page = "workflows" if kind == "workflow" else "scripts"
        if change():
            self.select_page(page)
            return True
        self._refresh_task_picker()
        return False

    def _select_task(self, index: int) -> None:
        if not 0 <= index < len(self.task_choices):
            return
        kind, path = self.task_choices[index]
        session = self._task_session(kind)
        if path is not None and (session is None or session.path != path):
            self._change_task(kind, lambda: self.task_editors[kind].open_path(path))

    def _can_change_task(self) -> bool:
        return bool(not self.context.script_save_running and self.workflows_page._can_edit() and not (
            self.context.playback.running or self.context.recording.running))

    def _build_navigation(self) -> QWidget:
        navigation = QFrame()
        navigation.setObjectName("StudioNavigation")
        navigation.setAccessibleName("主导航")
        column = QVBoxLayout(navigation)
        column.setContentsMargins(6, 10, 6, 10)
        column.setSpacing(4)
        links = QWidget()
        link_column = QVBoxLayout(links)
        link_column.setContentsMargins(0, 0, 0, 0)
        link_column.setSpacing(3)
        self.nav_group_core = QLabel("核心执行")
        self.nav_group_core.setObjectName("StudioNavGroup")
        self.nav_group_gov = QLabel("扩展与治理")
        self.nav_group_gov.setObjectName("StudioNavGroup")
        self.nav_divider = QFrame()
        self.nav_divider.setObjectName("StudioNavDivider")
        self.nav_buttons = {}
        link_column.addWidget(self.nav_group_core)
        for (key, title), icon in zip(NAV_ITEMS, NAV_ICONS, strict=True):
            if key == 'settings':
                continue
            if key == 'plugins':
                link_column.addWidget(self.nav_group_gov)
            button = QPushButton(icon, title)
            button.setObjectName('ConsoleNavigation')
            button.setCheckable(True)
            button.setAccessibleName(title)
            button.setToolTip(title)
            button.setMinimumHeight(32)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            button.clicked.connect(lambda _checked=False, route=key: self.select_page(route))
            self.nav_buttons[key] = button
            if key != 'logs':
                link_column.addWidget(button)
        link_column.addStretch(1)
        viewport = self._scroll(links)
        viewport.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        column.addWidget(viewport, 1)
        column.addWidget(self.nav_divider)
        column.addWidget(self.nav_buttons['logs'])
        self._nav_indicator = SlidingNavIndicator(navigation)
        return navigation

    def open_management_tool(self, key):
        routes = {'library': 'scripts', 'debug': 'scripts', 'recording': 'scripts',
                  'accounts': 'accounts',
                  'presets': 'workflows', 'repository': 'delay', 'editor': 'scripts',
                  'coordinates': 'settings', 'logs': 'logs', 'modules': 'modules',
                  'recognition': 'delay', 'rooms': 'delay', 'task_rooms': 'plugins',
                  'delay': 'management'}
        route = routes[key]
        self.select_page(route, management=(route != 'management'))
        self.page_breadcrumb.setText(dict(MANAGEMENT_ITEMS)[key])
        if key == 'coordinates':
            navigation = self.settings_page.categories.navigation
            for row in range(navigation.count()):
                if navigation.item(row).text() == '坐标记录':
                    navigation.setCurrentRow(row)
                    break
        elif key == 'recording':
            self.recording_button.setFocus(Qt.OtherFocusReason)
        elif key == 'task_rooms':
            self.plugins_page.select_plugin('adventure')
        elif key == 'delay':
            self.management_hub.delay_seconds.setFocus(Qt.OtherFocusReason)
        if route == 'delay':
            self._select_management_panel(key)

    def _select_management_panel(self, key):
        previous = self._management_tool
        if previous is not None:
            self._management_scroll_positions[previous] = self.management_scroll.verticalScrollBar().value()
        self._management_tool = key
        title = dict(MANAGEMENT_ITEMS)[key]
        for tool, panel in self.management_panels.items():
            panel.setVisible(tool == key)
            self.management_tool_buttons[tool].setChecked(tool == key)
        self.management_header.set_title(f"管理 · {title}")
        self.page_breadcrumb.setText(title)
        self.management_body_layout.activate()
        self.management_body.resize(self.management_scroll.viewport().width(),
            max(self.management_scroll.viewport().height(), self.management_body_layout.minimumSize().height()))
        if previous != key:
            self.management_scroll.verticalScrollBar().setValue(self._management_scroll_positions.get(key, 0))

    def _reflow_management_tools(self):
        margins = self.management_body_layout.contentsMargins()
        width = max(1, self.management_scroll.viewport().width() - margins.left() - margins.right())
        preferred = max(max(button.sizeHint().width(), button.minimumSizeHint().width(),
                            button.minimumWidth()) for button in self.management_tool_buttons.values())
        spacing = self.management_tabs.spacing()
        columns = min(4 if width >= 640 else 2, max(1, (width + spacing) // (preferred + spacing)))
        if columns != self._management_columns:
            self._management_columns = columns
            for index, button in enumerate(self.management_tool_buttons.values()):
                self.management_tabs.addWidget(button, index // columns, index % columns)
            for index in range(4):
                self.management_tabs.setColumnStretch(index, int(index < columns))

    def _build_management_tools(self):
        self.management_body = QWidget()
        self.management_body.setMinimumWidth(0)
        layout = self.management_body_layout = QVBoxLayout(self.management_body)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        self.management_header = PageHeader("管理 · 延迟启动")
        management_menu_button = migrated_button("返回管理中心")
        management_menu_button.setIcon(tabler_icon("arrow-left"))
        management_menu_button.clicked.connect(lambda: self.select_page("management"))
        self.management_header.add_action(management_menu_button)
        layout.addWidget(self.management_header)
        self.management_tabs = QGridLayout()
        self.management_tabs.setContentsMargins(0, 0, 0, 0)
        self.management_tabs.setSpacing(8)
        self.management_tool_buttons = {}
        self._management_columns = None
        self._management_tool = None
        self._management_scroll_positions = {}
        for key in ('delay', 'repository', 'rooms', 'recognition'):
            button = QPushButton(dict(MANAGEMENT_ITEMS)[key])
            button.setObjectName('ConsoleNavigation')
            button.setCheckable(True)
            button.setAccessibleName(dict(MANAGEMENT_ITEMS)[key])
            button.setMinimumHeight(32)
            button.clicked.connect(lambda _checked=False, tool=key: self._select_management_panel(tool))
            self.management_tool_buttons[key] = button
        layout.addLayout(self.management_tabs)
        self.room_config = QWidget()
        room_layout = QVBoxLayout(self.room_config)
        room_layout.setContentsMargins(0, 0, 0, 0)
        room_layout.addWidget(QLabel("复用原生建房动作编辑器。保存配置后可加入当前多任务。"))
        self.room_config_button = migrated_button("配置房间动作")
        self.room_config_button.clicked.connect(self._configure_room_action)
        room_layout.addWidget(self.room_config_button)
        self.add_room_button = migrated_button("加入当前多任务")
        self.add_room_button.clicked.connect(self._add_room_action)
        room_layout.addWidget(self.add_room_button)
        layout.addWidget(self.room_config)
        self.delay_config = QWidget()
        delay_layout = QVBoxLayout(self.delay_config)
        delay_layout.setContentsMargins(0, 0, 0, 0)
        self.delay_status = QLabel("延迟启动当前工作流。等待期间可取消；F12 同样取消。")
        self.delay_status.setWordWrap(True)
        title = QLabel("启动当前工作流")
        title.setObjectName("CardTitle")
        delay_layout.addWidget(title)
        delay_layout.addWidget(self.delay_status)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(QLabel("等待秒数"))
        self.delay_seconds = QSpinBox()
        self.delay_seconds.setRange(1, 86400)
        self.delay_seconds.setValue(30)
        row.addWidget(numeric_field(self.delay_seconds, "秒"))
        row.addStretch(1)
        delay_layout.addLayout(row)
        self.schedule_button = migrated_button("开始等待")
        self.schedule_button.clicked.connect(self._schedule_task)
        self.schedule_button.setObjectName("Primary")
        self.schedule_button.setAccessibleName("开始等待启动当前工作流")
        self.cancel_schedule_button = migrated_button("取消等待")
        self.cancel_schedule_button.clicked.connect(self._cancel_delayed_task)
        self.cancel_schedule_button.setAccessibleName("取消等待启动")
        delay_actions = FlowLayout()
        delay_actions.addWidget(self.schedule_button)
        delay_actions.addWidget(self.cancel_schedule_button)
        delay_layout.addLayout(delay_actions)
        hint = QLabel("范围 1–86400 秒；任务变化或执行器忙时跳过。到时仍走原工作流保存与运行流程。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        delay_layout.addWidget(hint)
        layout.addWidget(self.delay_config)
        self.recognition_config = QWidget()
        recognition_layout = QVBoxLayout(self.recognition_config)
        recognition_layout.setContentsMargins(0, 0, 0, 0)
        recognition_layout.addWidget(QLabel('调整已保存图像模板的搜索区域。'))
        recognition_button = migrated_button('管理图像识别区域')
        recognition_button.clicked.connect(self._open_recognition_regions)
        recognition_layout.addWidget(recognition_button)
        layout.addWidget(self.recognition_config)
        self.repository_config = QWidget()
        repository_layout = QVBoxLayout(self.repository_config)
        repository_layout.setContentsMargins(0, 0, 0, 0)
        repository_layout.addWidget(QLabel('导入、导出包含脚本和图像资源的原生脚本包。'))
        self.import_script_button = migrated_button('导入脚本包')
        self.import_script_button.clicked.connect(self.scripts_page.import_bundle)
        repository_layout.addWidget(self.import_script_button)
        export_script_button = migrated_button('导出当前脚本包')
        export_script_button.clicked.connect(self.scripts_page.export_bundle)
        repository_layout.addWidget(export_script_button)
        layout.addWidget(self.repository_config)
        self.management_panels = {'rooms': self.room_config, 'delay': self.delay_config,
                                  'recognition': self.recognition_config,
                                  'repository': self.repository_config}
        layout.addStretch(1)
        self.management_scroll = self._scroll(self.management_body)
        self.management_scroll.setAccessibleName("管理工具工作区")
        self.management_scroll.viewport().installEventFilter(self)
        self.management_body.installEventFilter(self)
        self._select_management_panel('delay')
        self._reflow_management_tools()
        return self.management_scroll

    def _open_recognition_regions(self):
        from .template_regions import TemplateRegionsDialog
        self._manage_template_regions(TemplateRegionsDialog)

    def _schedule_task(self):
        if not self._can_change_task():
            self.banner.show_message('当前执行器正忙，请结束任务后再安排延迟启动。', 'warning')
            return
        session = self.context.workflow_session
        if session is None or not (session.steps or session.is_python_source):
            self.banner.show_message('请先在任务工作台保存预设，或打开多任务工作流。', 'warning')
            return
        self._scheduled_session = session
        self._scheduled_snapshot = session.snapshot()
        self._delay_timer.start(self.delay_seconds.value() * 1000)
        msg = f'{self.delay_seconds.value()} 秒后启动「{session.workflow.name}」；F12 取消。'
        self.delay_status.setText(msg)
        if hasattr(self, 'management_hub'):
            self.management_hub.delay_status.setText(msg)
        self._update_controls()

    def _cancel_delayed_task(self):
        self._delay_timer.stop()
        self._scheduled_session = None
        self._scheduled_snapshot = None
        self.delay_status.setText('延迟启动已取消。')
        if hasattr(self, 'management_hub'):
            self.management_hub.delay_status.setText('延迟启动已取消。')
        self._update_controls()

    def _run_delayed_task(self):
        session, snapshot = self._scheduled_session, self._scheduled_snapshot
        self._scheduled_session = None
        self._scheduled_snapshot = None
        self._delay_timer.stop()
        if session is None:
            return
        if session is not self.context.workflow_session or session.snapshot() != snapshot:
            self.delay_status.setText('任务已变化，已跳过延迟启动。')
        elif not self._can_change_task():
            self.delay_status.setText('执行器正忙，已跳过延迟启动。')
        else:
            self._show_task('workflow')
            started = self.workflows_page._run_all()
            self.delay_status.setText('已启动工作流。' if started else '工作流未启动，请查看日志。')
        self._update_controls()

    def _add_room_action(self):
        from macroflow.services.actions import action_defaults
        session = self.context.workflow_session
        if not self._can_change_task() or session is None or session.is_python_source:
            self.banner.show_message('请先打开可编辑的原生多任务工作流。', 'warning')
            return
        action = self.context.settings.get('task_workbench_room_action') or action_defaults('ssjj_create_and_join_room')
        session.add_step({'kind': 'script', 'action': action, 'repeats': 1})
        self.workflows_page._bind_session(session, warn=False)
        self.select_page('workflows')

    def _configure_room_action(self):
        from .action_editor import ActionDialog
        from macroflow.services.actions import action_defaults
        action = self.context.settings.get('task_workbench_room_action') or action_defaults('ssjj_create_and_join_room')
        dialog = ActionDialog(self, action, module_objects=self.context.module_objects)
        if dialog.exec() == QDialog.Accepted:
            self.context.settings['task_workbench_room_action'] = dialog.value()
            self.context.save_settings()

    def _open_room_plugin_settings(self, key='adventure'):
        self.select_page('plugins')
        self.plugins_page.select_plugin('adventure' if key == 'adventure_rooms' else key)

    def open_server_shortcut(self, key: str) -> None:
        """Open a server-protocol direct tool or the minimap red-door editor."""
        if key == 'adventure':
            from .adventure_dialog import open_adventure_window
            open_adventure_window(self.context, self)
        elif key == 'rewards':
            from .rewards_dialog import open_rewards_window
            open_rewards_window(self.context, self)
        elif key == 'homeland':
            from .homeland_dialog import open_homeland_window
            open_homeland_window(self.context, self)
        elif key == 'rift':
            from .ssjj_rift_dialog import open_ssjj_rift_window
            open_ssjj_rift_window(self.context, self)
        elif key == 'warehouse':
            self.select_page('plugins')
            self.plugins_page.select_plugin('warehouse')
        elif key == 'accounts':
            self.select_page('accounts', management=True)
        elif key == 'room':
            self._configure_room_action()
        elif key == 'minimap':
            from macroflow.services import autoroute_defaults
            from .action_editor import ActionDialog

            defaults = autoroute_defaults.get_defaults(self.context.settings)
            action = autoroute_defaults.new_navigation_action(self.context.settings)
            if not action.get('map_id'):
                action['map_id'] = 100001
            dialog = ActionDialog(self, action, module_objects=self.context.module_objects)
            if dialog.exec() == QDialog.Accepted:
                updated = dialog.value()
                autoroute_defaults.save_defaults(self.context.settings, 'navigation', updated)
                if 'red_door_no_mob_delay_seconds' in updated and hasattr(self, 'task_workbench'):
                    try:
                        val = round(float(updated['red_door_no_mob_delay_seconds']))
                        self.task_workbench.set_red_door_delay_seconds(val)
                    except (TypeError, ValueError):
                        pass
                self.banner.show_message('已保存默认寻路节点与红门配置。', 'info')

    def _pick_target_window(self):
        self.settings_page._pick_window()

    def _on_workbench_topmost(self, checked):
        self.context.settings['main_window_always_on_top'] = checked
        self.context.save_settings()
        for checkbox in self.settings_page.findChildren(QCheckBox):
            if checkbox.text() == '始终置顶主窗口':
                checkbox.blockSignals(True)
                checkbox.setChecked(checked)
                checkbox.blockSignals(False)
        self._on_always_on_top_changed(checked)

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip(APP_NAME)
        menu = QMenu(self)
        self._tray_actions: dict[str, QAction] = {}
        for item in (
            ("显示工作台", self._show_from_tray),
            None,
            ("开始 / 结束录制", self.toggle_recording),
            ("执行当前脚本", self.run_current),
            ("暂停 / 继续", self.toggle_pause),
            ("停止执行", self.stop_all),
            None,
            ("退出", self.quit_app),
        ):
            if item is None:
                menu.addSeparator()
                continue
            label, handler = item
            action = QAction(label, menu)
            action.triggered.connect(handler)
            menu.addAction(action)
            self._tray_actions[label] = action
        tray.setContextMenu(menu)
        self._tray_menu = menu
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray

    def _on_always_on_top_changed(self, checked: bool) -> None:
        if checked:
            self._auto_minimized = False
        self._execution_window.refresh_topmost()
        if hasattr(self, 'task_workbench'):
            self.task_workbench.topmost_check.blockSignals(True)
            self.task_workbench.topmost_check.setChecked(checked)
            self.task_workbench.topmost_check.blockSignals(False)

    def _wire(self) -> None:
        context = self.context
        context.set_private_desktop_provider(self.settings_page.private_desktop.ensure_desktop)
        self.settings_page.alwaysOnTopChanged.connect(self._on_always_on_top_changed)
        context.dockNoticeRequested.connect(self.dock_status.show_notice)
        context.statusChanged.connect(self._set_status)
        context.noticeRequested.connect(self._show_notice)
        context.overlayRequested.connect(self._show_overlay)
        # The private desktop watcher owns the return key, not its companion GUI.
        if current_workspace() is None:
            context.desktopToggleRequested.connect(
                self.settings_page.toggle_private_desktop, Qt.ConnectionType.QueuedConnection)
        context.playbackEvent.connect(self._track_studio_playback)
        context.playbackEvent.connect(self._on_playback_event)
        context.recordingEvent.connect(self._on_recording_event)
        context.libraryChanged.connect(self._refresh_task_picker)
        context.libraryRefreshChanged.connect(self._update_controls)
        context.scriptChanged.connect(self._refresh_task_picker)
        context.workflowChanged.connect(self._refresh_task_picker)
        self.scripts_page.nameChanged.connect(self._refresh_task_picker)
        self.workflows_page.nameChanged.connect(self._refresh_task_picker)
        self.workflows_page.runAvailabilityChanged.connect(self._update_controls)
        self.workflows_page.runPresentationChanged.connect(self._update_controls)
        self.workflows_page.openLogRequested.connect(self._open_log_message)

    # ---- navigation ---------------------------------------------------
    def select_page(self, key: str, *, management: bool = False) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        previous_page = self.stack.currentWidget() if hasattr(self.stack, "currentWidget") else None
        self._current_route = key
        if key in TASK_PAGES:
            self._show_task(TASK_PAGES[key])
        self.stack.setCurrentWidget(page)
        active_key = 'management' if management else key
        for route, button in self.nav_buttons.items():
            button.setChecked(route == active_key)
        self.management_button.setVisible(management)
        self.back_button.hide()
        self.page_breadcrumb.setText('管理' if management else dict(NAV_ITEMS).get(key, '管理'))
        self.setWindowTitle(f"{dict(NAV_ITEMS).get(key, '管理')} · {APP_NAME}")
        self._update_navigation_density(self.width())
        self._update_controls()
        if hasattr(self, "_nav_indicator"):
            self._nav_indicator.move_to(self.nav_buttons.get(active_key))
        if previous_page is not page and isinstance(page, QWidget):
            animate_page_enter(page)

    def current_key(self) -> str:
        return self._current_route

    # ---- quick actions ------------------------------------------------
    def toggle_recording(self) -> None:
        self.scripts_page.toggle_recording()

    def run_current(self) -> None:
        if not self._can_change_task():
            self.banner.show_message("请等当前任务结束后再运行脚本。", "warning")
            return
        self._last_status = ""
        if self._scheduled_session is not None:
            self._cancel_delayed_task()
        if self.current_key() == "home":
            started = self.task_workbench.run_task()
        elif self.task_kind == "workflow":
            started = self.workflows_page._run_all()
        else:
            started = self.scripts_page.run_all()
        if not started and not self.context.playback.running:
            if self._last_status:
                self.banner.show_message(self._last_status, "warning")

    def toggle_pause(self) -> None:
        self.context.toggle_pause()

    def stop_all(self) -> None:
        self._cancel_delayed_task()
        self.context.stop()

    def _confirm_stop(self) -> None:
        dialog = confirmation_dialog(self, "停止本次执行？", "已产生的运行记录仍可在日志中查看。", confirm_text="停止执行")
        confirmed = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        if confirmed:
            self.stop_all()

    def _open_command_palette(self) -> None:
        commands = [StudioCommand(page, f"打开{label}", "页面", icon)
                    for (page, label), icon in zip(NAV_ITEMS, NAV_ICONS, strict=True)]
        commands.append(StudioCommand("accounts", "打开生死狙击多账号直登", "账号", tabler_icon("device-desktop")))
        commands.append(StudioCommand("error", "定位最近错误日志", "诊断", tabler_icon("history")))
        if self.task_run_button.isEnabled():
            commands.append(StudioCommand("run", "运行当前任务", "执行", tabler_icon("player-play")))
        if self.task_pause_button.isEnabled():
            commands.append(StudioCommand("pause", "暂停或继续执行", "执行", tabler_icon("player-pause")))
        dialog = CommandPalette(tuple(commands), self)
        self.command_palette = dialog
        dialog.accepted.connect(lambda: self._dispatch_studio_command(dialog.command))
        anchor = self.mapToGlobal(QPoint((self.width() - dialog.width()) // 2, 48))
        dialog.move(anchor)
        dialog.open()

    def _dispatch_studio_command(self, command: str) -> None:
        if command == "error":
            self._open_log_message("")
        elif command == "run" and self.task_run_button.isEnabled():
            self.run_current()
        elif command == "pause" and self.task_pause_button.isEnabled():
            self.toggle_pause()
        elif command in self.pages:
            self.select_page(command)

    def _open_log_message(self, text: str) -> None:
        self.select_page("logs")
        if text:
            self.logs_page.focus_message(text)
        else:
            self.logs_page.focus_latest_error()

    def _track_studio_playback(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        workflow = event.get("workflow_id") is not None
        if kind == "started":
            self._execution_kind = "workflow" if workflow else "script"
        elif kind == "workflow_recovery" and workflow:
            session = self.context.workflow_session
            if session is not None and event["workflow_id"] == id(session.workflow):
                self._execution_kind = "workflow"
        if self._execution_kind == "script" and not workflow:
            self._script_execution.apply(event)

    # ---- notices ------------------------------------------------------
    def _manage_template_regions(self, dialog_class) -> None:
        dialog = dialog_class(self.context, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.apply()
            self._show_notice("模板区域已保存。", title="模板区域", duration_ms=5000)

    def _show_notice(self, text: str, title: str, duration_ms: int) -> None:
        body = f"{title} · {text}" if title and title != APP_NAME else text
        duration_ms = duration_ms or 4500
        self.banner.show_message(body, "info", duration_ms)
        # 录制时主窗口已移到任务栏，同一提示也放进任务栏缩略图标题。
        if self._auto_minimized:
            self.setWindowTitle(f"{APP_NAME} · {body}"[:120])
            return
        # 主窗口被覆盖时，沿用托盘通知。
        if self.tray is not None and not self.isActiveWindow():
            self.tray.showMessage(title or APP_NAME, text, QSystemTrayIcon.Information,
                                  min(int(duration_ms), 10000))

    def _show_overlay(self, x: int, y: int, width: int, height: int, label: str,
                      key: str = "") -> None:
        from macroflow.ui.qt.screen import flash_region

        flash_region([x, y, width, height], label or "识别区域", key=key)

    # ---- playback -----------------------------------------------------
    def _ensure_mini(self) -> ExecutionMiniWindow | None:
        """两个小窗开关都关着时不建窗口，到真正要用时再建。

        建出来的窗口是独立顶层窗口，哪怕不显示也要挂在桌面上；开关关着还
        建，等于给用户多一个看不见的浮窗。
        """
        if self.mini is not None:
            return self.mini
        settings = self.context.settings
        if not (bool(settings.get("execution_mini_enabled", True))
                or bool(settings.get("mini_window_enabled", True))):
            return None
        self.mini = ExecutionMiniWindow(self.context, parent=self)
        return self.mini

    def _on_playback_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        self.navigation_minimap.handle_event(event)
        if kind == 'stopped' and self._scheduled_session is not None:
            self._cancel_delayed_task()
        self._execution_window.handle(event)
        mini = self.mini
        if companion_workspace() is None and private_desktop_enabled(getattr(self.context, "settings", None) or {}):
            if mini is not None and not self.context.recording.running:
                mini.hide()
            private_mini = getattr(self, "_private_mini", None)
            if private_mini is None:
                private_mini = self._private_mini = PrivateMiniBridge(self.context)
            private_mini.handle_event(event)
        else:
            private_mini = getattr(self, "_private_mini", None)
            if private_mini is not None and kind == "started":
                private_mini.handle_event({"kind": "stopped"})
            if kind == "started":
                if bool(self.context.settings.get("execution_mini_enabled", True)):
                    mini = self._ensure_mini()
                else:
                    if mini is not None:
                        mini.hide()
                    mini = None
                if mini is not None:
                    mini.set_recording(False)
                    mini.show_for(
                        str(event.get("text") or event.get("label") or "正在执行"),
                        "准备目标窗口",
                        workflow_id=event.get("workflow_id"), workflow_run=event.get("workflow_run"),
                    )
            elif kind in ("finished", "stopped"):
                if mini is not None and not self.context.recording.running:
                    mini.hide()
            elif mini is not None and mini.isVisible() and not self.context.recording.running:
                mini.update_playback(event)
        self._update_controls()
        if kind == "started":
            QTimer.singleShot(0, self._update_controls)
        elif kind == "finished" and self.context.playback.running:
            QTimer.singleShot(150, self._update_controls)

    def _on_recording_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        mini = self.mini
        if kind == "recording_started":
            if not self.context.settings.get('main_window_always_on_top', False):
                self._move_away_for_task()
            if bool(self.context.settings.get("mini_window_enabled", True)):
                mini = self._ensure_mini()
                if mini is not None:
                    mini.set_recording(True)
                    mini.show_for("脚本录制中", "0 个动作 · F8 结束录制")
            elif mini is not None:
                mini.hide()
        elif kind == "recording_progress":
            if mini is not None and mini.isVisible():
                count = event.get("count")
                if count is None:
                    count = len(event.get("actions") or [])
                mini.update_action(f"{int(count)} 个动作 · F8 结束录制")
        elif kind in ("recording_stopped", "recording_discarded"):
            if mini is not None:
                if not self.context.playback.running:
                    mini.hide()
                    self._restore_after_task()
                mini.set_recording(False)
        self._update_controls()

    def _move_away_for_task(self) -> None:
        """把主界面移出桌面，别挡住正在录制/执行的窗口。

        录制是在**别的窗口上**做键鼠操作：主界面留在屏幕上既挡住要录的内容，点
        到它自己的那几下也会被录进脚本（Tk 版一直这么做，见
        src/macroflow/ui/app/tray.py 的 _hide_main_for_recording）。Qt 版原来只在
        录制开始时弹一个小窗，主界面原地不动。
        """
        if self._auto_minimized or self.isMinimized() or not self.isVisible():
            return
        self.showMinimized()
        self._auto_minimized = True

    def _restore_after_task(self) -> None:
        """任务结束：主界面回到桌面（Tk 版同样无条件恢复）。"""
        if not self._auto_minimized:
            return
        self._auto_minimized = False
        self.showNormal()
        self.setWindowTitle(f"{dict(NAV_ITEMS).get(self.current_key(), '管理')} · {APP_NAME}")

    def _update_controls(self) -> None:
        running = self.context.playback.running
        recording = self.context.recording.running
        if hasattr(self, "task_combo"):
            paused = bool(self.context.playback.paused)
            workflow = self.workflows_page
            paused = paused or workflow.run_paused
            kind = self._execution_kind or self.task_kind
            playback_phase = "paused" if paused else "running" if running or workflow.can_stop else "idle"
            detail = ""
            position = ""
            if recording:
                kind, phase = "recording", "recording"
            elif kind == "workflow" and workflow.run_state.phase != "idle":
                phase = workflow.run_state.phase
                position, detail = workflow.run_state.position, workflow.run_state.detail
            elif kind == "script" and self._script_execution.phase != "idle":
                phase = self._script_execution.phase
                detail = self._script_execution.detail
            else:
                phase = playback_phase
            label = PHASE_LABELS[phase]
            if self.phase_label.property("phase") != phase:
                self.phase_label.setProperty("phase", phase)
                self.phase_label.setText(label)
                self.phase_label.style().unpolish(self.phase_label)
                self.phase_label.style().polish(self.phase_label)
            if hasattr(self, "dock_phase_pill") and self.dock_phase_pill.property("phase") != phase:
                self.dock_phase_pill.setProperty("phase", phase)
                self.dock_phase_pill.setText(label)
                self.dock_phase_pill.style().unpolish(self.dock_phase_pill)
                self.dock_phase_pill.style().polish(self.dock_phase_pill)
            if hasattr(self, "dock_pulse"):
                self.dock_pulse.set_phase(phase)
            status = " · ".join(piece for piece in (label, position or detail) if piece)
            if self._scheduled_session is not None and phase == 'idle':
                status = f'等待启动 · {self._scheduled_session.workflow.name}'
            elif phase == 'idle' and not (position or detail):
                status = '选择脚本或点击后台直连快捷执行'
            if self.dock_status.text() != status:
                self.dock_status.setText(status)
                self.dock_status.setToolTip(status)
            if hasattr(self, "conn_pill"):
                bound = bool(getattr(self.context, "bound_window", None))
                conn_text = "● 客户端已挂接" if bound else "○ 未绑定窗口"
                if self.conn_pill.text() != conn_text or self.conn_pill.property("connected") != bound:
                    self.conn_pill.setText(conn_text)
                    self.conn_pill.setProperty("connected", bound)
                    self.conn_pill.style().unpolish(self.conn_pill)
                    self.conn_pill.style().polish(self.conn_pill)
            progress = workflow.run_state.progress_percent if kind == "workflow" else 0
            self.run_progress.setValue(progress)
            if hasattr(self, "dock_progress"):
                self.dock_progress.setValue(progress if (kind == "workflow" and workflow.run_state.total > 0) else 0)
            self.run_strip.setVisible(kind == "workflow" and workflow.run_state.total > 0)
            can_run = workflow.can_run if self.task_kind == "workflow" else self.context.script_session is not None
            can_switch = self._can_change_task()
            can_pause = phase in {"running", "paused", "recovering"} and bool(running or workflow.can_pause)
            can_stop = recording or (phase in {"running", "paused", "recovering"}
                                     and bool(running or workflow.can_stop))
            home = self.pages.get('home')
            if home is not None:
                home.set_execution_state(phase, '等待启动' if self._scheduled_session is not None and phase == 'idle' else label,
                                         status if self._scheduled_session is not None and phase == 'idle' else
                                         ' · '.join(piece for piece in (position, detail) if piece))
                home.update_availability(can_switch)
                if self.current_key() == 'home':
                    can_run = home.can_run
            self.task_run_button.setEnabled(can_switch and can_run)
            self.task_run_button.setVisible(True)
            self.task_pause_button.setEnabled(can_pause)
            self.task_pause_button.setVisible(True)
            pause_text = "继续" if paused else "暂停"
            self.task_pause_button.setText(pause_text)
            self.dock_stop_button.setEnabled(can_stop)
            if self._scheduled_session is not None:
                self.dock_stop_button.setEnabled(True)
            if hasattr(self, 'schedule_button'):
                self.schedule_button.setEnabled(can_switch and self._scheduled_session is None)
                self.cancel_schedule_button.setEnabled(self._scheduled_session is not None)
            self.task_combo.setEnabled(can_switch)
            self.script_type_combo.setEnabled(can_switch)
            self.script_chapter_combo.setEnabled(can_switch and
                                                str(self.script_type_combo.currentData() or "") == MAINLINE_TYPE)
            self.task_file_button.setEnabled(can_switch)
            MainWindow._update_library_refresh_controls(self, can_switch)
            self.script_globals_check.setEnabled(can_switch)
            self.script_save_button.setEnabled(can_switch and self.scripts_page.save_action.isEnabled())
            self.recording_button.setEnabled(recording or (can_switch and
                self.context.script_session is not None and not self.scripts_page._source_document(self.context.script_session)))
            self.debug_button.setEnabled(can_switch and self.context.script_session is not None)
            self.scripts_page.set_editable(can_switch)
        tray = getattr(self, "_tray_actions", None)
        if tray:
            tray["暂停 / 继续"].setEnabled(running)
            tray["停止执行"].setEnabled(running or recording)

    def _toggle_library_refresh(self) -> None:
        if self.context.library_refresh_running:
            self.context.cancel_library_refresh()
        else:
            self.context.start_library_refresh()

    def _update_library_refresh_controls(self, can_switch=None) -> None:
        running = self.context.library_refresh_running
        cancelling = self.context.library_refresh_cancelling
        saving = self.context.script_save_running
        committing = self.context.script_save_committing
        self.workflows_page.setEnabled(not committing)
        self.scripts_page.setEnabled(not committing)
        text = ('正在提交引用，请等待' if committing else '取消中…' if cancelling
                else '正在准备保存，点击取消保存及索引刷新' if saving
                else '正在刷新，点击取消' if running else '刷新')
        self.refresh_tasks_button.setToolTip(text)
        self.refresh_tasks_button.setAccessibleName(text)
        self.refresh_tasks_button.setText('正在提交' if committing else '取消中…' if cancelling else '取消保存' if saving else '取消刷新' if running else '刷新')
        self.refresh_tasks_button.setEnabled(not cancelling and
            (running or (self._can_change_task() if can_switch is None else can_switch)))

    # ---- geometry -----------------------------------------------------
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "task_heading"):
            self._update_navigation_density(event.size().width())

    def _update_navigation_density(self, width: int) -> None:
        wide, compact = width >= 800, width < 800
        self.navigation.setFixedWidth(176 if wide else 52)
        self.shelf.setMinimumHeight(48 if wide else 44)
        self.dock.setMinimumHeight(52)
        for key, button in self.nav_buttons.items():
            button.setText(dict(NAV_ITEMS)[key] if wide else '')
            button.setIconSize(QSize(16, 16))
        if hasattr(self, "nav_group_core"):
            self.nav_group_core.setVisible(wide)
            self.nav_group_gov.setVisible(wide)
            self.nav_divider.setVisible(not compact)
        if hasattr(self, "studio_brand_badge"):
            self.studio_brand_badge.setVisible(not compact)
            self.breadcrumb_sep.setVisible(not compact)
        if hasattr(self, "dock_phase_pill"):
            self.dock_phase_pill.setVisible(not compact)
        if hasattr(self, "conn_pill"):
            self.conn_pill.setVisible(width >= 880)
        self.page_breadcrumb.setVisible(not compact)
        self.command_button.setText('搜索命令、脚本或直连工具  Ctrl+K' if width >= 920 else '命令  Ctrl+K' if wide else '命令')
        self.settings_button.setText('设置' if compact else '软件设置')
        self.run_progress.setFixedWidth(40 if compact else 76)
        if hasattr(self, "_nav_indicator"):
            active_button = next((b for b in self.nav_buttons.values() if b.isChecked()), None)
            self._nav_indicator.move_to(active_button, animate=False)

    def _restore_geometry(self) -> None:
        raw = str(self.context.settings.get("main_window_geometry") or "")
        match = re.match(r"^\s*(\d+)x(\d+)\+(-?\d+)\+(-?\d+)\s*$", raw)
        screen = None
        if match:
            saved = QRect(*(int(match.group(i)) for i in (3, 4, 1, 2)))
            screen = QApplication.screenAt(saved.center())
        screen = screen or self.screen() or QApplication.primaryScreen()
        area = screen.availableGeometry().adjusted(24, 24, -24, -24) if screen else virtual_geometry()
        size = DEFAULT_SIZE.boundedTo(area.size()) if area.isValid() else DEFAULT_SIZE
        minimum = MIN_SIZE.boundedTo(size)
        self.setMinimumSize(minimum)
        width, height = size.width(), size.height()
        if match:
            candidate = QRect(saved.topLeft(), size)
            if area.isValid() and area.intersects(candidate):
                candidate.moveLeft(max(area.left(), min(candidate.left(), area.right() - width + 1)))
                candidate.moveTop(max(area.top(), min(candidate.top(), area.bottom() - height + 1)))
                self.setGeometry(candidate)
                return
        self.resize(width, height)
        if area.isValid():
            self.move(
                area.x() + max(0, (area.width() - width) // 2),
                area.y() + max(0, (area.height() - height) // 2),
            )

    def _save_geometry(self) -> None:
        geometry = self.geometry()
        self.context.settings["main_window_geometry"] = (
            f"{geometry.width()}x{geometry.height()}+{geometry.x()}+{geometry.y()}"
        )
        self.context.save_settings()

    def _set_status(self, text: str) -> None:
        self._last_status = str(text)

    # ---- tray ---------------------------------------------------------
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self) -> bool:
        self._quitting = True
        return self.close()

    def _poll_workspace(self) -> None:
        try:
            action = self._workspace.requested_action()
            if action == "stop":
                # The normal quit path restores desktops and stops independent execution.
                self.quit_app()
            elif action == "activate":
                self.showNormal()
                self.raise_()
                self.activateWindow()
            elif self._workspace.desktop is not None and self._workspace.desktop.workspace_visible():
                self._workspace.desktop.show()
        except Exception as exc:
            self.banner.show_message(f"私有桌面状态更新失败：{exc}", "error")

    # ---- lifecycle ----------------------------------------------------
    def _close_private_desktop(self) -> bool:
        if self.settings_page.private_desktop_switching:
            return False  # The quit guard retries after the switch worker finishes.
        try:
            self.settings_page.private_desktop.close()
        except Exception as exc:
            self.banner.show_message(f"无法关闭私有桌面：{exc}", "error")
            return False
        return True

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.context.reject_script_reference_commit():
            event.ignore()
            return
        self._save_geometry()
        close_action = str(self.context.settings.get("close_action") or "exit")
        if (not self._quitting and close_action == "tray" and self.tray is not None
                and self._workspace is None):
            self.hide()
            self.tray.showMessage(APP_NAME, "已最小化到托盘，双击图标恢复。",
                                  QSystemTrayIcon.Information, 2500)
            event.ignore()
            return
        if self._quit_guard.defer():
            event.ignore()
            return
        if not self.context.close_script_editors():
            event.ignore()
            return
        self._shutdown()
        event.accept()

    def _shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._delay_timer.stop()
        try:
            self.navigation_minimap.shutdown()
            private_mini = getattr(self, "_private_mini", None)
            if private_mini is not None:
                private_mini.shutdown()
            if self.mini is not None:
                self.mini.shutdown()
        finally:
            try:
                self.context.shutdown()
            finally:
                if self.tray is not None:
                    self.tray.hide()

    # ---- startup arguments --------------------------------------------
    def open_script_path(self, path: str) -> bool:
        return self._change_task("script", lambda: self.scripts_page.open_path(path))

    def open_script_reference(self, path: str, action_id: str = "") -> None:
        if self.open_script_path(path) and action_id:
            self.scripts_page.select_action_id(action_id)

    def start_new_script(self) -> None:
        self._change_task("script", self.scripts_page.new_script)

    def edit_module(self, key: str) -> bool:
        self.select_page("modules")
        return self.modules_page.open_key(key)

    def open_recovered_workflow(self, path: str) -> None:
        try:
            session = self.context.restore_recovery_file(path)
        except Exception as exc:
            self.banner.show_message(str(exc), "error", 8000)
            return
        # 恢复快照替换了编辑器里那份文档（通常是上次退出留下的草稿），连同一次
        # 启动的 --open-script 也会被换走，转交给脚本页处理未保存的修改。
        self.scripts_page.adopt_document_replace()
        self.context.adopt_recovery_workflow()
        self.workflows_page.restore(session)
        self.select_page("workflows")
        self.banner.show_message(
            ("已恢复中断的工作流：屏幕恢复后将自动从第 1 步继续；F12 取消。"
             if self.context.recovery.armed else "已打开中断的工作流。自动重跑已停止，可检查后手动运行。"),
            "warning", 10000,
        )

    def apply_startup_args(self, args: list[str]) -> None:
        # 恢复要先把编辑器接过去：它换掉的是启动时恢复出来的草稿，而这一串参数
        # 里的 --open-script 是另外一次点击带来的（新窗口复用/Tk 侧转发），顺序
        # 反了会先打开脚本、再被恢复那份顶掉。
        recovery = [
            i for i, arg in enumerate(args) if arg == "--recover-workflow" and i + 1 < len(args)
        ]
        ordered = recovery + [
            i for i in range(len(args)) if not (i - 1 in recovery or i in recovery)
        ]
        for index in ordered:
            arg = args[index]
            value = args[index + 1] if index + 1 < len(args) else ""
            if arg == "--open-script" and value:
                self.open_script_path(value)
                continue
            if arg == "--edit-module" and value:
                if not self.edit_module(value):
                    self.banner.show_message(f"找不到模块 {value}。", "warning", 6000)
                continue
            if arg == "--recover-workflow" and value:
                self.open_recovered_workflow(value)
                continue
            if arg == "--new-script":
                self.start_new_script()


def run(argv: list[str] | None = None, *, startup=None) -> int:
    args = list(sys.argv if argv is None else argv)
    from macroflow.ui.qt.startup import begin_startup

    if startup is None:
        app, startup = begin_startup(args)
        startup.complete('imports')
    else:
        app = QApplication.instance()
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    context = AppContext(startup=startup)
    startup.complete('services')
    apply_theme(app, context.settings.get(FONT_SCALE_KEY))
    startup.complete('runtime')
    window = MainWindow(context, startup=startup)
    window.show()
    startup.complete('shown')
    window._execution_window.refresh_topmost()
    # 启动进度条是置顶的，主窗刚 show 出来会被它压在下面；把它抬到最前并请求一次
    # 前台焦点。持续置顶由上面的已保存设置控制。
    window.raise_()
    window.activateWindow()
    startup.complete('topmost')
    window.apply_startup_args(args[1:])
    startup.complete('arguments')
    app.aboutToQuit.connect(window._shutdown)
    startup.complete('events')
    startup.complete('ready')
    app.setQuitOnLastWindowClosed(True)
    startup.close()
    workspace = current_workspace()
    if workspace is not None:
        workspace.ready()
    return int(app.exec())
