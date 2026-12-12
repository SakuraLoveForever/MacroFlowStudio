
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, numeric_field

import copy
from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QSpinBox,
    QInputDialog,
    QLabel,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from macroflow.execution.ssjj_recording import mark_offsets, validate_recording
from macroflow.services.actions import ACTION_SPECS, action_defaults, action_summary, iter_action_specs
from macroflow.core import storage
from macroflow.services.autoroute_defaults import new_navigation_action

from .action_editor import ActionDialog
from .widgets.common import NoticeBanner, ghost_button, muted, standard_button
from .widgets.dialog import fit_dialog
from .widgets.flow import FlowLayout

STEP_KINDS = (
    ("key", "按键"),
    ("key_press", "敲击"),
    ("mouse_button", "鼠标按键"),
    ("mouse_move", "鼠标移动"),
    ("scroll", "滚轮"),
    ("turn", "转向"),
)


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def preview_payload(action: dict, row: int) -> tuple[dict, str]:
    """从第 row 个纠正点开始试跑：只改临时副本，不写回脚本。"""
    index = max(0, int(row))
    label = f"路线试跑：从第 {index + 1} 个纠正点开始"
    return dict(action, start_step_index=index), label


def step_offset(step: dict) -> float:
    return max(0.0, _float(step.get("recorded_at_ms"), 0.0))


def mark_label(index: int, mark: dict) -> str:
    position = list(mark.get("position") or [0, 0, 0])[:3]
    while len(position) < 3:
        position.append(0)
    timing = "起点" if index == 0 else f"间隔 {_float(mark.get('gap_ms')):.0f} ms"
    return (f"{timing} · ({_float(position[0]):.0f}, {_float(position[1]):.0f}, "
            f"{_float(position[2]):.0f}) · 朝向 {_float(mark.get('yaw')):.0f}° / "
            f"俯仰 {_float(mark.get('pitch')):.0f}°")


class RouteMarkDialog(QDialog):
    def __init__(self, mark: dict, *, first: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("纠正点" if not first else "起点")
        self._source = dict(mark)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.gap = QSpinBox()
        self.gap.setRange(0, 86400000)
        self.gap.setSuffix(" ms")
        self.gap.setValue(round(_float(mark.get("gap_ms"))))
        position = list(mark.get("position") or [0, 0, 0])
        while len(position) < 3:
            position.append(0)
        self.axes = []
        for label, value in zip(("X", "Y", "Z"), position):
            spin = QSpinBox()
            spin.setRange(-100000, 100000)
            spin.setValue(round(_float(value)))
            self.axes.append(spin)
            form.addRow(label, spin)
        self.yaw = QSpinBox()
        self.yaw.setRange(-3600, 3600)
        self.yaw.setSuffix(" °")
        self.yaw.setValue(round(_float(mark.get("yaw"))))
        self.pitch = QSpinBox()
        self.pitch.setRange(-3600, 3600)
        self.pitch.setSuffix(" °")
        self.pitch.setValue(round(_float(mark.get("pitch"))))
        form.addRow("朝向", numeric_field(self.yaw))
        form.addRow("俯仰", numeric_field(self.pitch))
        if not first:
            form.insertRow(0, "距上一点", numeric_field(self.gap))
        layout.addLayout(form)
        buttons = QDialogButtonBox()
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        save = buttons.addButton("确定", QDialogButtonBox.AcceptRole)
        save.setObjectName("Primary")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self.accept)
        layout.addWidget(buttons)
        fit_dialog(self)

    def value(self) -> dict:
        result = dict(self._source)
        result["gap_ms"] = 0.0 if "gap" not in self.__dict__ else float(self.gap.value())
        result["position"] = [float(spin.value()) for spin in self.axes]
        result["yaw"] = float(self.yaw.value())
        result["pitch"] = float(self.pitch.value())
        result.pop("at_ms", None)
        return result


