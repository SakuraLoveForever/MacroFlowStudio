
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, numeric_field

from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QMessageBox,
    QGroupBox,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .action_editor import (
    BUTTONS,
    JumpField,
    ModuleField,
    PathEdit,
    RegionEdit,
    _parse_region,
)
from .widgets.flow import FlowLayout

CONDITION_TYPES = [("image", "图片识别"), ("text", "文字识别"), ("number", "数字比较")]
MATCH_MODES = [("contains", "包含"), ("equals", "完全相等")]
RELATIONS = [("equal", "相等"), ("not_equal", "不相等")]
NO_MATCH_ACTIONS = [("finish", "结束"), ("retry", "重试")]
RESULT_ACTIONS = [("continue", "继续执行"), ("stop", "停止脚本"), ("jump", "跳转目标")]


def _relative_region(region: Any, list_region: list[int], label: str) -> list[int]:
    parsed = _parse_region(",".join(str(int(part)) for part in region)) if region else []
    if not parsed:
        raise ValueError(f"{label}未设置")
    if len(list_region) != 4:
        raise ValueError("请先设置列表区域")
    x, y, width, height = parsed
    return [x - list_region[0], y - list_region[1], width, height]


class _SideCondition(QGroupBox):
    def __init__(self, title: str, condition: dict, modules: dict[str, dict], parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.extra = dict(condition or {})
        form = QFormLayout(self)
        form.setContentsMargins(10, 8, 10, 8)
        self.type_combo = QComboBox()
        for value, label in CONDITION_TYPES:
            self.type_combo.addItem(label, value)
        index = self.type_combo.findData(str(self.extra.get("type") or "text"))
        self.type_combo.setCurrentIndex(max(0, index))
        self.module_field = ModuleField(str(self.extra.get("module_key") or ""), modules)
        self.expected = QLineEdit(str(self.extra.get("expected_text") or ""))
        self.match_combo = QComboBox()
        for value, label in MATCH_MODES:
            self.match_combo.addItem(label, value)
        self.match_combo.setCurrentIndex(max(0, self.match_combo.findData(str(self.extra.get("match_mode") or "contains"))))
        self.separator = QLineEdit(str(self.extra.get("separator") or "/"))
        self.relation_combo = QComboBox()
        for value, label in RELATIONS:
            self.relation_combo.addItem(label, value)
        self.relation_combo.setCurrentIndex(max(0, self.relation_combo.findData(str(self.extra.get("relation") or "equal"))))
        form.addRow("识别方式", self.type_combo)
        form.addRow("图片模块", self.module_field)
        form.addRow("期望文字", self.expected)
        form.addRow("匹配方式", self.match_combo)
        form.addRow("数字分隔符", self.separator)
        form.addRow("数字比较", self.relation_combo)
        self.type_combo.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self) -> None:
        kind = str(self.type_combo.currentData() or "text")
        form = self.layout()
        for widget in (self.module_field, self.expected, self.match_combo, self.separator, self.relation_combo):
            form.setRowVisible(widget, False)
        if kind == "image":
            form.setRowVisible(self.module_field, True)
        elif kind == "text":
            form.setRowVisible(self.expected, True)
            form.setRowVisible(self.match_combo, True)
        else:
            form.setRowVisible(self.separator, True)
            form.setRowVisible(self.relation_combo, True)

    def value(self, side: str) -> dict:
        kind = str(self.type_combo.currentData() or "text")
        if kind == "image":
            key = self.module_field.value()
            if not key:
                raise ValueError(f"{side}侧请选择图片模块")
            return {"type": "image", "module_ref": True, "module_key": key}
        if kind == "text":
            return {
                "type": "text",
                "expected_text": self.expected.text(),
                "match_mode": str(self.match_combo.currentData() or "contains"),
            }
        separator = self.separator.text().strip()
        if not separator:
            raise ValueError(f"{side}侧数字分隔符不能为空")
        return {
            "type": "number",
            "separator": separator,
            "relation": str(self.relation_combo.currentData() or "equal"),
        }



