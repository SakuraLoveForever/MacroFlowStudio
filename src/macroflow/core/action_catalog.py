"""Pure action definitions, defaults and catalogue queries shared by all entry points."""
from __future__ import annotations

import copy
from dataclasses import dataclass, replace as _replace
from typing import Any, Callable, Iterable

from macroflow.core.action_parameters import (
    CHALLENGE_AIM, CREATE_AND_JOIN_ROOM, DEFAULT_FIRE_MODE, DEFAULT_HOLD_MS,
    DEFAULT_HOLD_UNTIL_SETTLE, DEFAULT_INTERVAL_MS, DEFAULT_SECONDS,
    DEFAULT_SKILL, DEFAULT_TARGET, SSJJ_ACCOUNT_LOGIN,
)
from macroflow.core.models import new_action_id


@dataclass(frozen=True, slots=True)
class ActionSpec:
    key: str
    label: str
    group: str
    icon: str
    factory: Callable[[], dict[str, Any]]
    destructive: bool = False


def _base(kind: str, **values: Any) -> dict[str, Any]:
    return {"type": kind, "delay_ms": 0, **values}


def _default_key() -> dict[str, Any]:
    return _base("key", vk=65, name="A", down=True)


def _default_key_press() -> dict[str, Any]:
    return _base("key_press", vk=65, name="A", hold_ms=30)


def _default_key_sequence() -> dict[str, Any]:
    return _base(
        "key_sequence", keys="A", interval_enabled=False, interval_ms=500,
        cycle_interval_enabled=False, cycle_interval_s=20,
    )


def _default_mouse_move() -> dict[str, Any]:
    return _base("mouse_move", mode="absolute", x=0, y=0, dx=0, dy=0)


def _default_click() -> dict[str, Any]:
    return _base("click", button="left", x=0, y=0, hold_ms=30, pos_mode="fixed")


def _default_repeat_click() -> dict[str, Any]:
    return _base("repeat_click", button="left", x=0, y=0, count=2, interval_ms=100, hold_ms=30)


def _default_turn() -> dict[str, Any]:
    return _base("turn", dx=0, dy=0, steps=1, duration_ms=10)


def _default_scroll() -> dict[str, Any]:
    return _base("scroll", dx=0, dy=-1, x=0, y=0, interval_ms=200)


def _default_scroll_sequence() -> dict[str, Any]:
    return _base("scroll_sequence", x=0, y=0, deltas=[-1, -1], interval_ms=200)


def _default_image_match() -> dict[str, Any]:
    return _base(
        "image_match", template="", module_key="", module_ref=False,
        region_mode="template", region=[], threshold=0.85, timeout_ms=0,
        on_found="continue", on_timeout="continue",
    )


def _default_global_detect() -> dict[str, Any]:
    return _base(
        "global_detect", template="", module_key="", module_ref=True,
        region_mode="template", region=[], interval_ms=1000, delay_ms=0, jump_row=0,
    )


def _default_page() -> dict[str, Any]:
    return _base(
        "page", source="screen", page="", ui_key="", mode="enter",
        timeout_ms=3000, on_timeout="continue",
    )


def _default_text_ocr() -> dict[str, Any]:
    return _base(
        "text_ocr", region=[], expected_text="", match_mode="contains",
        timeout_ms=3000, on_found="continue", on_timeout="continue", delay_ms=0,
    )


def _default_ocr_compare() -> dict[str, Any]:
    return _base(
        "ocr_compare", region_mode="screen", region=[], click_region=[],
        separator="/", interval_ms=3000, timeout_ms=3000,
        equal_action="continue", not_equal_action="continue",
        equal_click_count=1, not_equal_click_count=1, button="left", on_timeout="continue",
    )


def _default_multi() -> dict[str, Any]:
    return _base(
        "multi_condition_click", conditions=[
            {"type": "image", "enabled": False, "template": "", "region": []}
            for _ in range(3)
        ], click_region=[], timeout_ms=3000, interval_ms=3000,
    )


def _default_row_list() -> dict[str, Any]:
    return _base(
        "row_list_condition_click", list_region=[], left_region=[], right_region=[],
        click_region=[], row_height=0, left_condition={}, right_condition={}, timeout_ms=3000,
    )


def _default_script_ref() -> dict[str, Any]:
    return _base("script_ref", script="", repeats=1, repeat_interval_ms=0)


