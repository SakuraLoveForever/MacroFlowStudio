"""Settings, shortcut and display-style pages for the Qt shell.

Every control writes straight into AppContext.settings and persists immediately;
there is no Tk variable shim and no second copy of the configuration.
"""
from __future__ import annotations

from ..widgets.dock_notice import NoticeReporter

from ..widgets.numeric import FormLayout as QFormLayout, numeric_field

from pathlib import Path
from threading import Thread
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QGridLayout,
)

from macroflow.core import storage
from macroflow.core.alerts import play_alert
from macroflow.core.resolution import (
    RESOLUTION_STYLES_KEY, SUPPORTED_SCALE_PERCENTS, normalize_resolution_style,
    resolution_styles_from_settings,
)
from macroflow.execution.background_policy import (
    DEFAULT_NO_FOCUS, DEFAULT_PRIVATE_DESKTOP, NO_FOCUS_KEY, PRIVATE_DESKTOP_KEY,
)
from macroflow.input.input_guard import RESERVED_HOTKEY_VKS, KeyCapturer
from macroflow.input.game_window_focus import GAME_FOCUS_KEY
from macroflow.services.feishu_notifications import send_test_message
from macroflow.services.private_desktop import PrivateDesktop
from macroflow.services.autoroute_defaults import get_defaults, new_navigation_action, save_defaults
from macroflow.services.script_properties import ScriptProperty
from macroflow.execution.ssjj_room_catalog import adventure_difficulty_choices, room_entries
from macroflow.ui.qt.execution_mini import MINI_CORNER_KEY, MINI_CORNER_LEFT, MINI_CORNER_RIGHT
from macroflow.ui.qt.hotkeys import (
    HOTKEY_DISALLOWED_NAMES, VK_F7, VK_NAMES, key_to_vk, vk_to_key_name,
)
from macroflow.ui.qt.screen import CoordinateFlashDialog, WindowPickerDialog
from macroflow.ui.qt.theme import FONT_SCALE_KEY, FONT_SCALES, PALETTE, apply_font_scale, normalize_font_scale
from macroflow.ui.qt.widgets.category_pages import CategoryPages, scroll_page
from macroflow.ui.qt.widgets.flow import FlowLayout
from macroflow.ui.qt.widgets.dialog import fit_dialog
from macroflow.ui.qt.widgets.toggle import ToggleSwitch
from macroflow.ui.qt.widgets import Card, PageHeader
from macroflow.ui.app.constants import SCRIPT_CATEGORY_LABELS
from macroflow.ui.qt.widgets.common import ghost_button, icon_button, primary_button, standard_button


def _settings_card(title: str, hint: str = '') -> Card:
    card = Card(title, hint, margins=16)
    card.header.setObjectName('SettingsHeading')
    card.header.layout().setContentsMargins(0, 0, 0, 12)
    card.body.setObjectName('SettingsCardBody')
    card.setStyleSheet(f'''
        QFrame#Card, QFrame#SettingsHeading {{ background: transparent; border: none; }}
        QWidget#SettingsCardBody {{ background: {PALETTE.surface};
            border: 1px solid {PALETTE.border}; border-radius: 8px; }}
        QWidget#SettingsRow {{ border: none; border-bottom: 1px solid {PALETTE.border}; }}
    ''')
    card.body_layout.setContentsMargins(16, 0, 16, 0)
    card.body_layout.setSpacing(0)
    return card


def _setting_row(title: str, description: str, *controls: QWidget, value: QLabel | None = None) -> QWidget:
    """One setting with wrapping labels and a content-sized control group."""
    row = QWidget()
    row.setObjectName('SettingsRow')
    row.setMinimumHeight(48)
    layout = QGridLayout(row)
    layout.setContentsMargins(0, 8, 0, 8)
    layout.setHorizontalSpacing(20)
    layout.setColumnStretch(0, 1)
    words = QWidget()
    labels = QVBoxLayout(words)
    labels.setContentsMargins(0, 0, 0, 0)
    labels.setSpacing(3)
    caption = QLabel(title)
    caption.setWordWrap(True)
    caption.setMinimumWidth(0)
    caption.setTextFormat(Qt.PlainText)
    if controls:
        caption.setBuddy(controls[-1])
    labels.addWidget(caption)
    if description:
        help_text = QLabel(description)
        help_text.setObjectName('Hint')
        help_text.setWordWrap(True)
        help_text.setMinimumWidth(0)
        help_text.setTextFormat(Qt.PlainText)
        labels.addWidget(help_text)
    if value is not None:
        labels.addWidget(value)
    layout.addWidget(words, 0, 0)
    if controls:
        actions = QWidget()
        actions.setMaximumWidth(320)
        flow = FlowLayout(actions, spacing=8)
        for control in controls:
            control.setAccessibleDescription(description)
            flow.addWidget(control)
        layout.addWidget(actions, 0, 1, Qt.AlignRight | Qt.AlignVCenter)
    return row


class _WindowBindingLabel(QLabel):
    """Keep the binding on one line while preserving its complete title."""

    def __init__(self, text):
        self._full_text = text
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def setText(self, text):
        self._full_text = text
        self.setAccessibleName(text)
        self._elide()

    def _elide(self):
        single_line = ' '.join(self._full_text.splitlines())
        visible = self.fontMetrics().elidedText(single_line, Qt.ElideRight, self.contentsRect().width())
        QLabel.setText(self, visible)
        self.setToolTip(self._full_text if visible != self._full_text else '')

    def resizeEvent(self, event):
        QLabel.resizeEvent(self, event)
        self._elide()

    def changeEvent(self, event):
        QLabel.changeEvent(self, event)
        if event.type() == QEvent.FontChange:
            self._elide()


