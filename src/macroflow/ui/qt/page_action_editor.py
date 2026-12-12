"""Native editor for the 页面动作 (page wait/check) action."""
from __future__ import annotations

from .widgets.numeric import FormLayout as QFormLayout, percentage_spin, percentage_value, numeric_field

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from macroflow.core.page_state import PAGE_DEFAULT_THRESHOLD, PAGE_LIBRARY_DIR
from macroflow.core.storage import BASE_DIR

SOURCE_OPTIONS = (("battle_ui", "战斗界面（内存）"), ("screen", "大厅页面（整屏截图）"))
MODE_OPTIONS = (("enter", "等待出现"), ("leave", "等待消失"), ("check", "立即判断"))
TIMEOUT_OPTIONS = (
    ("continue", "继续下一行"),
    ("end_current_script", "结束当前脚本"),
    ("jump", "跳转到脚本行"),
)
BUTTON_OPTIONS = (("left", "左键"), ("right", "右键"), ("middle", "中键"))

# Battle UI names read during this session, reused by later dialogs.
_UI_KEY_CACHE: list[str] = []


def page_library_names() -> list[str]:
    from macroflow.core.page_state import PageMatcher

    try:
        return list(PageMatcher(BASE_DIR / PAGE_LIBRARY_DIR).page_names())
    except Exception:  # noqa: BLE001 - an unreadable library just means no pages
        return []


