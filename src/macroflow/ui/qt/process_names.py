"""Process-name library and pickers (Qt port of the Tk process library)."""
from __future__ import annotations

from .widgets.numeric import numeric_field

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QSpinBox, QVBoxLayout, QWidget,
)

from macroflow.core.models import normalize_foreground_processes
from macroflow.core.process_library import (
    add_process_name, load_process_names, process_name_choices, remove_process_names,
)
from macroflow.execution.player import running_process_names
from .screen import WindowPickerDialog
from .widgets.common import ghost_button, primary_button, standard_button
from .widgets.dialog import fit_dialog


def _captured_process_name(parent: QWidget) -> str:
    picker = WindowPickerDialog(parent)
    if picker.exec() != QDialog.Accepted or not picker.selected:
        return ""
    process_path = str(picker.selected.get("process_path") or "").strip()
    return Path(process_path).name if process_path else ""


class ProcessLibraryDialog(QDialog):
    """Saved process names; pick from running processes or capture by window."""

    def __init__(self, parent: QWidget | None = None, current: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("进程名库")
        self.resize(640, 460)
        self.current = str(current or "").strip()
        self.selected: list[str] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        hint = QLabel(
            "保存多个进程名，供所有插件和模块选用；目标软件关闭后仍可选择。\n"
            "从运行列表选取或从窗口抓取，也可以直接输入。",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        running_row = QHBoxLayout()
        self.running_combo = QComboBox()
        self.running_combo.setEditable(True)
        self.running_combo.setMinimumWidth(260)
        running_row.addWidget(self.running_combo, 1)
        running_row.addWidget(standard_button("刷新运行列表", self._refresh_running))
        running_row.addWidget(standard_button("鼠标抓取", self._capture))
        running_row.addWidget(standard_button("保存到库", self._add))
        layout.addLayout(running_row)
        self.saved_list = QListWidget()
        self.saved_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.saved_list.itemDoubleClicked.connect(lambda _item: self._use())
        layout.addWidget(self.saved_list, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(ghost_button("移除选中", self._remove))
        buttons.addStretch(1)
        buttons.addWidget(ghost_button("关闭", self.reject))
        buttons.addWidget(primary_button("使用选中", self._use))
        layout.addLayout(buttons)
        self._refresh_saved()
        self._refresh_running()
        fit_dialog(self, width=640, height=500)

    def _refresh_saved(self) -> None:
        try:
            names = load_process_names()
        except (OSError, ValueError) as exc:
            self.saved_list.clear()
            self.saved_list.addItem(f"读取进程名库失败：{exc}")
            return
        if self.current and self.current not in names:
            names = process_name_choices(self.current)
        self.saved_list.clear()
        for name in names:
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, name)
            self.saved_list.addItem(item)

    def _refresh_running(self) -> None:
        current = self.running_combo.currentText()
        try:
            names = running_process_names()
        except OSError as exc:
            self.running_combo.clear()
            self.running_combo.setEditText(f"无法枚举进程：{exc}")
            return
        blocked = self.running_combo.blockSignals(True)
        self.running_combo.clear()
        self.running_combo.addItems(names)
        self.running_combo.setEditText(current)
        self.running_combo.blockSignals(blocked)

    def _capture(self) -> None:
        name = _captured_process_name(self)
        if name:
            self.running_combo.setEditText(name)

    def _add(self) -> None:
        name = self.running_combo.currentText().strip()
        if not name:
            return
        try:
            add_process_name(name)
        except (OSError, ValueError) as exc:
            self.running_combo.setEditText(f"保存失败：{exc}")
            return
        self.current = name
        self._refresh_saved()

    def _remove(self) -> None:
        names = [item.data(Qt.UserRole) for item in self.saved_list.selectedItems()]
        names = [str(name) for name in names if name]
        if not names:
            return
        try:
            remove_process_names(names)
        except (OSError, ValueError) as exc:
            self.saved_list.addItem(f"移除失败：{exc}")
            return
        self._refresh_saved()

    def _use(self) -> None:
        names = [str(item.data(Qt.UserRole)) for item in self.saved_list.selectedItems()]
        names = [name for name in names if name]
        if not names and self.saved_list.currentItem() is not None:
            name = self.saved_list.currentItem().data(Qt.UserRole)
            names = [str(name)] if name else []
        if not names:
            return
        self.selected = names
        self.accept()


def choose_process_name(parent: QWidget | None, current: str = "") -> str | None:
    dialog = ProcessLibraryDialog(parent, current)
    if dialog.exec() != QDialog.Accepted or not dialog.selected:
        return None
    return dialog.selected[0]


class ProcessNameField(QWidget):
    """Line edit plus the process library entry point."""

    def __init__(self, value: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.edit = QLineEdit(str(value or ""))
        self.edit.setPlaceholderText("例如 Game.exe")
        row.addWidget(self.edit, 1)
        row.addWidget(standard_button("进程名库", self._open_library))

    def _open_library(self) -> None:
        name = choose_process_name(self, self.edit.text().strip())
        if name:
            self.edit.setText(name)

    def value(self) -> str:
        return self.edit.text().strip()

    def set_value(self, value: str) -> None:
        self.edit.setText(str(value or ""))


class ForegroundProcessesDialog(QDialog):
    """Workflow anti-occlusion process list (old ForegroundProcessesDialog)."""

    def __init__(self, parent: QWidget | None, names: list[str], interval_ms: int = 3000) -> None:
        super().__init__(parent)
        self.setWindowTitle("工作流防遮挡进程")
        self.resize(560, 440)
        self.result_names: list[str] = []
        self.result_interval = 3000
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        hint = QLabel(
            "工作流运行时，下列进程的窗口切到前台就自动最小化；暂停时不处理，结束后停止。\n"
            "绑定的游戏和本软件窗口受保护；留空关闭此功能，保存后下次运行生效。",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        interval_row = QHBoxLayout()
        interval_row.addWidget(QLabel("检测间隔（秒）"))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 60)
        self.interval_spin.setValue(max(1, int(round(int(interval_ms) / 1000))))
        self.interval_spin.setSuffix(" s")
        interval_row.addWidget(numeric_field(self.interval_spin))
        interval_row.addStretch(1)
        layout.addLayout(interval_row)
        self.names_list = QListWidget()
        self.names_list.setSelectionMode(QListWidget.ExtendedSelection)
        for name in names or []:
            if str(name).strip():
                self.names_list.addItem(str(name).strip())
        layout.addWidget(self.names_list, 1)
        actions = QHBoxLayout()
        actions.addWidget(standard_button("添加进程", self._add))
        actions.addWidget(ghost_button("移除选中", self._remove))
        actions.addStretch(1)
        layout.addLayout(actions)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(ghost_button("取消", self.reject))
        buttons.addWidget(primary_button("保存", self._save))
        layout.addLayout(buttons)
        fit_dialog(self, width=560, height=460)

    def _add(self) -> None:
        try:
            names = running_process_names()
        except OSError as exc:
            QMessageBox.warning(self, "无法读取进程", str(exc))
            return
        if not names:
            QMessageBox.information(self, "添加进程", "未找到可选择的运行进程。")
            return
        name, accepted = QInputDialog.getItem(
            self, "添加进程", "选择正在运行的进程：", names, editable=False,
        )
        if not accepted or name not in names:
            return
        existing = {self.names_list.item(row).text().casefold()
                    for row in range(self.names_list.count())}
        if name.casefold() not in existing:
            self.names_list.addItem(name)

    def _remove(self) -> None:
        for item in self.names_list.selectedItems():
            self.names_list.takeItem(self.names_list.row(item))

    def _save(self) -> None:
        names: list[str] = []
        seen: set[str] = set()
        for row in range(self.names_list.count()):
            name = self.names_list.item(row).text().strip()
            key = name.casefold()
            if name and key not in seen:
                seen.add(key)
                names.append(name)
        self.result_names = normalize_foreground_processes(names)
        self.result_interval = int(self.interval_spin.value()) * 1000
        self.accept()