def _default_open_app() -> dict[str, Any]:
    return _base("open_app", path="", args="")


def _default_close_app() -> dict[str, Any]:
    return _base("close_app", name="", wait_for_processes=[])


def _default_ssjj_account_login() -> dict[str, Any]:
    return _base(
        SSJJ_ACCOUNT_LOGIN,
        account_id="",
        account_alias="",
        server_id=0,
        clear_page_cache=True,
        close_existing=True,
        wait_for_lobby=True,
        game_dir="",
    )


def _default_match_click() -> dict[str, Any]:
    return _base("match_click", button="left", count=1, hold_ms=30,
                 offset_x=0, offset_y=0)


def _default_close_process() -> dict[str, Any]:
    return _base("close_process", process_name="")


def _default_resolution() -> dict[str, Any]:
    return _base("set_resolution", width=1920, height=1080, refresh_rate=0,
                 scale_percent=100, window={}, after_delay_ms=0)


def _default_activate() -> dict[str, Any]:
    return _base("activate_window", window={})


def _default_jump() -> dict[str, Any]:
    return _base("jump", jump_action_id="", jump_row=0,
                 workflow_repeat_at_least_2=True)


def _default_python() -> dict[str, Any]:
    return _base("python_script", path="", module_bindings={})


def _default_aim() -> dict[str, Any]:
    return _base('ssjj_aim', fire_mode=DEFAULT_FIRE_MODE, target_point=DEFAULT_TARGET,
                 seconds=DEFAULT_SECONDS, use_weapon_skill=DEFAULT_SKILL,
                 hold_until_settle=DEFAULT_HOLD_UNTIL_SETTLE,
                 hold_ms=DEFAULT_HOLD_MS, interval_ms=DEFAULT_INTERVAL_MS)


def _default_route() -> dict[str, Any]:
    return _base("ssjj_route", map_id="", points=[])


def _default_wait_mobs() -> dict[str, Any]:
    return _base("ssjj_wait_mobs_absent", duration_ms=5000)


def _default_recording_route() -> dict[str, Any]:
    return _base("ssjj_recording", map_id="", inputs=[], marks=[])