class ScriptDirectoriesDialog(QDialog):
    """Editor for the four script category folders used by save/open dialogs."""

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.setWindowTitle("脚本保存目录")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("每个分类对应一个保存目录；留空则使用默认目录。"))
        form = QFormLayout()
        layout.addLayout(form)
        self._edits: dict[str, QLineEdit] = {}
        for key, setting_key, default in storage.SCRIPT_CATEGORY_DIRS:
            row = QHBoxLayout()
            edit = QLineEdit(str(context.settings.get(setting_key, default)))
            edit.setPlaceholderText(default)
            self._edits[setting_key] = edit
            row.addWidget(edit, 1)
            browse = standard_button("浏览", lambda _checked=False, target=edit: self._browse(target))
            row.addWidget(browse)
            form.addRow(SCRIPT_CATEGORY_LABELS.get(key, key), row)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        fit_dialog(self, width=480)

    def _browse(self, edit: QLineEdit) -> None:
        start = edit.text().strip() or str(storage.BASE_DIR)
        chosen = QFileDialog.getExistingDirectory(self, "选择目录", start)
        if chosen:
            edit.setText(chosen)

    def values(self) -> dict[str, str]:
        return {key: edit.text().strip() for key, edit in self._edits.items()}


class _KeyCapture(QObject):
    """Bridge the low-level capture hook back onto the Qt thread."""

    captured = Signal(int)
    cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._capturer: KeyCapturer | None = None

    def start(self) -> bool:
        if self._capturer is not None:
            return True
        capturer = KeyCapturer(
            on_key=lambda vk: self.captured.emit(int(vk)),
            on_cancel=lambda: self.cancelled.emit(),
        )
        if not capturer.start():
            return False
        self._capturer = capturer
        return True

    def stop(self) -> None:
        capturer, self._capturer = self._capturer, None
        if capturer is not None:
            capturer.stop()


