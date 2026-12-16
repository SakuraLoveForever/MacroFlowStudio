"""UI-independent workflow execution using the shared playback service."""
from __future__ import annotations

from macroflow.execution.background_policy import NoFocusError, player_no_focus, player_private_desktop
from macroflow.execution.private_execution import is_private_execution

import copy
from contextlib import contextmanager
from macroflow.core.special_actions import special_action_log, workflow_restart_reason
from macroflow.services.plugin_settings import get_plugin_settings
import threading
import time
from pathlib import Path
from typing import Any

from macroflow.core.models import (
    DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS,
    NEXT_WORKFLOW_STEP_TARGET_ID,
    Workflow,
    ensure_workflow_step_ids,
    new_action_id,
    workflow_step_timeout,
)
from macroflow.execution.adventure_bridge import GameRuntimeFailure
from macroflow.execution.background_game_actions import run_background_game_action
from macroflow.execution.background_game_guards import background_game_guard_scope, current_background_guard
from macroflow.execution.game_network_watch import (
    GameNetworkReplayRequested, _active as active_game_watch, reset_game_watch, watch_workflow_game,
)
from macroflow.core.storage import (
    WORKFLOWS_DIR,
    load_script,
    registered_module_object,
    resolve_path,
    safe_name,
    save_workflow,
)
from macroflow.core.workflow_plugins import (
    BACKGROUND_GAME_PLUGINS,
    PROCESS_ABSENCE_RESTART,
    process_absence_guard_config,
    plugin_wait_options,
)
from macroflow.execution.player import (
    AdvanceToNextWorkflowStep,
    EndCurrentScriptRepeatRequest,
    EndCurrentScriptRequest,
    GuardJumpRequest,
    JumpToCurrentScriptLastAction,
    PlaybackStopped,
)
from macroflow.execution.player.control import WorkflowStepTimedOut
from macroflow.execution.process_close import close_targets
from .actions import action_summary
from .guards import GuardService


PLUGIN_LABELS = {
    "game_server": "后台选服",
    "adventure_rooms": "冒险自动进房",
    "ssjj_rift": "次元裂隙",
    **{key: value[0] for key, value in BACKGROUND_GAME_PLUGINS.items()},
    PROCESS_ABSENCE_RESTART: "进程缺失重启",
}

_ADVENTURE_HANDOFF_SECONDS = 30
_WORKFLOW_REPLAY_INTERVAL = 1.0
_ADVENTURE_ATTACH_REPLAY_INTERVAL = 10.0
_REPLAY_GAME_NAMES = ['MicroClient.exe', 'WDlauncher.exe', 'HD_WDlauncher.exe',
                      'AirLobbyPreloader.exe', 'SSJJ_BattleClient_Unity.exe', 'AirAloneChat.exe', 'UnityLobby.exe']


def _prepare_workflow_replay(playback, *, test_mode):
    """Reset services and drain the old game on the shared workflow worker."""
    generation = playback.stop_generation
    player = playback.player

    def checkpoint():
        player.wait_while_paused()
        if player.stop_event.is_set() or playback.stop_generation != generation:
            raise PlaybackStopped()

    checkpoint()
    playback.reset_workflow_runtime()
    checkpoint()
    if test_mode:
        return
    plugin = getattr(playback, '_adventure_plugin', None)
    if plugin is not None and not plugin.closed.is_set():
        plugin.close(wait=False)
    checkpoint()
    player._execute_close_app({'name': _REPLAY_GAME_NAMES[0], 'wait_for_processes': _REPLAY_GAME_NAMES[1:]})
    checkpoint()
    if close_targets(_REPLAY_GAME_NAMES):
        raise RuntimeError('工作流重启前仍有游戏进程，未开始重新选服')


def workflow_step_label(step: dict, module_objects: dict[str, dict] | None = None) -> str:
    kind = str(step.get("kind") or "")
    if kind == "plugin":
        plugin = str(step.get("plugin") or "")
        return f"插件 · {PLUGIN_LABELS.get(plugin, plugin or '未设置')}"
    if kind == "module":
        action = step.get("action") if isinstance(step.get("action"), dict) else {}
        key = str(action.get("module_key") or action.get("template") or "")
        obj = (module_objects or {}).get(key) if module_objects is not None else registered_module_object(key)
        name = str((obj or {}).get("name") or action.get("module_name") or Path(key.replace("\\", "/")).stem)
        return f"模块 · {name or '未设置'}"
    script = str(step.get("script") or "")
    if not script and isinstance(step.get("action"), dict) and step["action"].get("type"):
        action_kind, detail, _delay = action_summary(step["action"], module_objects=module_objects)
        return f"{action_kind} · {detail}" if detail else action_kind
    return f"脚本 · {Path(script).stem}" if script else "脚本 · 未设置"


def missing_script_rows(workflow: Workflow, start_index: int = 0,
                        segment_end: int | None = None) -> list[int]:
    """1-based rows whose enabled script file is missing (modules/plugins skipped)."""
    rows: list[int] = []
    steps = list(workflow.steps or [])
    for index, step in enumerate(steps):
        if index < max(0, int(start_index)):
            continue
        if segment_end is not None and index > int(segment_end):
            continue
        if not bool(step.get("enabled", True)):
            continue
        if str(step.get("kind") or "script") != "script":
            continue
        raw = str(step.get("script") or "").strip()
        if not raw:
            continue
        try:
            exists = resolve_path(raw).is_file()
        except (OSError, ValueError):
            exists = False
        if not exists:
            rows.append(index + 1)
    return rows


def save_workflow_copy(workflow: Workflow, name: str) -> Path:
    """Save a deep copy of a workflow with fresh step ids."""
    new_name = str(name or "").strip()
    if not new_name:
        raise ValueError("名称不能为空")
    copied = copy.deepcopy(workflow)
    copied.name = new_name
    for step in copied.steps:
        step["step_id"] = ""
    ensure_workflow_step_ids(copied.steps)
    WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    stem = safe_name(new_name, "workflow")
    target = WORKFLOWS_DIR / f"{stem}.json"
    number = 2
    while target.exists():
        target = WORKFLOWS_DIR / f"{stem} ({number}).json"
        number += 1
    return save_workflow(copied, target)