class RouteEditor(QWidget):
    def __init__(self, action: dict, *, module_objects: dict[str, dict] | None = None,
                 scripts: list | None = None, on_test: Callable[[dict, str], None] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.on_test = on_test
        self.action = copy.deepcopy(action or {})
        marks = self.action.get("marks") or []
        if any(isinstance(mark, dict) and "at_ms" in mark for mark in marks):
            raise ValueError("纠正点只记「距上一点的间隔」：这条路线还是旧的绝对时间格式，请重新录制")
        self.marks = [dict(mark) for mark in marks]
        self.inputs = [dict(step) for step in (self.action.get("inputs") or [])]
        self.trajectory = [dict(sample) for sample in (self.action.get("trajectory") or [])]
        self.duration = _float(self.action.get("duration_ms"))
        self.module_objects = module_objects or {}
        self.scripts = scripts or []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        info = muted(
            f"地图 {self.action.get('map_id', '?')} · 录制时长 {self.duration:.0f} ms · "
            f"轨迹采样 {len(self.trajectory)} 个（只用于校验，不参与行走）"
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        mark_title = QLabel("纠正点（第一个是起点；每个点记的是距上一点的间隔）")
        mark_title.setWordWrap(True)
        layout.addWidget(mark_title)
        self.mark_table = QTableWidget(0, 7)
        self.mark_table.setHorizontalHeaderLabels(
            ["序号", "间隔 (ms)", "X", "Y", "Z", "朝向", "俯仰"])
        self.mark_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.mark_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mark_table.verticalHeader().setVisible(False)
        self.mark_table.horizontalHeader().setStretchLastSection(True)
        self.mark_table.doubleClicked.connect(lambda _index: self._edit_mark())
        layout.addWidget(self.mark_table, 1)
        mark_row = FlowLayout()
        for text, slot in (("添加纠正点", self._add_mark), ("编辑", self._edit_mark),
                           ("删除", self._remove_mark), ("上移", lambda: self._move_mark(-1)),
                           ("下移", lambda: self._move_mark(1))):
            mark_row.addWidget(ghost_button(text, slot))
        self.preview_button = ghost_button("▶ 从此行开始", self._preview_selected)
        self.preview_button.setToolTip("只试跑这条路线，从选中的纠正点开始，不写回脚本")
        self.preview_button.setEnabled(on_test is not None)
        mark_row.addWidget(self.preview_button)
        layout.addLayout(mark_row)
        input_title = QLabel("键鼠输入 / 脚本动作（延时为距上一步的间隔；双击行编辑）")
        input_title.setWordWrap(True)
        layout.addWidget(input_title)
        self.input_table = QTableWidget(0, 3)
        self.input_table.setHorizontalHeaderLabels(["序号", "时间 (ms)", "内容"])
        self.input_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.input_table.verticalHeader().setVisible(False)
        self.input_table.horizontalHeader().setStretchLastSection(True)
        self.input_table.doubleClicked.connect(lambda _index: self._edit_input())
        layout.addWidget(self.input_table, 2)
        input_row = FlowLayout()
        for text, slot in (("编辑", self._edit_input), ("删除", self._remove_input),
                           ("上移", lambda: self._move_input(-1)), ("下移", lambda: self._move_input(1))):
            input_row.addWidget(ghost_button(text, slot))
        self.add_button = standard_button("插入", self._show_insert_menu)
        input_row.addWidget(self.add_button)
        layout.addLayout(input_row)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        self._reload()

    def _reload(self) -> None:
        self.mark_table.setRowCount(len(self.marks))
        for row, mark in enumerate(self.marks):
            position = list(mark.get("position") or [0, 0, 0])[:3]
            while len(position) < 3:
                position.append(0)
            values = [
                str(row + 1),
                "起点" if row == 0 else f"{_float(mark.get('gap_ms')):.0f}",
                f"{_float(position[0]):.0f}",
                f"{_float(position[1]):.0f}",
                f"{_float(position[2]):.0f}",
                f"{_float(mark.get('yaw')):.0f}",
                f"{_float(mark.get('pitch')):.0f}",
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                self.mark_table.setItem(row, column, item)
        ordered = sorted(range(len(self.inputs)), key=lambda index: step_offset(self.inputs[index]))
        self.input_table.setRowCount(len(ordered))
        for row, index in enumerate(ordered):
            step = self.inputs[index]
            kind, detail, _delay = action_summary(step)
            position = "纠正点" if step.get("route_mark") else "输入"
            for column, text in enumerate((str(row + 1), f"{step_offset(step):.0f}",
                                           f"{position} · {kind} · {detail}")):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, index)
                item.setTextAlignment(Qt.AlignLeft if column == 2 else Qt.AlignCenter)
                self.input_table.setItem(row, column, item)

    def _preview_selected(self) -> None:
        rows = self._mark_rows()
        if not rows:
            self.banner.show_message("先选中一个纠正点。", "warning")
            return
        if self.on_test is None:
            self.banner.show_message("试跑入口未连接。", "info")
            return
        try:
            current = self.value()
        except ValueError as exc:
            self.banner.show_message(str(exc), "danger")
            return
        payload, label = preview_payload(current, rows[0])
        self.on_test(payload, label)

    def _mark_rows(self) -> list[int]:
        return sorted({item.row() for item in self.mark_table.selectedItems()})

    def _input_row(self) -> int | None:
        rows = sorted({item.row() for item in self.input_table.selectedItems()})
        return rows[0] if len(rows) == 1 else None

    def _input_index(self) -> int | None:
        row = self._input_row()
        if row is None:
            return None
        item = self.input_table.item(row, 0)
        return None if item is None else int(item.data(Qt.UserRole))

    def _add_mark(self) -> None:
        last = dict(self.marks[-1]) if self.marks else {"gap_ms": 1000.0, "position": [0, 0, 0],
                                                        "yaw": 0, "pitch": 0}
        dialog = RouteMarkDialog(last, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        self.marks.append(dialog.value())
        if len(self.marks) == 1:
            self.marks[0]["gap_ms"] = 0.0
        self._reload()

    def _edit_mark(self) -> None:
        rows = self._mark_rows()
        if len(rows) != 1:
            self.banner.show_message("先选中一个纠正点再编辑。", "warning")
            return
        index = rows[0]
        dialog = RouteMarkDialog(self.marks[index], first=index == 0, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        self.marks[index] = dialog.value()
        self._reload()
        self.mark_table.selectRow(index)

    def _remove_mark(self) -> None:
        rows = self._mark_rows()
        if not rows:
            self.banner.show_message("先选中要删除的纠正点。", "warning")
            return
        for index in sorted(rows, reverse=True):
            del self.marks[index]
        self._reload()

    def _move_mark(self, delta: int) -> None:
        rows = self._mark_rows()
        if len(rows) != 1:
            return
        index, target = rows[0], rows[0] + delta
        if not 0 <= target < len(self.marks):
            return
        self.marks.insert(target, self.marks.pop(index))
        self._reload()
        self.mark_table.selectRow(target)

    def _show_insert_menu(self) -> None:
        menu = QMenu(self)
        for kind, label in STEP_KINDS:
            menu.addAction(label, lambda k=kind: self._insert(k))
        menu.addAction("延时", lambda: self._insert("delay"))
        menu.addSeparator()
        for spec in iter_action_specs():
            if spec.key in {kind for kind, _label in STEP_KINDS} or spec.key in ("recorded_input", "ssjj_recording"):
                continue
            menu.addAction(f"脚本动作 · {spec.label}", lambda k=spec.key: self._insert(k, script_action=True))
        menu.exec(self.add_button.mapToGlobal(self.add_button.rect().bottomLeft()))

    def _insert(self, kind: str, *, script_action: bool = False) -> None:
        at = self.duration + 500
        selected = self._input_index()
        if selected is not None:
            at = step_offset(self.inputs[selected]) + 500
        if kind in ACTION_SPECS:
            step = (new_navigation_action(storage.load_app_settings()) if kind == 'ssjj_mojin_navigate'
                    else action_defaults(kind))
        else:
            step = action_defaults("delay")
        step["recorded_at_ms"] = at
        if script_action:
            step["route_script_action"] = True
        self.inputs.append(step)
        self._reload()
        self.banner.show_message("已插入，双击行继续编辑具体内容。", "info")

    def _edit_input(self) -> None:
        index = self._input_index()
        if index is None:
            self.banner.show_message("先选中一步输入再编辑。", "warning")
            return
        step = self.inputs[index]
        old_at = step_offset(step)
        source = {key: copy.deepcopy(value) for key, value in step.items()
                  if key not in ("recorded_at_ms", "route_script_action", "delay_ms")}
        dialog = ActionDialog(self, source, actions=self.inputs, module_objects=self.module_objects,
                              scripts=self.scripts)
        if dialog.exec() != QDialog.Accepted:
            return
        value = dialog.value()
        value["recorded_at_ms"] = old_at
        if step.get("route_script_action"):
            value["route_script_action"] = True
        self.inputs[index] = value
        self._reload()
        self.banner.show_message("已更新，记得保存。", "info")

    def _remove_input(self) -> None:
        index = self._input_index()
        if index is None:
            self.banner.show_message("先选中要删除的输入。", "warning")
            return
        del self.inputs[index]
        self._reload()

    def _move_input(self, delta: int) -> None:
        index = self._input_index()
        if index is None:
            return
        target = index + delta
        if not 0 <= target < len(self.inputs):
            return
        first, second = step_offset(self.inputs[index]), step_offset(self.inputs[target])
        self.inputs[index], self.inputs[target] = self.inputs[target], self.inputs[index]
        self.inputs[index]["recorded_at_ms"], self.inputs[target]["recorded_at_ms"] = first, second
        self._reload()
        self.input_table.selectRow(target if delta > 0 else target)

    def preview_lines(self) -> list[str]:
        return [mark_label(index, mark) for index, mark in enumerate(self.marks)]

    def value(self) -> dict:
        if not self.marks:
            raise ValueError("至少要有一个纠正点（第一个点就是起点）")
        result = dict(self.action)
        result["marks"] = [dict(mark) for mark in self.marks]
        result["inputs"] = sorted((dict(step) for step in self.inputs), key=step_offset)
        result["trajectory"] = [dict(sample) for sample in self.trajectory]
        result["duration_ms"] = self.duration
        validate_recording(result)
        return result
