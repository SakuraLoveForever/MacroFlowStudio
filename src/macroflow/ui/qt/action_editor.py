"""Native action editor and reusable action-list widget.

The form is generated from a small field schema so every action kind has real
controls.  Only deeply nested recorder/route payloads keep a structured text
box; ordinary configuration is never hidden behind raw JSON.
"""
from __future__ import annotations

from .widgets.numeric import (CompactNumberField, FormLayout as QFormLayout, percentage_spin,
                              percentage_value, bare_control, numeric_field,
                              OptionalIntegerField)

import json
from pathlib import Path
from typing import Any, Callable, Iterator

from PySide6.QtCore import Qt, QSortFilterProxyModel, QModelIndex, QPoint, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabBar,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from macroflow.core import storage
from macroflow.core.external_plugins import PLUGINS_DIR, discover_plugins
from macroflow.core.modules import validate_executable_module_references
from macroflow.execution.ssjj_challenge_actions import (
    AIM_TARGETS, CHALLENGE_ACTIONS, CHALLENGE_AIM, CREATE_AND_JOIN_ROOM, ROOM_CHANNELS,
    execution_blocker, room_entries,
)
from macroflow.execution.ssjj_aim import (
    AIM_TARGETS, DEFAULT_FIRE_MODE, DEFAULT_HOLD_MS, DEFAULT_HOLD_UNTIL_SETTLE,
    DEFAULT_INTERVAL_MS, DEFAULT_SECONDS, DEFAULT_SKILL, DEFAULT_TARGET, FIRE_MODES, MAX_MS, MIN_MS,
    aim_action_error as ssjj_aim_action_error,
)
from macroflow.execution.ssjj_room_catalog import (
    adventure_difficulty_choices, adventure_difficulty_label, adventure_difficulty_selection, room_category,
)
from .controls import restrict_integer_input
from .widgets.flow import FlowLayout
from .widgets.dialog import DialogPages, fit_dialog
from .widgets.reorder_table import ReorderTableView, reorder_rows
from macroflow.core.models import (
    NEXT_WORKFLOW_STEP_TARGET_ID,
    SCRIPT_START_TARGET_ID,
    ensure_action_ids,
    new_action_id,
)
from macroflow.services.actions import (
    HIDDEN_GROUP,
    SEQUENCE_MOUSE_NAMES,
    ACTION_SPECS,
    action_defaults,
    action_kind_label,
    action_summary,
    normalize_action_coordinates,
    sequence_token,
    validate_action,
)
from macroflow.services.autoroute_defaults import new_navigation_action
from .action_picker import ActionChoice, ActionPicker
from .models import ActionTableModel, MODULE_CATEGORY_LABELS
from .mojin_entry import MOJIN_LABEL, MOJIN_SCRIPT_PATH
from .screen import WindowPickerDialog, flash_region, flash_region_hidden, pick_offset, pick_point, pick_region
from .theme import PALETTE
from .widgets import Card, NoticeBanner, ghost_button, primary_button, standard_button


def _button_label(value: str) -> str:
    return {"left": "左键", "right": "右键", "middle": "中键"}.get(value, value)


def _room_difficulty_options(entry):
    if entry is None:
        return ()
    if entry.transport == 'rpg':
        return tuple((adventure_difficulty_selection(entry.key, label), label)
                     for label in adventure_difficulty_choices(entry.key))
    return entry.options


BUTTONS = [("left", "左键"), ("right", "右键"), ("middle", "中键")]
ON_RESULT = [("continue", "继续执行"), ("stop", "停止脚本"), ("jump", "跳转目标")]
ON_TIMEOUT = [("continue", "继续执行"), ("stop", "停止脚本"), ("jump", "跳转目标")]
BRANCHES = [("continue", "继续执行"), ("click", "连续点击"), ("jump", "跳转目标")]
BOUND_ACTIONS = {
    "match_click": ("点击识别位置", "◉", {"target": "region", "count": 1, "hold_ms": 30, "button": "left", "offset_x": 0, "offset_y": 0}),
    "close_process": ("关闭识别进程", "✕", {"process_name": ""}),
}
ACCOUNT_ALIAS_ROLE = Qt.UserRole + 1


def ssjj_account_choices(saved_id: str = "", saved_alias: str = "") -> list[tuple[str, str, str]]:
    """(account_id, 显示名, 备注名)；第一项为默认账号，保留库中已不存在的旧选择。"""
    from macroflow.services.ssjj_accounts import SSJJAccountVault, mask_uid

    choices = [("", "默认账号（自动选择）", "")]
    try:
        accounts = SSJJAccountVault().list_accounts()
    except Exception:  # noqa: BLE001 - an unreadable vault must not break editors
        accounts = []
    for item in accounts:
        alias = str(item.get("alias") or item.get("nick") or item["id"])
        uid = mask_uid(item.get("uid") or "")
        state = "免密" if item["session"].get("valid") else "需登录"
        label = f"{alias}（{uid} · {state}）" if uid else f"{alias}（{state}）"
        choices.append((str(item["id"]), label, alias))
    saved_id = str(saved_id or "").strip()
    if saved_id and all(choice[0] != saved_id for choice in choices):
        alias = str(saved_alias or "").strip() or saved_id
        choices.append((saved_id, f"{alias}（未在账号库中找到）", alias))
    return choices


def ssjj_server_choices() -> list[tuple[int, str]]:
    from macroflow.execution.adventure_recovery import SERVERS

    return [(0, "跟随账号默认区服"), *((sid, f"{name} ({sid})") for sid, name in SERVERS.items())]


def fill_account_combo(combo: QComboBox, saved_id: str = "", saved_alias: str = "") -> None:
    combo.clear()
    for account_id, label, alias in ssjj_account_choices(saved_id, saved_alias):
        combo.addItem(label, account_id)
        combo.setItemData(combo.count() - 1, alias, ACCOUNT_ALIAS_ROLE)
    combo.setCurrentIndex(max(0, combo.findData(str(saved_id or "").strip())))


def fill_server_combo(combo: QComboBox, saved: int = 0) -> None:
    combo.clear()
    for server_id, label in ssjj_server_choices():
        combo.addItem(label, server_id)
    try:
        value = int(saved or 0)
    except (TypeError, ValueError):
        value = 0
    combo.setCurrentIndex(max(0, combo.findData(value)))


def _region_text(value: Any) -> str:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return ",".join(str(int(part)) for part in value)
    return ""


def _parse_region(text: str) -> list[int]:
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        return []
    if len(parts) != 4:
        raise ValueError("区域需要 x,y,w,h 四个整数")
    try:
        region = [int(part) for part in parts]
    except ValueError as exc:
        raise ValueError("区域需要四个整数") from exc
    if region[2] <= 0 or region[3] <= 0:
        raise ValueError("区域宽高必须大于 0")
    return region


def _parse_point(text: str) -> list[int]:
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if not parts:
        return []
    if len(parts) != 2:
        raise ValueError("坐标需要 x,y 两个整数")
    try:
        return [int(part) for part in parts]
    except ValueError as exc:
        raise ValueError("坐标需要两个整数") from exc


def _parse_int_list(text: str) -> list[int]:
    parts = [part.strip() for part in str(text).replace("，", ",").split(",") if part.strip()]
    try:
        return [int(part) for part in parts]
    except ValueError as exc:
        raise ValueError("请输入用逗号分隔的整数") from exc


