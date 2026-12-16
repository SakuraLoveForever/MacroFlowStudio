from __future__ import annotations


from macroflow.core.models import (
    ACTION_ID_KEY, END_CURRENT_SCRIPT_LABEL, NEXT_WORKFLOW_STEP_TARGET_ID,
    SCRIPT_START_TARGET_ID, recorded_input_steps, script_ref_repeat_count,
)
from pathlib import Path
from macroflow.input.wininput import (
    activate_window, get_cursor_pos, get_foreground_window_info,
    get_display_resolution_for_window, get_display_scaling_for_window,
    get_monitor_rect_for_window, get_virtual_screen_rect,
    get_window_rect, is_window,
    is_window_process_foreground, resolve_window_signature, send_button, send_key,
    send_move_absolute, send_move_relative, send_scroll,
    set_display_resolution_for_window, set_display_scaling_for_window,
    send_text, set_cursor_pos,
    window_from_point,
)
import time
from contextlib import contextmanager, suppress
from macroflow.execution import workspace_instance
from macroflow.input.game_window_focus import window_identity
from macroflow.execution.process_close import terminate_named_processes
from .control import PlaybackStopped

from .base import (
    CLICK_DEDUP_RADIUS_PX,
    CLICK_DEDUP_WINDOW_S,
    CLICK_SOURCE_ACTION,
    CLICK_SOURCE_GUARD,
    CLICK_SOURCE_MODULE,
    MAX_SCRIPT_REF_DEPTH,
)