class RowListConditionEditor(QWidget):
    def __init__(self, action: dict, *, actions: list[dict] | None = None,
                 module_objects: dict[str, dict] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.action = dict(action or {})
        modules = module_objects or {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        form = QFormLayout()
        list_region = self.action.get("list_region") or []
        self.list_region = RegionEdit(list_region if len(list_region) == 4 else [])
        offset = list_region if len(list_region) == 4 else [0, 0, 0, 0]
        self.left_region = RegionEdit(self._absolute(self.action.get("left_region"), offset))
        self.right_region = RegionEdit(self._absolute(self.action.get("right_region"), offset))
        self.click_region = RegionEdit(self._absolute(self.action.get("click_region"), offset))
        self.row_height = QSpinBox()
        self.row_height.setRange(1, 10000)
        self.row_height.setValue(int(self.action.get("row_height") or 1))
        self.source_image = PathEdit(str(self.action.get("screenshot_path") or ""), "image")
        form.addRow("列表区域", self.list_region)
        form.addRow("左列区域", self.left_region)
        form.addRow("右列区域", self.right_region)
        form.addRow("点击区域", self.click_region)
        form.addRow("行高 (px)", self.row_height)
        baseline = QPushButton("框选第二行基准")
        baseline.setObjectName("Ghost")
        baseline.clicked.connect(self.pick_second_row_baseline)
        form.addRow("", baseline)
        form.addRow("参考截图", self.source_image)
        layout.addLayout(form)
        tests = FlowLayout()
        screen_test = QPushButton("测试当前屏幕（不点击）")
        screen_test.setObjectName("Ghost")
        screen_test.clicked.connect(lambda: self._test(image_source=False))
        image_test = QPushButton("测试选择的图片（不点击）")
        image_test.setObjectName("Ghost")
        image_test.clicked.connect(lambda: self._test(image_source=True))
        tests.addWidget(screen_test)
        tests.addWidget(image_test)
        layout.addLayout(tests)
        self.left_condition = _SideCondition("左侧条件", self.action.get("left_condition") or {}, modules)
        self.right_condition = _SideCondition("右侧条件", self.action.get("right_condition") or {}, modules)
        layout.addWidget(self.left_condition)
        layout.addWidget(self.right_condition)
        action_form = QFormLayout()
        self.button_combo = QComboBox()
        for value, label in BUTTONS:
            self.button_combo.addItem(label, value)
        self.button_combo.setCurrentIndex(max(0, self.button_combo.findData(str(self.action.get("button") or "left"))))
        self.click_count = QSpinBox()
        self.click_count.setRange(1, 9999)
        self.click_count.setValue(int(self.action.get("click_count") or 1))
        self.no_match_combo = QComboBox()
        for value, label in NO_MATCH_ACTIONS:
            self.no_match_combo.addItem(label, value)
        self.no_match_combo.setCurrentIndex(max(0, self.no_match_combo.findData(str(self.action.get("no_match_action") or "finish"))))
        self.retry_interval = QSpinBox()
        self.retry_interval.setRange(0, 86400000)
        self.retry_interval.setSuffix(" ms")
        self.retry_interval.setValue(int(self.action.get("retry_interval_ms") or 500))
        self.on_found_combo = QComboBox()
        for value, label in RESULT_ACTIONS:
            self.on_found_combo.addItem(label, value)
        self.on_found_combo.setCurrentIndex(max(0, self.on_found_combo.findData(str(self.action.get("on_found") or "continue"))))
        self.found_jump = JumpField(str(self.action.get("found_jump_action_id") or ""), list(actions or []))
        self.on_timeout_combo = QComboBox()
        for value, label in RESULT_ACTIONS:
            self.on_timeout_combo.addItem(label, value)
        self.on_timeout_combo.setCurrentIndex(max(0, self.on_timeout_combo.findData(str(self.action.get("on_timeout") or "continue"))))
        self.timeout_jump = JumpField(str(self.action.get("timeout_jump_action_id") or ""), list(actions or []))
        self.timeout_ms = QSpinBox()
        self.timeout_ms.setRange(0, 86400000)
        self.timeout_ms.setSuffix(" ms")
        self.timeout_ms.setValue(int(self.action.get("timeout_ms") or 0))
        action_form.addRow("点击按键", self.button_combo)
        action_form.addRow("点击次数", numeric_field(self.click_count))
        action_form.addRow("未匹配时", self.no_match_combo)
        action_form.addRow("重试间隔", numeric_field(self.retry_interval))
        action_form.addRow("找到后", self.on_found_combo)
        action_form.addRow("找到跳转", self.found_jump)
        action_form.addRow("超时后", self.on_timeout_combo)
        action_form.addRow("超时跳转", self.timeout_jump)
        action_form.addRow("超时", numeric_field(self.timeout_ms))
        layout.addLayout(action_form)

    def pick_second_row_baseline(self) -> None:
        """Use a selection on the second row's click cell to derive the row height."""
        from macroflow.ui.qt.screen import pick_region

        region = pick_region(self, "请框选第二行的点击区域（与首行点击区域同列）")
        if not region:
            return
        click_region = self.click_region.value()
        if not click_region:
            QMessageBox.information(self, "缺少点击区域", "请先设置首行的点击区域，再框选第二行。")
            return
        height = int(region[1]) + int(region[3]) // 2 - (int(click_region[1]) + int(click_region[3]) // 2)
        if height <= 0:
            QMessageBox.warning(self, "行高无效", "第二行框选区域必须位于首行点击区域下方。")
            return
        self.row_height.setValue(int(height))

    def _test(self, *, image_source: bool) -> None:
        from macroflow.ui.qt.row_diagnostic import test_row_list

        try:
            action = self.value()
        except ValueError as exc:
            QMessageBox.warning(self, "配置未完成", str(exc))
            return
        path = ""
        if image_source:
            path = self.source_image.value().strip()
            if not path:
                QMessageBox.information(self, "缺少参考截图", "测试选择的图片前，请先设置参考截图。")
                return
        if test_row_list(self, action, image_path=path or None) is None:
            QMessageBox.information(self, "无法开始测试", "当前已有列表逐行识别诊断正在执行，请稍候。")

    @staticmethod
    def _absolute(region: Any, list_region: list[int]) -> list[int]:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            return []
        x, y, width, height = (int(part) for part in region)
        return [list_region[0] + x, list_region[1] + y, width, height]

    def value(self) -> dict:
        list_region = self.list_region.value()
        if not list_region:
            raise ValueError("请设置列表区域")
        result = dict(self.action)
        result.update({
            "type": "row_list_condition_click",
            "list_region": list_region,
            "left_region": _relative_region(self.left_region.value(), list_region, "左列区域"),
            "right_region": _relative_region(self.right_region.value(), list_region, "右列区域"),
            "click_region": _relative_region(self.click_region.value(), list_region, "点击区域"),
            "row_height": int(self.row_height.value()),
            "screenshot_path": self.source_image.value(),
            "left_condition": self.left_condition.value("左"),
            "right_condition": self.right_condition.value("右"),
            "button": str(self.button_combo.currentData() or "left"),
            "click_count": int(self.click_count.value()),
            "no_match_action": str(self.no_match_combo.currentData() or "finish"),
            "retry_interval_ms": int(self.retry_interval.value()),
            "on_found": str(self.on_found_combo.currentData() or "continue"),
            "found_jump_action_id": self.found_jump.value(),
            "on_timeout": str(self.on_timeout_combo.currentData() or "continue"),
            "timeout_jump_action_id": self.timeout_jump.value(),
            "timeout_ms": int(self.timeout_ms.value()),
        })
        if not 0 < int(result["row_height"]) <= list_region[3]:
            raise ValueError("行高必须大于零且不能超过列表高度")
        if result["on_found"] == "jump" and not result["found_jump_action_id"]:
            raise ValueError("请选择成功后要跳转的行对象")
        if result["on_timeout"] == "jump" and not result["timeout_jump_action_id"]:
            raise ValueError("请选择失败后要跳转的行对象")
        return result
