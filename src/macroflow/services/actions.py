"""Action catalogue, defaults, validation and native-display summaries.

This module intentionally has no UI imports.  The Qt editor and the tests use
the same catalogue, so adding a new action cannot silently create a menu entry
without a usable default or summary.
"""
from __future__ import annotations

from math import isfinite
from pathlib import Path
from typing import Any

from macroflow.core.action_catalog import (
    ACTION_GROUPS, ACTION_SPECS, HIDDEN_GROUP, SEQUENCE_MOUSE_NAMES, ActionSpec,
    action_defaults, action_kind_label, action_spec, iter_action_specs,
    safe_clone_action, sequence_token,
)
from macroflow.core.action_parameters import (
    AIM_TARGETS, CHALLENGE_AIM, CREATE_AND_JOIN_ROOM, DEFAULT_COMBO_COOLDOWN_MS,
    DEFAULT_FIRE_MODE, DEFAULT_HOLD_MS, DEFAULT_HOLD_UNTIL_SETTLE,
    DEFAULT_INTERVAL_MS, DEFAULT_SECONDS, DEFAULT_SKILL, DEFAULT_TARGET, FIRE_MODES,
    NAVIGATION_AIM_TARGETS, NAVIGATION_ALGORITHMS, NAVIGATION_CORRIDOR_TOLERANCE,
    NAVIGATION_ENGAGE_DISTANCE, ROUTE_SLOT_1, ROUTE_SLOT_2, ROUTE_SLOT_LABELS,
    ROUTE_SLOTS, SSJJ_ACCOUNT_LOGIN,
)
from macroflow.core.models import (
    END_CURRENT_SCRIPT_LABEL, NEXT_WORKFLOW_STEP_TARGET_ID, SCRIPT_START_TARGET_ID,
    key_sequence_parameters, JUMP_TARGET_KEYS, recorded_input_steps, scroll_clicks,
    scroll_direction_label,
)


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _frame(action: dict[str, Any]) -> bool:
    """路线动作必须带一帧有效的源地图尺寸，播放器拿它把坐标缩放到本机。"""
    frame = action.get("source_screen")
    if not isinstance(frame, dict):
        return False
    return all(_positive(frame.get(key)) for key in ("width", "height"))


def module_display_name(action: dict, module_objects: dict | None) -> str:
    key = str(action.get("module_key") or action.get("template") or "").strip()
    obj = (module_objects or {}).get(key)
    if obj is None and module_objects is None and key:
        # Execution-detail logs are rendered without the Qt context's module
        # snapshot. Resolve the live registry so valid module references are
        # not displayed as "模块已失效" merely because no snapshot was passed.
        from macroflow.core.storage import registered_module_object

        obj = registered_module_object(key)
    name = str((obj or {}).get("name") or action.get("module_name") or action.get("name") or "").strip()
    if name and not name.startswith("module:"):
        return name
    if key.startswith("module:"):
        return "未命名模块" if obj is not None else "模块已失效"
    return Path(key.replace("\\", "/")).stem or "未设置模块"


def trace_action_text(event: dict) -> str:
    """Short '种类 · 内容' label for the execution mini window."""
    action = event.get("action") if isinstance(event, dict) else None
    try:
        kind, detail, _delay = action_summary(action if isinstance(action, dict) else {})
    except Exception:  # noqa: BLE001 - a broken row still gets a label
        return "动作"
    return f"{kind} · {detail}" if detail else kind


def action_row_index(actions: list[dict]) -> dict[str, int]:
    """Map action id -> 1-based row number for jump labels in summaries."""
    return {
        str(action.get("action_id")): index + 1
        for index, action in enumerate(actions)
        if isinstance(action, dict) and str(action.get("action_id") or "").strip()
    }


def _jump_target(action: dict, action_rows: dict[str, int] | None, key: str = "jump_action_id") -> str:
    target = str(action.get(key) or "").strip()
    if target == SCRIPT_START_TARGET_ID:
        return "脚本开头"
    if target == NEXT_WORKFLOW_STEP_TARGET_ID:
        return "工作流下一项"
    row = (action_rows or {}).get(target)
    if row:
        return f"第 {row} 行"
    return f"第 {max(1, int(action.get('jump_row') or 1))} 行" if target or action.get("jump_row") else "未设置"


def _region_text(region: Any) -> str:
    if isinstance(region, (list, tuple)) and len(region) == 4:
        try:
            x, y, width, height = (int(v) for v in region)
        except (TypeError, ValueError):
            return "区域无效"
        return f"({x},{y}) {width}×{height}" if width > 0 and height > 0 else "全屏"
    return "全屏"


def _render_delay(action: dict) -> str:
    # 手改过的脚本文件里 delay_ms 可能是 "abc"、{} 这类值：表格渲染直接调这里，
    # 抛出去就是整张表空白，所以先兜成 0。
    try:
        delay_ms = max(0, int(action.get("delay_ms", 0) or 0))
    except (TypeError, ValueError):
        delay_ms = 0
    return f"{delay_ms} ms"


