"""Inline trigger-condition editor for global scripts (Qt native)."""
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, numeric_field, percentage_spin, percentage_value

from pathlib import Path
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from macroflow.core.modules import module_reference_binding
from macroflow.core.module_schema import resolve_bound_module
from macroflow.core.storage import load_template_regions

from .action_editor import RegionEdit
from .widgets import NoticeBanner
from .widgets.dialog import fit_dialog

TRIGGER_MODULE_CATEGORIES = ("switch", "workflow_global", "script_global")
REGION_MODES = (("screen", "全屏"), ("window", "目标窗口"),
                ("template", "模板区域"), ("custom", "自定义区域"))


def trigger_module_options(modules: dict[str, dict]) -> list[tuple[str, str]]:
    """Image modules usable as an inline trigger: [(key, label)]."""
    options: list[tuple[str, str]] = []
    for key, obj in (modules or {}).items():
        if not isinstance(obj, dict):
            continue
        if obj.get("pure_action") or obj.get("category") == "special":
            continue
        if obj.get("module_kind") == "action":
            try:
                bound = resolve_bound_module(obj, modules)
            except (TypeError, ValueError):
                continue
        else:
            bound = obj
        if str(bound.get("recognize") or "image") != "image":
            continue
        name = str(obj.get("name") or key)
        options.append((str(key), name))
    options.sort(key=lambda item: item[1].casefold())
    return options


def trigger_summary(trigger: dict | None) -> str:
    """Human summary shown next to the trigger picker."""
    if not isinstance(trigger, dict) or not trigger:
        return "未配置触发条件"
    name = str(trigger.get("module_key") or "")
    template = str(trigger.get("template") or "")
    parts = [name or (Path(template).name if template else "未设置模板")]
    mode = str(trigger.get("region_mode") or "")
    if mode == "template":
        parts.append("区域：模板")
    elif mode == "window":
        parts.append("区域：目标窗口")
    elif mode == "custom":
        region = trigger.get("region") or []
        if len(region) == 4:
            parts.append("区域：" + ",".join(str(int(part)) for part in region))
    else:
        parts.append("区域：全屏")
    try:
        parts.append(f"持续超过 {int(trigger.get('hold_ms', 1000))} ms")
    except (TypeError, ValueError):
        pass
    return " · ".join(parts)


def build_trigger(*, module_key: str, modules: dict[str, dict], template: str,
                  mode: str, region, threshold: float, interval_seconds: int,
                  hold_ms: int, template_regions=None) -> dict[str, Any]:
    """Validate and normalize a trigger dict (pure; mirrors the old Tk rules)."""
    module_binding = None
    if module_key:
        obj = (modules or {}).get(module_key)
        if not isinstance(obj, dict):
            raise ValueError("所选图片模块已不存在，请重新选择")
        if obj.get("module_kind") == "action":
            bound = resolve_bound_module(obj, modules)
        else:
            bound = obj
        if bound.get("recognize") != "image":
            raise ValueError("所选动作模块必须绑定图像识别")
        module_binding = module_reference_binding(module_key, obj, modules)
    template = str(bound.get("template") or "") if module_binding else str(template or "").strip()
    if not template:
        raise ValueError("请选择或填写模板图片")
    known = template_regions if template_regions is not None else load_template_regions()
    mode = str(mode or "screen")
    out_region: list[int] = []
    if module_binding is not None:
        mode = "template"
        out_region = list(bound.get("region") or [])
    elif template in known:
        mode = "template"
    elif mode == "custom":
        out_region = [int(part) for part in (region or [])]
        if len(out_region) != 4 or out_region[2] <= 0 or out_region[3] <= 0:
            raise ValueError("自定义区域需要 x,y,w,h 四个正整数")
    result: dict[str, Any] = {
        "template": template,
        "threshold": round(min(1.0, max(0.1, float(threshold))), 3),
        "interval_ms": max(1000, int(interval_seconds) * 1000),
        "region_mode": mode,
        "region": out_region,
        "hold_ms": max(0, int(hold_ms)),
        "click_point": None,
        "restart_delay_ms": 0,
        "delay_ms": 0,
    }
    if module_binding is not None:
        result.update(module_binding)
    return result


