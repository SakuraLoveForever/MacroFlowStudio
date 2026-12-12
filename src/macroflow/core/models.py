from __future__ import annotations

import copy
import math
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any
from pathlib import PureWindowsPath


SCRIPT_VERSION = 1
WORKFLOW_VERSION = 1
DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS = 1000
DEFAULT_RECORDED_SCREEN = {"left": 0, "top": 0, "width": 1920, "height": 1080}
ACTION_ID_KEY = "action_id"
# 所有“跳转到某一行对象”的字段名。复制/逐行插入时必须一起重映射，否则目标
# 仍指向源脚本里的 action_id，运行到该分支时报“跳转目标动作已被删除”。
JUMP_TARGET_KEYS = (
    "jump_action_id", "timeout_jump_action_id", "found_jump_action_id",
    "equal_jump_action_id", "not_equal_jump_action_id",
)
RECORDED_AT_KEY = "recorded_at_ms"
# 「录制动作」：一次录制的键鼠操作整体作为**一条**动作插入脚本（列表里只占一行，
# 双击才展开里面的每一步），steps 里存的就是录制原始动作（key/mouse_move/…）。
RECORDED_INPUT_TYPE = "recorded_input"
RECORDED_INPUT_STEPS_KEY = "steps"
INPUT_MODE_KEY = "mode"
PULSE_STARTED_AT_KEY = "pulse_started_at_ms"
PULSE_DURATION_KEY = "pulse_duration_ms"
NEXT_WORKFLOW_STEP_TARGET_ID = "__next_workflow_step__"
SCRIPT_START_TARGET_ID = "__script_start__"
END_CURRENT_SCRIPT_LABEL = "结束当前最里层脚本，继续执行"
SPECIAL_ACTION_LABELS = {
    "restart_workflow": "重新执行工作流",
    "end_current_script": END_CURRENT_SCRIPT_LABEL,
    "jump_current_script_last": "跳转到当前脚本最后一行",
    "block": "阻塞等待跳转",
}


KEY_SEQUENCE_TOKEN = r"[A-Za-z0-9]|\[(?:左键|右键|中键)\]|\[(?:滚轮[上下]|延时):[1-9][0-9]*\]"


def key_sequence_steps(keys: str):
    """Yield elementary inputs lazily so large wheel counts stay interruptible."""
    for match in re.finditer(KEY_SEQUENCE_TOKEN, keys):
        token = match.group()
        if len(token) == 1:
            yield {"type": "key_press", "vk": ord(token.upper())}
        elif token.startswith("[延时:"):
            yield {"type": "delay", "ms": int(token[4:-1])}
        elif token[1:3] == "滚轮":
            direction = 1 if token[3] == "上" else -1
            for _ in range(int(token[5:-1])):
                yield {"type": "scroll", "dy": direction}
        else:
            yield {"type": "click", "button": {"左键": "left", "右键": "right", "中键": "middle"}[token[1:-1]],
                   "pos_mode": "current"}


def key_sequence_parameters(action: dict[str, Any]) -> tuple[str, int, float]:
    keys = action.get("keys", "")
    if not isinstance(keys, str) or not re.fullmatch(f"(?:{KEY_SEQUENCE_TOKEN})+", keys):
        raise ValueError("序列不能为空；支持英文字母、数字、[左键]、[右键]、[中键]、[滚轮上:次数]、[滚轮下:次数]、[延时:毫秒]，次数和延时须为正整数。")
    for count in re.findall(r"\[(?:滚轮[上下]|延时):([0-9]+)\]", keys):
        int(count)
    interval = 0
    if action.get("interval_enabled", False):
        raw_interval = action.get("interval_ms", 500)
        if isinstance(raw_interval, bool) or not str(raw_interval).isascii() or not str(raw_interval).isdecimal():
            raise ValueError("相邻操作间隔必须是非负整数，单位为 ms。")
        interval = int(raw_interval)
    if not action.get("cycle_interval_enabled", False):
        return keys, interval, 0.0
    raw_cycle = action.get("cycle_interval_s", 20)
    try:
        cycle = float(raw_cycle)
    except (TypeError, ValueError):
        raise ValueError("整套执行间隔必须是大于 0 的秒数。") from None
    if isinstance(raw_cycle, bool) or not math.isfinite(cycle) or cycle <= 0:
        raise ValueError("整套执行间隔必须是大于 0 的秒数。")
    return keys, interval, cycle


def special_action_label(action_type: str) -> str:
    """Return the visible name of one fixed special action, or an empty string."""
    return SPECIAL_ACTION_LABELS.get(str(action_type), "")