def _account_login_summary(action: dict) -> str:
    from macroflow.execution.adventure_recovery import SERVERS

    selector = str(action.get("account_id") or "").strip()
    fallback_alias = str(action.get("account_alias") or "").strip()
    matched = None
    if selector:
        try:
            from macroflow.services.ssjj_accounts import SSJJAccountVault

            accounts = SSJJAccountVault().list_accounts()
            matched = next(
                (
                    item for item in accounts
                    if selector in {str(item.get("id") or ""), str(item.get("uid") or "")}
                    or selector.casefold() in {str(item.get("alias") or "").casefold(), str(item.get("nick") or "").casefold()}
                ),
                None,
            )
        except Exception:
            matched = None
    if matched is not None:
        account_label = str(matched.get("alias") or matched.get("nick") or selector)
    elif selector:
        account_label = fallback_alias or selector
    else:
        account_label = "默认账号"

    raw_server = int(action.get("server_id") or 0)
    if raw_server and raw_server in SERVERS:
        server_label = SERVERS[raw_server]
    elif matched is not None:
        server_label = str(matched.get("server_name") or "账号默认区服")
    else:
        server_label = "账号默认区服"

    parts = [account_label, server_label]
    if action.get("close_existing", True) is False:
        parts.append("不关闭旧微端")
    if action.get("wait_for_lobby", True) is False:
        parts.append("仅启动不等待")
    return " · ".join(parts)


def action_summary(
    action: dict,
    action_rows: dict[str, int] | None = None,
    module_objects: dict | None = None,
) -> tuple[str, str, str]:
    """Return ``(kind label, parameter text, delay text)`` for the table.

    表格、执行明细、插件动作列表都直接吃这个返回值，而脚本文件可以被人手改：
    任何一行的数字字段写成 "abc" 都会让 int() 抛出，Qt 的 data() 一抛就是整张
    表空白。降级成一行「配置有误」比整表消失有用得多。
    """
    try:
        return _action_summary(action, action_rows, module_objects)
    except Exception:  # noqa: BLE001 - a broken row must still render
        return "动作", "配置有误", _render_delay(action)