ACTION_SPECS: dict[str, ActionSpec] = {
    spec.key: spec for spec in (
        ActionSpec("key_press", "键盘敲击", "键盘与文本", "⌨", _default_key_press),
        ActionSpec("key", "键盘按下/松开", "键盘与文本", "⌨", _default_key),
        ActionSpec("key_sequence", "组合按键 / 循环", "键盘与文本", "⌨", _default_key_sequence),
        ActionSpec("text", "输入文本", "键盘与文本", "T", lambda: _base("text", text="", char_delay_ms=10)),
        ActionSpec("click", "鼠标点击", "鼠标与滚轮", "◉", _default_click),
        ActionSpec("repeat_click", "连续点击", "鼠标与滚轮", "↻", _default_repeat_click),
        ActionSpec("mouse_move", "鼠标移动", "鼠标与滚轮", "↖", _default_mouse_move),
        ActionSpec("mouse_button", "鼠标按下/松开", "鼠标与滚轮", "◉",
                   lambda: _base("mouse_button", button="left", down=True)),
        ActionSpec("turn", "相对转向", "鼠标与滚轮", "↺", _default_turn),
        ActionSpec("scroll", "滚轮滚动", "鼠标与滚轮", "↕", _default_scroll),
        ActionSpec("scroll_sequence", "滚轮序列", "鼠标与滚轮", "↕", _default_scroll_sequence),
        ActionSpec("image_match", "模块引用 / 识图", "识别与检测", "▣", _default_image_match),
        ActionSpec("global_detect", "全局检测模块", "识别与检测", "◉", _default_global_detect),
        ActionSpec("text_ocr", "文字识别", "识别与检测", "T", _default_text_ocr),
        ActionSpec("ocr_compare", "OCR 比较", "识别与检测", "⇄", _default_ocr_compare),
        ActionSpec("multi_condition_click", "多条件识别点击", "识别与检测", "⊞", _default_multi),
        ActionSpec("row_list_condition_click", "列表行条件点击", "识别与检测", "▤", _default_row_list),
        ActionSpec("delay", "延时等待", "等待与状态", "◷", lambda: _base("delay", ms=500)),
        ActionSpec("block", "阻塞等待跳转", "等待与状态", "⏸", lambda: _base("block")),
        ActionSpec("page", "页面 / 战斗界面等待", "等待与状态", "◫", _default_page),
        ActionSpec("ssjj_wait_mobs_absent", "等待小怪消失", "等待与状态", "◷", _default_wait_mobs),
        ActionSpec("background_query", "后台大厅查询", "等待与状态", "⇄",
                   lambda: _base("background_query", name="", args=[])),
        ActionSpec("script_ref", "引用脚本", "脚本与流程", "⇄", _default_script_ref),
        ActionSpec("python_script", "脚本逻辑", "脚本与流程", "脚", _default_python),
        ActionSpec("jump", "跳转动作", "脚本与流程", "⇢", _default_jump),
        ActionSpec("jump_current_script_last", "跳转到脚本最后一行", "脚本与流程", "⇥",
                   lambda: _base("jump_current_script_last")),
        ActionSpec("end_current_script", "结束当前脚本", "脚本与流程", "■",
                   lambda: _base("end_current_script")),
        ActionSpec("restart_workflow", "重新执行工作流", "脚本与流程", "↻",
                   lambda: _base("restart_workflow", restart_workflow_target_row=1)),
        ActionSpec("activate_window", "执行前置窗口", "窗口与软件", "▣", _default_activate),
        ActionSpec("rebind_window", "重新绑定窗口", "窗口与软件", "◎",
                   lambda: _base("rebind_window")),
        ActionSpec("open_app", "打开程序", "窗口与软件", "▶", _default_open_app),
        ActionSpec("close_app", "关闭进程", "窗口与软件", "✕", _default_close_app),
        ActionSpec(SSJJ_ACCOUNT_LOGIN, "多账号直登", "窗口与软件", "👤", _default_ssjj_account_login),
        ActionSpec("set_resolution", "设置分辨率", "窗口与软件", "▣", _default_resolution),
        ActionSpec("recorded_input", "录制动作", "录制与跑图", "⏺",
                   lambda: _base("recorded_input", steps=[])),
        ActionSpec("ssjj_recording", "键鼠连续路线", "录制与跑图", "⏺", _default_recording_route),
        ActionSpec("ssjj_route", "坐标跑图", "录制与跑图", "⌖", _default_route),
        ActionSpec("ssjj_aim", "自瞄", "录制与跑图", "◎", _default_aim),
        ActionSpec("ssjj_mojin_navigate", "自动寻路到指定坐标", "录制与跑图", "⌖",
                   lambda: _base("ssjj_mojin_navigate", map_id=None, target=[], algorithm="dijkstra")),
        ActionSpec("ssjj_mojin_aim_start", "开始自瞄小怪 / Boss", "摸金战场", "◎",
                   lambda: _base("ssjj_mojin_aim_start")),
        ActionSpec("ssjj_mojin_aim_stop", "停止自瞄", "摸金战场", "■",
                   lambda: _base("ssjj_mojin_aim_stop")),
        ActionSpec(CREATE_AND_JOIN_ROOM, "创建并加入房间", "插入插件", "▣",
                   lambda: _base(CREATE_AND_JOIN_ROOM, channel="challenge", mode="zombie_siege",
                                 difficulty=1, room_password="132")),
        ActionSpec(CHALLENGE_AIM, "自瞄攻击", "插入插件", "◎",
                   lambda: _base(CHALLENGE_AIM, target_point="feet", seconds=0, use_weapon_skill=True)),
        ActionSpec("notice", "显示提醒", "提醒与说明", "i", lambda: _base("notice", text="", duration_ms=4500)),
        ActionSpec("comment", "注释", "提醒与说明", "≡", lambda: _base("comment", text="")),
        ActionSpec("match_click", "点击识别位置", "模块动作", "◉", _default_match_click),
        ActionSpec("close_process", "关闭识别进程", "模块动作", "✕", _default_close_process),
    )
}
HIDDEN_GROUP = '旧动作（已合并）'
_GROUP_OVERRIDES = {
    'key_press': '键鼠输入', 'key': '键鼠输入', 'key_sequence': '键鼠输入', 'text': '键鼠输入',
    'click': '键鼠输入', 'repeat_click': '键鼠输入', 'mouse_move': '键鼠输入',
    'mouse_button': '键鼠输入', 'turn': '键鼠输入', 'scroll': '键鼠输入',
    'scroll_sequence': '键鼠输入',
    'image_match': '识别与检测', 'global_detect': '识别与检测', 'text_ocr': '识别与检测',
    'ocr_compare': '识别与检测', 'multi_condition_click': '识别与检测',
    'row_list_condition_click': '识别与检测', 'match_click': '识别与检测',
    'delay': '流程与等待', 'block': '流程与等待', 'page': '流程与等待', 'jump': '流程与等待',
    'jump_current_script_last': '流程与等待', 'end_current_script': '流程与等待',
    'restart_workflow': '流程与等待', 'notice': '流程与等待', 'comment': '流程与等待',
    'script_ref': '脚本与插件', 'python_script': '脚本与插件',
    'ssjj_create_and_join_room': '脚本与插件', 'background_query': '脚本与插件',
    'recorded_input': '录制与跑图', 'ssjj_recording': '录制与跑图', 'ssjj_route': '录制与跑图',
    'ssjj_mojin_navigate': '录制与跑图',
    'ssjj_aim': '战斗与自瞄',
    'activate_window': '窗口与系统', 'rebind_window': '窗口与系统', 'open_app': '窗口与系统',
    'close_app': '窗口与系统', 'ssjj_account_login': '窗口与系统', 'set_resolution': '窗口与系统',
    'ssjj_mojin_aim_start': HIDDEN_GROUP, 'ssjj_mojin_aim_stop': HIDDEN_GROUP,
    'ssjj_challenge_aim': HIDDEN_GROUP, 'close_process': HIDDEN_GROUP,
}
ACTION_SPECS = {
    key: _replace(spec, group=_GROUP_OVERRIDES.get(key, spec.group))
    for key, spec in ACTION_SPECS.items()
}
ACTION_GROUPS: dict[str, tuple[str, ...]] = {
    group: tuple(spec.key for spec in ACTION_SPECS.values() if spec.group == group)
    for group in dict.fromkeys(spec.group for spec in ACTION_SPECS.values())
}


