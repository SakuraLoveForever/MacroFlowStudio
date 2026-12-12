"""Compact Rem execution client: pick a script/workflow and run it."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.core.bundles import export_bundle, import_bundle
from macroflow.execution.background_policy import private_desktop_enabled
from macroflow.execution.workspace_instance import companion_workspace
from macroflow.services.activation import activation_settings, activation_signature
from macroflow.services.execution_preview import execution_preview
from macroflow.ui.app.constants import APP_NAME
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.execution_mini import ExecutionMiniWindow
from macroflow.ui.qt.navigation_minimap_overlay import NavigationMinimapOverlay
from macroflow.ui.qt.execution_window import ExecutionWindowPolicy
from macroflow.ui.qt.private_mini import PrivateMiniBridge
from macroflow.ui.qt.pages.logs import LogsPage
from macroflow.ui.qt.quit_guard import PrivateRiftQuitGuard
from macroflow.ui.qt.screen import WindowPickerDialog
from macroflow.ui.qt.theme import app_icon, apply_theme
from macroflow.ui.qt.widgets.common import (
    Card,
    NoticeBanner,
    PageHeader,
    danger_button,
    ghost_button,
    primary_button,
    standard_button,
)


class RunnerWindow(QMainWindow):
    """Small execution cockpit; it shares the same services as the Studio."""

    def __init__(self, context: AppContext | None = None, parent: QWidget | None = None, *, startup=None):
        super().__init__(parent)
        self.context = context or AppContext(startup=startup)
        if startup is not None:
            startup.complete('services')
        self._shutting_down = False
        self._quit_guard = PrivateRiftQuitGuard(self, self.close)
        self._execution_window = ExecutionWindowPolicy(self, self.context)
        self.setWindowTitle(f"{APP_NAME} 执行端")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(520, 560)

        body = QWidget()
        body.setObjectName("PageRoot")
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)
        self.header = PageHeader("执行端", "选择脚本或工作流后直接运行，不需要打开编辑器。")
        layout.addWidget(self.header)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)

        self.tabs = QTabWidget()
        if startup is not None:
            startup.complete('runner_shell')
        self.tabs.addTab(self._build_run_tab(), "执行")
        if startup is not None:
            startup.complete('runner_library')
        self.logs = LogsPage(self.context)
        self.tabs.addTab(self.logs, "日志")
        layout.addWidget(self.tabs, 1)
        self.setCentralWidget(body)
        if startup is not None:
            startup.complete('runner_logs')

        self.mini = ExecutionMiniWindow(self.context, parent=self)
        self._private_mini: PrivateMiniBridge | None = None
        self.navigation_minimap = NavigationMinimapOverlay(self.context, parent=self)
        if startup is not None:
            startup.complete('runner_mini')
        self.context.playbackEvent.connect(self._on_playback)
        self.context.libraryChanged.connect(self.refresh_library)
        self.context.workflowChanged.connect(self._refresh_preview)
        self.context.bindingChanged.connect(self._refresh_binding)
        self.context.statusChanged.connect(self.status.setText)
        self.context.noticeRequested.connect(self._show_notice)
        self.context.overlayRequested.connect(self._show_overlay)
        if startup is not None:
            startup.complete('wiring')
        self._restore_geometry()
        if startup is not None:
            startup.complete('geometry')
        self.refresh_library()
        self._refresh_binding()
        self._sync_activation_row()
        if startup is not None:
            startup.complete('runner_state')
        self.context.scriptChanged.connect(self._sync_activation_row)
        self.context.desktopToggleRequested.connect(
            self.context.request_game_desktop_toggle, Qt.ConnectionType.QueuedConnection)
        self.context.start_hotkeys()
        # 执行端从热键或双击开始跑脚本/工作流，与主窗口一样要把定时插件武装起来；
        # 漏了这一步，执行端里已启用的定时插件永远不会被检查。
        self.context.playbackEvent.connect(self._sync_interval_plugins)
        if startup is not None:
            startup.complete('hotkeys')

    # ---- ui -----------------------------------------------------------
    def _build_run_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 8, 2, 2)
        layout.setSpacing(10)

        library_card = Card("脚本与工作流", "双击运行；数据来自 scripts/ 与 workflows/。")
        self.library = QListWidget()
        self.library.setMinimumHeight(150)
        self.library.itemDoubleClicked.connect(lambda _item: self.run_selected())
        self.library.currentItemChanged.connect(lambda *_args: self._refresh_preview())
        library_card.add(self.library, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(standard_button("导入包", self.import_bundle))
        buttons.addWidget(ghost_button("导出选中", self.export_selected))
        buttons.addWidget(ghost_button("刷新", self.refresh_library))
        buttons.addStretch(1)
        holder = QWidget()
        holder.setLayout(buttons)
        library_card.add(holder)
        layout.addWidget(library_card, 1)

        preview_card = Card("执行内容预览", "选中后显示将要执行的脚本行或工作流步骤。")
        self.preview_table = QTableWidget(0, 4)
        self.preview_table.setHorizontalHeaderLabels(["行", "类型", "内容", "执行前等待"])
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        self.preview_table.setMinimumHeight(140)
        preview_card.add(self.preview_table, 1)
        layout.addWidget(preview_card, 1)

        options_card = Card("执行选项")
        row = QHBoxLayout()
        row.addWidget(QLabel("重复次数"))
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setRange(1, 999999)
        self.repeat_spin.setValue(int(self.context.settings.get("repeat", 1) or 1))
        self.repeat_spin.valueChanged.connect(self._set_repeat)
        row.addWidget(self.repeat_spin)
        self.focus_check = QCheckBox("强制专注")
        self.focus_check.setChecked(bool(self.context.settings.get("focus_mode_enabled", False)))
        self.focus_check.toggled.connect(
            lambda value: self._set("focus_mode_enabled", bool(value)))
        row.addWidget(self.focus_check)
        self.activate_check = QCheckBox("激活目标窗口")
        self.activate_check.setChecked(
            bool(self.context.settings.get("activate_target_enabled", True)))
        self.activate_check.toggled.connect(
            lambda value: self._set("activate_target_enabled", bool(value)))
        row.addWidget(self.activate_check)
        row.addStretch(1)
        holder = QWidget()
        holder.setLayout(row)
        options_card.add(holder)

        bind_row = QHBoxLayout()
        bind_row.addWidget(QLabel("目标窗口"))
        self.bind_label = QLabel(self.context.bound_title)
        self.bind_label.setWordWrap(True)
        bind_row.addWidget(self.bind_label, 1)
        bind_row.addWidget(standard_button("绑定", self.pick_window))
        bind_row.addWidget(ghost_button("清除", lambda: self.context.bind_window(None)))
        holder = QWidget()
        holder.setLayout(bind_row)
        options_card.add(holder)

        pre_row = QHBoxLayout()
        self.activation_check = QCheckBox("启用前置窗口")
        self.activation_check.setToolTip(
            "运行前先激活脚本中保存的前置窗口，适合需要先切到游戏客户端的脚本。")
        self.activation_check.toggled.connect(self._apply_activation_toggle)
        pre_row.addWidget(self.activation_check)
        self.activation_label = QLabel("跟随目标窗口")
        self.activation_label.setObjectName("Muted")
        pre_row.addWidget(self.activation_label, 1)
        pre_row.addWidget(standard_button("选择", self.pick_activation_window))
        pre_row.addWidget(ghost_button("跟随目标", self.clear_activation_window))
        pre_row.addWidget(QLabel("间隔（ms）"))
        self.activation_interval = QSpinBox()
        self.activation_interval.setRange(0, 86400000)
        self.activation_interval.editingFinished.connect(self._apply_activation_interval)
        pre_row.addWidget(self.activation_interval)
        holder = QWidget()
        holder.setLayout(pre_row)
        options_card.add(holder)
        layout.addWidget(options_card)

        controls = QHBoxLayout()
        self.run_button = primary_button("▶ 运行", self.run_selected)
        self.pause_button = standard_button("暂停 / 继续", self.context.toggle_pause)
        self.stop_button = danger_button("停止 F12", self.context.stop)
        controls.addWidget(self.run_button)
        controls.addWidget(self.pause_button)
        controls.addWidget(self.stop_button)
        controls.addStretch(1)
        holder = QWidget()
        holder.setLayout(controls)
        layout.addWidget(holder)

        self.status = QLabel("就绪")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._update_controls()
        return page

    # ---- data ---------------------------------------------------------
    @Slot(str, str, int)
    def _show_notice(self, text: str, title: str, duration_ms: int) -> None:
        body = f"{title} · {text}" if title and title != APP_NAME else text
        self.banner.show_message(body, "info", duration_ms or 4500)

    def refresh_library(self) -> None:
        selected = self.selected_entry()
        self.library.clear()
        for item in self.context.library:
            if item.kind not in ("script", "workflow"):
                continue
            label = ("工作流 · " if item.kind == "workflow" else "脚本 · ") + item.name
            entry = QListWidgetItem(label)
            entry.setData(Qt.UserRole, (item.kind, str(item.path)))
            self.library.addItem(entry)
            if selected and selected == (item.kind, str(item.path)):
                self.library.setCurrentItem(entry)
        if self.library.count() == 0:
            placeholder = QListWidgetItem("还没有可执行的脚本或工作流")
            placeholder.setFlags(Qt.NoItemFlags)
            self.library.addItem(placeholder)
            self.library.setCurrentItem(placeholder)
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        table = getattr(self, "preview_table", None)
        if table is None:
            return
        table.setRowCount(0)
        entry = self.selected_entry()
        if entry is None:
            return
        kind, path = entry
        try:
            rows = execution_preview(kind, path, self.context.module_objects)
        except Exception as exc:  # noqa: BLE001 - shown in the table instead of crashing
            table.setRowCount(1)
            table.setItem(0, 0, QTableWidgetItem("—"))
            table.setItem(0, 1, QTableWidgetItem("读取失败"))
            table.setItem(0, 2, QTableWidgetItem(str(exc)))
            table.setItem(0, 3, QTableWidgetItem(""))
            return
        table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, text in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(text))

    def selected_entry(self) -> tuple[str, str] | None:
        item = self.library.currentItem() if hasattr(self, "library") else None
        if item is None:
            return None
        data = item.data(Qt.UserRole)
        if not isinstance(data, tuple):
            return None
        return str(data[0]), str(data[1])

    def _set(self, key: str, value) -> None:
        self.context.settings[key] = value
        self.context.save_settings()

    def _set_repeat(self, value: int) -> None:
        self._set("repeat", int(value))

    # ---- actions ------------------------------------------------------
    def run_selected(self) -> None:
        entry = self.selected_entry()
        if entry is None:
            self.banner.show_message("先选择一个脚本或工作流。", "warning")
            return
        if self.context.playback.running:
            self.banner.show_message("正在执行，先停止当前任务。", "warning")
            return
        kind, path = entry
        try:
            if kind == "workflow":
                session = self.context.open_workflow(path)
                started = self.context.start_workflow(
                    include_global_modules=True,
                    include_script_globals=bool(
                        self.context.settings.get("partial_script_globals", True)),
                )
                label = session.workflow.name
            else:
                session = self.context.open_script(path)
                started = self.context.start_script()
                label = session.script.name
        except Exception as exc:
            self.banner.show_message(f"打开失败：{exc}", "error", 6000)
            return
        if started:
            self.status.setText(f"正在执行：{label}")
        else:
            self.banner.show_message(self.status.text() or "无法开始执行。", "warning")
        self._update_controls()

    def _activation_session(self):
        if self.context.playback.running:
            return None
        return self.context.script_session

    def _sync_activation_row(self) -> None:
        if not hasattr(self, "activation_check"):
            return
        session = self._activation_session()
        enabled = signature = interval = None
        if session is not None:
            enabled, signature, interval = activation_settings(session.script.settings)
        editable = session is not None
        self.activation_check.setEnabled(editable)
        self.activation_interval.setEnabled(editable)
        if not editable:
            self.activation_check.setChecked(False)
            self.activation_label.setText(
                "执行中，前置窗口设置暂不可修改" if self.context.playback.running
                else "工作流按各步骤脚本保存的前置窗口执行")
            self.activation_interval.setValue(0)
            return
        self.activation_check.setChecked(bool(enabled))
        self.activation_label.setText(
            (signature.get("process_name") or signature.get("title", "")) if signature else "跟随目标窗口")
        self.activation_interval.setValue(int(interval or 0))

    def pick_activation_window(self) -> None:
        session = self._activation_session()
        if session is None:
            return
        dialog = WindowPickerDialog(self, allow_saved_processes=True)
        if dialog.exec() != dialog.Accepted:
            return
        signature = activation_signature(dialog.selected)
        if signature is None:
            return
        session.checkpoint()
        session.script.settings["activation_window"] = signature
        session.script.settings["activation_window_enabled"] = True
        session.script.settings["activation_window_configured"] = True
        self.context.scriptChanged.emit()
        self._sync_activation_row()
        self.banner.show_message("已设置前置窗口，运行时会先激活它。", "success", 5000)

    def clear_activation_window(self) -> None:
        session = self._activation_session()
        if session is None:
            return
        session.checkpoint()
        session.script.settings["activation_window"] = None
        session.script.settings["activation_window_enabled"] = False
        session.script.settings["activation_window_configured"] = True
        self.context.scriptChanged.emit()
        self._sync_activation_row()

    def _apply_activation_toggle(self, checked: bool) -> None:
        session = self._activation_session()
        if session is None:
            return
        session.checkpoint()
        session.script.settings["activation_window_enabled"] = bool(checked)
        session.script.settings["activation_window_configured"] = True
        self.context.scriptChanged.emit()
        self._sync_activation_row()

    def _apply_activation_interval(self) -> None:
        session = self._activation_session()
        if session is None:
            return
        try:
            seconds = self.activation_interval.value() / 1000
            if not 0 <= seconds <= 86400:
                raise ValueError
        except (TypeError, ValueError):
            self._sync_activation_row()
            return
        interval = round(seconds * 1000)
        if interval == int(session.script.settings.get("activation_window_interval_ms", 0) or 0):
            return
        session.checkpoint()
        session.script.settings["activation_window_interval_ms"] = interval
        self.context.scriptChanged.emit()
        self._sync_activation_row()

    def pick_window(self) -> None:
        dialog = WindowPickerDialog(self)
        if dialog.exec() == dialog.Accepted and dialog.selected:
            self.context.bind_window(dialog.selected)

    def _refresh_binding(self) -> None:
        self.bind_label.setText(self.context.bound_title)

    def import_bundle(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        if self.context.playback.running:
            self.banner.show_message("正在执行，先停止再导入。", "warning")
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
                self.context.open_script(entry)
            else:
                self.context.open_workflow(entry)
            self.refresh_library()
            self.banner.show_message("导入完成，请重新绑定本机窗口后执行。", "success", 6000)
            self.context.log(f"[插件] 导入包：{path}")
        except Exception as exc:
            self.banner.show_message(f"导入失败：{exc}", "error", 7000)

    def export_selected(self) -> None:
        if self.context.reject_pending_script_save():
            return
        if self.context.playback.running:
            self.banner.show_message("正在执行，先停止再导出。", "warning")
            return
        entry = self.selected_entry()
        if entry is None:
            self.banner.show_message("先选择一个脚本或工作流。", "warning")
            return
        kind, path = entry
        name = Path(path).stem
        target, _ = QFileDialog.getSaveFileName(
            self, "导出脚本包" if kind == "script" else "导出工作流包",
            str(storage.BASE_DIR / f"{name}.zip"), "MacroFlow 导出包 (*.zip)")
        if not target:
            return
        try:
            if kind == "script":
                script = storage.load_script(Path(path))
                export_bundle(Path(target), script=script, script_path=Path(path))
            else:
                workflow = storage.load_workflow(Path(path))
                export_bundle(Path(target), workflow=workflow)
            self.banner.show_message("导出完成，已包含引用脚本、模块和图片。", "success", 6000)
        except Exception as exc:
            self.banner.show_message(f"导出失败：{exc}", "error", 7000)

    # ---- playback -----------------------------------------------------
    def _on_playback(self, event: dict) -> None:
        kind = str(event.get("kind") or "")
        self.navigation_minimap.handle_event(event)
        self._execution_window.handle(event)
        if companion_workspace() is None and private_desktop_enabled(getattr(self.context, "settings", None) or {}):
            self.mini.hide()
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
                    self.mini.set_recording(False)
                    self.mini.show_for(
                        str(event.get("text") or "正在执行"), "准备目标窗口",
                        workflow_id=event.get("workflow_id"), workflow_run=event.get("workflow_run"),
                    )
                else:
                    self.mini.hide()
            elif kind in ("finished", "stopped"):
                self.mini.hide()
            elif self.mini.isVisible():
                self.mini.update_playback(event)
        self._update_controls()
        self._sync_activation_row()

    def _sync_interval_plugins(self, event: dict) -> None:
        kind = str(event.get("kind") or "")
        if kind == "started":
            self.context.interval_plugins.arm_all()
        elif (kind == "finished" and not self.context._plugin_round
              and event.get("last_run", True)):
            # 定时插件自己那一轮也发 finished：见结束就撤，它触发一次就再也不
            # 会检查（主窗口这条判断在 AppContext._on_playback_event 里）。
            self.context.interval_plugins.disarm_all()

    def _update_controls(self) -> None:
        running = self.context.playback.running
        self.run_button.setEnabled(not running)
        self.pause_button.setEnabled(running)
        self.stop_button.setEnabled(running)

    def _show_overlay(self, x: int, y: int, width: int, height: int, label: str,
                      key: str = "") -> None:
        from macroflow.ui.qt.screen import flash_region

        flash_region([x, y, width, height], label or "识别区域", key=key)

    # ---- lifecycle ----------------------------------------------------
    def apply_startup_args(self, args: list[str]) -> None:
        # 恢复会把工作流文档换掉；先按参数顺序打开脚本的话，那个脚本随后就被
        # 恢复过来的一份顶掉。恢复先做，其余仍按原顺序。
        recovery = [
            i for i, arg in enumerate(args) if arg == "--recover-workflow" and i + 1 < len(args)
        ]
        ordered = recovery + [
            i for i in range(len(args)) if not (i - 1 in recovery or i in recovery)
        ]
        for index in ordered:
            arg = args[index]
            if index + 1 >= len(args):
                break
            path = args[index + 1]
            try:
                if arg == "--recover-workflow":
                    self.context.restore_recovery_file(path)
                    self.context.adopt_recovery_workflow()
                elif arg == "--open-script":
                    self.context.open_script(path)
            except Exception as exc:
                self.banner.show_message(f"打开失败：{exc}", "error", 8000)

    def _restore_geometry(self) -> None:
        raw = str(self.context.settings.get("runner_window_geometry") or "")
        if raw:
            self.setGeometry(*self._parse_geometry(raw))
        else:
            self.resize(620, 700)

    @staticmethod
    def _parse_geometry(raw: str) -> tuple[int, int, int, int]:
        import re

        match = re.match(r"^\s*(\d+)x(\d+)\+(-?\d+)\+(-?\d+)\s*$", raw)
        if not match:
            return (100, 100, 620, 700)
        return (int(match.group(3)), int(match.group(4)),
                int(match.group(1)), int(match.group(2)))

    def closeEvent(self, event) -> None:
        if self.context.reject_script_reference_commit():
            event.ignore()
            return
        if self._quit_guard.defer():
            event.ignore()
            return
        geometry = self.geometry()
        self.context.settings["runner_window_geometry"] = (
            f"{geometry.width()}x{geometry.height()}+{geometry.x()}+{geometry.y()}"
        )
        self.context.save_settings()
        if not self._shutting_down:
            self._shutting_down = True
            self.navigation_minimap.shutdown()
            private_mini = getattr(self, "_private_mini", None)
            if private_mini is not None:
                private_mini.shutdown()
            self.mini.shutdown()
            self.context.shutdown()
        event.accept()


def run(argv: list[str] | None = None, *, startup=None) -> int:
    args = list(sys.argv if argv is None else argv)
    from macroflow.ui.qt.startup import begin_startup

    if startup is None:
        app, startup = begin_startup(args)
        startup.complete('imports')
    else:
        app = QApplication.instance()
    app.setApplicationName(f"{APP_NAME} Runner")
    apply_theme(app)
    startup.complete('runtime')
    window = RunnerWindow(startup=startup)
    startup.complete('interface')
    window.show()
    startup.complete('shown')
    window.apply_startup_args(args[1:])
    startup.complete('arguments')
    app.aboutToQuit.connect(lambda: window.close())
    startup.complete('events')
    startup.complete('ready')
    app.setQuitOnLastWindowClosed(True)
    startup.close()
    return int(app.exec())