def _action_summary(
    action: dict,
    action_rows: dict[str, int] | None = None,
    module_objects: dict | None = None,
) -> tuple[str, str, str]:
    kind = str(action.get("type") or "")
    delay = _render_delay(action)
    if kind == "delay":
        return "延时", f"等待 {int(action.get('ms', 0))} ms", delay
    if kind == "key":
        state = "按下" if action.get("down", True) else "松开"
        return "键盘", f"{state} {action.get('name') or action.get('vk')}", delay
    if kind == "key_press":
        return "键盘", f"敲击 {action.get('name') or action.get('vk')} · 按住 {int(action.get('hold_ms', 30))} ms", delay
    if kind == "key_sequence":
        try:
            keys, interval, cycle = key_sequence_parameters(action)
        except ValueError as exc:
            return "组合按键", f"配置无效：{exc}", delay
        extra = f" · 间隔 {interval} ms" if interval else ""
        extra += f" · 每 {cycle:g} 秒循环" if cycle else " · 单次"
        return "组合按键", f"{keys}{extra}", delay
    if kind == "text":
        return "输入文本", str(action.get("text", "")).replace("\n", "↵") or "（空）", delay
    if kind == "mouse_move":
        if action.get("mode") == "relative":
            return "鼠标移动", f"相对 ΔX={int(action.get('dx', 0))} ΔY={int(action.get('dy', 0))}", delay
        return "鼠标移动", f"移动到 ({int(action.get('x', 0))}, {int(action.get('y', 0))})", delay
    if kind == "mouse_button":
        state = "按下" if action.get("down", True) else "松开"
        button = {"left": "左键", "right": "右键", "middle": "中键"}.get(
            str(action.get("button", "left")), str(action.get("button", "left")))
        return "鼠标按键", f"{state} {button}", delay
    if kind == "click":
        button = {"left": "左键", "right": "右键", "middle": "中键"}.get(
            str(action.get("button", "left")), str(action.get("button", "left")))
        where = "当前位置" if action.get("pos_mode") == "current" else f"({int(action.get('x', 0))}, {int(action.get('y', 0))})"
        return "点击", f"{button} @ {where} · 按住 {int(action.get('hold_ms', 30))} ms", delay
    if kind == "repeat_click":
        return "连续点击", (
            f"({int(action.get('x', 0))}, {int(action.get('y', 0))}) × "
            f"{max(1, int(action.get('count', 2)))} · 间隔 {int(action.get('interval_ms', 100))} ms"
        ), delay
    if kind == "turn":
        return "转向", f"ΔX={int(action.get('dx', 0))} ΔY={int(action.get('dy', 0))} · {int(action.get('steps', 1))} 步", delay
    if kind == "scroll":
        return "滚轮", f"{scroll_direction_label(action.get('dy'))} {scroll_clicks(action.get('dy'))} 格", delay
    if kind == "scroll_sequence":
        return "滚轮序列", f"{len(action.get('deltas') or [])} 段 · 间隔 {int(action.get('interval_ms', 200))} ms", delay
    if kind == "recorded_input":
        steps = recorded_input_steps(action)
        duration = 0.0
        if steps:
            try:
                duration = max(float(step.get("recorded_at_ms", 0) or 0) for step in steps)
            except (TypeError, ValueError):
                duration = 0.0
        return "录制动作", f"{len(steps)} 个输入 · {duration / 1000:.1f} 秒", delay
    if kind in {"image_match", "global_detect"}:
        name = module_display_name(action, module_objects)
        if action.get("module_ref"):
            result = ""
            if kind == "image_match":
                result = f" · 成功 {action.get('on_found', 'continue')} / 失败 {action.get('on_timeout', 'continue')}"
            return ("全局模块" if kind == "global_detect" else "模块"), f"{name}{result}", delay
        return ("全局检测" if kind == "global_detect" else "识图"), f"{name} · {_region_text(action.get('region'))}", delay
    if kind == "match_click":
        return "点击识别位置", (
            f"{action.get('button', 'left')} × {max(1, int(action.get('count', 1)))}"
            f" · 偏移 ({int(action.get('offset_x', 0))}, {int(action.get('offset_y', 0))})"
        ), delay
    if kind == "close_process":
        return "关闭识别进程", str(action.get("process_name") or "跟随进程识别"), delay
    if kind == "page":
        source = "战斗界面" if action.get("source") == "battle_ui" else "页面"
        name = action.get("ui_key") or action.get("page") or "未选择"
        mode = {"enter": "等待出现", "leave": "等待消失", "check": "立即判断"}.get(
            str(action.get("mode", "enter")), "等待出现")
        return source, f"{mode}「{name}」 · 超时 {int(action.get('timeout_ms', 3000))} ms", delay
    if kind == "text_ocr":
        expected = str(action.get("expected_text") or "任意文字")
        return "文字识别", f"{expected} · {_region_text(action.get('region'))}", delay
    if kind == "ocr_compare":
        return "OCR 比较", f"{action.get('compare', 'contains')}「{action.get('expected', '')}」 · {_region_text(action.get('region'))}", delay
    if kind == "multi_condition_click":
        conditions = action.get("conditions") if isinstance(action.get("conditions"), list) else []
        enabled = sum(1 for item in conditions if isinstance(item, dict) and item.get("enabled", True))
        return "多条件点击", f"{enabled}/{len(conditions)} 个条件 · {action.get('logic', 'all')}", delay
    if kind == "row_list_condition_click":
        return "列表行条件", f"{_region_text(action.get('list_region'))} · {action.get('action_mode', 'click_left')}", delay
    if kind == "script_ref":
        return "引用脚本", f"{Path(str(action.get('script', ''))).stem or '未设置'} · {max(1, int(action.get('repeats', 1)))} 次", delay
    if kind == "jump":
        return "跳转", f"跳转到 {_jump_target(action, action_rows)}", delay
    if kind == "restart_workflow":
        return "重新执行工作流", f"从第 {max(1, int(action.get('restart_workflow_target_row', 1)))} 行开始", delay
    if kind == "end_current_script":
        return "结束当前脚本", END_CURRENT_SCRIPT_LABEL, delay
    if kind == "jump_current_script_last":
        return "跳转最后一行", "跳转到当前脚本最后一行", delay
    if kind == "block":
        return "阻塞等待", "等待其它跳转/全局模块释放", delay
    if kind == "notice":
        return "提醒", str(action.get("text") or "（空提醒）"), delay
    if kind == "comment":
        return "注释", str(action.get("text") or ""), delay
    if kind == "python_script":
        return "脚本逻辑", str(action.get("path") or "未选择 .py 文件"), delay
    if kind == "background_query":
        return "后台大厅查询", str(action.get("name") or "未填写请求名"), delay
    if kind == "open_app":
        return "打开程序", str(action.get("path") or "未选择程序"), delay
    if kind == SSJJ_ACCOUNT_LOGIN:
        return "多账号直登", _account_login_summary(action), delay
    if kind == "close_app":
        return "关闭进程", str(action.get("process_name") or action.get("name") or "未设置进程"), delay
    if kind == "activate_window":
        title = str((action.get("window") or {}).get("title") or "未设置窗口")
        return "前置窗口", title, delay
    if kind == "rebind_window":
        return "重新绑定窗口", "按已保存的目标窗口签名重新查找", delay
    if kind == "set_resolution":
        return "设置分辨率", f"{int(action.get('width', 1920))}×{int(action.get('height', 1080))} · {int(action.get('scale_percent', 100))}%", delay
    if kind == "ssjj_route":
        return "坐标跑图", f"地图 {action.get('map_id', '?')} · {len(action.get('points') or [])} 个点", delay
    if kind == "ssjj_aim":
        from macroflow.execution.ssjj_aim import aim_action_error as ssjj_aim_action_error

        if ssjj_aim_action_error(action):
            return "自瞄", "自瞄配置无效", delay
        if action.get('completion') == 'red_door':
            return '红门攻击', f"地图 {action['map_id']} · 限原站位 · 确认击破后继续 · 超时 {action['timeout_seconds']:g} 秒", delay
        if action.get('completion') == 'boss':
            steps = action.get('boss_combo', ())
            cooldown = action.get('boss_combo_cooldown_ms', DEFAULT_COMBO_COOLDOWN_MS)
            return 'Boss 战', (f"地图 {action['map_id']} · 限原站位 · 本局结算结束 · "
                               f"Boss 加成 {len(steps)} 步 / 冷却 {cooldown / 1000:g} 秒"), delay
        mode = str(action.get('fire_mode', DEFAULT_FIRE_MODE))
        label = dict(FIRE_MODES).get(mode, mode)
        if 'fixed_target' in action:
            position = ", ".join(f"{value:.2f}" for value in action['fixed_target'])
            origin = " · 限原站位" if "required_origin" in action else ""
            duration = (f"{action['fixed_duration_ms']} ms" if 'fixed_duration_ms' in action
                        else f"{int(action['seconds'])} 秒")
            return "定点攻击", (f"地图 {action['map_id']} · {position} · {label} · "
                                f"最多 {duration}{origin}"), delay
        point = dict(AIM_TARGETS).get(str(action.get('target_point', DEFAULT_TARGET)), '脚部')
        detail = f"{label} · {point} · Boss优先，击杀后换目标"
        if mode == 'tap':
            detail = f"{label} · {point} · 间隔 {int(action.get('interval_ms', DEFAULT_INTERVAL_MS))} ms"
        elif mode == 'burst':
            detail = (f"{label} · {point} · 按住 {int(action.get('hold_ms', DEFAULT_HOLD_MS))} ms · "
                      f"间隔 {int(action.get('interval_ms', DEFAULT_INTERVAL_MS))} ms")
        seconds = int(action.get('seconds', DEFAULT_SECONDS))
        if seconds:
            detail += f" · 最多 {seconds} 秒"
        if action.get('use_weapon_skill', DEFAULT_SKILL):
            detail += " · 自动 E"
        if action.get('hold_until_settle', DEFAULT_HOLD_UNTIL_SETTLE):
            detail += " · 持续到结算"
        elif "clear_ms" in action:
            detail += f" · 无目标 {action['clear_ms'] / 1000:g} 秒结束"
        if steps := action.get("normal_combo"):
            cooldown = action.get("combo_cooldown_ms", DEFAULT_COMBO_COOLDOWN_MS)
            detail += f" · 普通怪加成 {len(steps)} 步 / 冷却 {cooldown / 1000:g} 秒"
        if "required_origin" in action:
            detail += f" · 地图 {action['map_id']} 到站才打"
        return "自瞄", detail, delay
    if kind == "ssjj_mojin_navigate":
        slot = action.get("route_slot", ROUTE_SLOT_1)
        route = ROUTE_SLOT_LABELS.get(slot, "未知路线") if type(slot) is int else "未知路线"
        target = action.get("target")
        if _valid_mojin_target(target):
            coords = ", ".join(f"{axis:.2f}" for axis in target)
            algorithm = dict(NAVIGATION_ALGORITHMS).get(action.get("algorithm", "dijkstra"), "?")
            visits = action.get("numbered_visits")
            if isinstance(visits, list) and visits:
                order = " → ".join(f"#{number}" for number in visits)
                entry = action.get("numbered_entry")
                start = (f"等到 #{entry['number']}（最多 {entry['timeout_seconds']} 秒） · "
                         if isinstance(entry, dict) and {'number', 'timeout_seconds'} <= entry.keys() else "")
                return action_kind_label(kind), f"编号路线 · {start}{order} · {algorithm} · {coords}", delay
            return action_kind_label(kind), f"{route} · {action.get('map_id')} · {algorithm} · {coords}", delay
        if action.get('network_nodes') or action.get('node_target') is None and 'node_target' in action:
            count = len(action.get('network_nodes') or ())
            detail = f'{count} 个节点' if count else '源路网节点'
            return action_kind_label(kind), f"{route} · {detail} · 顺序行走", delay
        return action_kind_label(kind), f"{route} · 未设置坐标", delay
    if kind == "ssjj_mojin_aim_start":
        return action_kind_label(kind), "Boss优先，击杀后换目标 · 瞄准脚部 · 左键开火", delay
    if kind == "ssjj_mojin_aim_stop":
        return action_kind_label(kind), "释放鼠标输入", delay
    if kind == CREATE_AND_JOIN_ROOM:
        from macroflow.execution.ssjj_challenge_actions import room_action_error
        from macroflow.execution.ssjj_room_catalog import ROOM_CHANNELS, adventure_difficulty_label, room_entry

        # Playback events replace a private room's password with a display mask.
        config = {**action, "room_password": ""} if action.get("room_password") == "***" else action
        if room_action_error(config):
            return action_kind_label(kind), "房间配置无效", delay
        channel = action["channel"]
        entry = room_entry(channel, action["mode"])
        details = [dict(ROOM_CHANNELS)[entry.category], entry.label]
        if entry.transport == 'rpg':
            details.append(adventure_difficulty_label(entry.key, action['difficulty'], action.get('multiple_id', 1)))
        elif len(entry.options) > 1:
            details.append(dict(entry.options)[action["difficulty"]])
        if entry.accepts_password:
            details.append("已设密码" if action["room_password"] else "公开房间")
        return action_kind_label(kind), " · ".join(details), delay
    if kind == CHALLENGE_AIM:
        from macroflow.execution.ssjj_challenge_actions import aim_action_error

        if aim_action_error(action):
            return action_kind_label(kind), "自瞄配置无效", delay
        duration = f"{action['seconds']} 秒" if action["seconds"] else "持续"
        return action_kind_label(kind), f"{dict(AIM_TARGETS)[action['target_point']]} · {duration} · 左键开火", delay
    if kind == "ssjj_wait_mobs_absent":
        return "等待小怪消失", f"连续 {int(action.get('duration_ms', 5000)) / 1000:g} 秒无小怪", delay
    if kind == "ssjj_recording":
        return "键鼠连续路线", f"地图 {action.get('map_id', '?')} · {len(action.get('inputs') or [])} 个输入", delay
    return action_kind_label(kind), str(action.get("text") or ""), delay


