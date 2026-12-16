from __future__ import annotations

from macroflow.input.wininput import (
    activate_window, get_cursor_pos, get_foreground_window_info,
    get_display_resolution_for_window, get_display_scaling_for_window,
    get_monitor_rect_for_window, get_primary_screen_rect, get_virtual_screen_rect,
    get_window_rect, is_window,
    is_window_process_foreground, resolve_window_signature, send_button, send_key,
    send_move_absolute, send_move_relative, send_scroll,
    set_display_resolution_for_window, set_display_scaling_for_window,
    send_text, set_cursor_pos,
)
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from macroflow.execution import workspace_instance
from macroflow.execution.background_policy import NoFocusError, game_input_requires_background

from macroflow.execution.process_close import (
    ClosingProcessGroup, close_targets, kill_targets,
)
from .control import (
    PlaybackStopped,
)

class AppsMixin:
    """打开 / 关闭软件与前置窗口动作。"""

    def _execute_close_app(self, action: dict) -> None:
        image_name = str(action.get("name", "")).strip()
        if not image_name:
            raise RuntimeError("关闭软件动作缺少进程名")
        related = action.get("wait_for_processes", [])
        if not isinstance(related, list) or any(not isinstance(name, str) or not name.strip() for name in related):
            raise RuntimeError("一同关闭的进程名称必须是非空名称列表")
        targets = close_targets([image_name, *related])
        if not targets:
            self._log_event(f"{image_name} 及关联进程未在运行，跳过关闭请求")
            return
        if self.stop_event.is_set():
            raise PlaybackStopped()
        group = ClosingProcessGroup(targets)
        deadline = time.perf_counter() + 3.0
        self._log_event(f"正常关闭 {image_name}、子进程及关联进程，共用 3 秒退出时限")
        code, error = kill_targets(targets, timeout=3.0)
        if code == 0:
            requested = {process.pid for process in targets}
            while time.perf_counter() < deadline:
                if self.stop_event.is_set():
                    raise PlaybackStopped()
                discovered = [process for process in group.pending() if process.pid not in requested]
                if discovered:
                    requested.update(process.pid for process in discovered)
                    code, error = kill_targets(discovered, timeout=max(.001, deadline - time.perf_counter()))
                    if code != 0:
                        break
                self._wait(min(50, max(0, (deadline - time.perf_counter()) * 1000)))
        else:
            self._log_event(f"正常关闭请求未全部成功：{error}；强制结束剩余进程")
        if self.stop_event.is_set():
            raise PlaybackStopped()
        remaining = group.pending()
        forced = bool(remaining)
        force_deadline = time.perf_counter() + 1.0
        requested = set()
        while True:
            if self.stop_event.is_set():
                raise PlaybackStopped()
            remaining = group.pending()
            discovered = [process for process in remaining if process.pid not in requested]
            if discovered:
                forced = True
                requested.update(process.pid for process in discovered)
                self._log_event(f"强制结束剩余进程 PID：{', '.join(str(p.pid) for p in discovered)}")
                _code, error = kill_targets(discovered, force=True,
                                            timeout=max(.001, force_deadline - time.perf_counter()))
            if time.perf_counter() >= force_deadline:
                break
            self._wait(min(50, max(0, (force_deadline - time.perf_counter()) * 1000)))
        remaining = group.pending()
        if (remaining and action.get("elevated_retry", False)
                and workspace_instance.current_workspace() is None):
            if self.stop_event.is_set():
                raise PlaybackStopped()
            self._status("普通权限无法结束剩余进程，尝试管理员权限结束（可能弹出 UAC 授权窗口）")
            _code, error = kill_targets(remaining, force=True, elevated=True)
            elevated_deadline = time.perf_counter() + 8.0
            while group.pending() and time.perf_counter() < elevated_deadline:
                if self.stop_event.is_set():
                    raise PlaybackStopped()
                self._wait(50)
            remaining = group.pending()
        remaining = group.pending()
        if remaining:
            raise RuntimeError(
                f"部分进程未结束 PID：{', '.join(str(p.pid) for p in remaining)}"
                f"（{error or '系统未返回错误详情'}）"
            )
        self._log_event(f"已{'强制' if forced else ''}结束 {image_name}、子进程及关联进程")

    def _execute_activate_window(self, action: dict) -> None:
        """Resolve a saved stable window signature and bring that live window forward."""
        if workspace_instance.current_workspace() is not None:
            raise RuntimeError('私有桌面执行请使用绑定窗口的后台点击')
        signature = action.get("window") or {}
        selected = resolve_window_signature(signature)
        if selected is not None and game_input_requires_background(self, selected.hwnd):
            raise NoFocusError('「游戏窗口不抢焦点」已阻止前置游戏窗口动作。')
        if selected is None or not activate_window(selected.hwnd):
            title = str(signature.get("title", "")).strip()
            class_name = str(signature.get("class_name", "")).strip()
            process_path = str(signature.get("process_path", "")).strip()
            raise RuntimeError(f"要前置的窗口当前未打开：{title or class_name or process_path}")
        self._relative_target_hwnd = int(selected.hwnd)
        self._status(f"已前置窗口：{selected.title}")

    def _execute_ssjj_account_login(self, action: dict) -> None:
        """Close existing client if requested, switch 4399 session, launch direct, and wait for lobby."""
        from macroflow.execution.game_server import _startup_log_end, _startup_page_errors, enter_game_server
        from macroflow.execution.background_game_actions import GameConnectionLost
        from macroflow.services.ssjj_accounts import SSJJAccountVault

        self.wait_while_paused()
        if self.stop_event.is_set():
            raise PlaybackStopped()

        vault = SSJJAccountVault()
        selector = str(action.get("account_id") or "").strip()
        try:
            account = vault.resolve_account(selector)
        except KeyError as exc:
            raise RuntimeError(str(exc)) from exc

        configured_dir = str(action.get("game_dir") or "").strip() or None
        game_dir = vault.detect_game_dir(configured_dir)
        if game_dir is None:
            raise RuntimeError("未找到生死狙击微端目录，请在「管理 → 生死狙击多账号直登」中设置微端目录")

        workspace = workspace_instance.current_workspace()
        if bool(action.get("close_existing", True)):
            game_names = [
                "MicroClient.exe", "WDlauncher.exe", "HD_WDlauncher.exe",
                "AirLobbyPreloader.exe", "SSJJ_BattleClient_Unity.exe",
                "AirAloneChat.exe", "UnityLobby.exe",
            ]
            scoped_targets = close_targets(game_names)
            companion = (
                workspace is not None
                and not isinstance(workspace, workspace_instance.ExecutionWorkspace)
            )
            if companion and vault._running_probe() and not scoped_targets:
                raise RuntimeError("检测到原生桌面仍有生死狙击微端运行，私有桌面模式不会强制关闭原生桌面游戏；请先关闭原生桌面微端后再执行。")
            if vault._running_probe() or scoped_targets:
                self._execute_close_app({
                    "name": game_names[0],
                    "wait_for_processes": game_names[1:],
                    "elevated_retry": False,
                })
                deadline = time.perf_counter() + 3.0
                while vault._running_probe():
                    if self.stop_event.is_set():
                        raise PlaybackStopped()
                    if time.perf_counter() >= deadline:
                        raise RuntimeError("关闭生死狙击微端超时，无法安全切换账号登录")
                    self._wait(100)

        self.wait_while_paused()
        if self.stop_event.is_set():
            raise PlaybackStopped()

        def launcher(args, cwd=None, env=None, creationflags=0):
            if workspace is not None:
                proc = workspace.desktop.start(list(args), cwd=cwd, env=env)
                pid = proc.pid
                proc.handle.Close()
                return SimpleNamespace(pid=pid)
            return subprocess.Popen(args, cwd=cwd, env=env, creationflags=creationflags)

        raw_server = action.get("server_id", 0)
        try:
            server_override = int(raw_server or 0)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("多账号直登的目标区服配置无效") from exc
        launch_log = Path(game_dir) / 'MicroClient64' / 'debug.log'
        log_end = _startup_log_end(launch_log)
        result = vault.launch_account(
            account["id"],
            game_dir,
            server_id=server_override or None,
            clear_page_cache=bool(action.get("clear_page_cache", True)),
            popen=launcher,
        )
        self._log_event(result["message"])
        self._status(result["message"])
        target = f'私有桌面 {workspace.desktop.name}' if workspace is not None else '默认桌面'
        self._log_event(f"多账号直登：已创建微端进程 PID {result['pid']}；启动目标：{target}；尚未确认大厅登录")

        if not bool(action.get("wait_for_lobby", True)):
            self._log_event('多账号直登：未启用等待大厅，仅确认进程创建，未确认登录')
            return
        if result["mode"] == "manual_login":
            self._log_event("当前账号尚未采集免密会话缓存，请在微端窗口完成登录，继续等待进入所选区服大厅…")

        def wait(seconds: float) -> bool:
            try:
                self.wait_while_paused()
                if self.stop_event.is_set():
                    return False
                if seconds > 0:
                    self._wait(seconds * 1000)
                return not self.stop_event.is_set()
            except PlaybackStopped:
                return False

        def progress(message: str, *, detail: bool = False, log: bool = True, hud_text: str | None = None) -> None:
            text = f"多账号直登：{message}"
            if log:
                self._log_event(text)
            if not detail:
                self._status(hud_text or message)

        def report_unconfirmed(reason):
            errors = _startup_page_errors(launch_log, log_end, result['server_id'])
            message = f'多账号直登：大厅登录未确认（{reason}）'
            if errors:
                code = errors[-1]
                reason = '，网络发生变化（ERR_NETWORK_CHANGED）' if code == -21 else ''
                message += f'；本次 4399 登录页加载失败（错误码 {code}{reason}）'
            self._log_event(message)

        try:
            enter_game_server(
                result["server_id"],
                stopped=lambda: self.stop_event.is_set(),
                wait=wait,
                progress=progress,
                existing_client_only=True,
                paused_seconds=lambda: self._pause_clock_snapshot()[1] + self._guard_handling_seconds,
                game_dir=game_dir,
            )
        except GameConnectionLost:
            report_unconfirmed('大厅确认未完成，按断线处理')
            raise
        except Exception as exc:
            report_unconfirmed(f'等待发生异常：{type(exc).__name__}')
            raise
        if self.stop_event.is_set():
            report_unconfirmed('等待已停止')