class ModuleResultMixin:
    """模块结果路由、失败代码段与模块点击去重。"""

    @contextmanager
    def _module_log_context(self, module: dict | None, reason: str):
        previous = getattr(self, '_special_action_context', None)
        # A fixed special module wraps its caller's action; keep the real cause.
        if not (module and module.get('category') == 'special' and previous):
            self._special_action_context = {
                'trigger_module': str((module or {}).get('name') or '未命名模块'),
                'trigger_reason': reason,
            }
        try:
            yield
        finally:
            self._special_action_context = previous

    @contextmanager
    def _mouse_click_group(self):
        self._mouse_click_group_depth += 1
        completed = False
        try:
            yield
            completed = True
        finally:
            self._mouse_click_group_depth -= 1
            if not self._mouse_click_group_depth:
                pending = self._pending_mouse_park
                self._pending_mouse_park = False
                if completed and pending:
                    self._park_mouse_after_click()

    def _park_mouse_after_click(self) -> None:
        if workspace_instance.current_workspace() is not None:
            return
        if (not self.running or self.stop_event.is_set() or self.paused
                or not self.park_cursor_after_click or self._held_buttons):
            return
        if self._mouse_click_group_depth:
            self._pending_mouse_park = True
            return
        # 归位只看“光标此刻落在哪个窗口”，点击动作本身不该因此多发一次光标查询。
        x, y = get_cursor_pos()
        info = window_from_point(x, y) or get_foreground_window_info()
        # A process we cannot identify must not accidentally disturb combat.
        if info is None or not info.process_path:
            return
        name = info.process_path.replace('\\', '/').rsplit('/', 1)[-1].casefold()
        if name in {'ssjj_battleclient_unity.exe', 'microclient.exe', 'airlobbypreloader.exe',
                    'hd_wdlauncher.exe', 'wdlauncher.exe', 'unitylobby.exe', 'airalonechat.exe'}:
            return
        # 需求：一律回到屏幕左上角 (0, 0)，不再按点击所在显示器的工作区角落。
        send_move_absolute(0, 0)

    def _close_module_process(self, name: str) -> None:
        if self.stop_event.is_set():
            raise PlaybackStopped()
        count = terminate_named_processes(name)
        self._log_event(f"进程检测成功：已关闭 {name}（{count} 个进程）。" if count
                        else f"进程检测成功：{name} 已退出，无需关闭。")

    def _module_match_click_point(self, obj: dict, match: dict) -> tuple[int, int]:
        """识别中心加四向偏移；偏移按播放分辨率缩放，不带屏幕原点。"""
        dx = int(obj.get("ocr_offset_right", 0)) - int(obj.get("ocr_offset_left", 0))
        dy = int(obj.get("ocr_offset_down", 0)) - int(obj.get("ocr_offset_up", 0))
        source = self._source_screen or {}
        left, top = int(source.get("left", 0)), int(source.get("top", 0))
        base_x, base_y = self._scale_point(left, top)
        end_x, end_y = self._scale_point(left + dx, top + dy)
        return match["center_x"] + end_x - base_x, match["center_y"] + end_y - base_y

    def _run_bound_action_list(self, actions: list[dict] | None, hwnd: int | None,
                               script_stack: set[str] | None, depth: int,
                               *, match: dict | None = None,
                               recognition: dict | None = None,
                               module: dict | None = None,
                               reason: str = '') -> None:
        """Run one action-module branch with the current recognition result scoped to it."""
        items = list(actions or [])
        if any(not isinstance(item, dict) or not item.get("type") for item in items):
            raise RuntimeError("动作模块分支包含无效动作")
        if not items:
            return
        previous = getattr(self, "_bound_match_context", None)
        self._bound_match_context = {
            "match": match,
            "recognition": recognition,
            "module": module,
        }
        try:
            with self._module_log_context(module, reason):
                self._run_action_sequence(items, hwnd, script_stack=script_stack,
                                          depth=depth + 1)
        finally:
            self._bound_match_context = previous

    def _execute_bound_match_click(self, action: dict, hwnd: int | None) -> None:
        context = getattr(self, "_bound_match_context", None) or {}
        if ('_guard_workspace' in context
                and context['_guard_workspace'] is not workspace_instance.current_workspace()):
            raise RuntimeError('全局模块识别来源桌面已变化，已取消点击')
        match = context.get("match")
        recognition = context.get("recognition") or {}
        if recognition.get("recognize") == "process":
            raise RuntimeError("进程识别没有可点击的识别位置")
        if action.get('target') == 'region':
            region = recognition.get('region') or []
            if len(region) != 4 or region[2] <= 0 or region[3] <= 0:
                raise RuntimeError('点击区域中心需要有效识别区域')
            left, top, width, height = (tuple(region) if context.get('_background_click')
                                        else self._scale_region(tuple(region)))
            match = {'center_x': left + width // 2, 'center_y': top + height // 2}
        if not isinstance(match, dict) or "center_x" not in match or "center_y" not in match:
            raise RuntimeError("点击识别位置需要本次识别命中坐标")
        try:
            offset_x = int(action.get("offset_x", int(action.get("offset_right", 0))
                            - int(action.get("offset_left", 0))))
            offset_y = int(action.get("offset_y", int(action.get("offset_down", 0))
                            - int(action.get("offset_up", 0))))
            count = max(1, min(9999, int(action.get("count", 1))))
            hold_ms = max(0, int(action.get("hold_ms", 30)))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("点击识别位置的参数无效") from exc
        matches = list(match.get('matches') or [match])
        module = context.get('module') or {}
        match_interval = max(0, int(module.get('match_interval_ms', 100)))
        self._trace(f"点击识别位置：共 {len(matches)} 处命中，逐个点击。", module_detail=True)
        with self._mouse_click_group():
            for index, target in enumerate(matches):
                if index and match_interval:
                    self._wait(match_interval)
                if self.stop_event.is_set():
                    raise PlaybackStopped()
                self._poll_guards()
                x = int(target["center_x"]) + offset_x
                y = int(target["center_y"]) + offset_y
                self._click_module_point(x, y, str(action.get("button", "left")), count,
                                         hwnd, hold_ms=hold_ms,
                                         interval_ms=max(0, int(action.get('interval_ms', 50))))

    def _execute_bound_close_process(self, action: dict) -> None:
        context = getattr(self, "_bound_match_context", None) or {}
        recognition = context.get("recognition") or {}
        process_name = str(action.get("process_name") or recognition.get("process_name") or "").strip()
        if not process_name:
            raise RuntimeError("关闭进程动作未设置进程名")
        self._close_module_process(process_name)

    def _run_failure_segment(self, action: dict, hwnd: int | None,
                             script_stack: set[str] | None,
                             depth: int, module: dict | None = None) -> None:
        """脚本行级“失败后执行代码段”：识别不到 / 超时 / 阻塞超时后先跑这段。

        与模块对象里的“超时代码段”同类型，但属于当前脚本行，便于同一模块在
        不同脚本里走不同的补救动作。
        """
        if not action.get("failure_segment_enabled"):
            return
        segment = [item for item in (action.get("failure_actions") or [])
                   if isinstance(item, dict)]
        if not segment:
            return
        if depth >= MAX_SCRIPT_REF_DEPTH:
            raise RuntimeError("模块失败代码段嵌套过深，已停止执行")
        self._trace(f"模块失败，执行脚本行失败代码段（{len(segment)} 个动作）",
                    module_detail=True)
        with self._module_log_context(module, '模块识别失败，执行脚本行失败代码段'):
            self._run_action_sequence(segment, hwnd, script_stack=script_stack, depth=depth + 1)
    def _module_result_route(self, action: dict, module_obj: dict, succeeded: bool,
                             result_label: str | None = None,
                             hwnd: int | None = None,
                             script_stack: set[str] | None = None,
                             depth: int = 0) -> tuple[str, str | int] | None:
        """Publish one module result and apply this reference row's branch."""
        result_text = "成功" if succeeded else "失败"
        module_label = str(module_obj.get("name") or "").strip() \
            or Path(str(module_obj.get("template", ""))).name or "模块"
        if not succeeded:
            self._run_failure_segment(action, hwnd, script_stack, depth, module_obj)
        # 模块结果属于「这一行脚本做了什么」：只进执行明细，不刷事件日志。
        self._trace(f"模块 {module_label} {result_label or f'执行结果：{result_text}'}",
                    module_detail=True)
        status_result = result_label or f"执行{result_text}"
        behavior_key = "on_found" if succeeded else "on_timeout"
        target_key = "found_jump_action_id" if succeeded else "timeout_jump_action_id"
        legacy_row_key = "found_jump_row" if succeeded else "timeout_jump_row"
        behavior = str(action.get(behavior_key, "continue"))
        if behavior in {"continue", "click"}:
            self._status(f"模块{status_result}，按设置继续下一行")
            return None
        if behavior == "end_current_script":
            self._status(f"模块{status_result}，按设置结束当前最里层脚本")
            return "end_current_script", 0
        if behavior == "jump":
            self._jump_reason = f"模块{status_result}"
            target_id = str(action.get(target_key, "")).strip()
            if target_id == NEXT_WORKFLOW_STEP_TARGET_ID:
                return "next_workflow_step", 0
            if target_id:
                return "action_id", target_id
            return "row", max(1, int(action.get(legacy_row_key, 1)))
        raise RuntimeError(f"模块「{module_label}」执行{result_text}，按设置停止全部执行")
    def _after_module_success(self, obj: dict, match: dict, hwnd: int | None,
                              script_stack: set[str] | None,
                              depth: int) -> tuple[str, str | int] | None:
        """先执行模块主动作，再执行可选代码段，最后才返回原执行流。"""
        after_action = obj.get("after_action", "click_match")
        button = str(obj.get("button", "left"))
        click_count = max(1, min(9999, int(obj.get("click_count", 1))))
        module_label = str(obj.get("name") or "").strip() \
            or Path(str(obj.get("template", ""))).name or "模块"
        result = None
        if obj.get("recognize") == "process" and obj.get("close_process_on_success", False):
            self._close_module_process(str(obj.get("process_name", "")).strip())
        if after_action in ("click_match", "click_custom"):
            if after_action == "click_custom":
                raw_point = obj.get("click_point", [])
                if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
                    raise RuntimeError(f"模块 {module_label} 未设置自定义点击位置")
                x, y = self._scale_point(int(raw_point[0]), int(raw_point[1]))
            else:
                x, y = self._module_match_click_point(obj, match)
            self._click_module_point(x, y, button, click_count, hwnd)
            self._trace(
                f"模块 {module_label} 已点击 ({x}, {y})"
                + (f" × {click_count}" if click_count > 1 else ""),
                module_detail=True,
            )
        elif after_action == "second_match":
            result = self._execute_second_match(obj, hwnd, match)
        # 旧对象的 run_actions 与新对象的开关都按附加代码段处理。
        run_segment = bool(obj.get("run_code_after_action", False)) \
            or after_action == "run_actions"
        if run_segment:
            segment = list(obj.get("on_success_actions") or [])
            if depth >= MAX_SCRIPT_REF_DEPTH:
                raise RuntimeError("模块代码段嵌套过深，已停止执行")
            if segment:
                self._trace(
                    f"模块 {module_label} 主动作完成，执行附加代码段"
                    f"（{len(segment)} 个动作）",
                    module_detail=True,
                )
                with self._module_log_context(obj, '模块识别命中，执行成功附加代码段'):
                    self._run_action_sequence(segment, hwnd,
                                              script_stack=script_stack, depth=depth + 1)
        return result
    def _click_module_point(self, x: int, y: int, button: str, count: int,
                            hwnd: int | None = None,
                            source: str | None = None,
                            hold_ms: int = 30, interval_ms: int = 50) -> None:
        """Click one module target repeatedly with cooperative F12 cancellation."""
        if workspace_instance.current_workspace() is not None:
            return self._click_workspace_point(x, y, button, count, hwnd, source,
                                                hold_ms, interval_ms)
        context = getattr(self, '_bound_match_context', None) or {}
        background_click = context.get('_background_click')
        if background_click is not None:
            from macroflow.execution.adventure_entry import BackgroundClickReceipt
            sent = background_click(int(x), int(y), button, count, hold_ms=hold_ms, interval_ms=interval_ms)
            if isinstance(sent, BackgroundClickReceipt):
                self._log_event(f'后台游戏全局模块：点击已尝试但结果未确认。{sent.detail}；停止剩余点击，继续识别。')
                return
            self._log_event(f'后台游戏全局模块：已发送后台点击 @ ({int(x)}, {int(y)})，等待下一轮识别确认。'
                            if sent else '后台游戏全局模块：来源窗口已变化，跳过旧识别点击，继续检测；未发送前台输入。')
            return
        recognition = context.get('recognition') or {}
        template = str(recognition.get('template') or '').replace('\\', '/')
        if (vars(self).get('_game_windows_no_focus') is True
                and Path(template).name == '资讯叉叉.png'):
            from macroflow.execution.lobby_popup_windows import dismiss_news_at_point

            if button != 'left':
                raise RuntimeError('资讯关闭只支持左键后台点击')
            result = dismiss_news_at_point(int(x), int(y), hwnd, self.stop_event, self._wait)
            self._log_event('资讯窗口：' + ('已通过后台关闭请求关闭' if result == 'close'
                                          else '已发送后台点击，等待下一次识别确认'))
            return
        x, y = self._clamp_click_point(x, y, hwnd)
        source = source or self._current_module_click_source()
        if self._skip_duplicate_click(int(x), int(y), button, source):
            return
        self._prepare_foreground_input(hwnd, '模块点击')
        self._record_click(int(x), int(y), button, source)
        send_move_absolute(int(x), int(y))
        total = max(1, min(9999, int(count)))
        for index in range(total):
            send_button(button, True)
            self._held_buttons.add(button)
            try:
                self._wait(max(0, int(hold_ms)))
            finally:
                send_button(button, False)
                self._held_buttons.discard(button)
            if index + 1 < total:
                self._wait(interval_ms)
                # Yield only after releasing the button. The global handler
                # may also run inside _wait; always restore this target before
                # the next click, regardless of which poll handled it.
                self._poll_guards()
                send_move_absolute(int(x), int(y))
        self._park_mouse_after_click()

    def _click_workspace_point(self, x, y, button, count, hwnd, source, hold_ms, interval_ms):
        import pywintypes
        import win32gui
        from macroflow.execution.workspace_io import workspace_window, workspace_window_at_point

        messages = {'left': (0x0201, 0x0202, 1), 'right': (0x0204, 0x0205, 2),
                    'middle': (0x0207, 0x0208, 0x10)}
        if button not in messages:
            raise RuntimeError(f'私有桌面点击不支持鼠标按钮 {button}')
        target = workspace_window_at_point(int(x), int(y), hwnd)
        identity = window_identity(target)
        target_class = workspace_window(target).class_name
        if identity is None:
            raise RuntimeError('私有桌面点击目标窗口已失效')
        source = source or self._current_module_click_source()
        if self._skip_duplicate_click(int(x), int(y), button, source):
            return
        self._record_click(int(x), int(y), button, source)
        down, up, mask = messages[button]
        pressed_position = None

        def deliver(message, keys):
            nonlocal pressed_position
            workspace_window_at_point(int(x), int(y), target)
            if window_identity(target) != identity:
                raise RuntimeError('私有桌面点击目标窗口已变化')
            local = win32gui.ScreenToClient(target, (int(x), int(y)))
            position = (local[1] & 0xffff) << 16 | (local[0] & 0xffff)
            if message == down:
                pressed_position = position
            win32gui.SendMessageTimeout(target, message, keys, position, 0x22, 400)

        def release():
            if pressed_position is None:
                return
            try:
                current = workspace_window(target, require_visible=False)
            except (RuntimeError, OSError, pywintypes.error):
                return
            if window_identity(target) == identity and current.class_name == target_class:
                win32gui.SendMessageTimeout(target, up, 0, pressed_position, 0x22, 400)

        total = max(1, min(9999, int(count)))
        for index in range(total):
            if self.stop_event.is_set():
                raise PlaybackStopped()
            pressed_position = None
            deliver(0x0200, 0)
            try:
                if self.stop_event.is_set():
                    raise PlaybackStopped()
                deliver(down, mask)
                self._wait(max(0, int(hold_ms)))
            except BaseException:
                with suppress(RuntimeError, OSError, pywintypes.error):
                    release()
                raise
            else:
                release()
            if index + 1 < total:
                self._wait(max(0, int(interval_ms)))
    def _skip_duplicate_click(self, x: int | None, y: int | None, button: str,
                             source: str) -> bool:
        """同一个按钮刚刚被别的处理路径点过就跳过这一次。

        全局检测守卫和脚本模块会同时命中同一颗“确定”（同一张图、同一片区域），
        守卫点完之后脚本那一行紧接着又点一次。落点在
        ``CLICK_DEDUP_RADIUS_PX`` 内、按键一致、来源不同，且间隔在
        ``CLICK_DEDUP_WINDOW_S`` 内时按一次处理，并写一条执行明细。
        """
        if x is None or y is None:
            return False
        last = self._last_click
        if not last or last["button"] != button:
            return False
        if last["source"] == source:
            return False
        if abs(int(last["x"]) - int(x)) > CLICK_DEDUP_RADIUS_PX \
                or abs(int(last["y"]) - int(y)) > CLICK_DEDUP_RADIUS_PX:
            return False
        elapsed = time.perf_counter() - float(last["at"])
        if elapsed >= CLICK_DEDUP_WINDOW_S:
            return False
        self._trace(
            f"跳过重复点击：{button} @ ({int(x)}, {int(y)}) 与 "
            f"{elapsed * 1000:.0f} ms 前{last['source']}点过的 "
            f"({int(last['x'])}, {int(last['y'])}) 是同一颗按钮，按一次处理。",
            module_detail=True,
        )
        return True
    def _record_click(self, x: int | None, y: int | None, button: str,
                      source: str) -> None:
        """登记刚才那一下点击的落点，供同一点防重复点击判断。"""
        if x is None or y is None:
            self._last_click = None
            return
        self._last_click = {
            "x": int(x), "y": int(y), "button": str(button),
            "at": time.perf_counter(), "source": source,
        }
    def _current_click_source(self) -> str:
        """这一下点击是谁发的：全局检测守卫处理段，还是脚本自己。"""
        return CLICK_SOURCE_GUARD if self._handler_depth else CLICK_SOURCE_ACTION
    def _current_module_click_source(self) -> str:
        """模块点击的来源标记（守卫自己的主动作点击也算守卫）。"""
        return CLICK_SOURCE_GUARD if self._handler_depth else CLICK_SOURCE_MODULE