FIELDS: dict[str, list[tuple]] = {
    "match_click": [
        ("count", "点击次数", "int", 1, 9999),
        ("hold_ms", "按住 (ms)", "int", 0, 60000),
        ("button", "鼠标按键", "choice", BUTTONS),
        ("offset_x", "横向偏移", "int", -10000, 10000),
        ("offset_y", "纵向偏移", "int", -10000, 10000),
    ],
    "close_process": [
        ("process_name", "进程名", "process"),
    ],
    "delay": [("ms", "延时 (ms)", "int", 0, 86400000)],
    "key": [
        ("vk", "虚拟键码", "int", 1, 255),
        ("name", "按键名称", "line"),
        ("down", "按下（不勾选为松开）", "bool"),
    ],
    "key_press": [("vk", "虚拟键码", "int", 1, 255), ("name", "按键名称", "line"), ("hold_ms", "按住 (ms)", "int", 0, 60000)],
    "key_sequence": [
        ("keys", "按键序列", "keyseq"),
        ("interval_enabled", "组合键之间加入间隔", "bool"),
        ("interval_ms", "间隔 (ms)", "int", 0, 60000),
        ("cycle_interval_enabled", "循环执行", "bool"),
        ("cycle_interval_s", "循环间隔 (秒)", "int", 1, 86400),
    ],
    "text": [("text", "输入文字", "multiline"), ("char_delay_ms", "字符间隔 (ms)", "int", 0, 5000)],
    "mouse_move": [
        ("mode", "移动方式", "choice", [("absolute", "绝对坐标"), ("relative", "相对位移")]),
        ("x", "X", "int", -100000, 100000),
        ("y", "Y", "int", -100000, 100000),
        ("delta", "相对位移 ΔX,ΔY", "delta_point"),
    ],
    "mouse_button": [("button", "鼠标按键", "choice", BUTTONS), ("down", "按下（不勾选为松开）", "bool")],
    "click": [
        ("button", "鼠标按键", "choice", BUTTONS),
        ("pos_mode", "位置", "choice", [("fixed", "指定坐标"), ("current", "当前鼠标位置")]),
        ("coordinate_space", "坐标基准", "choice", [("screen", "屏幕坐标"), ("client", "绑定窗口客户区")]),
        ("x", "X", "int", -100000, 100000),
        ("y", "Y", "int", -100000, 100000),
        ("hold_ms", "按住 (ms)", "int", 0, 60000),
    ],
    "repeat_click": [
        ("button", "鼠标按键", "choice", BUTTONS),
        ("x", "X", "int", -100000, 100000),
        ("y", "Y", "int", -100000, 100000),
        ("count", "点击次数", "int", 1, 9999),
        ("interval_ms", "点击间隔 (ms)", "int", 0, 60000),
        ("hold_ms", "按住 (ms)", "int", 0, 60000),
    ],
    "turn": [("dx", "ΔX", "int", -100000, 100000), ("dy", "ΔY", "int", -100000, 100000), ("steps", "步数", "int", 1, 9999), ("duration_ms", "每步时长 (ms)", "int", 1, 60000)],
    "scroll": [("dx", "横向滚动量", "int", -100, 100), ("dy", "纵向滚动量", "int", -100, 100), ("x", "X", "int", -100000, 100000), ("y", "Y", "int", -100000, 100000), ("interval_ms", "间隔 (ms)", "int", 0, 60000)],
    "scroll_sequence": [("x", "X", "int", -100000, 100000), ("y", "Y", "int", -100000, 100000), ("deltas", "滚动量序列", "intlist", "逗号分隔，例如 -1,-1,2"), ("interval_ms", "间隔 (ms)", "int", 0, 60000)],
    "image_match": [
        ("module_key", "模块引用", "module"),
        ("module_ref", "使用模块引用", "bool"),
        ("template", "模板图片", "image"),
        ("region", "搜索区域", "region"),
        ("threshold", "相似度", "float", 0.1, 1.0),
        ("timeout_ms", "识别超时 (ms)", "int", 0, 86400000),
        ("on_found", "识别成功后", "choice", ON_RESULT),
        ("on_timeout", "超时后", "choice", ON_TIMEOUT),
        ("found_jump_action_id", "成功跳转目标", "jump"),
        ("timeout_jump_action_id", "超时跳转目标", "jump"),
        ("expected_number", "比较数字", "int_optional"),
        ("after_delay_ms", "完成后等待 (ms)", "int", 0, 86400000),
        ("blocking_timeout_enabled", "阻塞超时后转失败", "bool"),
        ("blocking_timeout_ms", "阻塞超时 (ms)", "int", 0, 86400000),
        ("region_mode", "区域模式", "choice",
         [("screen", "全屏"), ("custom", "自定义区域"), ("window", "绑定窗口"), ("template", "模板区域")]),
        ("interval_ms", "检测间隔 (ms)", "int", 1000, 3600000, 3000),
        ("wait_forever", "持续等待（不按超时退出）", "bool"),
        ("found_delay_ms", "识别成功后等待 (ms)", "int", 0, 86400000),
        ("timeout_delay_ms", "超时后等待 (ms)", "int", 0, 86400000),
        ("click_target", "点击位置", "choice", [("match", "识图区域中心"), ("custom", "自定义坐标")]),
        ("click_point", "自定义点击坐标", "point"),
        ("button", "点击按键", "choice", BUTTONS),
        ("show_result_notice", "显示识别结果提示", "bool"),
        ("fallback_template", "备用模板", "image"),
        ("fallback_switch_ms", "切换到备用模板 (ms)", "int", 0, 86400000, 3000),
        ("fallback_region_mode", "备用模板区域模式", "choice",
         [("screen", "全屏"), ("template", "模板区域"), ("custom", "自定义区域"), ("window", "绑定窗口")]),
        ("fallback_region", "备用模板区域", "region"),
        ("fallback_click", "备用模板命中后点击", "bool", True),
        ("fallback_on_match", "备用模板出现后", "choice",
         [("回到主模板的检测", "回到主模板的检测"), ("直接退出识别", "直接退出识别")]),
    ],
    "global_detect": [
        ("module_key", "模块引用", "module"),
        ("module_ref", "使用模块引用", "bool"),
        ("template", "模板图片", "image"),
        ("region_mode", "区域模式", "choice",
         [("screen", "全屏"), ("custom", "自定义区域"), ("window", "绑定窗口"), ("template", "模板区域")]),
        ("region", "检测区域", "region"),
        ("threshold", "相似度", "float", 0.1, 1.0),
        ("interval_ms", "检测间隔 (ms)", "int", 100, 3600000, 1000),
        ("jump_action_id", "跳转目标", "jump"),
    ],
    "page": [
        ("__page__", "页面动作", "custom"),
    ],
    "text_ocr": [
        ("region", "识别区域", "region"),
        ("region_mode", "区域模式", "choice",
         [("screen", "全屏"), ("custom", "自定义区域"), ("window", "绑定窗口")]),
        ("expected_text", "期望文字", "line"),
        ("match_mode", "匹配方式", "choice", [("contains", "包含"), ("equals", "完全相等")]),
        ("timeout_ms", "识别超时 (ms)", "int", 0, 86400000),
        ("interval_ms", "检测间隔 (ms)", "int", 1000, 3600000, 3000),
        ("on_found", "识别成功后", "choice", ON_RESULT),
        ("found_jump_action_id", "成功跳转目标", "jump"),
        ("found_delay_ms", "识别成功后等待 (ms)", "int", 0, 86400000),
        ("on_timeout", "超时后", "choice", ON_TIMEOUT),
        ("timeout_jump_action_id", "超时跳转目标", "jump"),
        ("timeout_delay_ms", "超时后等待 (ms)", "int", 0, 86400000),
        ("show_result_notice", "显示识别结果提示", "bool", True),
    ],
    "ocr_compare": [
        ("region", "识别区域", "region"),
        ("separator", "数字分隔符", "line"),
        ("click_region", "点击区域", "region"),
        ("button", "点击按键", "choice", BUTTONS),
        ("equal_action", "相等时", "choice", BRANCHES),
        ("equal_click_count", "相等点击次数", "int", 1, 9999),
        ("equal_jump_action_id", "相等跳转目标", "jump"),
        ("not_equal_action", "不相等时", "choice", BRANCHES),
        ("not_equal_click_count", "不相等点击次数", "int", 1, 9999),
        ("not_equal_jump_action_id", "不相等跳转目标", "jump"),
        ("on_timeout", "识别超时后", "choice", ON_TIMEOUT),
        ("timeout_ms", "超时 (ms)", "int", 0, 86400000),
        ("interval_ms", "检测间隔 (ms)", "int", 100, 3600000, 3000),
        ("timeout_jump_action_id", "超时跳转目标", "jump"),
        ("show_result_notice", "显示识别结果提示", "bool"),
    ],
    "multi_condition_click": [
        ("conditions", "条件列表", "json"),
        ("click_region", "点击区域", "region"),
        ("button", "点击按键", "choice", BUTTONS),
        ("click_count", "点击次数", "int", 1, 9999),
        ("timeout_ms", "超时 (ms)", "int", 0, 86400000),
        ("interval_ms", "检测间隔 (ms)", "int", 100, 3600000, 3000),
        ("on_timeout", "超时后", "choice", ON_TIMEOUT),
        ("show_result_notice", "显示识别结果提示", "bool"),
    ],
    "row_list_condition_click": [
        ("__row_list__", "列表条件点击", "custom"),
    ],
    "script_ref": [("script", "脚本文件", "script"), ("repeats", "重复次数", "int", 1, 10000), ("repeat_interval_ms", "重复间隔 (ms)", "int", 0, 86400000)],
    "open_app": [("path", "程序路径", "file"), ("args", "启动参数", "line")],
    "ssjj_account_login": [
        ("account_id", "直登账号", "ssjj_account"),
        ("server_id", "目标区服", "ssjj_server"),
        ("close_existing", "启动前自动关闭运行中的微端/游戏", "bool", True),
        ("clear_page_cache", "启动前清理微端页面缓存", "bool", True),
        ("wait_for_lobby", "启动后等待确认进入所选区服大厅", "bool", True),
        ("game_dir", "微端目录", "line", "留空自动使用多账号中心配置或自动探测"),
    ],
    "close_app": [
        ("name", "进程名", "process"),
        ("wait_for_processes", "启动前等待进程", "intlist", "逗号分隔的进程名"),
        ("elevated_retry", "普通权限失败时以管理员重试", "bool", True),
    ],
    "set_resolution": [("width", "宽度", "int", 320, 16384), ("height", "高度", "int", 240, 16384), ("refresh_rate", "刷新率", "int", 0, 360), ("scale_percent", "缩放 (%)", "int", 50, 500), ("window", "目标窗口", "window"), ("after_delay_ms", "应用后等待 (ms)", "int", 0, 600000)],
    "activate_window": [("window", "目标窗口", "window")],
    "jump": [("jump_action_id", "跳转目标", "jump"), ("workflow_repeat_at_least_2", "至少工作流第二轮才跳转", "bool")],
    "restart_workflow": [("restart_workflow_target_row", "从第几行开始", "int", 1, 99999)],
    "python_script": [("path", "脚本文件", "python_file"), ("module_bindings", "模块绑定", "json")],
    "background_query": [("name", "请求名", "line"), ("args", "参数 (JSON)", "json")],
    "ssjj_route": [("map_id", "地图 ID", "line"), ("points", "路线点", "json")],
    "ssjj_wait_mobs_absent": [("duration_ms", "等待时长 (ms)", "int", 0, 86400000)],
    "ssjj_recording": [("__route__", "坐标路线", "custom")],
    "notice": [("text", "提示文字", "multiline"), ("duration_ms", "显示时长 (ms)", "int", 500, 60000)],
    "comment": [("text", "注释内容", "multiline")],
    "recorded_input": [("steps", "录制输入步骤", "json")],
}


