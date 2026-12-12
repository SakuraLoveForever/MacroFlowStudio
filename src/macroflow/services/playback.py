"""Threaded playback service around the existing MacroPlayer.

The service owns exactly one worker and one player.  UI code receives plain
event dictionaries from a worker thread and is responsible for marshalling
them to its own event loop.  No window toolkit is imported here.
"""
from __future__ import annotations

from contextlib import AbstractContextManager, ExitStack, nullcontext, suppress
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from macroflow.core.models import MacroScript
from macroflow.core.run_diagnostics import PlaybackDiagnostics
from macroflow.execution.player import MacroPlayer, PlaybackStopped
from macroflow.execution.background_policy import (
    NoFocusError, game_input_requires_background, player_no_focus, player_private_desktop,
)
from macroflow.execution.private_execution import is_private_execution, private_execution_scope
from macroflow.execution.workspace_instance import current_workspace, execution_workspace
from .actions import ACTION_SPECS

EventCallback = Callable[[dict[str, Any]], None]
OverlayCallback = Callable[..., None]
EXECUTION_DISPLAY = 'auto'


class PlaybackService:
    def __init__(self, on_event: EventCallback | None = None,
                 on_overlay: OverlayCallback | None = None):
        self.on_event = on_event
        self.on_overlay = on_overlay
        self._lock = threading.RLock()
        self._stop_generation = 0
        self._thread: threading.Thread | None = None
        self._finished = threading.Event()
        self._finished.set()
        self._label = ""
        self.workflow_id: int | None = None
        self.workflow_run: int | None = None
        self._run_serial = 0
        self._last_error = ""
        self._diagnostics: PlaybackDiagnostics | None = None
        self.last_no_focus_blocked = False
        # 这一类事件处理失败过就不再重投（见 _emit）。
        self._emit_errors: set[str] = set()
        self._last_ok: bool | None = None
        self._guard_service = None
        self._script_scope_enter: Callable[..., Any] | None = None
        self._script_scope_exit: Callable[..., Any] | None = None
        self._script_guard_service = None
        self._script_trigger: dict | None = None
        self._between_actions_impl: Callable[[], None] | None = None
        self._scheduled_sweep_impl: Callable[[], None] | None = None
        self._between_actions_running = False
        # 暂停 / 恢复时通知外部计时器（定时插件的倒计时跟着冻住再接着走）。
        self.on_paused: Callable[[], None] | None = None
        self.on_resumed: Callable[[], None] | None = None
        self.on_workflow_restart: Callable[[], None] | None = None
        self.on_adventure_attach_relaunch: Callable[[Any, str], None] | None = None
        # 一次 start_script 里连跑多遍（重复次数 / 分段圈数）时，只有最后一遍
        # 结束才算这一轮结束：中间几遍也要发 finished，插件不能靠它撤掉。
        self._round_runs = 0
        self._round_run = 0
        self.focus_enabled = False
        self._focus_guard = None
        # 本轮正在执行的工作流行（1 基，0 = 没有）。界面靠它高亮当前行；
        # 行在执行前先写进来，progress 事件发出去时界面就能选到正确的行。
        self._current_workflow_row = 0
        # 这一轮是否由自己拿到输入锁；暂停中按 F12 会由别的路径先收走锁，
        # 这时自己的收尾不能再解一次。
        self._focus_lock_taken = False
        self._focus_prepare: Callable[[], None] | None = None
        self._focus_before_input: Callable[[Any], None] | None = None
        self._focus_entered = False
        self._private_desktop_provider: Callable[[], Any] | None = None
        self._owned_private_desktop = None
        self.player = self._make_player()
        # 默认就挂上：定时插件的唤醒只看 _scheduled_sweep_impl 有没有注册。
        self.set_between_actions(self._noop)

    def _make_player(self) -> MacroPlayer:
        player = MacroPlayer(
            execution_display=EXECUTION_DISPLAY,
            on_status=lambda text: self._emit("status", text=text),
            on_notice=lambda text, duration_ms=4500: self._emit(
                "notice", text=text, title="MacroFlow", duration_ms=duration_ms,
            ),
            on_log=lambda text: self._emit("log", text=text),
            on_trace_line=lambda text, module_detail=False: self._emit(
                "trace", text=text, module_detail=bool(module_detail),
            ),
            on_trace=lambda event: self._emit("action_trace", **dict(event)),
            on_restart_workflow_request=self._request_restart,
            on_target_window_request=self._target_window,
            on_guard_poll=self._poll_guards,
            on_heartbeat=self._heartbeat,
            on_script_scope_enter=lambda actions, origin_row=0, last_row=None: (
                self._enter_script_scope(actions, origin_row, last_row)
            ),
            on_script_scope_exit=lambda keys: self._exit_script_scope(keys),
            on_overlay=lambda *args, **kwargs: self._overlay(*args, **kwargs),
        )
        player.on_action_start = lambda event: self._emit("action_started", **dict(event))
        return player

    def set_between_actions(self,
                            callback: Callable[[], None] | None) -> None:
        """Register the between-actions pause (scheduled plugins run through it).

        A script-global guard poll would run the plugin's whole action block in
        place, and the block answers global guards itself, so one recursion
        level per action adds up. Pausing the runner keeps it on its own thread
        while it still holds the player, which is what keeps it exclusive.
        """
        self._scheduled_sweep_impl = callback
        # 钩子常挂，由 _between_actions 自己判断有没有要唤醒的插件：暂停回来的
        # 那一行虽然要让出播放器，插件到点仍得跑。
        self.player.on_between_actions = self._between_actions

    def _between_actions(self) -> None:
        if is_private_execution(self.player):
            return
        if self._between_actions_running or self._scheduled_sweep_impl is None:
            return
        # 插件在宿主线程内联执行，暂停时不认领新动作。
        if self.paused:
            return
        self._between_actions_running = True
        try:
            self._scheduled_sweep()
        finally:
            self._between_actions_running = False

    @staticmethod
    def _noop() -> None:
        pass

    def set_scheduled_sweep(self, callback: Callable[[], None] | None) -> None:
        """Register the callback that lets a due scheduled plugin run."""
        self._scheduled_sweep_impl = callback

    def set_heartbeat(self, callback: Callable[[], None] | None) -> None:
        """Attach the stage-aware recovery heartbeat (called on the worker thread)."""
        self._heartbeat_impl = callback

    def _heartbeat(self) -> None:
        callback = getattr(self, "_heartbeat_impl", None)
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def _overlay(self, x, y, width, height, label=None, key=None):
        if self.on_overlay is not None:
            try:
                self.on_overlay(x, y, width, height, label=label, key=key)
            except Exception:
                pass

    def set_guard_poll(self, callback: Callable[[], dict | None] | None,
                       paused: Callable[[bool], None] | None = None) -> None:
        self._guard_poll_impl = callback
        self._guard_paused_impl = paused if callback is not None else None
        self.player.on_guard_poll = self._poll_guards if callback is not None else None

    def _notify_pause(self, paused: bool) -> None:
        """通知外部计时器（定时插件的倒计时）暂停/恢复。

        pause() 和 resume() 各自只发一次；重复发（连按 F8）不能盖掉
        定时插件已经冻结/已补偿的状态，所以通知方自己判是否真的变了。
        """
        callback = self.on_resumed if not paused else self.on_paused
        if callback is None:
            return
        try:
            callback()
        except Exception:
            pass

    def _guard_paused(self, value: bool) -> None:
        callback = getattr(self, "_guard_paused_impl", None)
        if callback is not None:
            try:
                callback(value)
            except Exception:
                pass

    def _poll_guards(self) -> dict | None:
        # The engine reads this attribute directly; the wrapper exists so a
        # guard service can be swapped between runs without recreating the
        # player and losing its lifecycle state.
        poll = getattr(self, "_guard_poll_impl", None)
        if poll is None:
            return None
        if is_private_execution(self.player):
            from macroflow.execution.workspace_instance import current_workspace
            from .guards import GuardService

            # Only the known guard service can use the owned workspace capture
            # path. Arbitrary plugin pollers keep the original private fence.
            if (current_workspace() is None
                    or not isinstance(getattr(poll, '__self__', None), GuardService)
                    or getattr(poll, '__func__', None) is not GuardService.poll):
                return None
        owned_scopes = getattr(self.player, '_plugin_owned_scopes', None)
        return poll(allowed_scopes=owned_scopes) if owned_scopes is not None else poll()

    def _scheduled_sweep(self) -> None:
        """Between-actions pause: let a scheduled plugin claim its slot right here.

        The pause only matters while a guard sweep can fire; ``poll`` does the
        real waiting (next_sweep / recognition interval), not this.
        """
        service = self._guard_service
        if getattr(service, "paused", False):
            return
        sweep = getattr(self, "_scheduled_sweep_impl", None)
        if sweep is not None:
            try:
                sweep()
            except (PlaybackStopped, NoFocusError):
                raise
            except Exception:
                self._emit('log', text='定时插件执行失败：' + traceback.format_exc())

    def set_script_scope(self, enter: Callable[..., Any] | None = None,
                         exit: Callable[..., Any] | None = None) -> None:
        """Register the standalone script-global scope callbacks."""
        self._script_scope_enter = enter
        self._script_scope_exit = exit

    def set_script_guards(self, service=None, trigger: dict | None = None) -> None:
        """Keep a standalone trigger guard alive after the script body finishes."""
        self._script_guard_service = service
        self._script_trigger = dict(trigger) if isinstance(trigger, dict) else None

    def _enter_script_scope(self, actions, origin_row: int = 0,
                            last_row: int | None = None):
        enter = self._script_scope_enter
        if enter is None:
            return None
        try:
            return enter(actions, origin_row, last_row)
        except Exception as exc:
            self._emit("log", text=f"脚本全局检测注册失败：{exc}")
            return None

    def _exit_script_scope(self, keys) -> None:
        exit_callback = self._script_scope_exit
        if exit_callback is None or not keys:
            return
        try:
            exit_callback(keys)
        except Exception as exc:
            self._emit("log", text=f"脚本全局检测注销失败：{exc}")

    def _monitor_standalone_trigger(self, *, actions, hwnd, activate_target,
                                    activation_hwnd, source_screen, activation_process_name: str = "") -> None:
        if is_private_execution(self.player):
            return
        service = self._script_guard_service
        trigger = self._script_trigger
        if service is None or not isinstance(trigger, dict):
            return
        replay = {
            "actions": list(actions),
            "hwnd": hwnd,
            "source_screen": source_screen,
            "activation_hwnd": activation_hwnd,
            "activation_process_name": activation_process_name,
            "activate_target": activate_target,
        }
        keys = service.register_trigger(trigger, source="script-trigger",
                                        key="script-trigger", replay=replay)
        if not keys:
            return
        self._emit("status", text="全局检测运行中 · 触发后执行脚本动作 · F12 停止")
        try:
            while not self.player.stop_event.is_set():
                self.player.wait_while_paused()
                if self.player.stop_event.is_set():
                    break
                self._heartbeat()
                self.player._poll_guards(poll=service.poll)
                self.player.stop_event.wait(0.2)
        finally:
            service.clear_keys(keys)

    # ---- focus mode ---------------------------------------------------
    def set_focus_guard(self, guard, *, before_input: Callable[[], None] | None = None,
                        prepare: Callable[[], None] | None = None) -> None:
        """Attach the system-wide physical input lock used by focus mode."""
        self._focus_guard = guard
        # 回调原样保存，_focus_before_input() 调用时才传自己这个播放器：
        # 主播放器和快捷键播放器共用一份界面回调，回调里不能写死主播放器。
        self._focus_before_input = before_input
        self._focus_prepare = prepare

    def set_private_desktop_provider(self, provider: Callable[[], Any] | None) -> None:
        """Register the callback returning the shared private BackgroundDesktop."""
        self._private_desktop_provider = provider

    def _ensure_private_desktop(self):
        if self._private_desktop_provider is not None:
            return self._private_desktop_provider()
        if self._owned_private_desktop is None:
            from macroflow.services.private_desktop import PrivateDesktop

            self._owned_private_desktop = PrivateDesktop()
        return self._owned_private_desktop.ensure_desktop()

    def _enter_focus(self) -> bool:
        if player_no_focus(self.player) or is_private_execution(self.player, getattr(self, '_execution_hwnd', None)):
            return False
        guard = self._focus_guard
        if guard is None or not self.focus_enabled:
            return False
        if self._focus_prepare is not None:
            try:
                self._focus_prepare()
            except Exception as exc:
                raise RuntimeError(str(exc) or "专注模式准备失败，已取消执行。")
        if not guard.start():
            raise RuntimeError("无法启动专注模式，已取消执行以避免误触。")
        if not guard.block():
            guard.stop()
            raise RuntimeError("系统级输入锁定失败，请尝试以管理员身份运行软件。")
        before_input = self._focus_before_input
        player = self.player
        # 绑定成只接收播放器的回调：输入锁只负责喊一声，注入前要把前台还给
        # 谁由这个播放器自己决定（快捷键脚本和主脚本是两套目标窗口）。
        guard.set_before_input(
            None if before_input is None else (lambda: before_input(player))
        )
        self._focus_entered = True
        self._focus_lock_taken = True
        self._emit("log", text="已进入强制专注模式；桌面及游戏原始键鼠输入均已锁定，F8 暂停/继续，F12 紧急停止。")
        return True

    def _focus_holds_lock(self) -> bool:
        """这一轮是否仍然握着输入锁。

        锁可能被别人的收尾解掉：暂停中按 F12（停止指令在作业线程开始之前
        就收紧了），或上一轮被接管后新的一轮重锁，此时旧线程的收尾不能再
        解一次。
        """
        return bool(self._focus_lock_taken and self._focus_guard is not None
                    and self._focus_guard.active)

    def _leave_focus(self) -> None:
        guard = self._focus_guard
        if not self._focus_entered or guard is None:
            return
        self._focus_entered = False
        # 这一轮不是锁的持有者（F12 的停止指令在作业线程真正开始前就把锁
        # 收走了）：别把锁再解一次——新开的那一轮可能已经重新锁上。
        if not self._focus_holds_lock():
            self._focus_lock_taken = False
            return
        self._focus_lock_taken = False
        try:
            guard.set_before_input(None)
        except Exception:
            pass
        try:
            guard.release()
        except Exception:
            pass

    def set_target_window(self, callback: Callable[[], int | None] | None) -> None:
        self.player.on_target_window_request = callback

    def set_restart_handler(self, callback: Callable[[dict], bool] | None) -> None:
        self.player.on_restart_workflow_request = callback

    def reset_workflow_runtime(self) -> None:
        """Discard execution state at a recovery boundary, retaining input wiring."""
        self.player.reset_workflow_runtime()
        self._current_workflow_row = 0
        self._round_runs = self._round_run = 1
        self._outer_round = None
        self.set_script_guards()
        self._between_actions_running = False
        if self.on_workflow_restart is not None:
            self.on_workflow_restart()

    def _target_window(self) -> int | None:
        callback = getattr(self, "_target_window_impl", None)
        return callback() if callback is not None else None

    def _request_restart(self, action: dict) -> bool:
        callback = getattr(self, "_restart_impl", None)
        return bool(callback(action)) if callback is not None else False

    def request_workflow_replay(self, reason: str) -> bool:
        """外部信号（断线检测等）要求从第 1 行重跑当前工作流。"""
        return self._request_restart({
            'type': 'restart_workflow', 'restart_workflow_target_row': 1,
            'restart_workflow_restore_repeats': True,
            'trigger_module': '断线检测', 'trigger_reason': str(reason or '确认断线'),
            'plugin_failure_replay': True,
        })

    def _defer_workflow_restart(self, action: dict) -> bool:
        """Hand a replay to the host that can wait after this worker exits."""
        with self._lock:
            if self.player.stop_event.is_set():
                raise PlaybackStopped()
            callback = self.player.on_restart_workflow_request
            if callback is None or callback == self._request_restart:
                return False
            return bool(callback(action))

    def _emit(self, kind: str, **payload: Any) -> None:
        # A faulty UI callback must never kill playback, but swallowing it
        # silently left the run looking healthy while the window showed
        # nothing. Report each failing event kind once per run, and keep
        # delivering the other kinds.
        diagnostics = self._diagnostics
        if diagnostics is not None:
            with suppress(Exception):
                diagnostics.observe(kind, payload)
        reported = self._emit_errors
        callback = self.on_event
        if callback is None:
            return
        if self.workflow_id is not None:
            payload = {"workflow_id": self.workflow_id, "workflow_run": self.workflow_run, **payload}
        try:
            callback({"kind": kind, **payload})
        except Exception:
            if kind in reported:
                return
            reported.add(kind)
            text = f"界面事件 {kind} 处理失败：{traceback.format_exc().strip().splitlines()[-1]}"
            try:
                callback({"kind": "log", "text": text})
            except Exception:
                pass

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def current_workflow_row(self) -> int:
        with self._lock:
            return self._current_workflow_row

    def set_current_workflow_row(self, row: int) -> None:
        try:
            value = max(0, int(row))
        except (TypeError, ValueError):
            value = 0
        with self._lock:
            self._current_workflow_row = value

    def _join_current_thread(self) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)

    @property
    def paused(self) -> bool:
        return bool(getattr(self.player, "paused", False))

    @property
    def label(self) -> str:
        return self._label

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def last_ok(self) -> bool | None:
        """最近一轮的结果；None 表示还没跑过。"""
        return self._last_ok

    def succeeded(self) -> bool:
        """等这一轮收尾并返回它是否成功——停止或被接管也算失败。"""
        return self.wait() and self._last_ok is not False and not self._last_error

    def pause(self) -> None:
        self.player.pause()
        # 播放线程这时挂在 _wait/wait_while_paused 里，不会再轮询守卫；暂停
        # 期间到点的超时/冷却都在守卫自己的计时里推进，不关掉的话一继续
        # 就会带着过期的时间段当场命中。
        self._guard_paused(True)
        self._notify_pause(True)
        guard = self._focus_guard
        if self._focus_holds_lock():
            # 专注模式下暂停 = 解锁并继续盯 F8/F12：锁不成必须停下来，否则界面
            # 显示「已暂停」而键鼠依旧锁死，只能靠 F12 逃出来。
            try:
                unlocked = guard.set_paused(True)
            except Exception:
                unlocked = False
            if not unlocked:
                self._emit("log", text="暂停时无法解除强制专注输入锁，已停止执行。")
                # player 已经暂停，那一轮会挂在 wait_while_paused 里等 resume；
                # 这里只发停止信号，等它自己收尾（同步 resume 会让它继续跑）。
                self.player.stop_event.set()
                return
        self._emit("paused", paused=True)

    def resume(self) -> None:
        # 只有这一轮真的处于暂停才继续。已在跑（或已被别的线程恢复）时再
        # 走一遍，会多一次「重新锁定键鼠」——失败就把正在正常执行的任务停掉。
        if not self.paused:
            return
        guard = self._focus_guard
        if self._focus_holds_lock():
            try:
                # 重新锁上之前把「注入前确认目标窗口」装回去：之前万一被别的
                # 收尾撤掉（守卫自己解除锁时也会清），恢复后注入就没人确认了。
                before_input = self._focus_before_input
                if before_input is not None:
                    player = self.player
                    guard.set_before_input(lambda: before_input(player))
                locked = guard.set_paused(False)
            except Exception:
                locked = False
            if not locked:
                self._emit("log", text="继续执行失败：无法重新锁定键鼠，已停止执行。")
                self.stop()
                return
        self.player.resume()
        # 守卫跟着这一轮一起恢复：暂停期间它一直按暂停处理，没在计时。
        self._guard_paused(False)
        self._notify_pause(False)
        self._emit("paused", paused=False)

    def toggle_pause(self) -> bool:
        if not self.running:
            return False
        if self.paused:
            self.resume()
        else:
            self.pause()
        return self.paused

    def stop(self, wait: bool = False) -> None:
        # 停在一轮暂停中时，守卫那边还记着「暂停」：这一轮结束后守卫不会自己
        # 恢复，下一次暂停/继续的转发就都对不上。停之前先放掉。
        with self._lock:
            self._stop_generation += 1
            self._guard_paused(False)
            self.player.stop()
            thread = self._thread
        if wait:
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=10)

    @property
    def stop_generation(self) -> int:
        with self._lock:
            return self._stop_generation

    def prepare_workflow_restart(self, generation: int) -> bool:
        """Clear the old worker's stop only while its recovery is still current."""
        with self._lock:
            if generation != self._stop_generation or self.running:
                return False
            self.player.stop_event.clear()
            return True

    def wait(self, timeout: float | None = None) -> bool:
        """等完成信号；外部等待者再按同一 timeout 预算等入口 worker 退出。
        无 worker 或自身 worker 调用保留 Event 语义；接管后的停止/超时处理不变。
        """
        thread = self._thread
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            if self._finished.wait(remaining):
                if thread is not None and thread is not threading.current_thread():
                    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                    thread.join(timeout=remaining)
                    return not thread.is_alive()
                return True
            if self.player.stop_event.is_set():
                return False
            if deadline is not None and time.monotonic() >= deadline:
                return False

    def wait_while_paused(self) -> None:
        self.player.wait_while_paused()

    def record_recoverable_failure(self, exc: Exception) -> None:
        diagnostics = self._diagnostics
        if diagnostics is not None:
            self._save_diagnostic(diagnostics, exc, time.perf_counter() - diagnostics.started, recovering=True)

    def _save_diagnostic(self, diagnostics, exc, elapsed, *, recovering=False) -> dict:
        with suppress(Exception):
            saved = diagnostics.save(exc, elapsed=elapsed, workflow_row=self.current_workflow_row,
                                     recovering=recovering)
            if saved:
                self._emit('log', text=f"执行故障记录 {saved['diagnostic_id']}")
            return saved
        return {}

    def _start(self, label: str, job: Callable[[], Any], *, focus_enabled: bool | None = None,
               restart_generation: int | None = None, workflow_id: int | None = None,
               test_mode: bool = False, execution_hwnd: int | None = None,
               execution_kind: str = 'background') -> bool:
        with self._lock:
            if restart_generation is not None and restart_generation != self._stop_generation:
                return False
            if self.running:
                self._emit("busy", text=f"已有任务正在执行：{self._label or '未命名任务'}")
                return False
            if focus_enabled is not None:
                self.focus_enabled = focus_enabled
            # 上一次的 stop 是全服务共用的：不清掉，新任务第一行就会读到停止标记
            # 并立刻以“工作流已停止”收尾（F12 停止后再运行什么都不做）。
            self.player.reset()
            stop_generation = self._stop_generation
            self._label = label
            self._execution_hwnd = execution_hwnd
            self.player._game_no_focus_target = game_input_requires_background(self.player, execution_hwnd)
            self.workflow_id = workflow_id
            self._run_serial += 1
            if workflow_id is not None:
                self.workflow_run = self._run_serial
            self._current_workflow_row = 0
            self._last_error = ""
            self._diagnostics = PlaybackDiagnostics(execution_kind, ACTION_SPECS)
            self.last_no_focus_blocked = False
            self._finished.clear()
            # 去重集是按「一轮报一次」设计的（见 _emit）：不清就会变成一辈子
            # 报一次，用户第二次跑同一个界面故障时什么都看不到。
            self._emit_errors.clear()
            self._emit("started", text=label)
            # Event callbacks can synchronously request F12 on this same RLock.
            if restart_generation is not None and restart_generation != self._stop_generation:
                self._finished.set()
                self._emit('finished', ok=False, detail='执行已停止', label=label, last_run=True,
                           stopped=True, test_mode=test_mode)
                self.workflow_id = None
                self._diagnostics = None
                return False
            self._thread = threading.Thread(
                target=self._run_job, args=(job, stop_generation, test_mode),
                name="MacroFlowPlayback", daemon=True,
            )
            self._thread.start()
            return True

    def _run_job(self, job: Callable[[], Any], stop_generation: int | None = None,
                 test_mode: bool = False) -> None:
        if stop_generation is None:
            stop_generation = self.stop_generation
        started = time.perf_counter()
        stopped = False
        failure = None
        execution_scope = ExitStack()
        try:
            if player_private_desktop(self.player) and current_workspace() is None:
                execution_scope.enter_context(execution_workspace(self._ensure_private_desktop()))
            execution_scope.enter_context(private_execution_scope(self.player, getattr(self, '_execution_hwnd', None)))
            self._enter_focus()
            result = job()
            ok = True
            detail = ""
            if isinstance(result, dict):
                ok = bool(result.get("ok", True))
                detail = str(result.get("detail") or "")
            if ok and (self.player.stop_event.is_set() or stop_generation != self.stop_generation):
                raise PlaybackStopped()
            self._last_ok = ok
        except PlaybackStopped:
            stopped = True
            ok = False
            detail = "执行已停止"
            self._last_ok = False
        except Exception as exc:
            failure = exc
            self.last_no_focus_blocked = isinstance(exc, NoFocusError)
            ok = False
            detail = str(exc)
            self._last_error = detail
            self._last_ok = False
        finally:
            elapsed = time.perf_counter() - started
            label = self._label
            # 先放掉焦点/输入锁再发 finished；同步监听者仍在本 worker 内，
            # 此时 thread.is_alive() 仍可能为 True。外部 wait 在 _finished
            # 信号后另行 join 入口 worker，不把完成信号当成原生线程已退出。
            self._leave_focus()
            execution_scope.close()
            self._execution_hwnd = None
            # 在 finally 里现读，不能在 job 的 try 里读：插件块跑完会把轮次
            # 计数还给宿主，先存下来的值就错了。
            last_run = self.last_no_focus_blocked or self._round_run >= self._round_runs
            cancelled = stopped or self.player.stop_event.is_set() or stop_generation != self.stop_generation
            workflow_result = {}
            if self.workflow_id is not None:
                workflow_result = {
                    'test_mode': test_mode,
                }
            diagnostics, self._diagnostics = self._diagnostics, None
            diagnostic_result = {}
            if diagnostics is not None and not ok and not cancelled:
                diagnostic_result = self._save_diagnostic(diagnostics, failure, elapsed)
            self._emit("finished", ok=ok, detail=detail, elapsed=elapsed,
                       label=label, last_run=last_run, no_focus_blocked=self.last_no_focus_blocked,
                       stopped=cancelled,
                       **workflow_result, **diagnostic_result)
            self.workflow_id = None
            self._on_plugin_block_done()
            self._join_current_thread()
            self._finished.set()

    def start_background_job(self, job: Callable[[], Any], *, label: str) -> bool:
        """Run a background operation through the same exclusive worker lifecycle."""
        def run():
            self._round_runs = self._round_run = 1
            return job()
        return self._start(label, run, focus_enabled=False)

    def start_script(
        self,
        script: MacroScript,
        *,
        repeats: int = 1,
        hwnd: int | None = None,
        activate_target: bool = True,
        script_name: str | None = None,
        start_index: int = 0,
        single_action: bool = False,
        segment: tuple[int, int] | None = None,
        segment_repeats: int = 1,
        activation_hwnd: int | None = None,
        activation_prepared: bool = False,
        activation_interval_ms: int = 0,
        activation_prepared_at: float | None = None,
        activation_process_name: str = "",
        enable_script_globals: bool = True,
    ) -> bool:
        if self.running:
            self._emit("busy", text=f"已有任务正在执行：{self._label or '未命名任务'}")
            return False
        actions = list(script.actions)
        start = max(0, min(int(start_index), max(0, len(actions) - 1)))
        replay_repeats = max(1, int(repeats))

        def job() -> dict:
            if segment is not None:
                self._round_runs, self._round_run = max(1, int(segment_repeats)), 0
            elif single_action:
                self._round_runs = self._round_run = 1
            else:
                self._round_runs, self._round_run = replay_repeats, 0
            if single_action:
                self.player.play(
                    actions, repeats=replay_repeats, hwnd=hwnd,
                    source_screen=dict(script.settings.get("recorded_screen", {})) or None,
                    script_name=script.name, activate_target=activate_target,
                    start_index=start, single_action=True,
                    activation_hwnd=activation_hwnd,
                    activation_prepared=activation_prepared,
                    activation_interval_ms=activation_interval_ms,
                    activation_prepared_at=activation_prepared_at,
                    activation_process_name=activation_process_name,
                    enable_script_globals=enable_script_globals,
                )
            elif segment is not None:
                # 定时插件的动作块（play_actions）也可能跑在工作流线程里，别让
                # 它把 work flow 这一轮的轮次计数改掉。
                self._round_runs, self._round_run = max(1, int(segment_repeats)), 0
                first, last = sorted((max(0, int(segment[0])), max(0, int(segment[1]))))
                for _ in range(max(1, int(segment_repeats))):
                    if self.player.stop_event.is_set():
                        break
                    self._round_run += 1
                    self.player.play(
                        actions, repeats=1, hwnd=hwnd,
                        source_screen=dict(script.settings.get("recorded_screen", {})) or None,
                        script_name=script.name, activate_target=activate_target,
                        start_index=first, segment_end=last,
                        activation_hwnd=activation_hwnd,
                        activation_prepared=activation_prepared,
                        activation_interval_ms=activation_interval_ms,
                        activation_prepared_at=activation_prepared_at,
                        activation_process_name=activation_process_name,
                        enable_script_globals=enable_script_globals,
                    )
            else:
                # player 自己跑完 repeats 遍，这一轮就是最后一遍。
                self._round_run = self._round_runs
                self.player.play(
                    actions, repeats=replay_repeats, hwnd=hwnd,
                    source_screen=dict(script.settings.get("recorded_screen", {})) or None,
                    script_name=script.name, activate_target=activate_target,
                    start_index=start,
                    mojin_restart_on_respawn=script.settings.get('mojin_restart_on_respawn') is True,
                    activation_hwnd=activation_hwnd,
                    activation_prepared=activation_prepared,
                    activation_interval_ms=activation_interval_ms,
                    activation_prepared_at=activation_prepared_at,
                    activation_process_name=activation_process_name,
                    enable_script_globals=enable_script_globals,
                )
                if enable_script_globals:
                    self._monitor_standalone_trigger(
                        actions=actions, hwnd=hwnd, activate_target=activate_target,
                        activation_hwnd=activation_hwnd,
                        activation_process_name=activation_process_name,
                        source_screen=dict(script.settings.get("recorded_screen", {})) or None,
                    )
            return {"ok": True}

        return self._start(script_name or script.name, job, execution_hwnd=hwnd, execution_kind='script')

    def start_workflow(self, workflow, *, path: Path | None = None,
                       hwnd: int | None = None, activate_target: bool = True,
                       start_index: int = 0, run_start_row: bool = False,
                       segment: tuple[int, int] | None = None,
                       segment_repeats: int = 1, test_mode: bool = False,
                       single_step: bool = False,
                       include_global_modules: bool = True,
                       include_script_globals: bool = True,
                       restart_generation: int | None = None,
                       manual_start: bool = True,
                       restart_reason: str | None = None) -> bool:
        from .workflow import run_workflow

        def job() -> dict:
            return run_workflow(
                self, workflow,
                hwnd=hwnd,
                activate_target=activate_target,
                start_index=start_index,
                run_start_row=run_start_row,
                segment=segment,
                segment_repeats=segment_repeats,
                test_mode=test_mode,
                single_step=single_step,
                workflow_path=path,
                include_global_modules=include_global_modules,
                include_script_globals=include_script_globals,
                manual_start=manual_start,
                restart_reason=restart_reason,
            )

        return self._start(f"工作流 · {workflow.name}", job,
                           restart_generation=restart_generation, workflow_id=id(workflow),
                           test_mode=test_mode or single_step, execution_hwnd=hwnd, execution_kind='workflow')

    def play_actions(self, actions: list[dict], *, label: str = "动作预览",
                     hwnd: int | None = None, repeats: int = 1,
                     source_screen: dict | None = None,
                     script_name: str = "",
                     guard_scope: Callable[[], AbstractContextManager[None]] | None = None) -> bool:
        def job() -> dict:
            # 这一块自己就是一轮：跑完要算 last_run，否则插件动作里发的
            # finished 会在工作流中间把定时插件撤掉。宿主那一轮的计数由
            # _on_plugin_block_done 在 finished 发出之后还回去。
            if self.running:
                self._outer_round = (self._round_runs, self._round_run)
            else:
                self._outer_round = None
            self._round_runs = self._round_run = 1
            with guard_scope() if guard_scope is not None else nullcontext():
                self.player.play(
                    list(actions), repeats=max(1, int(repeats)), hwnd=hwnd,
                    source_screen=source_screen, script_name=script_name,
                    activate_target=bool(hwnd),
                )
            return {"ok": True}

        return self._start(label, job, focus_enabled=False, execution_hwnd=hwnd, execution_kind='actions')

    def _on_plugin_block_done(self) -> None:
        """插件动作块收尾：把宿主那一轮的轮次计数还回去。

        必须在 finished 发出之后调用——job 的 finally 里要先按下这块自己的
        计数算出 last_run，先还回去就永远算不出最后一遍。
        """
        outer = getattr(self, "_outer_round", None)
        if outer is not None:
            self._round_runs, self._round_run = outer
            self._outer_round = None

    def shutdown(self, *, wait: bool = True) -> None:
        self.stop(wait=wait)
        self._finished.set()
        if self._owned_private_desktop is not None:
            with suppress(Exception):
                self._owned_private_desktop.close()
            self._owned_private_desktop = None