def _wait_active(playback, seconds: float) -> None:
    """Wait in slices while honouring pause/stop and global guards."""
    # 按墙钟算截止时刻：每片固定睡 0.1 秒再加轮询和调度开销，按「剩余秒数
    # 减 0.1」多退少补的话，每片实际要 0.11 秒，等一小时就多出一分多钟。
    deadline = time.monotonic() + max(0.0, float(seconds))
    player = playback.player
    handling_started = 0.0

    def before_handle():
        nonlocal handling_started
        handling_started = time.monotonic()

    def after_handle():
        nonlocal deadline
        # Suspend only for the global action block. Recognition/scheduling
        # overhead still counts against the wall-clock wait, avoiding drift.
        deadline += time.monotonic() - handling_started

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        pause_started = time.monotonic()
        player.wait_while_paused()
        deadline += time.monotonic() - pause_started
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if player.stop_event.is_set():
            raise PlaybackStopped()
        if player.stop_event.wait(min(0.1, remaining)):
            raise PlaybackStopped()
        if player.on_guard_poll is not None:
            player._poll_guards(before_handle=before_handle, after_handle=after_handle)


@contextmanager
def _limit_step_execution(playback, seconds: float, on_repeat_complete):
    """Temporarily extend the existing execution checkpoints for one row."""
    if not seconds:
        yield on_repeat_complete
        return

    player = playback.player
    previous_check = player.on_execution_check

    def active_time():
        with player._pause_lock:
            pause_started = player._pause_started_at
            now = time.perf_counter() if pause_started is None else pause_started
            return now - player._total_pause_seconds

    started = active_time()

    def check_timeout():
        if player.stop_event.is_set():
            raise PlaybackStopped()
        if active_time() - started >= seconds:
            raise WorkflowStepTimedOut()

    def checkpoint():
        if previous_check is not None:
            previous_check()
        # A due interval plugin temporarily owns the shared player.
        if not playback._between_actions_running:
            check_timeout()

    def complete(completed, total):
        # A synchronous final action may return after the deadline without an
        # intervening checkpoint. Do not persist that repeat as successful.
        check_timeout()
        if on_repeat_complete is not None:
            on_repeat_complete(completed, total)

    player.on_execution_check = checkpoint
    try:
        yield complete
    finally:
        player.on_execution_check = previous_check


def _emit(playback, kind: str, **payload) -> None:
    try:
        playback._emit(kind, **payload)
    except Exception:
        pass


def _log(playback, text: str) -> None:
    _emit(playback, "log", text=text)


def _progress(playback, text: str) -> None:
    _emit(playback, "progress", text=text)


def _register_step_globals(guard_service: GuardService | None, script, index: int,
                           enabled: bool) -> str:
    source = f"script:{index}"
    if guard_service is None or not enabled:
        return source
    guard_service.register_actions(script.actions, source=source)
    trigger = script.settings.get("trigger") if isinstance(script.settings, dict) else None
    guard_service.register_trigger(trigger, source=source)
    return source


def _release_step_globals(guard_service: GuardService | None, source: str) -> None:
    if guard_service is not None:
        guard_service.clear_source(source)


def _apply_resolution(playback, style: dict, phase: str, device: str | None = None) -> None:
    """Apply a workflow style, optionally to the device captured before startup."""
    action = dict(style or {})
    if not action:
        return
    action.setdefault("type", "set_resolution")
    _log(playback, f"工作流{phase}：设置 {action.get('name', '')} 分辨率与缩放。")
    if device is not None:
        playback.player._set_display_resolution(device, action, interruptible=False)
    else:
        playback.player._execute_action(action, None, interruptible_display_wait=False)


def _wait_before_replay(player, seconds: float) -> None:
    """Wait in active time without running any guards from the failed pass."""
    deadline = time.perf_counter() - player._total_pause_seconds + seconds
    while True:
        player.wait_while_paused()
        remaining = deadline - (time.perf_counter() - player._total_pause_seconds)
        if remaining <= 0:
            return
        if player.stop_event.wait(min(.1, remaining)):
            raise PlaybackStopped()