class PageActionEditor(QWidget):
    """One page action: memory battle-UI wait or screenshot page wait."""

    def __init__(self, action: dict | None, *, actions: list[dict] | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.data = dict(action or {})
        self.actions = list(actions or [])
        self.page_names = page_library_names()
        self._probe_text = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.banner = QLabel("")
        self.banner.setObjectName("Muted")
        self.banner.setWordWrap(True)
        layout.addWidget(self.banner)
        form = QFormLayout()
        layout.addLayout(form)

        self.source_combo = QComboBox()
        for key, label in SOURCE_OPTIONS:
            self.source_combo.addItem(label, key)
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData(
            str(self.data.get("source") or "battle_ui"))))
        form.addRow("来源", self.source_combo)

        battle_row = QWidget()
        battle_layout = QHBoxLayout(battle_row)
        battle_layout.setContentsMargins(0, 0, 0, 0)
        battle_layout.setSpacing(6)
        self.ui_key_combo = QComboBox()
        self.ui_key_combo.setEditable(True)
        self.ui_key_combo.addItems(list(_UI_KEY_CACHE))
        self.ui_key_combo.setCurrentText(str(self.data.get("ui_key") or ""))
        battle_layout.addWidget(self.ui_key_combo, 1)
        from .widgets import standard_button

        battle_layout.addWidget(standard_button("读取当前", self._read_current_ui))
        self.battle_label = QLabel("战斗界面")
        form.addRow(self.battle_label, battle_row)
        self.probe_label = QLabel("")
        self.probe_label.setObjectName("Muted")
        self.probe_label.setWordWrap(True)
        form.addRow("", self.probe_label)

        self.page_combo = QComboBox()
        self.page_combo.addItems(self.page_names)
        saved_page = str(self.data.get("page") or "")
        if saved_page and saved_page not in self.page_names:
            self.page_combo.addItem(f"{saved_page}（页面库中未找到）")
        if saved_page:
            self.page_combo.setCurrentText(saved_page)
        self.page_label = QLabel("页面")
        form.addRow(self.page_label, self.page_combo)
        self.empty_label = QLabel(
            f"页面库为空：请把整页截图放到 {PAGE_LIBRARY_DIR} 后再新建页面动作。")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setWordWrap(True)
        form.addRow("", self.empty_label)

        self.mode_combo = QComboBox()
        for key, label in MODE_OPTIONS:
            self.mode_combo.addItem(label, key)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(
            str(self.data.get("mode") or "enter"))))
        form.addRow("判定方式", self.mode_combo)

        self.threshold_spin = percentage_spin(float(self.data.get("threshold") or PAGE_DEFAULT_THRESHOLD))
        self.threshold_label = QLabel("相似度阈值")
        form.addRow(self.threshold_label, numeric_field(self.threshold_spin))

        timeout_row = QWidget()
        timeout_layout = QHBoxLayout(timeout_row)
        timeout_layout.setContentsMargins(0, 0, 0, 0)
        timeout_layout.setSpacing(8)
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(0, 86400000)
        self.timeout_spin.setSuffix(" ms")
        self.timeout_spin.setValue(max(0, int(self.data.get("timeout_ms") or 3000)))
        timeout_layout.addWidget(numeric_field(self.timeout_spin))
        self.wait_forever_check = QCheckBox("一直等待（不超时）")
        self.wait_forever_check.setChecked(int(self.data.get("timeout_ms") or 3000) <= 0)
        timeout_layout.addWidget(self.wait_forever_check)
        timeout_layout.addStretch(1)
        form.addRow("超时时间", timeout_row)

        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(1, 3600)
        self.interval_spin.setSuffix(" 秒")
        self.interval_spin.setValue(max(1, int(round(
            max(1000, int(self.data.get("interval_ms") or 3000)) / 1000))))
        form.addRow("检测间隔", numeric_field(self.interval_spin))

        click_row = QWidget()
        click_layout = QHBoxLayout(click_row)
        click_layout.setContentsMargins(0, 0, 0, 0)
        self.click_check = QCheckBox("成功后点击")
        self.click_check.setChecked(bool(self.data.get("click")))
        click_layout.addWidget(self.click_check)
        click_layout.addStretch(1)
        form.addRow("成功后", click_row)

        point_row = QWidget()
        point_layout = QHBoxLayout(point_row)
        point_layout.setContentsMargins(0, 0, 0, 0)
        point_layout.setSpacing(8)
        from .action_editor import PointEdit

        self.point_edit = PointEdit(self.data.get("click_point"))
        point_layout.addWidget(self.point_edit, 1)
        self.button_combo = QComboBox()
        for key, label in BUTTON_OPTIONS:
            self.button_combo.addItem(label, key)
        self.button_combo.setCurrentIndex(max(0, self.button_combo.findData(
            str(self.data.get("button") or "left"))))
        point_layout.addWidget(self.button_combo)
        self.count_spin = QSpinBox()
        self.count_spin.setRange(1, 9999)
        self.count_spin.setValue(max(1, int(self.data.get("click_count") or 1)))
        self.count_spin.setSuffix(" 次")
        point_layout.addWidget(numeric_field(self.count_spin))
        form.addRow("点击坐标", point_row)

        self.on_timeout_combo = QComboBox()
        for key, label in TIMEOUT_OPTIONS:
            self.on_timeout_combo.addItem(label, key)
        self.on_timeout_combo.setCurrentIndex(max(0, self.on_timeout_combo.findData(
            str(self.data.get("on_timeout") or "continue"))))
        form.addRow("超时后", self.on_timeout_combo)

        from .action_editor import JumpField

        self.jump_field = JumpField(str(self.data.get("timeout_jump_action_id") or ""),
                                    self.actions)
        form.addRow("跳转目标", self.jump_field)

        notice_row = QWidget()
        notice_layout = QHBoxLayout(notice_row)
        notice_layout.setContentsMargins(0, 0, 0, 0)
        self.notice_check = QCheckBox("命中后显示浮动提醒")
        self.notice_check.setChecked(bool(self.data.get("show_result_notice")))
        notice_layout.addWidget(self.notice_check)
        notice_layout.addStretch(1)
        form.addRow("提醒", notice_row)

        self.after_delay_spin = QSpinBox()
        self.after_delay_spin.setRange(0, 86400000)
        self.after_delay_spin.setSuffix(" ms")
        self.after_delay_spin.setValue(max(0, int(self.data.get("after_delay_ms") or 0)))
        form.addRow("成功后延时", numeric_field(self.after_delay_spin))

        self.source_combo.currentIndexChanged.connect(self._refresh_visibility)
        self.mode_combo.currentIndexChanged.connect(self._refresh_visibility)
        self.wait_forever_check.toggled.connect(self._refresh_visibility)
        self.on_timeout_combo.currentIndexChanged.connect(self._refresh_visibility)
        self.click_check.toggled.connect(self._refresh_visibility)
        self._refresh_visibility()

    def _read_current_ui(self) -> None:
        try:
            from macroflow.execution.memory_plugin import plugin

            snapshot = plugin.read_battle_uis()
        except Exception as exc:  # noqa: BLE001 - probe only works in a match
            self.banner.setText(f"读不到战斗界面：需要先进入对局再读取（{exc}）")
            return
        visible = [name for name, flag in snapshot.items() if flag]
        keys = sorted(set(_UI_KEY_CACHE) | set(snapshot))
        _UI_KEY_CACHE[:] = keys
        current = self.ui_key_combo.currentText()
        self.ui_key_combo.clear()
        self.ui_key_combo.addItems(keys)
        self.ui_key_combo.setCurrentText(
            current or (visible[0] if visible else ""))
        self._probe_text = "当前可见：" + ("、".join(visible) if visible else "（无）")
        self._probe_text += f"　共 {len(snapshot)} 个界面，下拉里可选全部"
        self.banner.setText(self._probe_text)
        self._refresh_visibility()

    def _battle(self) -> bool:
        return str(self.source_combo.currentData()) == "battle_ui"

    def _refresh_visibility(self, *_args: Any) -> None:
        battle = self._battle()
        is_check = str(self.mode_combo.currentData()) == "check"
        wait_forever = self.wait_forever_check.isChecked()
        for widget in (self.battle_label, self.ui_key_combo):
            widget.setVisible(battle)
        self.probe_label.setVisible(battle and bool(self._probe_text))
        self.page_label.setVisible(not battle)
        self.page_combo.setVisible(not battle)
        self.empty_label.setVisible((not battle) and not self.page_names)
        self.threshold_label.setVisible(not battle)
        self.threshold_spin.setVisible(not battle)
        timeout_enabled = not is_check and not wait_forever
        self.timeout_spin.setEnabled(timeout_enabled)
        self.wait_forever_check.setEnabled(not is_check)
        self.interval_spin.setEnabled(not is_check)
        self.point_edit.setEnabled(self.click_check.isChecked())
        self.button_combo.setEnabled(self.click_check.isChecked())
        self.count_spin.setEnabled(self.click_check.isChecked())
        jump_enabled = (not wait_forever
                        and str(self.on_timeout_combo.currentData()) == "jump")
        self.jump_field.setEnabled(jump_enabled)

    def value(self) -> dict[str, Any]:
        source = str(self.source_combo.currentData())
        mode = str(self.mode_combo.currentData())
        wait_forever = self.wait_forever_check.isChecked()
        timeout_ms = 0 if wait_forever or mode == "check" else int(self.timeout_spin.value())
        click = self.click_check.isChecked()
        click_point: list[int] = []
        if click:
            point = self.point_edit.value()
            if len(point) != 2:
                raise ValueError("点击坐标必须是 x,y 两个整数")
            click_point = [int(point[0]), int(point[1])]
        behavior = str(self.on_timeout_combo.currentData() or "continue")
        target_id = ""
        if behavior == "jump":
            target_id = self.jump_field.value()
            if not target_id:
                raise ValueError("请选择超时后的跳转目标")
        result = dict(self.data)
        result.update({
            "type": "page",
            "source": source,
            "mode": mode,
            "timeout_ms": timeout_ms,
            "interval_ms": max(1000, int(self.interval_spin.value()) * 1000),
            "click": click,
            "click_point": click_point,
            "button": str(self.button_combo.currentData() or "left"),
            "click_count": max(1, int(self.count_spin.value())),
            "on_timeout": behavior,
            "timeout_jump_action_id": target_id,
            "show_result_notice": bool(self.notice_check.isChecked()),
            "after_delay_ms": max(0, int(self.after_delay_spin.value())),
        })
        if source == "battle_ui":
            key = self.ui_key_combo.currentText().strip()
            if not key:
                raise ValueError("请点“读取当前”选择战斗界面，或直接输入界面名")
            result["ui_key"] = key
            result.pop("page", None)
            result.pop("threshold", None)
        else:
            name = self.page_combo.currentText().strip()
            if not name:
                raise ValueError(f"请先选择页面；页面截图应放在 {PAGE_LIBRARY_DIR}")
            if name not in self.page_names:
                raise ValueError(f"页面库中没有「{name}」")
            result["page"] = name
            result["threshold"] = percentage_value(self.threshold_spin)
            result.pop("ui_key", None)
        result.pop("timeout_jump_row", None)
        return result