class HotkeyBindingDialog(QDialog):
    def __init__(self, bindings: list[dict], scripts: list, parent=None,
                 index: int | None = None):
        super().__init__(parent)
        self.setWindowTitle("编辑快捷键" if index is not None else "添加快捷键")
        self.setModal(True)
        self._bindings = bindings
        self._index = index
        self._vk = 0
        self._capture = _KeyCapture(self)
        self._capture.captured.connect(self._on_captured)
        self._capture.cancelled.connect(self._on_capture_cancelled)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setReadOnly(True)
        self.key_edit.setPlaceholderText("点击「捕获按键」后按下一个键")
        self.capture_button = standard_button("捕获按键")
        self.capture_button.clicked.connect(self._start_capture)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.capture_button)
        form.addRow("快捷键", key_row)
        self.script_combo = QComboBox()
        for item in scripts:
            self.script_combo.addItem(f"{item.name} · {item.path.name}", str(item.path))
        if self.script_combo.count() == 0:
            self.script_combo.addItem("（没有可用脚本）", "")
        form.addRow("脚本", self.script_combo)
        self.enabled_box = QCheckBox("启用")
        self.enabled_box.setProperty('statusControl', True)
        self.enabled_box.setChecked(True)
        form.addRow("", self.enabled_box)
        layout.addLayout(form)
        self.hint = QLabel("全局键 F6/F7/F8/F9/F10/F7/F12 保留给软件；Shift/Ctrl/Alt 等修饰键不可绑定。")
        self.hint.setWordWrap(True)
        self.hint.setProperty("role", "muted")
        layout.addWidget(self.hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if index is not None and 0 <= index < len(bindings):
            item = bindings[index]
            self._vk = int(item.get("vk") or 0)
            self.key_edit.setText(str(item.get("key") or ""))
            position = self.script_combo.findData(str(item.get("script") or ""))
            if position >= 0:
                self.script_combo.setCurrentIndex(position)
            self.enabled_box.setChecked(bool(item.get("enabled", True)))
        fit_dialog(self)

    def _start_capture(self) -> None:
        self.key_edit.setText("请按键…")
        self.capture_button.setEnabled(False)
        if not self._capture.start():
            self.key_edit.setText("")
            self.capture_button.setEnabled(True)
            QMessageBox.warning(self, "无法捕获", "键盘钩子启动失败，请检查安全软件或管理员权限。")

    def _on_captured(self, vk: int) -> None:
        self._capture.stop()
        self.capture_button.setEnabled(True)
        name = vk_to_key_name(vk)
        if name in HOTKEY_DISALLOWED_NAMES:
            self.key_edit.setText("")
            self._vk = 0
            QMessageBox.warning(self, "按键不可用", f"{name} 是修饰键或系统键，请换一个按键。")
            return
        # F7 不跟 F6/F6/F8/F9/F10/F12 一起走 RESERVED_HOTKEY_VKS（它在专注模式下
        # 单独放开给界面用），但一样是软件占着的键，绑给脚本会和快捷键服务撞车。
        if vk in RESERVED_HOTKEY_VKS or vk == VK_F7:
            self.key_edit.setText("")
            self._vk = 0
            QMessageBox.warning(self, "按键已保留", f"{name} 是软件全局键，不能绑定脚本。")
            return
        self._vk = int(vk)
        self.key_edit.setText(name)

    def _on_capture_cancelled(self) -> None:
        self._capture.stop()
        self.capture_button.setEnabled(True)
        self.key_edit.setText(vk_to_key_name(self._vk) if self._vk else "")

    def _accept(self) -> None:
        script = str(self.script_combo.currentData() or "")
        if not self._vk or not script:
            QMessageBox.warning(self, "请补全", "请先捕获一个按键并选择脚本。")
            return
        for position, item in enumerate(self._bindings):
            if position == self._index:
                continue
            if int(item.get("vk") or 0) == self._vk:
                QMessageBox.warning(self, "按键重复", f"{item.get('key')} 已绑定到其他脚本。")
                return
        self.result_binding = {
            "key": vk_to_key_name(self._vk), "vk": self._vk,
            "script": script, "enabled": self.enabled_box.isChecked(),
        }
        self.accept()

    def done(self, result: int) -> None:
        self._capture.stop()
        super().done(result)


class HotkeyScriptsDialog(QDialog):
    def __init__(self, bindings: list[dict], scripts: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("快捷键脚本")
        self.setModal(True)
        self.resize(620, 420)
        self._bindings = [dict(item) for item in bindings]
        self._scripts = list(scripts)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["快捷键", "脚本", "状态"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, slot in (
            ("添加", self._add), ("编辑", self._edit), ("启用/禁用", self._toggle),
            ("删除", self._remove), ("清空", self._clear),
        ):
            button = standard_button(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        note = QLabel("快捷键脚本在执行时并行播放；再次按下同一个键停止。F12 总会全部停止。")
        note.setWordWrap(True)
        note.setProperty("role", "muted")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()
        fit_dialog(self, width=640, height=460)

    def bindings(self) -> list[dict]:
        return [dict(item) for item in self._bindings]

    def _refresh(self) -> None:
        self.table.setRowCount(len(self._bindings))
        for row, item in enumerate(self._bindings):
            self.table.setItem(row, 0, QTableWidgetItem(str(item.get("key") or "")))
            self.table.setItem(row, 1, QTableWidgetItem(Path(str(item.get("script") or "")).stem))
            enabled = item.get('enabled', True)
            state = QTableWidgetItem("启用" if enabled else "停用")
            state.setBackground(QColor(PALETTE.success_fill if enabled else PALETTE.danger_fill))
            state.setForeground(QColor(PALETTE.text))
            self.table.setItem(row, 2, state)

    def _selected(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _add(self) -> None:
        dialog = HotkeyBindingDialog(self._bindings, self._scripts, self)
        if dialog.exec() == QDialog.Accepted:
            self._bindings.append(dialog.result_binding)
            self._refresh()

    def _edit(self) -> None:
        index = self._selected()
        if index < 0:
            return
        dialog = HotkeyBindingDialog(self._bindings, self._scripts, self, index=index)
        if dialog.exec() == QDialog.Accepted:
            self._bindings[index] = dialog.result_binding
            self._refresh()

    def _toggle(self) -> None:
        index = self._selected()
        if index < 0:
            return
        self._bindings[index]["enabled"] = not self._bindings[index].get("enabled", True)
        self._refresh()

    def _remove(self) -> None:
        index = self._selected()
        if index >= 0:
            del self._bindings[index]
            self._refresh()

    def _clear(self) -> None:
        if not self._bindings:
            return
        if QMessageBox.question(self, "清空快捷键", "确定删除全部快捷键绑定吗？") == QMessageBox.Yes:
            self._bindings = []
            self._refresh()


class ResolutionStyleDialog(QDialog):
    def __init__(self, style: dict | None, hwnd: int | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("分辨率样式")
        self.setModal(True)
        self._hwnd = hwnd
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(str((style or {}).get("name") or "新样式"))
        form.addRow("名称", self.name_edit)
        size_row = QHBoxLayout()
        self.width_spin = QSpinBox()
        self.width_spin.setRange(320, 16384)
        self.height_spin = QSpinBox()
        self.height_spin.setRange(200, 16384)
        self.width_spin.setValue(int((style or {}).get("width") or 1920))
        self.height_spin.setValue(int((style or {}).get("height") or 1080))
        size_row.addWidget(self.width_spin)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.height_spin)
        form.addRow("分辨率", size_row)
        self.refresh_spin = QSpinBox()
        self.refresh_spin.setRange(0, 1000)
        self.refresh_spin.setSuffix(" Hz")
        self.refresh_spin.setValue(int((style or {}).get("refresh_rate") or 0))
        form.addRow("刷新率", numeric_field(self.refresh_spin))
        self.scale_combo = QComboBox()
        for percent in SUPPORTED_SCALE_PERCENTS:
            self.scale_combo.addItem(f"{percent}%", percent)
        position = self.scale_combo.findData(int((style or {}).get("scale_percent") or 100))
        self.scale_combo.setCurrentIndex(max(0, position))
        form.addRow("系统缩放", self.scale_combo)
        layout.addLayout(form)
        read_row = QHBoxLayout()
        read_button = standard_button("读取当前显示器")
        read_button.clicked.connect(self._read_display)
        read_row.addWidget(read_button)
        read_row.addStretch(1)
        layout.addLayout(read_row)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.style: dict[str, Any] | None = None
        fit_dialog(self)

    def _read_display(self) -> None:
        try:
            from macroflow.input.wininput import (
                get_display_resolution_for_window, get_display_scaling_for_window,
            )
            resolution = get_display_resolution_for_window(self._hwnd)
            scaling = get_display_scaling_for_window(self._hwnd)
        except Exception as exc:
            QMessageBox.warning(self, "读取失败", str(exc))
            return
        if resolution is None:
            QMessageBox.information(self, "读取失败", "没有读取到当前显示器分辨率，请绑定目标窗口后重试。")
            return
        width, height, refresh = resolution
        self.width_spin.setValue(int(width))
        self.height_spin.setValue(int(height))
        self.refresh_spin.setValue(int(refresh))
        if scaling:
            position = self.scale_combo.findData(int(scaling))
            if position >= 0:
                self.scale_combo.setCurrentIndex(position)

    def _accept(self) -> None:
        try:
            self.style = normalize_resolution_style({
                "name": self.name_edit.text(),
                "width": self.width_spin.value(),
                "height": self.height_spin.value(),
                "refresh_rate": self.refresh_spin.value(),
                "scale_percent": self.scale_combo.currentData(),
            })
        except ValueError as exc:
            QMessageBox.warning(self, "样式无效", str(exc))
            return
        self.accept()


class ResolutionStylesDialog(QDialog):
    def __init__(self, styles: list[dict], hwnd: int | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("分辨率样式")
        self.setModal(True)
        self.resize(560, 380)
        self._hwnd = hwnd
        self._styles = [dict(style) for style in styles]
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["名称", "分辨率", "缩放"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, slot in (("新增", self._add), ("编辑", self._edit), ("删除", self._remove)):
            button = standard_button(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        note = QLabel("样式可在动作「设置分辨率」和脚本/工作流设置中按名称引用。")
        note.setProperty("role", "muted")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()
        fit_dialog(self, width=640, height=460)

    def styles(self) -> list[dict]:
        return [dict(style) for style in self._styles]

    def _refresh(self) -> None:
        self.table.setRowCount(len(self._styles))
        for row, style in enumerate(self._styles):
            self.table.setItem(row, 0, QTableWidgetItem(str(style.get("name") or "")))
            self.table.setItem(row, 1, QTableWidgetItem(f"{style.get('width')}×{style.get('height')}"))
            self.table.setItem(row, 2, QTableWidgetItem(f"{style.get('scale_percent', 100)}%"))

    def _selected(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _add(self) -> None:
        dialog = ResolutionStyleDialog(None, self._hwnd, self)
        if dialog.exec() == QDialog.Accepted and dialog.style:
            if any(str(item.get("name", "")).casefold() == str(dialog.style["name"]).casefold()
                   for item in self._styles):
                QMessageBox.warning(self, "名称重复", "已有同名分辨率样式。")
                return
            self._styles.append(dialog.style)
            self._refresh()

    def _edit(self) -> None:
        index = self._selected()
        if index < 0:
            return
        dialog = ResolutionStyleDialog(self._styles[index], self._hwnd, self)
        if dialog.exec() == QDialog.Accepted and dialog.style:
            self._styles[index] = dialog.style
            self._refresh()

    def _remove(self) -> None:
        index = self._selected()
        if index >= 0 and QMessageBox.question(self, "删除样式", "确定删除这个分辨率样式吗？") == QMessageBox.Yes:
            del self._styles[index]
            self._refresh()


class SettingsPage(QWidget):
    alwaysOnTopChanged = Signal(bool)
    _feishu_test_finished = Signal(bool, str)
    _private_desktop_switched = Signal(bool, str)

    def __init__(self, context, parent=None):
        super().__init__(parent)
        self.context = context
        self.private_desktop = PrivateDesktop(context.game_desktop_target)
        self.private_desktop_switching = False
        self._private_desktop_switched.connect(self._on_private_desktop_switched, Qt.ConnectionType.QueuedConnection)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)
        self.header = PageHeader("软件设置")
        self.font_scale_control = self._build_font_scale_control()
        self.header.add_action(self.font_scale_control)
        layout.addWidget(self.header)
        self.notice = NoticeReporter(context)
        self._feishu_test_finished.connect(self._on_feishu_test_finished, Qt.ConnectionType.QueuedConnection)
        self.categories = CategoryPages("设置分类")
        self._populate_categories()
        layout.addWidget(self.categories, 1)
        context.hotkeysChanged.connect(self._refresh_hotkey_summary)
        context.scriptChanged.connect(self._refresh_hotkey_summary)
        context.libraryChanged.connect(self._refresh_hotkey_summary)
        context.bindingChanged.connect(self._refresh_window_label)
        context.coordinateRecordingChanged.connect(self._refresh_coordinate_recording)
        self._refresh_window_label()
        self._refresh_hotkey_summary()
        self._desktop_timer = QTimer(self)
        self._desktop_timer.setInterval(250)
        self._desktop_timer.timeout.connect(self._refresh_private_desktop)
        self._desktop_timer.start()
        self._refresh_private_desktop()

    def _populate_categories(self) -> None:
        self._add_category("录制与显示", self._build_recording_card())
        self._add_category("执行行为", self._build_execution_card())
        self._add_category("目标窗口", self._build_window_card(), self._build_resolution_card())
        self._add_category("快捷键", self._build_hotkey_card(), expand=True)
        self._add_category("目录与说明", self._build_directories_card())
        self._add_category("坐标记录", self._build_coordinates_card())
        self._add_category("新建默认值", self._build_new_defaults_card())
        self._private_desktop_index = self.categories.navigation.count()
        self._add_category("私有桌面", self._build_private_desktop_card())
        self.categories.navigation.setCurrentRow(0)

    def _add_category(self, title: str, *cards: Card, expand: bool = False) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        for card in cards:
            layout.addWidget(card, 1 if expand else 0)
        if not expand:
            layout.addStretch(1)
        self.categories.add_page(title, scroll_page(page))

    def open_private_desktop_settings(self) -> None:
        self.categories.navigation.setCurrentRow(self._private_desktop_index)

    # ---- helpers ------------------------------------------------------
    def _build_new_defaults_card(self) -> Card:
        card = _settings_card('新建默认值', '用于之后新建的跑图脚本和寻路步骤。')
        for description, label, callback in (('房间、阵营、背包与加成', '自动跑图脚本', self._open_autoroute_defaults),
                                              ('算法、距离、瞄准与路线参数', '寻路步骤', self._open_navigation_defaults)):
            button = standard_button(label, callback)
            card.add(_setting_row(label, description, button))
        return card

    def _open_autoroute_defaults(self) -> None:
        from ..script_properties_dialog import ScriptPropertiesDialog

        values = get_defaults(self.context.settings)['script']
        difficulties = {label: value for entry in room_entries('adventure') if entry.transport == 'rpg'
                        for label, value in adventure_difficulty_choices(entry.key).items()}
        definitions = (
            ('ROOM_PASSWORD', '房间密码', None),
            ('ROOM_DIFFICULTY', '难度', difficulties),
            ('ROOM_CAMP', '阵营', {'风暴': 1, '雷霆': 2}),
            ('BACKPACK', '背包', {str(number): number for number in range(1, 6)}),
            ('BOOST_KEYS', '加成连招（空串禁用）', None),
            ('BOOST_KEY_INTERVAL_MS', '相邻按键间隔（毫秒）', None),
            ('BOOST_LOOP_INTERVAL_SECONDS', '整套循环间隔（秒）', None),
            ('USE_CUSTOM_NAVIGATION', '使用自建导航节点', None),
        )
        properties = [ScriptProperty(name, label, values[name], choices) for name, label, choices in definitions]

        def apply(changed):
            save_defaults(self.context.settings, 'script', changed)
            return True

        dialog = ScriptPropertiesDialog(properties, apply, self.context.module_objects, self,
                                        title='自动跑图脚本默认值', hint='仅影响之后新建的脚本。',
                                        save_label='保存默认值')
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_navigation_defaults(self) -> None:
        from ..action_editor import ActionDialog

        dialog = ActionDialog(self, new_navigation_action(self.context.settings),
                              module_objects=self.context.module_objects,
                              navigation_defaults_apply=lambda values: save_defaults(
                                  self.context.settings, 'navigation', values))
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _build_font_scale_control(self) -> QWidget:
        control = QWidget()
        control.setObjectName("FontScaleControl")
        row = QHBoxLayout(control)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(QLabel("文字大小"))
        self._decrease_font = icon_button("−", "缩小文字", lambda: self._adjust_font_scale(-FONT_SCALES.step))
        row.addWidget(self._decrease_font)
        self._font_scale_value = QLabel()
        metrics = self._font_scale_value.fontMetrics()
        self._font_scale_value.setMinimumWidth(max(metrics.horizontalAdvance(f"{value}%")
                                                   for value in FONT_SCALES) + 8)
        self._font_scale_value.setAlignment(Qt.AlignCenter)
        row.addWidget(self._font_scale_value)
        self._increase_font = icon_button("+", "放大文字", lambda: self._adjust_font_scale(FONT_SCALES.step))
        row.addWidget(self._increase_font)
        self._refresh_font_scale_control(normalize_font_scale(self.context.settings.get(FONT_SCALE_KEY)))
        return control

    def _refresh_font_scale_control(self, percent: int) -> None:
        self._font_scale_value.setText(f"{percent}%")
        self._decrease_font.setEnabled(percent > FONT_SCALES[0])
        self._increase_font.setEnabled(percent < FONT_SCALES[-1])

    def _adjust_font_scale(self, step: int) -> None:
        percent = normalize_font_scale(self.context.settings.get(FONT_SCALE_KEY)) + step
        if percent not in FONT_SCALES:
            return
        try:
            storage.update_app_settings(self.context.settings, {FONT_SCALE_KEY: percent})
        except OSError:
            self.notice.show_message("无法保存文字大小。", "error")
            return
        apply_font_scale(QApplication.instance(), percent)
        self._refresh_font_scale_control(percent)

    def _set(self, key: str, value: Any) -> None:
        self.context.settings[key] = value
        self.context.save_settings()

    def _check(self, key: str, text: str, default: bool = False) -> QCheckBox:
        box = ToggleSwitch('')
        box.setAccessibleName(text)
        box.setChecked(bool(self.context.settings.get(key, default)))
        box.toggled.connect(lambda checked: self._set(key, bool(checked)))
        return box

    def _scripts(self) -> list:
        return [item for item in self.context.library if item.kind == "script"]

    # ---- cards --------------------------------------------------------
    def _build_recording_card(self) -> Card:
        card = _settings_card("录制与显示", "修改即时生效；显示与窗口行为分别设置。")
        test_sound = standard_button("测试声音", self._test_sound)
        self._feishu_test_button = standard_button("测试飞书", self._test_feishu)
        card.add(_setting_row('快捷键提示音', '操作快捷键时播放声音', test_sound,
                              self._feishu_test_button, self._check('sound_enabled', '快捷键提示音', True)))
        for key, title, description, default in (
            ('mini_window_enabled', '显示录制小窗', '录制期间显示状态与控制', True),
            ('execution_mini_enabled', '显示执行小窗', '执行期间显示进度与控制', True),
            ('execution_mini_edge_hide', '执行小窗靠边隐藏', '将执行小窗移至屏幕边缘时隐藏', False),
        ):
            card.add(_setting_row(title, description, self._check(key, title, default)))
        always_on_top = self._check('main_window_always_on_top', '始终置顶主窗口', False)
        always_on_top.toggled.connect(self.alwaysOnTopChanged.emit)
        card.add(_setting_row('始终置顶主窗口', '无论是否执行，主窗口均保持置顶', always_on_top))
        card.add(_setting_row('执行时保持主窗口显示并置顶', '仅在执行期间应用',
                             self._check('execution_main_window_topmost', '执行时保持主窗口显示并置顶', True)))
        motion = ToggleSwitch('')
        motion.setObjectName('ReduceMotionSwitch')
        motion.setAccessibleName('减少动效')
        motion.setToolTip('缩减执行进度的补间动画，保留数值与状态更新。')
        reduced = bool(self.context.settings.get('ui_reduce_motion', False))
        motion.setChecked(reduced)
        QApplication.instance().setProperty('ui_reduce_motion', reduced)
        motion.toggled.connect(self._set_reduce_motion)
        card.add(_setting_row('减少动效', '缩减过渡动画，保留状态与数值更新', motion))
        self.close_combo = QComboBox()
        self.close_combo.setAccessibleName('点击关闭按钮时')
        self.close_combo.addItem('直接退出', 'exit')
        self.close_combo.addItem('最小化到托盘', 'tray')
        index = self.close_combo.findData(str(self.context.settings.get('close_action') or 'exit'))
        self.close_combo.setCurrentIndex(max(0, index))
        self.close_combo.currentIndexChanged.connect(
            lambda: self._set('close_action', self.close_combo.currentData()))
        card.add(_setting_row('点击关闭按钮时', '关闭按钮的处理方式', self.close_combo))
        corner = QComboBox()
        corner.setAccessibleName('执行小窗位置')
        corner.addItem('左下角', MINI_CORNER_LEFT)
        corner.addItem('右下角', MINI_CORNER_RIGHT)
        corner.setCurrentIndex(0 if self.context.settings.get(MINI_CORNER_KEY) == MINI_CORNER_LEFT else 1)
        corner.currentIndexChanged.connect(lambda: self._set(MINI_CORNER_KEY, corner.currentData()))
        card.add(_setting_row('执行小窗位置', '执行小窗的默认停靠位置', corner))
        return card

    def _set_reduce_motion(self, checked: bool) -> None:
        self._set('ui_reduce_motion', checked)
        QApplication.instance().setProperty('ui_reduce_motion', checked)

    def _locate_coordinate(self) -> None:
        CoordinateFlashDialog(self).exec()

    def _test_sound(self) -> None:
        if not bool(self.context.settings.get("sound_enabled", True)):
            self.notice.show_message("请先启用快捷键提示音。", "warning", 5000)
            return
        play_alert("record_start", True)
        self.context.statusChanged.emit("正在播放测试提示音")

    def _test_feishu(self) -> None:
        if not self._feishu_test_button.isEnabled():
            return
        self._feishu_test_button.setEnabled(False)
        self._feishu_test_button.setText("发送中…")

        def report(ok: bool, message: str) -> None:
            try:
                self._feishu_test_finished.emit(ok, message)
            except RuntimeError:
                pass  # Settings may have closed before the request completed.

        send_test_message(report)

    def _on_feishu_test_finished(self, ok: bool, message: str) -> None:
        self._feishu_test_button.setText("测试飞书")
        self._feishu_test_button.setEnabled(True)
        self.notice.show_message(message, "success" if ok else "error")

    def _build_window_card(self) -> Card:
        card = _settings_card('默认目标窗口', '脚本和工作流默认操作的窗口。')
        self.bind_label = _WindowBindingLabel('未绑定窗口')
        card.add(self.bind_label)
        choose = standard_button('选择窗口', self._pick_window)
        self.clear_binding_button = ghost_button('清除绑定', lambda: self._bind(None))
        self.clear_binding_button.setEnabled(bool(self.context.bound_window))
        card.add(_setting_row('窗口绑定', '未指定单独目标时使用上方窗口', choose, self.clear_binding_button))
        card.add(_setting_row('执行时前置窗口', '执行前激活目标窗口',
                             self._check('activate_target_enabled', '执行时前置窗口', True)))
        park = self._check('park_cursor_after_click', '点击后鼠标移到屏幕左上角', True)
        park.setToolTip('游戏内的点击不移动；其余点击（连点等全部点完）结束后移到屏幕左上角。')
        card.add(_setting_row('点击后鼠标移到屏幕左上角', '游戏内点击除外；连点完成后再移动', park))
        locate = standard_button('坐标定位', self._locate_coordinate)
        read = standard_button('读取坐标', self._read_coordinates)
        read.setToolTip('实时读取鼠标坐标；Ctrl+C 复制并退出。')
        card.add(_setting_row('坐标工具', '定位屏幕坐标，或读取并复制当前位置', locate, read))
        from macroflow.ui.qt.inspection import WindowFinder
        finder = WindowFinder()
        finder.setText('拖动取窗口')
        finder.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        card.add(_setting_row('窗口信息', '拖动按钮到目标软件，松开后读取进程与窗口', finder))
        self.inspected_window = QPlainTextEdit()
        self.inspected_window.setReadOnly(True)
        self.inspected_window.setMinimumHeight(64)
        self.inspected_window.setAccessibleName('读取的进程与窗口信息')
        self.inspected_window.setPlaceholderText('拖动取值按钮到目标软件，松开后显示进程与窗口信息。')
        finder.inspected.connect(self.inspected_window.setPlainText)
        card.add(self.inspected_window)
        return card

    def _read_coordinates(self):
        from macroflow.ui.qt.inspection import CoordinateReader
        main = self.window()
        self.coordinate_reader = CoordinateReader()
        def finished(_result):
            main.show()
            if self.coordinate_reader.copied:
                self.context.statusChanged.emit(f"已复制坐标：{self.coordinate_reader.copied}")
        self.coordinate_reader.finished.connect(finished)
        main.hide()
        self.coordinate_reader.start()

    def _build_directories_card(self) -> Card:
        card = _settings_card('目录与说明', '管理脚本保存位置与脚本接口说明。')
        card.add(_setting_row('脚本目录', '配置各类脚本的保存位置',
                             standard_button('编辑脚本目录', self._configure_script_directories)))
        card.add(_setting_row('函数说明', '查看脚本可使用的函数与接口',
                             standard_button('函数说明', self._show_script_api)))
        return card

    def _show_script_api(self) -> None:
        from ..script_api_dialog import show_script_api

        show_script_api(self)

    def _configure_script_directories(self) -> None:
        if self.context.reject_script_reference_commit():
            return
        dialog = ScriptDirectoriesDialog(self.context, self)
        if dialog.exec() != QDialog.Accepted:
            return
        if self.context.reject_script_reference_commit():
            return
        for setting_key, value in dialog.values().items():
            if not value:
                continue
            path = storage.resolve_path(value)
            path.mkdir(parents=True, exist_ok=True)
            self.context.settings[setting_key] = value
        self.context.save_settings()
        self.context.refresh_library()
        self.notice.show_message("脚本保存目录已更新。", "success", 5000)

    def _build_execution_card(self) -> Card:
        card = _settings_card('执行行为', '修改即时生效；保留现有执行逻辑。')
        self.repeat_spin = QSpinBox()
        self.repeat_spin.setAccessibleName('默认执行次数')
        self.repeat_spin.setRange(1, 999999)
        self.repeat_spin.setValue(int(self.context.settings.get('repeat', 1) or 1))
        self.repeat_spin.valueChanged.connect(lambda value: self._set('repeat', int(value)))
        card.add(_setting_row('默认执行次数', '新执行会话的默认次数', numeric_field(self.repeat_spin)))
        for key, title, description, default in (
            ('partial_script_globals', '局部执行保留脚本检测', '从局部开始时仍启用脚本全局检测', True),
            ('partial_workflow_globals', '保留工作流检测', '局部执行时仍启用工作流全局检测', True),
            ('focus_mode_enabled', '执行时锁定键鼠', 'F8 暂停，F12 紧急停止。', False),
            ('switch_english_input_enabled', '切换英语输入法', '执行时切换到英语输入状态', False),
            (PRIVATE_DESKTOP_KEY, '私有桌面', '在独立桌面执行；F7 切换查看或返回', DEFAULT_PRIVATE_DESKTOP),
            (NO_FOCUS_KEY, '后台执行', '在原生桌面后台运行并自动收起游戏窗口；与私有桌面独立', DEFAULT_NO_FOCUS),
        ):
            toggle = self._check(key, title, default)
            toggle.setToolTip(description)
            card.add(_setting_row(title, description, toggle))
        game_no_focus = ToggleSwitch('')
        game_no_focus.setAccessibleName('游戏窗口不抢焦点')
        game_no_focus.setChecked(bool(self.context.settings.get(GAME_FOCUS_KEY, False)))
        game_no_focus.setToolTip('启用后，游戏和弹窗自动前置时尝试返回原窗口。需要手动切回游戏时先关闭此项。')

        def set_game_no_focus(checked):
            if not self.context.set_game_window_focus(checked):
                blocked = game_no_focus.blockSignals(True)
                game_no_focus.setChecked(not checked)
                game_no_focus.blockSignals(blocked)
                # The blocked rollback must also retarget the switch's visual state.
                game_no_focus._animate_toggle(not checked)

        game_no_focus.toggled.connect(set_game_no_focus)
        card.add(_setting_row('游戏窗口不抢焦点', '自动前置时尝试返回原窗口；手动切入前需关闭', game_no_focus))
        return card

    def _build_hotkey_card(self) -> Card:
        card = _settings_card("快捷键", "F8 录制 · F9 脚本 · F10 工作流 · F12 停止")
        self.hotkey_table = QTableWidget(0, 3)
        self.hotkey_table.setHorizontalHeaderLabels(["快捷键", "脚本", "状态"])
        self.hotkey_table.verticalHeader().setVisible(False)
        self.hotkey_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.hotkey_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.hotkey_table.setAlternatingRowColors(True)
        self.hotkey_table.setWordWrap(False)
        self.hotkey_table.setTextElideMode(Qt.ElideRight)
        self.hotkey_table.setMinimumHeight(126)
        self.hotkey_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.hotkey_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.hotkey_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        card.add(self.hotkey_table, 1)
        configure = primary_button("设置快捷键脚本")
        configure.clicked.connect(self._configure_hotkeys)
        card.body_layout.insertWidget(0, _setting_row('快捷键脚本', '设置各快捷键对应的脚本与启用状态', configure))
        return card

    def _build_resolution_card(self) -> Card:
        card = _settings_card('分辨率样式', '为脚本和工作流选择执行前的显示设置。')
        card.add(_setting_row('样式管理', '新增、编辑或删除分辨率样式',
                             standard_button('设置分辨率样式', self._configure_resolutions)))
        self.execution_resolution_combo = QComboBox()
        self.execution_resolution_combo.setMinimumWidth(0)
        self.execution_resolution_combo.setAccessibleName('执行前分辨率')
        self.execution_resolution_combo.setToolTip('脚本和工作流开跑前先切到这个分辨率样式；结束时按下方选项恢复。')
        self._fill_execution_resolutions()
        self.execution_resolution_combo.currentIndexChanged.connect(self._apply_execution_resolution)
        card.add(_setting_row('执行时切换到', '选择“不修改”保持当前显示设置', self.execution_resolution_combo))
        self.restore_resolution_check = ToggleSwitch('')
        self.restore_resolution_check.setAccessibleName('恢复执行前的显示设置')
        self.restore_resolution_check.setChecked(bool(self.context.settings.get('restore_resolution_after_run', True)))
        self.restore_resolution_check.toggled.connect(self._apply_restore_resolution)
        card.add(_setting_row('执行结束恢复', '恢复执行前的显示设置', self.restore_resolution_check))
        return card

    def _apply_restore_resolution(self, checked: bool) -> None:
        self.context.settings["restore_resolution_after_run"] = bool(checked)
        self.context.save_settings()

    def _fill_execution_resolutions(self) -> None:
        combo = self.execution_resolution_combo
        blocked = combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem("不修改", "")
            for style in resolution_styles_from_settings(self.context.settings):
                name = str(style.get("name") or "").strip()
                if not name:
                    continue
                scale = style.get("scale_percent", 100)
                size = f"{style.get('width')}×{style.get('height')}"
                # 样式名本身常就是分辨率（如「1920×1080」），别再拼一遍尺寸。
                named_size = size in name.replace("x", "×").replace("X", "×")
                label = f"{name}（{scale}%）" if named_size else f"{name}  {size}（{scale}%）"
                combo.addItem(label, name)
            current = str(self.context.settings.get("execution_resolution") or "")
            index = combo.findData(current)
            combo.setCurrentIndex(max(0, index))
        finally:
            combo.blockSignals(blocked)

    def _apply_execution_resolution(self, _index: int = -1) -> None:
        self.context.settings["execution_resolution"] = self.execution_resolution_combo.currentData() or ""
        self.context.save_settings()

    def _build_coordinates_card(self) -> Card:
        card = _settings_card('对局坐标记录', 'F8 保存当前位置。')
        self.coordinate_status = QLabel()
        self.coordinate_status.setWordWrap(True)
        card.add(self.coordinate_status)
        self.coordinate_toggle = primary_button('开始记录', self.context.toggle_coordinate_recording)
        card.add(_setting_row('坐标录制', '开始记录后，使用 F8 逐点保存位置', self.coordinate_toggle))
        card.add(_setting_row('输出文件夹', '打开坐标记录的保存目录',
                             standard_button('打开输出文件夹', self._open_coordinate_directory)))
        self.coordinate_file = QLabel()
        self.coordinate_last = QLabel()
        for title, value in (('当前文件', self.coordinate_file), ('最近记录', self.coordinate_last)):
            value.setTextFormat(Qt.PlainText)
            value.setWordWrap(True)
            value.setMinimumWidth(0)
            value.setAccessibleName(title)
            card.add(_setting_row(title, '', value=value))
        self._refresh_coordinate_recording()
        return card

    def _refresh_coordinate_recording(self) -> None:
        recorder = self.context.coordinate_recorder
        if recorder.active:
            status = f"记录中 · 已保存 {recorder.count} 点"
        else:
            status = "已停止" if recorder.path else "未开始"
        self.coordinate_status.setStyleSheet(f"color: {PALETTE.success if recorder.active else PALETTE.muted};")
        self.coordinate_status.setText(status)
        self.coordinate_toggle.setText("停止记录" if recorder.active else "开始记录")
        self.coordinate_file.setText(recorder.path.name if recorder.path else "开始记录后，首次保存会创建 TXT")
        last_position = recorder.last_position
        self.coordinate_last.setText(", ".join(map(str, last_position)) if last_position else
                                     "站稳后按 F8，每行保存一组 x, y, z")

    def _open_coordinate_directory(self) -> None:
        try:
            self.context.coordinate_recorder.open_directory()
        except OSError as exc:
            self.notice.show_message(f"无法打开坐标输出文件夹：{exc}", "error")

    def _build_private_desktop_card(self) -> Card:
        card = _settings_card('私有桌面', 'F7 往返切换原生桌面与私有桌面。')
        self.private_desktop_label = QLabel('当前桌面  原生桌面')
        self.private_desktop_label.setWordWrap(True)
        card.add(self.private_desktop_label)
        self.private_desktop_button = primary_button('切换到私有桌面', self.toggle_private_desktop)
        card.add(_setting_row('切换桌面', '查看或返回私有桌面，不改变执行设置', self.private_desktop_button))
        card.add(_setting_row('启动程序', '选择 .exe，程序会在私有桌面启动',
                             standard_button('选择并启动程序…', self._launch_private_desktop_program)))
        return card

    def _refresh_private_desktop(self) -> None:
        if self.private_desktop_switching:
            return  # The toggle worker may hold the service lock while its companion starts.
        try:
            visible = self.private_desktop.visible
        except Exception:
            # The input desktop can temporarily be inaccessible while Windows is locked.
            return
        self.private_desktop_label.setText("当前桌面  " + ("私有桌面" if visible else "原生桌面"))
        text = "切换到原生桌面" if visible else "切换到私有桌面"
        self.private_desktop_button.setText(text)
        self.private_desktop_button.setAccessibleName(text)

    # ---- actions ------------------------------------------------------
    @Slot()
    def toggle_private_desktop(self) -> None:
        if self.private_desktop_switching:
            return
        self.private_desktop_switching = True
        self.notice.show_message("正在切换桌面…", "info")
        try:
            Thread(target=self._switch_private_desktop, name="MacroFlowSettingsDesktop", daemon=True).start()
        except RuntimeError as exc:
            self._on_private_desktop_switched(False, str(exc))

    def _switch_private_desktop(self) -> None:
        try:
            visible = self.private_desktop.toggle()
        except Exception as exc:
            self._private_desktop_switched.emit(False, str(exc) or type(exc).__name__)
        else:
            self._private_desktop_switched.emit(visible, "")

    @Slot(bool, str)
    def _on_private_desktop_switched(self, visible: bool, error: str) -> None:
        self.private_desktop_switching = False
        self._refresh_private_desktop()
        if error:
            self.notice.show_message(f"无法切换桌面：{error}", "error")
            return
        if visible:
            self.notice.show_message("已切换到私有桌面。按 F7 返回原生桌面。", "success")
        else:
            self.notice.show_message("已返回原生桌面。", "success")

    def _launch_private_desktop_program(self) -> None:
        if self.private_desktop_switching:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择并启动程序", "", "程序 (*.exe)")
        if not path:
            return
        try:
            pid = self.private_desktop.launch_program(path)
        except Exception as exc:
            self.notice.show_message(f"私有桌面启动程序失败：{exc}", "error")
            return
        self.notice.show_message(f"已在私有桌面启动程序（PID {pid}）。", "success")

    def _pick_window(self) -> None:
        dialog = WindowPickerDialog(self)
        if dialog.exec() == QDialog.Accepted and dialog.selected:
            self._bind(dialog.selected)

    def _bind(self, info: dict | None) -> None:
        self.context.bind_window(info)
        self._refresh_window_label()

    def _refresh_window_label(self) -> None:
        self.bind_label.setText(self.context.bound_title if self.context.bound_window else "未绑定窗口")
        self.clear_binding_button.setEnabled(bool(self.context.bound_window))

    def _configure_hotkeys(self) -> None:
        dialog = HotkeyScriptsDialog(self.context.hotkey_bindings, self._scripts(), self)
        if dialog.exec() == QDialog.Accepted:
            self.context.set_hotkey_bindings(dialog.bindings())
            self.notice.show_message("快捷键绑定已保存", "success")

    def _refresh_hotkey_summary(self) -> None:
        bindings = self.context.hotkey_bindings
        self.hotkey_table.setRowCount(len(bindings))
        for row, binding in enumerate(bindings):
            path = str(binding.get("script") or "")
            name = Path(path).stem or "未选择脚本"
            enabled = binding.get("enabled", True)
            for column, text in enumerate((str(binding.get("key") or "?"), name, "启用" if enabled else "禁用")):
                item = QTableWidgetItem(text)
                if column == 1 and path != text:
                    item.setToolTip(path)
                if column == 2:
                    item.setForeground(QColor(PALETTE.success if enabled else PALETTE.muted))
                self.hotkey_table.setItem(row, column, item)
        self.hotkey_table.verticalHeader().setDefaultSectionSize(28)

    def _configure_resolutions(self) -> None:
        styles = resolution_styles_from_settings(self.context.settings)
        dialog = ResolutionStylesDialog(styles, self.context.bound_hwnd, self)
        if dialog.exec() == QDialog.Accepted:
            self.context.settings[RESOLUTION_STYLES_KEY] = dialog.styles()
            self.context.save_settings()
            self._fill_execution_resolutions()
            self.notice.show_message("分辨率样式已保存", "success")