class TriggerConditionDialog(QDialog):
    """Edit script trigger settings in place; click actions stay in the script body."""

    def __init__(self, trigger: dict | None, modules: dict[str, dict],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("触发条件")
        self.data = dict(trigger or {})
        self.modules = modules or {}
        self.result_trigger: dict | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.setSpacing(10)
        title = QLabel("脚本触发条件")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        form = QFormLayout()
        self.module_combo = QComboBox()
        self.module_combo.addItem("（不使用模块，直接选模板）", "")
        for key, label in trigger_module_options(self.modules):
            self.module_combo.addItem(label, key)
        index = self.module_combo.findData(str(self.data.get("module_key") or ""))
        self.module_combo.setCurrentIndex(max(0, index))
        self.module_combo.currentIndexChanged.connect(self._module_changed)
        form.addRow("图片模块", self.module_combo)
        self.template_combo = QComboBox()
        self.template_combo.setEditable(True)
        self._fill_templates(str(self.data.get("template") or ""))
        form.addRow("模板图片", self.template_combo)
        self.region_mode_combo = QComboBox()
        for value, label in REGION_MODES:
            self.region_mode_combo.addItem(label, value)
        default_mode = str(self.data.get("region_mode") or
                           ("custom" if len(self.data.get("region") or []) == 4 else "screen"))
        self.region_mode_combo.setCurrentIndex(
            max(0, self.region_mode_combo.findData(default_mode)))
        self.region_mode_combo.currentIndexChanged.connect(self._refresh_region_state)
        form.addRow("检测区域", self.region_mode_combo)
        self.region_edit = RegionEdit(self.data.get("region") or [])
        form.addRow("自定义区域", self.region_edit)
        self.threshold_spin = percentage_spin(float(self.data.get("threshold", 0.85) or 0.85))
        form.addRow("相似度", numeric_field(self.threshold_spin))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 60)
        self.interval_spin.setSuffix(" 秒")
        self.interval_spin.setValue(max(1, int(self.data.get("interval_ms", 3000) or 3000) // 1000))
        form.addRow("检测间隔", numeric_field(self.interval_spin))
        self.hold_spin = QSpinBox()
        self.hold_spin.setRange(0, 60000)
        self.hold_spin.setSuffix(" ms")
        self.hold_spin.setValue(int(self.data.get("hold_ms", 1000) or 0))
        form.addRow("持续超过", numeric_field(self.hold_spin))
        layout.addLayout(form)
        hint = QLabel("识别成功后依次执行脚本内的所有动作；执行完继续检测，条件仍满足会再次触发。")
        hint.setWordWrap(True)
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        buttons = QDialogButtonBox()
        clear = buttons.addButton("清除触发", QDialogButtonBox.ResetRole)
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        save = buttons.addButton("保存", QDialogButtonBox.AcceptRole)
        save.setObjectName("Primary")
        clear.clicked.connect(self._clear)
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        layout.addWidget(buttons)
        self._refresh_region_state()
        fit_dialog(self)

    def _fill_templates(self, current: str) -> None:
        names = sorted(load_template_regions().keys())
        if current and current not in names:
            names = [current] + names
        self.template_combo.clear()
        self.template_combo.addItems(names)
        self.template_combo.setCurrentText(current)

    def _module_changed(self, _index: int) -> None:
        key = str(self.module_combo.currentData() or "")
        if not key:
            return
        obj = self.modules.get(key) or {}
        binding = module_reference_binding(key, obj, self.modules)
        template = str(binding.get("template") or "")
        if template:
            self._fill_templates(template)
        self.region_mode_combo.setCurrentIndex(
            max(0, self.region_mode_combo.findData("template")))
        self._refresh_region_state()

    def _refresh_region_state(self) -> None:
        self.region_edit.setEnabled(str(self.region_mode_combo.currentData()) == "custom")

    def _clear(self) -> None:
        self.result_trigger = None
        self.accept()

    def _save(self) -> None:
        try:
            self.result_trigger = self._collect()
        except ValueError as exc:
            self.banner.show_message(str(exc), "danger", 5000)
            return
        self.accept()

    def _collect(self) -> dict[str, Any]:
        return build_trigger(
            module_key=str(self.module_combo.currentData() or ""),
            modules=self.modules,
            template=self.template_combo.currentText(),
            mode=str(self.region_mode_combo.currentData()),
            region=self.region_edit.value(),
            threshold=percentage_value(self.threshold_spin),
            interval_seconds=int(self.interval_spin.value()),
            hold_ms=int(self.hold_spin.value()),
        )
