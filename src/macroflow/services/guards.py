"""Global image/text/process guards evaluated off the UI thread.

The service deliberately performs at most one screenshot sweep per short
interval and rotates due modules inside that sweep.  This keeps 38 workflow
global modules from becoming 38 independent capture loops.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from macroflow.core.image_match import capture_bgr, crop_image_region, find_template_in_image
from macroflow.core.ocr import (
    extract_ocr_integer, find_expected_match_group, matches_expected, ocr_match_center,
    recognize_image_with_boxes,
)
from macroflow.core.models import ensure_action_ids
from macroflow.core.storage import (
    DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS,
    DEFAULT_MODULE_TRIGGER_COOLDOWN_MS,
    load_module_objects,
    resolve_path,
)
from macroflow.core.module_schema import require_recognition_region, resolve_bound_module
from macroflow.core.timed_detection import sustained_detection
from macroflow.core.workflow_plugins import (
    PROCESS_ABSENCE_RESTART,
    process_absence_guard_config,
)
from macroflow.execution.player import running_process_names
from macroflow.execution.background_game_guards import current_background_guard


@dataclass
class Guard:
    key: str
    obj: dict[str, Any]
    source: str = "workflow"
    interval_ms: int = 3000
    cooldown_ms: int = DEFAULT_MODULE_TRIGGER_COOLDOWN_MS
    next_due: float = 0.0
    cooldown_until: float = 0.0
    missing_since: float | None = None
    timeout_triggered: bool = False
    match_since: float | None = None
    match_data: dict | None = None
    recheck_started_at: float | None = None
    rechecked: bool = False
    last_error: str = ""
    hold_state: dict = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return str(self.obj.get("name") or Path(self.key.replace("\\", "/")).stem or "全局模块")


SCRIPT_GUARD_FIELDS = (
    "name", "enabled", "recognize", "template", "region", "region_mode",
    "threshold", "interval_ms", "cooldown_ms", "start_delay_ms",
    "expected_text", "match_mode", "wait_text_absent", "process_name",
    "close_process_on_success", "click_point", "button", "click_count",
    "after_action", "on_success_actions", "on_timeout_actions",
    "run_code_after_action", "run_code_on_timeout", "hold_enabled", "hold_ms", "recheck_enabled",
    "recheck_delay_ms", "second_match_template", "second_match_timeout_ms",
    "second_match_click_target", "second_match_click_region",
    "ocr_offset_up", "ocr_offset_down", "ocr_offset_left", "ocr_offset_right",
    "jump_action_id", "not_found_timeout_ms", "delay_ms",
)


def _clamped_int(value: Any, fallback: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return fallback


def _clamped_threshold(value: Any) -> float:
    try:
        return max(0.1, min(1.0, round(float(value), 3)))
    except (TypeError, ValueError):
        return 0.85


def inline_guard_object(config: dict, *, default_name: str = "脚本全局检测",
                        action: str = "click_match") -> dict:
    """Build a guard object from inline fields (no module repository lookup)."""
    obj = {field: config[field] for field in SCRIPT_GUARD_FIELDS if field in config}
    template = str(config.get("template") or "").strip()
    obj["name"] = str(config.get("name") or "").strip() or Path(
        template.replace("\\", "/")).stem or default_name
    obj["enabled"] = True
    obj.setdefault("recognize", "image")
    obj["threshold"] = _clamped_threshold(config.get("threshold", 0.85))
    obj["interval_ms"] = _clamped_int(config.get("interval_ms"), 3000, 1000, 10000)
    obj["cooldown_ms"] = _clamped_int(
        config.get("cooldown_ms"), DEFAULT_MODULE_TRIGGER_COOLDOWN_MS, 0, 86400000,
    )
    obj["start_delay_ms"] = _clamped_int(config.get("start_delay_ms"), 0, 0, 86400000)
    obj["after_action"] = str(config.get("after_action") or action)
    obj.setdefault("template", template)
    return obj


def script_guard_object(action: dict, modules: dict[str, dict] | None = None) -> dict | None:
    """Guard object for one global_detect script row, or None to skip it."""
    if not isinstance(action, dict) or action.get("type") != "global_detect":
        return None
    key = str(action.get("module_key") or "").strip()
    if action.get("module_ref"):
        modules = modules if modules is not None else load_module_objects()
        obj = modules.get(key)
        if not isinstance(obj, dict):
            raise ValueError(f'动作模块不存在：{key or "未选择"}')
        if not obj.get("enabled", True):
            return None
        return resolve_bound_module(obj, modules)
    if not str(action.get("template") or "").strip():
        return None
    return inline_guard_object(action)


class GuardService:
    def __init__(
        self,
        *,
        hwnd_provider: Callable[[], int | None] | None = None,
        screen_provider: Callable[[], dict[str, int]] | None = None,
        emit: Callable[..., None] | None = None,
        overlay: Callable[..., None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.hwnd_provider = hwnd_provider
        self.screen_provider = screen_provider
        self.emit = emit
        self.overlay = overlay
        self.clock = clock
        self.guards: list[Guard] = []
        self._next_sweep = 0.0
        self.enabled = True
        self._paused_at: float | None = None
        self._paused_seconds = 0.0
        self._sweep_seconds = 0.2
        self._last_hit_at = -1000.0
        self._observations: dict[str, str] = {}
        self._workspace_skipped: set[str] = set()
        self._workspace_capture_failed_at: float | None = None
        self._module_stamp = self._module_file_stamp()

    @property
    def paused(self) -> bool:
        return self._paused_at is not None

    @paused.setter
    def paused(self, value: bool) -> None:
        if value and self._paused_at is None:
            self._paused_at = self.clock()
        elif not value and self._paused_at is not None:
            self._paused_seconds += max(0.0, self.clock() - self._paused_at)
            self._paused_at = None

    @staticmethod
    def _module_file_stamp():
        from macroflow.core import storage
        try:
            stat = storage.TEMPLATE_REGIONS_PATH.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def _refresh_registered_modules(self):
        stamp = self._module_file_stamp()
        if stamp == self._module_stamp:
            return
        self._module_stamp = stamp
        modules = load_module_objects()
        for guard in self.guards:
            key = guard.metadata.get('module_key')
            if not key:
                continue
            module = modules.get(key)
            if not module or not module.get('enabled', True):
                updated = {'enabled': False}
            else:
                try:
                    if guard.metadata.get('trigger') and module.get('module_kind') == 'recognition':
                        updated = copy.deepcopy(module)
                    else:
                        updated = resolve_bound_module(module, modules)
                except ValueError:
                    # A removed/disabled recognition binding cannot keep driving
                    # actions with its previous definition.
                    updated = {'enabled': False}
            configured = dict(guard.obj)
            configured.pop('last_observation', None)
            if updated == configured:
                continue
            guard.obj = updated
            guard.interval_ms = max(100, _clamped_int(updated.get('interval_ms'), 3000, 0, 86400000))
            guard.cooldown_ms = max(0, _clamped_int(updated.get('cooldown_ms'), DEFAULT_MODULE_TRIGGER_COOLDOWN_MS, 0, 86400000))
            guard.next_due = guard.cooldown_until = 0.0
            guard.missing_since = guard.match_since = guard.match_data = None
            guard.timeout_triggered = guard.rechecked = False
            guard.recheck_started_at = None
            guard.hold_state.clear()

    def register_module(self, key: str, obj: dict, *, source: str = "workflow",
                        interval_ms: int | None = None,
                        cooldown_ms: int | None = None,
                        metadata: dict | None = None) -> Guard | None:
        if not isinstance(obj, dict) or (not obj.get("enabled", True)
                                         and not (metadata or {}).get('module_key')):
            return None
        if not key:
            return None
        # 同一个键重新登记是「这一轮的配置变了」，不是再来一个：脚本每遍重复
        # 都会重进作用域、工作流每步也会重挂，追加不换会让同一行挂出好几个
        # 检测器，各自独立计时、各触发一次。
        self.guards[:] = [guard for guard in self.guards if guard.key != key]
        # 新登记的这一条这一轮就要识别：不改节流时刻的话，上一个键刚扫完
        # （或上一次扫描空转）留下的 _next_sweep 会让它白等最多 0.2 秒。
        self._next_sweep = 0.0
        try:
            interval = int(interval_ms if interval_ms is not None else obj.get("interval_ms", 3000))
        except (TypeError, ValueError):
            interval = 3000
        try:
            cooldown = int(cooldown_ms if cooldown_ms is not None else obj.get("cooldown_ms", DEFAULT_MODULE_TRIGGER_COOLDOWN_MS))
        except (TypeError, ValueError):
            cooldown = DEFAULT_MODULE_TRIGGER_COOLDOWN_MS
        now = self.clock()
        guard = Guard(
            key=key,
            obj=copy.deepcopy(obj),
            source=source,
            interval_ms=max(100, interval),
            cooldown_ms=max(0, cooldown),
            next_due=(now + max(0, int(obj.get('start_delay_ms', 500))) / 1000
                      if obj.get('action_module') is not None else now),
            metadata=dict(metadata or {}),
        )
        self.guards.append(guard)
        return guard

    def register_workflow(self, workflow: Any) -> int:
        count = 0
        referenced = 0
        modules = load_module_objects()
        for index, step in enumerate(getattr(workflow, "steps", [])):
            if step.get("kind") != "global_module" or not step.get("enabled", True):
                continue
            referenced += 1
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            step_id = str(step.get("step_id") or "")
            if config.get("plugin") == PROCESS_ABSENCE_RESTART:
                guard = self.register_module(
                    f"plugin:{step_id or index}", process_absence_guard_config(config),
                    source="workflow", interval_ms=500,
                    metadata={"step_id": step_id, "plugin": PROCESS_ABSENCE_RESTART},
                )
                if guard is not None:
                    count += 1
                continue
            key = str(config.get("module_key") or config.get("template") or "").strip()
            if not key:
                continue
            obj = modules.get(key)
            if obj is None:
                raise ValueError(f'动作模块不存在：{key or "未选择"}')
            obj = (resolve_bound_module(obj, modules) if obj.get('enabled', True)
                   else copy.deepcopy(obj))
            guard = self.register_module(key, obj, source="workflow",
                                         metadata={"step_id": step_id, "module_key": key})
            if guard is not None:
                count += 1
        self._log(f'工作流全局检测：本流程启用引用 {referenced} 项，实际注册 {count} 项；'
                  '模块库启用但未加入本流程的模块不参与检测。', key='workflow')
        return count

    def register_actions(self, actions: list[dict], *, source: str = "script",
                         start_row: int = 0, end_row: int | None = None) -> list[str]:
        """Register the global_detect rows playback can still reach. Returns keys."""
        rows = list(actions or [])
        if not rows:
            return []
        ensure_action_ids(rows)
        first = max(0, int(start_row or 0))
        last = None if end_row is None else max(first, int(end_row))
        scope_ids = frozenset(
            str(action.get("action_id") or "").strip()
            for action in rows if isinstance(action, dict)
        ) - {""}
        keys: list[str] = []
        modules = load_module_objects()
        for row, action in enumerate(rows):
            if row < first or (last is not None and row > last):
                continue
            obj = script_guard_object(action, modules)
            if obj is None and action.get('module_ref'):
                module = modules.get(str(action.get('module_key') or ''))
                if isinstance(module, dict) and not module.get('enabled', True):
                    obj = copy.deepcopy(module)
            if obj is None:
                continue
            action_id = str(action.get("action_id") or "").strip()
            key = f"script:{action_id}" if action_id else f"script:row{row}"
            guard = self.register_module(key, obj, source=source, metadata={
                "module_key": str(action.get('module_key') or '') if action.get('module_ref') else '',
                "action_id": action_id,
                "scope_action_ids": tuple(sorted(scope_ids)),
                "jump_action_id": str(action.get("jump_action_id") or "").strip(),
            })
            if guard is not None:
                keys.append(guard.key)
        return keys

    def register_trigger(self, trigger: dict | None, *, source: str = "script",
                         key: str = "trigger", replay: dict | None = None) -> list[str]:
        if not isinstance(trigger, dict):
            return []
        # 每次执行都重挂：上一次触发在 metadata 里留下的运行期状态（命中时间、
        # 冷却截止、复查起点）属于上一轮，带进新一轮会让第一次识别就被冷却挡住。
        self.clear_keys([key])
        module_key = str(trigger.get("module_key") or "").strip()
        obj = None
        if module_key:
            modules = load_module_objects()
            module = modules.get(module_key)
            if not isinstance(module, dict):
                raise ValueError(f'模块不存在：{module_key}')
            obj = (resolve_bound_module(module, modules)
                   if module.get('enabled', True) and module.get('module_kind') == 'action'
                   else copy.deepcopy(module))
        elif str(trigger.get("template") or "").strip():
            obj = inline_guard_object(trigger, default_name="脚本触发", action="continue")
        if obj is None:
            return []
        guard = self.register_module(key, obj, source=source, metadata={
            "module_key": module_key,
            "trigger": True,
            "replay": dict(replay) if isinstance(replay, dict) else None,
        })
        return [guard.key] if guard is not None else []

    def clear_keys(self, keys) -> None:
        key_set = {str(key) for key in keys or ()}
        if not key_set:
            return
        self.guards[:] = [guard for guard in self.guards if guard.key not in key_set]
        self._workspace_skipped.difference_update(key_set)

    def clear(self) -> None:
        self.guards.clear()
        self._next_sweep = 0.0
        self._observations.clear()
        self._workspace_skipped.clear()

    def clear_source(self, source: str) -> None:
        self._workspace_skipped.difference_update(guard.key for guard in self.guards if guard.source == source)
        self.guards[:] = [guard for guard in self.guards if guard.source != source]

    def _recognition(self, guard: Guard, screen, origin) -> tuple[bool, dict | None, str]:
        obj = guard.obj
        mode = obj.get("recognize") or "image"
        bound = obj.get('action_module') is not None
        if mode == "none":
            return True, None, ""
        if mode == "process":
            name = str(obj.get("process_name", "")).strip().lower()
            if not name:
                raise ValueError("全局模块没有设置进程名")
            present = name in running_process_names()
            return present, None, f"进程 {name} {'存在' if present else '不存在'}"
        region = obj.get("region") or None
        if bound:
            region = require_recognition_region(region)
        elif region:
            try:
                values = [int(v) for v in region]
            except (TypeError, ValueError):
                values = []
            if len(values) == 4 and values[2] > 0 and values[3] > 0:
                region = tuple(values)
            else:
                region = None
        if mode in {"text", "number"}:
            cropped = crop_image_region(screen, origin, region)
            if cropped is None:
                if bound:
                    raise ValueError('识别区域不在当前执行屏幕内')
                return False, None, '识别区域不在当前执行屏幕内'
            crop, box_origin = cropped
            text, boxes = recognize_image_with_boxes(crop, box_origin)
            if mode == "number":
                number, _ = extract_ocr_integer(text, boxes)
                obj["last_observation"] = f"读取数字：{number}" if number is not None else "未识别到数字"
                present = number is not None
                if bound:
                    present = present and number == obj.get('expected_number')
                match = None
            else:
                expected = str(obj.get("expected_text", ""))
                match_mode = obj.get("match_mode", "contains")
                match = find_expected_match_group(boxes, expected, match_mode)
                present = match is not None or matches_expected(text, expected, match_mode)
                obj["last_observation"] = f"识别文字：{text or '（空）'}"
            if present and match is None and bound:
                # Use only pixels seen by OCR, even when the saved region crosses the screen edge.
                match = ocr_match_center((*box_origin, crop.shape[1], crop.shape[0]))
            return present, match, obj["last_observation"]
        if mode != "image":
            raise ValueError(f"未知的识别方式：{mode}")
        template = str(obj.get("template", "")).strip()
        if not template:
            raise ValueError("全局模块没有设置模板图片")
        path = resolve_path(template)
        if not path.is_file():
            raise FileNotFoundError(f"全局模块图片不存在：{template}")
        match = find_template_in_image(path, screen,
                                      threshold=float(obj.get("threshold", 0.85)),
                                      origin=origin, region=region,
                                      scale=float(obj.get("template_scale", 1.0) or 1.0),
                                      all_matches=bound, strict_geometry=bound)
        return match is not None, match, "已识别到模板" if match else "未识别到模板"

    def _build_hit(self, guard: Guard, match: dict | None, *, kind: str) -> dict | None:
        obj = guard.obj
        metadata = guard.metadata or {}
        now = self.clock()
        try:
            click_count = max(1, min(9999, int(obj.get("click_count", 1) or 1)))
        except (TypeError, ValueError):
            click_count = 1
        hit: dict[str, Any] = {
            "kind": kind,
            "guard_key": guard.key,
            "log_subject": f"全局模块 {guard.label}",
            "hwnd": self.hwnd_provider() if self.hwnd_provider else None,
            "match": match,
            "delay_ms": max(0, int(obj.get("delay_ms", 0) or 0)),
            "button": obj.get("button", "left"),
            "click_count": click_count,
        }
        scope_ids = metadata.get("scope_action_ids")
        if scope_ids:
            hit["scope_action_ids"] = tuple(scope_ids)
        replay = metadata.get("replay")
        actions = obj.get("on_success_actions") if kind == "success" else obj.get("on_timeout_actions")
        bound_module = obj.get('action_module')
        if bound_module is not None:
            hit['recognition'] = copy.deepcopy(obj.get('recognition_module') or {})
            hit['action_module'] = copy.deepcopy(bound_module)
        if kind == "success" and not obj.get("run_code_after_action", True):
            actions = None
        if isinstance(actions, list) and actions:
            hit["actions"] = copy.deepcopy(actions)
        after = obj.get("after_action", "click_match")
        if kind == "success" and match and not replay and bound_module is None:
            if after == "click_match":
                offset_x = int(obj.get("ocr_offset_right", 0) or 0) - int(obj.get("ocr_offset_left", 0) or 0)
                offset_y = int(obj.get("ocr_offset_down", 0) or 0) - int(obj.get("ocr_offset_up", 0) or 0)
                hit["click"] = [int(match.get("center_x", 0)) + offset_x,
                                int(match.get("center_y", 0)) + offset_y]
            elif after == "click_custom":
                point = obj.get("click_point") or []
                if isinstance(point, (list, tuple)) and len(point) == 2:
                    hit["click"] = [int(point[0]), int(point[1])]
            elif after == "second_match":
                hit["second"] = copy.deepcopy(obj)
        if kind == "success" and obj.get("close_process_on_success") and obj.get("process_name"):
            hit["close_process_name"] = str(obj.get("process_name"))
        if replay:
            hit["actions"] = list(replay.get("actions") or [])
            hit["source_screen"] = replay.get("source_screen")
            hit["activation_hwnd"] = replay.get("activation_hwnd")
            if replay.get("activation_process_name"):
                hit["activation_process_name"] = replay["activation_process_name"]
            hit["activate_target"] = bool(replay.get("activate_target"))
        if kind == "success":
            jump_action_id = str(metadata.get("jump_action_id") or obj.get("jump_action_id") or "").strip()
            if jump_action_id:
                hit["jump_action_id"] = jump_action_id
        guard.cooldown_until = now + guard.cooldown_ms / 1000.0
        guard.next_due = now + max(guard.interval_ms, guard.cooldown_ms) / 1000.0
        guard.missing_since = None
        guard.timeout_triggered = False
        guard.match_since = None
        guard.hold_state.clear()
        if not any(hit.get(key) for key in (
            'delay_ms', 'click', 'second', 'actions', 'script', 'close_process_name',
            'jump_action_id', 'jump_row', 'activation_hwnd',
        )):
            # A successful observation without a handler must not pause the script.
            return None
        self._last_hit_at = now
        # Recognition starts the cooldown, but a long handler must also leave
        # the interrupted task a full existing interval after it finishes.
        # Hits are worker-local; this callback is never a persisted module field.
        hit['_on_handled'] = lambda: self._complete_hit(guard)
        self._log(f"全局检测触发：{guard.label}。", key=str(guard.source or ""))
        return hit

    def _complete_hit(self, guard: Guard) -> None:
        if not any(current is guard for current in self.guards):
            return
        now = self.clock()
        guard.cooldown_until = now + guard.cooldown_ms / 1000.0
        guard.next_due = now + max(guard.interval_ms, guard.cooldown_ms) / 1000.0

    def _timeout_hit(self, guard: Guard) -> dict | None:
        obj = guard.obj
        if guard.timeout_triggered or not obj.get("run_code_on_timeout"):
            return None
        actions = obj.get("on_timeout_actions")
        if not isinstance(actions, list) or not actions:
            return None
        guard.timeout_triggered = True
        guard.next_due = self.clock() + guard.interval_ms / 1000.0
        return self._build_hit(guard, None, kind="timeout")

    def poll(self, *, allowed_scopes: set[frozenset[str]] | None = None,
             only_present_keys: set[str] | None = None,
             observed: set[str] | None = None) -> dict | None:
        """Return at most one guard hit; called from the playback thread."""
        paused_seconds = self._paused_seconds
        if not self.enabled or self.paused or not self.guards:
            return None
        now = self.clock()
        if now < self._next_sweep:
            return None
        self._refresh_registered_modules()
        due = [guard for guard in self.guards
               if guard.obj.get('enabled', True)
               and (only_present_keys is not None or guard.next_due <= now and guard.cooldown_until <= now)
               and (only_present_keys is None or guard.key in only_present_keys)
               and (allowed_scopes is None
                    or frozenset(guard.metadata.get('scope_action_ids') or ()) in allowed_scopes)]
        from macroflow.execution.workspace_instance import current_workspace
        workspace = current_workspace()
        background = current_background_guard() if workspace is None else None
        if workspace is not None or background is not None:
            from macroflow.execution.private_execution import workspace_guard_module_supported

            safe = []
            for guard in due:
                obj = guard.obj
                if background is not None and (obj.get('recognize') or 'image') in {'none', 'process'}:
                    safe.append(guard)
                    continue
                supported = (workspace_guard_module_supported(obj.get('action_module'), obj.get('recognition_module'))
                             and not guard.metadata.get('replay')
                             and not any(obj.get(key) for key in ('close_process_on_success', 'jump_action_id'))
                             and not guard.metadata.get('jump_action_id'))
                if supported:
                    safe.append(guard)
                elif guard.key not in self._workspace_skipped:
                    self._workspace_skipped.add(guard.key)
                    prefix = '后台游戏' if background is not None else '私有桌面'
                    self._log(f'{prefix}全局检测：跳过「{guard.label}」；仅支持绑定图像识别的点击/等待分支，'
                              '不会使用桌面输入或脚本回退。', key=str(guard.source or ''))
            due = safe
        if not due:
            self._next_sweep = now + self._sweep_seconds
            return None
        self._next_sweep = now + self._sweep_seconds
        visual = [guard for guard in due if (guard.obj.get('recognize') or 'image') not in {'none', 'process'}]
        screen, origin = None, (0, 0)
        capture_failed = False
        background_frame = None
        if visual:
            try:
                if background is not None:
                    background_frame = background.capture()
                    if background_frame is None:
                        capture_failed = True
                        # This is one shared frame: an unknown observation also
                        # breaks holds of visual guards not due in this sweep.
                        for visual_guard in self.guards:
                            if (visual_guard.obj.get('recognize') or 'image') in {'none', 'process'}:
                                continue
                            visual_guard.hold_state.clear()
                            visual_guard.match_since = visual_guard.match_data = None
                            visual_guard.missing_since = visual_guard.recheck_started_at = None
                            visual_guard.rechecked = False
                        status = '后台游戏全局检测：等待绑定大厅的有效后台画面；未读取桌面画面。'
                    else:
                        screen, origin = background_frame.pixels, background_frame.origin
                        status = (f'后台游戏全局检测：使用绑定大厅后台画面 '
                                  f'PID {background_frame.lobby.pid} / HWND {background_frame.surface.hwnd}；'
                                  f'原点 {origin}，画面 {screen.shape[1]}×{screen.shape[0]}；命中后仅发送后台点击。')
                    if self._observations.get('_background_capture') != status:
                        self._observations['_background_capture'] = status
                        self._log(status)
                elif self.screen_provider is None:
                    screen, origin = capture_bgr()
                else:
                    area = self.screen_provider()
                    screen, origin = capture_bgr(tuple(area[key] for key in ('left', 'top', 'width', 'height')))
            except Exception as exc:
                pending_visual = (only_present_keys is not None
                                  or any(guard.obj.get('action_module') is not None for guard in visual))
                if pending_visual and workspace is not None:
                    # 登录/切页时私有桌面窗口可能还没产出第一帧；这是瞬时状态，
                    # 不能立刻把整条工作流从第 1 行重启。超过容忍时间仍失败才上报。
                    if self._workspace_capture_failed_at is None:
                        self._workspace_capture_failed_at = now
                        status = f'私有桌面全局检测：等待私有桌面窗口有效内容帧（{exc}）；暂不重启工作流。'
                        if self._observations.get('_workspace_capture') != status:
                            self._observations['_workspace_capture'] = status
                            self._log(status)
                        for visual_guard in self.guards:
                            if (visual_guard.obj.get('recognize') or 'image') in {'none', 'process'}:
                                continue
                            visual_guard.hold_state.clear()
                            visual_guard.match_since = visual_guard.match_data = None
                            visual_guard.missing_since = visual_guard.recheck_started_at = None
                            visual_guard.rechecked = False
                    if now - self._workspace_capture_failed_at < 60:
                        capture_failed = True
                        for guard in visual:
                            guard.last_error = str(exc)
                    else:
                        raise RuntimeError(f'全局模块截图异常：{exc}') from exc
                elif pending_visual:
                    raise RuntimeError(f'全局模块截图异常：{exc}') from exc
                else:
                    capture_failed = True
                    for guard in visual:
                        guard.last_error = str(exc)
                    self._log(f"全局检测截图失败：{exc}")
        if workspace is not None and not capture_failed:
            self._workspace_capture_failed_at = None
            self._observations.pop('_workspace_capture', None)
        if current_workspace() is not workspace:
            self._log('全局检测本轮已取消：截图期间执行桌面发生变化。')
            return None

        def contextual_hit(hit):
            if current_workspace() is not workspace:
                self._log('全局检测处理已取消：识别后执行桌面发生变化。')
                return None
            hit['_guard_workspace'] = workspace
            if background_frame is not None and hit.get('recognition'):
                from functools import partial
                hit['_background_click'] = partial(background.click, background_frame)
                hit['hwnd'] = background_frame.surface.hwnd
            return hit

        for guard in due:
            if capture_failed and (guard.obj.get('recognize') or 'image') not in {'none', 'process'}:
                continue
            process_watchdog = guard.obj.get('plugin') == PROCESS_ABSENCE_RESTART
            bound_action = guard.obj.get('action_module') is not None
            try:
                region = guard.obj.get('region')
                outside_background = False
                if background_frame is not None and region:
                    left, top, width, height = require_recognition_region(region)
                    outside_background = not (origin[0] <= left and origin[1] <= top
                        and left + width <= origin[0] + screen.shape[1]
                        and top + height <= origin[1] + screen.shape[0])
                if outside_background:
                    present, match, detail = False, None, '识别区域不在绑定后台画面内；未扩大搜索范围'
                else:
                    present, match, detail = self._recognition(guard, screen, origin)
            except Exception as exc:
                guard.match_since = None
                guard.hold_state.clear()
                if process_watchdog:
                    guard.missing_since = None
                if bound_action or only_present_keys is not None:
                    raise RuntimeError(f'全局模块 {guard.label} 识别异常：{exc}') from exc
                guard.last_error = str(exc)
                guard.next_due = now + max(1.0, guard.interval_ms / 1000.0)
                self._log(f"全局模块 {guard.label} 识别失败：{exc}",
                          key=str(guard.source or ""))
                continue
            active_timing = process_watchdog or bound_action
            if current_workspace() is not workspace:
                guard.match_since = None
                guard.hold_state.clear()
                self._log('全局检测本轮已取消：识别期间执行桌面发生变化。')
                return None
            if active_timing and (self.paused or self._paused_seconds != paused_seconds):
                return None
            observation_now = now - paused_seconds if active_timing else now
            if present and observed is not None:
                observed.add(guard.key)
            if only_present_keys is not None and (guard.next_due > now or guard.cooldown_until > now):
                continue  # A visible button can hold settlement even while its action cools down.
            mode = str(guard.obj.get("recognize") or "")
            if mode == 'image' and bound_action:
                observation = '已命中' if present else '未命中'
                if outside_background:
                    observation += f'（{detail}）'
                if self._observations.get(guard.key) != observation:
                    self._observations[guard.key] = observation
                    self._log(f'全局检测：模块[{guard.label}] · 已执行图像检测，{observation}；'
                              f'检测间隔 {guard.interval_ms} ms。', key=str(guard.source or ''))
            if mode in ("text", "number") and detail and self._observations.get(guard.key) != detail:
                self._observations[guard.key] = detail
                self._log(f"全局检测：模块[{guard.label}] · {detail}", key=str(guard.source or ""))
            hold_ms = (max(0, _clamped_int(guard.obj.get("hold_ms"), 0, 0, 86_400_000))
                       if guard.obj.get("hold_enabled") else 0)
            if bound_action:
                if sustained_detection(guard.hold_state, present, 'present', hold_ms, observation_now):
                    hit = self._build_hit(guard, match, kind='success')
                    if hit:
                        return contextual_hit(hit)
                elif not hold_ms and only_present_keys is None:
                    hit = self._build_hit(guard, None, kind='timeout')
                    if hit:
                        return contextual_hit(hit)
                elif only_present_keys is None:
                    guard.next_due = now + guard.interval_ms / 1000.0
                continue
            if present:
                if guard.match_since is None:
                    guard.match_since = now
                    guard.match_data = match
                if hold_ms and (now - guard.match_since) * 1000 < hold_ms:
                    guard.next_due = now + min(0.2, max(0.05, guard.interval_ms / 1000.0))
                    continue
            else:
                guard.match_since = None
                guard.match_data = None
                if guard.missing_since is None:
                    guard.missing_since = observation_now
            if self._recheck_waiting(guard, now):
                guard.next_due = now + min(0.2, max(0.05, guard.interval_ms / 1000.0))
                continue
            if process_watchdog:
                # 进程缺失插件只在目标进程消失后计时，存在时保持计数归零。
                guard.next_due = now + max(0.1, guard.interval_ms / 1000.0)
                if present:
                    guard.missing_since = None
                    guard.timeout_triggered = False
                    continue
            if only_present_keys is None or present:
                guard.next_due = now + max(0.1, guard.interval_ms / 1000.0)
            wait_absent = bool(guard.obj.get("wait_text_absent"))
            if present or wait_absent:
                if wait_absent and not present:
                    if only_present_keys is None and guard.obj.get("run_code_on_timeout"):
                        timeout = self._timeout_hit(guard)
                        if timeout:
                            return contextual_hit(timeout)
                    continue
                guard.match_data = match
                hit = self._build_hit(guard, match, kind="success")
                if hit:
                    return contextual_hit(hit)
                continue
            if only_present_keys is not None:
                continue
            timeout_ms = max(0, _clamped_int(
                guard.obj.get("not_found_timeout_ms", DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS),
                DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS, 0, 86_400_000,
            ))
            if timeout_ms and guard.missing_since is not None \
                    and (observation_now - guard.missing_since) * 1000 >= timeout_ms:
                timeout = self._timeout_hit(guard)
                if timeout:
                    return contextual_hit(timeout)
        return None

    def _recheck_waiting(self, guard: Guard, now: float) -> bool:
        """第一次识别命中后先等一段时间，复查仍命中才真正触发。

        旧 Tk 守卫对 image/text 模块提供「未命中后持续复查」；这里保留同一语义，
        复查期间不产生命中，避免一次误识别就执行动作。
        """
        recognize = str(guard.obj.get("recognize") or "")
        if not guard.obj.get("recheck_enabled") or recognize in ("none", "process", "number"):
            guard.recheck_started_at = None
            return False
        delay = max(1000, _clamped_int(guard.obj.get("recheck_delay_ms"), 5000, 1000, 600000)) / 1000.0
        if guard.recheck_started_at is None:
            if guard.rechecked:
                # 复查已经等够并复核过：这一次是真的命中，放行动作。
                guard.rechecked = False
                return False
            guard.recheck_started_at = now
            return True
        if now - guard.recheck_started_at < delay:
            return True
        guard.recheck_started_at = None
        # 等够时间后的这次识别就是复查本身，不能直接触发：标记下来，下一次
        # 识别仍然命中才执行动作，否则「复查」和第一次识别看的是同一帧。
        guard.rechecked = True
        return True

    def _log(self, text: str, key: str = "") -> None:
        callback = self.emit
        if callback is None:
            return
        try:
            callback({"kind": "log", "text": text, "key": key})
        except TypeError:
            callback("log", text)
        except Exception:
            pass