def script_ref_repeat_count(action: dict[str, Any]) -> int:
    """Return a safe positive execution count for a script reference action."""
    try:
        return max(1, int(action.get("repeats", 1)))
    except (TypeError, ValueError):
        return 1


def new_action_id() -> str:
    return uuid.uuid4().hex


# 滚轮动作的两个方向：正 delta（滚轮远离用户）向上，负 delta 向下。
SCROLL_UP_LABEL = "向上"
SCROLL_DOWN_LABEL = "向下"


def scroll_direction_label(dy: Any) -> str:
    """滚轮动作的滚动方向文字。

    Windows 滚轮 delta 的正负就是方向：正数向上（滚轮远离用户），负数向下。
    """
    try:
        value = int(dy)
    except (TypeError, ValueError):
        value = 0
    return SCROLL_UP_LABEL if value > 0 else SCROLL_DOWN_LABEL


def scroll_clicks(dy: Any) -> int:
    """滚轮动作滚过的格数（方向见 scroll_direction_label，格数至少为 1）。"""
    try:
        value = abs(int(dy))
    except (TypeError, ValueError):
        value = 0
    return max(1, value)


def recorded_input_steps(action: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the folded steps of one recorded action (always a list)."""
    steps = action.get(RECORDED_INPUT_STEPS_KEY)
    if not isinstance(steps, list):
        return []
    return [step for step in steps if isinstance(step, dict)]


def ensure_action_ids(actions: list[dict[str, Any]]) -> bool:
    """Give every action a unique stable identity and migrate legacy row jumps.

    折叠的「录制动作」里的每一步同样要有 id：双击打开后要能选中、编辑、上下移。
    """
    changed = False
    for action in actions:
        if str(action.get("type")) != RECORDED_INPUT_TYPE:
            continue
        steps = recorded_input_steps(action)
        if steps:
            # 先补内层：外层 id 由下面的循环统一发放，顺序不影响结果。
            changed = ensure_action_ids(steps) or changed
    used: set[str] = set()
    for action in actions:
        action_id = str(action.get(ACTION_ID_KEY, "")).strip()
        if not action_id or action_id in used:
            action_id = new_action_id()
            action[ACTION_ID_KEY] = action_id
            changed = True
        used.add(action_id)

    for action in actions:
        if action.get("type") == "jump" and not str(action.get("jump_action_id", "")).strip():
            try:
                legacy_row = int(action.get("jump_row", 0))
            except (TypeError, ValueError):
                legacy_row = 0
            if 1 <= legacy_row <= len(actions):
                action["jump_action_id"] = actions[legacy_row - 1][ACTION_ID_KEY]
                changed = True
        if action.get("type") != "image_match":
            continue
        for behavior, target_key, legacy_key in (
            ("on_timeout", "timeout_jump_action_id", "timeout_jump_row"),
            ("on_found", "found_jump_action_id", "found_jump_row"),
        ):
            if action.get(behavior) != "jump":
                continue
            target_id = str(action.get(target_key, "")).strip()
            if target_id:
                continue
            try:
                legacy_row = int(action.get(legacy_key, 0))
            except (TypeError, ValueError):
                legacy_row = 0
            if 1 <= legacy_row <= len(actions):
                action[target_key] = actions[legacy_row - 1][ACTION_ID_KEY]
                changed = True
    return changed


def clone_actions_with_new_ids(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Clone actions as new objects and keep jumps within the clone connected."""
    clones = copy.deepcopy(actions)
    ensure_action_ids(clones)
    id_map: dict[str, str] = {}
    for clone in clones:
        source_id = str(clone.get(ACTION_ID_KEY, "")).strip()
        replacement = new_action_id()
        clone[ACTION_ID_KEY] = replacement
        if source_id:
            id_map[source_id] = replacement
    for clone in clones:
        for target_key in JUMP_TARGET_KEYS:
            target_id = str(clone.get(target_key, "")).strip()
            if target_id in id_map:
                clone[target_key] = id_map[target_id]
    return clones


def ensure_workflow_step_ids(steps: list[dict[str, Any]]) -> bool:
    """Give every workflow step a stable identity."""
    changed = False
    used: set[str] = set()
    for step in steps:
        step_id = str(step.get("step_id", "")).strip()
        if not step_id or step_id in used:
            step["step_id"] = new_action_id()
            changed = True
        used.add(step_id)
    return changed


@dataclass
class MacroScript:
    name: str = "未命名脚本"
    actions: list[dict[str, Any]] = field(default_factory=list)
    description: str = ""
    settings: dict[str, Any] = field(default_factory=lambda: {
        "record_mode": "auto",
        "recorded_screen": dict(DEFAULT_RECORDED_SCREEN),
    })
    is_global: bool = False
    version: int = SCRIPT_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MacroScript":
        settings = dict(data.get("settings", {}))
        settings.pop("move_interval_ms", None)
        settings.setdefault("recorded_screen", dict(DEFAULT_RECORDED_SCREEN))
        actions = list(data.get("actions", []))
        settings.setdefault("trigger", {})
        # 旧脚本迁移：全局检测曾经是一条动作。现在触发条件移到 settings["trigger"]，
        # 语句体只保留其余动作；迁移幂等（已有 trigger 则跳过）。
        # v1.68 起普通脚本可内嵌全局模块行（global_detect + jump_row），必须跳过。
        if not settings["trigger"]:
            for index, action in enumerate(actions):
                if str(action.get("type")) == "global_detect":
                    if "jump_row" in action:
                        break  # 内嵌全局模块行：保留在语句体中。
                    trigger = dict(action)
                    trigger.pop("type", None)
                    settings["trigger"] = trigger
                    del actions[index]
                    break
        return cls(
            name=str(data.get("name", "未命名脚本")),
            actions=actions,
            description=str(data.get("description", "")),
            settings=settings,
            is_global=bool(data.get("is_global", False)),
            version=int(data.get("version", SCRIPT_VERSION)),
        )


def is_global_script(data: dict[str, Any]) -> bool:
    """A script is global when marked or carries a trigger.

    v1.68 起普通脚本可内嵌全局模块行（global_detect + jump_row），
    它们不代表全局脚本，故不再扫描动作。旧脚本经 from_dict 迁移后
    触发条件已进入 settings["trigger"]。
    """
    if bool(data.get("is_global")):
        return True
    settings = data.get("settings", {})
    return bool(settings.get("trigger"))


def normalize_foreground_processes(value) -> list[str]:
    if not isinstance(value, list):
        return []
    names = []
    for raw in value:
        if not isinstance(raw, str):
            continue
        name = PureWindowsPath(raw.strip().strip('"')).name.casefold()
        if name and name not in names:
            names.append(name)
    return names


def workflow_step_timeout(step: dict, row: int) -> float:
    """Read the independent execution limit for one workflow row."""
    value = step.get("timeout_seconds", 0)
    message = f"工作流第 {row} 行：timeout_seconds 必须是有限的非负秒数。"
    if type(value) not in (int, float) or value < 0:
        raise ValueError(message)
    try:
        seconds = float(value)
    except OverflowError:
        raise ValueError(message) from None
    if not math.isfinite(seconds):
        raise ValueError(message)
    if seconds and (step.get("kind") or "script") not in ("script", "module"):
        raise ValueError(f"工作流第 {row} 行：timeout_seconds 仅支持普通脚本、动作和模块。")
    return seconds


@dataclass
class Workflow:
    name: str = "未命名工作流"
    steps: list[dict[str, Any]] = field(default_factory=list)
    start_resolution: dict[str, Any] | None = None
    end_resolution: dict[str, Any] | None = None
    foreground_minimize_processes: list[str] = field(default_factory=list)
    foreground_minimize_interval_ms: int = 3000
    version: int = WORKFLOW_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Workflow":
        steps = []
        for row, raw_step in enumerate(data.get("steps", []), 1):
            step = dict(raw_step)
            workflow_step_timeout(step, row)
            if step.get("kind") == "plugin":
                step.pop("config", None)
                step.pop("before_ms", None)
            step.setdefault("repeat_interval_ms", DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS)
            step.setdefault("enabled", True)
            step.setdefault("unlimited", False)
            if step.get("kind") != "global_module":
                step.setdefault("original_repeats", step.get("repeats", 1))
            steps.append(step)
        ensure_workflow_step_ids(steps)
        try:
            foreground_minimize_interval_ms = int(data.get("foreground_minimize_interval_ms", 3000))
            if not 1000 <= foreground_minimize_interval_ms <= 60000:
                foreground_minimize_interval_ms = 3000
        except (TypeError, ValueError, OverflowError):
            foreground_minimize_interval_ms = 3000
        try:
            version = int(data.get("version", WORKFLOW_VERSION))
        except (TypeError, ValueError):
            version = WORKFLOW_VERSION
        return cls(
            name=str(data.get("name", "未命名工作流")),
            steps=steps,
            start_resolution=(dict(data["start_resolution"])
                              if isinstance(data.get("start_resolution"), dict) else None),
            end_resolution=(dict(data["end_resolution"])
                            if isinstance(data.get("end_resolution"), dict) else None),
            foreground_minimize_processes=normalize_foreground_processes(
                data.get("foreground_minimize_processes", [])),
            foreground_minimize_interval_ms=foreground_minimize_interval_ms,
            version=version,
        )
