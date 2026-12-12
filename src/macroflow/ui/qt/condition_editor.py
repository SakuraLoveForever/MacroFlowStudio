"""Native editors for structured recognition conditions (no raw JSON)."""
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, percentage_spin, percentage_value, numeric_field

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from .theme import PALETTE
from .widgets import muted


TYPES = [("image", "图片识别"), ("ocr", "OCR 识别")]
OCR_MODES = [("text", "文字匹配"), ("number", "数字比较")]
MATCH_MODES = [("contains", "包含"), ("equals", "完全相等")]
RELATIONS = [("equal", "相等"), ("not_equal", "不相等")]


def condition_default(index: int) -> dict[str, Any]:
    return {
        "enabled": index == 0,
        "type": "image",
        "region": [],
        "template": "",
        "threshold": 0.85,
        "ocr_mode": "text",
        "expected_text": "",
        "match_mode": "contains",
        "separator": "/",
        "relation": "equal",
    }


def normalize_conditions(raw: Any) -> list[dict[str, Any]]:
    saved = raw if isinstance(raw, list) else []
    result = []
    for index in range(3):
        base = condition_default(index)
        item = saved[index] if index < len(saved) and isinstance(saved[index], dict) else {}
        base.update(item)
        result.append(base)
    return result


def validate_conditions(conditions: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    enabled_count = 0
    for index, condition in enumerate(conditions[:3]):
        if not condition.get("enabled"):
            continue
        enabled_count += 1
        label = f"条件 {index + 1}"
        region = list(condition.get("region") or [])
        if len(region) != 4 or int(region[2]) <= 0 or int(region[3]) <= 0:
            errors.append(f"{label}：请设置识别区域")
        if condition.get("type") == "image":
            if not str(condition.get("template") or "").strip():
                errors.append(f"{label}：请设置图片模板")
            try:
                threshold = float(condition.get("threshold", 0.85))
            except (TypeError, ValueError):
                threshold = 0.0
            if not 0.1 <= threshold <= 1:
                errors.append(f"{label}：相似度必须在 0.1 到 1.0 之间")
        elif condition.get("type") == "ocr" and condition.get("ocr_mode") == "number":
            if not str(condition.get("separator") or "").strip():
                errors.append(f"{label}：请设置数字分隔符")
    if not enabled_count:
        errors.append("至少需要启用一个条件")
    return errors


class _ConditionSlot(QGroupBox):
    def __init__(self, index: int, condition: dict[str, Any], parent: QWidget | None = None):
        super().__init__(f"条件 {index + 1}", parent)
        from .action_editor import PathEdit, RegionEdit

        self.index = index
        self.extra = {
            key: value for key, value in condition.items()
            if key not in condition_default(index)
        }
        form = QFormLayout(self)
        form.setContentsMargins(10, 8, 10, 8)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        self.enabled = QCheckBox("启用这个条件")
        self.enabled.setChecked(bool(condition.get("enabled")))
        form.addRow("", self.enabled)
        self.type_combo = QComboBox()
        for value, label in TYPES:
            self.type_combo.addItem(label, value)
        self.type_combo.setCurrentIndex(max(0, self.type_combo.findData(str(condition.get("type") or "image"))))
        form.addRow("类型", self.type_combo)
        self.region = RegionEdit(condition.get("region"))
        form.addRow("识别区域", self.region)
        self.template = PathEdit(str(condition.get("template") or ""), "image")
        form.addRow("图片模板", self.template)
        self.threshold = percentage_spin(float(condition.get("threshold", 0.85) or 0.85))
        self.threshold_field = numeric_field(self.threshold)
        form.addRow("相似度", self.threshold_field)
        self.ocr_mode = QComboBox()
        for value, label in OCR_MODES:
            self.ocr_mode.addItem(label, value)
        self.ocr_mode.setCurrentIndex(max(0, self.ocr_mode.findData(str(condition.get("ocr_mode") or "text"))))
        form.addRow("OCR 模式", self.ocr_mode)
        self.expected = QLineEdit(str(condition.get("expected_text") or ""))
        self.expected.setPlaceholderText("留空 = 识别到任意文字")
        form.addRow("OCR 文字", self.expected)
        self.match_mode = QComboBox()
        for value, label in MATCH_MODES:
            self.match_mode.addItem(label, value)
        self.match_mode.setCurrentIndex(max(0, self.match_mode.findData(str(condition.get("match_mode") or "contains"))))
        form.addRow("文字匹配", self.match_mode)
        self.separator = QLineEdit(str(condition.get("separator") or "/"))
        form.addRow("数字分隔符", self.separator)
        self.relation = QComboBox()
        for value, label in RELATIONS:
            self.relation.addItem(label, value)
        self.relation.setCurrentIndex(max(0, self.relation.findData(str(condition.get("relation") or "equal"))))
        form.addRow("数字比较", self.relation)
        if self.extra.get("module_key"):
            note = muted(f"引用模块 {self.extra.get('module_key')}（在模块管理中编辑）")
            note.setWordWrap(True)
            form.addRow("", note)
        self.form = form
        self.type_combo.currentIndexChanged.connect(self._refresh_rows)
        self.ocr_mode.currentIndexChanged.connect(self._refresh_rows)
        self.enabled.toggled.connect(self._refresh_rows)
        self._refresh_rows()

    def _refresh_rows(self) -> None:
        enabled = self.enabled.isChecked()
        self.type_combo.setEnabled(enabled)
        is_image = self.type_combo.currentData() == "image"
        is_number = self.ocr_mode.currentData() == "number"
        rows = {
            "region": self.form.getWidgetPosition(self.region)[0],
            "template": self.form.getWidgetPosition(self.template)[0],
            "threshold": self.form.getWidgetPosition(self.threshold_field)[0],
            "ocr_mode": self.form.getWidgetPosition(self.ocr_mode)[0],
            "expected": self.form.getWidgetPosition(self.expected)[0],
            "match": self.form.getWidgetPosition(self.match_mode)[0],
            "separator": self.form.getWidgetPosition(self.separator)[0],
            "relation": self.form.getWidgetPosition(self.relation)[0],
        }
        for key in ("region", "template", "threshold", "ocr_mode", "expected", "match", "separator", "relation"):
            self.form.setRowVisible(rows[key], enabled)
        if not enabled:
            return
        self.form.setRowVisible(rows["template"], is_image)
        self.form.setRowVisible(rows["threshold"], is_image)
        self.form.setRowVisible(rows["ocr_mode"], not is_image)
        self.form.setRowVisible(rows["expected"], not is_image and not is_number)
        self.form.setRowVisible(rows["match"], not is_image and not is_number)
        self.form.setRowVisible(rows["separator"], not is_image and is_number)
        self.form.setRowVisible(rows["relation"], not is_image and is_number)

    def value(self) -> dict[str, Any]:
        try:
            region = self.region.value()
        except ValueError as exc:
            raise ValueError(f"条件 {self.index + 1}：{exc}") from exc
        try:
            template = self.template.value()
        except ValueError as exc:
            raise ValueError(f"条件 {self.index + 1}：{exc}") from exc
        condition = dict(self.extra)
        condition.update({
            "enabled": bool(self.enabled.isChecked()),
            "type": str(self.type_combo.currentData()),
            "region": region,
        })
        if condition["type"] == "image":
            condition.update({
                "template": template,
                "threshold": percentage_value(self.threshold),
            })
        else:
            mode = str(self.ocr_mode.currentData())
            condition["ocr_mode"] = mode
            if mode == "number":
                condition.update({
                    "separator": self.separator.text().strip() or "/",
                    "relation": str(self.relation.currentData()),
                })
            else:
                condition.update({
                    "expected_text": self.expected.text(),
                    "match_mode": str(self.match_mode.currentData()),
                })
        return condition


class MultiConditionEditor(QWidget):
    """Three fixed condition slots plus the shared click configuration."""

    def __init__(self, value: Any, parent: QWidget | None = None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        hint = muted("三个固定条件槽位：勾选后才参与判断；启用的条件全部满足才会执行点击。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.slots = []
        for index, condition in enumerate(normalize_conditions(value)):
            slot = _ConditionSlot(index, condition, self)
            layout.addWidget(slot)
            self.slots.append(slot)

    def value(self) -> list[dict[str, Any]]:
        conditions = [slot.value() for slot in self.slots]
        errors = validate_conditions(conditions)
        if errors:
            raise ValueError("\n".join(errors))
        return conditions
