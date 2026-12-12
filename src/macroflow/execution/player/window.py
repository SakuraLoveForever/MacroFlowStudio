from __future__ import annotations

from macroflow.execution.background_policy import NoFocusError, game_input_requires_background, player_no_focus
from macroflow.execution.private_execution import is_private_execution
from pathlib import Path
from macroflow.input import wininput as display
from macroflow.input.wininput import (
    activate_window, get_cursor_pos, get_foreground_window_info,
    get_display_resolution_for_window, get_display_scaling_for_window,
    get_monitor_rect_for_window, get_primary_screen_rect, get_virtual_screen_rect,
    get_window_rect, is_window, is_window_minimized,
    is_window_process_foreground, resolve_window_signature, send_button, send_key,
    send_move_absolute, send_move_relative, send_scroll,
    set_display_resolution_for_window, set_display_scaling_for_window,
    send_text, set_cursor_pos,
)
from macroflow.core.storage import (
    DEFAULT_MODULE_NOT_FOUND_TIMEOUT_MS, load_script, registered_module_object,
    registered_template_region, resolve_path,
)
import time

from .base import (
    get_playback_screen_rect,
    scale_screen_point,
    screen_template_scale,
)

class WindowMixin:
    def _execution_display_device(self):
        if self.execution_display == 'auto':
            device = (getattr(self, '_auto_execution_display', None)
                      or display.get_execution_display_device_name())
        else:
            device = self.execution_display
        if not device:
            raise RuntimeError('未检测到可用的运行显示器，已停止执行')
        return device

    def _adopt_auto_execution_display(self, hwnd: int | None) -> str | None:
        """In auto mode, execute where the target window actually is.

        The software window and the game window can be on different monitors;
        auto mode must follow the game/target window, not the software window.
        """
        if self.execution_display != 'auto' or not hwnd:
            return None
        device = display.get_display_device_name_for_window(hwnd)
        if device:
            self._auto_execution_display = device
        return device

    def execution_screen_rect(self, hwnd: int | None = None) -> dict[str, int]:
        if not self.execution_display:
            return get_playback_screen_rect(hwnd)
        if self.execution_display == 'auto':
            self._adopt_auto_execution_display(hwnd)
        area = display.get_display_rect(self._execution_display_device())
        if area is None:
            raise RuntimeError("运行显示器未连接或不可用，已停止执行")
        if self.execution_display == 'auto':
            self._target_screen = area
        return area

    @staticmethod
    def _display_rect(device: str) -> dict[str, int]:
        area = display.get_display_rect(device)
        if area is None:
            raise RuntimeError('运行显示器未连接或不可用，已停止执行')
        return area

    def _validate_execution_display(self, hwnd: int | None, *, keyboard: bool = False) -> None:
        if is_private_execution(self):
            return
        if not self.execution_display:
            return
        target = hwnd
        if not target and keyboard:
            foreground = get_foreground_window_info()
            target = foreground.hwnd if foreground else None
            if not target:
                raise RuntimeError("执行限定在运行显示器，请先激活该屏的目标窗口")
        if self.execution_display == 'auto':
            self._adopt_auto_execution_display(target)
            self.execution_screen_rect(target)
        device = self._execution_display_device()
        if target and display.get_display_device_name_for_window(target) != device:
            raise RuntimeError("执行限定在运行显示器，请将目标窗口移到该屏后重试")

    def _clip_execution_point(self, x: int, y: int) -> tuple[int, int]:
        if not self.execution_display:
            return int(x), int(y)
        area = self.execution_screen_rect()
        return (max(area['left'], min(int(x), area['left'] + area['width'] - 1)),
                max(area['top'], min(int(y), area['top'] + area['height'] - 1)))

    def _validate_current_pointer(self) -> None:
        if self.execution_display:
            point = get_cursor_pos()
            if self._clip_execution_point(*point) != point:
                raise RuntimeError('当前鼠标不在运行显示器内，已停止执行')

    def execution_region(self, region):
        if not self.execution_display:
            return region
        area = self.execution_screen_rect()
        if region is None:
            return tuple(area[key] for key in ('left', 'top', 'width', 'height'))
        if isinstance(region, dict):
            region = tuple(region[key] for key in ('left', 'top', 'width', 'height'))
        x, y, width, height = region
        left, top = max(x, area['left']), max(y, area['top'])
        right = min(x + width, area['left'] + area['width'])
        bottom = min(y + height, area['top'] + area['height'])
        if right <= left or bottom <= top:
            raise RuntimeError('识别区域不在运行显示器内，已停止执行')
        return left, top, right - left, bottom - top

    def _capture_display_style(self, action: dict) -> tuple[str, dict]:
        if self.execution_display:
            device = self._execution_display_device()
        else:
            hwnd, _ = self._resolution_monitor(action)
            device = display.get_display_device_name_for_window(hwnd)
        mode = display.get_display_resolution(device)
        scale = display.get_display_scaling(device)
        if not device or not mode or min(mode[:2]) <= 0 or not scale:
            raise RuntimeError('无法读取启动切换前的分辨率与缩放，未切换显示设置')
        width, height, refresh = mode
        return device, {'name': '启动前的显示设置', 'width': width, 'height': height,
                        'refresh_rate': refresh, 'scale_percent': scale}

    def _set_display_resolution(self, device: str, action: dict, interruptible: bool) -> None:
        """Apply and confirm a display style by device name."""
        label = f'{device.rsplit("DISPLAY", 1)[-1]} 号显示器'
        area = self._display_rect(device)
        try:
            width, height = int(action.get('width', 0)), int(action.get('height', 0))
            refresh = int(action.get('refresh_rate', 0) or 0)
            scale = int(action.get('scale_percent', 100) or 100)
        except (ValueError, TypeError) as exc:
            raise RuntimeError('分辨率动作参数无效') from exc
        if width <= 0 or height <= 0:
            raise RuntimeError('分辨率动作缺少有效的宽高')
        current = display.get_display_resolution(device)
        mode_matches = self._resolution_matches(current, width, height, refresh)
        if not mode_matches and not display.set_display_resolution(device, width, height, refresh):
            if not self._resolution_matches(display.get_display_resolution(device), width, height, refresh):
                raise RuntimeError(f'无法将{label}切换到 {width}×{height}')
        current_scale = display.get_display_scaling(device)
        if mode_matches and current_scale == scale:
            self._target_screen = area
            self._log_event(f'{label}已是 {width}×{height}、缩放 {scale}%，无需切换。')
            return
        if current_scale != scale and not display.set_display_scaling(device, scale):
            if display.get_display_scaling(device) != scale:
                raise RuntimeError(f'无法将{label}缩放切换到 {scale}%，已停止执行工作流')
        for attempt in range(20):
            if interruptible:
                self._wait(100)
            else:
                time.sleep(0.1)
            if (self._resolution_matches(display.get_display_resolution(device), width, height, refresh)
                    and display.get_display_scaling(device) == scale):
                break
        else:
            raise RuntimeError(f'未能确认{label}已切换到 {width}×{height}、缩放 {scale}%，已停止执行')
        self._target_screen = self._display_rect(device)
        self._log_event(f'已确认{label} {width}×{height}、缩放 {scale}%，继续执行。')

    """显示分辨率 / 缩放、前置窗口与坐标缩放。"""

    @staticmethod
    def _resolution_matches(current: tuple[int, int, int] | None,
                            width: int, height: int, refresh_rate: int) -> bool:
        return current is not None and current[:2] == (width, height) \
            and (not refresh_rate or abs(current[2] - refresh_rate) <= 1)

    def _ensure_display_resolution(self, hwnd: int, width: int, height: int,
                                   refresh_rate: int, label: str) -> bool:
        """确保显示器处于目标分辨率；已经是目标值就跳过（不再重复切换）。"""
        current = get_display_resolution_for_window(hwnd)
        if self._resolution_matches(current, width, height, refresh_rate):
            self._log_event(f"{label}已经是 {width}×{height}，无需切换分辨率。")
            return True
        if set_display_resolution_for_window(hwnd, width, height, refresh_rate):
            self._log_event(f"{label}已切换到 {width}×{height}。")
            return True
        # 个别驱动对"设置成当前值"返回失败：只要最终状态正确就算成功。
        current = get_display_resolution_for_window(hwnd)
        if self._resolution_matches(current, width, height, refresh_rate):
            self._log_event(f"{label}已经是 {width}×{height}，无需切换分辨率。")
            return True
        return False
    def _ensure_display_scaling(self, hwnd: int, scale_percent: int, label: str) -> None:
        """Request the scale; an unsupported change cannot satisfy the style."""
        current = get_display_scaling_for_window(hwnd)
        if current == scale_percent:
            self._log_event(f"{label}缩放已经是 {scale_percent}%，无需切换。")
            return
        if set_display_scaling_for_window(hwnd, scale_percent):
            self._log_event(f"{label}缩放已切换到 {scale_percent}%。")
            return
        current = get_display_scaling_for_window(hwnd)
        if current == scale_percent:
            return
        raise RuntimeError(
            f"{label}缩放当前为 {current if current is not None else '未知'}%，"
            f"无法自动切换到 {scale_percent}%，已停止执行。"
        )
    def _request_resolution_monitor(self) -> int | None:
        """分辨率动作要改哪块屏：应用层返回的"软件所在显示器"窗口句柄。"""
        if self.on_resolution_monitor_request is None:
            return None
        try:
            hwnd = self.on_resolution_monitor_request()
        except Exception:
            return None
        return int(hwnd) if hwnd and is_window(hwnd) else None
    def _scale_point(self, x: int, y: int) -> tuple[int, int]:
        return scale_screen_point(x, y, self._source_screen, self._target_screen)
    def _template_scale(self) -> float:
        """当前播放上下文的模板缩放系数（录制屏幕 → 当前屏幕宽度比）。"""
        return screen_template_scale(self._source_screen, self._target_screen)
    def _scale_region(self, region: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        x, y, width, height = region
        left, top = self._scale_point(x, y)
        right, bottom = self._scale_point(x + width, y + height)
        return self.execution_region((left, top, max(1, right - left), max(1, bottom - top)))
    def _input_target_hwnd(self, hwnd: int | None) -> int | None:
        """当前输入的目标窗口：相对轨迹目标优先，否则绑定窗口；仅返回有效窗口。"""
        candidate = self._relative_target_hwnd or hwnd
        self._validate_execution_display(candidate)
        return int(candidate) if candidate and is_window(candidate) else None
    def _log_foreground_thief(self) -> None:
        """把当前占据前台的窗口写进日志（限频 10s），便于排查失焦来源。

        例如第三方工具定时弹出的黑色命令行窗口抢走游戏前台时，日志会
        记录它的标题与进程名，用户据此定位是哪个程序在抢焦点。
        """
        now = time.perf_counter()
        if now - self._last_thief_log_time < 10.0:
            return
        self._last_thief_log_time = now
        info = get_foreground_window_info()
        if info is None:
            return
        title = (info.title or info.class_name or "无标题窗口").strip()
        image = Path(info.process_path).name if info.process_path else ""
        desc = f"「{title}」({image})" if image else f"「{title}」"
        self._log_event(f"执行期间前台不在目标窗口：当前为 {desc}，已自动抢回。")
    def _prepare_foreground_input(self, hwnd: int | None, operation: str) -> None:
        """For a foreground-only leaf, activate its bound target before sending any input."""
        if is_private_execution(self):
            return
        strict = vars(self).get('_game_windows_no_focus') is True
        if not strict and not player_no_focus(self):
            return
        target = hwnd if hwnd is not None else self._input_target_hwnd(None)
        if game_input_requires_background(self, target):
            raise NoFocusError(f'「游戏窗口不抢焦点」未执行{operation}：当前动作需要前台输入，请使用后台动作。')
        if not player_no_focus(self):
            return
        self._close_battle_replay()
        if target is None:
            # Screen-coordinate actions without a binding intentionally work on the current desktop.
            return
        self._validate_execution_display(target)
        if not is_window(target):
            raise NoFocusError(f'「后台优先」未执行{operation}：绑定窗口已失效。')
        if is_window_process_foreground(target):
            return
        activate_window(target)
        if not is_window_process_foreground(target):
            raise NoFocusError(f'「后台优先」未执行{operation}：未确认目标窗口进入前台。')
        self._log_event(f'后台优先：{operation}需要前台，已切到目标窗口。')

    def _ensure_foreground_for_input(self, hwnd: int | None, *, bound_target: bool = False) -> None:
        """发送输入前确保目标窗口在前台（开启执行前置时）。

        前台守卫只做进程级比较：目标窗口不在前台才激活，避免每个动作都
        SetForegroundWindow 拖慢播放。焦点一旦被抢（其他软件弹窗、误点
        桌面、小窗/通知闪现），下一个输入动作前自动把目标抢回前台，
        游戏不会再进入“点击游戏画面继续操作”的失焦暂停。
        """
        self._validate_execution_display(hwnd)
        if not self._activate_target:
            return
        target = hwnd if bound_target else self._input_target_hwnd(hwnd)
        if target and not is_window_process_foreground(target):
            self._log_foreground_thief()
            if not activate_window(target):
                self._status("未能重新前置目标窗口，将继续尝试发送输入")
            else:
                self._relative_target_hwnd = target
    def _center_cursor_for_turn(self, hwnd: int | None) -> None:
        """Move the cursor to the target window's center before a relative turn.

        录制转向时视角以锁中心的光标为起点，ΔX/ΔY 从屏幕中心起算；回放若从
        屏幕边缘出发，同样的位移会被桌面边界截短，游戏收到的转向量不足
        （上次转向停下的边缘、界面操作把光标留在角落都会触发）。先从中心
        起转即可完整重现录制时的位移；锁中心类游戏会自行把光标拉回中心，
        不受影响。
        """
        if not self._activate_target:
            return
        target = self._input_target_hwnd(hwnd)
        if not target or is_window_minimized(target):
            return
        rect = get_window_rect(target)
        if not rect or rect[2] <= 2 or rect[3] <= 2:
            return
        set_cursor_pos(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)
    def _clamp_click_point(self, x: int, y: int, hwnd: int | None, *,
                           bound_target: bool = False) -> tuple[int, int]:
        """把绝对鼠标坐标（点击 / 移动 / 滚轮位置）收敛进目标窗口，防止操作越界抢走游戏焦点。

        坐标越界时夹到窗口边缘并提示；未启用执行前置或没有目标窗口时原样返回。
        """
        self._validate_execution_display(hwnd)
        x, y = self._clip_execution_point(x, y)
        if not self._activate_target:
            return x, y
        target = hwnd if bound_target else self._input_target_hwnd(hwnd)
        if not target or is_window_minimized(target):
            return x, y
        rect = get_window_rect(target)
        if not rect or rect[2] <= 2 or rect[3] <= 2:
            return x, y
        left, top, width, height = rect
        x, y = int(x), int(y)
        clamped_x = max(left + 1, min(x, left + width - 2))
        clamped_y = max(top + 1, min(y, top + height - 2))
        if clamped_x != x or clamped_y != y:
            self._status(
                f"坐标 ({x}, {y}) 超出目标窗口，已收敛到窗口内 ({clamped_x}, {clamped_y})",
            )
        return self._clip_execution_point(clamped_x, clamped_y)
    def _restore_target_foreground(self, hwnd: int | None) -> None:
        """点击后立即确认目标窗口仍在前台且未被最小化。

        点击若命中窗口自身的最小化 / 窗口化 / 关闭按钮、任务栏或桌面等
        控件，激活窗口会被抢走，游戏随即弹出“点击游戏画面继续操作”的
        失焦遮罩。这里在每次点击后立刻检查并恢复（activate_window 会顺带
        把最小化的窗口 SW_RESTORE），把失焦时间压缩到几十毫秒内，让游戏
        来不及进入失焦暂停。
        """
        if not self._activate_target:
            return
        target = self._input_target_hwnd(hwnd)
        if target and not is_window_process_foreground(target):
            self._log_foreground_thief()
            if not activate_window(target):
                self._status("点击后未能恢复目标窗口前台，游戏可能已失焦。")
    def _template_region(self, template_path: Path) -> tuple[int, int, int, int] | None:
        """已登记模板的检测区域（模板登记表实时读取）；未登记/未设置区域则全屏并告警。"""
        region = registered_template_region(template_path)
        if region and region[2] > 0 and region[3] > 0:
            return self._scale_region(tuple(map(int, region)))
        self._status(f"模板 {Path(template_path).name} 未设置区域，按全屏识别")
        return None