def normalize_action_coordinates(action: dict) -> dict:
    """Round every stored game target/path coordinate to two decimals."""
    kind = action.get("type")
    if kind in ("ssjj_route", "ssjj_mojin_navigate", "ssjj_recording"):
        from macroflow.execution.ssjj_navigation import rounded_point

    if kind == "ssjj_route":
        points = action.get("points")
        if isinstance(points, list):
            action["points"] = [list(rounded_point(point)) for point in points
                                if isinstance(point, (list, tuple)) and len(point) == 3]
    elif kind == "ssjj_mojin_navigate":
        if _valid_mojin_target(action.get("target")):
            action["target"] = list(rounded_point(action["target"]))
        waypoints = action.get("waypoints")
        if isinstance(waypoints, (list, tuple)):
            action["waypoints"] = [list(rounded_point(point)) for point in waypoints
                                   if _valid_mojin_target(point)]
        nodes = action.get('network_nodes')
        if isinstance(nodes, (list, tuple)):
            action['network_nodes'] = [list(rounded_point(point)) if _valid_mojin_target(point) else point for point in nodes]
    elif kind == "ssjj_recording":
        marks = action.get("marks")
        if isinstance(marks, list):
            for mark in marks:
                if isinstance(mark, dict) and _valid_mojin_target(mark.get("position")):
                    mark["position"] = list(rounded_point(mark["position"]))
    return action