def action_spec(kind: str) -> ActionSpec:
    spec = ACTION_SPECS.get(str(kind))
    if spec is None:
        raise KeyError(f"未知动作类型：{kind}")
    return spec



SEQUENCE_MOUSE_NAMES = ("左键", "右键", "中键", "滚轮上", "滚轮下")


def sequence_token(name: str = "", count: int = 1, delay_ms: int | None = None) -> str:
    """Build one key-sequence token, matching the tokens the player parses."""
    if delay_ms is not None:
        value = int(delay_ms)
        if value <= 0:
            raise ValueError("延时必须是正整数毫秒")
        return "[延时:" + str(value) + "]"
    label = str(name or "").strip()
    if label not in SEQUENCE_MOUSE_NAMES:
        raise ValueError("不支持的鼠标操作：" + label)
    if label in ("滚轮上", "滚轮下"):
        try:
            clicks = int(count)
        except (TypeError, ValueError):
            raise ValueError("滚轮次数必须是正整数") from None
        if clicks <= 0:
            raise ValueError("滚轮次数必须是正整数")
        return "[" + label + ":" + str(clicks) + "]"
    return "[" + label + "]"

def action_defaults(kind: str) -> dict[str, Any]:
    action = action_spec(kind).factory()
    # 轨迹类动作只有录制器能给出坐标和标记：新建出来就是空壳，播放时直接报错。
    # 新建菜单里退回到「延时」，免得用户以为一个空动作能跑。
    if kind in {"ssjj_route", "ssjj_recording"}:
        kind = "delay"
        action = action_spec(kind).factory()
    action.setdefault("delay_ms", 0)
    action["action_id"] = new_action_id()
    return action


def action_kind_label(kind: str) -> str:
    spec = ACTION_SPECS.get(str(kind))
    if spec is not None:
        return spec.label
    if str(kind) == "recorded_input":
        return "录制动作"
    return str(kind or "未知动作")


def iter_action_specs(groups: Iterable[str] | None = None) -> Iterable[ActionSpec]:
    for group in (groups or ACTION_GROUPS):
        for key in ACTION_GROUPS[group]:
            yield ACTION_SPECS[key]


def safe_clone_action(action: dict) -> dict:
    clone = copy.deepcopy(action)
    clone.setdefault("action_id", new_action_id())
    return clone