class RegionEdit(QWidget):
    def __init__(self, value: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.edit = QLineEdit(_region_text(value))
        self.edit.setPlaceholderText("留空 = 全屏；x,y,w,h")
        row.addWidget(self.edit, 1)
        row.addWidget(standard_button("框选", self._pick))
        row.addWidget(ghost_button("闪烁区域", self._flash))

    def _pick(self) -> None:
        region = pick_region(self, "框选屏幕区域，松开完成，Esc 取消")
        if region:
            self.edit.setText(",".join(str(part) for part in region))

    def _flash(self) -> None:
        try:
            region = _parse_region(self.edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "识别区域无效", str(exc))
            return
        if not flash_region_hidden(self, region):
            QMessageBox.warning(self, "区域闪烁失败", "请确认区域宽高大于 0；若区域有效，请检查日志中的高亮窗口错误。")

    def value(self) -> list[int]:
        return _parse_region(self.edit.text())

    def set_value(self, value: Any) -> None:
        self.edit.setText(_region_text(value))


class PointEdit(QWidget):
    def __init__(self, value: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        text = ",".join(str(part) for part in value) if isinstance(value, (list, tuple)) and len(value) == 2 else ""
        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText("x,y")
        row.addWidget(self.edit, 1)
        row.addWidget(standard_button("选取", self._pick))

    def _pick(self) -> None:
        point = pick_point(self, "点击屏幕上的目标位置，Esc 取消")
        if point:
            self.edit.setText(",".join(str(part) for part in point))

    def value(self) -> list[int]:
        return _parse_point(self.edit.text())

    def set_value(self, value: Any) -> None:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            self.edit.setText(",".join(str(int(part)) for part in value))
        else:
            self.edit.clear()


class DeltaPointEdit(QWidget):
    """Signed physical-pixel displacement measured by one drag."""

    def __init__(self, dx: Any, dy: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        text = ""
        try:
            text = f"{int(dx or 0)},{int(dy or 0)}"
        except (TypeError, ValueError):
            text = ""
        self.edit = QLineEdit(text)
        self.edit.setPlaceholderText("ΔX,ΔY")
        row.addWidget(self.edit, 1)
        row.addWidget(standard_button("拖动测量", self._measure))

    def _measure(self) -> None:
        offset = pick_offset(self, '按住任意起点拖到终点，松开保存偏移；Esc 取消')
        if offset is not None:
            self.set_value(offset)

    def value(self) -> list[int]:
        return _parse_point(self.edit.text())

    def set_value(self, value: Any) -> None:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            self.edit.setText(",".join(str(int(part)) for part in value))
        else:
            self.edit.clear()


class PathEdit(QWidget):
    def __init__(self, value: str, mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.edit = QLineEdit(str(value or ""))
        row.addWidget(self.edit, 1)
        row.addWidget(standard_button("选择", self._browse))

    def _browse(self) -> None:
        if self.mode == "script":
            path, _ = QFileDialog.getOpenFileName(self, "选择脚本", str(storage.SCRIPTS_DIR), "脚本 (*.json *.py *.txt)")
        elif self.mode == "image":
            path, _ = QFileDialog.getOpenFileName(
                self, "选择图片", str(storage.load_module_images_dir()), "图片 (*.png *.jpg *.jpeg *.bmp)")
        else:
            path, _ = QFileDialog.getOpenFileName(self, "选择程序", "", "程序 (*.exe);;所有文件 (*.*)")
        if path:
            self.edit.setText(str(storage.display_path(path)))

    def value(self) -> str:
        return self.edit.text().strip()

    def set_value(self, value: Any) -> None:
        self.edit.setText(str(value or ""))


class KeySequenceField(QWidget):
    """Key-sequence text plus the token-insertion helpers from the Tk dialog."""

    def __init__(self, value: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.edit = QLineEdit(str(value or ""))
        self.edit.setPlaceholderText("例如 A+B、Ctrl+C、[左键]、[滚轮下:2]、[延时:500]")
        layout.addWidget(self.edit)
        row = FlowLayout()
        self.mouse_combo = QComboBox()
        for name in SEQUENCE_MOUSE_NAMES:
            self.mouse_combo.addItem(name, name)
        row.addWidget(self.mouse_combo)
        self.mouse_count = QSpinBox()
        self.mouse_count.setRange(1, 999)
        self.mouse_count.setValue(1)
        self.mouse_count.setToolTip("滚轮上/下的滚动次数")
        row.addWidget(numeric_field(self.mouse_count))
        row.addWidget(standard_button("插入鼠标操作", self._insert_mouse))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(1, 600000)
        self.delay_spin.setValue(500)
        self.delay_spin.setSuffix(" ms")
        row.addWidget(numeric_field(self.delay_spin))
        row.addWidget(standard_button("插入延时", self._insert_delay))
        layout.addLayout(row)

    def _insert(self, token: str) -> None:
        position = self.edit.cursorPosition()
        text = self.edit.text()
        self.edit.setText(text[:position] + token + text[position:])
        self.edit.setCursorPosition(position + len(token))
        self.edit.setFocus()

    def _insert_mouse(self) -> None:
        name = str(self.mouse_combo.currentData() or "")
        try:
            token = sequence_token(name, self.mouse_count.value())
        except ValueError as exc:
            QMessageBox.warning(self, "无法插入", str(exc))
            return
        self._insert(token)

    def _insert_delay(self) -> None:
        try:
            token = sequence_token(delay_ms=self.delay_spin.value())
        except ValueError as exc:
            QMessageBox.warning(self, "无法插入", str(exc))
            return
        self._insert(token)

    def value(self) -> str:
        return self.edit.text().strip()

    def set_value(self, value: Any) -> None:
        self.edit.setText(str(value or ""))

class _ModuleSearchModel(QSortFilterProxyModel):
    """Keep a category heading whenever one of its module rows matches."""

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        index = model.index(row, 0, parent)
        if row == 0:
            return True
        if model.flags(index) & Qt.ItemIsEnabled:
            return super().filterAcceptsRow(row, parent)
        for child in range(row + 1, model.rowCount(parent)):
            if not model.flags(model.index(child, 0, parent)) & Qt.ItemIsEnabled:
                break
            if super().filterAcceptsRow(child, parent):
                return True
        return False


class ModuleField(QWidget):
    def __init__(self, value: str, objects: dict[str, dict], parent: QWidget | None = None,
                 *, module_kind: str = 'recognition') -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        self.combo.setEditable(True)
        self.combo.setInsertPolicy(QComboBox.NoInsert)
        self.combo.addItem("(未选择模块)", "")
        self.combo.lineEdit().setPlaceholderText("(未选择模块)")
        groups = {category: [] for category in storage.MODULE_CATEGORIES}
        for key, obj in objects.items():
            if obj.get("module_kind") == module_kind:
                groups.get(str(obj.get("category") or "switch"), groups["switch"]).append((key, obj))
        for category, entries in groups.items():
            if not entries:
                continue
            self.combo.addItem(MODULE_CATEGORY_LABELS[category], "")
            self.combo.model().item(self.combo.count() - 1).setEnabled(False)
            for key, obj in sorted(entries, key=lambda item: (str(item[1].get("name") or item[0]).casefold(), item[0])):
                self.combo.addItem(str(obj.get("name") or key), key)
        self.filter_model = _ModuleSearchModel(self)
        self.filter_model.setSourceModel(self.combo.model())
        self.filter_model.setFilterCaseSensitivity(Qt.CaseInsensitive)
        completer = QCompleter(self.filter_model, self)
        completer.setCompletionMode(QCompleter.UnfilteredPopupCompletion)
        self.combo.setCompleter(completer)
        self.combo.lineEdit().textEdited.connect(self.filter_model.setFilterFixedString)
        completer.activated[QModelIndex].connect(self._complete)
        index = self.combo.findData(value)
        if index >= 0:
            self.combo.setCurrentIndex(index)
        row.addWidget(self.combo, 1)

    def value(self) -> str:
        # Typed search text is never a module reference until a row is chosen.
        if self.combo.currentText() != self.combo.itemText(self.combo.currentIndex()):
            return ""
        return str(self.combo.currentData() or "")

    def _complete(self, index) -> None:
        self.combo.setCurrentIndex(self.combo.findData(index.data(Qt.UserRole)))


class JumpField(QWidget):
    def __init__(self, value: str, actions: list[dict], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        self.combo.addItem("（不跳转）", "")
        self.combo.addItem("脚本开头", SCRIPT_START_TARGET_ID)
        self.combo.addItem("工作流下一项", NEXT_WORKFLOW_STEP_TARGET_ID)
        for index, action in enumerate(actions):
            target = str(action.get("action_id") or "")
            if not target:
                continue
            _kind, detail, _delay = action_summary(action)
            self.combo.addItem(f"第 {index + 1} 行 · {detail}", target)
        at = self.combo.findData(str(value or ""))
        if at >= 0:
            self.combo.setCurrentIndex(at)
        row.addWidget(self.combo, 1)

    def value(self) -> str:
        return str(self.combo.currentData() or "")


class WindowField(QWidget):
    def __init__(self, value: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.data = dict(value) if isinstance(value, dict) else {}
        self.label = QLabel(self._text())
        self.label.setObjectName("Muted")
        row.addWidget(self.label, 1)
        row.addWidget(standard_button("选择当前窗口", self._choose))

    def _text(self) -> str:
        if not self.data:
            return "未选择窗口（使用当前绑定窗口）"
        return str(self.data.get("title") or self.data.get("class_name") or "已选择窗口")

    def _choose(self) -> None:
        picker = WindowPickerDialog(self)
        if picker.exec() == QDialog.Accepted and picker.selected:
            self.data = dict(picker.selected)
            self.label.setText(self._text())

    def value(self) -> dict:
        return dict(self.data)


FAILURE_SEGMENT_KINDS = {
    "image_match", "text_ocr", "ocr_compare",
    "multi_condition_click", "row_list_condition_click",
}

_PREVIEW_HANDLER: Callable[[dict, str], None] | None = None


def set_preview_handler(handler: Callable[[dict, str], None] | None) -> None:
    """主窗启动时注入试跑入口（路线编辑器等用它执行临时动作）。"""
    global _PREVIEW_HANDLER
    _PREVIEW_HANDLER = handler


def preview_handler() -> Callable[[dict, str], None] | None:
    return _PREVIEW_HANDLER


_RECORD_HOOK: Callable[[Callable[[list[dict]], None]], bool] | None = None


def set_record_hook(hook: Callable[[Callable[[list[dict]], None]], bool] | None) -> None:
    """Inject the shell recorder so a nested 录制动作 can re-record in place."""
    global _RECORD_HOOK
    _RECORD_HOOK = hook


def record_hook() -> Callable[[Callable[[list[dict]], None]], bool] | None:
    return _RECORD_HOOK

_REGION_HOOK: Callable[[], None] | None = None


def set_region_hook(hook: Callable[[], None] | None) -> None:
    """主窗注入“模板区域管理”入口，动作编辑器据此提供快捷按钮。"""
    global _REGION_HOOK
    _REGION_HOOK = hook


def region_hook() -> Callable[[], None] | None:
    return _REGION_HOOK


_CHALLENGE_DIALOG_WIDTH = 560
_ROOM_ENTRY_ROLE = Qt.UserRole + 1


class _FullWidthCombo(QComboBox):
    def __init__(self):
        super().__init__()
        self.setProperty('_layout_managed', True)
        self.setProperty('_popup_width_managed', True)

    def showPopup(self):
        popup = self.view().window()
        popup.setFixedWidth(self.width())
        super().showPopup()
        left = self.mapToGlobal(QPoint()).x()
        popup.move(left, popup.y())


class ActionDialog(QDialog):
    def __init__(self, parent: QWidget | None, action: dict, *, actions: list[dict] | None = None,
                 module_objects: dict[str, dict] | None = None,
                 scripts: list | None = None,
                 navigation_defaults_apply: Callable[[dict], None] | None = None) -> None:
        super().__init__(parent)
        self.action = dict(action)
        self._navigation_defaults_apply = navigation_defaults_apply
        self.kind = str(action.get("type") or "delay")
        challenge_form = self.kind in CHALLENGE_ACTIONS
        aim_form = self.kind == "ssjj_aim"
        if challenge_form or aim_form:
            self.setProperty('compact_forms', True)
        self.actions = list(actions or [])
        self.module_objects = module_objects or {}
        self.scripts = scripts or []
        self.widgets: dict[str, Any] = {}
        self.setWindowTitle(f"编辑动作 · {action_kind_label(self.kind)}")
        if navigation_defaults_apply is not None:
            self.setWindowTitle('寻路步骤默认值')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.setSpacing(10)
        title = QLabel('自动寻路参数' if navigation_defaults_apply is not None else action_kind_label(self.kind))
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        scroll = None
        body = QWidget()
        image_form = self.kind in {"image_match", "global_detect", "text_ocr", "ocr_compare", "multi_condition_click"}
        if image_form:
            extra_layout = self._add_detection_fields(body)
        else:
            form = QFormLayout(body)
            form.setContentsMargins(0, 0, 0, 0)
            self._add_fields(form)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.NoFrame)
        self.delay_spin: QSpinBox | None = None
        if not aim_form:
            self.delay_spin = QSpinBox()
            self.delay_spin.setRange(0, 86400000)
            self.delay_spin.setValue(int(self.action.get("delay_ms") or 0))
            self.delay_spin.setToolTip("动作执行后的额外等待；0 表示不额外等待")
            if image_form:
                delay_form = QFormLayout()
                delay_form.addRow("额外延迟（ms）", self.delay_spin)
                extra_layout.addLayout(delay_form)
            elif self.kind == CREATE_AND_JOIN_ROOM:
                self.delay_spin.setProperty("_layout_managed", True)
                self.delay_spin.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
                restrict_integer_input(self.delay_spin)
                form.addRow("额外延迟（ms）", bare_control(self.delay_spin))
            elif self.kind == "ssjj_mojin_navigate":
                self.mojin_position.set_delay_field(self.delay_spin)
            else:
                form.addRow("额外延迟（ms）", self.delay_spin)
        self.failure_check: QCheckBox | None = None
        self.failure_editor: ActionListEditor | None = None
        if self.kind in FAILURE_SEGMENT_KINDS:
            self.failure_check = QCheckBox("识别失败 / 超时后先执行这段动作（脚本行级补救）")
            self.failure_check.setChecked(bool(self.action.get("failure_segment_enabled")))
            if image_form:
                self._failure_layout.addWidget(self.failure_check)
            else:
                form.addRow("", self.failure_check)
            self.failure_editor = ActionListEditor(
                "失败代码段", module_objects=self.module_objects,
                actions=[dict(item) for item in (self.action.get("failure_actions") or [])
                         if isinstance(item, dict)],
                scripts=self.scripts,
            )
            if image_form:
                self.failure_editor.setVisible(self.failure_check.isChecked())
                self.failure_check.toggled.connect(self.failure_editor.setVisible)
                self._failure_layout.addWidget(self.failure_editor)
            else:
                self.failure_editor.setEnabled(self.failure_check.isChecked())
                self.failure_check.toggled.connect(self.failure_editor.setEnabled)
                form.addRow(self.failure_editor)
        if scroll is None:
            layout.addWidget(body, 1)
        else:
            scroll.setWidget(body)
            layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox()
        buttons.setCenterButtons(False)
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        save = buttons.addButton("确定", QDialogButtonBox.AcceptRole)
        if navigation_defaults_apply is not None:
            save.setText('保存默认值')
        save.setObjectName("Primary")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        if self.kind == "ssjj_mojin_navigate":
            def update_save(_valid=None):
                save.setEnabled(self.mojin_position.can_save(require_route=navigation_defaults_apply is None))

            self.mojin_position.validChanged.connect(update_save)
            update_save()
            self.finished.connect(self.mojin_position.finish)
        if navigation_defaults_apply is not None:
            options = QHBoxLayout()
            for key, label, default in (('attack_on_route', '途中接战', True),
                                         ('attack_at_goal', '到达终点后攻击', True),
                                         ('use_weapon_skill', '到点武器技能', False)):
                checkbox = QCheckBox(label)
                checkbox.setChecked(action.get(key, default))
                self.widgets[key] = checkbox
                options.addWidget(checkbox)
            layout.addLayout(options)
            layout.addWidget(QLabel('测试路径不保存；结束预览后恢复保存。'))
        if image_form:
            footer = QHBoxLayout()
            hint = QLabel("更改仅在确认后保存")
            hint.setObjectName("Muted")
            footer.addWidget(hint)
            footer.addStretch(1)
            footer.addWidget(buttons)
            layout.addLayout(footer)
        else:
            layout.addWidget(buttons)
        coordinate_form = self.kind == "ssjj_mojin_navigate"
        width = (680 if image_form else 852 if coordinate_form
                 else _CHALLENGE_DIALOG_WIDTH if (challenge_form or aim_form) else None)
        fit_dialog(self, scroll, width=width,
                   height=590 if navigation_defaults_apply is not None else
                   680 if image_form else 498 if coordinate_form else 334 if aim_form else None)
        if coordinate_form:
            self.mojin_position.align_inputs(self.delay_spin)

    def _add_detection_fields(self, body: QWidget) -> QVBoxLayout:
        """Place the existing schema in focused recognition and result pages."""
        fields = {field[0]: field for field in FIELDS[self.kind]}
        self._image_controls = {}
        self._conditional_rows = {}
        for field in fields.values():
            self._add_field(None, field, add_row=False)
            widget = self.widgets[field[0]]
            self._image_controls[field[0]] = numeric_field(widget)
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        self.pages = DialogPages()
        column.addWidget(self.pages)
        recognition = self.pages.add_page("识别")
        success = self.pages.add_page("成功后" if self.kind != 'ocr_compare' else "结果动作")
        timeout = self.pages.add_page("超时后") if 'on_timeout' in fields else None
        advanced = self.pages.add_page("高级")
        self._failure_layout = timeout if timeout is not None else advanced
        placed = set()

        def add(parent, key, caption=None, *, conditional=False):
            if key not in fields:
                return
            placed.add(key)
            holder = QWidget()
            row = QVBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            widget = self.widgets[key]
            if fields[key][2] != 'bool':
                text = caption if caption is not None else fields[key][1].split(" (")[0]
                if text:
                    label = QLabel(text)
                    label.setBuddy(widget)
                    row.addWidget(label)
            row.addWidget(self._image_controls[key])
            parent.addWidget(holder)
            if conditional:
                self._conditional_rows[key] = holder

        for key in ('module_ref', 'module_key', 'template', 'expected_text', 'match_mode',
                    'region_mode', 'region', 'separator', 'conditions'):
            add(recognition, key, '' if key == 'module_key' else None)
        if 'module_ref' in fields:
            description = QLabel("关闭引用后，使用下方独立识图配置。")
            description.setObjectName("Muted")
            description.setWordWrap(True)
            recognition.insertWidget(2, description)
            self.widgets['module_ref'].toggled.connect(self._sync_image_options)
        for key in ('wait_forever', 'show_result_notice'):
            add(recognition, key)
        timing = QHBoxLayout()
        timing.setSpacing(16)
        for key in ('threshold', 'interval_ms', 'timeout_ms'):
            add(timing, key)
        recognition.addLayout(timing)
        for key in ('on_found', 'found_delay_ms', 'found_jump_action_id', 'jump_action_id',
                    'click_target', 'button', 'click_point', 'click_region', 'click_count',
                    'equal_action', 'equal_click_count', 'equal_jump_action_id',
                    'not_equal_action', 'not_equal_click_count', 'not_equal_jump_action_id'):
            add(success, key, conditional=key in {'found_jump_action_id', 'click_point'})
        if timeout is not None:
            for key in ('on_timeout', 'timeout_delay_ms', 'timeout_jump_action_id'):
                add(timeout, key, conditional=key == 'timeout_jump_action_id')
        for key in fields:
            if key not in placed:
                add(advanced, key, conditional=key == 'blocking_timeout_ms')
        for key in ('on_found', 'on_timeout', 'click_target'):
            if key in self.widgets:
                self.widgets[key].currentIndexChanged.connect(self._sync_image_options)
        if 'blocking_timeout_enabled' in self.widgets:
            self.widgets['blocking_timeout_enabled'].toggled.connect(self._sync_image_options)
        self._sync_image_options()
        return advanced

    def _sync_image_options(self, *_args) -> None:
        """Hide inactive branch destinations without discarding their values."""
        for key, selector, expected in (
            ('found_jump_action_id', 'on_found', 'jump'),
            ('timeout_jump_action_id', 'on_timeout', 'jump'),
            ('click_point', 'click_target', 'custom'),
        ):
            if key in self._conditional_rows:
                self._conditional_rows[key].setVisible(
                    self.widgets[selector].currentData() == expected)
        if 'blocking_timeout_ms' in self._conditional_rows:
            self._conditional_rows['blocking_timeout_ms'].setVisible(
                self.widgets['blocking_timeout_enabled'].isChecked())
        if 'module_ref' in self.widgets:
            referenced = self.widgets['module_ref'].isChecked()
            self.widgets['module_key'].setEnabled(referenced)
            for key in ('template', 'region', 'region_mode', 'threshold'):
                self.widgets[key].setEnabled(not referenced)

    def _add_fields(self, form: QFormLayout) -> None:
        if self.kind in CHALLENGE_ACTIONS:
            self._add_challenge_fields(form)
            return
        if self.kind == "ssjj_mojin_navigate":
            from .mojin_position_editor import MojinPositionEditor

            self.mojin_position = MojinPositionEditor(self.action)
            form.addRow(self.mojin_position)
            return
        if self.kind in {"ssjj_mojin_aim_start", "ssjj_mojin_aim_stop"}:
            form.addRow(QLabel(action_summary(self.action)[1]))
            return
        if self.kind == "ssjj_aim":
            self._add_aim_fields(form)
            return
        fields = iter(FIELDS.get(self.kind, []))
        for field in fields:
            key = field[0]
            partner = {"x": "y", "dx": "dy"}.get(key)
            if partner is None:
                self._add_field(form, field)
                continue
            # Axis pairs are adjacent in the schema; keep their original
            # editors and keys so picking and serialization are unchanged.
            second = next(fields)
            assert second[0] == partner
            holder = QWidget()
            column = QVBoxLayout(holder)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            for axis in (field, second):
                self._add_field(form, axis, add_row=False)
                widget = self.widgets[axis[0]]
                label = QLabel(axis[1] if key == "x" else
                               ("横向" if axis[0] == "dx" else "纵向") if self.kind == "scroll"
                               else axis[1])
                label.setBuddy(widget)
                row.addWidget(label)
                row.addWidget(numeric_field(widget))
            row.addStretch(1)
            column.addLayout(row)
            if self.kind == "click" and key == "x":
                self.pick_position_button = standard_button("屏幕取点", self._pick_click_position)
                self.pick_position_button.setToolTip("点击桌面任意位置；已绑定窗口时记录客户区坐标，否则记录屏幕坐标，Esc 取消")
                column.addWidget(self.pick_position_button, 0, Qt.AlignRight)
            caption = "坐标" if key == "x" else "滚动量" if self.kind == "scroll" else "位移"
            form.addRow(caption, holder)

    def _add_aim_fields(self, form: QFormLayout) -> None:
        def add_row(caption, field, hint=""):
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(0)
            label = QLabel(caption)
            label.setFixedWidth(110)
            if caption:
                label.setBuddy(field)
            row.addWidget(label)
            row.addSpacing(8)
            row.addWidget(field)
            if hint:
                note = QLabel(hint)
                note.setObjectName("Muted")
                row.addSpacing(12)
                row.addWidget(note)
            row.addStretch(1)
            form.addRow(holder)
            return holder

        def combo(key, caption, choices, default):
            field = QComboBox()
            field.setProperty("_layout_managed", True)
            field.setFixedWidth(92)
            for value, label in choices:
                field.addItem(label, value)
            field.setCurrentIndex(max(0, field.findData(str(self.action.get(key, default)))))
            self.widgets[key] = field
            add_row(caption, field)
            return field

        def number(key, caption, default, minimum, maximum, hint):
            field = QSpinBox()
            field.setRange(minimum, maximum)
            field.setValue(int(self.action.get(key, default) or default))
            field.setFixedWidth(120)
            field.setAlignment(Qt.AlignRight)
            field.setToolTip(hint)
            self.widgets[key] = field
            return add_row(caption, field, hint)

        mode = combo('fire_mode', '开火方式', FIRE_MODES, DEFAULT_FIRE_MODE)
        combo('target_point', '瞄准位置', AIM_TARGETS, DEFAULT_TARGET)
        self._aim_hold_row = number('hold_ms', '每轮开火 (ms)', DEFAULT_HOLD_MS, MIN_MS, MAX_MS, '每轮按住多久')
        self._aim_interval_row = number('interval_ms', '攻击间隔 (ms)', DEFAULT_INTERVAL_MS, MIN_MS, MAX_MS,
                                        '松开后等多久再开火')
        for key, caption, default in (
            ('use_weapon_skill', '自动使用武器 E 技能', DEFAULT_SKILL),
            ('hold_until_settle', '持续到结算（没怪时等待下一波）', DEFAULT_HOLD_UNTIL_SETTLE),
        ):
            field = QCheckBox(caption)
            field.setChecked(bool(self.action.get(key, default)))
            self.widgets[key] = field
            add_row('', field)
        number('seconds', '总时长 (s)', DEFAULT_SECONDS, 0, 3600, '0 表示不设时间上限')
        priority = QLabel('Boss优先，击杀后换目标')
        priority.setObjectName('Muted')
        add_row('', priority)
        mode.currentIndexChanged.connect(self._sync_aim_fields)
        self._sync_aim_fields()

    def _sync_aim_fields(self, *_args) -> None:
        mode = self.widgets['fire_mode'].currentData()
        self._aim_hold_row.setVisible(mode == 'burst')
        self._aim_interval_row.setVisible(mode in {'tap', 'burst'})

    def _add_challenge_fields(self, form: QFormLayout) -> None:
        def add_widget(key, label, widget):
            caption = QLabel(label)
            caption.setFixedWidth(80)
            caption.setBuddy(widget)
            form.addRow(caption, widget)
            self.widgets[key] = widget
            return widget

        if self.kind == CREATE_AND_JOIN_ROOM:
            self._add_room_fields(form, add_widget)
            return

        target = add_widget("target_point", "瞄准位置", _FullWidthCombo())
        for value, label in AIM_TARGETS:
            target.addItem(label, value)
        target.setCurrentIndex(max(0, target.findData(self.action.get("target_point", "feet"))))
        seconds = QSpinBox()
        seconds.setRange(0, 30)
        seconds.setValue(int(self.action.get("seconds") or 0))
        add_widget("seconds", "攻击时长（s）", seconds)
        skill = QCheckBox("自动使用武器 E 技能")
        skill.setChecked(self.action.get("use_weapon_skill", True))
        skill.setToolTip("战斗中每秒短按一次 E，技能是否生效由游戏判定。")
        self.widgets["use_weapon_skill"] = skill
        form.addRow("", skill)
        info = QLabel("有怪物时持续按住左键。0 秒表示持续到停止或对局结束。")
        info.setObjectName("Muted")
        info.setWordWrap(True)
        form.addRow("", info)
        blocker = execution_blocker(self.kind)
        if blocker:
            status = QLabel(f"内部验证 · {blocker}")
            status.setObjectName("Muted")
            status.setWordWrap(True)
            form.addRow(status)

    def _add_room_fields(self, form: QFormLayout, add_widget) -> None:
        channel = QTabBar()
        channel.setAccessibleName("房间类别")
        channel.setExpanding(True)
        channel.setDrawBase(False)
        channel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        channel.setStyleSheet(f"""
            QTabBar::tab {{
                color: {PALETTE.text}; background: {PALETTE.surface_alt};
                border: 1px solid {PALETTE.border}; border-radius: 5px;
                min-width: 44px; min-height: 26px; padding: 0;
            }}
            QTabBar::tab:selected {{ background: {PALETTE.accent_button}; }}
            QTabBar::tab:hover {{ border-color: {PALETTE.border_strong}; }}
        """)
        for key, label in ROOM_CHANNELS:
            channel.setTabData(channel.addTab(label), key)
        self.widgets["channel"] = channel
        form.addRow(channel)

        group, destination, inline_option = (_FullWidthCombo() for _ in range(3))
        inline_option.setStyleSheet("QComboBox::down-arrow:disabled { image: none; }")
        self.widgets["room_group"] = group
        self.widgets["mode"] = destination
        group_label, destination_label, inline_label = QLabel(), QLabel(), QLabel()
        group_holder, inline_holder = QWidget(), QWidget()
        selectors = QHBoxLayout()
        selectors.setSpacing(8)
        for holder, caption, combo, stretch in (
            (group_holder, group_label, group, 1),
            (QWidget(), destination_label, destination, 2),
            (inline_holder, inline_label, inline_option, 1),
        ):
            caption.setBuddy(combo)
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            column = QVBoxLayout(holder)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(4)
            column.addWidget(caption)
            column.addWidget(combo)
            selectors.addWidget(holder, stretch)
        form.addRow(selectors)

        difficulty = add_widget("difficulty", "难度", _FullWidthCombo())
        password = QLineEdit(self.action.get("room_password", "132"))
        password.setMaxLength(6)
        password.setPlaceholderText("留空为公开房间")
        add_widget("room_password", "房间密码", password)
        status = QLabel()
        status.setObjectName("Muted")
        status.setWordWrap(True)
        form.addRow(status)

        def update_status():
            value = self._room_field_values()
            blocker = execution_blocker(self.kind, action={**self.action, **value}) if value["mode"] else ""
            status.setText(f"内部验证 · {blocker}" if blocker else "")
            form.setRowVisible(status, bool(blocker))
            if scroll := self.findChild(QScrollArea):
                fit_dialog(self, scroll, width=_CHALLENGE_DIALOG_WIDTH, focus=False)

        saved_category = room_category(self.action.get("channel"), self.action.get("mode"))
        saved_key = self.action.get("mode")
        entries_by_group = {}

        def update_options():
            entry = destination.currentData(_ROOM_ENTRY_ROLE)
            options = _room_difficulty_options(entry)
            rpg = entry is not None and entry.transport == 'rpg'
            option = self.widgets["difficulty"]
            inline = option is inline_option
            with QSignalBlocker(option):
                option.clear()
                for value, label in options:
                    option.addItem("固定" if inline and len(options) == 1 else label, label if rpg else value)
                if channel.tabData(channel.currentIndex()) == saved_category and destination.currentData() == saved_key:
                    selected = self.action.get("difficulty")
                    if rpg:
                        pair = (selected, self.action.get('multiple_id', 1))
                        selected = next((label for value, label in options if value == pair), None)
                        if selected is None and pair[1] == 1 and pair[0] in dict(entry.options):
                            # A current base-only request is valid even when the menu expands its numbered tiers.
                            option.addItem(adventure_difficulty_label(entry.key, *pair), pair[0])
                            selected = pair[0]
                    option.setCurrentIndex(max(0, option.findData(selected)))
            label = entry.option_label if entry is not None else "难度"
            caption = inline_label if inline else form.labelForField(difficulty)
            caption.setText(label)
            option.setAccessibleName(label)
            inline_option.setEnabled(len(options) > 1)
            form.setRowVisible(difficulty, not inline and len(options) > 1)
            form.setRowVisible(password, entry is not None and entry.accepts_password)
            update_status()

        def update_destinations():
            category = channel.tabData(channel.currentIndex())
            inline = self.widgets["difficulty"] is inline_option
            entries = room_entries(category) if inline else entries_by_group.get(group.currentData(), ())
            with QSignalBlocker(destination):
                destination.clear()
                for row, entry in enumerate(entries):
                    label = entry.choice_label
                    if inline and entry.group_label != label:
                        label = f"{entry.group_label} · {label}"
                    destination.addItem(label, entry.key)
                    destination.setItemData(row, entry, _ROOM_ENTRY_ROLE)
                if category == saved_category:
                    saved_index = destination.findData(saved_key)
                    if inline or saved_index >= 0:
                        destination.setCurrentIndex(saved_index)
            destination.setEnabled(bool(entries))
            update_options()

        def update_groups(index):
            category = channel.tabData(index)
            inline = category in ("challenge", "activity")
            self.widgets["difficulty"] = inline_option if inline else difficulty
            group_holder.setVisible(not inline)
            inline_holder.setVisible(inline)
            left, right = {
                "adventure": ("章节", "关卡"),
                "challenge": ("模式", "模式"),
                "activity": ("活动", "活动"),
            }.get(category, ("模式", "地图"))
            group_label.setText(left)
            group.setAccessibleName(left)
            destination_label.setText(right)
            destination.setAccessibleName(right)
            entries_by_group.clear()
            saved_group = None
            with QSignalBlocker(group):
                group.clear()
                for entry in room_entries(category):
                    if entry.group_id not in entries_by_group:
                        entries_by_group[entry.group_id] = []
                        group.addItem(entry.group_label, entry.group_id)
                    entries_by_group[entry.group_id].append(entry)
                    if category == saved_category and entry.key == saved_key:
                        saved_group = entry.group_id
                if category == saved_category:
                    group.setCurrentIndex(group.findData(saved_group))
            group.setEnabled(bool(entries_by_group))
            update_destinations()

        selected = next((i for i, (key, _) in enumerate(ROOM_CHANNELS)
                         if key == saved_category), 0)
        channel.setCurrentIndex(selected)
        update_groups(selected)
        channel.currentChanged.connect(update_groups)
        group.currentIndexChanged.connect(update_destinations)
        destination.currentIndexChanged.connect(update_options)
        difficulty.currentIndexChanged.connect(update_status)
        inline_option.currentIndexChanged.connect(update_status)

    def _room_field_values(self) -> dict:
        channel, destination = self.widgets["channel"], self.widgets["mode"]
        entry = destination.currentData(_ROOM_ENTRY_ROLE)
        selected = self.widgets["difficulty"].currentData()
        values = {
            "channel": channel.tabData(channel.currentIndex()),
            "mode": entry.key if entry is not None else None,
            "difficulty": selected,
            "room_password": self.widgets["room_password"].text() if entry and entry.accepts_password else "",
        }
        if entry is not None and entry.transport == 'rpg':
            values['difficulty'], values['multiple_id'] = adventure_difficulty_selection(entry.key, selected)
        return values

    def _add_field(self, form: QFormLayout, field: tuple, *, add_row: bool = True) -> None:
        key, label, kind = field[0], field[1], field[2]
        value = self.action.get(key)
        if kind == "int":
            widget = QSpinBox()
            widget.setRange(int(field[3]), int(field[4]))
            default = int(field[5]) if len(field) > 5 else 0
            widget.setValue(int(value) if value is not None else default)
        elif kind == "float":
            widget = percentage_spin(value if value is not None else 0.85)
        elif kind == "bool":
            widget = QCheckBox(label)
            default = bool(field[3]) if len(field) > 3 else False
            widget.setChecked(bool(value) if value is not None else default)
            if add_row:
                self._add_form_field(form, "", widget, kind, label)
            self.widgets[key] = widget
            return
        elif kind == "choice":
            widget = QComboBox()
            for option_value, option_label in field[3]:
                widget.addItem(option_label, option_value)
            index = widget.findData(str(value or field[3][0][0]))
            widget.setCurrentIndex(max(0, index))
        elif kind == "multiline":
            widget = QPlainTextEdit()
            widget.setPlainText(str(value or ""))
            widget.setFixedHeight(90)
        elif kind == "ssjj_account":
            widget = QComboBox()
            fill_account_combo(widget, str(value or ""), str(self.action.get("account_alias") or ""))
        elif kind == "ssjj_server":
            widget = QComboBox()
            fill_server_combo(widget, value)
        elif kind == "region":
            widget = RegionEdit(value)
        elif kind == "point":
            widget = PointEdit(value)
        elif kind == "int_optional":
            widget = OptionalIntegerField(value)
        elif kind == "intlist":
            widget = QLineEdit(",".join(str(part) for part in value) if isinstance(value, list) else str(value or ""))
            if len(field) > 3:
                widget.setPlaceholderText(str(field[3]))
        elif kind == "image":
            widget = PathEdit(str(value or ""), "image")
            if self.kind in ("image_match", "global_detect") and region_hook() is not None:
                row = bare_control(widget)
                row.layout().addWidget(ghost_button("模板区域", region_hook()))
                row.value = widget.value  # type: ignore[attr-defined]
                widget = row
        elif kind == "file":
            widget = PathEdit(str(value or ""), "file")
        elif kind == "script":
            widget = PathEdit(str(value or ""), "script")
        elif kind == "module":
            widget = ModuleField(str(value or ""), self.module_objects, module_kind='action')
        elif kind == "process":
            from .process_names import ProcessNameField

            widget = ProcessNameField(str(value or ""))
        elif kind == "python_file":
            editor = PathEdit(str(value or ""), "file")
            widget = bare_control(editor)
            widget.layout().addWidget(standard_button("编辑代码", lambda: self._open_python(editor)))
            widget.value = editor.value  # type: ignore[attr-defined]
        elif kind == "custom" and self.kind == "row_list_condition_click":
            from .row_list_editor import RowListConditionEditor

            widget = RowListConditionEditor(self.action, actions=self.actions,
                                            module_objects=self.module_objects)
        elif kind == "custom" and self.kind == "page":
            from .page_action_editor import PageActionEditor

            widget = PageActionEditor(self.action, actions=self.actions)
        elif kind == "custom" and self.kind == "ssjj_recording":
            from .route_editor import RouteEditor

            try:
                widget = RouteEditor(self.action, module_objects=self.module_objects,
                                     scripts=self.scripts, on_test=preview_handler())
            except ValueError as exc:
                widget = QPlainTextEdit(json.dumps(self.action, ensure_ascii=False, indent=2))
                widget.setFixedHeight(220)
                widget.setProperty("json_fallback", True)
                widget.setToolTip(str(exc))
        elif kind == "delta_point":
            widget = DeltaPointEdit(self.action.get("dx"), self.action.get("dy"))
        elif kind == "keyseq":
            widget = KeySequenceField(str(value or ""))
        elif kind == "jump":
            widget = JumpField(str(value or ""), self.actions)
        elif kind == "window":
            widget = WindowField(value)
        elif kind == "json":
            if self.kind == "multi_condition_click" and key == "conditions":
                from .condition_editor import MultiConditionEditor

                widget = MultiConditionEditor(value)
            elif self.kind == "recorded_input" and key == "steps":
                from .recorded_input_editor import RecordedInputEditor

                widget = RecordedInputEditor(
                    [dict(item) for item in (value or []) if isinstance(item, dict)],
                    module_objects=self.module_objects,
                    scripts=self.scripts,
                )
            else:
                value = {} if value is None else value
                text = "" if key == "module_bindings" and value == {} else json.dumps(
                    value, ensure_ascii=False, indent=2)
                widget = QPlainTextEdit(text)
                widget.setFixedHeight(150)
        else:
            widget = QLineEdit(str(value or ""))
            if len(field) > 3:
                widget.setPlaceholderText(str(field[3]))
        if kind in {"int", "float"}:
            for unit, display in (("ms", "ms"), ("秒", "s"), ("%", "%")):
                ending = f" ({unit})"
                if label.endswith(ending):
                    label = f"{label[:-len(ending)]}（{display}）"
                    break
            if widget.suffix() and add_row:
                if not label.endswith("（%）"):
                    label += "（%）"
                widget.setSuffix("")
        if add_row:
            self._add_form_field(form, label, widget, kind, label)
        self.widgets[key] = widget

    def _add_form_field(self, form, label, widget, kind, caption):
        caption_widget = QLabel(label)
        caption_widget.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        caption_widget.setBuddy(widget)
        form.addRow(caption_widget, widget)

    def _pick_click_position(self) -> None:
        from macroflow.input.wininput import screen_to_client

        host = self.parentWidget()
        hwnd = None
        while host is not None:
            context = getattr(host, "context", None)
            if context is not None:
                hwnd = context.bound_hwnd
                break
            host = host.parentWidget()
        point = pick_point(self, "点击屏幕任意位置，Esc 取消；选取后使用指定坐标")
        if point is None:
            return
        x, y = point
        coordinate_space = 'screen'
        if hwnd:
            try:
                x, y = screen_to_client(hwnd, *point)
            except (OSError, ValueError) as exc:
                self.banner.show_message(f"已记录屏幕坐标：{exc}", "warning", 5000)
            else:
                coordinate_space = 'client'
        self.widgets["x"].setValue(x)
        self.widgets["y"].setValue(y)
        mode = self.widgets["pos_mode"]
        mode.setCurrentIndex(mode.findData("fixed"))
        space = self.widgets["coordinate_space"]
        space.setCurrentIndex(space.findData(coordinate_space))

    def _open_python(self, editor: PathEdit) -> None:
        from macroflow.core.storage import resolve_path
        from macroflow.execution.python_editor import open_python_editor

        if not editor.value():
            self.banner.show_message("请先选择脚本文件。", "warning", 5000)
            return
        path = resolve_path(editor.value())
        try:
            open_python_editor(path)
        except Exception as exc:
            self.banner.show_message(f"无法打开编辑器：{exc}", "error", 5000)

    def _collect(self) -> dict:
        for field in self.findChildren(CompactNumberField):
            field.commit()
        for field in self.findChildren(QSpinBox):
            field.interpretText()
        result = dict(self.action)
        if self.kind == CREATE_AND_JOIN_ROOM:
            result.update(self._room_field_values())
        elif self.kind == CHALLENGE_AIM:
            for key, widget in self.widgets.items():
                if isinstance(widget, QComboBox):
                    result[key] = widget.currentData()
                elif isinstance(widget, QSpinBox):
                    result[key] = widget.value()
                elif isinstance(widget, QCheckBox):
                    result[key] = widget.isChecked()
                else:
                    result[key] = widget.text()
        if self.kind in CHALLENGE_ACTIONS:
            errors = validate_action(result)
            if errors:
                raise ValueError(errors[0])
        if self.kind == "ssjj_aim":
            result['fire_mode'] = str(self.widgets['fire_mode'].currentData())
            result['target_point'] = str(self.widgets['target_point'].currentData())
            result['seconds'] = int(self.widgets['seconds'].value())
            result['use_weapon_skill'] = bool(self.widgets['use_weapon_skill'].isChecked())
            result['hold_until_settle'] = bool(self.widgets['hold_until_settle'].isChecked())
            result['hold_ms'] = int(self.widgets['hold_ms'].value())
            result['interval_ms'] = int(self.widgets['interval_ms'].value())
            error = ssjj_aim_action_error(result)
            if error:
                raise ValueError(error)
        if self.kind == "ssjj_mojin_navigate":
            result.pop("combat_stations", None)
            result.pop("aim_distance", None)
            result.pop("waypoints", None)
            result.pop("custom_route", None)
            result.pop("route_drafts", None)
            result.update(self.mojin_position.value())
            if drafts := self.mojin_position.saved_route_drafts():
                result["route_drafts"] = drafts
            if self._navigation_defaults_apply is None:
                errors = validate_action(result)
                if errors:
                    raise ValueError(errors[0])
            else:
                for key in ('attack_on_route', 'attack_at_goal', 'use_weapon_skill'):
                    result[key] = self.widgets[key].isChecked()
        for field in FIELDS.get(self.kind, []):
            key, _label, kind = field[0], field[1], field[2]
            widget = self.widgets[key]
            if kind == "int":
                value = int(widget.value())
            elif kind == "int_optional":
                value = widget.value()
                if value is None:
                    result.pop(key, None)
                    continue
            elif kind == "float":
                value = percentage_value(widget)
            elif kind == "bool":
                value = bool(widget.isChecked())
            elif kind == "choice":
                value = str(widget.currentData())
            elif kind == "ssjj_account":
                value = str(widget.currentData() or "")
                result["account_alias"] = str(widget.currentData(ACCOUNT_ALIAS_ROLE) or "") if value else ""
            elif kind == "ssjj_server":
                value = int(widget.currentData() or 0)
            elif kind == "multiline":
                value = widget.toPlainText()
            elif kind == "region":
                value = widget.value()
            elif kind == "point":
                value = widget.value()
            elif kind == "delta_point":
                delta = widget.value()
                if len(delta) != 2:
                    raise ValueError("相对位移需要 ΔX,ΔY 两个整数")
                result["dx"], result["dy"] = delta
                continue
            elif kind == "keyseq":
                value = widget.value()
            elif kind == "intlist":
                value = _parse_int_list(widget.text())
            elif kind == "custom":
                if self.kind == "ssjj_recording":
                    if widget.property("json_fallback"):
                        try:
                            value = json.loads(widget.toPlainText() or "null")
                        except json.JSONDecodeError as exc:
                            raise ValueError(f"坐标路线不是有效 JSON：{exc.msg}") from exc
                        if not isinstance(value, dict):
                            raise ValueError("坐标路线必须是 JSON 对象")
                    else:
                        value = widget.value()
                    result.update(value)
                    continue
                value = dict(self.action)
                value.update(widget.value())
            elif kind == "json":
                from .condition_editor import MultiConditionEditor

                if isinstance(widget, MultiConditionEditor):
                    value = widget.value()
                elif isinstance(widget, ActionListEditor):
                    value = widget.actions()
                    if value:
                        ensure_action_ids(value)
                else:
                    text = widget.toPlainText()
                    if key == "module_bindings" and not text.strip():
                        text = "{}"
                    try:
                        value = json.loads(text or "null")
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"{field[1]}不是有效 JSON：{exc.msg}") from exc
                    if key == "module_bindings" and not isinstance(value, dict):
                        raise ValueError("模块绑定必须是 JSON 对象，留空表示不绑定。")
            elif kind == "window":
                value = widget.value()
            else:
                value = widget.value() if hasattr(widget, "value") else widget.text().strip()
            result[key] = value
        if self.failure_check is not None and self.failure_editor is not None:
            enabled = bool(self.failure_check.isChecked())
            segment = self.failure_editor.actions() if enabled else []
            if enabled and not segment:
                raise ValueError("已勾选失败代码段，但代码段为空")
            result["failure_segment_enabled"] = enabled
            if segment:
                ensure_action_ids(segment)
            result["failure_actions"] = segment
        result["delay_ms"] = int(self.delay_spin.value()) if self.delay_spin is not None else 0
        if self.kind in {"image_match", "global_detect"}:
            self._validate_module_row(result)
        result.setdefault("action_id", self.action.get("action_id") or new_action_id())
        result["type"] = self.kind
        return result

    def _validate_module_row(self, result: dict) -> None:
        if result.get('module_ref'):
            from macroflow.core.modules import module_action_for_key
            key = str(result.get('module_key') or '').strip()
            module_action_for_key(key, 'switch', modules=self.module_objects)

    def _save(self) -> None:
        if self.kind == 'ssjj_mojin_navigate' and self.mojin_position.preview_active():
            self.banner.show_message('预览测试中不能保存，请先结束预览。', 'info', 5000)
            return
        try:
            result = self._collect()
            if self.kind == "ssjj_mojin_navigate":
                if self._navigation_defaults_apply is not None:
                    self._navigation_defaults_apply(result)
                else:
                    self.mojin_position.save_selected_route()
        except (OSError, ValueError) as exc:
            self.banner.show_message(str(exc), "error", 5000)
            return
        self.action = result
        self.accept()

    def value(self) -> dict:
        return dict(self.action)


class ActionListEditor(QWidget):
    """Table + native add/edit/remove controls for an action segment."""

    def __init__(self, title: str, *, module_objects: dict[str, dict] | None = None,
                 actions: list[dict] | None = None,
                 scripts: list | None = None,
                 on_changed: Callable[[list[dict]], None] | None = None,
                 bound_actions: bool = False,
                 insert_plugins: bool = False,
                 row_run: bool = False,
                 view: ReorderTableView | None = None,
                 filters: QLayout | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.module_objects = module_objects or {}
        self.scripts = scripts or []
        self._on_changed = on_changed
        self.bound_actions = bool(bound_actions)
        self.insert_plugins = insert_plugins
        self.model = ActionTableModel(parent=self, row_run=row_run)
        self.view = view if view is not None else ReorderTableView()
        self.view.rowsDropped.connect(self._drop_rows)
        self.view.setModel(self.model)
        self.view.setSelectionBehavior(QTableView.SelectRows)
        self.view.setSelectionMode(QTableView.ExtendedSelection)
        self.view.setAlternatingRowColors(True)
        self.view.verticalHeader().setVisible(False)
        header = self.view.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        if self.bound_actions:
            header.setMinimumSectionSize(28)
            for section, width in ((0, 32), (1, 120), (3, 64)):
                header.setSectionResizeMode(section, QHeaderView.Fixed)
                header.resizeSection(section, width)
        self.view.doubleClicked.connect(lambda _index: self.edit_selected())
        if self.bound_actions:
            self.view.setFixedHeight(120)
        else:
            self.view.setMinimumHeight(130)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        head = QHBoxLayout() if self.bound_actions else FlowLayout()
        self.toolbar = head
        if self.bound_actions:
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(8)
        elif title:
            heading = QLabel(title)
            heading.setObjectName("SectionTitle")
            head.addWidget(heading)
        add_button = primary_button("添加动作", lambda: self.show_add_dialog())
        add_button.setToolTip("添加动作")
        add_button.setAccessibleName("添加动作")
        head.addWidget(add_button)
        if self.bound_actions:
            head.addStretch(1)
        self.edit_button = standard_button("编辑", self.edit_selected)
        self.up_button = standard_button("上移", lambda: self._move(-1))
        self.down_button = standard_button("下移", lambda: self._move(1))
        self.delete_button = ghost_button("删除", self.remove_selected)
        for button in (self.edit_button, self.up_button, self.down_button, self.delete_button):
            head.addWidget(button)
        layout.addLayout(head)
        if filters is not None:
            layout.addLayout(filters)
        layout.addWidget(self.view, 1)
        self.model.set_module_objects(self.module_objects)
        self.model.set_actions([normalize_action_coordinates(dict(item)) for item in (actions or [])])

    def show_add_dialog(self, index: int | None = None) -> None:
        """Choose an action for a source row, or insert after the current selection."""
        if index is None:
            current = self.view.currentIndex()
            view_model = self.view.model()
            if isinstance(view_model, QSortFilterProxyModel):
                current = view_model.mapToSource(current)
            row = current.row()
            index = row + 1 if row >= 0 else None
        dialog = ActionPicker(self._picker_choices(), self)
        choice = dialog.choice() if dialog.exec() == QDialog.Accepted else None
        dialog.deleteLater()
        if choice is None:
            return
        if choice.script_path:
            self._insert_action({**action_defaults(choice.kind), "path": choice.script_path}, index)
        else:
            self.add_action(choice.kind, index)

    def _picker_choices(self) -> dict[str, list[ActionChoice]]:
        categories: dict[str, list[ActionChoice]] = {}
        for kind, spec in ACTION_SPECS.items():
            if spec.group == HIDDEN_GROUP:
                continue
            # Route entries need recorded data and their action defaults are delays.
            if kind in {"ssjj_route", "ssjj_recording"}:
                continue
            if kind == "match_click" and not self.bound_actions:
                continue
            if execution_blocker(kind):
                continue
            group = "流程与等待" if spec.group == "等待与状态" else spec.group
            categories.setdefault(group, []).append(ActionChoice(kind, spec.label, spec.icon))
        scripts = categories["脚本与插件"]
        scripts.sort(key=lambda choice: choice.kind not in {"script_ref", "python_script"})
        if self.insert_plugins:
            scripts.extend(self._script_plugin_choices())
        return categories

    def _script_plugin_choices(self) -> Iterator[ActionChoice]:
        mojin = storage.BASE_DIR / MOJIN_SCRIPT_PATH
        has_mojin = mojin.is_file()
        seen_paths: set[Path] = set()
        icon = ACTION_SPECS["python_script"].icon
        if has_mojin:
            yield ActionChoice("python_script", MOJIN_LABEL, icon, MOJIN_SCRIPT_PATH)
            seen_paths.add(Path(storage.display_path(mojin)))
        try:
            plugins = discover_plugins()
        except OSError:
            return
        for plugin in plugins:
            if plugin.kind != "script":
                continue
            if has_mojin and plugin.path == PLUGINS_DIR / mojin.name and plugin.name == MOJIN_LABEL:
                continue
            path = storage.display_path(plugin.entry or plugin.path)
            key = Path(path)
            if key in seen_paths:
                continue
            seen_paths.add(key)
            yield ActionChoice("python_script", plugin.name, icon, path)

    def add_action(self, kind: str, index: int | None = None) -> None:
        if kind in BOUND_ACTIONS:
            action = {"type": kind, "delay_ms": 0, **BOUND_ACTIONS[kind][2]}
        else:
            action = (new_navigation_action(storage.load_app_settings()) if kind == 'ssjj_mojin_navigate'
                      else action_defaults(kind))
        dialog = ActionDialog(self, action, actions=self.model.actions(), module_objects=self.module_objects, scripts=self.scripts)
        if dialog.exec() == QDialog.Accepted:
            self._insert_action(dialog.value(), index)

    def _insert_action(self, action: dict, index: int | None) -> None:
        actions = self.model.actions()
        at = len(actions) if index is None else max(0, min(len(actions), index))
        actions.insert(at, action)
        self._commit(actions)
        view_model = self.view.model()
        source = self.model.index(at, 0)
        target = view_model.mapFromSource(source) if isinstance(view_model, QSortFilterProxyModel) else source
        if target.isValid():
            self.view.selectRow(target.row())

    def edit_selected(self) -> None:
        row = self.view.currentIndex().row()
        if row < 0:
            return
        action = self.model.action_at(row)
        if action is None:
            return
        dialog = ActionDialog(self, action, actions=self.model.actions(), module_objects=self.module_objects, scripts=self.scripts)
        if dialog.exec() == QDialog.Accepted:
            actions = self.model.actions()
            actions[row] = dialog.value()
            self._commit(actions)

    def remove_selected(self) -> None:
        rows = sorted({index.row() for index in self.view.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            return
        actions = self.model.actions()
        for row in rows:
            if 0 <= row < len(actions):
                actions.pop(row)
        self._commit(actions)

    def _move(self, direction: int) -> None:
        row = self.view.currentIndex().row()
        if row < 0:
            return
        target = row + direction
        actions = self.model.actions()
        if not 0 <= target < len(actions):
            return
        actions[row], actions[target] = actions[target], actions[row]
        self._commit(actions)
        self.view.selectRow(target)

    def _drop_rows(self, rows, boundary):
        proxy = self.view.model()
        if proxy is not self.model:
            # Filtered results cannot define the position of hidden rows.
            if proxy.rowCount() != self.model.rowCount():
                return
            rows = [proxy.mapToSource(proxy.index(row, 0)).row() for row in rows]
            if boundary < proxy.rowCount():
                boundary = proxy.mapToSource(proxy.index(boundary, 0)).row()
        actions = self.model.actions()
        moved, selected = reorder_rows(actions, rows, boundary)
        if moved != actions:
            self._commit(moved)
            if selected:
                self.view.selectRow(selected[0])

    def _commit(self, actions: list[dict]) -> None:
        actions = [normalize_action_coordinates(dict(item)) for item in actions]
        try:
            validate_executable_module_references(actions, self.module_objects)
        except ValueError as exc:
            QMessageBox.warning(self, "无法写入动作", str(exc))
            return
        ensure_action_ids(actions)
        self.model.set_actions(actions)
        if self._on_changed is not None:
            self._on_changed([dict(item) for item in actions])

    def set_actions(self, actions: list[dict]) -> None:
        self.model.set_actions([normalize_action_coordinates(dict(item)) for item in actions])

    def set_module_objects(self, objects: dict[str, dict]) -> None:
        self.module_objects = objects
        self.model.set_module_objects(objects)

    def actions(self) -> list[dict]:
        return [dict(item) for item in self.model.actions()]