def _valid_mojin_target(target: Any) -> bool:
    return (isinstance(target, (list, tuple)) and len(target) == 3
            and all(type(axis) in (int, float) and -1e8 < axis < 1e8 for axis in target))


def _step_int(value: Any) -> bool:
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return not isinstance(value, bool)


def _valid_points(points: list) -> bool:
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 3:
            return False
        for value in point:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False
    return True


def _require_int(action: dict, key: str, label: str, minimum: int | None = None,
                 errors: list[str] | None = None) -> None:
    value = action.get(key)
    try:
        number = int(value)
    except (TypeError, ValueError):
        errors.append(f"{label}必须是整数。")
        return
    if isinstance(value, bool):
        errors.append(f"{label}必须是整数。")
    elif minimum is not None and number < minimum:
        errors.append(f"{label}不能小于 {minimum}。")


def validate_action(action: dict, *, require_targets: bool = False,
                    action_ids: set[str] | None = None) -> list[str]:
    """Validate one action without constructing widgets.

    ``require_targets`` is used when saving a script: jump actions then need an
    existing target.  Editing a row can keep a temporarily unresolved target.
    """
    kind = str(action.get("type") or "")
    if kind not in ACTION_SPECS:
        return [f"未知动作类型：{kind or '空'}"]
    errors: list[str] = []
    _require_int({'delay_ms': action.get('delay_ms', 0)}, "delay_ms", "执行前延时", 0, errors)
    if require_targets:
        branches = (
            ('on_found', 'found_jump_action_id'), ('on_timeout', 'timeout_jump_action_id'),
            ('equal_action', 'equal_jump_action_id'), ('not_equal_action', 'not_equal_jump_action_id'),
        )
        for behavior, key in branches:
            if action.get(behavior) == 'jump' and not str(action.get(key) or '').strip():
                errors.append(f"{behavior} 分支未设置跳转目标。")
        for key in JUMP_TARGET_KEYS:
            target = str(action.get(key) or '').strip()
            if target and action_ids is not None and target not in action_ids \
                    and target not in {SCRIPT_START_TARGET_ID, NEXT_WORKFLOW_STEP_TARGET_ID}:
                errors.append(f"{key} 跳转目标动作已不存在。")
    if kind == "delay":
        _require_int(action, "ms", "等待时间", 0, errors)
    elif kind in {"key", "key_press"}:
        _require_int(action, "vk", "按键虚键码", 1, errors)
    elif kind == "key_sequence":
        try:
            key_sequence_parameters(action)
        except ValueError as exc:
            errors.append(str(exc))
    elif kind == "mouse_move":
        if action.get("mode") == "relative":
            for key, label in (("dx", "ΔX"), ("dy", "ΔY")):
                _require_int(action, key, label, None, errors)
        else:
            _require_int(action, "x", "X 坐标", None, errors)
            _require_int(action, "y", "Y 坐标", None, errors)
    elif kind in {"click", "repeat_click"}:
        _require_int(action, "x", "X 坐标", None, errors)
        _require_int(action, "y", "Y 坐标", None, errors)
        if kind == "repeat_click":
            _require_int(action, "count", "点击次数", 1, errors)
            _require_int(action, "interval_ms", "点击间隔", 0, errors)
    elif kind in {"turn", "scroll"}:
        for key, label in (("dx", "ΔX"), ("dy", "ΔY")):
            _require_int(action, key, label, None, errors)
    elif kind == "recorded_input":
        if not recorded_input_steps(action):
            errors.append("录制动作还没有内容，请先录制。")
    elif kind == "text":
        if not str(action.get("text", "")):
            errors.append("请输入文本。")
    elif kind in {"image_match", "global_detect"}:
        key = str(action.get("module_key") or action.get("template") or "").strip()
        if not key:
            errors.append("请选择识图模块或模板图片。")
    elif kind == "match_click":
        if str(action.get("button") or "left") not in {"left", "right", "middle"}:
            errors.append("点击识别位置的鼠标按键无效。")
        _require_int(action, "count", "点击次数", 1, errors)
        _require_int(action, "hold_ms", "按住时长", 0, errors)
        _require_int(action, "offset_x", "横向偏移", None, errors)
        _require_int(action, "offset_y", "纵向偏移", None, errors)
    elif kind == "close_process":
        if str(action.get("process_name") or "").strip() and any(
            char in str(action.get("process_name")) for char in "/\\:"
        ):
            errors.append("关闭识别进程的进程名不能包含路径。")
    elif kind == "key_press":
        _require_int(action, "vk", "按键虚键码", 1, errors)
        _require_int(action, "hold_ms", "按住时长", 1, errors)
    elif kind == "mouse_button":
        if str(action.get("button") or "left") not in {"left", "right", "middle"}:
            errors.append("鼠标按键无效。")
    elif kind == "ssjj_aim":
        from macroflow.execution.ssjj_aim import aim_action_error as ssjj_aim_action_error

        error = ssjj_aim_action_error(action)
        if error:
            errors.append(error)
    elif kind == "scroll_sequence":
        _require_int(action, "x", "X 坐标", None, errors)
        _require_int(action, "y", "Y 坐标", None, errors)
        deltas = action.get("deltas")
        if not isinstance(deltas, list) or not deltas:
            errors.append("滚轮序列还没有内容。")
        else:
            for delta in deltas:
                if not _step_int(delta):
                    errors.append("滚轮序列的格数必须是整数。")
                    break
    elif kind == "notice":
        if not str(action.get("text") or "").strip():
            errors.append("请输入提醒文字。")
        _require_int(action, "duration_ms", "显示时长", 1, errors)
    elif kind == "activate_window":
        window = action.get("window")
        if not isinstance(window, dict) or not any(
            str(window.get(key) or "").strip() for key in ("title", "class_name", "process_path")
        ):
            errors.append("请选择要前置的窗口。")
    elif kind == "ssjj_route":
        _require_int(action, "map_id", "地图 ID", 1, errors)
        points = action.get("points")
        if not isinstance(points, list) or len(points) < 2:
            errors.append("坐标跑图至少需要两个路径点，请重新录制。")
        elif not _valid_points(points):
            errors.append("坐标跑图的路径点必须是三个有限数值。")
        if not _frame(action):
            errors.append("坐标跑图缺少录制时的屏幕尺寸，请重新录制。")
    elif kind == "ssjj_mojin_navigate":
        from macroflow.execution.ssjj_navigation import rounded_point, valid_navigation_distance
        from macroflow.execution.ssjj_navigation_maps import NAVIGATION_MAPS

        if action.get("algorithm", "dijkstra") not in ("dijkstra", "astar"):
            errors.append("寻路算法请选择 Dijkstra 或 A*。")
        slot = action.get("route_slot", ROUTE_SLOT_1)
        if type(slot) is not int or slot not in ROUTE_SLOTS:
            errors.append("请选择路线1或路线2。")
        sequential = not action.get('target')
        if "node_target" in action or sequential:
            goal = action.get("node_target")
            if (goal is not None or not sequential) and type(goal) is not int:
                errors.append("请选择路网中的终点节点。")
            if sequential and goal is not None:
                errors.append("已选择终点节点，请保留对应终点坐标。")
            if action.get("waypoints") or action.get("custom_route"):
                errors.append("节点寻路不能混用顺序途经点。")
            if slot != ROUTE_SLOT_1 or action.get('network_nodes'):
                from macroflow.execution.ssjj_node_route import validate_node_edges

                try:
                    nodes, _ = validate_node_edges(action.get("network_nodes", ()), action.get("network_edges", ()))
                    if (type(goal) is int and (not 0 <= goal < len(nodes)
                            or not _valid_mojin_target(action.get("target"))
                            or nodes[goal] != rounded_point(action["target"]))):
                        errors.append("终点坐标不属于所选路网节点。")
                except ValueError as exc:
                    errors.append(str(exc))
        elif (nodes := action.get("network_nodes", ())) or not isinstance(nodes, (list, tuple)):
            from macroflow.execution.ssjj_handpicked_network import normalize_network_nodes

            try:
                if len(normalize_network_nodes(nodes)) < 2:
                    errors.append("寻路网至少需要两个不同的节点。")
            except ValueError as exc:
                errors.append(str(exc))
            if action.get("custom_route") or action.get("waypoints"):
                errors.append("手选寻路网不能和顺序途经点混用。")
            if action.get("algorithm", "dijkstra") != "dijkstra":
                errors.append("手选寻路网使用 Dijkstra。")
        elif slot == ROUTE_SLOT_2 and not action.get("waypoints"):
            errors.append("路线2需要先选择寻路网节点。")
        if type(action.get("custom_route", False)) is not bool:
            errors.append("自定义路线标记需要布尔值。")
        selected_map = action.get("map_id")
        if type(selected_map) is not int or selected_map <= 0:
            errors.append("请选择有效的导航地图编号。")
        elif not any(selected_map == map_id for map_id, _ in NAVIGATION_MAPS):
            errors.append(f"地图 {selected_map} 未在游戏目录或本机导出资源中找到。")
        if not sequential and not _valid_mojin_target(action.get("target")):
            errors.append("目标坐标需要三个有限数值。")
        if type(action.get("attack_at_goal", True)) is not bool:
            errors.append("到达终点后攻击需要布尔值。")
        if type(action.get("attack_on_route", True)) is not bool:
            errors.append("途中接战需要布尔值。")
        if type(action.get("use_weapon_skill", False)) is not bool:
            errors.append("到点武器技能需要布尔值。")
        if not valid_navigation_distance(action.get("engage_distance", NAVIGATION_ENGAGE_DISTANCE)):
            errors.append("接战距离需要大于零的有限数值。")
        if not valid_navigation_distance(action.get("corridor_tolerance", NAVIGATION_CORRIDOR_TOLERANCE)):
            errors.append("横向纠偏范围需要大于零的有限数值。")
        if action.get("target_point", "feet") not in tuple(point for point, _ in NAVIGATION_AIM_TARGETS):
            errors.append("途中瞄准位置请选择头部、身体或脚部。")
        waypoints = action.get("waypoints", ())
        if (not isinstance(waypoints, (list, tuple))
                or any(not _valid_mojin_target(point) for point in waypoints)):
            errors.append("途经点坐标需要三个有限数值。")
        if "red_doors" in action and action["red_doors"]:
            from macroflow.execution.ssjj_red_door import normalize_red_doors

            try:
                normalize_red_doors(action["red_doors"])
            except ValueError as exc:
                errors.append(str(exc))
        if "red_door_no_mob_delay_seconds" in action:
            delay = action["red_door_no_mob_delay_seconds"]
            if type(delay) not in (int, float) or not isfinite(delay) or not 0 <= delay <= 120:
                errors.append("无怪后打红门延迟需要 0 到 120 之间的有限秒数。")
        if "numbered_visits" in action:
            visits = action['numbered_visits']
            if (not isinstance(visits, list) or not visits or any(type(n) is not int or n < 1 for n in visits)
                    or visits != sorted(set(visits)) or not isinstance(waypoints, (list, tuple))
                    or len(visits) != len(waypoints) + 1):
                errors.append("编号路线的必经点和目标编号无效。")
            if (action.get('custom_route') is not True or action.get('attack_at_goal') is not False
                    or 'node_target' in action or action.get('network_nodes')):
                errors.append("编号路线须使用依次验收的坐标导航，站桩攻击另起一行。")
        if "numbered_entry" in action:
            entry, visits = action['numbered_entry'], action.get('numbered_visits')
            if (not isinstance(entry, dict) or type(entry.get('number')) is not int or entry['number'] < 1
                    or not _valid_mojin_target(entry.get('position'))
                    or type(entry.get('timeout_seconds')) is not int or not 1 <= entry['timeout_seconds'] <= 600
                    or not isinstance(visits, list) or not visits or type(visits[0]) is not int
                    or entry['number'] >= visits[0]):
                errors.append("编号寻路的等待起点或超时无效。")
    elif kind in (CREATE_AND_JOIN_ROOM, CHALLENGE_AIM):
        from macroflow.execution.ssjj_challenge_actions import aim_action_error, room_action_error

        error = room_action_error(action) if kind == CREATE_AND_JOIN_ROOM else aim_action_error(action)
        if error:
            errors.append(error)
    elif kind == "ssjj_recording":
        _require_int(action, "duration_ms", "路线时长", 1, errors)
        inputs, marks = action.get("inputs"), action.get("marks")
        if not isinstance(inputs, list) or not inputs:
            errors.append("键鼠连续路线还没有录制内容，请重新录制。")
        if not isinstance(marks, list) or not marks:
            errors.append("键鼠连续路线缺少纠正点，请重新录制。")
        if not _frame(action):
            errors.append("键鼠连续路线缺少录制时的屏幕尺寸，请重新录制。")
    elif kind == "script_ref":
        if not str(action.get("script", "")).strip():
            errors.append("请选择要引用的脚本。")
        _require_int(action, "repeats", "重复次数", 1, errors)
    elif kind == "jump":
        target = str(action.get("jump_action_id") or "").strip()
        if require_targets and not target:
            errors.append("请选择跳转目标。")
        if require_targets and target and action_ids is not None and target not in action_ids \
                and target not in {SCRIPT_START_TARGET_ID, NEXT_WORKFLOW_STEP_TARGET_ID}:
            errors.append("跳转目标动作已不存在。")
    elif kind == "open_app":
        if not str(action.get("path", "")).strip():
            errors.append("请选择要打开的程序。")
    elif kind == "close_app":
        if not str(action.get("name") or "").strip():
            errors.append("请选择或填写进程名。")
    elif kind == SSJJ_ACCOUNT_LOGIN:
        for field_key in ("account_id", "account_alias", "game_dir"):
            if field_key in action and not isinstance(action.get(field_key), str):
                errors.append(f"{field_key} 必须是字符串。")
        raw_server = action.get("server_id", 0)
        if type(raw_server) is not int:
            errors.append("目标区服编号必须是整数。")
        elif raw_server != 0:
            from macroflow.execution.adventure_recovery import SERVERS

            if raw_server not in SERVERS:
                errors.append("目标区服编号无效。")
        for flag_key in ("clear_page_cache", "close_existing", "wait_for_lobby"):
            if flag_key in action and not isinstance(action.get(flag_key), bool):
                errors.append(f"{flag_key} 必须是布尔值。")
    elif kind == "python_script":
        if not str(action.get("path", "")).strip():
            errors.append("请选择 脚本。")
    elif kind == "background_query":
        if not str(action.get("name", "")).strip():
            errors.append("请填写后台请求名。")
        args = action.get("args", [])
        if not isinstance(args, (list, tuple)):
            errors.append("后台请求参数必须是列表。")
    elif kind == "set_resolution":
        _require_int(action, "width", "宽度", 1, errors)
        _require_int(action, "height", "高度", 1, errors)
    elif kind == "page":
        if str(action.get("source") or "screen") == "battle_ui":
            if not str(action.get("ui_key") or "").strip():
                errors.append("请选择战斗界面。")
        elif not str(action.get("page") or "").strip():
            errors.append("请选择页面。")
        if str(action.get("mode") or "enter") not in {"enter", "leave", "check"}:
            errors.append("页面等待方式无效。")
        if "timeout_ms" in action:
            _require_int(action, "timeout_ms", "超时时间", 0, errors)
    if kind in {'ocr_compare', 'multi_condition_click', 'row_list_condition_click'}:
        keys = ('list_region', 'left_region', 'right_region', 'click_region') if kind == 'row_list_condition_click' else ('click_region',)
        for key in keys:
            raw = action.get(key)
            try:
                valid = isinstance(raw, (list, tuple)) and len(raw) == 4 and int(raw[2]) > 0 and int(raw[3]) > 0
                if valid:
                    tuple(int(value) for value in raw)
            except (TypeError, ValueError):
                valid = False
            if not valid:
                errors.append(f'{key} 需要有效的 x,y,w,h 区域。')
        if kind == 'multi_condition_click':
            conditions = action.get('conditions')
            if not isinstance(conditions, list) or len(conditions) != 3 or not any(
                isinstance(condition, dict) and condition.get('enabled') for condition in conditions
            ):
                errors.append('请配置三个条件，并至少启用一个。')
        if kind == 'row_list_condition_click':
            _require_int(action, 'row_height', '行高', 1, errors)
    return errors