class _ForegroundMinimizer:
    """Minimize listed foreground apps while a workflow runs (anti-occlusion)."""

    def __init__(self, playback, names: list[str], interval_ms: int, hwnd: int | None):
        self.playback = playback
        self.names = [str(name) for name in names if str(name).strip()]
        self.interval = max(0.2, int(interval_ms or 3000) / 1000.0)
        self.hwnd = hwnd
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._foreground_lock = threading.Lock()
        self._suspended = False
        # 这两类失败每个间隔都会重试，只在第一次报出来。
        self._warned_error = False
        self._warned_activate = False

    def start(self) -> None:
        if player_no_focus(self.playback.player) or is_private_execution(self.playback.player):
            return
        if not self.names:
            return
        self._thread = threading.Thread(
            target=self._loop, name="MacroFlowForegroundGuard", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def set_suspended(self, suspended: bool) -> None:
        with self._foreground_lock:
            self._suspended = suspended

    def _loop(self) -> None:
        from macroflow.input.foreground_guard import minimize_listed_foreground
        from macroflow.input.wininput import activate_window, is_window_minimized

        player = self.playback.player
        while not self._stop.wait(self.interval):
            if player.stop_event.is_set():
                return
            if bool(getattr(player, "paused", False)):
                continue
            messages = []
            with self._foreground_lock:
                if self._suspended:
                    continue
                try:
                    name = minimize_listed_foreground(self.names, self.hwnd)
                except Exception as exc:
                    # 每 interval 秒重试，连续失败只记录一次。
                    if not self._warned_error:
                        self._warned_error = True
                        messages.append(f"防遮挡：最小化前台窗口失败：{exc}")
                else:
                    self._warned_error = False
                    if name:
                        messages.append(f"防遮挡：已请求最小化 {name} 的前台窗口。")
                        if self.hwnd:
                            try:
                                if not is_window_minimized(self.hwnd):
                                    activate_window(self.hwnd)
                            except Exception as exc:
                                if not self._warned_activate:
                                    self._warned_activate = True
                                    messages.append(f"防遮挡：重新激活目标窗口失败：{exc}")
            for message in messages:
                _log(self.playback, message)


def _adventure_worker_alive(plugin) -> bool:
    return ((plugin.thread is not None and plugin.thread.is_alive())
            or getattr(plugin, 'navigation_active', False) is True)


def adventure_cleanup_blocker(playback, *, retry_cleanup: bool = False,
                              allow_exited_lobby: bool = False) -> str | None:
    """Check the previous Adventure owner without starting another workflow."""
    plugin = getattr(playback, "_adventure_plugin", None)
    if plugin is None:
        return None
    if (allow_exited_lobby and getattr(plugin, 'navigation_active', False) is not True
            and plugin.retired_lobby_exited() is True):
        if retry_cleanup and getattr(plugin, 'cleanup_pending', False) is True:
            plugin.retry_cleanup()
        return None
    if _adventure_worker_alive(plugin):
        return "冒险后台线程尚未退出，请等待旧任务退出后再运行工作流"
    if getattr(plugin, "cleanup_pending", False) is True:
        if retry_cleanup:
            plugin.retry_cleanup()
        return "冒险后台资源尚未释放，请等待旧会话分离后再运行工作流"
    return None


def _check_adventure_worker_stopped(playback, *, restart_action: dict | None = None,
                                   retry_cleanup: bool = False) -> None:
    detail = adventure_cleanup_blocker(playback, retry_cleanup=retry_cleanup)
    if detail:
        if restart_action is not None:
            if playback._defer_workflow_restart(restart_action):
                raise PlaybackStopped()
            if reason := restart_action.get("trigger_reason"):
                detail = f"{reason}；{detail}"
        raise RuntimeError(detail)
    if getattr(playback, "_adventure_plugin", None) is not None:
        playback._adventure_plugin = None


def _wait_for_adventure_attachment(playback) -> None:
    """Fence only the next room connection, after the replayed setup steps ran."""
    stopped = playback.player.stop_event
    if stopped.is_set():
        raise PlaybackStopped()
    detail = adventure_cleanup_blocker(playback, retry_cleanup=True, allow_exited_lobby=True)
    if detail:
        _emit(playback, 'workflow_recovery', detail='工作流已重启，正在确认新大厅接入条件',
              hint='等待旧大厅原生操作结束 · F12 停止')
        _log(playback, '工作流已重启，正在确认新大厅接入条件。')
        deadline = time.monotonic() + _ADVENTURE_HANDOFF_SECONDS
        while detail:
            if stopped.is_set():
                raise PlaybackStopped()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = '旧大厅原生会话仍未释放'
                owner = getattr(playback, '_adventure_plugin', None)
                replay_reason = getattr(owner, 'workflow_restart_reason', None)
                if isinstance(replay_reason, str) and replay_reason:
                    _restart_after_plugin_failure(playback, '冒险后台会话交接', f'{reason}，暂时无法接入新大厅')
                    raise PlaybackStopped()
                raise RuntimeError(f'{reason}，已停止本次工作流交接')
            if stopped.wait(min(.25, remaining)):
                raise PlaybackStopped()
            playback._heartbeat()
            playback.player._poll_guards()
            detail = adventure_cleanup_blocker(playback, retry_cleanup=True, allow_exited_lobby=True)
        _emit(playback, 'workflow_recovery', phase='running', detail='可以接入大厅')
    if stopped.is_set():
        raise PlaybackStopped()
    playback._adventure_plugin = None


@watch_workflow_game(lifecycle_lock=lambda playback: playback._lock,
                     stop_generation=lambda playback: playback.stop_generation)
def run_workflow(
    playback,
    workflow: Workflow,
    *,
    hwnd: int | None = None,
    activate_target: bool = True,
    start_index: int = 0,
    run_start_row: bool = False,
    segment: tuple[int, int] | None = None,
    segment_repeats: int = 1,
    test_mode: bool = False,
    single_step: bool = False,
    workflow_path: Path | None = None,
    include_global_modules: bool = True,
    include_script_globals: bool = True,
    manual_start: bool = True,
    restart_reason: str | None = None,
) -> dict:
    """Run scripts/modules/plugins and return a result understood by PlaybackService."""
    steps = workflow.steps
    if single_step:
        if not 0 <= start_index < len(steps):
            raise ValueError("要执行的工作流步骤不存在")
        segment = (start_index, start_index)
        segment_repeats = 1
        test_mode = True
        timeouts = {start_index: workflow_step_timeout(steps[start_index], start_index + 1)}
    else:
        timeouts = [workflow_step_timeout(step, row) for row, step in enumerate(steps, 1)]
    if restart_reason is None:
        _check_adventure_worker_stopped(playback, retry_cleanup=True)
    previous_state = getattr(playback, '_adventure_run_state', {})
    replayed_attach = (not manual_start and getattr(playback, '_adventure_workflow', None) is workflow
                       and previous_state.get('lobby_attach_replayed'))
    playback._adventure_workflow = workflow
    playback._adventure_run_state = {'lobby_attach_replayed': True} if replayed_attach else {}
    if not steps:
        raise ValueError("工作流没有步骤")
    def make_guard_service():
        if not (include_global_modules or include_script_globals):
            return None
        service = GuardService(
            hwnd_provider=lambda: hwnd,
            screen_provider=lambda: playback.player.execution_screen_rect(hwnd),
            emit=lambda event: playback._emit(**event) if isinstance(event, dict) else None,
        )
        if include_global_modules:
            service.register_workflow(workflow)
        playback.set_guard_poll(
            service.poll,
            lambda value: setattr(service, "paused", bool(value)),
        )
        return service

    guard_service = None

    step_count = len(steps)
    initial_repeats = [step.get('original_repeats', step.get('repeats', 1)) for step in steps]
    initial_hwnd = hwnd
    execution_indices = [index for index, step in enumerate(steps) if step.get('kind') != 'global_module']
    step_numbers = {index: number for number, index in enumerate(execution_indices)}
    start = max(0, min(int(start_index), max(0, step_count - 1)))
    segment_mode = segment is not None
    segment_rounds = max(1, int(segment_repeats)) if segment_mode else 1
    if segment_mode:
        first, last = sorted((max(0, int(segment[0])), max(0, int(segment[1]))))
        end = min(last, step_count - 1)
        first = min(first, end)
    else:
        first, end = start, step_count - 1

    def plan_rows(start_round: int, start_row: int, *, explicit_start: bool = False):
        rounds, last_row = (segment_rounds, end) if segment_mode else (1, step_count - 1)
        for round_index in range(start_round, rounds):
            first_row = start_row if round_index == start_round else first
            for index in range(first_row, last_row + 1):
                yield round_index, index, explicit_start and round_index == start_round and index == start_row

    plan = plan_rows(0, first, explicit_start=run_start_row and not segment_mode)

    restart_index: int | None = None
    restart_action: dict = {}
    played_any = False
    timed_out_rows: set[int] = set()

    def save_remaining(index: int, step: dict, remaining: int) -> None:
        step["repeats"] = remaining
        _emit(playback, "step_changed", index=index, step=copy.deepcopy(step))
        if workflow_path is not None:
            try:
                save_workflow(workflow, workflow_path)
            except OSError as exc:
                _log(playback, f"保存工作流剩余次数失败：{exc}")

    def request_restart(action: dict) -> bool:
        nonlocal restart_index, restart_action
        if single_step or not execution_indices:
            return False
        # 跳转目标是工作流树里的行号，全局模块行也会被选中；它不参与执行，
        # 按行号直接取 steps 下标会落到别的行（含模块行本身就被跳过），所以
        # 取「第 target 个可执行行」并夹在有效范围内。
        target = max(1, int(action.get('restart_workflow_target_row', 1) or 1))
        target_index = execution_indices[min(target, len(execution_indices)) - 1]
        if segment_mode and not action.get('restart_workflow_restore_repeats'):
            segment_indices = [index for index in execution_indices if first <= index <= end]
            if not segment_indices:
                return False
            target_index = max(segment_indices[0], min(target_index, segment_indices[-1]))
        restart_index = target_index
        restart_action = dict(action)
        return True

    playback._restart_impl = request_restart
    minimizer = _ForegroundMinimizer(
        playback, list(workflow.foreground_minimize_processes or []),
        int(workflow.foreground_minimize_interval_ms or 3000), hwnd,
    )
    resolution_applied = False
    end_resolution = workflow.end_resolution
    restore_device = None
    prepare_phase = '重新启动' if restart_reason is not None else '启动'
    failure_scope = '工作流启动'
    round_index = 0
    last_replay = -float('inf')
    recover_terminal = not test_mode
    minimizer_started = False
    replay_reason = restart_reason
    previous_restart_handler = getattr(playback.player, 'on_restart_workflow_request', None)
    try:
        if single_step:
            playback.player.on_restart_workflow_request = request_restart

        def execute_rows() -> None:
            nonlocal round_index, hwnd, played_any, failure_scope, replay_reason
            for round_index, index, selected in plan:
                if playback.player.stop_event.is_set():
                    break
                step = steps[index]
                enabled = bool(step.get("enabled", True))
                if not enabled and not selected:
                    continue
                kind = str(step.get("kind") or "")
                if kind == "global_module":
                    continue
                if (kind == "plugin" and step.get("plugin") == PROCESS_ABSENCE_RESTART
                        and not include_global_modules):
                    continue
                if replay_reason is not None:
                    playback.player.wait_while_paused()
                    if playback.player.stop_event.is_set() or restart_index is not None:
                        break
                    if not test_mode:
                        _emit(playback, 'workflow_restarted', label=workflow.name, detail=replay_reason,
                              occurred_at=int(time.time()))
                    replay_reason = None
                display_index = step_numbers[index]
                failure_scope = f'工作流第 {display_index + 1} 行'
                # 先写行号再发 progress：界面收到「工作流 N/M」时已经能拿到
                # 这一行，不用回头猜。重启后的第一行也走这里。
                setter = getattr(playback, "set_current_workflow_row", None)
                if setter is not None:
                    setter(display_index + 1)
                label = workflow_step_label(step)
                failure_scope += f' · {label}'
                _emit(playback, "workflow_step", row=display_index + 1,
                      total=len(execution_indices), source_index=index, name=label.partition(' · ')[2] or label,
                      text=f"工作流第 {display_index + 1}/{len(execution_indices)} 行 · {label}")
                _progress(playback, f"工作流 {display_index + 1}/{len(execution_indices)} · {label}")
                try:
                    before_ms = 0 if kind == "plugin" else step.get("before_ms", 0)
                    before_seconds = max(0, int(before_ms or 0)) / 1000.0
                    _wait_active(playback, before_seconds)
                except GuardJumpRequest as request:
                    if request.jump_action_id != NEXT_WORKFLOW_STEP_TARGET_ID:
                        raise
                    continue
                except PlaybackStopped:
                    if restart_index is None or playback.player.stop_event.is_set():
                        raise
                    break
                if playback.player.stop_event.is_set():
                    break
                unlimited = bool(step.get("unlimited", False))
                try:
                    planned = int(step.get("repeats", 1))
                except (TypeError, ValueError):
                    planned = 1
                exhausted = not unlimited and planned <= 0
                run_once = selected and (not enabled or exhausted)
                if exhausted and not segment_mode and not run_once:
                    _log(playback, f"跳过第 {display_index + 1} 行：执行次数已用完。")
                    continue
                # 分段执行时计划本身就带了圈数（同一行在 plan 里出现 segment_rounds
                # 次），这里只能跑 1 圈，不能再拿行上的 repeats 乘一遍，否则那一圈
                # 会按旧次数跑完后再被下面的剩余次数逻辑清零。
                counted = not (run_once or unlimited or segment_mode or test_mode)
                repeats = max(1, planned) if counted else 1
                on_repeat_complete = None
                if counted:
                    def on_repeat_complete(completed, _total, row=index, current_step=step, initial=planned):
                        save_remaining(row, current_step, max(0, initial - completed))
                interval = max(0, int(step.get("repeat_interval_ms", DEFAULT_WORKFLOW_REPEAT_INTERVAL_MS) or 0))
                if kind == "plugin":
                    rift = step.get("plugin") == "ssjj_rift"
                    if rift:
                        minimizer.set_suspended(True)
                    try:
                        if rift and playback.player.stop_event.is_set():
                            break
                        completed = _run_plugin_step(
                            playback, step, guard_service if include_global_modules else None,
                            display_index, recover_terminal,
                        ) is not False
                    except PlaybackStopped:
                        if restart_index is None or playback.player.stop_event.is_set():
                            raise
                        break
                    finally:
                        if rift:
                            minimizer.set_suspended(False)
                    played_any = played_any or completed
                    if completed and counted and restart_index is None and not playback.player.stop_event.is_set():
                        save_remaining(index, step, planned - 1)
                else:
                    seconds = timeouts[index]
                    try:
                        with _limit_step_execution(playback, seconds, on_repeat_complete) as complete:
                            if kind == "module":
                                # 模块缺失时不要把整轮记成执行过。
                                played_this_step = _run_module_step(
                                    playback, step, hwnd, interval, repeats, complete,
                                )
                            else:
                                played_this_step = _run_script_step(
                                    playback, step, hwnd, activate_target, interval, repeats,
                                    guard_service, display_index, include_script_globals, complete,
                                )
                    except WorkflowStepTimedOut:
                        if playback.player.stop_event.is_set():
                            break
                        timed_out_rows.add(display_index + 1)
                        _log(playback, f"{failure_scope}：达到 {seconds:g} 秒时限，跳过剩余次数。")
                    else:
                        played_any = played_this_step or played_any
                # 「重新绑定目标窗口」只改播放器里的运行时目标；后续步骤仍带着
                # 开跑时的 hwnd，不接回来等于没重新绑定。每次 play() 入口都会把
                # rebound_target_hwnd 清成 None，所以这里读到的只可能是这一步刚
                # 绑定的窗口。旧执行器也是这么接的。
                rebound_hwnd = getattr(playback.player, "rebound_target_hwnd", None)
                if isinstance(rebound_hwnd, int) and rebound_hwnd:
                    hwnd = rebound_hwnd
                if restart_index is not None or playback.player.stop_event.is_set():
                    break
                # Repeats are driven by MacroPlayer for script/module steps, so
                # the inter-arrival interval is already inside play().

        while not playback.player.stop_event.is_set():
            runtime_failure = False
            try:
                if prepare_phase:
                    failure_scope = f'工作流{prepare_phase}'
                    if prepare_phase == '重新启动':
                        _prepare_workflow_replay(playback, test_mode=test_mode)
                    if playback.player.stop_event.is_set():
                        break
                    # 开始分辨率已统一到「设置 → 分辨率样式 → 执行前切换到」，
                    # 由各客户端在开跑前套用；这里只负责结束恢复。
                    guard_service = make_guard_service()
                    if not minimizer_started:
                        minimizer.start()
                        minimizer_started = True
                    prepare_phase = ''
                execute_rows()
            except PlaybackStopped:
                if restart_index is None or playback.player.stop_event.is_set():
                    raise
            except (GuardJumpRequest, AdvanceToNextWorkflowStep,
                    EndCurrentScriptRequest, EndCurrentScriptRepeatRequest, JumpToCurrentScriptLastAction):
                raise
            except NoFocusError as exc:
                raise NoFocusError(f'{failure_scope}：{exc}') from exc
            except Exception as exc:
                if test_mode:
                    raise
                if playback.player.stop_event.is_set():
                    break
                reason = f'{type(exc).__name__}：{exc}' if str(exc) else type(exc).__name__
                if not request_restart(_workflow_replay_action(failure_scope, reason)):
                    raise
                _record_recoverable_failure(playback, exc)
                runtime_failure = True

            if restart_index is None or playback.player.stop_event.is_set():
                break
            _log(playback, special_action_log('重新执行工作流', restart_action,
                                             f'从第 {step_numbers[restart_index] + 1} 行开始'))
            if restart_action.get('restart_workflow_restore_repeats'):
                reset_game_watch()
                if restart_action.get('plugin_failure_replay'):
                    now = time.perf_counter()
                    delay = (_WORKFLOW_REPLAY_INTERVAL if runtime_failure else
                             max(0.0, _WORKFLOW_REPLAY_INTERVAL - (now - last_replay)))
                    try:
                        attach_relaunch = restart_action.get('adventure_attach_relaunch')
                        if attach_relaunch:
                            delay = _ADVENTURE_ATTACH_REPLAY_INTERVAL
                        _wait_before_replay(playback.player, delay)
                        if attach_relaunch and not test_mode and not playback.player.stop_event.is_set():
                            relaunch = getattr(playback, 'on_adventure_attach_relaunch', None)
                            if relaunch is not None:
                                relaunch(workflow, restart_action['trigger_reason'])
                                playback.player.wait_while_paused()
                    except PlaybackStopped:
                        if not playback.player.stop_event.is_set():
                            raise
                        break
                    last_replay = time.perf_counter()
                    if playback.player.stop_event.is_set():
                        break
                for index, step in enumerate(steps):
                    if step.get('repeats', 1) != initial_repeats[index]:
                        step['repeats'] = initial_repeats[index]
                        _emit(playback, 'step_changed', index=index, step=copy.deepcopy(step))
                if workflow_path is not None:
                    try:
                        save_workflow(workflow, workflow_path)
                    except OSError as exc:
                        _log(playback, f'保存工作流剩余次数失败：{exc}')
                hwnd = initial_hwnd
                minimizer.hwnd = hwnd
                restart_index = execution_indices[0]
                segment_mode = False
                prepare_phase = '重新启动'
                if guard_service is not None:
                    guard_service.clear()
                    guard_service = None
                playback.set_guard_poll(None)
            elif guard_service is not None:
                guards = getattr(guard_service, "guards", ())
                if not isinstance(guards, (list, tuple, set)):
                    guards = ()
                for guard in list(guards):
                    if guard.source != 'workflow':
                        guard_service.clear_keys([guard.key])
                    else:
                        guard.match_since = None
                        guard.match_data = None
                        guard.missing_since = None
                        guard.hold_state.clear()
            # 当前轮从目标行续跑，后续轮仍从片段开头执行。
            plan = plan_rows(round_index if segment_mode else 0, restart_index)
            prepare_phase = '重新启动'
            replay_reason = workflow_restart_reason(restart_action)
            restart_index = None
            restart_action = {}
    finally:
        minimizer.stop()
        playback.set_guard_poll(None)
        # 暂停标记跟着这一轮的守卫一起清：守卫撤了以后没人会替它复位，留着
        # 真值的 paused 会让下一轮的边界插件唤醒一直以为「暂停中」。
        if guard_service is not None:
            guard_service.paused = False
        playback._restart_impl = None
        if single_step:
            playback.player.on_restart_workflow_request = previous_restart_handler
        if guard_service is not None:
            guard_service.clear()
        if (resolution_applied or restore_device is not None) and isinstance(end_resolution, dict) and end_resolution:
            try:
                _apply_resolution(playback, end_resolution, "结束恢复", restore_device)
            except Exception as exc:
                _log(playback, f"工作流结束后恢复分辨率/缩放失败：{exc}")
    if playback.player.stop_event.is_set():
        return {"ok": False, "detail": "工作流已停止"}
    if timed_out_rows:
        rows = "、".join(str(row) for row in sorted(timed_out_rows))
        return {"ok": False, "detail": f"工作流执行结束，第 {rows} 行超时。"}
    if not played_any:
        return {"ok": False, "detail": "没有可执行的工作流步骤"}
    return {"ok": True, "detail": "工作流执行完成"}


def _run_script_step(playback, step: dict, hwnd: int | None, activate_target: bool,
                     interval: int, repeats: int, guard_service: GuardService | None,
                     index: int, include_script_globals: bool, on_repeat_complete=None) -> bool:
    source = ""
    try:
        raw = str(step.get("script") or "").strip()
        if raw:
            path = resolve_path(raw)
            if not path.is_file():
                _log(playback, f"第 {index + 1} 行脚本不存在，已跳过：{raw}")
                return False
            script = load_script(path)
            entry_action = None
            if "entry_room" in step:
                from macroflow.execution.ssjj_challenge_actions import CREATE_AND_JOIN_ROOM, room_action_error

                entry = step["entry_room"]
                if not isinstance(entry, dict):
                    raise ValueError("冒险进房设置须包含关卡和难度。")
                entry_action = {
                    "type": CREATE_AND_JOIN_ROOM, "channel": "adventure",
                    "mode": entry.get("mode"), "difficulty": entry.get("difficulty"),
                    "room_password": entry.get("room_password", ""), "action_id": new_action_id(),
                }
                error = room_action_error(entry_action)
                if error:
                    raise ValueError(f"冒险进房设置无效：{error}")
            source = _register_step_globals(guard_service, script, index, include_script_globals)
            if entry_action is not None:
                script.actions.insert(0, copy.deepcopy(entry_action))
            from .live_script import LiveScriptActions

            def changed(updated):
                if include_script_globals and guard_service is not None:
                    _release_step_globals(guard_service, source)
                    _register_step_globals(guard_service, updated, index, True)
                if entry_action is not None:
                    updated.actions.insert(0, copy.deepcopy(entry_action))

            refresh_actions = LiveScriptActions(path, changed=changed,
                                               log=lambda text: _log(playback, text))
            _log(playback, f"工作流第 {index + 1} 行：执行脚本「{script.name}」× {repeats}。")
            repeat_start = str(step.get("repeat_start_action_id") or "").strip() or None
            if repeat_start and not any(
                    str(action.get("action_id") or "") == repeat_start
                    for action in script.actions):
                _log(playback, f"第 {index + 1} 行脚本里没有指定的重复起始行，已从第 1 行开始。")
                repeat_start = None
            activation_hwnd = None
            activation_prepared = False
            activation_prepared_at = None
            activation_process_name = ""
            interval_ms = 0
            try:
                from .activation import activation_settings, prepare_activation, resolve_activation_hwnd
                enabled, signature, interval_ms = activation_settings(script.settings)
                activation_process_name = (signature or {}).get("process_name", "")
                if enabled and not player_no_focus(playback.player) and not is_private_execution(playback.player, hwnd):
                    activation_hwnd = resolve_activation_hwnd(script.settings)
                    activation_prepared, notice = prepare_activation(activation_hwnd, activation_process_name)
                    activation_prepared_at = time.perf_counter() if activation_prepared else None
                    if notice:
                        _log(playback, notice)
            except RuntimeError as exc:
                _log(playback, f"{exc}已跳过前置窗口，继续执行工作流。")
                activation_hwnd = None
            playback.player.play(
                script.actions, repeats=repeats, hwnd=hwnd,
                repeat_interval_ms=interval,
                source_screen=dict(script.settings.get("recorded_screen", {})) or None,
                script_name=script.name,
                activate_target=activate_target,
                workflow_context=True,
                repeat_start_action_id=repeat_start,
                activation_hwnd=activation_hwnd,
                activation_prepared=activation_prepared,
                activation_interval_ms=interval_ms,
                activation_prepared_at=activation_prepared_at,
                activation_process_name=activation_process_name,
                refresh_actions=refresh_actions,
                on_repeat_complete=on_repeat_complete,
                mojin_restart_on_respawn=script.settings.get('mojin_restart_on_respawn') is True,
            )
        else:
            # Workflow rows with only an action payload still execute as a
            # one-row script rather than being silently skipped.
            action = step.get("action")
            if isinstance(action, dict) and action.get("type"):
                playback.player.play([copy.deepcopy(action)], repeats=repeats, hwnd=hwnd,
                                     repeat_interval_ms=interval,
                                     script_name="工作流动作",
                                     activate_target=activate_target,
                                     workflow_context=True,
                                     on_repeat_complete=on_repeat_complete)
                return True
            _log(playback, f"第 {index + 1} 行没有脚本或动作，已跳过。")
            return False
        return True
    finally:
        _release_step_globals(guard_service, source)


def _run_module_step(playback, step: dict, hwnd: int | None, interval: int, repeats: int,
                     on_repeat_complete=None) -> bool:
    action = step.get("action") if isinstance(step.get("action"), dict) else {}
    action = copy.deepcopy(action)
    action.setdefault("type", "image_match")
    action.setdefault("module_key", step.get("script", ""))
    if not action.get("module_key") and action.get("template"):
        action["module_key"] = action["template"]
    # 工作流行自己带着模块快照，模块从库里删掉之后照样能跑：识别只会一直
    # 失败，翻倍重试拖到超时，日志里看不出真正原因。这里查一次注册表，
    # 缺了就跳过这一行并说明（旧 Tk 执行器同样先查注册表）。
    key = str(action.get("module_key") or "").strip()
    if key and registered_module_object(key) is None:
        _log(playback, f"模块「{Path(key.replace(chr(92), '/')).stem}」已不在模块库中，已跳过该行。")
        return False
    playback.player.play(
        [action], repeats=repeats, hwnd=hwnd, repeat_interval_ms=interval,
        script_name="工作流模块", activate_target=bool(hwnd), workflow_context=True,
        on_repeat_complete=on_repeat_complete,
    )
    return True


def _run_plugin_step(playback, step: dict, guard_service: GuardService | None, index: int,
                     recover_terminal: bool = False) -> bool | None:
    plugin = step.get('plugin', '')
    try:
        return _dispatch_plugin_step(playback, step, guard_service, index, recover_terminal=recover_terminal)
    except (GuardJumpRequest, EndCurrentScriptRequest, EndCurrentScriptRepeatRequest, AdvanceToNextWorkflowStep,
            JumpToCurrentScriptLastAction):
        _log(playback, '全局检测要求结束当前插件步骤，继续工作流下一项。')
        return True
    except GameRuntimeFailure as exc:
        _restart_after_plugin_failure(playback, PLUGIN_LABELS.get(plugin, plugin), str(exc), failure=exc)


def _workflow_replay_action(label, reason) -> dict:
    return {
        'type': 'restart_workflow', 'restart_workflow_target_row': 1,
        'restart_workflow_restore_repeats': True,
        'trigger_module': label, 'trigger_reason': reason,
        'plugin_failure_replay': True,
    }


def _record_recoverable_failure(playback, exc) -> None:
    record = getattr(playback, 'record_recoverable_failure', None)
    if record is not None:
        record(exc)


def _restart_after_plugin_failure(playback, label, reason, *, adventure_attach_relaunch=False, failure=None) -> None:
    if playback.player.stop_event.is_set():
        return
    action = _workflow_replay_action(label, reason)
    if adventure_attach_relaunch:
        action['adventure_attach_relaunch'] = True
    if playback._request_restart(action):
        if failure is not None:
            _record_recoverable_failure(playback, failure)
        raise PlaybackStopped()
    raise RuntimeError(f'{reason}；无法重新执行工作流')


def _dispatch_plugin_step(playback, step: dict, guard_service: GuardService | None, index: int, *,
                          recover_terminal: bool = False) -> bool | None:
    plugin = str(step.get("plugin") or "")
    config = get_plugin_settings(plugin)
    native_background = player_no_focus(playback.player) and not player_private_desktop(playback.player)
    stopped = lambda: playback.player.stop_event.is_set()
    def paused_seconds():
        return playback.player._pause_clock_snapshot()[1] + playback.player._guard_handling_seconds

    def wait(seconds: float) -> bool:
        try:
            if seconds <= 0:
                playback.player.wait_while_paused()
                if stopped():
                    return False
                playback.player._poll_guards()
            _wait_active(playback, seconds)
            return not stopped()
        except PlaybackStopped:
            return False

    def progress(message: str, *, detail: bool = False, log: bool = True,
                 hud_text: str | None = None) -> None:
        text = f"插件[{PLUGIN_LABELS.get(plugin, plugin)}]：{message}"
        if detail:
            _emit(playback, "trace", text=text, module_detail=True)
        else:
            _emit(playback, "progress", text=text, hud_text=hud_text or message)
            if log:
                _log(playback, text)

    if plugin == "game_server":
        from macroflow.execution.game_server import enter_game_server
        enter_game_server(config.get("server_id", 1), stopped=stopped, wait=wait,
                          progress=progress, existing_client_only=step.get("existing_client_only") is True,
                          paused_seconds=paused_seconds, background=native_background)
        return
    if plugin in BACKGROUND_GAME_PLUGINS:
        with background_game_guard_scope() as guard_context:
            return run_background_game_action(
                plugin, stopped=stopped, wait=wait, progress=progress,
                paused_seconds=paused_seconds,
                runtime_options=lambda: get_plugin_settings(plugin),
                workflow_context=True, guard_context=guard_context, background=native_background,
                **plugin_wait_options(config),
            )
    if plugin == PROCESS_ABSENCE_RESTART:
        if guard_service is None:
            raise RuntimeError("进程缺失重启插件需要启用工作流全局检测")
        guard = process_absence_guard_config(config)
        guard_service.register_module(
            f"plugin:{step.get('step_id') or index}", guard,
            source=f"plugin:{index}", interval_ms=500,
        )
        progress("已登记进程缺失重启守卫。")
        return
    if plugin == "adventure_rooms":
        _run_adventure_rooms(playback, config, progress, recover_terminal=recover_terminal,
                            background=native_background)
        return
    if plugin == 'ssjj_rift':
        _run_rift_rooms(playback, progress, recover_terminal=recover_terminal)
        return
    raise RuntimeError(f"未知工作流插件：{plugin or '未设置'}")


def _run_adventure_rooms(playback, config: dict, progress, *, recover_terminal: bool = False,
                         background: bool = True) -> None:
    """Run the adventure room plugin until the workflow stops or it fails."""
    from types import SimpleNamespace

    from macroflow.execution.adventure_plugin import AdventureRoomPlugin, current_adventure_config
    from macroflow.execution.workspace_instance import current_workspace

    _wait_for_adventure_attachment(playback)
    config = current_adventure_config()
    chapters = []
    for raw in config.get("chapters") or []:
        try:
            chapters.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not chapters:
        raise RuntimeError("冒险自动进房至少需要勾选一个章节")
    # The companion already owns the desktop for the lobby and its normal child process.
    private_desktop = config.get('private_desktop', False) if current_workspace() is None else False
    plugin = AdventureRoomPlugin(SimpleNamespace(), paused=lambda: playback.paused,
                                 on_message=progress,
                                 on_stop_request=getattr(playback, 'stop', None),
                                 run_state=getattr(playback, '_adventure_run_state', None))
    plugin.start(
        chapters=chapters,
        chapter_sort=config.get('chapter_sort', 'desc'),
        stay_minutes=config.get("stay_minutes", 7),
        min_peer_level=config.get("min_peer_level", 60),
        peer_level_enabled=config.get('peer_level_enabled', True),
        peer_vip_enabled=config.get('peer_vip_enabled', True),
        min_peer_vip=config.get('min_peer_vip', 7),
        difficulty_ids=config.get('difficulty_ids'),
        room_only=True, auto_restart=False,
        stall_seconds=config['stall_seconds'], server_id=config['server_id'],
        private_desktop=private_desktop,
        hide_after_battle=background, background_execution=background,
    )
    _run_room_plugin(playback, plugin, progress, label=PLUGIN_LABELS['adventure_rooms'], activity='冒险挂机',
                     recover_terminal=recover_terminal)


def _run_rift_rooms(playback, progress, *, recover_terminal: bool = False) -> None:
    from types import SimpleNamespace

    from macroflow.core.storage import load_app_settings
    from macroflow.execution.ssjj_private_rift_plugin import PrivateRiftRoomPlugin
    from macroflow.execution.ssjj_rift_catalog import rift_run_selection
    from macroflow.execution.workspace_instance import current_workspace

    if current_workspace() is not None:
        raise NoFocusError('次元裂隙需要另建战斗桌面，当前工作流限定在所选私有桌面。')
    _wait_for_adventure_attachment(playback)
    difficulty_ids, chapter_minutes = rift_run_selection(load_app_settings().get('ssjj_rift'))
    plugin = PrivateRiftRoomPlugin(SimpleNamespace(), paused=lambda: playback.paused, on_message=progress,
                                   workflow_owned=True, on_stop_request=getattr(playback, 'stop', None))
    plugin.workflow_starting = True
    playback._adventure_plugin = plugin
    started = False
    try:
        if playback.player.stop_event.is_set():
            raise PlaybackStopped()
        plugin.start_rift(difficulty_ids, chapter_minutes=chapter_minutes)
        started = True
    finally:
        plugin.workflow_starting = False
        if not started and playback._adventure_plugin is plugin and not plugin.owns_game_resources:
            playback._adventure_plugin = None
    _run_room_plugin(playback, plugin, progress, label=PLUGIN_LABELS['ssjj_rift'], activity=PLUGIN_LABELS['ssjj_rift'],
                     recover_terminal=recover_terminal)


@background_game_guard_scope()
def _run_room_plugin(playback, plugin, progress, *, label, activity, recover_terminal: bool = False) -> None:
    player = playback.player
    current_background_guard().bind(
        getattr(plugin, 'recovery', None), player.stop_event,
        foreground=not getattr(plugin, 'background_execution', True))
    playback._adventure_plugin = plugin
    watch = active_game_watch.get()
    room_check = None
    if (label == PLUGIN_LABELS['adventure_rooms'] and getattr(plugin, 'private_desktop', False) is True
            and watch is not None and player.on_execution_check == watch.checkpoint):
        # The setup rows can close the old lobby while its private launch stays fenced.
        # Route confirmed network loss internally so the UI does not wait before setup.
        def room_check():
            watch.checkpoint(room_restart=playback._request_restart)

        player.on_execution_check = room_check
    previous = None
    battle_return_recovery = None
    restart_reason = ""
    failed = False
    network_replay = False
    reported_guard_failures = set()
    guard_active = False
    original_pause_source = getattr(plugin, 'pause_source', None)
    plugin.pause_source = lambda: guard_active or (bool(original_pause_source())
                                                  if original_pause_source is not None else playback.paused)

    def handle_global(hit):
        nonlocal guard_active
        # Private startup can begin during recognition. Do not run shared-screen
        # actions against the desktop that the room launcher has just claimed.
        if (label == PLUGIN_LABELS['adventure_rooms']
                and getattr(plugin, 'private_startup_pending', False) is True):
            if callable(hit.get('_plugin_complete')):
                hit['_plugin_complete'](False)
            return False
        was_paused = getattr(plugin, 'paused', False) is True
        guard_active = True
        plugin.set_paused(True)
        try:
            player.handle_guard_hit(hit)
        except NoFocusError as exc:
            if label != PLUGIN_LABELS['adventure_rooms'] or not player_no_focus(player):
                raise
            failure = str(hit.get('log_subject') or '全局模块'), str(exc)
            if failure not in reported_guard_failures:
                progress(f'全局模块「{failure[0]}」已跳过本次处理，冒险自动进房继续运行。{failure[1]}')
                reported_guard_failures.add(failure)
        finally:
            guard_active = False
            plugin.set_paused(was_paused or playback.paused)

    try:
        while not player.stop_event.is_set():
            player.wait_while_paused()
            if player.stop_event.is_set():
                return
            playback._heartbeat()
            startup_pending = (label == PLUGIN_LABELS['adventure_rooms']
                               and getattr(plugin, 'private_startup_pending', False) is True)
            if not startup_pending:
                try:
                    if player._poll_guards(handle_hit=handle_global):
                        # A guard can replace the displayed action with its own click.
                        # Re-publish the plugin state even if that state did not change.
                        previous = None
                except GuardJumpRequest as request:
                    # A room plugin has no active script row to jump within.
                    target = (
                        NEXT_WORKFLOW_STEP_TARGET_ID
                        if request.jump_action_id == NEXT_WORKFLOW_STEP_TARGET_ID
                        else f"第 {int(request.jump_row)} 行"
                    )
                    progress(f"全局检测要求跳转到{target}，{activity}步骤结束，继续工作流下一项。")
                    break
                except (EndCurrentScriptRequest, EndCurrentScriptRepeatRequest):
                    progress(f"全局检测要求结束当前脚本，{activity}步骤结束，继续工作流下一项。")
                    break
            try:
                state = plugin.snapshot()
            except PlaybackStopped:
                raise
            except Exception as exc:
                detail = str(exc).strip() or type(exc).__name__
                state = {'running': False, 'error': f'读取{label}状态失败（{detail}）'}
            if player.stop_event.is_set():
                return
            if failure := state.get('workflow_terminal_failure'):
                if not recover_terminal:
                    raise RuntimeError(failure)
                restart_reason = str(failure)
                break
            reason = state.get('workflow_restart_reason')
            if isinstance(reason, str) and reason:
                restart_reason = reason
                break
            if state.get('running') and plugin.thread is not None and not plugin.thread.is_alive():
                state['running'] = False
                state['error'] = state.get('error') or f'{label}后台线程已退出'
            if not state.get("running"):
                status = state.get('status')
                restart_reason = str(state.get('error') or (status if status and status != '已停止'
                                     else state.get('navigation_status') or f'{label}后台任务意外退出'))
                break
            status = state.get('status', '')
            if state.get('recovering_battle_return') is True:
                if status != battle_return_recovery:
                    _emit(playback, 'workflow_recovery', detail=status,
                          hint='等待战斗端退出，再继续本步骤。')
                battle_return_recovery = status
            elif battle_return_recovery is not None:
                _emit(playback, 'workflow_recovery', phase='running', detail=status)
                battle_return_recovery = None
            count = int(state.get('room_count') or 0)
            if (status, count) != previous:
                message = f"{activity} · 已加载 {count} 个房间 · {status} · F12 停止工作流"
                progress(message, log=previous is None or status != previous[0],
                         hud_text=status or f"已加载 {count} 个房间")
                previous = status, count
            player.stop_event.wait(0.2)
    except GameNetworkReplayRequested as exc:
        plugin.workflow_restart_reason = exc.reason
        network_replay = failed = True
        raise
    except Exception:
        failed = True
        raise
    finally:
        plugin.pause_source = original_pause_source
        if room_check is not None and player.on_execution_check is room_check:
            player.on_execution_check = watch.checkpoint
        replay_before_cleanup = bool(restart_reason) or network_replay and room_check is not None
        try:
            try:
                if network_replay or restart_reason and not player.stop_event.is_set():
                    if restart_reason:
                        plugin.workflow_restart_reason = restart_reason
                    plugin.stop_without_return(abandon=True)
                elif player.stop_event.is_set() and not plugin.closed.is_set():
                    plugin.stop()
            finally:
                if replay_before_cleanup and not player.stop_event.is_set():
                    plugin.close(wait=False)
                else:
                    plugin.close()
        except Exception as exc:
            detail = f"冒险后台收尾失败：{exc}"
            can_recover = restart_reason and (plugin.closed.is_set() or adventure_cleanup_blocker(playback))
            if not failed and not player.stop_event.is_set() and not can_recover:
                raise RuntimeError(f"{restart_reason}；{detail}" if restart_reason else detail) from exc
            progress(detail)
        finally:
            if replay_before_cleanup and not player.stop_event.is_set() and adventure_cleanup_blocker(playback):
                progress('旧冒险会话正在后台收尾，工作流立即从第 1 步重跑。')
            elif _adventure_worker_alive(plugin):
                progress("冒险后台线程尚未退出，后续工作流须等待旧任务退出。")
            elif getattr(plugin, "cleanup_pending", False) is True:
                progress("冒险后台资源尚未释放，后续工作流须等待旧会话分离。")
            else:
                playback._adventure_plugin = None
    if restart_reason:
        _restart_after_plugin_failure(
            playback, label, restart_reason,
            adventure_attach_relaunch=getattr(plugin, 'workflow_lobby_attach_relaunch', False) is True,
        )
    elif not player.stop_event.is_set():
        _check_adventure_worker_stopped(playback)
